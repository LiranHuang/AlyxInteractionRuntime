#!/usr/bin/env python3
from __future__ import annotations

import sys
import io
import os
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / 'alyx_interaction_runtime'))

from app.adapters.snowluma_inbound import normalize_snowluma_event
from plugins.interaction_trigger import image_sources as inbound_image_sources


def test_image_plugin_import_does_not_require_openclaw_backend() -> None:
    env = dict(os.environ)
    for key in ('OPENCLAW_CONFIG_PATH', 'OPENCLAW_BIN', 'ALYX_RUNTIME_ROOT'):
        env.pop(key, None)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    code = "import sys; import plugins.interaction_trigger.image_sources; assert 'alyx_interaction_runtime.app.openclaw_persistent_backend' not in sys.modules"
    subprocess.run([sys.executable, '-c', code], cwd=ROOT, env=env, check=True)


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
    image = Path('/tmp/alyx-inbound-sticker-media-test.gif')
    image.write_bytes(b'gif bytes')
    original_download = inbound_image_sources._download_inbound_image
    calls: list[str] = []

    def fake_download(url: str, message_id: str, idx: int) -> tuple[str, str]:
        calls.append(url)
        return str(image), image.name

    try:
        inbound_image_sources._download_inbound_image = fake_download
        sources, audit = inbound_image_sources.prepare_inbound_image_sources(
            {'images': [{'url': 'https://example.invalid/sticker.gif', 'summary': '[动画表情]', 'emoji_id': '123'}]},
            [{'type': 'image', 'data': {'url': 'https://example.invalid/sticker.gif', 'summary': '[动画表情]', 'emoji_id': '123'}}],
            'sticker-media-test',
        )
    finally:
        inbound_image_sources._download_inbound_image = original_download
        image.unlink(missing_ok=True)

    assert calls == ['https://example.invalid/sticker.gif']
    assert len(sources) == 1
    assert sources[0]['type'] == 'qq_chat_image_path'
    assert sources[0]['mime_type'] == 'image/gif'
    assert audit[0]['source'] == 'downloaded_url'
    assert 'qq_sticker_image_skipped' not in str(audit)


def test_downloaded_gif_bytes_override_misleading_jpeg_url() -> None:
    gif_bytes = b'GIF89a' + (b'\x00' * 32)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        with patch.object(inbound_image_sources, 'OPENCLAW_INBOUND_MEDIA_DIR', root), \
             patch.object(inbound_image_sources.urllib.request, 'urlopen', return_value=io.BytesIO(gif_bytes)):
            sources, audit = inbound_image_sources.prepare_inbound_image_sources(
                {'images': [{'url': 'https://example.invalid/sticker.jpg'}]}, [], 'mime-mismatch')

        assert len(sources) == 1
        assert sources[0]['name'].endswith('.gif')
        assert sources[0]['mime_type'] == 'image/gif'
        assert Path(sources[0]['path']).read_bytes() == gif_bytes
        assert not list(root.glob('*.jpg'))
        assert audit[0]['mime_type'] == 'image/gif'


def test_media_materialization_ttl_and_context() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        old = root / 'alyx-observed-old---image-0.jpg'
        old.write_bytes(b'old')
        os.utime(old, (1, 1))
        original = root / 'original.png'
        original.write_bytes(b'image')
        with patch.object(inbound_image_sources, 'OPENCLAW_INBOUND_MEDIA_DIR', root):
            sources, audit = inbound_image_sources.prepare_inbound_image_sources(
                {'images': [{'path': str(original)}, {'file_id': 'unresolved'}]}, [], 'observed-id', image_context='quoted_message')
        assert not old.exists()
        assert Path(sources[0]['path']).read_bytes() == b'image'
        assert sources[0]['is_quoted_image'] is True
        assert audit[0]['note'] == 'observed_inbound_image_ttl_24h'
        assert audit[-1]['note'] == 'file_id_only'


def test_download_limit_and_forward_context() -> None:
    with tempfile.TemporaryDirectory() as directory:
        with patch.object(inbound_image_sources, 'OPENCLAW_INBOUND_MEDIA_DIR', Path(directory)), \
             patch.object(inbound_image_sources, 'MAX_INBOUND_IMAGE_BYTES', 3), \
             patch.object(inbound_image_sources.urllib.request, 'urlopen', return_value=io.BytesIO(b'large')):
            sources, audit = inbound_image_sources.prepare_inbound_image_sources(
                {'images': [{'url': 'https://example.invalid/a.jpg'}]}, [], 'message', image_context='forward_record_image')
        assert sources == []
        assert audit[0]['note'] == 'image_too_large'


if __name__ == '__main__':
    test_snowluma_mface_is_preserved_as_inbound_media()
    test_sticker_image_candidate_is_materialized_for_openclaw_image_tool()
    test_downloaded_gif_bytes_override_misleading_jpeg_url()
    test_media_materialization_ttl_and_context()
    test_download_limit_and_forward_context()
    print('OK: inbound sticker media is forwarded to OpenClaw image tool')
