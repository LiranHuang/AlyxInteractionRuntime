from __future__ import annotations

import os
import tempfile
from contextlib import nullcontext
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
    'ALYX_NATIVE_OWNER_DB': str(_RUNTIME / 'native_owner.sqlite3'),
    'OPENCLAW_CONFIG_PATH': str(_OPENCLAW),
    'OPENCLAW_BIN': str(_OPENCLAW_BIN),
})

from plugins.arsenal import arsenal_catalog_update_runner, qqma_recharge_dispatcher
from alyx_interaction_runtime.app import air_mcp, air_mcp_client, framework_bridge


def test_recharge_prompt_distinguishes_live_validation_and_missing_authorization() -> None:
    d = qqma_recharge_dispatcher
    captured = []
    def submit(message, **kwargs):
        captured.append(message)
        return {'submitted': True, 'run_id': 'air-test'}
    base = {'task_id': 'qqma-recharge-order-1', 'source_order_id': 'order-1',
            'target_product_name': 'item', 'max_usd_price': 2.99,
            'recharge_flow_mode': 'qqma_intervention_recharge_flow'}
    cases = [({'authorized': True, 'mode': 'live'}, '点击最终授权按钮'),
             ({'authorized': True, 'mode': 'live', 'skip_click_execution': True}, '禁止点击最终授权'),
             ({'authorized': False, 'mode': 'live'}, '最终购买授权未确认')]
    with (patch.object(d.qqma_recharge_session_lifecycle, 'acquire_submission', return_value={'acquired': True}),
          patch.object(d.qqma_recharge_session_lifecycle, 'submission_execution', return_value=nullcontext({'ok': True})),
          patch.object(d.qqma_recharge_session_lifecycle, 'bind_submission', return_value={'ok': True}),
          patch.object(d, '_submit_to_recharge_session', side_effect=submit)):
        for policy, expected in cases:
            d.submit_recharge_dispatch({**base, 'final_purchase_execution': policy}, operator_user_id='op',
                                       runner_info={'mode': 'native_owner_initialize'})
            assert expected in captured[-1]


def test_recharge_submission_uses_air_mcp_queue_owner() -> None:
    calls: list[tuple[dict, dict]] = []

    def submit(payload: dict, **kwargs) -> dict:
        calls.append((dict(payload), dict(kwargs)))
        return {'task_id': 'air-task-recharge-1', 'status': {'state': 'pending'}}

    with patch.object(qqma_recharge_dispatcher, 'submit_air_model_task_via_mcp', submit):
        result = qqma_recharge_dispatcher._submit_to_recharge_session(
            'recharge task', operator_user_id='20002', source_order_id='order-1',
            source_facts=[{'path': str(_OPENCLAW)}],
        )
    expected_session_key = qqma_recharge_dispatcher._recharge_session_key_for_order('order-1')
    assert result == {
        'submitted': True,
        'session_key': expected_session_key,
        'run_id': 'air-task-recharge-1',
        'candidate_run_id': 'air-task-recharge-1',
        'reason': 'submitted_to_air_mcp',
    }
    payload, route = calls[0]
    assert payload['task_type'] == 'qqma_recharge_dispatch'
    assert 'persistent_submit_only' not in payload
    assert route['scene'] == 'private'
    assert route['account_id'] == ''
    assert route['session_id'] == expected_session_key
    assert route['message_id'] == payload['idempotency_key']
    assert route['timeout_seconds'] == 8
    assert payload['source_order_id'] == 'order-1'
    assert qqma_recharge_dispatcher._recharge_session_key_for_order('order-1') == expected_session_key
    assert qqma_recharge_dispatcher._recharge_session_key_for_order('order-2') != expected_session_key


def test_recharge_dispatch_records_definitive_mcp_rejection_separately() -> None:
    dispatch = {'task_id': 'native-task-1', 'source_order_id': 'order-1'}
    rejected: list[str] = []
    unknown: list[str] = []

    with patch.object(
        qqma_recharge_dispatcher.qqma_recharge_session_lifecycle,
        'acquire_submission', return_value={'acquired': True},
    ), patch.object(
        qqma_recharge_dispatcher.qqma_recharge_session_lifecycle,
        'submission_execution', return_value=nullcontext({'ok': True}),
    ), patch.object(
        qqma_recharge_dispatcher,
        '_submit_to_recharge_session',
        side_effect=air_mcp_client.AirMcpToolRejected('attachment unavailable'),
    ), patch.object(
        qqma_recharge_dispatcher.qqma_recharge_session_lifecycle,
        'mark_submission_rejected',
        side_effect=lambda _dispatch, *, error: rejected.append(str(error)),
    ), patch.object(
        qqma_recharge_dispatcher.qqma_recharge_session_lifecycle,
        'mark_submission_unknown',
        side_effect=lambda _dispatch, *, error: unknown.append(str(error)),
    ):
        try:
            qqma_recharge_dispatcher.submit_recharge_dispatch(
                dispatch, operator_user_id='20002', runner_info={'started': True},
            )
        except air_mcp_client.AirMcpToolRejected:
            pass
        else:
            raise AssertionError('definitive MCP rejection must be surfaced')

    assert rejected == ['attachment unavailable']
    assert unknown == []


def test_recharge_main_control_initial_prompt_is_compact_and_keeps_validation_boundary() -> None:
    dispatch = {'task_id': 'test-task', 'source_order_id': 'test-order',
                'recharge_flow_mode': 'qqma_intervention_recharge_flow',
                'target_product_name': '必备礼包', 'expected_usd_price': '0.99',
                'shop_category_candidates': ['hot'],
                'final_purchase_execution': {'skip_click_execution': True}}
    sent = []
    with patch.object(qqma_recharge_dispatcher, '_main_control_initial_screenshot_source_fact', return_value={'path': str(_OPENCLAW)}), \
         patch.object(qqma_recharge_dispatcher, '_main_control_initial_source_facts', return_value=[]), \
         patch.object(qqma_recharge_dispatcher.qqma_recharge_session_lifecycle, 'acquire_submission', return_value={'acquired': True}), \
         patch.object(qqma_recharge_dispatcher.qqma_recharge_session_lifecycle, 'submission_execution', return_value=nullcontext({'ok': True})), \
         patch.object(qqma_recharge_dispatcher.qqma_recharge_session_lifecycle, 'bind_submission', return_value={'ok': True}), \
         patch.object(qqma_recharge_dispatcher, '_submit_to_recharge_session', side_effect=lambda message, **_: sent.append(message) or {'submitted': True, 'run_id': 'task'}):
        qqma_recharge_dispatcher.submit_recharge_dispatch(dispatch, operator_user_id='20002', runner_info={'started': True})
    assert len(sent) == 1 and len(sent[0]) < 700
    assert '必备礼包' in sent[0] and '$0.99' in sent[0]
    assert '禁止点击最终授权' in sent[0] and '登出' in sent[0]


def test_container_recharge_submits_initialize_before_first_screenshot() -> None:
    sent = []
    dispatch = {'task_id': 'qqma-recharge-order-1', 'source_order_id': 'order-1',
                'recharge_flow_mode': 'qqma_intervention_recharge_flow',
                'target_product_name': '必备礼包', 'expected_usd_price': '0.99',
                'final_purchase_execution': {'skip_click_execution': True}}
    with patch.object(qqma_recharge_dispatcher, '_main_control_initial_screenshot_source_fact', side_effect=AssertionError('container must not capture')), \
         patch.object(qqma_recharge_dispatcher.qqma_recharge_session_lifecycle, 'acquire_submission', return_value={'acquired': True}), \
         patch.object(qqma_recharge_dispatcher.qqma_recharge_session_lifecycle, 'submission_execution', return_value=nullcontext({'ok': True})), \
         patch.object(qqma_recharge_dispatcher.qqma_recharge_session_lifecycle, 'bind_submission', return_value={'ok': True}), \
         patch.object(qqma_recharge_dispatcher, '_submit_to_recharge_session', side_effect=lambda message, **_: sent.append(message) or {'submitted': True, 'run_id': 'task'}):
        result = qqma_recharge_dispatcher.submit_recharge_dispatch(dispatch, operator_user_id='20002', runner_info={'mode': 'native_owner_initialize', 'pending': True})
    assert result['submitted'] is True
    assert len(sent) == 1 and '先调用 qqma_recharge_action.initialize' in sent[0]


def test_container_recharge_never_spawns_a_linux_desktop_runner() -> None:
    from types import SimpleNamespace
    from plugins.arsenal import qqma_recharge_queue as queue
    seen = []
    with patch.object(queue, 'os', SimpleNamespace(name='posix')), \
         patch.object(queue.qqma_recharge_runner_launcher, 'start_autonomous_login_runner', side_effect=AssertionError('unexpected Linux runner')), \
         patch.object(queue.qqma_recharge_dispatcher, 'submit_recharge_dispatch', side_effect=lambda *a, **k: seen.append(k['runner_info']) or {'submitted': True}):
        result = queue._dispatch_runner({'source_order_id': 'order-1'}, operator_user_id='op', flow_mode=queue.QQMA_INTERVENTION_RECHARGE_FLOW)
    assert result['session']['submitted'] is True
    assert seen == [{'started': False, 'pending': True, 'mode': 'native_owner_initialize'}]


def test_async_native_submission_returns_fast_receipt_and_preserves_pending_on_timeout() -> None:
    from types import SimpleNamespace
    from threading import Event
    from plugins.arsenal import qqma_recharge_queue as queue
    dispatch = {'source_order_id': 'order-1', 'task_id': 'qqma-recharge-order-1'}
    with patch.object(queue, 'os', SimpleNamespace(name='posix')), \
         patch.object(queue, 'audit'), \
         patch.object(queue.qqma_recharge_dispatcher, 'submit_recharge_dispatch', return_value={'submitted': True, 'run_id': 'air-task-1'}):
        result = queue._dispatch_runner(dispatch, operator_user_id='op', flow_mode=queue.QQMA_INTERVENTION_RECHARGE_FLOW, submit_session_async=True)
    assert result['session']['submitted'] is True and result['session']['run_id'] == 'air-task-1'
    gate = Event()
    with patch.object(queue, 'os', SimpleNamespace(name='posix')), \
         patch.object(queue, 'audit'), \
         patch.object(queue, 'ASYNC_SUBMISSION_ACK_WAIT_SECONDS', 0.01), \
         patch.object(queue.qqma_recharge_dispatcher, 'submit_recharge_dispatch', side_effect=lambda *_a, **_k: (gate.wait(1), {'submitted': True, 'run_id': 'air-task-2'})[1]):
        result = queue._dispatch_runner(dispatch, operator_user_id='op', flow_mode=queue.QQMA_INTERVENTION_RECHARGE_FLOW, submit_session_async=True)
        assert result['session']['pending'] is True and result['session']['submitted'] is False
        gate.set()


def test_native_initialize_flag_reaches_air_task_payload() -> None:
    seen = []
    with patch.object(qqma_recharge_dispatcher, 'submit_air_model_task_via_mcp',
                      side_effect=lambda payload, **kwargs: seen.append(payload) or {'task_id': 'air-task'}):
        result = qqma_recharge_dispatcher._submit_to_recharge_session(
            'initialize first', operator_user_id='op', source_order_id='order-1',
            dispatch_task_id='qqma-recharge-order-1', native_initialize=True,
        )
    assert result['submitted'] is True
    assert seen[0]['native_initialize'] is True and not seen[0].get('source_facts')


def test_catalog_helper_subprocess_submits_through_air_mcp() -> None:
    submitted: list[dict] = []
    lifecycle: list[tuple] = []

    def submit(payload: dict, **kwargs) -> dict:
        submitted.append({'payload': dict(payload), **kwargs})
        return {'task_id': 'air-task-catalog-1', 'status': {'state': 'pending'}}

    def bind(run_id: str, identity: dict) -> dict:
        lifecycle.append(('bind', run_id, identity))
        return {
            'session_key': arsenal_catalog_update_runner.arsenal_session_lifecycle.session_key_for_run(run_id),
        }

    with patch.object(arsenal_catalog_update_runner, 'dispatch_message', lambda *_: ('scan catalog', [{'path': str(_OPENCLAW)}])), \
         patch.object(arsenal_catalog_update_runner, '_terminal_result_from_history', lambda *_: {}), \
         patch.object(arsenal_catalog_update_runner, 'active_snowluma_account_id', lambda **_kwargs: ''), \
         patch.object(arsenal_catalog_update_runner, 'submit_air_model_task_via_mcp', submit), \
         patch.object(arsenal_catalog_update_runner.arsenal_session_lifecycle, 'bind_session_identity', bind), \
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
    expected_session_key = arsenal_catalog_update_runner.arsenal_session_lifecycle.session_key_for_run('catalog-run-1')
    assert result['session_key'] == expected_session_key
    assert request['account_id'] == ''
    assert request['session_id'] == expected_session_key
    assert request['message_id'] == 'arsenal-catalog:catalog-run-1'
    assert request['payload']['task_type'] == 'arsenal_catalog_update_dispatch'
    assert 'persistent_session_key' not in request['payload']
    assert 'model' not in request['payload']


def test_mcp_client_resolves_active_account_when_host_state_is_absent() -> None:
    calls: list[tuple[str, dict]] = []

    def call(tool_name: str, arguments: dict, **_kwargs) -> dict:
        calls.append((tool_name, dict(arguments)))
        if tool_name == 'air.runtime_status':
            return {'account_id': '10001', 'account_ready': True}
        return {'task_id': 'air-task-1'}

    with patch.object(air_mcp_client, 'call_tool', call):
        result = air_mcp_client.submit_model_task(
            {'task_type': 'chat'}, account_id='', session_id='business:test',
            scene='private', user_id='20002', message_id='message-1',
        )

    assert result['task_id'] == 'air-task-1'
    assert calls[0] == ('air.runtime_status', {})
    assert calls[1][0] == 'air.task.submit'
    assert calls[1][1]['account_id'] == '10001'


def test_mcp_client_does_not_replay_a_definitive_tool_rejection() -> None:
    calls: list[str] = []

    def reject(tool_name: str, _arguments: dict, **_kwargs) -> dict:
        calls.append(tool_name)
        raise air_mcp_client.AirMcpToolRejected('attachment unavailable')

    with patch.object(air_mcp_client, 'call_tool', reject):
        try:
            air_mcp_client.submit_model_task(
                {'task_type': 'chat'}, account_id='10001', session_id='business:test',
                scene='private', user_id='20002', message_id='message-1',
            )
        except air_mcp_client.AirMcpToolRejected as exc:
            assert 'attachment unavailable' in str(exc)
        else:
            raise AssertionError('definitive MCP rejection must be surfaced')

    assert calls == ['air.task.submit']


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
        assert 'enqueue_business_dispatch' not in source
