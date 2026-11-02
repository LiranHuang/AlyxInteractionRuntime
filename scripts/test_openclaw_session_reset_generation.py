from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from alyx_interaction_runtime.app import openclaw_persistent_backend as b
from alyx_interaction_runtime.app import qqma_session_routes as routes


def main() -> None:
    active_agent_id = b.get_active_chat_agent_id()
    active_prefix = f'agent:{active_agent_id}:qqbot:'
    with tempfile.TemporaryDirectory() as tmp:
        session_map = Path(tmp) / 'openclaw_sessions.json'
        conversations = Path(tmp) / 'conversations.json'
        log_path = Path(tmp) / 'alyx.log'
        routes_path = Path(tmp) / 'qqma_session_routes.json'
        with patch.object(b, 'SESSION_MAP_PATH', session_map), patch.object(b, 'CONVERSATIONS_PATH', conversations), patch.object(b, 'LOG_PATH', log_path), patch.object(routes, 'ROUTES_PATH', routes_path):
            conv = b.build_conversation_id('', '534612161')
            first = b._session_key_for_conversation(conv, '', '534612161')
            conversations.write_text(json.dumps({conv: {'turns': ['old turn']}}), encoding='utf-8')
            with patch.object(b, 'reset_session', return_value={'ok': True, 'key': first}) as remote_reset:
                reset = b._reset_current_conversation(conv, '', '534612161')
            second = b._session_key_for_conversation(conv, '', '534612161')
            assert reset['ok'] is True
            assert reset['remote_session_reset'] is True
            assert reset['local_conversation_deleted'] is True
            assert first == second, (first, second)
            remote_reset.assert_called_once_with(first, agent_id=active_agent_id)
            assert conv not in json.loads(conversations.read_text(encoding='utf-8'))

            old_session, new_session = b.rotate_conversation_session('private', '534612161', '')
            assert old_session == first
            assert new_session != old_session
            assert b._session_key_for_conversation(conv, '', '534612161') == new_session
            rotated_direct = json.loads(session_map.read_text(encoding='utf-8'))[conv]
            route = json.loads(routes_path.read_text(encoding='utf-8'))[conv]
            assert rotated_direct['session_key'] == new_session
            assert rotated_direct['active_agent_id'] == active_agent_id
            assert rotated_direct['qqma_session_contract_generation'] == b.QQMA_SESSION_CONTRACT_GENERATION
            assert route['session_id'] == new_session
            assert route['qqma_response_session_id'] == new_session
            assert route['active_run_ids'] == []
            assert route['qqma_poll_active'] is False

            # A historical slash rotation could leave the map on a later key
            # while the mirror route still observed an older one.  The next
            # inbound resolution must repair that split before worker submit.
            route.update({
                'session_id': old_session,
                'qqma_response_session_id': 'agent:qqmanageragent:qqbot:direct:534612161:reset:stale',
                'active_run_ids': ['old-run'],
                'qqma_poll_active': True,
                'qqma_poll_state': 'pending',
            })
            routes_path.write_text(json.dumps({conv: route}), encoding='utf-8')
            assert b._session_key_for_conversation(conv, '', '534612161') == new_session
            repaired_route = json.loads(routes_path.read_text(encoding='utf-8'))[conv]
            assert repaired_route['session_id'] == new_session
            assert repaired_route['qqma_response_session_id'] == new_session
            assert repaired_route['active_run_ids'] == []
            assert repaired_route['qqma_poll_active'] is False

            group_id = '1072756612'
            normal_group = b.build_conversation_id(group_id, '')
            normal_session = b._session_key_for_conversation(normal_group, group_id, '')
            routes.activate_route_polling(
                scene='group', group_id=group_id, user_id='', session_id=normal_session, run_id='normal-run'
            )
            b._session_key_for_conversation(
                b.build_conversation_id(group_id, '', 'recharge'), group_id, '', 'recharge'
            )
            b._session_key_for_conversation(
                b.build_conversation_id(group_id, '', 'arsenal_catalog_update'), group_id, '', 'arsenal_catalog_update'
            )
            normal_route = json.loads(routes_path.read_text(encoding='utf-8'))[f'group:{group_id}']
            assert normal_route['session_id'] == normal_session
            assert normal_route['qqma_response_session_id'] == normal_session
            assert normal_route['active_run_ids'] == ['normal-run']
            assert normal_route['qqma_poll_active'] is True

            conversations.write_text(json.dumps({conv: {'turns': ['must remain on reset failure']}}), encoding='utf-8')
            with patch.object(b, 'reset_session', side_effect=RuntimeError('gateway unavailable')):
                failed = b._reset_current_conversation(conv, '', '534612161')
            assert failed['ok'] is False
            assert b._session_key_for_conversation(conv, '', '534612161') == new_session
            assert conv in json.loads(conversations.read_text(encoding='utf-8'))
            stale = b.build_conversation_id('1072756612', '')
            session_map.write_text(
                json.dumps({
                    stale: {
                        'session_key': 'agent:inactive:conv:stale',
                        'qqma_session_contract_generation': b.QQMA_SESSION_CONTRACT_GENERATION,
                    },
                }),
                encoding='utf-8',
            )
            refreshed = b._session_key_for_conversation(stale, '1072756612', '')
            assert refreshed != 'agent:inactive:conv:stale'
            assert refreshed.startswith(active_prefix)
            with patch.object(b, '_write_json', side_effect=AssertionError('valid session reuse must not rewrite mapping')):
                assert refreshed == b._session_key_for_conversation(stale, '1072756612', '')
            rotated = json.loads(session_map.read_text(encoding='utf-8'))[stale]
            assert rotated['reset_reason'] == 'active_agent_changed'
            assert rotated['active_agent_id'] == active_agent_id

        openclaw_sessions = Path(tmp) / f'{active_agent_id}-sessions.json'
        cfg = {
            'group_session_model_overrides': {
                '1138387946': {'provider': 'openai', 'model': 'gpt-5.6-luna'},
            },
        }
        with patch.object(b, 'OPENCLAW_QQMA_SESSIONS_PATH', openclaw_sessions):
            assert b._pin_configured_group_session_model(
                f'{active_prefix}target',
                '1138387946',
                '',
                cfg,
            ) is True
            assert b._pin_configured_group_session_model(
                f'{active_prefix}other',
                '1072756612',
                '',
                cfg,
            ) is False
            assert b._pin_configured_group_session_model(
                f'{active_prefix}recharge',
                '1138387946',
                'recharge',
                cfg,
            ) is False

        session_store = json.loads(openclaw_sessions.read_text(encoding='utf-8'))
        target = session_store[f'{active_prefix}target']
        assert target['modelOverride'] == 'openai/gpt-5.6-luna'
        assert target['providerOverride'] == 'openai'
        assert f'{active_prefix}other' not in session_store
        assert f'{active_prefix}recharge' not in session_store
    print('OK: OpenClaw session reset preserves the current session key')


if __name__ == '__main__':
    main()
