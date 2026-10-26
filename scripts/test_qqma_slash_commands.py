from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[1]
SERVICE_ROOT = ROOT / 'qq_agent_service'
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qqa_plugin_sdk import PluginContext
from qqa_core import control_reservations
from plugins.qqma_session_control import runtime
from plugins.qqma_session_control.plugin import QQMA_SESSION_CONTROL_OPERATION, QQMASessionControlPlugin
from app import main as main_runtime
from qq_agent_service.app import router


def _decision(*, scene: str = 'private', user_id: str = '534612161', group_id: str = '', content: str, message_id: str = 'm-command') -> dict:
    plugin = QQMASessionControlPlugin()
    result = plugin.on_message(PluginContext.from_legacy('', {
        '_qqa_internal_operation': QQMA_SESSION_CONTROL_OPERATION,
        '_qqa_internal_payload': {
            'scene': scene,
            'user_id': user_id,
            'group_id': group_id,
            'content': content,
            'message_id': message_id,
            'transport': 'snowluma',
        },
    }))
    decision = result.payload.get('decision') if isinstance(result.payload, dict) else None
    assert isinstance(decision, dict)
    return decision


def test_registered_commands_and_stop_alias() -> None:
    expected = {'/reset', '/new', '/models', '/status', '/stop', '/restart'}
    assert expected <= runtime.SLASH_COMMANDS
    with (
        patch.object(runtime, 'is_system_master', return_value=True),
        patch.object(runtime, '_stop_current_session', return_value='STOPPED') as stop,
    ):
        decision = _decision(content='/stop@qqbot', message_id='m-stop')
    assert decision == {'outcome': 'handled', 'reply': 'STOPPED', 'reason': 'stop'}
    stop.assert_called_once_with('private', '534612161', '')


def test_non_master_command_is_consumed_without_execution() -> None:
    with (
        patch.object(runtime, 'is_system_master', return_value=False),
        patch.object(runtime, '_stop_current_session') as stop,
    ):
        decision = _decision(scene='group', user_id='other-user', group_id='group-1', content='/stop')
    assert decision['outcome'] == 'handled'
    assert decision['reason'] == 'master_required'
    assert '仅限' in decision['reply']
    stop.assert_not_called()


def test_reset_resets_the_current_session_without_rotation() -> None:
    with (
        patch.object(runtime, 'is_system_master', return_value=True),
        patch.object(runtime, '_reset_current_conversation', return_value={'ok': True, 'remote_session_reset': True}) as reset,
        patch.object(runtime, '_rotate_session') as rotate,
    ):
        decision = _decision(scene='group', group_id='group-1', content='/reset@qqbot', message_id='m-reset')
    assert decision['outcome'] == 'handled'
    assert decision['reason'] == 'reset'
    assert '已重置' in decision['reply']
    reset.assert_called_once_with('group:group-1', 'group-1', '534612161')
    rotate.assert_not_called()


def test_new_keeps_the_session_rotation_semantics() -> None:
    with (
        patch.object(runtime, 'is_system_master', return_value=True),
        patch.object(runtime, '_rotate_session', return_value=('old-session', 'new-session')) as rotate,
        patch.object(runtime, '_reset_current_conversation') as reset,
    ):
        decision = _decision(content='/new', message_id='m-new')
    assert decision['outcome'] == 'handled'
    assert decision['reason'] == 'new'
    assert '新: new-session' in decision['reply']
    rotate.assert_called_once_with('private', '534612161', '')
    reset.assert_not_called()


def test_rotate_session_delegates_to_canonical_backend_owner() -> None:
    with patch.object(runtime, 'rotate_conversation_session', return_value=('old-session', 'new-session')) as rotate:
        assert runtime._rotate_session('private', '534612161', '') == ('old-session', 'new-session')
    rotate.assert_called_once_with('private', '534612161', '', '', reset_reason='qqma_slash_new')


def test_models_command_lists_configured_candidates() -> None:
    with (
        patch.object(runtime, 'is_system_master', return_value=True),
        patch.object(runtime, '_available_models', return_value=['provider/model-a', 'provider/model-b']),
        patch.object(runtime, '_store_pending_models', return_value=int(time.time()) + 60) as store,
    ):
        decision = _decision(content='/models')
    assert decision['outcome'] == 'handled'
    assert decision['reason'] == 'models'
    assert '1. provider/model-a' in decision['reply']
    assert '2. provider/model-b' in decision['reply']
    store.assert_called_once()
    assert decision['reservation']['tokens'][:3] == ['0', '1', '2']
    assert decision['reservation']['expires_at'] > int(time.time())


def test_status_command_uses_current_session_status() -> None:
    with (
        patch.object(runtime, 'is_system_master', return_value=True),
        patch.object(runtime, '_status_reply', return_value='SESSION_STATUS') as status,
    ):
        decision = _decision(scene='group', group_id='group-1', content='/status')
    assert decision == {'outcome': 'handled', 'reply': 'SESSION_STATUS', 'reason': 'status'}
    status.assert_called_once_with('group', '534612161', 'group-1')


def test_status_prefers_realtime_gateway_model_over_local_pin() -> None:
    gateway_response = {'messages': [{'role': 'user', 'content': 'hello'}, {'role': 'assistant', 'provider': 'openai', 'model': 'gpt-5.6-terra'}]}
    with (
        patch.object(runtime, '_current_session_key', return_value='agent:qqmanageragent:conv:test'),
        patch.object(runtime, '_read_json', return_value={'agent:qqmanageragent:conv:test': {'modelOverride': 'openai/gpt-5.5'}}),
        patch.object(runtime, 'current_qqma_primary_model', return_value='openai/gpt-5.6-terra'),
        patch.object(runtime, '_available_models', return_value=[]),
        patch.object(runtime, '_probe_worker_health', return_value={'status': 'ok', 'gateway_client_ready': True}),
        patch.object(runtime.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=json.dumps(gateway_response))),
    ):
        reply = runtime._status_reply('private', '534612161', '')
    assert '当前会话实时模型: openai/gpt-5.6-terra' in reply
    assert 'openai/gpt-5.5' not in reply


def test_status_falls_back_to_local_pin_when_gateway_lookup_fails() -> None:
    with (
        patch.object(runtime, '_current_session_key', return_value='agent:qqmanageragent:conv:test'),
        patch.object(runtime, '_read_json', return_value={'agent:qqmanageragent:conv:test': {'modelOverride': 'openai/gpt-5.5'}}),
        patch.object(runtime, 'current_qqma_primary_model', return_value='openai/gpt-5.6-terra'),
        patch.object(runtime, '_available_models', return_value=[]),
        patch.object(runtime, '_probe_worker_health', return_value={'status': 'ok', 'gateway_client_ready': True}),
        patch.object(runtime.subprocess, 'run', return_value=SimpleNamespace(returncode=1, stdout='{}')),
    ):
        reply = runtime._status_reply('private', '534612161', '')
    assert '当前会话实时模型: openai/gpt-5.5' in reply


def test_pending_model_selection_updates_agent_default() -> None:
    pending = {'models': ['openai/gpt-5.6-terra', 'openai/gpt-5.6-luna']}
    with (
        patch.object(runtime, 'is_system_master', return_value=True),
        patch.object(runtime, '_pop_pending_models', return_value=pending),
        patch.object(runtime, '_current_session_key', return_value='session-key'),
        patch.object(runtime, '_set_session_model', return_value=(True, '已触发 Gateway 重启喵。')) as switch,
    ):
        decision = _decision(scene='group', group_id='group-1', content='2')
    assert decision['outcome'] == 'handled'
    assert decision['reason'] == 'pending_model_selection'
    assert 'QQMA 默认模型' in decision['reply']
    assert 'openai/gpt-5.6-luna' in decision['reply']
    switch.assert_called_once_with('session-key', 'openai/gpt-5.6-luna')


def test_unrecognized_ordinary_content_passes() -> None:
    assert _decision(content='/not-a-session-command') == {'outcome': 'pass'}
    assert _decision(content='普通问题') == {'outcome': 'pass'}


def test_router_dispatches_plugin_before_normal_agent_route_and_fails_closed() -> None:
    with patch.object(router, '_request_plugin_decision', return_value={'outcome': 'handled', 'reply': 'STATUS_OK', 'reason': 'status'}) as dispatch:
        reply, events = router.handle_message(scene='private', user_id='534612161', group_id='', content='/status', message_id='m-status')
    assert reply == 'STATUS_OK'
    assert any(event.get('event_type') == 'qqma_session_control_handled' for event in events)
    dispatch.assert_called_once()
    with patch.object(router, '_request_plugin_decision', return_value={'outcome': 'failed', 'error': 'session_control_execution_failed'}):
        reply, events = router.handle_message(scene='private', user_id='534612161', group_id='', content='/reset', message_id='m-reset-fail')
    assert reply == '会话控制暂不可用，请稍后重试喵。'
    assert any(event.get('event_type') == 'qqma_session_control_handled' for event in events)


def _reservation_state() -> tuple[tempfile.TemporaryDirectory[str], object]:
    temporary = tempfile.TemporaryDirectory()
    original = control_reservations._STATE_PATH
    control_reservations._STATE_PATH = Path(temporary.name) / 'plugin_control_reservations.json'
    return temporary, original


def test_pending_selection_reservation_fails_closed_without_reimplementing_plugin_grammar() -> None:
    temporary, original = _reservation_state()
    identity = {
        'plugin': 'qqma_session_control', 'transport': 'snowluma', 'scene': 'group',
        'user_id': '534612161', 'group_id': 'group-1',
    }
    try:
        assert control_reservations.record({'tokens': ['2', '99'], 'expires_at': int(time.time()) + 60}, **identity)
        failure_receipts = (None, {'outcome': 'failed', 'error': 'session_control_execution_failed'}, {'unexpected': 'receipt'})
        for failure_receipt in failure_receipts:
            with patch.object(router, '_request_plugin_decision', return_value=failure_receipt):
                failed = router._qqma_session_control_decision(content='2', message_id='reserved-unavailable', **{key: value for key, value in identity.items() if key != 'plugin'})
            assert failed == {'outcome': 'failed', 'error': 'session_control_unavailable'}
        with patch.object(router, '_request_plugin_decision', return_value=None):
            ordinary = router._qqma_session_control_decision(content='普通问题', message_id='ordinary', **{key: value for key, value in identity.items() if key != 'plugin'})
            other_group = router._qqma_session_control_decision(content='2', message_id='other-group', scene='group', user_id='534612161', group_id='group-2', transport='snowluma')
        assert ordinary is None
        assert other_group is None
        with patch.object(router, '_request_plugin_decision', return_value={'outcome': 'handled', 'reply': 'MODEL_SWITCHED', 'reason': 'pending_model_selection'}):
            handled = router._qqma_session_control_decision(content='2', message_id='reserved-success', **{key: value for key, value in identity.items() if key != 'plugin'})
        assert handled == {'outcome': 'handled', 'reply': 'MODEL_SWITCHED', 'reason': 'pending_model_selection'}
        with patch.object(router, '_request_plugin_decision', return_value=None):
            assert router._qqma_session_control_decision(content='2', message_id='cleared', **{key: value for key, value in identity.items() if key != 'plugin'}) is None
        assert control_reservations.record({'tokens': ['7'], 'expires_at': 101}, **identity, now=100)
        assert not control_reservations.matches('7', **identity, now=102)
    finally:
        control_reservations._STATE_PATH = original
        temporary.cleanup()


def test_history_ingress_reservation_is_stable_across_the_router_transport_seam() -> None:
    temporary, original = _reservation_state()
    descriptor = {'tokens': ['2'], 'expires_at': int(time.time()) + 60}
    try:
        with patch.object(main_runtime, '_named_plugin_mapping_decision', return_value={
            'outcome': 'handled', 'reply': 'PICK_MODEL', 'reason': 'models', 'reservation': descriptor,
        }):
            opened = main_runtime._qqma_session_control_decision(
                scene='group', user_id='534612161', group_id='group-history', content='/models',
                message_id='history-models', transport='snowluma_history',
            )
        assert opened == {'outcome': 'handled', 'reply': 'PICK_MODEL', 'reason': 'models'}
        with patch.object(router, '_request_plugin_decision', return_value=None):
            blocked = router._qqma_session_control_decision(
                scene='group', user_id='534612161', group_id='group-history', content='2',
                message_id='router-choice', transport='snowluma',
            )
        assert blocked == {'outcome': 'failed', 'error': 'session_control_unavailable'}
        with patch.object(router, '_request_plugin_decision', return_value={
            'outcome': 'handled', 'reply': 'SWITCHED', 'reason': 'pending_model_selection',
        }):
            completed = router._qqma_session_control_decision(
                scene='group', user_id='534612161', group_id='group-history', content='2',
                message_id='router-choice-success', transport='snowluma',
            )
        assert completed == {'outcome': 'handled', 'reply': 'SWITCHED', 'reason': 'pending_model_selection'}
        with patch.object(router, '_request_plugin_decision', return_value=None):
            assert router._qqma_session_control_decision(
                scene='group', user_id='534612161', group_id='group-history', content='2',
                message_id='router-choice-cleared', transport='snowluma',
            ) is None
    finally:
        control_reservations._STATE_PATH = original
        temporary.cleanup()


def test_snowluma_non_mentioned_reserved_selection_fails_closed_when_plugin_is_unavailable() -> None:
    temporary, original = _reservation_state()
    sent: list[tuple] = []
    originals = {
        'auth_enabled': main_runtime.SNOWLUMA_CFG['snowluma']['auth']['enabled'],
        'account': main_runtime.validate_snowluma_inbound_account,
        'maintenance': main_runtime._join_workflows_maintain_state,
        'group_gate': main_runtime.group_message_access_decision,
        'gate': main_runtime._message_user_reception_gate,
        'dedupe': main_runtime.should_suppress_duplicate_inbound,
        'dispatch': main_runtime._named_plugin_mapping_decision,
        'capture': main_runtime._capture_group_memory,
        'moderation': main_runtime._moderation_group_recall_policy,
        'send_group': main_runtime.send_group_text,
        'audit': main_runtime.audit,
    }
    identity = {'plugin': 'qqma_session_control', 'transport': 'snowluma', 'scene': 'group', 'user_id': '534612161', 'group_id': '111840729'}
    try:
        assert control_reservations.record({'tokens': ['2'], 'expires_at': int(time.time()) + 60}, **identity)
        main_runtime.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = False
        main_runtime.validate_snowluma_inbound_account = lambda _self_id: (True, '', {'generation': 1})
        main_runtime._join_workflows_maintain_state = lambda: True
        main_runtime.group_message_access_decision = lambda _group_id: (True, '')
        main_runtime._message_user_reception_gate = lambda _user_id: (True, '')
        main_runtime.should_suppress_duplicate_inbound = lambda **_kwargs: False
        main_runtime._named_plugin_mapping_decision = lambda *_args, **_kwargs: None
        main_runtime._capture_group_memory = lambda *_args, **_kwargs: True
        main_runtime._moderation_group_recall_policy = lambda _payload: None
        main_runtime.send_group_text = lambda *args, **kwargs: sent.append((args, kwargs))
        main_runtime.audit = lambda *_args, **_kwargs: None
        response = TestClient(main_runtime.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'message', 'message_type': 'group', 'group_id': 111840729, 'user_id': 534612161,
            'self_id': 2267236706, 'message_id': 'reserved-main-entry', 'time': int(time.time()),
            'raw_message': '2', 'message': [{'type': 'text', 'data': {'text': '2'}}],
            'sender': {'nickname': 'Leon'},
        })
        assert response.status_code == 200, response.text
        assert response.json() == {'accepted': True, 'handled': True, 'reason': 'qqma_session_control'}, response.json()
        assert sent and sent[0][0][1] == '会话控制暂不可用，请稍后重试喵。'
    finally:
        main_runtime.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = originals['auth_enabled']
        main_runtime.validate_snowluma_inbound_account = originals['account']
        main_runtime._join_workflows_maintain_state = originals['maintenance']
        main_runtime.group_message_access_decision = originals['group_gate']
        main_runtime._message_user_reception_gate = originals['gate']
        main_runtime.should_suppress_duplicate_inbound = originals['dedupe']
        main_runtime._named_plugin_mapping_decision = originals['dispatch']
        main_runtime._capture_group_memory = originals['capture']
        main_runtime._moderation_group_recall_policy = originals['moderation']
        main_runtime.send_group_text = originals['send_group']
        main_runtime.audit = originals['audit']
        control_reservations._STATE_PATH = original
        temporary.cleanup()
def test_snowluma_non_mentioned_group_entry_uses_the_same_plugin_receipt() -> None:
    sent: list[tuple] = []
    originals = {
        'auth_enabled': main_runtime.SNOWLUMA_CFG['snowluma']['auth']['enabled'],
        'account': main_runtime.validate_snowluma_inbound_account,
        'maintenance': main_runtime._join_workflows_maintain_state,
        'group_gate': main_runtime.group_message_access_decision,
        'gate': main_runtime._message_user_reception_gate,
        'dedupe': main_runtime.should_suppress_duplicate_inbound,
        'control': main_runtime._qqma_session_control_decision,
        'capture': main_runtime._capture_group_memory,
        'moderation': main_runtime._moderation_group_recall_policy,
        'send_group': main_runtime.send_group_text,
        'audit': main_runtime.audit,
    }
    try:
        main_runtime.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = False
        main_runtime.validate_snowluma_inbound_account = lambda _self_id: (True, '', {'generation': 1})
        main_runtime._join_workflows_maintain_state = lambda: True
        main_runtime.group_message_access_decision = lambda _group_id: (True, '')
        main_runtime._message_user_reception_gate = lambda _user_id: (True, '')
        main_runtime.should_suppress_duplicate_inbound = lambda **_kwargs: False
        main_runtime._qqma_session_control_decision = lambda **_kwargs: {
            'outcome': 'handled', 'reply': 'PLUGIN_STATUS', 'reason': 'status',
        }
        main_runtime._capture_group_memory = lambda *_args, **_kwargs: True
        main_runtime._moderation_group_recall_policy = lambda _payload: None
        main_runtime.send_group_text = lambda *args, **kwargs: sent.append((args, kwargs))
        main_runtime.audit = lambda *_args, **_kwargs: None
        response = TestClient(main_runtime.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'message', 'message_type': 'group', 'group_id': 111840729, 'user_id': 534612161,
            'self_id': 2267236706, 'message_id': 'slash-main-entry', 'time': int(time.time()),
            'raw_message': '/status', 'message': [{'type': 'text', 'data': {'text': '/status'}}],
            'sender': {'nickname': 'Leon'},
        })
        assert response.status_code == 200, response.text
        assert response.json() == {'accepted': True, 'handled': True, 'reason': 'qqma_session_control'}, response.json()
        assert sent and sent[0][0][1] == 'PLUGIN_STATUS'
        assert sent[0][1]['source'] == 'qqma_session_control_non_at'
    finally:
        main_runtime.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = originals['auth_enabled']
        main_runtime.validate_snowluma_inbound_account = originals['account']
        main_runtime._join_workflows_maintain_state = originals['maintenance']
        main_runtime.group_message_access_decision = originals['group_gate']
        main_runtime._message_user_reception_gate = originals['gate']
        main_runtime.should_suppress_duplicate_inbound = originals['dedupe']
        main_runtime._qqma_session_control_decision = originals['control']
        main_runtime._capture_group_memory = originals['capture']
        main_runtime._moderation_group_recall_policy = originals['moderation']
        main_runtime.send_group_text = originals['send_group']
        main_runtime.audit = originals['audit']
def test_core_has_no_slash_command_owner_or_import() -> None:
    main_source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    router_source = (SERVICE_ROOT / 'app/router.py').read_text(encoding='utf-8')
    worker_source = (SERVICE_ROOT / 'node_helpers/openclaw_gateway_worker_server.js').read_text(encoding='utf-8')
    assert not (SERVICE_ROOT / 'app/qqma_slash_commands.py').exists()
    for source in (main_source, router_source):
        assert 'qqma_slash_commands' not in source
        assert 'maybe_handle_slash_command' not in source
        assert 'qqma_session_control.handle_command.v1' in source
        assert 'qqma_slash_pending.json' not in source
        assert r'\\d{1,2}' not in source
    assert "req.url === '/abort'" in worker_source
    assert "callInternalGateway('chat.abort'" in worker_source


def main() -> None:
    test_registered_commands_and_stop_alias()
    test_non_master_command_is_consumed_without_execution()
    test_reset_resets_the_current_session_without_rotation()
    test_new_keeps_the_session_rotation_semantics()
    test_rotate_session_delegates_to_canonical_backend_owner()
    test_models_command_lists_configured_candidates()
    test_status_command_uses_current_session_status()
    test_status_prefers_realtime_gateway_model_over_local_pin()
    test_status_falls_back_to_local_pin_when_gateway_lookup_fails()
    test_pending_model_selection_updates_agent_default()
    test_unrecognized_ordinary_content_passes()
    test_router_dispatches_plugin_before_normal_agent_route_and_fails_closed()
    test_pending_selection_reservation_fails_closed_without_reimplementing_plugin_grammar()
    test_history_ingress_reservation_is_stable_across_the_router_transport_seam()
    test_snowluma_non_mentioned_reserved_selection_fails_closed_when_plugin_is_unavailable()
    test_snowluma_non_mentioned_group_entry_uses_the_same_plugin_receipt()
    test_core_has_no_slash_command_owner_or_import()
    print('qqma session-control plugin tests: 17/17 passed')


if __name__ == '__main__':
    main()
