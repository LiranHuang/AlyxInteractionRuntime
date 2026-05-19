#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from qq_agent_service.app import newcomer_followup as nf
from qq_agent_service.app import router
from qq_agent_service.app.openclaw_persistent_backend import _conversation_lane_for_payload, build_conversation_id
from qq_agent_service.skills import join_welcome


def run() -> dict:
    out = {'tests_passed': 0, 'tests_failed': 0, 'failed_tests': []}

    def test_case(name, fn):
        try:
            fn()
            out['tests_passed'] += 1
        except Exception as exc:
            out['tests_failed'] += 1
            out['failed_tests'].append({'name': name, 'error': str(exc)})

    def t_newcomer_payload_uses_group_session():
        with tempfile.TemporaryDirectory() as td:
            nf.STATE_PATH = Path(td) / 'newcomer_followups.json'
            captured: list[dict] = []
            orig_generate = nf.generate_reply
            try:
                def fake_generate(payload: dict, timeout_seconds: int) -> dict:
                    captured.append(payload)
                    return {'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:conv:test'}
                nf.generate_reply = fake_generate
                nf.activate('111840729', '2598066179')
                result = nf.submit_newcomer_non_at_message(group_id='111840729', user_id='2598066179', text='我是新人，刚进群', message_id='m1', recent=[])
                assert result.get('submitted') is True, result
                payload = captured[-1]
                assert payload['task_type'] == 'newcomer_group_chat'
                assert payload['group']['group_id'] == '111840729'
                assert _conversation_lane_for_payload(payload) == ''
                assert build_conversation_id(payload['group']['group_id'], payload['user']['user_id'], _conversation_lane_for_payload(payload)) == 'group:111840729'
            finally:
                nf.generate_reply = orig_generate

    def t_join_welcome_submits_qqma_notice():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            join_welcome.WELCOME_DEDUPE_PATH = base / 'welcome_dedupe.json'
            join_welcome.WELCOME_HISTORY_PATH = base / 'welcome_history.jsonl'
            join_welcome.PENDING_CARD_PATH = base / 'pending_card_updates.json'
            sent: list[tuple[str, str]] = []
            submitted: list[dict] = []
            audits: list[tuple[str, dict]] = []
            orig_enabled = join_welcome._enabled
            orig_cfg = join_welcome._cfg
            orig_send = join_welcome.send_group_text
            orig_submit = join_welcome.submit_join_notice
            try:
                join_welcome._enabled = lambda group_id: True
                join_welcome._cfg = lambda: {'enabled': True, 'qqma_proactive_welcome': True}
                join_welcome.send_group_text = lambda group_id, msg, source='', context=None: sent.append((str(group_id), str(msg))) or {'success': True}
                join_welcome.submit_join_notice = lambda **kw: submitted.append(dict(kw)) or {'submitted': True, 'session_key': 'agent:qqmanageragent:conv:test'}
                result = join_welcome.handle_group_increase({'group_id': '111840729', 'user_id': '2598066179'}, rename_result=None, audit=lambda e, p: audits.append((e, dict(p))))
                assert result.get('status') == 'sent', result
                assert sent and sent[0][0] == '111840729'
                assert submitted and submitted[0]['group_id'] == '111840729' and submitted[0]['user_id'] == '2598066179'
                assert any(e == 'join_welcome_qqma_followup_submitted' for e, _ in audits), audits
            finally:
                join_welcome._enabled = orig_enabled
                join_welcome._cfg = orig_cfg
                join_welcome.send_group_text = orig_send
                join_welcome.submit_join_notice = orig_submit

    def t_router_newcomer_non_at_bypasses_observed_lane():
        submitted: list[dict] = []
        orig_has_access = router.has_access
        orig_check_rate_limit = router.check_rate_limit
        orig_is_feature_enabled = router.is_feature_enabled
        orig_get_recent = router.get_recent
        orig_update_user_seen = router.update_user_seen
        orig_append_group_memory = router.append_group_memory
        orig_skill_route = router.skill_route
        orig_help = router.get_help_reply
        orig_active = router.active_newcomer_followup
        orig_submit = router.submit_newcomer_non_at_message
        orig_observed = router._submit_observed_non_at_to_qqma
        orig_quota = router._handle_group_quota_for_qqma
        orig_wotb = router.wotb_stats._looks_like_wotb_command
        orig_tank = router.tank_stats.is_tank_stats_command
        try:
            router.has_access = lambda user_id: True
            router.check_rate_limit = lambda *a, **k: True
            router.is_feature_enabled = lambda group_id, feature: False
            router.get_recent = lambda *a, **k: []
            router.update_user_seen = lambda *a, **k: None
            router.append_group_memory = lambda *a, **k: True
            router.skill_route = lambda *a, **k: None
            router.get_help_reply = lambda *a, **k: ('', '')
            router.active_newcomer_followup = lambda group_id, user_id: {'group_id': str(group_id), 'user_id': str(user_id)}
            router.submit_newcomer_non_at_message = lambda **kw: submitted.append(dict(kw)) or {'submitted': True, 'session_key': 'agent:qqmanageragent:conv:group'}
            router._submit_observed_non_at_to_qqma = lambda **kw: (_ for _ in ()).throw(AssertionError('observed lane should not be used for active newcomer'))
            router._handle_group_quota_for_qqma = lambda group_id, user_id, content, message_id, audit_events: (True, None, {'allowed': True})
            router.wotb_stats._looks_like_wotb_command = lambda *a, **k: False
            router.tank_stats.is_tank_stats_command = lambda *a, **k: False
            reply, events = router.handle_message('group', '2598066179', '111840729', '新人发的非at消息', message_id='newcomer-msg-1', display_name='探路者', raw_text='新人发的非at消息')
            assert reply == '__NO_REPLY__'
            assert submitted and submitted[0]['group_id'] == '111840729' and submitted[0]['user_id'] == '2598066179'
            assert any(e.get('event_type') == 'newcomer_non_at_qqma_submitted' for e in events), events
        finally:
            router.has_access = orig_has_access
            router.check_rate_limit = orig_check_rate_limit
            router.is_feature_enabled = orig_is_feature_enabled
            router.get_recent = orig_get_recent
            router.update_user_seen = orig_update_user_seen
            router.append_group_memory = orig_append_group_memory
            router.skill_route = orig_skill_route
            router.get_help_reply = orig_help
            router.active_newcomer_followup = orig_active
            router.submit_newcomer_non_at_message = orig_submit
            router._submit_observed_non_at_to_qqma = orig_observed
            router._handle_group_quota_for_qqma = orig_quota
            router.wotb_stats._looks_like_wotb_command = orig_wotb
            router.tank_stats.is_tank_stats_command = orig_tank

    test_case('newcomer_payload_uses_group_session', t_newcomer_payload_uses_group_session)
    test_case('join_welcome_submits_qqma_notice', t_join_welcome_submits_qqma_notice)
    test_case('router_newcomer_non_at_bypasses_observed_lane', t_router_newcomer_non_at_bypasses_observed_lane)
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
