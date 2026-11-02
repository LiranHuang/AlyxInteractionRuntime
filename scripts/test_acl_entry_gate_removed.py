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


def _base_patches(calls: list[dict], *, terminal_handler=None):
    return [
        Patch(router, 'has_access', lambda user_id: False),
        Patch(router, 'check_rate_limit', lambda *a, **k: True),
        Patch(router, 'get_recent', lambda *a, **k: []),
        Patch(router, '_record_user_seen', lambda *a, **k: None),
        Patch(router, '_route_plugins', lambda *a, **k: None),
        Patch(router, '_route_named_plugin', lambda *a, **k: None),
        Patch(router, '_dispatch_fail_closed_terminal_commands', lambda *a, **k: None),
        Patch(router, '_request_plugin_decision', lambda *_args, **_kwargs: None),
        Patch(router, '_dispatch_admitted_message_terminal_handlers', terminal_handler or (lambda *_args, **_kwargs: None)),
        Patch(router, '_emit_plugin_event', lambda *a, **k: None),
        Patch(router, '_build_qqma_prompt_payload', lambda **kwargs: (kwargs['base_payload'], {})),
        Patch(router, 'should_async', lambda *a, **k: (False, 'chat', 'group:g1', False)),
        Patch(router, 'try_acquire', lambda *a, **k: True),
        Patch(router, 'release', lambda *a, **k: None),
        Patch(router, 'build_manager_payload', lambda **kwargs: {'task_type': 'chat', 'content': kwargs.get('content', '')}),
        Patch(router, 'generate_model_reply', lambda payload, timeout_seconds=20: calls.append({'payload': payload, 'timeout_seconds': timeout_seconds}) or {'reply': 'QQMA回答'}),
    ]


def test_acl_no_longer_blocks_group_entry_when_plugin_gate_passes():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        reply, events = router.handle_message('group', 'u1', 'g1', '你好', message_id='acl-entry-open', raw_text='你好', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}])
    assert reply == 'QQMA回答'
    assert len(calls) == 1
    assert not any(e.get('event_type') == 'acl_denied' for e in events)
    assert any(e.get('event_type') == 'acl_entry_gate_bypassed' for e in events)


def test_plugin_owned_gate_can_terminate_before_qqma():
    calls: list[dict] = []
    patches = _base_patches(calls, terminal_handler=lambda _payload, *, phase: (
        {'plugin': 'wotb', 'reply': '请先通过WOTB门禁喵。'} if phase == 'pre_observation' else None
    ))
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        reply, events = router.handle_message('group', 'u1', 'g1', '你好', message_id='wotb-entry-gate', raw_text='你好', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}])
    assert reply == '请先通过WOTB门禁喵。'
    assert calls == []
    assert not any(e.get('event_type') == 'acl_denied' for e in events)


def test_absent_plugin_gate_does_not_emit_wotb_specific_framework_error():
    calls: list[dict] = []
    patches = _base_patches(calls)
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        reply, _events = router.handle_message('group', 'u1', 'g1', '你好', message_id='wotb-disabled-unavailable', raw_text='你好', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}])
    assert reply == 'QQMA回答'
    assert len(calls) == 1


if __name__ == '__main__':
    test_acl_no_longer_blocks_group_entry_when_plugin_gate_passes()
    test_plugin_owned_gate_can_terminate_before_qqma()
    test_absent_plugin_gate_does_not_emit_wotb_specific_framework_error()
    print('OK: ACL entry gate removed')
