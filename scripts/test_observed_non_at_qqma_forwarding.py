#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import importlib.util
import tempfile
from pathlib import Path

from qq_agent_service.app import router
from qq_agent_service.app import openclaw_persistent_backend
from qq_agent_service.app.qqma_session_routes import route_key_for, session_key_for_route


class Patch:
    _MISSING = object()

    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = getattr(obj, name, self._MISSING)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)

    def __exit__(self, *_):
        if self.old is self._MISSING:
            delattr(self.obj, self.name)
            return
        setattr(self.obj, self.name, self.old)


def _base_patches(calls: list[dict]):
    return [
        Patch(router, 'has_access', lambda user_id: True),
        Patch(router, 'is_feature_enabled', lambda group_id, feature: False),
        Patch(router, 'check_rate_limit', lambda *a, **k: True),
        Patch(router, 'get_recent', lambda *a, **k: []),
        Patch(router, 'update_user_seen', lambda *a, **k: None),
        Patch(router, 'append_group_memory', lambda *a, **k: True),
        Patch(router, 'load_user_profile', lambda uid: {'user_id': str(uid), 'groups_seen': {}, 'consolidation': {}}),
        Patch(router, 'summarize_user_profile', lambda *a, **k: ''),
        Patch(router, 'get_user_recent_context', lambda *a, **k: {'path': '', 'entries': []}),
        Patch(router, 'get_group_recent_context', lambda *a, **k: {'path': '', 'entries': []}),
        Patch(router, 'get_affinity_context', lambda *a, **k: {'level': 'neutral'}),
        Patch(router, 'skill_route', lambda *a, **k: None),
        Patch(router.wotb_stats, '_looks_like_wotb_command', lambda *a, **k: False),
        Patch(router, 'record_user_recent_context', lambda *a, **k: None),
        Patch(router, '_handle_group_quota_for_qqma', lambda group_id, user_id, content, message_id, audit_events: (audit_events.append({'event_type': 'group_quota_checked', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'allowed': True}}) or (True, None, {'allowed': True}))),
        Patch(router, 'generate_model_reply', lambda payload, timeout_seconds=20: calls.append({'payload': payload, 'timeout_seconds': timeout_seconds}) or {'reply': '', 'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:main'}),
        Patch(router, 'record_qqma_inbound_activity', lambda *a, **k: None),
    ]


def test_observed_non_at_uses_short_lived_isolated_group_session():
    normal_route = route_key_for('group', '1072756612', '')
    observed_route = route_key_for('group', '1072756612', '', 'observed_chat_abc123')
    assert normal_route == 'group:1072756612'
    assert observed_route == 'group:1072756612:observed_chat_abc123'
    assert session_key_for_route(normal_route) != session_key_for_route(observed_route)

    normal_conversation = openclaw_persistent_backend.build_conversation_id('1072756612', 'u1')
    observed_lane = openclaw_persistent_backend._conversation_lane_for_payload({'task_type': 'observed_group_chat', 'message_id': 'observed-msg-1'})
    archived_image_lane = openclaw_persistent_backend._conversation_lane_for_payload({'task_type': 'observed_group_chat', 'message_id': 'observed-img-1', 'image_tool_required': True})
    observed_conversation = openclaw_persistent_backend.build_conversation_id('1072756612', 'u1', observed_lane)
    archived_image_conversation = openclaw_persistent_backend.build_conversation_id('1072756612', 'u1', archived_image_lane)
    assert normal_conversation == normal_route
    assert observed_lane.startswith('observed_chat_')
    assert archived_image_lane.startswith('observed_chat_')
    assert observed_conversation.startswith('group:1072756612:observed_chat_')
    assert archived_image_conversation.startswith('group:1072756612:observed_chat_')


def test_qqma_recharge_dispatch_uses_isolated_private_lane():
    lane = openclaw_persistent_backend._conversation_lane_for_payload({'task_type': 'qqma_recharge_dispatch'})
    assert lane == 'recharge'
    assert openclaw_persistent_backend.build_conversation_id('', '534612161', lane) == 'private:534612161:recharge'
    assert openclaw_persistent_backend.build_conversation_id('', '534612161') == 'private:534612161'


def test_group_non_at_text_is_tick_owned_and_not_submitted_to_qqma():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '这是一条超过十五个字的普通群聊测试消息',
            message_id='observed-msg-1', display_name='Leon', raw_text='这是一条超过十五个字的普通群聊测试消息', raw_message_id='123456789',
        )
    assert reply == '__NO_REPLY__'
    assert calls == []
    skipped = next(e for e in events if e.get('event_type') == 'observed_non_at_skipped_tick_owned')
    assert skipped['payload']['reason'] == 'ordinary_non_at_replaced_by_proactive_scheduler'
    assert not any(e.get('event_type') == 'group_quota_checked' for e in events)


def test_group_non_at_text_records_qqma_inbound_before_tick_owned_return():
    calls: list[dict] = []
    inbound_calls: list[dict] = []
    patches = _base_patches(calls)
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        stack.enter_context(Patch(router, 'record_qqma_inbound_activity', lambda **kwargs: inbound_calls.append(kwargs)))
        reply, events = router.handle_message(
            'group', '534612161', '111840729', '这是一条普通群聊入站消息',
            message_id='731873140', display_name='Leon', raw_text='这是一条普通群聊入站消息', raw_message_id='731873140',
        )

    assert reply == '__NO_REPLY__'
    assert calls == []
    assert inbound_calls == [{
        'route_scene': 'group',
        'group_id': '111840729',
        'user_id': '534612161',
        'message_id': '731873140',
        'text': '这是一条普通群聊入站消息',
    }]
    assert any(e.get('event_type') == 'observed_non_at_skipped_tick_owned' for e in events)


def test_system_master_arsenal_maintenance_observed_non_at_stays_tick_owned():
    calls: list[dict] = []
    patches = _base_patches(calls)
    text = '下架删除SPHT集装箱系列，The perfect offer，保证获得一辆高级坦克礼包'
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', text,
            message_id='observed-arsenal-maintenance', display_name='Leon', raw_text=text,
        )
    assert reply == '__NO_REPLY__'
    assert calls == []
    skipped = next(e for e in events if e.get('event_type') == 'observed_non_at_skipped_tick_owned')
    assert skipped['payload']['reason'] == 'ordinary_non_at_replaced_by_proactive_scheduler'
    assert not any(e.get('event_type') == 'observed_non_at_system_master_arsenal_maintenance_selected' for e in events)
    assert not any(e.get('event_type') == 'observed_non_at_selected' for e in events)


def test_non_master_arsenal_maintenance_observed_non_at_stays_tick_owned():
    calls: list[dict] = []
    patches = _base_patches(calls)
    text = '下架删除SPHT集装箱系列，The perfect offer，保证获得一辆高级坦克礼包'
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        reply, events = router.handle_message(
            'group', '3864642045', '1072756612', text,
            message_id='observed-arsenal-maintenance-non-master', display_name='member', raw_text=text,
        )
    assert reply == '__NO_REPLY__'
    assert calls == []
    skipped = next(e for e in events if e.get('event_type') == 'observed_non_at_skipped_tick_owned')
    assert skipped['payload']['reason'] == 'ordinary_non_at_replaced_by_proactive_scheduler'


def test_group_non_at_text_does_not_hit_acl_denial_before_observed_lane():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with Patch(router, 'has_access', lambda user_id: False), patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15]:
        reply, events = router.handle_message(
            'group', '2397221229', '766842021', '饭鸡最喜欢的玩家be like啊',
            message_id='observed-msg-acl', display_name='a7v', raw_text='饭鸡最喜欢的玩家be like啊',
        )
    assert reply == '__NO_REPLY__'
    assert calls == []
    assert not any(e.get('event_type') == 'acl_denied' for e in events)
    assert not any(e.get('event_type') == 'group_quota_checked' for e in events)
    assert any(e.get('event_type') == 'observed_non_at_skipped_tick_owned' for e in events)


def test_group_message_at_other_user_stays_observed_not_acl():
    calls: list[dict] = []
    memory_calls: list[str] = []
    patches = _base_patches(calls)
    segments = [
        {'type': 'at', 'data': {'qq': '123456789', 'name': 'SW-SNIPER'}},
        {'type': 'text', 'data': {'text': ' 这是一条@别人的普通群聊长消息'}},
    ]
    with Patch(router, 'append_group_memory', lambda group_id, user_id, text, **kwargs: memory_calls.append(text) or True), Patch(router, 'has_access', lambda user_id: False), patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15]:
        reply, events = router.handle_message(
            'group', '2397221229', '766842021', '@123456789 这是一条@别人的普通群聊长消息',
            message_id='observed-msg-at-other', display_name='a7v', raw_text='[CQ:at,qq=123456789] 这是一条@别人的普通群聊长消息', message_segments=segments,
        )
    assert reply == '__NO_REPLY__'
    assert calls == []
    assert not any(e.get('event_type') == 'acl_denied' for e in events)
    assert any(e.get('event_type') == 'observed_non_at_skipped_tick_owned' for e in events)


def test_current_message_preserves_non_bot_mentions_for_qqma():
    segments = [
        {'type': 'at', 'data': {'qq': '2267236706', 'name': 'Alyx'}},
        {'type': 'text', 'data': {'text': ' 帮我问问 '}},
        {'type': 'at', 'data': {'qq': '123456789', 'name': '目标用户'}},
        {'type': 'text', 'data': {'text': ' 今天来不来'}},
    ]
    text = router._text_with_non_bot_at_mentions(
        '@Alyx 帮我问问 @目标用户 今天来不来',
        segments,
        '2267236706',
    )

    assert '@目标用户' in text, text
    assert '@Alyx' in text, text
    assert '@2267236706' not in text, text
    assert '帮我问问' in text and '今天来不来' in text, text


def test_group_bot_at_only_forwards_to_qqma_with_blank_current_message():
    calls: list[dict] = []
    patches = _base_patches(calls)
    bot_id = router._bot_self_id()
    segments = [
        {'type': 'at', 'data': {'qq': bot_id, 'name': 'Alyx'}},
    ]
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        reply, events = router.handle_message(
            'group',
            '534612161',
            '1072756612',
            '',
            message_id='group-at-only',
            display_name='Leon',
            raw_text=f'[CQ:at,qq={bot_id}]',
            message_segments=segments,
            debug_sync=True,
            debug_skip_cache=True,
        )

    assert reply == '__NO_REPLY__'
    assert len(calls) == 1
    payload = calls[0]['payload']
    assert payload['current_user_message'] == ''
    assert payload['user_input_with_user_id'].endswith('当前用户消息：')
    assert payload['message_id'] == 'group-at-only'
    assert payload['reply_delivery']['direct_bot_mention'] is True
    assert payload['reply_delivery']['mention_source'] == 'qq_at_segment'
    assert payload['reply_delivery']['quote_message_id'] == ''
    assert any(e.get('event_type') == 'persistent_direct_dispatch' for e in events)
    current_event = next(e for e in events if e.get('event_type') == 'persistent_payload_current_message')
    assert current_event['payload']['preview'] == ''
    assert not any(e.get('event_type') == 'help_path_hit' for e in events)


def test_group_bot_at_reply_delivery_quotes_raw_qq_message_id():
    calls: list[dict] = []
    patches = _base_patches(calls)
    bot_id = router._bot_self_id()
    segments = [
        {'type': 'at', 'data': {'qq': bot_id, 'name': 'Alyx'}},
        {'type': 'text', 'data': {'text': ' 测试消息'}},
    ]
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        reply, events = router.handle_message(
            'group',
            '534612161',
            '1072756612',
            '@Alyx 测试消息',
            message_id='snowluma-in-envelope-id',
            raw_message_id='464816450',
            display_name='Leon',
            raw_text=f'[CQ:at,qq={bot_id}] 测试消息',
            message_segments=segments,
            debug_sync=True,
            debug_skip_cache=True,
        )

    assert reply == '__NO_REPLY__'
    assert len(calls) == 1
    payload = calls[0]['payload']
    assert payload['message_id'] == '464816450'
    assert payload['reply_delivery']['direct_bot_mention'] is True
    assert payload['reply_delivery']['quote_message_id'] == '464816450'
    assert any(e.get('event_type') == 'persistent_direct_dispatch' for e in events)


def test_group_bot_at_reply_delivery_prefers_current_numeric_message_id():
    calls: list[dict] = []
    patches = _base_patches(calls)
    bot_id = router._bot_self_id()
    segments = [
        {'type': 'at', 'data': {'qq': bot_id, 'name': 'Alyx'}},
        {'type': 'text', 'data': {'text': ' 新消息'}},
    ]
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        reply, events = router.handle_message(
            'group',
            '534612161',
            '1072756612',
            '@Alyx 新消息',
            message_id='464816452',
            raw_message_id='464816450',
            display_name='Leon',
            raw_text=f'[CQ:at,qq={bot_id}] 新消息',
            message_segments=segments,
            debug_sync=True,
            debug_skip_cache=True,
        )

    assert reply == '__NO_REPLY__'
    assert len(calls) == 1
    payload = calls[0]['payload']
    assert payload['message_id'] == '464816452'
    assert payload['reply_delivery']['direct_bot_mention'] is True
    assert payload['reply_delivery']['quote_message_id'] == '464816452'
    assert any(e.get('event_type') == 'persistent_direct_dispatch' for e in events)



def test_observed_non_at_short_text_is_tick_owned():
    calls: list[dict] = []
    patches = _base_patches(calls)
    segments = [
        {'type': 'text', 'data': {'text': '谁的'}},
        {'type': 'at', 'data': {'qq': '2598066179', 'name': 'V团 Red-Bright-Star'}},
    ]
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15]:
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '谁的 @2598066179',
            message_id='observed-at-short', display_name='Leon', raw_text='谁的 @2598066179', message_segments=segments,
            observed_non_at=True,
        )
    assert reply == '__NO_REPLY__'
    assert calls == []
    skipped = next(e for e in events if e.get('event_type') == 'observed_non_at_skipped_tick_owned')
    assert skipped['payload']['chars'] == 2


def test_observed_non_at_plain_at_mentions_are_tick_owned():
    calls: list[dict] = []
    patches = _base_patches(calls)
    segments = [
        {'type': 'text', 'data': {'text': '谁的理想型 '}},
        {'type': 'at', 'data': {'qq': '2598066179', 'name': 'V团 Red-Bright-Star'}},
        {'type': 'text', 'data': {'text': ' 啊啊啊啊啊啊啊啊啊啊啊'}},
    ]
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15]:
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '谁的理想型 @2598066179 啊啊啊啊啊啊啊啊啊啊啊',
            message_id='observed-at-forward', display_name='Leon', raw_text='谁的理想型 @2598066179 啊啊啊啊啊啊啊啊啊啊啊', message_segments=segments,
            observed_non_at=True,
        )
    assert reply == '__NO_REPLY__'
    assert calls == []
    assert any(e.get('event_type') == 'observed_non_at_skipped_tick_owned' for e in events)


def test_observed_non_at_skips_chat_gate_identity_but_regular_group_keeps_it():
    calls: list[dict] = []
    gate_calls: list[dict] = []
    patches = _base_patches(calls)
    patches[1] = Patch(router, 'is_feature_enabled', lambda group_id, feature: feature == 'chat_gate')

    def deny_gate(context, content):
        gate_calls.append({'context': context, 'content': content})
        return {'allowed': False, 'reply': '你的群名片游戏ID与绑定账号不一致喵。', 'decision': 'deny'}

    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        stack.enter_context(Patch(router.wotb_stats, 'chat_gate_wotb_identity_check', deny_gate))
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '这是一条超过十五个字的普通群聊测试消息',
            message_id='observed-msg-chat-gate', display_name='Leon', raw_text='这是一条超过十五个字的普通群聊测试消息',
            observed_non_at=True,
    )
    assert reply == '__NO_REPLY__'
    assert gate_calls == []
    assert calls == []
    assert any(e.get('event_type') == 'chat_gate_identity_skipped_for_observed_non_at' for e in events)
    assert any(e.get('event_type') == 'observed_non_at_skipped_tick_owned' for e in events)

    calls.clear()
    gate_calls.clear()
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        stack.enter_context(Patch(router.wotb_stats, 'chat_gate_wotb_identity_check', deny_gate))
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '这是一条超过十五个字的普通群聊测试消息',
            message_id='regular-msg-chat-gate', display_name='Leon', raw_text='这是一条超过十五个字的普通群聊测试消息',
        )
    assert reply == '你的群名片游戏ID与绑定账号不一致喵。'
    assert len(gate_calls) == 1
    assert calls == []


def test_non_at_wotb_command_still_keeps_identity_gate():
    gate_calls: list[dict] = []

    def deny_identity_gate(group_id, user_id, text, explicit_query=False):
        gate_calls.append({'group_id': group_id, 'user_id': user_id, 'text': text, 'explicit_query': explicit_query})
        return {'allowed': False, 'reply': '身份校验未通过喵。'}

    with Patch(router.wotb_stats, 'is_feature_enabled', lambda group_id, feature: True), \
         Patch(router.wotb_stats, 'has_user_binding', lambda ctx, user_id: True), \
         Patch(router.wotb_stats, 'identity_gate_check', deny_identity_gate):
        result = router.wotb_stats.try_handle('我的战绩', {
            'scene': 'group',
            'group_id': '1072756612',
            'user_id': '534612161',
            'sender_card': 'B团 otherName',
            'nickname': 'Leon',
        })
    assert result == {'handled': True, 'reply': '身份校验未通过喵。'}
    assert gate_calls == [{'group_id': '1072756612', 'user_id': '534612161', 'text': '我的战绩', 'explicit_query': False}]

def test_group_non_at_ten_chars_is_tick_owned_and_not_submitted_to_qqma():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15]:
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '一二三四五六七八九十',
            message_id='observed-msg-2', display_name='Leon', raw_text='一二三四五六七八九十',
        )
    assert reply == '__NO_REPLY__'
    assert calls == []
    assert any(e.get('event_type') == 'observed_non_at_skipped_tick_owned' for e in events)


def test_group_non_at_forward_card_short_text_is_submitted_to_qqma():
    calls: list[dict] = []
    patches = _base_patches(calls)
    segs = [{'type': 'forward', 'data': {'id': '123'}}]
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15], \
         Patch(router.snowluma_forward_records, 'fetch_forward_records_from_message', lambda *_a, **_k: [{'ok': True, 'forward_id': '123', 'records': [{'sender': '甲', 'user_id': '1', 'time': '', 'text': '转发里长文本'}], 'truncated': False}]):
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '看',
            message_id='observed-forward-short', display_name='Leon', raw_text='看', message_segments=segs,
        )
    assert reply == '__NO_REPLY__'
    assert len(calls) == 1
    selected = next(e for e in events if e.get('event_type') == 'observed_non_at_selected')
    assert selected['payload']['forward_card'] is True


def test_group_non_at_low_value_game_troubleshooting_is_tick_owned():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15]:
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', 'UE5版本找不到这车',
            message_id='observed-msg-low-value', display_name='Leon', raw_text='UE5版本找不到这车',
        )
    assert reply == '__NO_REPLY__'
    assert calls == []
    assert any(e.get('event_type') == 'observed_non_at_skipped_tick_owned' for e in events)


def test_group_non_at_pure_image_is_ignored_without_image_branch():
    image = Path('/tmp/qqagent-observed-pure-image.jpg')
    image.write_bytes(b'fake image bytes')
    calls: list[dict] = []
    patches = _base_patches(calls)
    old_download = router._download_inbound_image
    try:
        router._download_inbound_image = lambda _url, _message_id, _idx: (str(image), image.name)
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            reply, events = router.handle_message(
                'group', '534612161', '1072756612', '',
                message_id='observed-pure-image', display_name='Leon', raw_text='',
                media={'images': [{'url': 'https://example.invalid/pure.jpg'}], 'audio': [], 'files': []},
                message_segments=[{'type': 'image', 'data': {'url': 'https://example.invalid/pure.jpg'}}],
            )
    finally:
        router._download_inbound_image = old_download
        image.unlink(missing_ok=True)
    assert reply == '__NO_REPLY__'
    assert len(calls) == 0
    assert any(e.get('event_type') == 'observed_non_at_skipped_empty' for e in events)
    assert not any(e.get('event_type') == 'observed_non_at_image_listening_path_archived' for e in events)


def test_observed_non_at_current_image_is_tick_owned_without_image_branch():
    image = Path('/tmp/qqagent-observed-current-image.jpg')
    image.write_bytes(b'fake image bytes')
    calls: list[dict] = []
    patches = _base_patches(calls)
    old_download = router._download_inbound_image
    try:
        router._download_inbound_image = lambda _url, _message_id, _idx: (str(image), image.name)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15], \
             Patch(router, '_record_observed_user_message_for_high_frequency', lambda **_k: {'triggered': False, 'count': 1}):
            reply, events = router.handle_message(
                'group', '534612161', '1072756612', '看看这张图怎么样细说',
                message_id='observed-image', display_name='Leon', raw_text='看看这张图怎么样细说',
                media={'images': [{'url': 'https://example.invalid/current.jpg'}], 'audio': [], 'files': []},
                message_segments=[{'type': 'text', 'data': {'text': '看看这张图怎么样细说'}}, {'type': 'image', 'data': {'url': 'https://example.invalid/current.jpg'}}],
            )
    finally:
        router._download_inbound_image = old_download
        image.unlink(missing_ok=True)
    assert reply == '__NO_REPLY__'
    assert calls == []
    assert any(e.get('event_type') == 'observed_non_at_skipped_tick_owned' for e in events)
    assert not any(e.get('event_type') == 'observed_non_at_image_listening_path_archived' for e in events)



def test_observed_non_at_current_image_does_not_use_observed_media_lane():
    image = Path('/tmp/qqagent-observed-media-lane.jpg')
    image.write_bytes(b'fake image bytes')
    calls: list[dict] = []
    patches = _base_patches(calls)
    old_download = router._download_inbound_image
    try:
        router._download_inbound_image = lambda _url, _message_id, _idx: (str(image), image.name)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15]:
            reply, events = router.handle_message(
                'group', '534612161', '1072756612', '这是一条带图片的旁路长消息',
                message_id='observed-image-lane', display_name='Leon', raw_text='这是一条带图片的旁路长消息',
                media={'images': [{'url': 'https://example.invalid/lane.jpg'}], 'audio': [], 'files': []},
                message_segments=[{'type': 'text', 'data': {'text': '这是一条带图片的旁路长消息'}}, {'type': 'image', 'data': {'url': 'https://example.invalid/lane.jpg'}}],
                observed_non_at=True,
            )
    finally:
        router._download_inbound_image = old_download
        image.unlink(missing_ok=True)
    assert reply == '__NO_REPLY__'
    assert calls == []
    assert any(e.get('event_type') == 'observed_non_at_skipped_tick_owned' for e in events)
    assert not any(e.get('event_type') == 'observed_non_at_image_listening_path_archived' for e in events)
    assert not any(e.get('event_type') == 'observed_non_at_qqma_submitted' for e in events)


def test_observed_non_at_submitted_payload_does_not_attach_current_images():
    image = Path('/tmp/qqagent-observed-submitted-current-image.jpg')
    image.write_bytes(b'fake image bytes')
    calls: list[dict] = []
    patches = _base_patches(calls)
    old_download = router._download_inbound_image
    try:
        router._download_inbound_image = lambda _url, _message_id, _idx: (str(image), image.name)
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            events = router._submit_observed_non_at_to_qqma(
                content='T团报名 + 图片旁听',
                cleaned='T团报名 + 图片旁听',
                scene='group',
                user_id='534612161',
                group_id='1072756612',
                message_id='observed-submitted-image',
                display_name='Leon',
                sender_card='Leon',
                nickname='LeonYellow',
                current_speaker={'user_id': '534612161', 'group_id': '1072756612', 'card': 'Leon', 'nickname': 'LeonYellow'},
                recent=[],
                media={'images': [{'url': 'https://example.invalid/current.jpg'}], 'audio': [], 'files': []},
                message_segments=[{'type': 'text', 'data': {'text': 'T团报名 + 图片旁听'}}, {'type': 'image', 'data': {'url': 'https://example.invalid/current.jpg'}}],
                force_team_match_tool=True,
                raw_message_id='123456789',
            )
    finally:
        router._download_inbound_image = old_download
        image.unlink(missing_ok=True)
    assert len(calls) == 1
    payload = calls[0]['payload']
    image_facts = [x for x in payload.get('source_facts', []) if x.get('type') == 'qq_chat_image_path']
    assert image_facts == []
    assert payload.get('image_tool_required') is not True
    assert 'current_image_' not in str(payload.get('current_user_message') or '')
    assert any(e.get('event_type') == 'observed_non_at_qqma_submitted' for e in events)


def test_observed_non_at_quoted_image_is_not_a_standalone_trigger():
    image = Path('/tmp/qqagent-observed-quoted-image.jpg')
    image.write_bytes(b'fake quoted image bytes')
    calls: list[dict] = []
    patches = _base_patches(calls)
    old_resolve = router._resolve_quoted_message
    quoted = {'quoted_message_id': '9988', 'text': '', 'user_id': '2267236706', 'nickname': 'Alyx', 'sender_card': 'Alyx', 'image_count': 1}
    quoted_source = {'type': 'qq_chat_image_path', 'index': 0, 'path': str(image), 'name': image.name, 'mime_type': 'image/jpeg', 'source': 'local_path', 'image_context': 'quoted_message', 'is_quoted_image': True}
    try:
        router._resolve_quoted_message = lambda _segments, _message_id: (quoted, [quoted_source], [{'source': 'local_path', 'name': image.name, 'mime_type': 'image/jpeg', 'image_context': 'quoted_message', 'is_quoted_image': True}])
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            stack.enter_context(Patch(router, '_record_observed_user_message_for_high_frequency', lambda **_k: {'triggered': False, 'count': 1}))
            reply, events = router.handle_message(
                'group', '534612161', '1072756612', '评价一下引用图细说',
                message_id='observed-quoted-image', display_name='Leon', raw_text='[CQ:reply,id=9988]评价一下引用图细说',
                media={'images': [], 'audio': [], 'files': []},
                message_segments=[{'type': 'reply', 'data': {'id': '9988'}}, {'type': 'text', 'data': {'text': '评价一下引用图细说'}}],
            )
    finally:
        router._resolve_quoted_message = old_resolve
        image.unlink(missing_ok=True)
    assert reply == '__NO_REPLY__'
    assert calls == []
    assert any(e.get('event_type') == 'observed_non_at_skipped_tick_owned' for e in events)




def test_router_attaches_first_four_forward_record_images():
    calls: list[dict] = []
    patches = _base_patches(calls)
    image_paths = [Path(f'/tmp/qqagent-current-forward-image-{idx}.jpg') for idx in range(4)]
    for path in image_paths:
        path.write_bytes(b'fake current forward image bytes')
    forward_result = [{
        'ok': True,
        'forward_id': '7643185700378512830',
        'records': [{'sender': '甲', 'user_id': '10001', 'time': '', 'text': '[图片]'}],
        'image_segments': [{'type': 'image', 'data': {'path': str(path)}} for path in image_paths],
        'image_count': 4,
        'truncated': False,
    }]
    try:
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15], \
            Patch(router.snowluma_forward_records, 'fetch_forward_records_from_message', lambda segments, text=None, limit_per_forward=50: forward_result if any(isinstance(seg, dict) and seg.get('type') == 'forward' for seg in (segments or [])) else []), \
            Patch(router.snowluma_forward_records, 'format_forward_records_for_observed', lambda records: '【合并转发聊天记录内容】7643185700378512830\n1. 甲(10001): [图片]'):
            reply, events = router.handle_message(
                'group', '534612161', '1072756612', '[合并转发聊天记录卡片:id=7643185700378512830]',
                message_id='observed-forward-card-images', display_name='Leon', raw_text='[合并转发聊天记录卡片:id=7643185700378512830]', message_segments=[{'type': 'forward', 'data': {'id': '7643185700378512830'}}],
            )
    finally:
        for path in image_paths:
            path.unlink(missing_ok=True)
    assert reply == '__NO_REPLY__'
    payload = calls[0]['payload']
    image_facts = [x for x in payload['source_facts'] if x.get('type') == 'qq_chat_image_path']
    assert len(image_facts) == 4
    assert all(x.get('is_forward_record_image') is True for x in image_facts)
    assert payload['image_tool_required'] is True
    assert payload['forward_record_image_tool_available'] is True
    assert 'forward_record_image_0' in payload['current_user_message']
    assert '合并转发聊天记录中包含图片；这里只附前 4 张代表图片' in payload['current_user_message']
    assert '请调用 image 工具读取这些本地图片路径，并结合合并转发文字作答' in payload['current_user_message']

def test_router_keeps_forward_record_animated_image_when_url_is_available():
    calls: list[dict] = []
    patches = _base_patches(calls)
    image_path = Path('/tmp/qqagent-forward-animated-image-test.jpg')
    image_path.write_bytes(b'fake forward animated image bytes')
    forward_result = [{
        'ok': True,
        'forward_id': '7643185700378512830',
        'records': [{'sender': '甲', 'user_id': '10001', 'time': '', 'text': '[图片]'}],
        'image_segments': [{'type': 'image', 'data': {'url': 'https://example.invalid/animated.jpg', 'summary': '[动画表情]', 'emoji_id': '123'}}],
        'image_count': 1,
        'truncated': False,
    }]

    original_download = router._download_inbound_image
    download_calls: list[str] = []

    def fake_download(url: str, message_id: str, idx: int) -> tuple[str, str]:
        download_calls.append(url)
        return str(image_path), image_path.name

    try:
        router._download_inbound_image = fake_download
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            stack.enter_context(Patch(router.snowluma_forward_records, 'fetch_forward_records_from_message', lambda segments, text=None, limit_per_forward=50: forward_result if any(isinstance(seg, dict) and seg.get('type') == 'forward' for seg in (segments or [])) else []))
            stack.enter_context(Patch(router.snowluma_forward_records, 'format_forward_records_for_observed', lambda records: '【合并转发聊天记录内容】7643185700378512830\n1. 甲(10001): [图片]'))
            reply, events = router.handle_message(
                'group', '534612161', '1072756612', '[合并转发聊天记录卡片:id=7643185700378512830]',
                message_id='observed-forward-animated-image', display_name='Leon', raw_text='[合并转发聊天记录卡片:id=7643185700378512830]', message_segments=[{'type': 'forward', 'data': {'id': '7643185700378512830'}}],
            )
    finally:
        router._download_inbound_image = original_download
        image_path.unlink(missing_ok=True)

    assert reply == '__NO_REPLY__'
    assert download_calls == ['https://example.invalid/animated.jpg']
    payload = calls[0]['payload']
    image_facts = [x for x in payload['source_facts'] if x.get('type') == 'qq_chat_image_path']
    assert len(image_facts) == 1
    assert image_facts[0].get('is_forward_record_image') is True
    assert 'forward_record_image_0' in payload['current_user_message']

def test_observed_non_at_quoted_forward_records_are_not_a_standalone_trigger():
    calls: list[dict] = []
    patches = _base_patches(calls)
    image_paths = [Path(f'/tmp/qqagent-quoted-forward-image-{idx}.jpg') for idx in range(4)]
    for path in image_paths:
        path.write_bytes(b'fake quoted forward image bytes')
    forward_result = [{
        'ok': True,
        'forward_id': '7643185700378512830',
        'records': [{'sender': '甲', 'user_id': '10001', 'time': '', 'text': '引用转发里的真实聊天内容'}],
        'image_segments': [{'type': 'image', 'data': {'path': str(path)}} for path in image_paths],
        'image_count': 4,
        'truncated': False,
    }]
    def fake_call(path, payload):
        assert path == '/get_msg'
        return {
            'data': {
                'message': [{'type': 'forward', 'data': {'id': '7643185700378512830'}}],
                'user_id': '998877',
                'sender': {'nickname': '被引用的人', 'card': '被引用名片'},
            }
        }
    try:
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            stack.enter_context(Patch(router, '_record_observed_user_message_for_high_frequency', lambda **_k: {'triggered': False, 'count': 1}))
            stack.enter_context(Patch(router, '_call_snowluma', fake_call))
            stack.enter_context(Patch(router.snowluma_forward_records, 'fetch_forward_records_from_message', lambda segments, text=None, limit_per_forward=50: forward_result if any(isinstance(seg, dict) and seg.get('type') == 'forward' for seg in (segments or [])) else []))
            stack.enter_context(Patch(router.snowluma_forward_records, 'format_forward_records_for_observed', lambda records: '【合并转发聊天记录内容】7643185700378512830\n1. 甲(10001): 引用转发里的真实聊天内容' if records else ''))
            reply, events = router.handle_message(
                'group', '534612161', '1072756612', '现在看不得得了',
                message_id='observed-quoted-forward', display_name='Leon', raw_text='[CQ:reply,id=9988]现在看不得得了',
                media={'images': [], 'audio': [], 'files': []},
                message_segments=[{'type': 'reply', 'data': {'id': '9988'}}, {'type': 'text', 'data': {'text': '现在看不得得了'}}],
            )
    finally:
        for path in image_paths:
            path.unlink(missing_ok=True)
    assert reply == '__NO_REPLY__'
    assert calls == []
    assert any(e.get('event_type') == 'observed_non_at_skipped_tick_owned' for e in events)

def test_group_non_at_eleven_chars_is_tick_owned_and_not_submitted_to_qqma():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15]:
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '一二三四五六七八九十一',
            message_id='observed-msg-2b', display_name='Leon', raw_text='一二三四五六七八九十一',
        )
    assert reply == '__NO_REPLY__'
    assert calls == []
    assert any(e.get('event_type') == 'observed_non_at_skipped_tick_owned' for e in events)



def _team_match_observe_patches(team_match, logs: list[tuple[str, dict]]):
    return [
        Patch(team_match, '_enabled_for_group', lambda group_id: True),
        Patch(team_match, '_cleanup_expired', lambda: None),
        Patch(team_match, '_acquire_team_lock', lambda: (True, object())),
        Patch(team_match, '_release_team_lock', lambda lock_fd: None),
        Patch(team_match, '_seen_message_exists', lambda *a, **k: False),
        Patch(team_match, '_load_pending', lambda: {}),
        Patch(team_match, '_load_active', lambda: {}),
        Patch(team_match, '_load_passive', lambda: {}),
        Patch(team_match, '_mark_seen_message', lambda *a, **k: None),
        Patch(team_match, '_log', lambda event_type, payload: logs.append((event_type, payload))),
    ]


def test_team_match_not_team_request_does_not_consume_observed_path():
    from plugins.team_match import runtime as team_match

    logs: list[tuple[str, dict]] = []
    patches = _team_match_observe_patches(team_match, logs)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9]:
        result = team_match.observe_non_at_group_message(
            '商店7500金币的590工程怎么样？',
            {'group_id': '111840729', 'user_id': '1310056977', 'message_id': 'snowluma-in-b2d47ea3'},
        )
    assert result == {'handled': False, 'action': 'not_team_request', 'reply': ''}
    assert any(name == 'team_match_trigger_ignored' for name, _ in logs)


def test_team_match_negative_join_guard_does_not_consume_observed_path():
    from plugins.team_match import runtime as team_match

    logs: list[tuple[str, dict]] = []
    patches = _team_match_observe_patches(team_match, logs)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9]:
        result = team_match.observe_non_at_group_message(
            '520，521都收了不少红包吧？疯狂星期四文案都不发了，你们真是好起来了',
            {'group_id': '111840729', 'user_id': '3268854023', 'message_id': 'snowluma-in-negative-join'},
        )
    assert result == {'handled': False, 'action': 'join_rejected_negative'}
    assert any(name == 'team_match_join_rejected_negative' for name, _ in logs)


def test_snowluma_non_at_group_path_skips_ordinary_text_for_tick():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_observed_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    started: list[dict] = []

    class FakeThread:
        def __init__(self, *, target, args=(), daemon=False):
            self.target = target
            self.args = args
            self.daemon = daemon

        def start(self):
            started.append({'target': self.target, 'args': self.args, 'daemon': self.daemon})

    old_thread = main.threading.Thread
    old_audit = main.audit
    old_active = main._join_workflows_newcomer_followup_active
    events: list[tuple[str, dict]] = []
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda event_type, payload: events.append((event_type, payload))
        main._join_workflows_newcomer_followup_active = lambda *a, **k: False
        queued = main._queue_observed_non_at_group_message(
            {'message_id': 'snowluma-observed-test'},
            {'message_type': 'group'},
            False,
            '这是一条超过十五个字的普通群聊测试消息',
            '这是一条超过十五个字的普通群聊测试消息',
            [],
            'group',
            '1174708123',
            '894271601',
            'Tester',
            '',
            '',
            '',
            '',
            0.0,
            group_memory_recorded=True,
        )
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main._join_workflows_newcomer_followup_active = old_active
    assert queued is False
    assert started == []
    skipped = next(payload for name, payload in events if name == 'non_at_group_observed_queue_skipped_tick_owned')
    assert skipped['reason'] == 'ordinary_non_at_replaced_by_proactive_scheduler'


def test_snowluma_non_at_webhook_records_group_memory_before_observed_queue():
    from fastapi.testclient import TestClient

    spec = importlib.util.spec_from_file_location('qqa_app_main_for_observed_webhook_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)

    capture_calls: list[dict] = []
    queue_calls: list[dict] = []

    def fake_capture(group_id, user_id, message_id, raw_text, message_segments, self_id, **kwargs):
        capture_calls.append({
            'group_id': str(group_id),
            'user_id': str(user_id),
            'message_id': str(message_id),
            'raw_text': str(raw_text),
            'media': kwargs.get('media'),
        })
        assert isinstance(kwargs.get('media'), dict)
        return True

    def fake_queue(*args, **kwargs):
        queue_calls.append({'args': args, 'kwargs': kwargs})
        return True

    patches = [
        Patch(main, 'audit', lambda *args, **kwargs: None),
        Patch(main, 'group_message_access_decision', lambda group_id: (True, '')),
        Patch(main, 'check_and_apply_group_spam_guard', lambda **kwargs: {'handled': False}),
        Patch(main, '_capture_group_memory', fake_capture),
        Patch(main, 'non_at_group_route', lambda *args, **kwargs: None),
        Patch(main, '_process_team_match_due_tasks', lambda *args, **kwargs: None),
        Patch(main, '_team_match_keyword_hit', lambda *args, **kwargs: False),
        Patch(main, '_queue_observed_non_at_group_message', fake_queue),
    ]
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma?token=snowluma', json={
            'post_type': 'message',
            'message_type': 'group',
            'group_id': 1072756612,
            'user_id': 10001,
            'self_id': 2267236706,
            'message_id': 15989001,
            'message_format': 'array',
            'raw_message': '这是一条超过十五个字的普通主群消息',
            'message': [{'type': 'text', 'data': {'text': '这是一条超过十五个字的普通主群消息'}}],
            'sender': {'nickname': 'Tester', 'card': 'TesterCard', 'role': 'member'},
        })

    assert response.status_code == 200, response.text
    assert response.json().get('reason') == 'observed_non_at_qqma', response.text
    assert capture_calls and capture_calls[0]['group_id'] == '1072756612'
    assert capture_calls[0]['media'] == {'images': [], 'audio': [], 'files': []}
    assert queue_calls and queue_calls[0]['kwargs']['group_memory_recorded'] is True


def test_snowluma_non_at_image_does_not_feed_later_mentioned_text():
    from fastapi.testclient import TestClient

    spec = importlib.util.spec_from_file_location('qqa_app_main_for_mentioned_image_hold_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    main.MENTIONED_IMAGE_TEXT_PAIRER.clear()

    dispatched: list[dict] = []

    def fake_process(envelope, body, allow_debug_skip_rate_limit, raw_text, clean_content, message_segments, scene, user_id, group_id, display_name, sender_card, nickname, sender_title, sender_role, ingress_started_at, observed_non_at=False, reply_to_bot_mention=False):
        dispatched.append({
            'envelope': envelope,
            'raw_text': raw_text,
            'clean_content': clean_content,
            'message_segments': message_segments,
            'scene': scene,
            'user_id': user_id,
            'group_id': group_id,
        })

    class FakeThread:
        def __init__(self, target, args=(), daemon=False):
            self.target = target
            self.args = args
            self.daemon = daemon

        def start(self):
            self.target(*self.args)

    events: list[tuple[str, dict]] = []
    patches = [
        Patch(main, 'audit', lambda event_type, payload=None: events.append((event_type, payload or {}))),
        Patch(main, 'should_suppress_duplicate_inbound', lambda *args, **kwargs: False),
        Patch(main, 'group_message_access_decision', lambda group_id: (True, '')),
        Patch(main, 'check_and_apply_group_spam_guard', lambda **kwargs: {'handled': False}),
        Patch(main, '_capture_group_memory', lambda *args, **kwargs: True),
        Patch(main, 'non_at_group_route', lambda *args, **kwargs: None),
        Patch(main, '_process_team_match_due_tasks', lambda *args, **kwargs: None),
        Patch(main, '_team_match_keyword_hit', lambda *args, **kwargs: False),
        Patch(main.threading, 'Thread', FakeThread),
        Patch(main, '_process_snowluma_message_async', fake_process),
    ]
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        client = TestClient(main.app)
        image_response = client.post('/api/v1/webhooks/snowluma?token=snowluma', json={
            'post_type': 'message',
            'message_type': 'group',
            'group_id': 1072756612,
            'user_id': 10001,
            'self_id': 2267236706,
            'message_id': 15989100,
            'message_format': 'array',
            'raw_message': '[图片]',
            'message': [{'type': 'image', 'data': {'url': 'https://example.invalid/non-at.jpg'}}],
            'sender': {'nickname': 'Tester', 'card': 'TesterCard', 'role': 'member'},
        })
        second_image_response = client.post('/api/v1/webhooks/snowluma?token=snowluma', json={
            'post_type': 'message',
            'message_type': 'group',
            'group_id': 1072756612,
            'user_id': 10001,
            'self_id': 2267236706,
            'message_id': 15989102,
            'message_format': 'array',
            'raw_message': '[图片]',
            'message': [{'type': 'image', 'data': {'url': 'https://example.invalid/non-at-2.jpg'}}],
            'sender': {'nickname': 'Tester', 'card': 'TesterCard', 'role': 'member'},
        })
        text_response = client.post('/api/v1/webhooks/snowluma?token=snowluma', json={
            'post_type': 'message',
            'message_type': 'group',
            'group_id': 1072756612,
            'user_id': 10001,
            'self_id': 2267236706,
            'message_id': 15989103,
            'message_format': 'array',
            'raw_message': '[CQ:at,qq=2267236706] 看图',
            'message': [
                {'type': 'at', 'data': {'qq': '2267236706', 'name': 'Alyx'}},
                {'type': 'text', 'data': {'text': ' 看图'}},
            ],
            'sender': {'nickname': 'Tester', 'card': 'TesterCard', 'role': 'member'},
        })

    assert image_response.status_code == 200, image_response.text
    assert image_response.json().get('reason') == 'non_at_image_tick_owned', image_response.text
    assert second_image_response.status_code == 200, second_image_response.text
    assert second_image_response.json().get('reason') == 'non_at_image_tick_owned', second_image_response.text
    assert text_response.status_code == 200, text_response.text
    assert len(dispatched) == 1
    media = dispatched[0]['envelope'].get('media')
    assert media == {'images': [], 'audio': [], 'files': []}
    assert len([seg for seg in dispatched[0]['message_segments'] if seg.get('type') == 'image']) == 0
    assert any(name == 'non_at_image_not_paired_with_later_mention' for name, _ in events)
    assert not any(name == 'mentioned_image_paired_with_text' for name, _ in events)
    assert not any(name == 'observed_non_at_image_listening_path_archived' for name, _ in events)


def test_snowluma_mentioned_images_pair_with_later_text_once():
    from fastapi.testclient import TestClient

    spec = importlib.util.spec_from_file_location('qqa_app_main_for_mentioned_image_pairing_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    main.MENTIONED_IMAGE_TEXT_PAIRER.clear()

    dispatched: list[dict] = []

    def fake_process(envelope, body, allow_debug_skip_rate_limit, raw_text, clean_content, message_segments, scene, user_id, group_id, display_name, sender_card, nickname, sender_title, sender_role, ingress_started_at, observed_non_at=False, reply_to_bot_mention=False):
        dispatched.append({
            'envelope': envelope,
            'body': body,
            'raw_text': raw_text,
            'clean_content': clean_content,
            'message_segments': message_segments,
            'scene': scene,
            'user_id': user_id,
            'group_id': group_id,
        })

    class FakeThread:
        def __init__(self, target, args=(), daemon=False):
            self.target = target
            self.args = args
            self.daemon = daemon

        def start(self):
            self.target(*self.args)

    events: list[tuple[str, dict]] = []
    patches = [
        Patch(main, 'audit', lambda event_type, payload=None: events.append((event_type, payload or {}))),
        Patch(main, 'should_suppress_duplicate_inbound', lambda *args, **kwargs: False),
        Patch(main, 'group_message_access_decision', lambda group_id: (True, '')),
        Patch(main, 'check_and_apply_group_spam_guard', lambda **kwargs: {'handled': False}),
        Patch(main, '_capture_group_memory', lambda *args, **kwargs: True),
        Patch(main, '_process_team_match_due_tasks', lambda *args, **kwargs: None),
        Patch(main.threading, 'Thread', FakeThread),
        Patch(main, '_process_snowluma_message_async', fake_process),
    ]
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        client = TestClient(main.app)
        image_one_response = client.post('/api/v1/webhooks/snowluma?token=snowluma', json={
            'post_type': 'message', 'message_type': 'group', 'group_id': 1072756612,
            'user_id': 10003, 'self_id': 2267236706, 'message_id': 15989120,
            'message_format': 'array', 'raw_message': '[CQ:at,qq=2267236706] [图片]',
            'message': [
                {'type': 'at', 'data': {'qq': '2267236706', 'name': 'Alyx'}},
                {'type': 'image', 'data': {'url': 'https://example.invalid/mentioned-1.jpg'}},
            ],
            'sender': {'nickname': 'Tester', 'card': 'TesterCard', 'role': 'member'},
        })
        image_two_response = client.post('/api/v1/webhooks/snowluma?token=snowluma', json={
            'post_type': 'message', 'message_type': 'group', 'group_id': 1072756612,
            'user_id': 10003, 'self_id': 2267236706, 'message_id': 15989121,
            'message_format': 'array', 'raw_message': '[CQ:at,qq=2267236706] [图片]',
            'message': [
                {'type': 'at', 'data': {'qq': '2267236706', 'name': 'Alyx'}},
                {'type': 'image', 'data': {'url': 'https://example.invalid/mentioned-2.jpg'}},
            ],
            'sender': {'nickname': 'Tester', 'card': 'TesterCard', 'role': 'member'},
        })
        text_response = client.post('/api/v1/webhooks/snowluma?token=snowluma', json={
            'post_type': 'message', 'message_type': 'group', 'group_id': 1072756612,
            'user_id': 10003, 'self_id': 2267236706, 'message_id': 15989122,
            'message_format': 'array', 'raw_message': '[CQ:at,qq=2267236706] 看这两张图',
            'message': [
                {'type': 'at', 'data': {'qq': '2267236706', 'name': 'Alyx'}},
                {'type': 'text', 'data': {'text': ' 看这两张图'}},
            ],
            'sender': {'nickname': 'Tester', 'card': 'TesterCard', 'role': 'member'},
        })

    assert image_one_response.status_code == 200, image_one_response.text
    assert image_one_response.json() == {'accepted': True, 'queued': True, 'reason': 'mentioned_image_waiting_text'}, image_one_response.text
    assert image_two_response.status_code == 200, image_two_response.text
    assert image_two_response.json() == {'accepted': True, 'queued': True, 'reason': 'mentioned_image_waiting_text'}, image_two_response.text
    assert text_response.status_code == 200, text_response.text
    assert len(dispatched) == 1
    routed = dispatched[0]
    assert [item['url'] for item in routed['envelope']['media']['images']] == [
        'https://example.invalid/mentioned-1.jpg',
        'https://example.invalid/mentioned-2.jpg',
    ]
    assert routed['body']['paired_image_message_id'] == '15989120'
    assert routed['body']['paired_image_message_ids'] == ['15989120', '15989121']
    assert routed['raw_text'] == '看这两张图', routed
    assert routed['clean_content'] == '看这两张图', routed
    assert [segment.get('type') for segment in routed['message_segments']] == ['at', 'image', 'at', 'image', 'at', 'text']
    assert len([payload for name, payload in events if name == 'mentioned_image_held_for_text']) == 2
    assert len([payload for name, payload in events if name == 'mentioned_image_paired_with_text']) == 1


def test_mentioned_image_text_pairer_preserves_isolation_ttl_and_media_contract():
    from app.inbound_media_pairing import MentionedImageTextPairer

    clock = {'now': 0.0}
    pairer = MentionedImageTextPairer(ttl_seconds=3, max_entries=2, clock=lambda: clock['now'])

    def hold(group_id: str, user_id: str, message_id: str, image: str, memory: bool = False):
        return pairer.hold(
            {'message_id': message_id, 'media': {'images': [{'url': image}], 'audio': ['held-audio'], 'files': ['held-file']}},
            {}, '[图片]', '[图片]', [{'type': 'image', 'data': {'url': image}}],
            group_id=group_id, user_id=user_id, display_name='', sender_card='', nickname='',
            sender_title='', sender_role='', ingress_started_at=clock['now'], group_memory_recorded=memory,
        )

    hold('g', 'u', 'one', 'https://example.invalid/one.jpg')
    clock['now'] = 1.0
    hold('g', 'u', 'two', 'https://example.invalid/two.jpg', memory=True)
    assert pairer.pop('other-group', 'u') is None
    assert pairer.pop('g', 'other-user') is None
    held = pairer.pop('g', 'u')
    assert held is not None
    merged, body, raw, clean, segments, memory_recorded = pairer.merge(
        {'message_id': 'text', 'media': {'images': [], 'audio': ['text-audio'], 'files': ['text-file']}},
        {}, '说明', '说明', [{'type': 'text', 'data': {'text': '说明'}}], held,
    )
    assert [item['url'] for item in merged['media']['images']] == ['https://example.invalid/one.jpg', 'https://example.invalid/two.jpg']
    assert merged['media']['audio'] == ['text-audio']
    assert merged['media']['files'] == ['text-file']
    assert body['paired_image_message_ids'] == ['one', 'two']
    assert raw == clean == '说明'
    assert [segment['type'] for segment in segments] == ['image', 'image', 'text']
    assert memory_recorded is True

    hold('ttl', 'u', 'expired', 'https://example.invalid/expired.jpg')
    clock['now'] = 4.1
    assert pairer.pop('ttl', 'u') is None

    clock['now'] = 10.0
    hold('cap-one', 'u', 'cap-one', 'https://example.invalid/cap-one.jpg')
    clock['now'] = 11.0
    hold('cap-two', 'u', 'cap-two', 'https://example.invalid/cap-two.jpg')
    clock['now'] = 12.0
    hold('cap-three', 'u', 'cap-three', 'https://example.invalid/cap-three.jpg')
    assert pairer.pop('cap-one', 'u') is None
    assert pairer.pop('cap-two', 'u') is not None
    assert pairer.pop('cap-three', 'u') is not None

    self_at = {'type': 'at', 'data': {'qq': '2267236706', 'name': 'Alyx'}}
    image = {'type': 'image', 'data': {'url': 'https://example.invalid/image.jpg'}}
    assert pairer.is_explicit_self_mention_image_only([self_at, image], '2267236706') is True
    assert pairer.is_explicit_self_mention_image_only([image], '2267236706') is False
    assert pairer.is_explicit_self_mention_image_only([{'type': 'text', 'data': {'text': ' '}}, image], '2267236706') is False
    assert pairer.is_explicit_self_mention_image_only([self_at, image, {'type': 'text', 'data': {'text': '说明'}}], '2267236706') is False
    assert pairer.is_explicit_self_mention_image_only([self_at, image, {'type': 'at', 'data': {'qq': 'other'}}], '2267236706') is False
    assert pairer.is_explicit_self_mention_image_only([self_at, {'type': 'image', 'data': {'summary': '[动画表情]'}}], '2267236706') is False
    assert pairer.is_explicit_self_mention_image_only([{'type': 'at', 'data': {'qq': 'other'}}, image], '2267236706') is False
    assert pairer.text_without_explicit_self_mentions([self_at, {'type': 'text', 'data': {'text': ' 看图'}}], '2267236706', '@Alyx 看图') == '看图'

    main_source = (Path(__file__).resolve().parents[1] / 'app' / 'main.py').read_text(encoding='utf-8')
    pairer_source = (Path(__file__).resolve().parents[1] / 'app' / 'inbound_media_pairing.py').read_text(encoding='utf-8')
    for retired_name in ('MENTIONED_IMAGE_TEXT_HOLD', '_hold_mentioned_image_for_text', '_pop_mentioned_image_for_text', '_merge_mentioned_image_with_text'):
        assert retired_name not in main_source
    for forbidden_import in ('app.main', 'router', 'plugins'):
        assert forbidden_import not in pairer_source


def test_main_inbound_image_predicate_is_structural_before_media_transfer_policy():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_inbound_image_predicate_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)

    assert main._has_inbound_image({'images': [{'url': 'https://example.invalid/image.jpg'}]}, []) is True
    assert main._has_inbound_image({}, [{'type': 'image', 'data': {}}]) is True
    assert main._has_inbound_image(None, [{'type': 'text', 'data': {'text': 'not an image'}}, 'malformed']) is False
    assert main._has_inbound_image({'images': []}, None) is False


def test_snowluma_non_at_sticker_does_not_feed_later_mentioned_text():
    from fastapi.testclient import TestClient

    spec = importlib.util.spec_from_file_location('qqa_app_main_for_mentioned_sticker_hold_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    main.MENTIONED_IMAGE_TEXT_PAIRER.clear()

    dispatched: list[dict] = []

    def fake_process(envelope, body, allow_debug_skip_rate_limit, raw_text, clean_content, message_segments, scene, user_id, group_id, display_name, sender_card, nickname, sender_title, sender_role, ingress_started_at, observed_non_at=False, reply_to_bot_mention=False):
        dispatched.append({'envelope': envelope, 'message_segments': message_segments})

    class FakeThread:
        def __init__(self, target, args=(), daemon=False):
            self.target = target
            self.args = args
            self.daemon = daemon

        def start(self):
            self.target(*self.args)

    events: list[tuple[str, dict]] = []
    patches = [
        Patch(main, 'audit', lambda event_type, payload=None: events.append((event_type, payload or {}))),
        Patch(main, 'should_suppress_duplicate_inbound', lambda *args, **kwargs: False),
        Patch(main, 'group_message_access_decision', lambda group_id: (True, '')),
        Patch(main, 'check_and_apply_group_spam_guard', lambda **kwargs: {'handled': False}),
        Patch(main, '_capture_group_memory', lambda *args, **kwargs: True),
        Patch(main, 'non_at_group_route', lambda *args, **kwargs: None),
        Patch(main, '_process_team_match_due_tasks', lambda *args, **kwargs: None),
        Patch(main, '_team_match_keyword_hit', lambda *args, **kwargs: False),
        Patch(main.threading, 'Thread', FakeThread),
        Patch(main, '_process_snowluma_message_async', fake_process),
    ]
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        client = TestClient(main.app)
        sticker_response = client.post('/api/v1/webhooks/snowluma?token=snowluma', json={
            'post_type': 'message',
            'message_type': 'group',
            'group_id': 1072756612,
            'user_id': 10002,
            'self_id': 2267236706,
            'message_id': 15989110,
            'message_format': 'array',
            'raw_message': '[动画表情]',
            'message': [{'type': 'image', 'data': {'summary': '[动画表情]', 'sub_type': 1, 'url': 'https://example.invalid/sticker.jpg'}}],
            'sender': {'nickname': 'Tester', 'card': 'TesterCard', 'role': 'member'},
        })
        text_response = client.post('/api/v1/webhooks/snowluma?token=snowluma', json={
            'post_type': 'message',
            'message_type': 'group',
            'group_id': 1072756612,
            'user_id': 10002,
            'self_id': 2267236706,
            'message_id': 15989111,
            'message_format': 'array',
            'raw_message': '[CQ:at,qq=2267236706] 看图',
            'message': [
                {'type': 'at', 'data': {'qq': '2267236706', 'name': 'Alyx'}},
                {'type': 'text', 'data': {'text': ' 看图'}},
            ],
            'sender': {'nickname': 'Tester', 'card': 'TesterCard', 'role': 'member'},
        })

    assert sticker_response.status_code == 200, sticker_response.text
    assert sticker_response.json().get('reason') == 'non_at_image_tick_owned', sticker_response.text
    assert text_response.status_code == 200, text_response.text
    assert len(dispatched) == 1
    assert dispatched[0]['envelope'].get('media') == {'images': [], 'audio': [], 'files': []}
    assert not any(name == 'mentioned_image_paired_with_text' for name, _ in events)


def test_main_group_target_user_image_is_recalled_before_downstream_routes():
    from fastapi.testclient import TestClient
    from plugins.moderation import group_recall_policy

    spec = importlib.util.spec_from_file_location('qqa_app_main_for_target_image_recall_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)

    delete_calls: list[str] = []

    class FakeSnowluma:
        def delete_msg(self, message_id):
            delete_calls.append(str(message_id))
            return {'ok': True, 'status_code': 200}

    patches = [
        Patch(main, 'audit', lambda *args, **kwargs: None),
        Patch(main, 'group_message_access_decision', lambda group_id: (True, '')),
        Patch(main, 'should_suppress_duplicate_inbound', lambda *_args, **_kwargs: False),
        Patch(main, 'staging_outbound_dry_run', lambda: False),
        Patch(group_recall_policy, 'get_snowluma_client', lambda: FakeSnowluma()),
        Patch(group_recall_policy, 'message_transport', lambda *_args, **_kwargs: ('snowluma', FakeSnowluma())),
        Patch(main, 'check_and_apply_group_spam_guard', lambda **kwargs: (_ for _ in ()).throw(AssertionError('spam guard should not run after target image recall'))),
        Patch(main, '_capture_group_memory', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('group memory should not run after target image recall'))),
        Patch(main, '_queue_observed_non_at_group_message', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('observed queue should not run after target image recall'))),
    ]
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma?token=snowluma', json={
            'post_type': 'message',
            'message_type': 'group',
            'group_id': 111840729,
            'user_id': 2742375406,
            'self_id': 2267236706,
            'message_id': 2742375406999,
            'message_format': 'array',
            'raw_message': '[图片]',
            'message': [{'type': 'image', 'data': {'url': 'https://example.invalid/image.jpg'}}],
            'sender': {'nickname': 'Target', 'card': 'TargetCard', 'role': 'member'},
        })

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload.get('reason') == 'main_group_target_image_recall', payload
    assert payload.get('target_image_recall', {}).get('ok') is True
    assert delete_calls == ['2742375406999']


def _retired_target_user_group_message_is_recalled_before_downstream_routes():
    from fastapi.testclient import TestClient

    spec = importlib.util.spec_from_file_location('qqa_app_main_for_target_group_message_recall_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)

    delete_calls: list[str] = []
    state_dir = tempfile.TemporaryDirectory()

    class FakeSnowluma:
        def delete_msg(self, message_id):
            delete_calls.append(str(message_id))
            return {'ok': True, 'status_code': 200}

    patches = [
        Patch(main, 'audit', lambda *args, **kwargs: None),
        Patch(main, 'group_message_access_decision', lambda group_id: (True, '')),
        Patch(main, 'staging_outbound_dry_run', lambda: False),
        Patch(main, 'GROUP_MESSAGE_RECALL_STATE_PATH', Path(state_dir.name) / 'group_message_recall_restrictions.json'),
        Patch(main, 'get_snowluma_client', lambda: FakeSnowluma()),
        Patch(main, 'check_and_apply_group_spam_guard', lambda **kwargs: (_ for _ in ()).throw(AssertionError('spam guard should not run after target group recall'))),
        Patch(main, '_capture_group_memory', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('group memory should not run after target group recall'))),
        Patch(main, '_queue_observed_non_at_group_message', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('observed queue should not run after target group recall'))),
    ]
    with state_dir:
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            response = TestClient(main.app).post('/api/v1/webhooks/snowluma?token=snowluma', json={
                'post_type': 'message',
                'message_type': 'group',
                'group_id': 111840729,
                'user_id': 1736651719,
                'self_id': 2267236706,
                'message_id': 1736651719001,
                'message_format': 'array',
                'raw_message': '这条会被前置撤回',
                'message': [{'type': 'text', 'data': {'text': '这条会被前置撤回'}}],
                'sender': {'nickname': 'Target', 'card': 'TargetCard', 'role': 'member'},
            })

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload.get('reason') == 'target_group_message_recall'
    assert payload.get('target_group_recall', {}).get('ok') is True
    assert delete_calls == ['1736651719001']


def _retired_target_user_group_message_recall_retries_snowluma_timeout():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_target_group_message_recall_retry_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)

    delete_calls: list[str] = []
    events: list[tuple[str, dict]] = []
    results = [
        {'ok': False, 'status_code': 200, 'error': 'snowluma_api_failed', 'body': {'message': 'Timeout: recallMsg'}},
        {'ok': True, 'status_code': 200},
    ]

    class FakeSnowluma:
        def delete_msg(self, message_id):
            delete_calls.append(str(message_id))
            return results.pop(0)

    with tempfile.TemporaryDirectory() as tmpdir:
        patches = [
            Patch(main, 'audit', lambda event, payload=None: events.append((event, payload or {}))),
            Patch(main, 'GROUP_MESSAGE_RECALL_STATE_PATH', Path(tmpdir) / 'group_message_recall_restrictions.json'),
            Patch(main, 'get_snowluma_client', lambda: FakeSnowluma()),
            Patch(main.time, 'sleep', lambda _seconds: None),
        ]
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            result = main._recall_target_group_message(
                group_id='111840729',
                user_id='1736651719',
                message_id='1736651719003',
                dry_run=False,
            )

    assert result == {'handled': True, 'action': 'delete_msg', 'reason': 'target_group_message_recall', 'ok': True}
    assert delete_calls == ['1736651719003', '1736651719003']
    assert any(event == 'recall_delete_retry_scheduled' for event, _payload in events)
    recalled = [payload for event, payload in events if event == 'target_group_message_recalled'][-1]
    assert recalled['ok'] is True
    assert recalled['attempts'] == 2


def _retired_target_user_group_recall_unlock_requires_private_hhc_story_confession():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_target_group_recall_unlock_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)

    events: list[tuple[str, dict]] = []
    with tempfile.TemporaryDirectory() as tmpdir:
        state_path = Path(tmpdir) / 'group_message_recall_restrictions.json'
        patches = [
            Patch(main, 'audit', lambda event, payload=None: events.append((event, payload or {}))),
            Patch(main, 'GROUP_MESSAGE_RECALL_STATE_PATH', state_path),
        ]
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)

            assert main._is_group_message_recall_restricted('1736651719') is True
            group_attempt = main._maybe_unlock_target_group_message_recall(
                scene='group',
                user_id='1736651719',
                text='我忏悔自己不该乱编HHC野史故事',
            )
            assert group_attempt == {'handled': False, 'reason': 'not_target_private'}
            assert main._is_group_message_recall_restricted('1736651719') is True

            weak_private_attempt = main._maybe_unlock_target_group_message_recall(
                scene='private',
                user_id='1736651719',
                text='我以后不乱说了',
            )
            assert weak_private_attempt == {'handled': False, 'reason': 'confession_not_matched'}
            assert main._is_group_message_recall_restricted('1736651719') is True

            other_user_attempt = main._maybe_unlock_target_group_message_recall(
                scene='private',
                user_id='10001',
                text='我忏悔自己不该乱编HHC野史故事',
            )
            assert other_user_attempt == {'handled': False, 'reason': 'not_target_private'}
            assert main._is_group_message_recall_restricted('1736651719') is True

            unlock = main._maybe_unlock_target_group_message_recall(
                scene='private',
                user_id='1736651719',
                text='我忏悔自己不该乱编HHC野史故事',
            )
            assert unlock == {'handled': True, 'unlocked': True, 'reason': 'private_hhc_story_confession'}
            assert main._is_group_message_recall_restricted('1736651719') is False
            assert main._recall_target_group_message(group_id='111840729', user_id='1736651719', message_id='1736651719002', dry_run=True) == {'handled': False, 'reason': 'not_target'}
            saved = state_path.read_text(encoding='utf-8')
            assert '"restricted_user_ids": []' in saved
            assert any(event == 'target_group_message_recall_unlocked' for event, _payload in events)


def test_main_group_target_user_text_is_not_recalled():
    from fastapi.testclient import TestClient

    spec = importlib.util.spec_from_file_location('qqa_app_main_for_target_text_no_recall_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)

    delete_calls: list[str] = []
    queue_calls: list[dict] = []

    class FakeSnowluma:
        def delete_msg(self, message_id):
            delete_calls.append(str(message_id))
            return {'ok': True, 'status_code': 200}

    patches = [
        Patch(main, 'audit', lambda *args, **kwargs: None),
        Patch(main, 'group_message_access_decision', lambda group_id: (True, '')),
        Patch(main, 'staging_outbound_dry_run', lambda: False),
        Patch(main, 'get_snowluma_client', lambda: FakeSnowluma()),
        Patch(main, 'check_and_apply_group_spam_guard', lambda **kwargs: {'handled': False}),
        Patch(main, '_capture_group_memory', lambda *args, **kwargs: True),
        Patch(main, 'non_at_group_route', lambda *args, **kwargs: None),
        Patch(main, '_process_team_match_due_tasks', lambda *args, **kwargs: None),
        Patch(main, '_team_match_keyword_hit', lambda *args, **kwargs: False),
        Patch(main, '_queue_observed_non_at_group_message', lambda *args, **kwargs: queue_calls.append({'args': args, 'kwargs': kwargs}) or True),
    ]
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma?token=snowluma', json={
            'post_type': 'message',
            'message_type': 'group',
            'group_id': 111840729,
            'user_id': 2742375406,
            'self_id': 2267236706,
            'message_id': 2742375406002,
            'message_format': 'array',
            'raw_message': '这是一条普通文字消息',
            'message': [{'type': 'text', 'data': {'text': '这是一条普通文字消息'}}],
            'sender': {'nickname': 'Target', 'card': 'TargetCard', 'role': 'member'},
        })

    assert response.status_code == 200, response.text
    assert response.json().get('reason') == 'observed_non_at_qqma'
    assert delete_calls == []
    assert queue_calls


def test_snowluma_at_bot_message_is_not_queued_as_observed_non_at():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_observed_at_skip_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    started: list[dict] = []
    events: list[tuple[str, dict]] = []

    class FakeThread:
        def __init__(self, *, target, args=(), daemon=False):
            self.target = target
            self.args = args
            self.daemon = daemon
        def start(self):
            started.append({'target': self.target, 'args': self.args, 'daemon': self.daemon})

    old_thread = main.threading.Thread
    old_audit = main.audit
    old_active = main._join_workflows_newcomer_followup_active
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda event, payload=None: events.append((event, payload or {}))
        main._join_workflows_newcomer_followup_active = lambda *a, **k: False
        queued = main._queue_observed_non_at_group_message(
            {'message_id': 'snowluma-at-observed-skip', 'account_ref': {'self_id': '3889001743'}},
            {'message_type': 'group'},
            False,
            '@Alyx 这是一条超过十个字的直接对话消息',
            '这是一条超过十个字的直接对话消息',
            [{'type': 'at', 'data': {'qq': '3889001743', 'name': 'Alyx'}}, {'type': 'text', 'data': {'text': ' 这是一条超过十个字的直接对话消息'}}],
            'group',
            '1174708123',
            '894271601',
            'Tester',
            '',
            '',
            '',
            '',
            0.0,
            group_memory_recorded=True,
        )
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main._join_workflows_newcomer_followup_active = old_active
    assert queued is False
    assert started == []
    assert any(name == 'observed_non_at_queue_skipped_bot_mention' for name, _ in events)


def test_snowluma_at_bot_only_webhook_enters_main_route_with_blank_content():
    from fastapi.testclient import TestClient

    spec = importlib.util.spec_from_file_location('qqa_app_main_for_at_only_webhook_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    processed: list[tuple] = []
    events: list[tuple[str, dict]] = []

    class FakeThread:
        def __init__(self, *, target, args=(), daemon=False):
            self.target = target
            self.args = args
            self.daemon = daemon
        def start(self):
            raise AssertionError('direct bot mention must not be dispatched through a daemon thread')

    def fake_process(*args, **kwargs):
        processed.append(args)

    patches = [
        Patch(main, 'threading', type('ThreadModule', (), {'Thread': FakeThread})),
        Patch(main, 'audit', lambda event, payload=None: events.append((event, payload or {}))),
        Patch(main, '_process_snowluma_message_guarded', fake_process),
        Patch(main, 'group_message_access_decision', lambda group_id: (True, '')),
        Patch(main, 'check_and_apply_group_spam_guard', lambda **kwargs: {'handled': False}),
        Patch(main, '_capture_group_memory', lambda *args, **kwargs: False),
        Patch(main, 'staging_outbound_dry_run', lambda: False),
    ]
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma?token=snowluma', json={
            'post_type': 'message',
            'message_type': 'group',
            'group_id': 1072756612,
            'user_id': 10001,
            'self_id': 2267236706,
            'message_id': 15989099,
            'message_format': 'array',
            'raw_message': '[CQ:at,qq=2267236706]',
            'message': [{'type': 'at', 'data': {'qq': '2267236706', 'name': 'Alyx'}}],
            'sender': {'nickname': 'Tester', 'card': 'TesterCard', 'role': 'member'},
        })

    assert response.status_code == 200, response.text
    assert response.json().get('processed') is True
    assert response.json().get('reason') != 'empty_mentioned_message'
    assert len(processed) == 1
    assert processed[0][4] == '@Alyx'
    normalized = next(payload for name, payload in events if name == 'inbound_text_normalized')
    assert normalized['is_at_bot'] is True
    assert normalized['clean_content'] == '@Alyx'
    assert not any(name == 'empty_mentioned_message_suppressed' for name, _ in events)


def test_snowluma_processing_guard_logs_exceptions():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_processing_guard_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    events: list[tuple[str, dict]] = []

    def boom(*args, **kwargs):
        raise RuntimeError('synthetic failure')

    envelope = {
        'message_id': 'guarded-message',
        'conversation_ref': {'id': '111840729'},
        'user_ref': {'id': '1351832451'},
    }
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(main, 'audit', lambda event, payload=None: events.append((event, payload or {}))))
        stack.enter_context(Patch(main, '_process_snowluma_message_async', boom))
        main._process_snowluma_message_guarded(envelope)

    failure = next(payload for name, payload in events if name == 'snowluma_message_processing_failed')
    assert failure['message_id'] == 'guarded-message'
    assert failure['group_id'] == '111840729'
    assert failure['user_id'] == '1351832451'
    assert failure['exception_type'] == 'RuntimeError'



def test_snowluma_non_at_group_path_ignores_pure_image_without_image_branch():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_observed_image_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    started: list[dict] = []
    events: list[tuple[str, dict]] = []

    class FakeThread:
        def __init__(self, *, target, args=(), daemon=False):
            self.target = target
            self.args = args
            self.daemon = daemon
        def start(self):
            started.append({'target': self.target, 'args': self.args, 'daemon': self.daemon})

    old_thread = main.threading.Thread
    old_audit = main.audit
    old_active = main._join_workflows_newcomer_followup_active
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda event_type, payload: events.append((event_type, payload))
        main._join_workflows_newcomer_followup_active = lambda *a, **k: False
        queued = main._queue_observed_non_at_group_message(
            {'message_id': 'pure-image', 'media': {'images': [{'url': 'https://example.invalid/pure.jpg'}], 'audio': [], 'files': []}},
            {}, False, '', '', [{'type': 'image', 'data': {'url': 'https://example.invalid/pure.jpg'}}],
            'group', 'u', '894271601', 'd', '', '', '', '', 0.0,
            group_memory_recorded=False,
        )
        assert queued is False
        assert len(started) == 0
        skipped_event = next(payload for name, payload in events if name == 'non_at_group_observed_queue_skipped_empty')
        assert skipped_event['message_id'] == 'pure-image'
        assert not any(name == 'observed_non_at_image_listening_path_archived' for name, _payload in events)
        held = main.MENTIONED_IMAGE_TEXT_PAIRER.pop('894271601', 'u')
        assert held is None

        queued_other = main._queue_observed_non_at_group_message(
            {'message_id': 'other-text'}, {}, False,
            '这是另一个用户发送的配图说明文字', '这是另一个用户发送的配图说明文字', [],
            'group', 'other-user', '894271601', 'Other', '', '', '', '', 0.0,
            group_memory_recorded=True,
        )
        assert queued_other is False
        assert len(started) == 0
        assert main.MENTIONED_IMAGE_TEXT_PAIRER.pop('894271601', 'other-user') is None

        queued_text = main._queue_observed_non_at_group_message(
            {'message_id': 'same-user-text'}, {}, False,
            '这是同一个用户补充的配图说明文字', '这是同一个用户补充的配图说明文字', [],
            'group', 'u', '894271601', 'd', '', '', '', '', 0.0,
            group_memory_recorded=True,
        )
        assert queued_text is False
        assert len(started) == 0
        assert not any(name == 'mentioned_image_paired_with_text' for name, _payload in events)
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main._join_workflows_newcomer_followup_active = old_active


def test_snowluma_non_at_group_path_skips_ten_chars_text_for_tick():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_observed_test_short', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    started: list[dict] = []

    class FakeThread:
        def __init__(self, *, target, args=(), daemon=False):
            pass
        def start(self):
            started.append({})

    old_thread = main.threading.Thread
    old_audit = main.audit
    old_active = main._join_workflows_newcomer_followup_active
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda *a, **k: None
        main._join_workflows_newcomer_followup_active = lambda *a, **k: False
        queued = main._queue_observed_non_at_group_message({'message_id': 'short'}, {}, False, '一二三四五六七八九十', '一二三四五六七八九十', [], 'group', 'u', '894271601', 'd', '', '', '', '', 0.0, group_memory_recorded=True)
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main._join_workflows_newcomer_followup_active = old_active
    assert queued is False
    assert len(started) == 0


def test_snowluma_non_at_group_path_queues_forward_card_short_text():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_observed_test_forward_short', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    started: list[dict] = []

    class FakeThread:
        def __init__(self, *, target, args=(), daemon=False):
            self.target = target
            self.args = args
            self.daemon = daemon
        def start(self):
            started.append({'target': self.target, 'args': self.args, 'daemon': self.daemon})

    old_thread = main.threading.Thread
    old_audit = main.audit
    old_active = main._join_workflows_newcomer_followup_active
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda *a, **k: None
        main._join_workflows_newcomer_followup_active = lambda *a, **k: False
        queued = main._queue_observed_non_at_group_message(
            {'message_id': 'forward-short', 'media': {'images': [], 'audio': [], 'files': []}},
            {}, False, '看', '看', [{'type': 'forward', 'data': {'id': '123'}}],
            'group', 'u', '894271601', 'd', '', '', '', '', 0.0, group_memory_recorded=True,
        )
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main._join_workflows_newcomer_followup_active = old_active
    assert queued is True
    assert len(started) == 1


def test_snowluma_non_at_group_path_skips_reply_only_short_text():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_observed_test_reply_short', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    started: list[dict] = []
    events: list[tuple[str, dict]] = []

    class FakeThread:
        def __init__(self, *, target, args=(), daemon=False):
            self.target = target
            self.args = args
            self.daemon = daemon
        def start(self):
            started.append({'target': self.target, 'args': self.args, 'daemon': self.daemon})

    old_thread = main.threading.Thread
    old_audit = main.audit
    old_active = main._join_workflows_newcomer_followup_active
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda name, payload=None: events.append((name, payload or {}))
        main._join_workflows_newcomer_followup_active = lambda *a, **k: False
        queued = main._queue_observed_non_at_group_message(
            {'message_id': 'reply-short', 'media': {'images': [], 'audio': [], 'files': []}},
            {}, False, '[reply 123] 看', '看', [{'type': 'reply', 'data': {'id': '123'}}],
            'group', 'u', '894271601', 'd', '', '', '', '', 0.0, group_memory_recorded=True,
        )
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main._join_workflows_newcomer_followup_active = old_active
    assert queued is False
    assert len(started) == 0
    assert any(name == 'non_at_group_observed_queue_skipped_tick_owned' for name, _ in events)


def test_snowluma_non_at_group_path_skips_eleven_chars_text_for_tick():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_observed_test_ten', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    started: list[dict] = []

    class FakeThread:
        def __init__(self, *, target, args=(), daemon=False):
            self.target = target
            self.args = args
            self.daemon = daemon
        def start(self):
            started.append({'target': self.target, 'args': self.args, 'daemon': self.daemon})

    old_thread = main.threading.Thread
    old_audit = main.audit
    old_active = main._join_workflows_newcomer_followup_active
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda *a, **k: None
        main._join_workflows_newcomer_followup_active = lambda *a, **k: False
        queued = main._queue_observed_non_at_group_message({'message_id': 'six'}, {}, False, '一二三四五六七八九十一', '一二三四五六七八九十一', [], 'group', 'u', '894271601', 'd', '', '', '', '', 0.0, group_memory_recorded=True)
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main._join_workflows_newcomer_followup_active = old_active
    assert queued is False
    assert len(started) == 0


def test_observed_image_text_is_tick_owned_without_image_branch():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_observed_image_idle_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    started: list[dict] = []
    events: list[tuple[str, dict]] = []

    class FakeThread:
        def __init__(self, *, target, args=(), daemon=False):
            self.target = target
            self.args = args
            self.daemon = daemon
        def start(self):
            started.append({'target': self.target, 'args': self.args, 'daemon': self.daemon})

    old_thread = main.threading.Thread
    old_audit = main.audit
    old_active = main._join_workflows_newcomer_followup_active
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda event_type, payload: events.append((event_type, payload))
        main._join_workflows_newcomer_followup_active = lambda *a, **k: False
        envelope = {
            'message_id': 'image-text-msg',
            'account_ref': {'self_id': '2267236706'},
            'media': {'images': [{'url': 'https://example.invalid/a.jpg'}]},
        }
        segments = [
            {'type': 'text', 'data': {'text': '看这个安全提醒怎么回事'}},
            {'type': 'image', 'data': {'url': 'https://example.invalid/a.jpg'}},
        ]
        queued = main._queue_observed_non_at_group_message(envelope, {}, False, '看这个安全提醒怎么回事', '看这个安全提醒怎么回事', segments, 'group', 'u', '111', 'd', '', '', '', '', 0.0, group_memory_recorded=True)
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main._join_workflows_newcomer_followup_active = old_active
    assert queued is False
    assert len(started) == 0
    assert any(name == 'non_at_group_observed_queue_skipped_tick_owned' for name, _payload in events)
    assert not any(name == 'observed_non_at_image_listening_path_archived' for name, _payload in events)
    assert not any(name == 'non_at_group_observed_queued' for name, _payload in events)



def test_router_expands_forward_card_text_before_qqma_payload():
    calls: list[dict] = []
    patches = _base_patches(calls)
    forward_result = [{
        'ok': True,
        'forward_id': '7643185700378512830',
        'records': [{'sender': '甲', 'user_id': '10001', 'time': '', 'text': '转发记录里的真实聊天内容'}],
        'truncated': False,
    }]
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15], \
        Patch(router.snowluma_forward_records, 'fetch_forward_records_from_message', lambda segments, text=None, limit_per_forward=50: forward_result if any(isinstance(seg, dict) and seg.get('type') == 'forward' for seg in (segments or [])) else []), \
        Patch(router.snowluma_forward_records, 'format_forward_records_for_observed', lambda records: '【合并转发聊天记录内容】7643185700378512830\n1. 甲(10001): 转发记录里的真实聊天内容'):
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '[合并转发聊天记录卡片:id=7643185700378512830]',
            message_id='observed-forward-card', display_name='Leon', raw_text='[合并转发聊天记录卡片:id=7643185700378512830]', message_segments=[{'type': 'forward', 'data': {'id': '7643185700378512830'}}],
        )
    assert reply == '__NO_REPLY__'
    assert len(calls) == 1
    payload = calls[0]['payload']
    assert payload['task_type'] == 'observed_group_chat'
    assert '【合并转发聊天记录内容】7643185700378512830' in payload['current_user_message']
    assert '转发记录里的真实聊天内容' in payload['current_user_message']
    assert any(e.get('event_type') == 'snowluma_forward_records_context_loaded' for e in events)

def test_snowluma_newcomer_non_at_group_path_queues_short_text():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_newcomer_short_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    started: list[dict] = []

    class FakeThread:
        def __init__(self, *, target, args=(), daemon=False):
            pass
        def start(self):
            started.append({})

    old_thread = main.threading.Thread
    old_audit = main.audit
    old_active = main._join_workflows_newcomer_followup_active
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda *a, **k: None
        main._join_workflows_newcomer_followup_active = lambda *a, **k: True
        queued = main._queue_observed_non_at_group_message({'message_id': 'newcomer-short'}, {}, False, '短消息', '短消息', [], 'group', 'u', '894271601', 'd', '', '', '', '', 0.0, group_memory_recorded=False)
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main._join_workflows_newcomer_followup_active = old_active
    assert queued is True
    assert len(started) == 1


def test_snowluma_non_at_group_path_skips_ordinary_text_before_memory_gate():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_observed_test_memory_missing', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    started: list[dict] = []

    class FakeThread:
        def __init__(self, *, target, args=(), daemon=False):
            pass
        def start(self):
            started.append({})

    old_thread = main.threading.Thread
    old_audit = main.audit
    old_active = main._join_workflows_newcomer_followup_active
    events: list[tuple[str, dict]] = []
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda event_type, payload: events.append((event_type, payload))
        main._join_workflows_newcomer_followup_active = lambda *a, **k: False
        queued = main._queue_observed_non_at_group_message(
            {'message_id': 'memory-missing'}, {}, False,
            '这是一条超过十五个字但未入群记忆的消息', '这是一条超过十五个字但未入群记忆的消息', [],
            'group', 'u', '894271601', 'd', '', '', '', '', 0.0,
            group_memory_recorded=False,
        )
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main._join_workflows_newcomer_followup_active = old_active
    assert queued is False
    assert started == []
    assert any(name == 'non_at_group_observed_queue_skipped_tick_owned' for name, _ in events)

def test_passive_game_troubleshooting_statement_is_tick_owned():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        reply, events = router.handle_message(
            'group', '1990236739', '111840729', 'UE5版本找不到这车',
            message_id='observed-ue5-troubleshooting', display_name='总部 MEME___', raw_text='UE5版本找不到这车',
        )
    assert reply == '__NO_REPLY__'
    assert calls == []
    assert any(e.get('event_type') == 'observed_non_at_skipped_tick_owned' for e in events)


def test_team_match_keyword_short_text_forwards_to_qqma_with_tool_instruction():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '组队',
            message_id='observed-team-keyword', display_name='Leon', raw_text='组队',
        )
    assert reply == '__NO_REPLY__'
    assert len(calls) == 1
    payload = calls[0]['payload']
    assert payload['task_type'] == 'observed_group_chat'
    assert payload['observed_group_chat']['team_match_keyword_hit'] is True
    assert payload['team_match_tool']['enabled'] is True
    assert payload['team_match_tool']['tool_script'].endswith('scripts/qqma_team_match_tool.py')
    req = openclaw_persistent_backend._build_worker_request(payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    assert '【QQMA运行提示】' not in req['message']
    assert 'extra_system_prompt' in req
    assert any(e.get('event_type') == 'team_match_keyword_forwarded_to_qqma' for e in events)
    assert any(e.get('event_type') == 'observed_non_at_qqma_submitted' for e in events)


def test_arsenal_recharge_keyword_short_text_stays_tick_owned():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '充值',
            message_id='observed-recharge-keyword', display_name='Leon', raw_text='充值',
        )
    assert reply == '__NO_REPLY__'
    assert calls == []
    skipped = next(e for e in events if e.get('event_type') == 'observed_non_at_skipped_tick_owned')
    assert skipped['payload']['reason'] == 'ordinary_non_at_replaced_by_proactive_scheduler'
    assert not any(e.get('event_type') == 'arsenal_recharge_keyword_forwarded_to_qqma' for e in events)
    assert not any(e.get('event_type') == 'observed_non_at_qqma_submitted' for e in events)


def test_qqma_prompt_knows_arsenal_auto_recharge_capability():
    prompt = openclaw_persistent_backend._extra_system_prompt_for_payload({})
    assert 'QQMA dual-output contract' in prompt
    assert 'message(action="send")' in prompt
    assert 'automated QQMA recharge runner' not in prompt
    agent_prompt = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/AGENTS.md').read_text(encoding='utf-8')
    assert 'automated QQMA recharge runner' in agent_prompt
    assert 'Never say Alyx cannot auto-recharge' in agent_prompt
    assert '铁血军火库/军火库/充值' in agent_prompt
    assert 'master payment confirmation is required' in agent_prompt
    assert 'final Steam authorization remains a gated runner/QQMA verification boundary' in agent_prompt


def test_snowluma_team_match_keyword_short_text_queues_even_without_memory_record():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_team_keyword_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    started: list[dict] = []
    events: list[tuple[str, dict]] = []

    class FakeThread:
        def __init__(self, *, target, args=(), daemon=False):
            self.target = target
            self.args = args
            self.daemon = daemon
        def start(self):
            started.append({'target': self.target, 'args': self.args, 'daemon': self.daemon})

    old_thread = main.threading.Thread
    old_audit = main.audit
    old_active = main._join_workflows_newcomer_followup_active
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda event_type, payload: events.append((event_type, payload))
        main._join_workflows_newcomer_followup_active = lambda *a, **k: False
        queued = main._queue_observed_non_at_group_message(
            {'message_id': 'team-keyword-short'}, {}, False,
            '组队', '组队', [], 'group', '534612161', '1072756612', 'Leon', '', '', '', '', 0.0,
            group_memory_recorded=False,
        )
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main._join_workflows_newcomer_followup_active = old_active
    assert queued is True
    assert len(started) == 1
    queued_event = next(payload for name, payload in events if name == 'non_at_group_observed_queued')
    assert queued_event['reason'] == 'team_match_keyword'
    assert queued_event['team_match_keyword_hit'] is True


def test_snowluma_arsenal_recharge_keyword_short_text_stays_tick_owned_without_memory_record():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_recharge_keyword_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
    assert spec and spec.loader
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    started: list[dict] = []
    events: list[tuple[str, dict]] = []

    class FakeThread:
        def __init__(self, *, target, args=(), daemon=False):
            self.target = target
            self.args = args
            self.daemon = daemon
        def start(self):
            started.append({'target': self.target, 'args': self.args, 'daemon': self.daemon})

    old_thread = main.threading.Thread
    old_audit = main.audit
    old_active = main._join_workflows_newcomer_followup_active
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda event_type, payload: events.append((event_type, payload))
        main._join_workflows_newcomer_followup_active = lambda *a, **k: False
        queued = main._queue_observed_non_at_group_message(
            {'message_id': 'recharge-keyword-short'}, {}, False,
            '充值', '充值', [], 'group', '534612161', '1072756612', 'Leon', '', '', '', '', 0.0,
            group_memory_recorded=False,
        )
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main._join_workflows_newcomer_followup_active = old_active
    assert queued is False
    assert started == []
    skipped = next(payload for name, payload in events if name == 'non_at_group_observed_queue_skipped_tick_owned')
    assert skipped['reason'] == 'ordinary_non_at_replaced_by_proactive_scheduler'
    assert not any(name == 'non_at_group_observed_queued' for name, _payload in events)


if __name__ == '__main__':
    test_observed_non_at_uses_short_lived_isolated_group_session()
    test_group_non_at_text_is_tick_owned_and_not_submitted_to_qqma()
    test_system_master_arsenal_maintenance_observed_non_at_stays_tick_owned()
    test_non_master_arsenal_maintenance_observed_non_at_stays_tick_owned()
    test_group_non_at_text_does_not_hit_acl_denial_before_observed_lane()
    test_group_message_at_other_user_stays_observed_not_acl()
    test_current_message_preserves_non_bot_mentions_for_qqma()
    test_observed_non_at_short_text_is_tick_owned()
    test_observed_non_at_plain_at_mentions_are_tick_owned()
    test_observed_non_at_skips_chat_gate_identity_but_regular_group_keeps_it()
    test_non_at_wotb_command_still_keeps_identity_gate()
    test_group_non_at_ten_chars_is_tick_owned_and_not_submitted_to_qqma()
    test_group_non_at_forward_card_short_text_is_submitted_to_qqma()
    test_group_non_at_pure_image_is_ignored_without_image_branch()
    test_observed_non_at_current_image_is_tick_owned_without_image_branch()
    test_observed_non_at_current_image_does_not_use_observed_media_lane()
    test_observed_non_at_submitted_payload_does_not_attach_current_images()
    test_observed_non_at_quoted_image_is_not_a_standalone_trigger()
    test_observed_non_at_quoted_forward_records_are_not_a_standalone_trigger()
    test_group_non_at_eleven_chars_is_tick_owned_and_not_submitted_to_qqma()
    test_router_attaches_first_four_forward_record_images()
    test_router_keeps_forward_record_animated_image_when_url_is_available()
    test_team_match_not_team_request_does_not_consume_observed_path()
    test_team_match_negative_join_guard_does_not_consume_observed_path()
    test_snowluma_non_at_group_path_skips_ordinary_text_for_tick()
    test_snowluma_non_at_webhook_records_group_memory_before_observed_queue()
    test_main_group_target_user_image_is_recalled_before_downstream_routes()
    test_main_group_target_user_text_is_not_recalled()
    test_snowluma_at_bot_message_is_not_queued_as_observed_non_at()
    test_group_bot_at_reply_delivery_prefers_current_numeric_message_id()
    test_snowluma_non_at_group_path_ignores_pure_image_without_image_branch()
    test_observed_image_text_is_tick_owned_without_image_branch()
    test_snowluma_non_at_group_path_skips_ten_chars_text_for_tick()
    test_snowluma_non_at_group_path_queues_forward_card_short_text()
    test_snowluma_non_at_group_path_skips_reply_only_short_text()
    test_snowluma_non_at_group_path_skips_eleven_chars_text_for_tick()
    test_snowluma_non_at_image_does_not_feed_later_mentioned_text()
    test_snowluma_mentioned_images_pair_with_later_text_once()
    test_mentioned_image_text_pairer_preserves_isolation_ttl_and_media_contract()
    test_main_inbound_image_predicate_is_structural_before_media_transfer_policy()
    test_snowluma_non_at_sticker_does_not_feed_later_mentioned_text()
    test_router_expands_forward_card_text_before_qqma_payload()
    test_snowluma_newcomer_non_at_group_path_queues_short_text()
    test_snowluma_non_at_group_path_skips_ordinary_text_before_memory_gate()
    test_team_match_keyword_short_text_forwards_to_qqma_with_tool_instruction()
    test_arsenal_recharge_keyword_short_text_stays_tick_owned()
    test_passive_game_troubleshooting_statement_is_tick_owned()
    test_snowluma_team_match_keyword_short_text_queues_even_without_memory_record()
    test_snowluma_arsenal_recharge_keyword_short_text_stays_tick_owned_without_memory_record()
    print('OK: observed non-at QQMA forwarding verified')
