from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SERVICE_ROOT = ROOT / 'qq_agent_service'
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qq_agent_service.app import qqma_slash_commands as slash
from qq_agent_service.app import router


def test_registered_commands_and_stop_alias() -> None:
    expected = {'/reset', '/new', '/models', '/status', '/stop', '/restart'}
    assert expected <= slash.SLASH_COMMANDS
    with (
        patch.object(slash, 'is_system_master', return_value=True),
        patch.object(slash, '_stop_current_session', return_value='STOPPED') as stop,
    ):
        handled, reply = slash.maybe_handle_slash_command(
            scene='private',
            user_id='534612161',
            group_id='',
            content='/stop@qqbot',
            message_id='m-stop',
        )
    assert handled is True
    assert reply == 'STOPPED'
    stop.assert_called_once_with('private', '534612161', '')


def test_non_master_command_is_consumed_without_execution() -> None:
    with (
        patch.object(slash, 'is_system_master', return_value=False),
        patch.object(slash, '_stop_current_session') as stop,
    ):
        handled, reply = slash.maybe_handle_slash_command(
            scene='group',
            user_id='other-user',
            group_id='group-1',
            content='/stop',
        )
    assert handled is True
    assert '仅限' in reply
    stop.assert_not_called()


def test_reset_resets_the_current_session_without_rotation() -> None:
    with (
        patch.object(slash, 'is_system_master', return_value=True),
        patch.object(slash, '_reset_current_conversation', return_value={'ok': True, 'remote_session_reset': True}) as reset,
        patch.object(slash, '_rotate_session') as rotate,
    ):
        handled, reply = slash.maybe_handle_slash_command(
            scene='group',
            user_id='534612161',
            group_id='group-1',
            content='/reset@qqbot',
            message_id='m-reset',
        )
    assert handled is True
    assert '已重置' in reply
    reset.assert_called_once_with('group:group-1', 'group-1', '534612161')
    rotate.assert_not_called()


def test_new_keeps_the_session_rotation_semantics() -> None:
    with (
        patch.object(slash, 'is_system_master', return_value=True),
        patch.object(slash, '_rotate_session', return_value=('old-session', 'new-session')) as rotate,
        patch.object(slash, '_reset_current_conversation') as reset,
    ):
        handled, reply = slash.maybe_handle_slash_command(
            scene='private',
            user_id='534612161',
            group_id='',
            content='/new',
            message_id='m-new',
        )
    assert handled is True
    assert '新: new-session' in reply
    rotate.assert_called_once_with('private', '534612161', '')
    reset.assert_not_called()


def test_rotate_session_delegates_to_canonical_backend_owner() -> None:
    with patch.object(slash, 'rotate_conversation_session', return_value=('old-session', 'new-session')) as rotate:
        assert slash._rotate_session('private', '534612161', '') == ('old-session', 'new-session')
    rotate.assert_called_once_with('private', '534612161', '', '', reset_reason='qqma_slash_new')


def test_models_command_lists_configured_candidates() -> None:
    with (
        patch.object(slash, 'is_system_master', return_value=True),
        patch.object(slash, '_available_models', return_value=['provider/model-a', 'provider/model-b']),
        patch.object(slash, '_store_pending_models') as store,
    ):
        handled, reply = slash.maybe_handle_slash_command(
            scene='private',
            user_id='534612161',
            group_id='',
            content='/models',
        )
    assert handled is True
    assert '1. provider/model-a' in reply
    assert '2. provider/model-b' in reply
    store.assert_called_once()


def test_status_command_uses_current_session_status() -> None:
    with (
        patch.object(slash, 'is_system_master', return_value=True),
        patch.object(slash, '_status_reply', return_value='SESSION_STATUS') as status,
    ):
        handled, reply = slash.maybe_handle_slash_command(
            scene='group',
            user_id='534612161',
            group_id='group-1',
            content='/status',
        )
    assert handled is True
    assert reply == 'SESSION_STATUS'
    status.assert_called_once_with('group', '534612161', 'group-1')


def test_status_prefers_realtime_gateway_model_over_local_pin() -> None:
    gateway_response = {
        'messages': [
            {'role': 'user', 'content': 'hello'},
            {'role': 'assistant', 'provider': 'openai', 'model': 'gpt-5.6-terra'},
        ],
    }
    with (
        patch.object(slash, '_current_session_key', return_value='agent:qqmanageragent:conv:test'),
        patch.object(slash, '_read_json', return_value={'agent:qqmanageragent:conv:test': {'modelOverride': 'openai/gpt-5.5'}}),
        patch.object(slash, 'current_qqma_primary_model', return_value='openai/gpt-5.6-terra'),
        patch.object(slash, '_available_models', return_value=[]),
        patch.object(slash, '_probe_worker_health', return_value={'status': 'ok', 'gateway_client_ready': True}),
        patch.object(slash.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=json.dumps(gateway_response))),
    ):
        reply = slash._status_reply('private', '534612161', '')
    assert '当前会话实时模型: openai/gpt-5.6-terra' in reply
    assert 'openai/gpt-5.5' not in reply


def test_status_falls_back_to_local_pin_when_gateway_lookup_fails() -> None:
    with (
        patch.object(slash, '_current_session_key', return_value='agent:qqmanageragent:conv:test'),
        patch.object(slash, '_read_json', return_value={'agent:qqmanageragent:conv:test': {'modelOverride': 'openai/gpt-5.5'}}),
        patch.object(slash, 'current_qqma_primary_model', return_value='openai/gpt-5.6-terra'),
        patch.object(slash, '_available_models', return_value=[]),
        patch.object(slash, '_probe_worker_health', return_value={'status': 'ok', 'gateway_client_ready': True}),
        patch.object(slash.subprocess, 'run', return_value=SimpleNamespace(returncode=1, stdout='{}')),
    ):
        reply = slash._status_reply('private', '534612161', '')
    assert '当前会话实时模型: openai/gpt-5.5' in reply


def test_pending_model_selection_updates_agent_default() -> None:
    pending = {'models': ['openai/gpt-5.6-terra', 'openai/gpt-5.6-luna']}
    with (
        patch.object(slash, 'is_system_master', return_value=True),
        patch.object(slash, '_pop_pending_models', return_value=pending),
        patch.object(slash, '_current_session_key', return_value='session-key'),
        patch.object(slash, '_set_session_model', return_value=(True, '已触发 Gateway 重启喵。')) as switch,
    ):
        handled, reply = slash.maybe_handle_slash_command(
            scene='group',
            user_id='534612161',
            group_id='group-1',
            content='2',
        )
    assert handled is True
    assert 'QQMA 默认模型' in reply
    assert 'openai/gpt-5.6-luna' in reply
    switch.assert_called_once_with('session-key', 'openai/gpt-5.6-luna')


def test_router_dispatches_before_normal_agent_route() -> None:
    with patch.object(router, 'maybe_handle_slash_command', return_value=(True, 'STATUS_OK')) as dispatch:
        reply, events = router.handle_message(
            scene='private',
            user_id='534612161',
            group_id='',
            content='/status',
            message_id='m-status',
        )
    assert reply == 'STATUS_OK'
    assert any(event.get('event_type') == 'qqma_slash_command_handled' for event in events)
    dispatch.assert_called_once()


def test_non_at_and_abort_seams_are_registered() -> None:
    main_source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    worker_source = (SERVICE_ROOT / 'node_helpers/openclaw_gateway_worker_server.js').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.qqma_slash_commands import maybe_handle_slash_command' in main_source
    assert "reason': 'qqma_slash_command'" in main_source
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
    test_router_dispatches_before_normal_agent_route()
    test_non_at_and_abort_seams_are_registered()
    print('qqma slash command tests: 12/12 passed')


if __name__ == '__main__':
    main()
