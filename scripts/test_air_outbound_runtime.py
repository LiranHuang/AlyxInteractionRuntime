from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from alyx_interaction_runtime.app.air_outbound_runtime import run_air_outbound_delivery
from alyx_interaction_runtime.app.air_task_runtime import AirTaskRuntime


def _completed(
    runtime: AirTaskRuntime,
    *,
    task_id: str = 'task-1',
    task_type: str = 'chat',
) -> None:
    session_id = f'group:{task_id}'
    runtime.submit(
        task_id, 'alyx', session_id, {'content': 'hello', 'task_type': task_type}, activate=True,
        delivery_context={'request': {'scene': 'group'}},
    )
    claim = runtime.claim('alyx', 'dsh')
    assert claim is not None
    runtime.bind_session(task_id, 'alyx', 'dsh', f'dsh-session:{task_id}', claim['claim_epoch'])
    runtime.complete(task_id, 'alyx', 'dsh', claim['claim_epoch'], 'answer')


def test_startup_database_open_does_not_block_event_loop(tmp_path, monkeypatch):
    import threading
    from alyx_interaction_runtime.app import air_outbound_runtime

    runtime = AirTaskRuntime(tmp_path / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
    entered, release = threading.Event(), threading.Event()
    loop_thread = threading.get_ident()

    def slow_open():
        entered.set()
        assert release.wait(2), 'event loop could not release database initialization'
        assert threading.get_ident() != loop_thread
        return runtime

    monkeypatch.setattr(air_outbound_runtime, 'get_air_task_runtime', slow_open)

    async def scenario():
        stop = asyncio.Event()
        pump = asyncio.create_task(run_air_outbound_delivery(
            stop, lambda _: {}, account_provider=lambda: '', idle_seconds=.01,
        ))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            # This heartbeat must run before database initialization finishes.
            await asyncio.sleep(.01)
        finally:
            stop.set()
            release.set()
            await asyncio.wait_for(pump, 3)

    try:
        asyncio.run(scenario())
    finally:
        runtime.close()


def test_in_turn_media_reaches_delivery_before_parent_completes(tmp_path, monkeypatch):
    async def scenario():
        from alyx_interaction_runtime.app import air_task_runtime
        monkeypatch.setattr(air_task_runtime, 'store_outbound_media', lambda _account, media: media or [])
        runtime = AirTaskRuntime(tmp_path / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
        stop = asyncio.Event()
        seen = []
        try:
            context = {'request': {'scene': 'private', 'envelope': {}}, 'router': {'scene': 'private'}}
            runtime.submit('parent', 'alyx', 'private:1', {'content': 'hello'}, activate=True, delivery_context=context)
            claim = runtime.claim('alyx', 'dsh')
            runtime.bind_session('parent', 'alyx', 'dsh', 'backend', claim['claim_epoch'])
            child = runtime.send_claimed_media('parent', 'alyx', 'dsh', claim['claim_epoch'], 'call-1',
                                               [{'kind': 'image', 'path': '/test/a.png'}])

            def deliver(task):
                seen.append(task)
                return {'terminal': True, 'delivered': True, 'reason': 'delivered'}

            async def stop_after_delivery():
                while not seen:
                    await asyncio.sleep(.01)
                stop.set()

            await asyncio.wait_for(asyncio.gather(
                run_air_outbound_delivery(stop, deliver, runtime=runtime, account_provider=lambda: 'alyx',
                                          audit_event=lambda *_args, **_kwargs: None, wait_seconds=.05),
                stop_after_delivery(),
            ), timeout=3)
            assert seen[0]['task_id'] == child['task_id']
            assert runtime.status('parent', 'alyx')['state'] == 'claimed'
            assert runtime.status(child['task_id'], 'alyx')['delivery_state'] == 'delivered'
        finally:
            runtime.close()

    asyncio.run(scenario())


def test_media_lane_is_not_blocked_by_slow_regular_delivery(tmp_path, monkeypatch):
    import threading

    async def scenario():
        from alyx_interaction_runtime.app import air_task_runtime
        monkeypatch.setattr(air_task_runtime, 'store_outbound_media', lambda _account, media: media or [])
        runtime = AirTaskRuntime(tmp_path / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
        stop = asyncio.Event()
        regular_started, release_regular, media_sent = threading.Event(), threading.Event(), threading.Event()
        try:
            _completed(runtime, task_id='regular')
            context = {'request': {'scene': 'private', 'envelope': {}}, 'router': {'scene': 'private'}}
            runtime.submit('parent', 'alyx', 'private:1', {'content': 'hello'}, activate=True, delivery_context=context)
            claim = runtime.claim('alyx', 'dsh')
            runtime.bind_session('parent', 'alyx', 'dsh', 'backend', claim['claim_epoch'])
            child = runtime.send_claimed_media('parent', 'alyx', 'dsh', claim['claim_epoch'], 'call-1',
                                               [{'kind': 'image', 'path': '/test/a.png'}])

            def deliver(task):
                if task['task_id'] == 'regular':
                    regular_started.set()
                    if not release_regular.wait(3):
                        raise RuntimeError('regular delivery did not release')
                elif task['task_id'] == child['task_id']:
                    media_sent.set()
                return {'terminal': True, 'delivered': True, 'reason': 'delivered'}

            pumps = [asyncio.create_task(run_air_outbound_delivery(
                stop, deliver, runtime=runtime, account_provider=lambda: 'alyx',
                audit_event=lambda *_args, **_kwargs: None, wait_seconds=.05, lane=lane, delivery_owner=owner,
            )) for lane, owner in [('regular', 'air-outbound'), ('media', 'air-outbound-media')]]
            try:
                assert await asyncio.to_thread(regular_started.wait, 2)
                assert await asyncio.to_thread(media_sent.wait, 2)
                assert not release_regular.is_set()
            finally:
                release_regular.set()
                stop.set()
                await asyncio.wait_for(asyncio.gather(*pumps), timeout=4)
        finally:
            runtime.close()

    asyncio.run(scenario())


def test_outbound_pump_marks_terminal_delivery() -> None:
    async def scenario(path: Path) -> None:
        runtime = AirTaskRuntime(path)
        _completed(runtime)
        stop = asyncio.Event()
        seen: list[dict] = []

        def deliver(task: dict) -> dict:
            seen.append(task)
            stop.set()
            return {'terminal': True, 'delivered': True, 'reason': 'delivered', 'receipt': {'message_id': 'qq-1'}}

        await run_air_outbound_delivery(
            stop, deliver, runtime=runtime, account_provider=lambda: 'alyx',
            audit_event=lambda *_args, **_kwargs: None,
            idle_seconds=0.01, retry_seconds=0.01,
        )
        assert seen[0]['account_id'] == 'alyx'
        status = runtime.status('task-1', 'alyx')
        assert status and status['delivery_state'] == 'delivered'
        runtime.close()

    with tempfile.TemporaryDirectory() as td:
        asyncio.run(scenario(Path(td) / 'tasks.sqlite3'))


def test_outbound_pump_retries_nonterminal_result() -> None:
    async def scenario(path: Path) -> None:
        runtime = AirTaskRuntime(path)
        _completed(runtime)
        stop = asyncio.Event()
        attempts = 0

        def deliver(_task: dict) -> dict:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return {'terminal': False, 'delivered': False, 'reason': 'snowluma_down', 'receipt': {}}
            stop.set()
            return {'terminal': True, 'delivered': True, 'reason': 'delivered', 'receipt': {}}

        await run_air_outbound_delivery(
            stop, deliver, runtime=runtime, account_provider=lambda: 'alyx',
            audit_event=lambda *_args, **_kwargs: None,
            idle_seconds=0.01, retry_seconds=0.01,
        )
        status = runtime.status('task-1', 'alyx')
        assert attempts == 2
        assert status and status['delivery_state'] == 'delivered'
        assert status['delivery_attempts'] == 2
        runtime.close()

    with tempfile.TemporaryDirectory() as td:
        asyncio.run(scenario(Path(td) / 'tasks.sqlite3'))


def test_outbound_pump_prioritizes_direct_chat_over_proactive_backlog() -> None:
    async def scenario(path: Path) -> None:
        runtime = AirTaskRuntime(path)
        _completed(runtime, task_id='proactive', task_type='group_proactive_topic')
        _completed(runtime, task_id='direct', task_type='chat')
        stop = asyncio.Event()
        seen: list[str] = []

        def deliver(task: dict) -> dict:
            seen.append(str(task['task_id']))
            stop.set()
            return {'terminal': True, 'delivered': True, 'reason': 'delivered', 'receipt': {}}

        await run_air_outbound_delivery(
            stop, deliver, runtime=runtime, account_provider=lambda: 'alyx',
            audit_event=lambda *_args, **_kwargs: None,
            idle_seconds=0.01, retry_seconds=0.01,
        )
        assert seen == ['direct']
        assert runtime.status('direct', 'alyx')['delivery_state'] == 'delivered'
        assert runtime.status('proactive', 'alyx')['delivery_state'] == 'pending'
        runtime.close()

    with tempfile.TemporaryDirectory() as td:
        asyncio.run(scenario(Path(td) / 'tasks.sqlite3'))


def test_outbound_pump_terminalizes_retry_exhaustion() -> None:
    async def scenario(path: Path) -> None:
        runtime = AirTaskRuntime(path)
        _completed(runtime)
        stop = asyncio.Event()
        attempts = 0
        events: list[tuple[str, dict]] = []

        def deliver(_task: dict) -> dict:
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                stop.set()
            return {'terminal': False, 'delivered': False, 'reason': 'snowluma_down', 'receipt': {}}

        await run_air_outbound_delivery(
            stop, deliver, runtime=runtime, account_provider=lambda: 'alyx',
            audit_event=lambda event, **fields: events.append((event, fields)),
            idle_seconds=0.01, retry_seconds=0.01, max_attempts=2,
        )
        status = runtime.status('task-1', 'alyx')
        assert attempts == 2
        assert status and status['delivery_state'] == 'delivered'
        assert status['delivery_error'] == ''
        assert events[-1][0] == 'air_task_delivery_exhausted'
        assert events[-1][1]['attempts'] == 2
        runtime.close()

    with tempfile.TemporaryDirectory() as td:
        asyncio.run(scenario(Path(td) / 'tasks.sqlite3'))

