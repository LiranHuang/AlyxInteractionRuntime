#!/usr/bin/env python3
from __future__ import annotations

import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

from qq_agent_service.app import server


def test_bridge_media_reply_returns_structured_image_segments() -> None:
    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / 'assets.jpg'
        image.write_bytes(b'fake-jpg')

        payload = server._bridge_reply_payload(
            f'MEDIA:{image}',
            scene='group',
            user_id='534612161',
            display_name='LeonYellow',
            context={'group_id': '1072756612', 'user_id': '534612161'},
        )

    assert payload['reply'] == ''
    segments = payload['segments']
    assert len(segments) == 1
    assert segments[0]['type'] == 'image'
    assert str(segments[0]['data']['file']).startswith(('base64://', 'file://', 'http://', 'https://'))
    assert 'MEDIA:' not in str(payload)


def test_bridge_media_reply_keeps_text_with_image_segments() -> None:
    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / 'assets.jpg'
        image.write_bytes(b'fake-jpg')

        payload = server._bridge_reply_payload(
            f'资产图来了\nMEDIA:{image}',
            scene='group',
            user_id='534612161',
            display_name='LeonYellow',
            context={'group_id': '1072756612', 'user_id': '534612161'},
        )

    assert payload['reply'] == '@534612161 资产图来了'
    segments = payload['segments']
    assert [seg['type'] for seg in segments] == ['at', 'text', 'image']
    assert str(segments[-1]['data']['file']).startswith(('base64://', 'file://', 'http://', 'https://'))
    assert 'MEDIA:' not in str(payload)


def test_bridge_inbound_endpoint_returns_media_segments() -> None:
    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / 'assets.jpg'
        image.write_bytes(b'fake-jpg')
        old_handle = server.handle_message
        try:
            server.handle_message = lambda *args, **kwargs: (f'MEDIA:{image}', [])  # type: ignore[assignment]
            resp = TestClient(server.app).post('/plugins/webhooks/bridge-inbound', json={
                'content': '我的资产',
                'user_id': '534612161',
                'group_id': '1072756612',
                'display_name': 'LeonYellow',
                'message_id': f'unit-bridge-media-{time.time_ns()}',
            })
        finally:
            server.handle_message = old_handle  # type: ignore[assignment]

    assert resp.status_code == 200
    payload = resp.json()
    assert payload['reply'] == ''
    assert len(payload['segments']) == 1
    assert payload['segments'][0]['type'] == 'image'
    assert str(payload['segments'][0]['data']['file']).startswith(('base64://', 'file://', 'http://', 'https://'))
    assert 'MEDIA:' not in str(payload)


def test_bridge_private_sticker_reply_returns_structured_image_segments() -> None:
    payload = server._bridge_reply_payload(
        '主人，Alyx贴过来啦 [sticker:alyx_cute_playful_greeting]',
        scene='private',
        user_id='534612161',
        display_name='LeonYellow',
        context={'user_id': '534612161'},
    )

    assert payload['reply'] == '主人，Alyx贴过来啦'
    segments = payload['segments']
    assert [seg['type'] for seg in segments] == ['text', 'image']
    assert '[sticker:' not in str(payload)
    assert str(segments[-1]['data']['file']).startswith(('base64://', 'file://', 'http://', 'https://'))


def test_bridge_group_meme_sticker_reply_returns_structured_image_segments() -> None:
    payload = server._bridge_reply_payload(
        '普通表情也走同一路径 [sticker:meme_doubtful]',
        scene='group',
        user_id='534612161',
        display_name='LeonYellow',
        context={'group_id': '1072756612', 'user_id': '534612161'},
    )

    assert payload['reply'] == '@534612161 普通表情也走同一路径'
    segments = payload['segments']
    assert [seg['type'] for seg in segments] == ['at', 'text', 'text', 'image']
    assert '[sticker:' not in str(payload)
    assert str(segments[-1]['data']['file']).startswith(('base64://', 'file://', 'http://', 'https://'))


if __name__ == '__main__':
    test_bridge_media_reply_returns_structured_image_segments()
    test_bridge_media_reply_keeps_text_with_image_segments()
    test_bridge_inbound_endpoint_returns_media_segments()
    test_bridge_private_sticker_reply_returns_structured_image_segments()
    test_bridge_group_meme_sticker_reply_returns_structured_image_segments()
    print('OK: bridge media segments verified')
