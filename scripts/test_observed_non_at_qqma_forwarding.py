#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import importlib.util
from pathlib import Path

from qq_agent_service.app import router
from qq_agent_service.app import openclaw_persistent_backend
from qq_agent_service.app.qqma_session_routes import route_key_for, session_key_for_route


class Patch:
    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)

    def __exit__(self, *_):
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
        Patch(router, 'get_affinity_context', lambda *a, **k: {'level': 'neutral'}),
        Patch(router, 'skill_route', lambda *a, **k: None),
        Patch(router.wotb_stats, '_looks_like_wotb_command', lambda *a, **k: False),
        Patch(router.tank_stats, 'is_tank_stats_command', lambda *a, **k: False),
        Patch(router, '_observed_sample_hit', lambda *a, **k: True),
        Patch(router, '_handle_group_quota_for_qqma', lambda group_id, user_id, content, message_id, audit_events: (audit_events.append({'event_type': 'group_quota_checked', 'payload': {'group_id': str(group_id or ''), 'user_id': str(user_id or ''), 'allowed': True}}) or (True, None, {'allowed': True}))),
        Patch(router, 'generate_model_reply', lambda payload, timeout_seconds=20: calls.append({'payload': payload, 'timeout_seconds': timeout_seconds}) or {'reply': '', 'reply_suppressed': True, 'session_key': 'agent:qqmanageragent:main'}),
    ]


def test_observed_non_at_uses_bound_group_session():
    normal_route = route_key_for('group', '1072756612', '')
    observed_route = route_key_for('group', '1072756612', '', 'observed')
    assert normal_route == 'group:1072756612'
    assert observed_route == 'group:1072756612'
    assert session_key_for_route(normal_route) == session_key_for_route(observed_route)

    normal_conversation = openclaw_persistent_backend.build_conversation_id('1072756612', 'u1')
    observed_conversation = openclaw_persistent_backend.build_conversation_id('1072756612', 'u1', openclaw_persistent_backend._conversation_lane_for_payload({'task_type': 'observed_group_chat'}))
    assert normal_conversation == normal_route
    assert observed_conversation == normal_route


def test_group_non_at_text_is_submitted_to_qqma_and_returns_silence():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15]:
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '这是一条超过十五个字的普通群聊测试消息',
            message_id='observed-msg-1', display_name='Leon', raw_text='这是一条超过十五个字的普通群聊测试消息',
        )
    assert reply == '__NO_REPLY__'
    assert len(calls) == 1
    payload = calls[0]['payload']
    assert payload['task_type'] == 'observed_group_chat'
    assert payload['observed_group_chat']['decision_mode'] == 'autonomous_reply_or_silent'
    assert payload['current_user_message'] == '这是一条超过十五个字的普通群聊测试消息'
    assert payload['memory']['persona_context']
    assert payload['user_input_with_ids'].startswith('[user_id:534612161]')
    assert payload['user_input_with_user_id'] == '[user_id:534612161] 当前用户消息：这是一条超过十五个字的普通群聊测试消息'
    assert payload['answer_constraints']['no_external_homonym'] is False
    assert any(e.get('event_type') == 'observed_non_at_qqma_submitted' for e in events)
    assert not any(e.get('event_type') == 'group_quota_checked' for e in events)
    prompt = openclaw_persistent_backend._extra_system_prompt_for_payload(payload)
    assert 'group_memory_path' in prompt
    assert 'search or read the provided group_memory_path' in prompt
    assert 'Default to silence' in prompt
    assert 'Reply when the message explicitly mentions/calls Alyx by name or is genuinely high-value' in prompt
    assert 'Narrow social exception' in prompt
    assert 'do not reply to ordinary gossip, memes, banter, jokes, reactions, or lively chat just to be social' in prompt
    assert 'Only use the social exception when Alyx is explicitly named/referenced' in prompt
    assert 'Ordinary open questions, routine user-to-user chat' in prompt
    assert 'WOTB/UE5/game troubleshooting statements not addressed to Alyx' in prompt
    assert 'do not answer "UE5版本找不到这车" unless Alyx is called or a tool-intent exception is marked' in prompt
    assert 'When uncertain, be silent' in prompt


def test_group_non_at_text_does_not_hit_acl_denial_before_observed_lane():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with Patch(router, 'has_access', lambda user_id: False), patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15]:
        reply, events = router.handle_message(
            'group', '2397221229', '766842021', '饭鸡最喜欢的玩家be like啊',
            message_id='observed-msg-acl', display_name='a7v', raw_text='饭鸡最喜欢的玩家be like啊',
        )
    assert reply == '__NO_REPLY__'
    assert len(calls) == 1
    assert not any(e.get('event_type') == 'acl_denied' for e in events)
    assert not any(e.get('event_type') == 'group_quota_checked' for e in events)
    assert any(e.get('event_type') == 'observed_non_at_qqma_submitted' for e in events)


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
    assert len(calls) == 1
    assert calls[0]['payload']['task_type'] == 'observed_group_chat'
    assert calls[0]['payload']['current_user_message'] == '@123456789 这是一条@别人的普通群聊长消息'
    assert calls[0]['payload']['raw_content'] == '@123456789 这是一条@别人的普通群聊长消息'
    assert calls[0]['payload']['content'] == '@123456789 这是一条@别人的普通群聊长消息'
    assert memory_calls == ['[CQ:at,qq=123456789] 这是一条@别人的普通群聊长消息']
    assert not any(e.get('event_type') == 'acl_denied' for e in events)
    assert any(e.get('event_type') == 'observed_non_at_qqma_submitted' for e in events)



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
    assert len(calls) == 1
    assert any(e.get('event_type') == 'chat_gate_identity_skipped_for_observed_non_at' for e in events)
    assert any(e.get('event_type') == 'observed_non_at_qqma_submitted' for e in events)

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

def test_group_non_at_ten_chars_is_not_submitted_to_qqma():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15]:
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '一二三四五六七八九十',
            message_id='observed-msg-2', display_name='Leon', raw_text='一二三四五六七八九十',
        )
    assert reply == '__NO_REPLY__'
    assert len(calls) == 0
    skip = next(e for e in events if e.get('event_type') in {'non_at_qqma_skipped_short', 'observed_non_at_sampling_skipped_short'})
    assert skip['payload']['threshold'] == 10
    assert skip['payload']['operator'] == '>'



def test_group_non_at_idle_force_submit_keeps_short_gate():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15],          Patch(router, '_observed_sample_hit', lambda *a, **k: False):
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '看',
            message_id='observed-idle-force-short', display_name='Leon', raw_text='看',
            observed_non_at=True,
            observed_force_submit=True,
        )
    assert reply == '__NO_REPLY__'
    assert len(calls) == 0
    skip = next(e for e in events if e.get('event_type') == 'observed_non_at_idle_force_skipped_short')
    assert skip['payload']['threshold'] == 10
    assert skip['payload']['operator'] == '>'


def test_group_non_at_idle_force_submit_audits_source_idle_seconds():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '一二三四五六七八九十一',
            message_id='observed-idle-force-audit', display_name='Leon', raw_text='一二三四五六七八九十一',
            observed_non_at=True,
            observed_force_submit=True,
            observed_force_submit_idle_seconds=180,
        )
    assert reply == '__NO_REPLY__'
    assert len(calls) == 1
    evt = next(e for e in events if e.get('event_type') == 'observed_non_at_idle_force_submit')
    assert evt['payload']['idle_seconds'] == 180


def test_group_non_at_forward_card_short_text_is_submitted_to_qqma():
    calls: list[dict] = []
    patches = _base_patches(calls)
    segs = [{'type': 'forward', 'data': {'id': '123'}}]
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15], \
         Patch(router.napcat_forward_records, 'fetch_forward_records_from_message', lambda *_a, **_k: [{'ok': True, 'forward_id': '123', 'records': [{'sender': '甲', 'user_id': '1', 'time': '', 'text': '转发里长文本'}], 'truncated': False}]):
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '看',
            message_id='observed-forward-short', display_name='Leon', raw_text='看', message_segments=segs,
        )
    assert reply == '__NO_REPLY__'
    assert len(calls) == 1
    selected = next(e for e in events if e.get('event_type') == 'observed_non_at_sampling_selected')
    assert selected['payload']['sample_rate_percent'] == 100
    assert selected['payload']['forward_card'] is True


def test_group_non_at_low_value_game_troubleshooting_is_suppressed():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15]:
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', 'UE5版本找不到这车',
            message_id='observed-msg-low-value', display_name='Leon', raw_text='UE5版本找不到这车',
        )
    assert reply == '__NO_REPLY__'
    assert len(calls) == 0
    assert any(e.get('event_type') == 'observed_non_at_qqma_suppressed_low_value_game_troubleshooting' for e in events)


def test_group_non_at_pure_image_waits_for_same_user_text():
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
    assert any(e.get('event_type') == 'observed_non_at_image_waiting_for_same_user_text' for e in events)


def test_observed_non_at_current_image_uses_image_tool_injection():
    image = Path('/tmp/qqagent-observed-current-image.jpg')
    image.write_bytes(b'fake image bytes')
    calls: list[dict] = []
    patches = _base_patches(calls)
    old_download = router._download_inbound_image
    try:
        router._download_inbound_image = lambda _url, _message_id, _idx: (str(image), image.name)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15]:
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
    payload = calls[0]['payload']
    image_facts = [x for x in payload['source_facts'] if x.get('type') == 'qq_chat_image_path']
    assert len(image_facts) == 1
    assert image_facts[0]['image_context'] == 'current_user_message'
    assert payload['image_tool_required'] is True
    assert '用户自己发送了图片' in payload['current_user_message']
    assert any(e.get('event_type') == 'image_tool_source_collected' for e in events)


def test_observed_non_at_quoted_image_uses_reference_image_injection():
    image = Path('/tmp/qqagent-observed-quoted-image.jpg')
    image.write_bytes(b'fake quoted image bytes')
    calls: list[dict] = []
    patches = _base_patches(calls)
    old_resolve = router._resolve_quoted_message
    quoted = {'quoted_message_id': '9988', 'text': '', 'user_id': '2267236706', 'nickname': 'Alyx', 'sender_card': 'Alyx', 'image_count': 1}
    quoted_source = {'type': 'qq_chat_image_path', 'index': 0, 'path': str(image), 'name': image.name, 'mime_type': 'image/jpeg', 'source': 'local_path', 'image_context': 'quoted_message', 'is_quoted_image': True}
    try:
        router._resolve_quoted_message = lambda _segments, _message_id: (quoted, [quoted_source], [{'source': 'local_path', 'name': image.name, 'mime_type': 'image/jpeg', 'image_context': 'quoted_message', 'is_quoted_image': True}])
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15]:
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
    payload = calls[0]['payload']
    image_facts = [x for x in payload['source_facts'] if x.get('type') == 'qq_chat_image_path']
    assert len(image_facts) == 1
    assert image_facts[0]['image_context'] == 'quoted_message'
    assert image_facts[0]['is_quoted_image'] is True
    assert payload['image_tool_required'] is False
    assert payload['quoted_image_tool_available'] is True
    assert '引用内容中包含图片' in payload['current_user_message']
    assert any(e.get('event_type') == 'quoted_message_resolved' for e in events)




def test_router_attaches_only_first_three_forward_record_images():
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
            Patch(router.napcat_forward_records, 'fetch_forward_records_from_message', lambda segments, text=None, limit_per_forward=50: forward_result if any(isinstance(seg, dict) and seg.get('type') == 'forward' for seg in (segments or [])) else []), \
            Patch(router.napcat_forward_records, 'format_forward_records_for_observed', lambda records: '【合并转发聊天记录内容】7643185700378512830\n1. 甲(10001): [图片]'):
            reply, events = router.handle_message(
                'group', '534612161', '1072756612', '[合并转发聊天记录卡片:id=7643185700378512830]',
                message_id='observed-forward-card-images', display_name='Leon', raw_text='[合并转发聊天记录卡片:id=7643185700378512830]', message_segments=[],
            )
    finally:
        for path in image_paths:
            path.unlink(missing_ok=True)
    assert reply == '__NO_REPLY__'
    payload = calls[0]['payload']
    image_facts = [x for x in payload['source_facts'] if x.get('type') == 'qq_chat_image_path']
    assert len(image_facts) == 3
    assert all(x.get('is_forward_record_image') is True for x in image_facts)
    assert 'forward_record_image_0' in payload['current_user_message']
    assert '合并转发聊天记录中包含图片；这里只附前 3 张代表图片' in payload['current_user_message']

def test_observed_non_at_quoted_forward_records_expand_into_qqma_payload():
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
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15], \
            Patch(router, '_call_napcat', fake_call), \
            Patch(router.napcat_forward_records, 'fetch_forward_records_from_message', lambda segments, text=None, limit_per_forward=50: forward_result if any(isinstance(seg, dict) and seg.get('type') == 'forward' for seg in (segments or [])) else []), \
            Patch(router.napcat_forward_records, 'format_forward_records_for_observed', lambda records: '【合并转发聊天记录内容】7643185700378512830\n1. 甲(10001): 引用转发里的真实聊天内容' if records else ''):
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
    assert len(calls) == 1
    payload = calls[0]['payload']
    assert payload['quoted_context']['present'] is True
    assert '【合并转发聊天记录内容】7643185700378512830' in payload['quoted_context_text']
    assert '引用转发里的真实聊天内容' in payload['quoted_context_text']
    image_facts = [x for x in payload['source_facts'] if x.get('type') == 'qq_chat_image_path']
    assert len(image_facts) == 3
    assert all(x.get('is_forward_record_image') is True for x in image_facts)
    assert '合并转发聊天记录中包含图片；这里只附前 3 张代表图片' in payload['current_user_message']
    assert any(e.get('event_type') == 'quoted_message_resolved' for e in events)

def test_group_non_at_eleven_chars_is_submitted_to_qqma():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15]:
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '一二三四五六七八九十一',
            message_id='observed-msg-2b', display_name='Leon', raw_text='一二三四五六七八九十一',
        )
    assert reply == '__NO_REPLY__'
    assert len(calls) == 1
    assert any(e.get('event_type') == 'observed_non_at_qqma_submitted' for e in events)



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
    from qq_agent_service.skills import team_match

    logs: list[tuple[str, dict]] = []
    patches = _team_match_observe_patches(team_match, logs)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9]:
        result = team_match.observe_non_at_group_message(
            '商店7500金币的590工程怎么样？',
            {'group_id': '111840729', 'user_id': '1310056977', 'message_id': 'napcat-in-b2d47ea3'},
        )
    assert result == {'handled': False, 'action': 'not_team_request', 'reply': ''}
    assert any(name == 'team_match_trigger_ignored' for name, _ in logs)


def test_team_match_negative_join_guard_does_not_consume_observed_path():
    from qq_agent_service.skills import team_match

    logs: list[tuple[str, dict]] = []
    patches = _team_match_observe_patches(team_match, logs)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9]:
        result = team_match.observe_non_at_group_message(
            '520，521都收了不少红包吧？疯狂星期四文案都不发了，你们真是好起来了',
            {'group_id': '111840729', 'user_id': '3268854023', 'message_id': 'napcat-in-negative-join'},
        )
    assert result == {'handled': False, 'action': 'join_rejected_negative'}
    assert any(name == 'team_match_join_rejected_negative' for name, _ in logs)


def test_napcat_non_at_group_path_queues_observed_router_worker():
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
    old_active = main.active_newcomer_followup
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda *a, **k: None
        main.active_newcomer_followup = lambda *a, **k: None
        queued = main._queue_observed_non_at_group_message(
            {'message_id': 'napcat-observed-test'},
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
        main.active_newcomer_followup = old_active
    assert queued is True
    assert len(started) == 1
    assert started[0]['target'] is main._process_napcat_message_async
    assert started[0]['args'][8] == '894271601'
    assert started[0]['args'][-1] is True


def test_napcat_non_at_group_path_holds_pure_image_until_same_user_text():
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
    old_active = main.active_newcomer_followup
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda event_type, payload: events.append((event_type, payload))
        main.active_newcomer_followup = lambda *a, **k: None
        queued = main._queue_observed_non_at_group_message(
            {'message_id': 'pure-image', 'media': {'images': [{'url': 'https://example.invalid/pure.jpg'}], 'audio': [], 'files': []}},
            {}, False, '', '', [{'type': 'image', 'data': {'url': 'https://example.invalid/pure.jpg'}}],
            'group', 'u', '894271601', 'd', '', '', '', '', 0.0,
            group_memory_recorded=False,
        )
        assert queued is True
        assert len(started) == 0
        held_event = next(payload for name, payload in events if name == 'observed_non_at_image_held_for_text')
        assert held_event['message_id'] == 'pure-image'

        queued_other = main._queue_observed_non_at_group_message(
            {'message_id': 'other-text'}, {}, False,
            '这是另一个用户发送的配图说明文字', '这是另一个用户发送的配图说明文字', [],
            'group', 'other-user', '894271601', 'Other', '', '', '', '', 0.0,
            group_memory_recorded=True,
        )
        assert queued_other is True
        assert len(started) == 1
        assert not main._has_observed_image(started[0]['args'][0].get('media'), started[0]['args'][5])

        queued_text = main._queue_observed_non_at_group_message(
            {'message_id': 'same-user-text'}, {}, False,
            '这是同一个用户补充的配图说明文字', '这是同一个用户补充的配图说明文字', [],
            'group', 'u', '894271601', 'd', '', '', '', '', 0.0,
            group_memory_recorded=True,
        )
        assert queued_text is True
        assert len(started) == 2
        assert started[1]['target'] is main._process_napcat_message_async
        assert started[1]['args'][3] == '这是同一个用户补充的配图说明文字'
        assert started[1]['args'][4] == '这是同一个用户补充的配图说明文字'
        assert main._has_observed_image(started[1]['args'][0].get('media'), started[1]['args'][5])
        paired_event = next(payload for name, payload in events if name == 'observed_non_at_image_paired_with_text')
        assert paired_event['image_message_id'] == 'pure-image'
        queued_event = [payload for name, payload in events if name == 'non_at_group_observed_queued'][-1]
        assert queued_event['reason'] == 'observed_non_at_text_with_image'
        assert queued_event['has_image'] is True
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main.active_newcomer_followup = old_active


def test_napcat_non_at_group_path_skips_ten_chars_text():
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
    old_active = main.active_newcomer_followup
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda *a, **k: None
        main.active_newcomer_followup = lambda *a, **k: None
        queued = main._queue_observed_non_at_group_message({'message_id': 'short'}, {}, False, '一二三四五六七八九十', '一二三四五六七八九十', [], 'group', 'u', '894271601', 'd', '', '', '', '', 0.0, group_memory_recorded=True)
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main.active_newcomer_followup = old_active
    assert queued is False
    assert len(started) == 0


def test_napcat_non_at_group_path_queues_forward_card_short_text():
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
    old_active = main.active_newcomer_followup
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda *a, **k: None
        main.active_newcomer_followup = lambda *a, **k: None
        queued = main._queue_observed_non_at_group_message(
            {'message_id': 'forward-short', 'media': {'images': [], 'audio': [], 'files': []}},
            {}, False, '看', '看', [{'type': 'forward', 'data': {'id': '123'}}],
            'group', 'u', '894271601', 'd', '', '', '', '', 0.0, group_memory_recorded=True,
        )
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main.active_newcomer_followup = old_active
    assert queued is True
    assert len(started) == 1


def test_napcat_non_at_group_path_queues_eleven_chars():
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
    old_active = main.active_newcomer_followup
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda *a, **k: None
        main.active_newcomer_followup = lambda *a, **k: None
        queued = main._queue_observed_non_at_group_message({'message_id': 'six'}, {}, False, '一二三四五六七八九十一', '一二三四五六七八九十一', [], 'group', 'u', '894271601', 'd', '', '', '', '', 0.0, group_memory_recorded=True)
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main.active_newcomer_followup = old_active
    assert queued is True
    assert len(started) == 1


def test_observed_idle_forward_loop_requires_more_than_180_seconds_and_long_text():
    spec = importlib.util.spec_from_file_location('qqa_app_main_for_observed_idle_gate_test', Path(__file__).resolve().parents[1] / 'app' / 'main.py')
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

    class StopAfterOneScan:
        def is_set(self):
            return False
        def wait(self, seconds):
            raise StopIteration

    old_thread = main.threading.Thread
    old_audit = main.audit
    old_stop = main.OBSERVED_IDLE_FORWARD_STOP
    old_time = main.time.time
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda event_type, payload: events.append((event_type, payload))
        main.OBSERVED_IDLE_FORWARD_STOP = StopAfterOneScan()
        main.time.time = lambda: 1000.0
        main.OBSERVED_IDLE_FORWARD_LAST_BY_GROUP.clear()
        main.OBSERVED_IDLE_FORWARD_LAST_BY_GROUP.update({
            'short': {
                'group_id': 'short', 'user_id': 'u', 'envelope': {'message_id': 'short-msg'}, 'body': {},
                'raw_text': '一二三四五六七八九十', 'clean_content': '一二三四五六七八九十', 'message_segments': [],
                'scene': 'group', 'display_name': '', 'sender_card': '', 'nickname': '', 'sender_title': '', 'sender_role': '',
                'last_seen_at': 1000.0 - main.OBSERVED_IDLE_FORWARD_SECONDS - 1, 'last_forwarded_message_id': '',
            },
            'too_fresh': {
                'group_id': 'too_fresh', 'user_id': 'u', 'envelope': {'message_id': 'too-fresh-msg'}, 'body': {},
                'raw_text': '一二三四五六七八九十一', 'clean_content': '一二三四五六七八九十一', 'message_segments': [],
                'scene': 'group', 'display_name': '', 'sender_card': '', 'nickname': '', 'sender_title': '', 'sender_role': '',
                'last_seen_at': 1000.0 - main.OBSERVED_IDLE_FORWARD_SECONDS + 1, 'last_forwarded_message_id': '',
            },
            'eligible': {
                'group_id': 'eligible', 'user_id': 'u', 'envelope': {'message_id': 'eligible-msg'}, 'body': {},
                'raw_text': '一二三四五六七八九十一', 'clean_content': '一二三四五六七八九十一', 'message_segments': [],
                'scene': 'group', 'display_name': '', 'sender_card': '', 'nickname': '', 'sender_title': '', 'sender_role': '',
                'last_seen_at': 1000.0 - main.OBSERVED_IDLE_FORWARD_SECONDS - 1, 'last_forwarded_message_id': '',
            },
        })
        try:
            main._observed_idle_forward_loop()
        except StopIteration:
            pass
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main.OBSERVED_IDLE_FORWARD_STOP = old_stop
        main.time.time = old_time
        main.OBSERVED_IDLE_FORWARD_LAST_BY_GROUP.clear()
    assert len(started) == 1
    assert started[0]['args'][0]['message_id'] == 'eligible-msg'
    assert started[0]['args'][1]['observed_force_submit'] is True
    assert started[0]['args'][1]['observed_force_submit_idle_seconds'] == 180
    assert started[0]['args'][-2:] == (True, True)
    assert any(name == 'observed_non_at_idle_forward_skipped_short' for name, _ in events)
    assert not any(item['args'][0]['message_id'] == 'too-fresh-msg' for item in started)
    triggered = next(payload for name, payload in events if name == 'observed_non_at_idle_forward_triggered')
    assert triggered['message_id'] == 'eligible-msg'
    assert triggered['idle_seconds'] == 180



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
        Patch(router.napcat_forward_records, 'fetch_forward_records_from_message', lambda segments, text=None, limit_per_forward=50: forward_result if any(isinstance(seg, dict) and seg.get('type') == 'forward' for seg in (segments or [])) else []), \
        Patch(router.napcat_forward_records, 'format_forward_records_for_observed', lambda records: '【合并转发聊天记录内容】7643185700378512830\n1. 甲(10001): 转发记录里的真实聊天内容'):
        reply, events = router.handle_message(
            'group', '534612161', '1072756612', '[合并转发聊天记录卡片:id=7643185700378512830]',
            message_id='observed-forward-card', display_name='Leon', raw_text='[合并转发聊天记录卡片:id=7643185700378512830]', message_segments=[],
        )
    assert reply == '__NO_REPLY__'
    assert len(calls) == 1
    payload = calls[0]['payload']
    assert payload['task_type'] == 'observed_group_chat'
    assert '【合并转发聊天记录内容】7643185700378512830' in payload['current_user_message']
    assert '转发记录里的真实聊天内容' in payload['current_user_message']
    assert any(e.get('event_type') == 'napcat_forward_records_context_loaded' for e in events)

def test_napcat_newcomer_non_at_group_path_queues_short_text():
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
    old_active = main.active_newcomer_followup
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda *a, **k: None
        main.active_newcomer_followup = lambda *a, **k: {'active': True}
        queued = main._queue_observed_non_at_group_message({'message_id': 'newcomer-short'}, {}, False, '短消息', '短消息', [], 'group', 'u', '894271601', 'd', '', '', '', '', 0.0, group_memory_recorded=False)
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main.active_newcomer_followup = old_active
    assert queued is True
    assert len(started) == 1


def test_napcat_non_at_group_path_blocks_when_memory_not_recorded():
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
    old_active = main.active_newcomer_followup
    events: list[tuple[str, dict]] = []
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda event_type, payload: events.append((event_type, payload))
        main.active_newcomer_followup = lambda *a, **k: None
        queued = main._queue_observed_non_at_group_message(
            {'message_id': 'memory-missing'}, {}, False,
            '这是一条超过十五个字但未入群记忆的消息', '这是一条超过十五个字但未入群记忆的消息', [],
            'group', 'u', '894271601', 'd', '', '', '', '', 0.0,
            group_memory_recorded=False,
        )
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main.active_newcomer_followup = old_active
    assert queued is False
    assert started == []
    assert any(name == 'non_at_group_observed_queue_blocked_memory_missing' for name, _ in events)

def test_passive_game_troubleshooting_statement_is_not_submitted_to_qqma():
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
    assert any(e.get('event_type') in {'observed_non_at_qqma_suppressed_low_value_game_troubleshooting', 'observed_non_at_sampling_skipped_short'} for e in events)
    assert not any(e.get('event_type') == 'observed_non_at_qqma_submitted' for e in events)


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
    prompt = openclaw_persistent_backend._extra_system_prompt_for_payload(payload)
    assert 'MUST call the Alyx team-match helper script' in prompt
    assert 'python3 scripts/qqma_team_match_tool.py' in prompt
    assert any(e.get('event_type') == 'team_match_keyword_forwarded_to_qqma' for e in events)
    assert any(e.get('event_type') == 'observed_non_at_qqma_submitted' for e in events)


def test_napcat_team_match_keyword_short_text_queues_even_without_memory_record():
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
    old_active = main.active_newcomer_followup
    try:
        main.threading.Thread = FakeThread
        main.audit = lambda event_type, payload: events.append((event_type, payload))
        main.active_newcomer_followup = lambda *a, **k: None
        queued = main._queue_observed_non_at_group_message(
            {'message_id': 'team-keyword-short'}, {}, False,
            '组队', '组队', [], 'group', '534612161', '1072756612', 'Leon', '', '', '', '', 0.0,
            group_memory_recorded=False,
        )
    finally:
        main.threading.Thread = old_thread
        main.audit = old_audit
        main.active_newcomer_followup = old_active
    assert queued is True
    assert len(started) == 1
    queued_event = next(payload for name, payload in events if name == 'non_at_group_observed_queued')
    assert queued_event['reason'] == 'team_match_keyword'
    assert queued_event['team_match_keyword_hit'] is True


if __name__ == '__main__':
    test_observed_non_at_uses_bound_group_session()
    test_group_non_at_text_is_submitted_to_qqma_and_returns_silence()
    test_group_non_at_text_does_not_hit_acl_denial_before_observed_lane()
    test_observed_non_at_skips_chat_gate_identity_but_regular_group_keeps_it()
    test_non_at_wotb_command_still_keeps_identity_gate()
    test_group_non_at_ten_chars_is_not_submitted_to_qqma()
    test_group_non_at_forward_card_short_text_is_submitted_to_qqma()
    test_group_non_at_idle_force_submit_audits_source_idle_seconds()
    test_group_non_at_pure_image_waits_for_same_user_text()
    test_observed_non_at_current_image_uses_image_tool_injection()
    test_observed_non_at_quoted_image_uses_reference_image_injection()
    test_observed_non_at_quoted_forward_records_expand_into_qqma_payload()
    test_group_non_at_eleven_chars_is_submitted_to_qqma()
    test_team_match_not_team_request_does_not_consume_observed_path()
    test_team_match_negative_join_guard_does_not_consume_observed_path()
    test_napcat_non_at_group_path_queues_observed_router_worker()
    test_napcat_non_at_group_path_holds_pure_image_until_same_user_text()
    test_napcat_non_at_group_path_skips_ten_chars_text()
    test_napcat_non_at_group_path_queues_forward_card_short_text()
    test_napcat_non_at_group_path_queues_eleven_chars()
    test_router_expands_forward_card_text_before_qqma_payload()
    test_napcat_newcomer_non_at_group_path_queues_short_text()
    test_napcat_non_at_group_path_blocks_when_memory_not_recorded()
    test_team_match_keyword_short_text_forwards_to_qqma_with_tool_instruction()
    test_passive_game_troubleshooting_statement_is_not_submitted_to_qqma()
    test_napcat_team_match_keyword_short_text_queues_even_without_memory_record()
    print('OK: observed non-at QQMA forwarding verified')
