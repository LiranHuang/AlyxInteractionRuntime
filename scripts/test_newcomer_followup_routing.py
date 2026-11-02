#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
from contextlib import contextmanager
from pathlib import Path

from alyx_interaction_runtime.app import router
from plugins.join_workflows import newcomer_followup as nf
from plugins.join_workflows import welcome as join_welcome
from alyx_plugin_sdk import FrameworkBridge, PluginServices


def _framework_bridge(submitter, *, runtime_config_loader=None, feature_enabled_lookup=None, group_text_sender=None, group_image_sender=None, group_mixed_text_image_sender=None):
    return FrameworkBridge(
        feature_config=lambda _feature: {},
        project_root=Path(__file__).resolve().parents[1],
        service_root=nf.SERVICE_ROOT,
        session_key=lambda value: value,
        audit_event=lambda _event, _payload: None,
        preview_text=lambda value, _limit: value,
        safe_group_id=lambda value: value,
        worker_post_json=lambda *_args: {},
        send_group_text=group_text_sender or (lambda *_args, **_kwargs: {'success': True}),
        mark_group_essence=lambda _message_id: {},
        air_model_task_submitter=lambda payload, scene, user_id, group_id, message_id, session_id: submitter(payload, {
            'scene': scene, 'user_id': user_id, 'group_id': group_id,
            'message_id': message_id, 'session_id': session_id,
        }),
        qqma_prompt_payload_builder=router._build_qqma_prompt_payload,
        runtime_config_loader=runtime_config_loader,
        feature_enabled_lookup=feature_enabled_lookup,
        group_image_sender=group_image_sender,
        group_mixed_text_image_sender=group_mixed_text_image_sender,
    )


@contextmanager
def _followup_bridge(submitter):
    original = nf._FRAMEWORK_BRIDGE
    original_accessor = nf._framework_bridge
    bridge = _framework_bridge(submitter)
    nf.configure_framework_bridge(bridge)
    nf._framework_bridge = lambda: bridge
    try:
        yield
    finally:
        nf._framework_bridge = original_accessor
        nf.configure_framework_bridge(original)


def run() -> dict:
    out = {'tests_passed': 0, 'tests_failed': 0, 'failed_tests': []}

    def test_case(name, fn):
        try:
            fn()
            out['tests_passed'] += 1
        except Exception as exc:
            out['tests_failed'] += 1
            out['failed_tests'].append({'name': name, 'error': f'{exc.__class__.__name__}: {exc}'})

    def t_newcomer_payload_uses_group_session():
        with tempfile.TemporaryDirectory() as td:
            nf.STATE_PATH = Path(td) / 'newcomer_followups.json'
            captured: list[dict] = []
            with _followup_bridge(lambda payload, context: captured.append(payload) or {'task_id': 'task-1', 'session_id': 'g:111840729:u:2598066179'}):
                nf.activate('111840729', '2598066179')
                result = nf.submit_newcomer_non_at_message(group_id='111840729', user_id='2598066179', text='我是新人，刚进群', message_id='m1', recent=[])
                assert result.get('submitted') is True, result
                payload = captured[-1]
                assert payload['task_type'] == 'newcomer_group_chat', payload
                assert payload['group']['group_id'] == '111840729', payload
                assert payload['current_speaker']['user_id'] == '2598066179', payload
                assert payload['user_profile']['user_id'] == '2598066179', payload
                assert payload['conversation_context'] == {'recent': [], 'summary': ''}, payload
                assert payload.get('user_input_with_ids'), 'newcomer route must use canonical QQMA payload builder identity block'
                assert result['session_key'] == 'g:111840729:u:2598066179'

    def t_newcomer_low_signal_stays_silent_before_qqma():
        with tempfile.TemporaryDirectory() as td:
            nf.STATE_PATH = Path(td) / 'newcomer_followups.json'
            captured: list[dict] = []
            with _followup_bridge(lambda payload, context: captured.append(payload) or {'reply': 'should-not-run'}):
                nf.activate('111840729', '2598066179')
                result = nf.submit_newcomer_non_at_message(group_id='111840729', user_id='2598066179', text='哈哈哈', message_id='m-low', recent=[])
                assert result.get('submitted') is False, result
                assert result.get('reason') == 'low_signal_short_ack', result
                ack = nf.submit_newcomer_non_at_message(group_id='111840729', user_id='2598066179', text='好滴好滴', message_id='m-low-ack', recent=[])
                assert ack.get('submitted') is False and ack.get('reason') == 'low_signal_short_ack', ack
                assert not captured

    def t_newcomer_active_non_low_signal_ignores_keyword_gate_and_max_submissions():
        with tempfile.TemporaryDirectory() as td:
            nf.STATE_PATH = Path(td) / 'newcomer_followups.json'
            captured: list[dict] = []
            with _followup_bridge(lambda payload, context: captured.append(payload) or {'task_id': 'task-1', 'session_id': 'g:111840729:u:2598066179'}):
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
                assert submitted[0]['event_id'], submitted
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

    def t_join_workflows_setup_injects_welcome_bridge_capabilities():
        from plugins.join_workflows.plugin import JoinWorkflowsPlugin

        sent: list[tuple[str, str, dict]] = []
        images: list[tuple[str, str, dict]] = []
        mixed: list[tuple[str, str, str, dict]] = []
        bridge = _framework_bridge(
            lambda _payload, _timeout: {'reply_suppressed': True},
            runtime_config_loader=lambda: {'join_welcome': {'enabled': True, 'qqma_proactive_welcome': False}},
            feature_enabled_lookup=lambda group_id, feature: group_id == '111840729' and feature == 'join_welcome',
            group_text_sender=lambda group_id, text, **kwargs: sent.append((group_id, text, kwargs)) or {'success': True},
            group_image_sender=lambda group_id, image_path, **kwargs: images.append((group_id, image_path, kwargs)) or {'success': True},
            group_mixed_text_image_sender=lambda group_id, text, image_path, **kwargs: mixed.append((group_id, text, image_path, kwargs)) or {'success': False},
        )
        plugin = JoinWorkflowsPlugin()
        original_paths = (join_welcome.WELCOME_DEDUPE_PATH, join_welcome.WELCOME_HISTORY_PATH, join_welcome.PENDING_CARD_PATH, join_welcome.PROCESSED_REQUESTS_PATH)
        try:
            plugin.setup(PluginServices(framework=bridge))
            with tempfile.TemporaryDirectory() as td:
                base = Path(td)
                join_welcome.WELCOME_DEDUPE_PATH = base / 'welcome_dedupe.json'
                join_welcome.WELCOME_HISTORY_PATH = base / 'welcome_history.jsonl'
                join_welcome.PENDING_CARD_PATH = base / 'pending_card_updates.json'
                join_welcome.PROCESSED_REQUESTS_PATH = base / 'processed_requests.json'
                result = join_welcome.handle_group_increase({'group_id': '111840729', 'user_id': '2598066179'}, rename_result=None, audit=lambda *_args: None)
                assert result == {'handled': True, 'status': 'sent'}
                assert sent and sent[0][0] == '111840729'
                assert sent[0][2] == {
                    'source': 'join_welcome',
                    'context': {'user_id': '2598066179', 'matched_pending': False, 'card_update_success': False},
                }

                qr_path = base / 'external-qr.png'
                qr_path.write_bytes(b'png')
                ok = join_welcome._send_external_welcome(
                    '111840729', '2598066179',
                    {'send_qr_image': True, 'qr_image_path': str(qr_path)},
                    lambda *_args: None,
                )
                assert ok is True
                assert mixed and mixed[-1][3] == {
                    'source': 'join_welcome_external_894271601',
                    'context': {'user_id': '2598066179', 'group_id': '111840729'},
                }
                assert images and images[-1][0] == '111840729'
        finally:
            (
                join_welcome.WELCOME_DEDUPE_PATH,
                join_welcome.WELCOME_HISTORY_PATH,
                join_welcome.PENDING_CARD_PATH,
                join_welcome.PROCESSED_REQUESTS_PATH,
            ) = original_paths

    def t_submit_join_notice_includes_join_request_comment_in_payload():
        captured: list[dict] = []
        with _followup_bridge(lambda payload, context: captured.append(payload) or {'task_id': 'task-notice', 'session_id': 'g:111840729:u:2598066179'}):
            result = nf.submit_join_notice(
                group_id='111840729',
                user_id='2598066179',
                event_id='notice-comment',
                join_request_comment='问题：所在分团+游戏昵称\n答案：V团 RemarkPlayer',
            )
            assert result.get('submitted') is True, result
            assert captured, captured
            assert '入群申请备注' in captured[-1]['current_user_message'], captured[-1]['current_user_message']
            assert 'V团 RemarkPlayer' in captured[-1]['current_user_message'], captured[-1]['current_user_message']

    def t_external_join_notice_prompt_is_cute_and_mentions_recharge_dm():
        captured: list[dict] = []
        with _followup_bridge(lambda payload, context: captured.append(payload) or {'task_id': 'task-external', 'session_id': 'g:894271601:u:HondaDreamWing'}):
            result = nf.submit_join_notice(group_id='894271601', user_id='HondaDreamWing', event_id='notice-external')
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

    def t_main_group_join_notice_mentions_recharge_dm_once():
        captured: list[dict] = []
        with _followup_bridge(lambda payload, context: captured.append(payload) or {'task_id': 'task-main', 'session_id': 'g:111840729:u:NewMainMember'}):
            result = nf.submit_join_notice(group_id='111840729', user_id='NewMainMember', event_id='notice-main')
            assert result.get('submitted') is True, result
            assert captured, captured
            message = captured[-1]['current_user_message']
            assert 'x团+【个性名】+游戏昵称' in message, message
            assert '需要氪金可以私聊我哦' in message, message
            assert message.count('需要氪金可以私聊我哦') == 1, message
            assert '按图中二维码提示申请主群' not in message, message

    def t_router_non_at_message_remains_tick_owned():
        orig_has_access = router.has_access
        orig_check_rate_limit = router.check_rate_limit
        orig_get_recent = router.get_recent
        orig__record_user_seen = router._record_user_seen
        orig_skill_route = router._route_plugins
        orig_append_turn = router._append_conversation_turn
        try:
            router.has_access = lambda user_id: True
            router.check_rate_limit = lambda *a, **k: True
            router.get_recent = lambda *a, **k: []
            router._record_user_seen = lambda *a, **k: None
            router._route_plugins = lambda *a, **k: None
            router._append_conversation_turn = lambda *a, **k: None
            reply, events = router.handle_message('group', '2598066179', '111840729', '新人发的非at消息', message_id='newcomer-msg-1', display_name='探路者', raw_text='新人发的非at消息')
            assert reply == '__NO_REPLY__'
            assert any(e.get('event_type') == 'non_at_group_router_tick_owned' for e in events), events
        finally:
            router.has_access = orig_has_access
            router.check_rate_limit = orig_check_rate_limit
            router.get_recent = orig_get_recent
            router._record_user_seen = orig__record_user_seen
            router._route_plugins = orig_skill_route
            router._append_conversation_turn = orig_append_turn

    def t_router_newcomer_direct_mention_bypasses_quota_gate():
        captured: list[dict] = []
        quota_calls: list[dict] = []
        orig_has_access = router.has_access
        orig_check_rate_limit = router.check_rate_limit
        orig_get_recent = router.get_recent
        orig__record_user_seen = router._record_user_seen
        orig_skill_route = router._route_plugins
        orig_active = router._configured_direct_turn_directive
        orig_quota = router._handle_group_turn_entitlement
        orig_generate = router.generate_model_reply
        orig_append_turn = router._append_conversation_turn
        try:
            router.has_access = lambda user_id: True
            router.check_rate_limit = lambda *a, **k: True
            router.get_recent = lambda *a, **k: []
            router._record_user_seen = lambda *a, **k: None
            router._route_plugins = lambda *a, **k: None
            router._configured_direct_turn_directive = lambda scene, group_id, user_id, mention, message_id: {'task_type': 'newcomer_group_chat', 'bypass_entitlement': True, 'context': {'newcomer_followup': {'route': 'direct_mention_newcomer_session'}}, 'audit_event': {'event_type': 'newcomer_direct_qqma_quota_bypassed', 'payload': {}}}
            router._handle_group_turn_entitlement = lambda *args, **kwargs: quota_calls.append({'args': args, 'kwargs': kwargs}) or (False, 'should-not-run', {'allowed': False})
            router.generate_model_reply = lambda payload, timeout_seconds: captured.append(dict(payload)) or {'reply': '可以，先告诉我你的游戏昵称。', 'backend_used': 'test'}
            router._append_conversation_turn = lambda *a, **k: None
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
            router.get_recent = orig_get_recent
            router._record_user_seen = orig__record_user_seen
            router._route_plugins = orig_skill_route
            router._configured_direct_turn_directive = orig_active
            router._handle_group_turn_entitlement = orig_quota
            router.generate_model_reply = orig_generate
            router._append_conversation_turn = orig_append_turn

    def t_router_newcomer_projection_is_strict_and_scene_gated():
        from plugins.join_workflows.plugin import JoinWorkflowsPlugin
        from alyx_plugin_sdk import PluginContext
        plugin = JoinWorkflowsPlugin()
        old_active = nf.active_item
        original = router._resolve_router_capability
        try:
            nf.active_item = lambda group_id, user_id: {'active': True}
            def resolve(_capability, payload):
                return plugin.on_message(PluginContext(content='', extras={
                    '_alyx_internal_operation': 'join_workflows.newcomer_followup_active.v1',
                    '_alyx_internal_payload': payload,
                })).payload['decision']
            router._resolve_router_capability = resolve
            assert router._configured_direct_turn_directive('private', 'g1', 'u1', True, 'm1') is None
            assert router._configured_direct_turn_directive('group', 'g1', 'u1', False, 'm1') is None
            result = router._configured_direct_turn_directive('group', 'g1', 'u1', True, 'm1')
            assert result['task_type'] == 'newcomer_group_chat' and result['bypass_entitlement'] is True
            assert result['context']['newcomer_followup']['route'] == 'direct_mention_newcomer_session'
            for decision in ({'active': False}, {}, {'active': 'true'}, {'active': True, 'directive': {'bypass_entitlement': True}}, None):
                router._resolve_router_capability = lambda *_args, decision=decision, **_kwargs: decision
                assert router._configured_direct_turn_directive('group', 'g1', 'u1', True, 'm1') is None
        finally:
            nf.active_item = old_active
            router._resolve_router_capability = original

    test_case('newcomer_payload_uses_group_session', t_newcomer_payload_uses_group_session)
    test_case('newcomer_low_signal_stays_silent_before_qqma', t_newcomer_low_signal_stays_silent_before_qqma)
    test_case('newcomer_active_non_low_signal_ignores_keyword_gate_and_max_submissions', t_newcomer_active_non_low_signal_ignores_keyword_gate_and_max_submissions)
    test_case('join_welcome_submits_qqma_notice', t_join_welcome_submits_qqma_notice)
    test_case('join_welcome_forwards_join_request_comment_to_qqma', t_join_welcome_forwards_join_request_comment_to_qqma)
    test_case('join_workflows_setup_injects_welcome_bridge_capabilities', t_join_workflows_setup_injects_welcome_bridge_capabilities)
    test_case('submit_join_notice_includes_join_request_comment_in_payload', t_submit_join_notice_includes_join_request_comment_in_payload)
    test_case('external_join_notice_prompt_is_cute_and_mentions_recharge_dm', t_external_join_notice_prompt_is_cute_and_mentions_recharge_dm)
    test_case('main_group_join_notice_mentions_recharge_dm_once', t_main_group_join_notice_mentions_recharge_dm_once)
    test_case('router_non_at_message_remains_tick_owned', t_router_non_at_message_remains_tick_owned)
    test_case('router_newcomer_direct_mention_bypasses_quota_gate', t_router_newcomer_direct_mention_bypasses_quota_gate)
    test_case('router_newcomer_projection_is_strict_and_scene_gated', t_router_newcomer_projection_is_strict_and_scene_gated)
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
