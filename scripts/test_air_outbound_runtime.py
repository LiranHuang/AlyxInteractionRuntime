from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from qq_agent_service.app.air_model_request import MODEL_RESPONSE_CONTRACT
from qq_agent_service.app.air_outbound_runtime import run_air_outbound_delivery
from qq_agent_service.app.air_task_runtime import AirTaskRuntime


def _completed(runtime: AirTaskRuntime) -> None:
    runtime.submit(
        'task-1', 'alyx', 'group:1', {'content': 'hello'}, activate=True,
        delivery_context={'request': {'scene': 'group'}},
    )
    claim = runtime.claim('alyx', 'dsh')
    assert claim is not None
    runtime.bind_session('task-1', 'alyx', 'dsh', 'dsh-session', claim['claim_epoch'])
    runtime.complete('task-1', 'alyx', 'dsh', claim['claim_epoch'], {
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

