#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / 'qq_agent_service'))

from app.envelope import normalize_snowluma_event
from qq_agent_service.app import router


def test_snowluma_mface_is_preserved_as_inbound_media() -> None:
    event = {
        'post_type': 'message',
        'message_type': 'private',
        'user_id': '534612161',
        'self_id': '2267236706',
        'message_id': 'mface-media-test',
        'message': [{'type': 'mface', 'data': {'url': 'https://example.invalid/sticker.gif', 'summary': '[动画表情]'}}],
    }

    envelope = normalize_snowluma_event(event, 'qq_private_default')

    assert envelope['message_segments'] == event['message']
    assert envelope['media']['images'] == [{'url': 'https://example.invalid/sticker.gif', 'summary': '[动画表情]'}]


def test_sticker_image_candidate_is_materialized_for_openclaw_image_tool() -> None:
    image = Path('/tmp/qqagent-inbound-sticker-media-test.gif')
    image.write_bytes(b'gif bytes')
    original_download = router._download_inbound_image
    calls: list[str] = []

    def fake_download(url: str, message_id: str, idx: int) -> tuple[str, str]:
        calls.append(url)
        return str(image), image.name

    try:
        router._download_inbound_image = fake_download
        sources, audit = router._prepare_image_tool_sources(
            {'images': [{'url': 'https://example.invalid/sticker.gif', 'summary': '[动画表情]', 'emoji_id': '123'}]},
            [{'type': 'image', 'data': {'url': 'https://example.invalid/sticker.gif', 'summary': '[动画表情]', 'emoji_id': '123'}}],
            'sticker-media-test',
        )
    finally:
        router._download_inbound_image = original_download
        image.unlink(missing_ok=True)

    assert calls == ['https://example.invalid/sticker.gif']
    assert len(sources) == 1
    assert sources[0]['type'] == 'qq_chat_image_path'
    assert sources[0]['mime_type'] == 'image/gif'
    assert audit[0]['source'] == 'downloaded_url'
    assert 'qq_sticker_image_skipped' not in str(audit)


if __name__ == '__main__':
    test_snowluma_mface_is_preserved_as_inbound_media()
    test_sticker_image_candidate_is_materialized_for_openclaw_image_tool()
    print('OK: inbound sticker media is forwarded to OpenClaw image tool')
