#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.app import router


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


def _base_patches(calls: list[dict], *, chat_gate_enabled: bool, chat_gate_result: dict | None = None):
    return [
        Patch(router, 'has_access', lambda user_id: False),
        Patch(router, 'is_feature_enabled', lambda group_id, feature: bool(chat_gate_enabled) if feature == 'chat_gate' else False),
        Patch(router, 'check_rate_limit', lambda *a, **k: True),
        Patch(router, 'get_recent', lambda *a, **k: []),
        Patch(router, 'update_user_seen', lambda *a, **k: None),
        Patch(router, 'get_help_reply', lambda *a, **k: ('', '')),
        Patch(router, 'skill_route', lambda *a, **k: None),
        Patch(router, 'should_async', lambda *a, **k: (False, 'chat', 'group:g1', False)),
        Patch(router, 'try_acquire', lambda *a, **k: True),
        Patch(router, 'release', lambda *a, **k: None),
        Patch(router, 'build_manager_payload', lambda **kwargs: {'task_type': 'chat', 'content': kwargs.get('content', '')}),
        Patch(router, 'generate_model_reply', lambda payload, timeout_seconds=20: calls.append({'payload': payload, 'timeout_seconds': timeout_seconds}) or {'reply': 'QQMA回答'}),
        Patch(router, 'check_group_level_quota', lambda *a, **k: {'allowed': True, 'enabled': True, 'group_id': 'g1', 'user_id': 'u1', 'quota': 10, 'used': 0, 'remaining': 10, 'date': '2026-05-18'}),
        Patch(router, 'increment_group_level_usage', lambda *a, **k: {'ok': True}),
        Patch(router.wotb_stats, '_looks_like_wotb_command', lambda *a, **k: False),
        Patch(router.wotb_stats, 'chat_gate_wotb_identity_check', lambda *a, **k: (chat_gate_result or {'allowed': True})),
        Patch(router.tank_stats, 'is_tank_stats_command', lambda *a, **k: False),
    ]


def test_acl_no_longer_blocks_group_entry_when_chat_gate_disabled():
    calls: list[dict] = []
    patches = _base_patches(calls, chat_gate_enabled=False)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15], patches[16]:
        reply, events = router.handle_message('group', 'u1', 'g1', '你好', message_id='acl-entry-open', raw_text='你好', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}])
    assert reply == 'QQMA回答'
    assert len(calls) == 1
    assert not any(e.get('event_type') == 'acl_denied' for e in events)
    assert any(e.get('event_type') == 'acl_entry_gate_bypassed' for e in events)


def test_enabled_wotb_chat_gate_is_the_entry_gate():
    calls: list[dict] = []
    patches = _base_patches(calls, chat_gate_enabled=True, chat_gate_result={'allowed': False, 'reply': '请先通过WOTB门禁喵。'})
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15], patches[16]:
        reply, events = router.handle_message('group', 'u1', 'g1', '你好', message_id='wotb-entry-gate', raw_text='你好', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}])
    assert reply == '请先通过WOTB门禁喵。'
    assert calls == []
    assert not any(e.get('event_type') == 'acl_denied' for e in events)


if __name__ == '__main__':
    test_acl_no_longer_blocks_group_entry_when_chat_gate_disabled()
    test_enabled_wotb_chat_gate_is_the_entry_gate()
    print('OK: ACL entry gate removed')
