from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from alyx_interaction_runtime.app.air_model_request import MODEL_RESPONSE_CONTRACT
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
    runtime.complete(task_id, 'alyx', 'dsh', claim['claim_epoch'], {
        'contract': MODEL_RESPONSE_CONTRACT,
        'reply': 'answer',
        'safety': 'ok',
        'reason': '',
        'metadata': {},
        'backend_used': 'dsh',
    })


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

