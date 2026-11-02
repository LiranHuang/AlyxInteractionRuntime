from __future__ import annotations

import os
import tempfile
from pathlib import Path
from unittest.mock import patch


_ENV = tempfile.TemporaryDirectory(prefix='arsenal-air-task-')
_RUNTIME = Path(_ENV.name)
(_RUNTIME / 'alyx-runtime.runtime-config.yaml').write_text(
    'safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: alyx}\n',
    encoding='utf-8',
)
(_RUNTIME / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: "10001"}\n', encoding='utf-8')
(_RUNTIME / 'snowluma.yaml').write_text('snowluma: {}\n', encoding='utf-8')
(_RUNTIME / 'plugins.yaml').write_text('plugins: []\n', encoding='utf-8')
_OPENCLAW = _RUNTIME / 'openclaw.json'
_OPENCLAW.write_text('{}\n', encoding='utf-8')
_OPENCLAW_BIN = _RUNTIME / 'openclaw'
_OPENCLAW_BIN.write_text('', encoding='utf-8')
os.environ.update({
    'ALYX_RUNTIME_ROOT': str(_RUNTIME),
    'OPENCLAW_CONFIG_PATH': str(_OPENCLAW),
    'OPENCLAW_BIN': str(_OPENCLAW_BIN),
})

from plugins.arsenal import arsenal_catalog_update_runner, qqma_recharge_dispatcher
from alyx_interaction_runtime.app import air_mcp, framework_bridge


class _RecordingBridge:
    def __init__(self) -> None:
        self.calls: list[tuple[dict, dict]] = []

    def submit_air_model_task(self, payload: dict, **kwargs) -> dict:
        self.calls.append((dict(payload), dict(kwargs)))
        return {'task_id': 'air-task-recharge-1', 'status': {'state': 'pending'}}


def test_recharge_submission_uses_injected_air_task_owner() -> None:
    bridge = _RecordingBridge()
    qqma_recharge_dispatcher.configure_framework_bridge(bridge)  # type: ignore[arg-type]
    try:
        result = qqma_recharge_dispatcher._submit_to_recharge_session(
            'recharge task', operator_user_id='20002', source_order_id='order-1',
        )
    finally:
        qqma_recharge_dispatcher.configure_framework_bridge(None)
    assert result == {
        'submitted': True,
        'session_key': qqma_recharge_dispatcher.RECHARGE_SESSION_KEY_PREFIX,
        'run_id': 'air-task-recharge-1',
        'candidate_run_id': 'air-task-recharge-1',
        'reason': 'submitted_to_air_mcp',
    }
    payload, route = bridge.calls[0]
    assert payload['task_type'] == 'qqma_recharge_dispatch'
    assert 'persistent_submit_only' not in payload
    assert route['scene'] == 'private'
    assert route['session_id'] == qqma_recharge_dispatcher.RECHARGE_SESSION_KEY_PREFIX
    assert route['message_id'] == payload['idempotency_key']


def test_catalog_helper_subprocess_submits_through_air_mcp() -> None:
    submitted: list[dict] = []
    lifecycle: list[tuple] = []

    def submit(payload: dict, **kwargs) -> dict:
        submitted.append({'payload': dict(payload), **kwargs})
        return {'task_id': 'air-task-catalog-1', 'status': {'state': 'pending'}}

    with patch.object(arsenal_catalog_update_runner, 'dispatch_message', lambda *_: ('scan catalog', [])), \
         patch.object(arsenal_catalog_update_runner, '_terminal_result_from_history', lambda *_: {}), \
         patch.object(arsenal_catalog_update_runner, 'active_snowluma_account_id', lambda: '10001'), \
         patch.object(arsenal_catalog_update_runner, 'submit_air_model_task_via_mcp', submit), \
         patch.object(arsenal_catalog_update_runner.arsenal_session_lifecycle, 'bind_session_identity', lambda *args: lifecycle.append(('bind', *args))), \
         patch.object(arsenal_catalog_update_runner.arsenal_session_lifecycle, 'mark_turn_submitted', lambda *args: lifecycle.append(('turn', *args))):
        result = arsenal_catalog_update_runner.submit_catalog_session(
            {'run_id': 'catalog-run-1', 'operator_user_id': '20002'}, {},
        )

    assert result['submitted'] is True
    assert result['run_id'] == 'air-task-catalog-1'
    assert lifecycle == [
        ('bind', 'catalog-run-1', {'backend': 'air_mcp'}),
        ('turn', 'catalog-run-1', 'air-task-catalog-1'),
    ]
    request = submitted[0]
    assert request['account_id'] == '10001'
    assert request['session_id'] == arsenal_catalog_update_runner.CATALOG_SESSION_KEY_PREFIX
    assert request['message_id'] == 'arsenal-catalog:catalog-run-1'
    assert request['payload']['task_type'] == 'arsenal_catalog_update_dispatch'
    assert 'persistent_session_key' not in request['payload']
    assert 'model' not in request['payload']


def test_mcp_submit_tool_delegates_to_the_same_task_owner() -> None:
    observed: list[tuple[tuple, dict]] = []

    def submit(*args, **kwargs):
        observed.append((args, kwargs))
        return {'task_id': 'air-task-1', 'status': {'state': 'pending'}}

    with patch.object(air_mcp, '_require_account', lambda account_id: str(account_id)), \
         patch.object(framework_bridge, 'submit_air_model_task', submit):
        result = air_mcp.task_submit(
            '10001', 'business:test', 'private', '20002', 'message-1',
            {'task_type': 'chat', 'content': 'hello', 'current_user_message': 'hello'},
        )

    assert result['task_id'] == 'air-task-1'
    assert observed == [((
        {'task_type': 'chat', 'content': 'hello', 'current_user_message': 'hello'},
        'private', '20002', '', 'message-1', 'business:test',
    ), {'account_id': '10001'})]


def test_arsenal_submitters_have_no_direct_model_transport() -> None:
    root = Path(__file__).resolve().parents[1]
    for relative in (
        'plugins/arsenal/arsenal_catalog_update_runner.py',
        'plugins/arsenal/qqma_recharge_dispatcher.py',
    ):
        source = (root / relative).read_text(encoding='utf-8')
        assert 'model_backend.generate_reply' not in source
        assert 'persistent_submit_only' not in source
