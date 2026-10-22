from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from qq_agent_service.app import openclaw_persistent_backend as b


def main() -> None:
    active_agent_id = b.get_active_chat_agent_id()
    active_prefix = f'agent:{active_agent_id}:qqbot:'
    with tempfile.TemporaryDirectory() as tmp:
        session_map = Path(tmp) / 'openclaw_sessions.json'
        conversations = Path(tmp) / 'conversations.json'
        log_path = Path(tmp) / 'qqagent.log'
        with patch.object(b, 'SESSION_MAP_PATH', session_map), patch.object(b, 'CONVERSATIONS_PATH', conversations), patch.object(b, 'LOG_PATH', log_path), patch.object(b, 'upsert_route', lambda **_: {}):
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

            conversations.write_text(json.dumps({conv: {'turns': ['must remain on reset failure']}}), encoding='utf-8')
            with patch.object(b, 'reset_session', side_effect=RuntimeError('gateway unavailable')):
                failed = b._reset_current_conversation(conv, '', '534612161')
            assert failed['ok'] is False
            assert b._session_key_for_conversation(conv, '', '534612161') == first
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
