#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / 'qq_agent_service'))

import app.main as main
from qq_agent_service.app.qqma_memory_v2 import group_memory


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


def test_group_recent_context_records_sticker_placeholder() -> None:
    calls: list[dict] = []

    def fake_recent(group_id, user_id, *, role, text, message_id='', source_facts=None):
        calls.append({'group_id': group_id, 'user_id': user_id, 'role': role, 'text': text, 'message_id': message_id})

    segments = [{'type': 'mface', 'data': {'url': 'https://example.invalid/sticker.png'}}]
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(main, 'record_group_recent_context', fake_recent))
        ret = main._capture_group_memory('1072756612', '1002', '9002', '', segments, '2267236706')

    assert ret is False
    assert calls == [{
        'group_id': '1072756612',
        'user_id': '1002',
        'role': 'user',
        'text': '{sticker}',
        'message_id': '9002',
    }]


def test_group_context_records_image_file_path_in_recent_and_memory() -> None:
    recent_calls: list[dict] = []
    memory_calls: list[dict] = []
    image_path = '/home/leon/.openclaw/media/inbound/qqagent-img---image-0.jpg'

    def fake_recent(group_id, user_id, *, role, text, message_id='', source_facts=None):
        recent_calls.append({'group_id': group_id, 'user_id': user_id, 'role': role, 'text': text, 'message_id': message_id, 'source_facts': source_facts or []})

    def fake_memory(group_id, user_id, text, **kwargs):
        memory_calls.append({'group_id': group_id, 'user_id': user_id, 'text': text, 'kwargs': kwargs})
        return True

    def fake_prepare(media, message_segments, message_id, *, image_context=''):
        return ([{
            'type': 'qq_chat_image_path',
            'path': image_path,
            'name': 'qqagent-img---image-0.jpg',
            'image_context': image_context,
        }], [{'source': 'openclaw_inbound_media', 'name': 'qqagent-img---image-0.jpg'}])

    segments = [{'type': 'image', 'data': {'url': 'https://example.invalid/img.jpg'}}]
    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(main, 'record_group_recent_context', fake_recent))
        stack.enter_context(Patch(main, 'append_group_memory', fake_memory))
        stack.enter_context(Patch(main, '_prepare_image_tool_sources', fake_prepare))
        ret = main._capture_group_memory('1072756612', '1002', '9003', '[图片]', segments, '2267236706', media={'images': [{'url': 'https://example.invalid/img.jpg'}]})

    assert ret is True
    assert recent_calls[0]['text'] == '图片:[media_ref=qq_image:9003:0]'
    assert recent_calls[0]['source_facts'][0]['path'] == image_path
    assert memory_calls[0]['text'] == '图片:[media_ref=qq_image:9003:0]'


def test_group_context_preserves_non_bot_mentions() -> None:
    recent_calls: list[dict] = []
    memory_calls: list[dict] = []
    segments = [
        {'type': 'at', 'data': {'qq': '2267236706', 'name': 'Alyx'}},
        {'type': 'text', 'data': {'text': ' 帮我问问 '}},
        {'type': 'at', 'data': {'qq': '123456789', 'name': '目标用户'}},
        {'type': 'text', 'data': {'text': ' 今天来不来'}},
    ]

    def fake_recent(group_id, user_id, *, role, text, message_id='', source_facts=None):
        recent_calls.append({'group_id': group_id, 'user_id': user_id, 'role': role, 'text': text, 'message_id': message_id})

    def fake_memory(group_id, user_id, text, **kwargs):
        memory_calls.append({'group_id': group_id, 'user_id': user_id, 'text': text, 'kwargs': kwargs})
        return True

    with contextlib.ExitStack() as stack:
        stack.enter_context(Patch(main, 'record_group_recent_context', fake_recent))
        stack.enter_context(Patch(main, 'append_group_memory', fake_memory))
        ret = main._capture_group_memory(
            '1072756612',
            '1002',
            '9004',
            '@Alyx 帮我问问 @目标用户 今天来不来',
            segments,
            '2267236706',
        )

    assert ret is True
    assert recent_calls[0]['text'] == '帮我问问 @目标用户 今天来不来'
    assert memory_calls[0]['text'] == '帮我问问 @目标用户 今天来不来'


def test_group_memory_allows_only_inbound_image_file_paths() -> None:
    allowed_path = '/home/leon/.openclaw/media/inbound/qqagent-img---image-0.jpg'
    clean, sensitive = group_memory.sanitize_group_memory_text(f'图片:{allowed_path}')
    assert sensitive is False
    assert clean == f'图片:{allowed_path}'

    _clean, sensitive = group_memory.sanitize_group_memory_text('/home/leon/.ssh/id_rsa')
    assert sensitive is True


if __name__ == '__main__':
    test_group_recent_context_records_sticker_placeholder()
    test_group_context_records_image_file_path_in_recent_and_memory()
    test_group_context_preserves_non_bot_mentions()
    test_group_memory_allows_only_inbound_image_file_paths()
    print('OK: group recent context sticker placeholders verified')
