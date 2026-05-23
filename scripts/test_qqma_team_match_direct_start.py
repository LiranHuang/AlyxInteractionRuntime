#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qq_agent_service.app import openclaw_persistent_backend
from qq_agent_service.skills import team_match
import scripts.qqma_team_match_tool as tool


def _reset_state(tmp: Path, sent: list[dict]) -> None:
    team_match.STATE_DIR = tmp
    team_match.PENDING_CONFIRM_PATH = tmp / 'pending_confirm.json'
    team_match.ACTIVE_REQUESTS_PATH = tmp / 'active_requests.json'
    team_match.PASSIVE_CANDIDATES_PATH = tmp / 'passive_candidates.json'
    team_match.SEEN_MESSAGES_PATH = tmp / 'seen_messages.json'
    team_match.MATCH_HISTORY_PATH = tmp / 'match_history.jsonl'
    team_match.TICK_LOCK_PATH = tmp / 'tick.lock'
    team_match.TEAM_MATCH_LOCK_PATH = tmp / 'team_match.lock'
    team_match.TICK_STATUS_PATH = tmp / 'tick_status.json'
    team_match.OUTBOUND_DEDUPE_PATH = tmp / 'outbound_dedupe.json'
    team_match.LOG_PATH = tmp / 'qqagent.log'
    team_match._cfg = lambda: {'enabled': True, 'request_ttl_minutes': 30, 'invite_interval_minutes': 3, 'max_invites_per_request': 5}  # type: ignore[method-assign]
    team_match._enabled_for_group = lambda group_id: bool(group_id)  # type: ignore[method-assign]
    team_match._allowed_groups = lambda: {'g1'}  # type: ignore[method-assign]
    team_match._send_group_text = lambda group_id, text, mention_user_ids=None, **kw: sent.append({'group_id': group_id, 'text': text, 'mention_user_ids': mention_user_ids or [], **kw}) or True  # type: ignore[method-assign]


def test_direct_start_bypasses_trigger_keyword_requirement() -> None:
    sent: list[dict] = []
    with tempfile.TemporaryDirectory() as d:
        _reset_state(Path(d), sent)
        result = team_match.start_matching_direct('那就帮他开一个排位10级的组队', {
            'scene': 'group',
            'group_id': 'g1',
            'user_id': 'u1',
            'message_id': 'm1',
            'sender_card': 'A团 Leon',
            'dry_run': False,
            'source': 'qqma_team_match_tool',
        })
        assert result['handled'] is True
        assert result['action'] == 'direct_started'
        active = team_match._load_active()
        row = active['g1:u1']
        assert row['user_id'] == 'u1'
        assert row['preferred_mode'] == '排位模式'
        assert row['preferred_tier'] == '10级'
        assert row['legion_code'] == 'A团'
        assert sent and sent[0]['send_source'] == 'qqma_direct_start'
        assert '已开始帮你匹配队友喵' in sent[0]['text']


def test_helper_script_action_start_matching_uses_direct_entrypoint() -> None:
    sent: list[dict] = []
    with tempfile.TemporaryDirectory() as d:
        _reset_state(Path(d), sent)
        payload = {'action': 'start_matching', 'group_id': 'g1', 'user_id': 'u2', 'content': '手动拉起娱乐8级组队', 'message_id': 'm2'}
        stdout = io.StringIO()
        with patch('sys.stdin', io.StringIO(json.dumps(payload, ensure_ascii=False))), contextlib.redirect_stdout(stdout):
            code = tool.main()
        assert code == 0
        out = json.loads(stdout.getvalue())
        assert out['ok'] is True
        assert out['handled'] is True
        assert out['action'] == 'direct_started'
        assert team_match._load_active()['g1:u2']['preferred_mode'] == '娱乐模式'


def test_qqma_prompt_advertises_direct_start_interface() -> None:
    prompt = openclaw_persistent_backend._extra_system_prompt_for_payload({
        'task_type': 'chat',
        'group': {'group_id': 'g1'},
        'user': {'user_id': 'u1'},
    })
    assert 'action="start_matching"' in prompt
    assert 'do not tell the user to resend a trigger phrase' in prompt


if __name__ == '__main__':
    test_direct_start_bypasses_trigger_keyword_requirement()
    test_helper_script_action_start_matching_uses_direct_entrypoint()
    test_qqma_prompt_advertises_direct_start_interface()
    print('OK')
