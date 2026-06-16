#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.app import router
from qq_agent_service.app.openclaw_persistent_backend import _observed_group_chat_context_lines


def _patch_router_common():
    originals = {
        'is_feature_enabled': router.is_feature_enabled,
        'get_recent': router.get_recent,
        'update_user_seen': router.update_user_seen,
        'append_group_memory': router.append_group_memory,
        'active_newcomer_followup': router.active_newcomer_followup,
        '_read_group_member_identity_for_prompt': router._read_group_member_identity_for_prompt,
        'team_match_keyword': router.team_match.is_team_match_keyword_message,
        'team_match_try_handle': router.team_match.try_handle,
    }
    router.is_feature_enabled = lambda group_id, feature: False
    router.get_recent = lambda *a, **k: [{'role': 'user', 'text': '前文'}]
    router.update_user_seen = lambda *a, **k: None
    router.append_group_memory = lambda *a, **k: True
    router.active_newcomer_followup = lambda group_id, user_id: None
    router._read_group_member_identity_for_prompt = lambda **kw: {}
    router.team_match.is_team_match_keyword_message = lambda *a, **k: False
    router.team_match.try_handle = lambda *a, **k: None
    return originals


def _restore_router_common(originals: dict) -> None:
    router.is_feature_enabled = originals['is_feature_enabled']
    router.get_recent = originals['get_recent']
    router.update_user_seen = originals['update_user_seen']
    router.append_group_memory = originals['append_group_memory']
    router.active_newcomer_followup = originals['active_newcomer_followup']
    router._read_group_member_identity_for_prompt = originals['_read_group_member_identity_for_prompt']
    router.team_match.is_team_match_keyword_message = originals['team_match_keyword']
    router.team_match.try_handle = originals['team_match_try_handle']


def test_ten_messages_do_not_trigger_high_frequency_bypass() -> None:
    router._reset_observed_high_frequency_state_for_tests()
    originals = _patch_router_common()
    captured: list[dict] = []
    orig_submit = router._submit_observed_non_at_to_qqma
    try:
        router._submit_observed_non_at_to_qqma = lambda **kw: captured.append(dict(kw)) or [{'event_type': 'unexpected_submit', 'payload': {}}]
        for idx in range(10):
            reply, events = router.handle_message(
                'group',
                'u-highfreq',
                'g-highfreq',
                '',
                raw_text='',
                message_id=f'hf-no-{idx}',
                message_segments=[{'type': 'face', 'data': {'id': str(idx)}}],
            )
            assert reply == '__NO_REPLY__'
            assert not any(e.get('event_type') == 'observed_non_at_high_frequency_detected' for e in events), events
        assert not captured, captured
    finally:
        router._submit_observed_non_at_to_qqma = orig_submit
        _restore_router_common(originals)
        router._reset_observed_high_frequency_state_for_tests()


def test_eleventh_message_triggers_high_frequency_bypass_and_counts_media() -> None:
    router._reset_observed_high_frequency_state_for_tests()
    originals = _patch_router_common()
    captured: list[dict] = []
    orig_submit = router._submit_observed_non_at_to_qqma
    try:
        router._submit_observed_non_at_to_qqma = lambda **kw: captured.append(dict(kw)) or [{'event_type': 'observed_non_at_qqma_submitted', 'payload': {'reply_suppressed': True}}]
        for idx in range(11):
            seg_type = 'image' if idx % 2 == 0 else 'face'
            data = {'file': f'image-{idx}.jpg'} if seg_type == 'image' else {'id': str(idx)}
            reply, events = router.handle_message(
                'group',
                'u-highfreq',
                'g-highfreq',
                '',
                raw_text='',
                message_id=f'hf-yes-{idx}',
                message_segments=[{'type': seg_type, 'data': data}],
            )
            assert reply == '__NO_REPLY__'
        assert len(captured) == 1, captured
        context = captured[0].get('high_frequency_context') or {}
        assert context.get('triggered') is True, context
        assert context.get('count') == 11, context
        assert context.get('threshold') == 10, context
        assert captured[0].get('cleaned') in {'[图片]', '[表情]'}, captured[0]
        assert any(e.get('event_type') == 'observed_non_at_high_frequency_selected' for e in events), events
    finally:
        router._submit_observed_non_at_to_qqma = orig_submit
        _restore_router_common(originals)
        router._reset_observed_high_frequency_state_for_tests()


def test_high_frequency_notice_reaches_observed_qqma_payload() -> None:
    captured: list[dict] = []
    orig_generate = router.generate_model_reply
    try:
        router.generate_model_reply = lambda payload, timeout_seconds=20: captured.append(payload) or {'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:conv:test'}
        events = router._submit_observed_non_at_to_qqma(
            content='[表情]',
            cleaned='[表情]',
            scene='group',
            user_id='u-highfreq',
            group_id='g-highfreq',
            message_id='hf-payload',
            display_name='频繁用户',
            sender_card='频繁用户',
            nickname='',
            current_speaker={'user_id': 'u-highfreq', 'group_id': 'g-highfreq', 'display_name': '频繁用户', 'roles': ['普通成员']},
            recent=[{'role': 'user', 'text': '前文'}],
            high_frequency_context={'triggered': True, 'count': 11, 'threshold': 10, 'window_seconds': 60},
        )
        assert any(e.get('event_type') == 'observed_non_at_qqma_submitted' for e in events), events
        payload = captured[-1]
        notice = payload['observed_group_chat']['high_frequency_user_notice']
        assert notice['enabled'] is True
        assert notice['count'] == 11
        assert notice['includes_media_messages'] is True
        context_lines = '\n'.join(_observed_group_chat_context_lines(payload))
        assert '该用户近期发言频繁' in context_lines
        assert '图片、表情等非文本消息也已计数' in context_lines
    finally:
        router.generate_model_reply = orig_generate


if __name__ == '__main__':
    test_ten_messages_do_not_trigger_high_frequency_bypass()
    test_eleventh_message_triggers_high_frequency_bypass_and_counts_media()
    test_high_frequency_notice_reaches_observed_qqma_payload()
    print('OK: QQMA high-frequency observed bypass verified')
