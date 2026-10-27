#!/usr/bin/env python3
from __future__ import annotations

import contextlib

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


def test_async_router_path_has_no_retired_persona_state_dependency():
    with Patch(router, 'has_access', lambda _user_id: True), \
         Patch(router, 'check_rate_limit', lambda *a, **k: True), \
         Patch(router, '_route_named_plugin', lambda *a, **k: None), \
         Patch(router, '_request_plugin_decision', lambda *a, **k: {}), \
         Patch(router, '_emit_plugin_event', lambda *a, **k: None), \
         Patch(router, '_resolve_qqma_turn_policy', lambda *_a, **_k: {'rate_limit_exempt': False, 'quota_exempt': False, 'quota_exempt_reason': ''}), \
         Patch(router, 'get_recent', lambda *a, **k: []), \
         Patch(router, '_record_user_seen', lambda *a, **k: None), \
         Patch(router, '_read_group_member_identity_for_prompt', lambda **k: None), \
         Patch(router, '_resolve_pre_qqma_terminal_command', lambda *a, **k: None), \
         Patch(router, '_route_plugins', lambda *a, **k: None), \
         Patch(router, 'should_async', lambda *a, **k: (True, 'chat', 'private:u1', False)), \
         Patch(router, 'try_acquire', lambda *a, **k: True), \
         Patch(router, 'wait_briefly_or_defer', lambda *a, **k: (True, {'reply': 'deferred final'})), \
         Patch(router, 'build_manager_payload', lambda **k: {'task_type': 'chat'}), \
         Patch(router, '_append_conversation_turn', lambda *a, **k: None), \
         Patch(router.wotb_stats, '_looks_like_wotb_command', lambda *a, **k: False):
        reply, events = router.handle_message('private', 'u1', '', 'ordinary message', message_id='async-no-persona-state')
    assert reply == 'deferred final'
    assert any(event.get('event_type') == 'defer_return_direct_final' for event in events)


if __name__ == '__main__':
    test_router_short_question_reaches_model_route_not_fixed_reply()
    test_identity_question_reaches_model_route_not_fixed_reply()
    test_async_router_path_has_no_retired_persona_state_dependency()
    print('OK: short fixed fast path removed')
