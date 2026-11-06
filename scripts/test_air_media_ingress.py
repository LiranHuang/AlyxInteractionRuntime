"""Focused AIR media ingress checks: validation, durable storage, media-only replies."""
from __future__ import annotations

import base64
import io
import os
import tempfile
from pathlib import Path

import pytest
from PIL import Image

from alyx_interaction_runtime.app import air_media
from alyx_interaction_runtime.app.air_model_request import inbound_file_attachments
from alyx_interaction_runtime.app.air_task_runtime import AirTaskRuntime


def _png() -> bytes:
    output = io.BytesIO()
    Image.new('RGB', (2, 2), (120, 30, 200)).save(output, format='PNG')
    return output.getvalue()


def _item() -> dict:
    return {'mediaType': 'image/png', 'data': base64.b64encode(_png()).decode('ascii'), 'name': 'cat.png'}


def test_store_outbound_images_validates_and_is_idempotent() -> None:
    with tempfile.TemporaryDirectory() as directory:
        first = air_media.store_outbound_images('alyx', [_item()], root=directory)
        second = air_media.store_outbound_images('alyx', [_item()], root=directory)
        assert first == second
        assert len(first) == 1
        path = Path(first[0])
        assert path.is_file()
        assert path.read_bytes() == _png()
        assert path.parent.parent.name == 'alyx'


def test_store_outbound_images_rejects_invalid_items() -> None:
    with tempfile.TemporaryDirectory() as directory:
        with pytest.raises(ValueError):
            air_media.store_outbound_images('alyx', [{'mediaType': 'image/png', 'data': 'not-base64'}], root=directory)
        with pytest.raises(ValueError):
            air_media.store_outbound_images('alyx', [{'mediaType': 'not-a-media-type', 'data': 'aGk='}], root=directory)
        with pytest.raises(ValueError):
            air_media.store_outbound_images('alyx', [_item()] * 7, root=directory)


def test_append_media_directives_is_idempotent() -> None:
    assert air_media.append_media_directives('hello', ['/media/a.png']) == 'hello\nMEDIA:/media/a.png'
    assert air_media.append_media_directives('hello\nMEDIA:/media/a.png', ['/media/a.png']) == 'hello\nMEDIA:/media/a.png'
    assert air_media.append_media_directives('', ['/media/a.png']) == 'MEDIA:/media/a.png'


def test_runtime_accepts_text_and_image_only_replies() -> None:
    with tempfile.TemporaryDirectory() as directory:
        old_root = os.environ.get('ALYX_MEDIA_ROOT')
        os.environ['ALYX_MEDIA_ROOT'] = directory
        runtime = AirTaskRuntime(Path(directory) / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
        try:
            for task_id, output in (('media-text', 'look'), ('media-only', '')):
                runtime.submit(task_id, 'alyx', 'group:1', {'content': 'hello'}, activate=True)
                claimed = runtime.claim('alyx', 'dsh:alyx')
                assert claimed is not None
                runtime.bind_session(task_id, 'alyx', 'dsh:alyx', 'backend-1', claimed['claim_epoch'])
                runtime.send_message(
                    account='alyx', owner='dsh:alyx', message_id=f'{task_id}:reply',
                    session_ref='group:1', backend_session_id='backend-1',
                    reply_to=task_id, claim_epoch=claimed['claim_epoch'],
                    output=output, media=[_item()],
                )
                result = runtime.result(task_id, 'alyx')
                assert result is not None
                assert result['text'] == output
                assert len(result['media']) == 1
                assert Path(result['media'][0]['path']).is_file()
        finally:
            runtime.close()
            if old_root is None:
                os.environ.pop('ALYX_MEDIA_ROOT', None)
            else:
                os.environ['ALYX_MEDIA_ROOT'] = old_root


def test_store_outbound_media_supports_audio_video_and_files() -> None:
    with tempfile.TemporaryDirectory() as directory:
        items = [
            {'kind': 'audio', 'mediaType': 'audio/ogg', 'data': base64.b64encode(b'OggS\x00fake').decode('ascii'), 'name': 'voice.ogg'},
            {'kind': 'video', 'mediaType': 'video/mp4', 'data': base64.b64encode(b'\x00\x00\x00\x18ftypmp42fake').decode('ascii'), 'name': 'clip.mp4'},
            {'kind': 'file', 'mediaType': 'text/plain', 'data': base64.b64encode(b'hello').decode('ascii'), 'name': 'note.txt'},
        ]
        stored = air_media.store_outbound_media('alyx', items, root=directory)
        assert [item['kind'] for item in stored] == ['audio', 'video', 'file']
        assert all(Path(item['path']).is_file() for item in stored)
        text = air_media.append_media_directives('', stored)
        assert text.splitlines()[0].startswith('AUDIO:')
        assert any(line.startswith('VIDEO:') for line in text.splitlines())
        assert any(line.startswith('FILE:') for line in text.splitlines())


def test_media_total_limit_rejects_before_any_file_is_written(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(air_media, 'MAX_TOTAL_BYTES', 5)
    items = [
        {'kind': 'file', 'mediaType': 'text/plain', 'data': base64.b64encode(b'abc').decode('ascii')},
        {'kind': 'file', 'mediaType': 'text/plain', 'data': base64.b64encode(b'def').decode('ascii')},
    ]
    with pytest.raises(ValueError, match='total size'):
        air_media.store_outbound_media('alyx', items, root=tmp_path)
    assert list(tmp_path.rglob('*')) == []


def test_media_total_limit_fits_mcp_request_body() -> None:
    encoded = 4 * ((air_media.MAX_TOTAL_BYTES + 2) // 3)
    assert encoded < 24 * 1024 * 1024 - 1024 * 1024


def test_inbound_file_attachments_reads_local_files(monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as directory:
        monkeypatch.setenv('ALYX_MEDIA_ROOT', directory)
        source = Path(directory) / 'note.txt'
        source.write_bytes(b'hello from qq')
        parts = inbound_file_attachments({'media': {'files': [{'path': str(source), 'name': 'note.txt', 'mimeType': 'text/plain'}]}})
        assert len(parts) == 1
        assert parts[0]['type'] == 'file' and parts[0]['kind'] == 'file'
        assert parts[0]['fileName'] == 'note.txt'
        assert base64.b64decode(parts[0]['content']) == b'hello from qq'


def test_generic_outbound_directives_cover_all_media_kinds() -> None:
    from alyx_interaction_runtime.app.outbound_service import _split_outbound_directives
    text, attachments = _split_outbound_directives(
        '看这里\nMEDIA:/media/a.png\nAUDIO:/media/b.ogg\nVIDEO:/media/c.mp4\nFILE:/media/d.txt'
    )
    assert text == ''
    assert [item['kind'] for item in attachments] == ['image', 'audio', 'video', 'file']
    body, attachments = _split_outbound_directives('说明\nVIDEO:/media/c.mp4\nFILE:/media/d.txt')
    assert body == '说明'
    assert [item['kind'] for item in attachments] == ['video', 'file']


def test_group_generic_media_sends_each_segment_separately(monkeypatch) -> None:
    from alyx_interaction_runtime.app import outbound_service as outbound
    calls: list[list[dict]] = []
    monkeypatch.setattr(outbound, '_filter_deliverable_media_paths', lambda paths, **kwargs: list(paths))
    monkeypatch.setattr(outbound, '_dedupe_claim_or_suppress', lambda *args, **kwargs: (True, 'key'))
    monkeypatch.setattr(outbound, '_dedupe_mark_sent', lambda *args, **kwargs: None)
    monkeypatch.setattr(outbound, '_dedupe_release_claim', lambda *args, **kwargs: None)
    monkeypatch.setattr(outbound, 'send_group_segments', lambda group_id, segments, **kwargs: calls.append(list(segments)) or {'success': True})
    result = outbound.send_group_reply(
        '123456',
        'AUDIO:/media/a.ogg\nVIDEO:/media/b.mp4\nFILE:/media/c.txt|note.txt',
        source='generic_group_test',
    )
    assert result['success'] is True
    assert [[segment['type'] for segment in batch] for batch in calls] == [['record'], ['video'], ['file']]
    assert calls[-1][0]['data']['name'] == 'note.txt'


def test_inbound_audio_and_video_materialize_as_file_parts(monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as directory:
        monkeypatch.setenv('ALYX_MEDIA_ROOT', directory)
        audio = Path(directory) / 'voice.ogg'
        video = Path(directory) / 'clip.mp4'
        audio.write_bytes(b'OggS\x00fake')
        video.write_bytes(b'\x00\x00\x00\x18ftypmp42fake')
        parts = inbound_file_attachments({'media': {
            'audio': [{'path': str(audio), 'name': 'voice.ogg'}],
            'files': [{'path': str(video), 'name': 'clip.mp4'}],
        }})
        assert [part['kind'] for part in parts] == ['audio', 'video']
        assert parts[0]['mimeType'] in {'audio/ogg', 'application/octet-stream'}
        assert parts[1]['mimeType'] in {'video/mp4', 'application/octet-stream'}
