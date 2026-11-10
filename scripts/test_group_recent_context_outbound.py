#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'alyx_interaction_runtime'))
sys.path.insert(0, str(ROOT))

from alyx_interaction_runtime.app import outbound_service
from alyx_interaction_runtime.app import router
from plugins.memory import plugin as memory_plugin
from alyx_plugin_sdk import PluginContext, PluginServices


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


def test_group_outbound_reply_is_written_to_recent_context() -> None:
    memory_calls: list[dict] = []
    recent_calls: list[dict] = []

    def fake_group_memory(group_id, user_id, text, **kwargs):
        memory_calls.append({'group_id': group_id, 'user_id': user_id, 'text': text, **kwargs})
        return True

    def fake_recent(group_id, user_id, *, role, text, message_id='', **_kwargs):
        recent_calls.append({'group_id': group_id, 'user_id': user_id, 'role': role, 'text': text, 'message_id': message_id})

    memory = memory_plugin.MemoryPlugin(services=PluginServices())
    def emit(event_type, payload):
        return [memory.on_event({'event_type': event_type, 'payload': payload})]

    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(memory_plugin, 'append_group_memory', fake_group_memory))
        stack.enter_context(Patch(memory_plugin, 'record_group_recent_context', fake_recent))
        stack.enter_context(Patch(outbound_service, 'emit_plugin_event', emit))
        stack.enter_context(Patch(outbound_service, 'get_bot_identity', lambda: {'self_id': '2267236706', 'name': 'Alyx'}))
        outbound_service._emit_group_outbound_delivery(
            '111840729',
            '好的，我接上刚才这个话题。',
            body={'message_id': 12345},
            source='air_task:test',
            context={},
        )

    assert memory_calls
    assert recent_calls == [{
        'group_id': '111840729',
        'user_id': '2267236706',
        'role': 'assistant',
        'text': '好的，我接上刚才这个话题。',
        'message_id': '12345',
    }]


def test_group_delivery_without_qq_id_has_unique_internal_identity(monkeypatch) -> None:
    events = []
    monkeypatch.setattr(outbound_service, 'emit_plugin_event', lambda _type, payload: events.append(payload))
    monkeypatch.setattr(outbound_service, 'get_bot_identity', lambda: {'self_id': '2267236706', 'name': 'Alyx'})
    for _ in range(2):
        outbound_service._emit_group_outbound_delivery('111840729', '相同回复', body={}, source='test', context={})
    assert len(events) == 2
    assert all(not event['message_id'] and event['delivery_id'] for event in events)
    assert events[0]['delivery_id'] != events[1]['delivery_id']


def test_router_turn_dispatches_to_memory_plugin_with_original_role_split() -> None:
    recent_calls: list[dict] = []
    user_recent_calls: list[dict] = []
    user_memory_calls: list[dict] = []
    conversation_calls: list[dict] = []

    def fake_group_recent(group_id, user_id, *, role, text, message_id='', **_kwargs):
        recent_calls.append({'group_id': group_id, 'user_id': user_id, 'role': role, 'text': text, 'message_id': message_id})

    def fake_user_recent(user_id, *, group_id, scene, role, text, message_id='', **_kwargs):
        user_recent_calls.append({'user_id': user_id, 'group_id': group_id, 'scene': scene, 'role': role, 'text': text, 'message_id': message_id})

    def fake_user_memory(user_id, text, **kwargs):
        user_memory_calls.append({'user_id': user_id, 'text': text, **kwargs})

    memory = memory_plugin.MemoryPlugin(services=PluginServices())

    def dispatch_memory_plugin(operation, payload):
        assert operation == 'router-turn-context'
        return memory.record_router_turn_context(payload)

    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(router, 'append_turn', lambda user_id, group_id, role, text, **_kwargs: conversation_calls.append({'user_id': user_id, 'group_id': group_id, 'role': role, 'text': text})))
        stack.enter_context(Patch(router, 'shared_dispatch_configured_admitted_message_action', dispatch_memory_plugin))
        stack.enter_context(Patch(memory_plugin, 'record_user_recent_context', fake_user_recent))
        stack.enter_context(Patch(memory_plugin, 'record_group_recent_context', fake_group_recent))
        stack.enter_context(Patch(memory_plugin, 'append_user_memory', fake_user_memory))
        router._append_conversation_turn('3300931644', '111840729', 'user', '@534612161 哇哦', message_id='alyx-internal', alyx_message_id='1440273785', display_name='Leon', sender_card='LeonCard')
        router._append_conversation_turn('2267236706', '111840729', 'assistant', '看到了喵。')

    assert conversation_calls == [
        {'user_id': '3300931644', 'group_id': '111840729', 'role': 'user', 'text': '@534612161 哇哦'},
        {'user_id': '2267236706', 'group_id': '111840729', 'role': 'assistant', 'text': '看到了喵。'},
    ]
    assert user_recent_calls == [
        {'user_id': '3300931644', 'group_id': '111840729', 'scene': 'group', 'role': 'user', 'text': '@534612161 哇哦', 'message_id': '1440273785'},
        {'user_id': '2267236706', 'group_id': '111840729', 'scene': 'group', 'role': 'assistant', 'text': '看到了喵。', 'message_id': ''},
    ]
    assert recent_calls == [{
        'group_id': '111840729',
        'user_id': '2267236706',
        'role': 'assistant',
        'text': '看到了喵。',
        'message_id': '',
    }]
    assert user_memory_calls == [{
        'user_id': '3300931644',
        'text': '@534612161 哇哦',
        'group_id': '111840729',
        'message_id': '1440273785',
        'source': 'live_user_turn',
        'confidence': 0.82,
    }]


def test_router_turn_memory_dispatch_failure_is_nonblocking() -> None:
    conversation_calls: list[tuple] = []

    def unavailable(*_args, **_kwargs):
        return None

    def malformed(*_args, **_kwargs):
        return {'unexpected': True}

    def broken(*_args, **_kwargs):
        raise RuntimeError('memory unavailable')

    for dispatch in (unavailable, malformed, broken):
        with contextlib.ExitStack() as stack:
            stack.enter_context(Patch(router, 'append_turn', lambda *args: conversation_calls.append(args)))
            stack.enter_context(Patch(router, '_route_named_plugin', dispatch))
            router._append_conversation_turn('3300931644', '111840729', 'user', '不应阻塞 QQMA')
    assert len(conversation_calls) == 3


def test_router_has_no_direct_ordinary_turn_memory_writers() -> None:
    append_source = inspect.getsource(router._append_conversation_turn)
    assert 'record_user_recent_context(' not in append_source
    assert 'record_group_recent_context(' not in append_source
    assert 'append_user_memory(' not in append_source


if __name__ == '__main__':
    test_group_outbound_reply_is_written_to_recent_context()
    test_router_turn_dispatches_to_memory_plugin_with_original_role_split()
    test_router_turn_memory_dispatch_failure_is_nonblocking()
    test_router_has_no_direct_ordinary_turn_memory_writers()
    print('OK: group outbound recent context verified')
