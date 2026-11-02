#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / 'alyx_interaction_runtime'
for path in (SERVICE, ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app.adapters.snowluma_adapter import snowluma_message_to_text, parse_snowluma_segments
from alyx_interaction_runtime.app import snowluma_forward_records as fr
from alyx_interaction_runtime.app.snowluma_client import SnowlumaClientService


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


class FakeClient:
    def __init__(self):
        self.calls: list[str] = []

    def get_forward_msg(self, forward_id: str):
        self.calls.append(str(forward_id))
        if str(forward_id) == 'nested-def':
            return {
                'ok': True,
                'status_code': 200,
                'body': {
                    'retcode': 0,
                    'data': {
                        'messages': [
                            {'sender': {'nickname': '内层甲'}, 'message': [{'type': 'text', 'data': {'text': '第二层内容'}}]},
                            {'sender': {'nickname': '内层乙'}, 'message': [{'type': 'image', 'data': {'url': 'nested-image'}}]},
                        ],
                    },
                },
            }
        return {
            'ok': True,
            'status_code': 200,
            'body': {
                'retcode': 0,
                'data': {
                    'messages': [
                        {'sender': {'nickname': '甲'}, 'message': [{'type': 'text', 'data': {'text': '第一条'}}]},
                        {'sender': {'nickname': '乙'}, 'message': [{'type': 'image', 'data': {'url': 'x'}}]},
                        {'sender': {'nickname': '丙'}, 'message': [{'type': 'at', 'data': {'qq': '123', 'name': '丁'}}, {'type': 'text', 'data': {'text': ' 第二条'}}]},
                        {'sender': {'nickname': '套娃'}, 'message': [{'type': 'forward', 'data': {'id': 'nested-def', 'content': [
                            {'sender': {'nickname': '内层甲'}, 'message': [{'type': 'text', 'data': {'text': '第二层内容'}}]},
                            {'sender': {'nickname': '内层乙'}, 'message': [{'type': 'image', 'data': {'url': 'nested-image'}}]},
                        ]}}]},
                    ],
                },
            },
        }


def main() -> None:
    segments = parse_snowluma_segments([
        {'type': 'forward', 'data': {'id': 'forward-abc', 'title': 'KKK-唐中唐打枪王的聊天记录'}},
        {'type': 'text', 'data': {'text': '旁边文字'}},
    ])
    assert fr.extract_forward_segment_ids(segments) == ['forward-abc']
    assert fr.extract_forward_ids_from_text('[合并转发聊天记录卡片:id=7643185700378512830]') == ['7643185700378512830']
    assert fr.extract_forward_ids_from_text('[CQ:forward,id=7643185700378512830]') == ['7643185700378512830']
    assert '合并转发聊天记录卡片' in snowluma_message_to_text([{'type': 'forward', 'data': {'id': 'forward-abc', 'title': '标题'}}])

    client = FakeClient()
    with Patch(fr, 'get_snowluma_client', lambda: client):
        result = fr.fetch_forward_records_from_segments(segments, limit_per_forward=2)
    assert client.calls == ['forward-abc']
    assert result[0]['ok'] is True
    assert result[0]['node_count'] == 4
    assert result[0]['truncated'] is True
    assert result[0]['records'] == [
        {'sender': '甲', 'user_id': '', 'time': '', 'text': '第一条', 'nested_forward_ids': []},
        {'sender': '乙', 'user_id': '', 'time': '', 'text': '[图片]', 'nested_forward_ids': []},
    ]
    assert result[0]['image_count'] == 1
    assert fr.image_segments_from_forward_results(result, limit=3) == [{'type': 'image', 'data': {'url': 'x'}}]
    observed_text = fr.format_forward_records_for_observed(result)
    assert '【合并转发聊天记录内容】forward-abc' in observed_text
    assert '1. 甲: 第一条' in observed_text
    assert '2. 乙: [图片]' in observed_text
    assert '后续记录已截断' in observed_text

    client.calls.clear()
    with Patch(fr, 'get_snowluma_client', lambda: client):
        nested_result = fr.fetch_forward_records_from_segments(segments, limit_per_forward=10, max_depth=2)
    assert client.calls == ['forward-abc']
    nested_record = nested_result[0]['records'][3]
    assert nested_record['nested_forward_ids'] == ['nested-def']
    assert nested_record['nested_forward_records'][0]['records'][0]['text'] == '第二层内容'
    assert {'type': 'image', 'data': {'url': 'nested-image'}} in fr.image_segments_from_forward_results(nested_result, limit=10)
    nested_text = fr.format_forward_records_for_observed(nested_result)
    assert '4. 套娃: [合并转发聊天记录卡片:id=nested-def]' in nested_text
    assert '  【合并转发聊天记录内容】nested-def' in nested_text
    assert '  1. 内层甲: 第二层内容' in nested_text

    client.calls.clear()
    with Patch(fr, 'get_snowluma_client', lambda: client):
        shallow_result = fr.fetch_forward_records_from_segments(segments, limit_per_forward=10, max_depth=0)
    assert client.calls == ['forward-abc']
    assert shallow_result[0]['records'][3]['nested_forward_ids'] == ['nested-def']
    assert 'nested_forward_records' not in shallow_result[0]['records'][3]

    calls: list[tuple[str, dict]] = []
    svc = object.__new__(SnowlumaClientService)
    svc.call_api = lambda action, payload: calls.append((action, payload)) or {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}
    assert svc.get_forward_msg('12345')['ok'] is True
    assert calls == [('get_forward_msg', {'message_id': '12345'})]
    print('OK: Snowluma forward record read capability verified')


if __name__ == '__main__':
    main()
