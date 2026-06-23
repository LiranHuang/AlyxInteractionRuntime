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
                assert payload['current_speaker']['user_id'] == '2598066179'
                assert payload['user_profile_context']['user_id'] == '2598066179'
                assert 'group_recent_context' in payload and payload['group_recent_context']['group_id'] == '111840729'
                assert 'user_recent_context' in payload and payload['user_recent_context']['user_id'] == '2598066179'
                assert payload.get('user_input_with_ids'), 'newcomer route must use canonical QQMA payload builder identity block'
                assert _conversation_lane_for_payload(payload).startswith('observed_newcomer_')
                assert build_conversation_id(payload['group']['group_id'], payload['user']['user_id'], _conversation_lane_for_payload(payload)).startswith('group:111840729:observed_newcomer_')
            finally:
                nf.generate_reply = orig_generate

    def t_newcomer_low_signal_stays_silent_before_qqma():
        with tempfile.TemporaryDirectory() as td:
            nf.STATE_PATH = Path(td) / 'newcomer_followups.json'
            captured: list[dict] = []
            orig_generate = nf.generate_reply
            try:
                nf.generate_reply = lambda payload, timeout_seconds: captured.append(payload) or {'reply': 'should-not-run'}
                nf.activate('111840729', '2598066179')
                result = nf.submit_newcomer_non_at_message(group_id='111840729', user_id='2598066179', text='哈哈哈', message_id='m-low', recent=[])
                assert result.get('submitted') is False, result
                assert result.get('reason') == 'low_signal_short_ack', result
                ack = nf.submit_newcomer_non_at_message(group_id='111840729', user_id='2598066179', text='好滴好滴', message_id='m-low-ack', recent=[])
                assert ack.get('submitted') is False and ack.get('reason') == 'low_signal_short_ack', ack
                assert not captured
            finally:
                nf.generate_reply = orig_generate

    def t_newcomer_active_non_low_signal_ignores_keyword_gate_and_max_submissions():
        with tempfile.TemporaryDirectory() as td:
            nf.STATE_PATH = Path(td) / 'newcomer_followups.json'
            captured: list[dict] = []
            orig_generate = nf.generate_reply
            try:
                nf.generate_reply = lambda payload, timeout_seconds: captured.append(payload) or {'reply_suppressed': True}
                nf.activate('111840729', '2598066179')
                first = nf.submit_newcomer_non_at_message(group_id='111840729', user_id='2598066179', text='请问怎么改群名片？', message_id='m-q1', recent=[])
                assert first.get('submitted') is True and first.get('reason') == 'active_newcomer_followup', first
                state = nf._read_state()
                item = state['111840729:2598066179']
                item['last_submitted_at'] = nf.time.time()
                item['submitted_count'] = 1
                nf._write_state(state)
                second = nf.submit_newcomer_non_at_message(group_id='111840729', user_id='2598066179', text='请问怎么进主群？', message_id='m-q2', recent=[])
                assert second.get('submitted') is True and second.get('reason') == 'active_newcomer_followup', second
                cooldown = nf.submit_newcomer_non_at_message(group_id='111840729', user_id='2598066179', text='那我大概冷却多久', message_id='m-q-cooldown', recent=[])
                assert cooldown.get('submitted') is True and cooldown.get('reason') == 'active_newcomer_followup', cooldown
                ordinary_followup = nf.submit_newcomer_non_at_message(group_id='111840729', user_id='2598066179', text='我这两天去了几个没人在线的地方', message_id='m-q3', recent=[])
                assert ordinary_followup.get('submitted') is True and ordinary_followup.get('reason') == 'active_newcomer_followup', ordinary_followup
                state = nf._read_state()
                item = state['111840729:2598066179']
                item['submitted_count'] = nf.NEWCOMER_NON_AT_MAX_SUBMISSIONS
                nf._write_state(state)
                capped = nf.submit_newcomer_non_at_message(group_id='111840729', user_id='2598066179', text='请问怎么进主群？', message_id='m-q4', recent=[])
                assert capped.get('submitted') is False and capped.get('reason') == 'max_submissions_reached', capped
            finally:
                nf.generate_reply = orig_generate

    def t_join_welcome_submits_qqma_notice():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            join_welcome.WELCOME_DEDUPE_PATH = base / 'welcome_dedupe.json'
            join_welcome.WELCOME_HISTORY_PATH = base / 'welcome_history.jsonl'
            join_welcome.PENDING_CARD_PATH = base / 'pending_card_updates.json'
            join_welcome.PROCESSED_REQUESTS_PATH = base / 'processed_requests.json'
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

    def t_join_welcome_forwards_join_request_comment_to_qqma():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            join_welcome.WELCOME_DEDUPE_PATH = base / 'welcome_dedupe.json'
            join_welcome.WELCOME_HISTORY_PATH = base / 'welcome_history.jsonl'
            join_welcome.PENDING_CARD_PATH = base / 'pending_card_updates.json'
            join_welcome.PROCESSED_REQUESTS_PATH = base / 'processed_requests.json'
            sent: list[tuple[str, str]] = []
            submitted: list[dict] = []
            orig_enabled = join_welcome._enabled
            orig_cfg = join_welcome._cfg
            orig_send = join_welcome.send_group_text
            orig_submit = join_welcome.submit_join_notice
            try:
                join_welcome._enabled = lambda group_id: True
                join_welcome._cfg = lambda: {'enabled': True, 'qqma_proactive_welcome': True}
                join_welcome.send_group_text = lambda group_id, msg, source='', context=None: sent.append((str(group_id), str(msg))) or {'success': True}
                join_welcome.submit_join_notice = lambda **kw: submitted.append(dict(kw)) or {'submitted': True, 'session_key': 'agent:qqmanageragent:conv:test'}
                rename_result = {
                    'matched_pending': True,
                    'card_update_success': True,
                    'new_card': 'V团 RemarkPlayer',
                    'join_request_comment': '问题：所在分团+游戏昵称\n答案：V团 RemarkPlayer',
                }
                result = join_welcome.handle_group_increase({'group_id': '111840729', 'user_id': '2598066179'}, rename_result=rename_result, audit=lambda _e, _p: None)
                assert result.get('status') == 'sent', result
                assert submitted, submitted
                assert submitted[-1]['join_request_comment'] == '问题：所在分团+游戏昵称\n答案：V团 RemarkPlayer', submitted[-1]
            finally:
                join_welcome._enabled = orig_enabled
                join_welcome._cfg = orig_cfg
                join_welcome.send_group_text = orig_send
                join_welcome.submit_join_notice = orig_submit

    def t_submit_join_notice_includes_join_request_comment_in_payload():
        captured: list[dict] = []
        orig_generate = nf.generate_reply
        try:
            nf.generate_reply = lambda payload, timeout_seconds: captured.append(payload) or {'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:conv:test'}
            result = nf.submit_join_notice(
                group_id='111840729',
                user_id='2598066179',
                join_request_comment='问题：所在分团+游戏昵称\n答案：V团 RemarkPlayer',
            )
            assert result.get('submitted') is True, result
            assert captured, captured
            assert '入群申请备注' in captured[-1]['current_user_message'], captured[-1]['current_user_message']
            assert 'V团 RemarkPlayer' in captured[-1]['current_user_message'], captured[-1]['current_user_message']
        finally:
            nf.generate_reply = orig_generate

    def t_external_join_notice_prompt_is_cute_and_mentions_recharge_dm():
        captured: list[dict] = []
        orig_generate = nf.generate_reply
        try:
            nf.generate_reply = lambda payload, timeout_seconds: captured.append(payload) or {'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:conv:test'}
            result = nf.submit_join_notice(group_id='894271601', user_id='HondaDreamWing')
            assert result.get('submitted') is True, result
            assert captured, captured
            message = captured[-1]['current_user_message']
            assert '语气可爱亲切' in message, message
            assert '喵～' in message, message
            assert '军团+游戏昵称' in message, message
            assert '按图中二维码提示申请主群' in message, message
            assert '需要氪金可以私聊我哦' in message, message
            assert '不明文发主群号' not in message, message
            assert '这里不明文发主群号' not in message, message
        finally:
            nf.generate_reply = orig_generate

    def t_main_group_join_notice_mentions_recharge_dm_once():
        captured: list[dict] = []
        orig_generate = nf.generate_reply
        try:
            nf.generate_reply = lambda payload, timeout_seconds: captured.append(payload) or {'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:conv:test'}
            result = nf.submit_join_notice(group_id='111840729', user_id='NewMainMember')
            assert result.get('submitted') is True, result
            assert captured, captured
            message = captured[-1]['current_user_message']
            assert 'x团+【个性名】+游戏昵称' in message, message
            assert '需要氪金可以私聊我哦' in message, message
            assert message.count('需要氪金可以私聊我哦') == 1, message
            assert '按图中二维码提示申请主群' not in message, message
        finally:
            nf.generate_reply = orig_generate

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
        orig_append_turn = router._append_conversation_turn
        orig_schedule_followup = router.schedule_user_followup_after_main_path
        orig_record_activity = router.record_qqma_group_activity
        orig_wotb = router.wotb_stats._looks_like_wotb_command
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
            router._append_conversation_turn = lambda *a, **k: None
            router.schedule_user_followup_after_main_path = lambda **kw: None
            router.record_qqma_group_activity = lambda **kw: None
            router.wotb_stats._looks_like_wotb_command = lambda *a, **k: False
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
            router._append_conversation_turn = orig_append_turn
            router.schedule_user_followup_after_main_path = orig_schedule_followup
            router.record_qqma_group_activity = orig_record_activity
            router.wotb_stats._looks_like_wotb_command = orig_wotb

    def t_router_newcomer_direct_mention_bypasses_quota_gate():
        captured: list[dict] = []
        quota_calls: list[dict] = []
        orig_has_access = router.has_access
        orig_check_rate_limit = router.check_rate_limit
        orig_is_feature_enabled = router.is_feature_enabled
        orig_get_recent = router.get_recent
        orig_update_user_seen = router.update_user_seen
        orig_append_group_memory = router.append_group_memory
        orig_skill_route = router.skill_route
        orig_help = router.get_help_reply
        orig_active = router.active_newcomer_followup
        orig_quota = router._handle_group_quota_for_qqma
        orig_generate = router.generate_model_reply
        orig_append_turn = router._append_conversation_turn
        orig_schedule_followup = router.schedule_user_followup_after_main_path
        orig_record_activity = router.record_qqma_group_activity
        orig_wotb = router.wotb_stats._looks_like_wotb_command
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
            router._handle_group_quota_for_qqma = lambda group_id, user_id, content, message_id, audit_events: quota_calls.append({'group_id': group_id, 'user_id': user_id}) or (False, 'should-not-run', {'allowed': False})
            router.generate_model_reply = lambda payload, timeout_seconds: captured.append(dict(payload)) or {'reply': '可以，先告诉我你的游戏昵称。', 'backend_used': 'test'}
            router._append_conversation_turn = lambda *a, **k: None
            router.schedule_user_followup_after_main_path = lambda **kw: None
            router.record_qqma_group_activity = lambda **kw: None
            router.wotb_stats._looks_like_wotb_command = lambda *a, **k: False
            reply, events = router.handle_message(
                'group',
                '2598066179',
                '111840729',
                '我该申请哪个分团',
                message_id='newcomer-at-1',
                display_name='探路者',
                raw_text='@2267236706 我该申请哪个分团',
                message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}],
            )
            assert '游戏昵称' in reply, reply
            assert not quota_calls, quota_calls
            assert captured and captured[-1].get('task_type') == 'newcomer_group_chat', captured
            assert captured[-1].get('newcomer_followup', {}).get('route') == 'direct_mention_newcomer_session', captured[-1]
            assert any(e.get('event_type') == 'newcomer_direct_qqma_quota_bypassed' for e in events), events
            assert not any(e.get('event_type') == 'group_quota_checked' for e in events), events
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
            router._handle_group_quota_for_qqma = orig_quota
            router.generate_model_reply = orig_generate
            router._append_conversation_turn = orig_append_turn
            router.schedule_user_followup_after_main_path = orig_schedule_followup
            router.record_qqma_group_activity = orig_record_activity
            router.wotb_stats._looks_like_wotb_command = orig_wotb

    test_case('newcomer_payload_uses_group_session', t_newcomer_payload_uses_group_session)
    test_case('newcomer_low_signal_stays_silent_before_qqma', t_newcomer_low_signal_stays_silent_before_qqma)
    test_case('newcomer_active_non_low_signal_ignores_keyword_gate_and_max_submissions', t_newcomer_active_non_low_signal_ignores_keyword_gate_and_max_submissions)
    test_case('join_welcome_submits_qqma_notice', t_join_welcome_submits_qqma_notice)
    test_case('join_welcome_forwards_join_request_comment_to_qqma', t_join_welcome_forwards_join_request_comment_to_qqma)
    test_case('submit_join_notice_includes_join_request_comment_in_payload', t_submit_join_notice_includes_join_request_comment_in_payload)
    test_case('external_join_notice_prompt_is_cute_and_mentions_recharge_dm', t_external_join_notice_prompt_is_cute_and_mentions_recharge_dm)
    test_case('main_group_join_notice_mentions_recharge_dm_once', t_main_group_join_notice_mentions_recharge_dm_once)
    test_case('router_newcomer_non_at_bypasses_observed_lane', t_router_newcomer_non_at_bypasses_observed_lane)
    test_case('router_newcomer_direct_mention_bypasses_quota_gate', t_router_newcomer_direct_mention_bypasses_quota_gate)
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
