#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app import outbound_service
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


def test_group_outbound_reply_is_written_to_recent_context() -> None:
    memory_calls: list[dict] = []
    recent_calls: list[dict] = []

    def fake_group_memory(group_id, user_id, text, **kwargs):
        memory_calls.append({'group_id': group_id, 'user_id': user_id, 'text': text, **kwargs})
        return True

    def fake_recent(group_id, user_id, *, role, text, message_id='', **_kwargs):
        recent_calls.append({'group_id': group_id, 'user_id': user_id, 'role': role, 'text': text, 'message_id': message_id})

    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(outbound_service.group_memory, 'append_group_memory', fake_group_memory))
        stack.enter_context(Patch(outbound_service, 'record_group_recent_context', fake_recent))
        stack.enter_context(Patch(outbound_service, 'get_bot_identity', lambda: {'self_id': '2267236706', 'name': 'Alyx'}))
        outbound_service._write_group_outbound_memory(
            '111840729',
            '好的，我接上刚才这个话题。',
            body={'message_id': 12345},
            source='qqma_session_mirror',
            context={'session_id': 's1', 'output_id': 'o1'},
        )

    assert memory_calls
    assert recent_calls == [{
        'group_id': '111840729',
        'user_id': '2267236706',
        'role': 'assistant',
        'text': '好的，我接上刚才这个话题。',
        'message_id': '12345',
    }]


def test_router_user_turn_does_not_write_group_recent_context_twice() -> None:
    recent_calls: list[dict] = []
    user_recent_calls: list[dict] = []
    conversation_calls: list[dict] = []

    def fake_group_recent(group_id, user_id, *, role, text, message_id='', **_kwargs):
        recent_calls.append({'group_id': group_id, 'user_id': user_id, 'role': role, 'text': text, 'message_id': message_id})

    def fake_user_recent(user_id, *, group_id, scene, role, text, message_id='', **_kwargs):
        user_recent_calls.append({'user_id': user_id, 'group_id': group_id, 'scene': scene, 'role': role, 'text': text, 'message_id': message_id})

    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(router, 'append_turn', lambda user_id, group_id, role, text: conversation_calls.append({'user_id': user_id, 'group_id': group_id, 'role': role, 'text': text})))
        stack.enter_context(Patch(router, 'record_user_recent_context', fake_user_recent))
        stack.enter_context(Patch(router, 'record_group_recent_context', fake_group_recent))
        router._append_conversation_turn('3300931644', '111840729', 'user', '@534612161 哇哦')
        router._append_conversation_turn('2267236706', '111840729', 'assistant', '看到了喵。')

    assert conversation_calls == [
        {'user_id': '3300931644', 'group_id': '111840729', 'role': 'user', 'text': '@534612161 哇哦'},
        {'user_id': '2267236706', 'group_id': '111840729', 'role': 'assistant', 'text': '看到了喵。'},
    ]
    assert user_recent_calls == [
        {'user_id': '3300931644', 'group_id': '111840729', 'scene': 'group', 'role': 'user', 'text': '@534612161 哇哦', 'message_id': ''},
        {'user_id': '2267236706', 'group_id': '111840729', 'scene': 'group', 'role': 'assistant', 'text': '看到了喵。', 'message_id': ''},
    ]
    assert recent_calls == [{
        'group_id': '111840729',
        'user_id': '2267236706',
        'role': 'assistant',
        'text': '看到了喵。',
        'message_id': '',
    }]


if __name__ == '__main__':
    test_group_outbound_reply_is_written_to_recent_context()
    test_router_user_turn_does_not_write_group_recent_context_twice()
    print('OK: group outbound recent context verified')
