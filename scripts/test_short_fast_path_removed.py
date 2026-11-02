#!/usr/bin/env python3
from __future__ import annotations

import contextlib

from alyx_interaction_runtime.app import router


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



def _assert_model_route_for_text(text: str, message_id: str):
    calls: list[dict] = []
    with Patch(router, 'has_access', lambda user_id: True), \
         Patch(router, 'check_rate_limit', lambda *a, **k: True), \
         Patch(router, 'get_recent', lambda *a, **k: []), \
         Patch(router, '_record_user_seen', lambda *a, **k: None), \
         Patch(router, '_resolve_pre_qqma_terminal_command', lambda *a, **k: None), \
         Patch(router, 'skill_route', lambda *a, **k: None), \
         Patch(router, 'should_async', lambda *a, **k: (False, 'chat', 'private:u1', False)), \
         Patch(router, 'build_manager_payload', lambda **kwargs: {'task_type': 'chat'}), \
         Patch(router, 'generate_model_reply', lambda payload, timeout_seconds=20: calls.append({'payload': payload, 'timeout_seconds': timeout_seconds}) or {'reply': 'QQMA回答'}), \
         Patch(router.wotb_stats, '_looks_like_wotb_command', lambda *a, **k: False), \
         contextlib.nullcontext():
        reply, events = router.handle_message('private', 'u1', '', text, message_id=message_id)
    assert reply == 'QQMA回答'
    assert len(calls) == 1
    assert any(e.get('event_type') == 'qqma_direct_reply_ready' for e in events)
    assert not any(e.get('event_type') == 'fast_path_hit' for e in events)
    assert not any(e.get('event_type') == 'identity_query_answered_deterministically' for e in events)


def test_router_short_question_reaches_model_route_not_fixed_reply():
    _assert_model_route_for_text('你好', 'short-fast-removed')


def test_identity_question_reaches_model_route_not_fixed_reply():
    _assert_model_route_for_text('我是谁', 'identity-fixed-removed')


def test_legacy_async_setting_cannot_bypass_qqma_and_locks_are_per_conversation(monkeypatch):
    from alyx_interaction_runtime.app import async_reply
    monkeypatch.setattr(async_reply, 'load_config', lambda: {'async_reply': {'enabled': True, 'max_concurrent_per_conversation': 1}})
    first = async_reply.should_async('private', '解释这件事情', 'u1', '')
    second = async_reply.should_async('private', '解释这件事情', 'u2', '')
    group = async_reply.should_async('group', '解释这件事情', 'u1', 'g1')
    assert first[0] is False and second[0] is False and group[0] is False
    assert first[2] == 'private:u1' and second[2] == 'private:u2' and group[2] == 'group:g1'
    same_group_other_user = async_reply.should_async('group', '另一条消息', 'u2', 'g1')
    assert same_group_other_user[2] == group[2]
    assert async_reply.try_acquire(first[2]) and not async_reply.try_acquire(first[2])
    assert async_reply.try_acquire(second[2]) and async_reply.try_acquire(group[2])
    assert not async_reply.try_acquire(same_group_other_user[2])
    async_reply.release(first[2]); async_reply.release(second[2]); async_reply.release(group[2])
    monkeypatch.setattr(async_reply, 'load_config', lambda: {'async_reply': {'enabled': False}})
    assert async_reply.should_async('private', '你好', 'u1', '')[2] == 'private:u1'
    assert async_reply.should_async('private', '你好', 'u2', '')[2] == 'private:u2'
    source = __import__('pathlib').Path(router.__file__).read_text(encoding='utf-8')
    assert 'wait_briefly_or_defer' not in source and 'send_deferred_result' not in source


if __name__ == '__main__':
    test_router_short_question_reaches_model_route_not_fixed_reply()
    test_identity_question_reaches_model_route_not_fixed_reply()
    print('OK: short fixed fast path removed')
