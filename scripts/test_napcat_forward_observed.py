#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import main
from app.adapters.napcat_adapter import napcat_message_to_text, parse_napcat_segments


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


class FakeNapCatClient:
    def __init__(self):
        self.calls: list[str] = []

    def get_forward_msg(self, forward_id: str):
        self.calls.append(str(forward_id))
        return {
            'ok': True,
            'body': {
                'retcode': 0,
                'data': {
                    'messages': [
                        {'sender': {'nickname': '甲'}, 'message': [{'type': 'text', 'data': {'text': '第一条'}}]},
                        {'sender': {'nickname': '乙'}, 'content': [{'type': 'at', 'data': {'qq': '123', 'name': '丙'}}, {'type': 'text', 'data': {'text': ' 第二条'}}]},
                    ],
                },
            },
        }


def main_test() -> None:
    segments = parse_napcat_segments([
        {'type': 'forward', 'data': {'id': 'forward-abc'}},
        {'type': 'text', 'data': {'text': '旁边文字'}},
    ])
    assert segments[0]['type'] == 'forward'
    assert '[合并转发:forward-abc]' in napcat_message_to_text([{'type': 'forward', 'data': {'id': 'forward-abc'}}])

    client = FakeNapCatClient()
    with Patch(main, 'get_napcat_client', lambda: client):
        text, facts = main._fetch_forwarded_chat_text(segments, group_id='1072756612', user_id='534612161', message_id='m1')
    assert client.calls == ['forward-abc']
    assert '【合并转发聊天记录 id=forward-abc】' in text
    assert '甲: 第一条' in text
    assert '乙: @丙 第二条' in text
    assert facts == [{'forward_id': 'forward-abc', 'ok': True, 'node_count': 2, 'line_count': 2}]
    print('OK: NapCat forward records are fetched and normalized for observed QQMA context')


if __name__ == '__main__':
    main_test()
