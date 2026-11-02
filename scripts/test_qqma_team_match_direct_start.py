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

from alyx_interaction_runtime.app import openclaw_persistent_backend
from plugins.team_match import runtime as team_match
import scripts.qqma_team_match_tool as tool


ORIGINAL_SEND_GROUP_TEXT = team_match._send_group_text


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
    team_match.LOG_PATH = tmp / 'alyx.log'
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
        assert row['sender_card'] == 'A团 Leon'
        assert sent and sent[0]['send_source'] == 'qqma_direct_start'
        assert sent[0]['mention_user_ids'] == []
        assert sent[0]['text'].startswith('A团 Leon 已开始帮你匹配队友喵')
        assert '@u1' not in sent[0]['text']


def test_division_prefixed_team_request_starts_locally_with_division() -> None:
    sent: list[dict] = []
    with tempfile.TemporaryDirectory() as d:
        _reset_state(Path(d), sent)
        result = team_match.try_handle('v团组队', {
            'scene': 'group',
            'group_id': 'g1',
            'user_id': 'u-v',
            'message_id': 'm-v-team',
            'sender_card': 'V团Snow0wind0protects0you',
            'dry_run': False,
        })
        assert isinstance(result, dict)
        assert result['handled'] is True
        assert result['action'] == 'direct_started'
        active = team_match._load_active()
        row = active['g1:u-v']
        assert row['legion_code'] == 'V团'
        assert row['division'] == 'V团'
        assert sent and '分团：V团' in sent[0]['text']


def test_division_prefixed_team_request_is_keyword_for_observed_gate() -> None:
    with tempfile.TemporaryDirectory() as d:
        _reset_state(Path(d), [])
        assert team_match.is_team_match_keyword_message('v团组队', {
            'scene': 'group',
            'group_id': 'g1',
            'user_id': 'u-v',
            'message_id': 'm-v-team',
        }) is True


def test_invite_pages_use_sender_card_without_at_segments() -> None:
    sent: list[dict] = []
    with tempfile.TemporaryDirectory() as d:
        _reset_state(Path(d), sent)
        request = team_match._make_active_request('g1', 'u1', '排位模式', '10级', 'A团', now_iso='2026-05-24T00:00:00+00:00', sender_card='A团 Leon')
        text = team_match._active_invite_text(request)
        assert text.startswith('A团 Leon 正在找队友喵')
        assert '@u1' not in text
        assert team_match._send_group_text('g1', text, [], send_source='active_tick_invite', user_id='u1', state_key='g1:u1') is True
        assert sent[0]['mention_user_ids'] == []


def test_match_success_uses_at_segments_not_literal_at_text() -> None:
    captured: list[dict] = []
    old_send_group_segments = team_match.send_group_segments
    old_send_group_text = team_match._send_group_text
    try:
        team_match._send_group_text = ORIGINAL_SEND_GROUP_TEXT  # type: ignore[method-assign]
        team_match.send_group_segments = lambda group_id, segments, source='': captured.append({'group_id': group_id, 'segments': segments, 'source': source}) or {'success': True}  # type: ignore[method-assign]
        text = team_match._join_success_text({'preferred_mode': '排位模式', 'preferred_tier': '10级'}, 'u1', 'u2')
        assert '@u1' not in text and '@u2' not in text
        assert team_match._send_group_text('g1', text, ['u1', 'u2'], send_source='active_join') is True
    finally:
        team_match.send_group_segments = old_send_group_segments  # type: ignore[method-assign]
        team_match._send_group_text = old_send_group_text  # type: ignore[method-assign]
    assert [seg['type'] for seg in captured[0]['segments'][:3]] == ['at', 'text', 'at']
    assert captured[0]['segments'][0]['data']['qq'] == 'u1'
    assert captured[0]['segments'][2]['data']['qq'] == 'u2'
    text_segments = [seg['data']['text'] for seg in captured[0]['segments'] if seg['type'] == 'text']
    assert any('匹配成功喵' in text for text in text_segments)
    assert all('@u1' not in text and '@u2' not in text for text in text_segments)



def test_observed_non_at_join_command_routes_to_team_match_before_qqma() -> None:
    from alyx_interaction_runtime.app import router as app_router

    calls: list[tuple[str, str, dict]] = []

    def route(name: str, content: str, context: dict):
        calls.append((name, content, context))
        if context.get('_alyx_internal_operation') == 'team_match.keyword_classification.v1':
            return {'decision': {'keyword_hit': True}}
        return {'handled': True, 'action': 'active_join', 'reply': ''}

    with patch.object(app_router, '_route_named_plugin', side_effect=route), \
         patch.object(app_router, 'append_group_memory', lambda *args, **kwargs: None), \
         patch.object(app_router, '_record_user_seen', lambda *args, **kwargs: None), \
         patch.object(app_router, '_append_conversation_turn', lambda *args, **kwargs: None), \
         patch.object(app_router, '_submit_selected_observed_non_at', lambda **kwargs: (_ for _ in ()).throw(RuntimeError('QQMA should not own deterministic team-match commands'))):
        reply, events = app_router.handle_message(
            'group',
            'u2',
            'g1',
            '我来',
            message_id='m-observed-join',
            sender_card='A团 Leon',
            nickname='Leon',
        )

    assert reply == '__NO_REPLY__'
    team_calls = [item for item in calls if item[0] == 'team_match']
    assert len(team_calls) == 2
    assert team_calls[0][2]['_alyx_internal_operation'] == 'team_match.keyword_classification.v1'
    assert team_calls[1][1] == '我来'
    handled_events = [e for e in events if e.get('event_type') == 'observed_non_at_team_match_direct_handled']
    assert handled_events
    assert handled_events[0]['payload']['action'] == 'active_join'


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


def test_qqma_prompt_preserves_output_contract_with_direct_entrypoint_available() -> None:
    prompt = openclaw_persistent_backend._extra_system_prompt_for_payload({
        'task_type': 'chat',
        'group': {'group_id': 'g1'},
        'user': {'user_id': 'u1'},
    })
    assert 'QQMA dual-output contract' in prompt
    assert 'message(action="send")' in prompt
    assert 'automated QQMA recharge runner' not in prompt
    assert callable(team_match.start_matching_direct)


if __name__ == '__main__':
    test_direct_start_bypasses_trigger_keyword_requirement()
    test_division_prefixed_team_request_starts_locally_with_division()
    test_division_prefixed_team_request_is_keyword_for_observed_gate()
    test_invite_pages_use_sender_card_without_at_segments()
    test_match_success_uses_at_segments_not_literal_at_text()
    test_observed_non_at_join_command_routes_to_team_match_before_qqma()
    test_helper_script_action_start_matching_uses_direct_entrypoint()
    test_qqma_prompt_preserves_output_contract_with_direct_entrypoint_available()
    print('OK')
