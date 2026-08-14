from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from qq_agent_service.app import openclaw_persistent_backend as b


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        session_map = Path(tmp) / 'openclaw_sessions.json'
        conversations = Path(tmp) / 'conversations.json'
        log_path = Path(tmp) / 'qqagent.log'
        with patch.object(b, 'SESSION_MAP_PATH', session_map), patch.object(b, 'CONVERSATIONS_PATH', conversations), patch.object(b, 'LOG_PATH', log_path):
            conv = b.build_conversation_id('', '534612161')
            first = b._session_key_for_conversation(conv, '', '534612161')
            reset = b._reset_local_conversation(conv)
            second = b._session_key_for_conversation(conv, '', '534612161')
            assert reset['local_session_mapping_replaced'] is True
            assert first != second, (first, second)
            assert second.startswith('agent:qqmanageragent:conv:')
            stale = b.build_conversation_id('1072756612', '')
            session_map.write_text(
                '{"group:1072756612":{"session_key":"agent:qqmanageragent:conv:stale","qqma_session_contract_generation":"old"}}',
                encoding='utf-8',
            )
            refreshed = b._session_key_for_conversation(stale, '1072756612', '')
            assert refreshed != 'agent:qqmanageragent:conv:stale'
            assert refreshed == b._session_key_for_conversation(stale, '1072756612', '')

        openclaw_sessions = Path(tmp) / 'qqmanageragent-sessions.json'
        cfg = {
            'group_session_model_overrides': {
                '1138387946': {'provider': 'openai', 'model': 'gpt-5.4-mini'},
            },
        }
        with patch.object(b, 'OPENCLAW_QQMA_SESSIONS_PATH', openclaw_sessions):
            assert b._pin_configured_group_session_model(
                'agent:qqmanageragent:conv:target',
                '1138387946',
                '',
                cfg,
            ) is True
            assert b._pin_configured_group_session_model(
                'agent:qqmanageragent:conv:other',
                '1072756612',
                '',
                cfg,
            ) is False
            assert b._pin_configured_group_session_model(
                'agent:qqmanageragent:conv:recharge',
                '1138387946',
                'recharge',
                cfg,
            ) is False

        session_store = json.loads(openclaw_sessions.read_text(encoding='utf-8'))
        target = session_store['agent:qqmanageragent:conv:target']
        assert target['modelOverride'] == 'gpt-5.4-mini'
        assert target['providerOverride'] == 'openai'
        assert 'agent:qqmanageragent:conv:other' not in session_store
        assert 'agent:qqmanageragent:conv:recharge' not in session_store
    print('OK: OpenClaw session reset creates a fresh session key')


if __name__ == '__main__':
    main()
