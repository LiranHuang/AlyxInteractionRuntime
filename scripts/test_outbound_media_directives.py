import base64
import io
from pathlib import Path
import os
import tempfile

from PIL import Image

from alyx_interaction_runtime.app import outbound_service as outbound
from alyx_interaction_runtime.app import snowluma_client


def _decode_base64_media(file_value: str) -> bytes:
    assert file_value.startswith('base64://')
    return base64.b64decode(file_value.removeprefix('base64://').encode('ascii'))


def test_launch_notice_images_use_same_encoding_as_other_images(tmp_path):
    source = tmp_path / 'screenshot.png'
    Image.frombytes('RGB', (1800, 1400), os.urandom(1800 * 1400 * 3)).save(source)
    original, original_size = outbound._snowluma_local_media_for_outbound(source, source='other')
    for notice_source in ('ironblood_arsenal_launch_notice_preview', 'ironblood_arsenal_launch_notice_preview_resend', 'ironblood_arsenal_launch_notice'):
        value, size = outbound._snowluma_local_media_for_outbound(source, source=notice_source)
        raw = _decode_base64_media(value)
        assert value == original
        assert size == original_size == len(raw)
        with Image.open(io.BytesIO(raw)) as image:
            assert image.format == 'PNG'
            assert max(image.size) <= 1024


def test_image_compression_preserves_semantics_on_actual_private_send(tmp_path, monkeypatch):
    class Transport:
        def __init__(self):
            self.messages = []

        def perform_action(self, action, **kwargs):
            self.messages.append((action, kwargs))
            return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok'}}

    transport = Transport()
    monkeypatch.setattr(outbound, '_outbound_message_transport', lambda *a, **k: ('snowluma', transport))
    monkeypatch.setattr(outbound, '_record_private_outbound_delivery', lambda *a, **k: None)
    monkeypatch.setattr(outbound, 'audit', lambda *a, **k: None)
    rgb = tmp_path / 'large.png'
    Image.frombytes('RGB', (1700, 1000), os.urandom(1700 * 1000 * 3)).save(rgb)
    rgba = tmp_path / 'transparent.png'
    Image.new('RGBA', (1700, 10), (255, 0, 0, 0)).save(rgba)
    palette = tmp_path / 'palette.png'
    im = Image.new('P', (1700, 10))
    im.save(palette, transparency=0)
    animation = tmp_path / 'animated.gif'
    frames = [Image.new('RGB', (1700, 10), color) for color in ('red', 'blue')]
    frames[0].save(animation, save_all=True, append_images=frames[1:], duration=100, loop=0)
    small = tmp_path / 'small.png'
    Image.new('RGB', (10, 10)).save(small)
    invalid = tmp_path / 'broken.png'
    invalid.write_bytes(b'not an image')
    mismatch = tmp_path / 'mismatch.jpg'
    mismatch.write_bytes(rgb.read_bytes())
    originals = {p: p.read_bytes() for p in (rgb, rgba, palette, animation, small, invalid, mismatch)}
    for path in originals:
        result = outbound.send_private_segments('123', [{'type': 'image', 'data': {'file': str(path)}}])
        assert result['success']
        payload = _decode_base64_media(transport.messages[-1][1]['message'][0]['data']['file'])
        assert path.read_bytes() == originals[path]
        if path == rgb:
            assert len(payload) < len(originals[path])
            with Image.open(io.BytesIO(payload)) as image:
                assert image.format == 'PNG' and max(image.size) <= 1024
        else:
            assert payload == originals[path]
    outbound.send_private_segments('123', [{'type': 'file', 'data': {'file': str(rgb)}}])
    assert _decode_base64_media(transport.messages[-1][1]['message'][0]['data']['file']) == originals[rgb]
    outbound.send_private_file('123', rgb)
    assert _decode_base64_media(transport.messages[-1][1]['file_ref']) == originals[rgb]


def test_compression_formats_and_encode_failure(monkeypatch):
    for fmt, name in [('JPEG', 'photo.jpg'), ('WEBP', 'photo.webp')]:
        buf = io.BytesIO()
        Image.frombytes('RGB', (1700, 1000), os.urandom(1700 * 1000 * 3)).save(buf, format=fmt, quality=95)
        raw = buf.getvalue()
        compressed, changed = outbound._compress_image_for_qq(raw, name)
        assert changed and len(compressed) < len(raw)
        with Image.open(io.BytesIO(compressed)) as image:
            assert image.format == fmt and max(image.size) <= 1024
    monkeypatch.setattr(Image.Image, 'save', lambda *a, **k: (_ for _ in ()).throw(OSError('encode failed')))
    assert outbound._compress_image_for_qq(raw, name) == (raw, False)


def test_native_windows_media_path_is_not_rewritten_to_wsl(tmp_path):
    if os.name != 'nt':
        return
    source = tmp_path / 'screenshot.png'
    Image.new('RGB', (10, 10)).save(source)
    assert outbound._local_media_candidate_path(str(source)) == source.resolve()
    assert outbound._filter_deliverable_media_paths([str(source)]) == [str(source.resolve())]


class FakeSnowluma:
    def __init__(self, *, private_ok=True, group_ok=True):
        self.group_calls = []
        self.private_calls = []
        self.private_forward_calls = []
        self.private_text_calls = []
        self.private_ok = private_ok
        self.group_ok = group_ok

    def send_group_segments(self, group_id, segments, **_kwargs):
        self.group_calls.append((group_id, segments))
        return {'ok': self.group_ok, 'status_code': 200, 'body': {'retcode': 0 if self.group_ok else 200, 'status': 'ok' if self.group_ok else 'failed'}}

    def send_group_msg(self, group_id, message, **_kwargs):
        raise AssertionError('MEDIA replies must not be sent as plain group text')

    def send_private_segments(self, user_id, segments, **_kwargs):
        self.private_calls.append((user_id, segments))
        return {'ok': self.private_ok, 'status_code': 200, 'body': {'retcode': 0 if self.private_ok else 200, 'status': 'ok' if self.private_ok else 'failed'}}

    def send_private_msg(self, user_id, message, **_kwargs):
        self.private_text_calls.append((user_id, message))
        return {'ok': self.private_ok, 'status_code': 200, 'body': {'retcode': 0 if self.private_ok else 200, 'status': 'ok' if self.private_ok else 'failed'}}

    def upload_private_file(self, user_id, file_path, name):
        self.private_calls.append((user_id, file_path, name))
        return {'ok': self.private_ok, 'status_code': 200, 'body': {'retcode': 0 if self.private_ok else 200, 'status': 'ok' if self.private_ok else 'failed'}}

    def send_private_forward_msg(self, user_id, messages):
        self.private_forward_calls.append((user_id, messages))
        return {'ok': self.private_ok, 'status_code': 200, 'body': {'retcode': 0 if self.private_ok else 200, 'status': 'ok' if self.private_ok else 'failed', 'data': {'message_id': 123}}}

    def perform_action(self, action, *, target_id, message, delivery_context):
        assert action == 'send_private_forward'
        return self.send_private_forward_msg(target_id, message)


class UnknownStatusSnowluma(FakeSnowluma):
    def send_group_segments(self, group_id, segments, **_kwargs):
        self.group_calls.append((group_id, segments))
        return {'ok': False, 'status_code': 0, 'body': {'error': 'timed out'}, 'error': 'exception'}

    def send_private_segments(self, user_id, segments, **_kwargs):
        self.private_calls.append((user_id, segments))
        return {'ok': False, 'status_code': 0, 'body': {'error': 'timed out'}, 'error': 'exception'}

    def send_private_msg(self, user_id, message, **_kwargs):
        self.private_text_calls.append((user_id, message))
        return {'ok': False, 'status_code': 0, 'body': {'error': 'timed out'}, 'error': 'exception'}


class SendMsgTimeoutSnowluma(FakeSnowluma):
    _timeout = 'Timeout: NTEvent serviceAndMethod:NodeIKernelMsgService/sendMsg ListenerName:NodeIKernelMsgListener/onMsgInfoListUpdate '

    def send_group_segments(self, group_id, segments, **_kwargs):
        self.group_calls.append((group_id, segments))
        return {
            'ok': False,
            'status_code': 200,
            'body': {'retcode': 200, 'status': 'failed', 'message': self._timeout, 'wording': self._timeout},
        }

    def send_private_segments(self, user_id, segments, **_kwargs):
        self.private_calls.append((user_id, segments))
        return {
            'ok': False,
            'status_code': 200,
            'body': {'retcode': 200, 'status': 'failed', 'message': self._timeout, 'wording': self._timeout},
        }

    def send_private_msg(self, user_id, message, **_kwargs):
        self.private_text_calls.append((user_id, message))
        return {
            'ok': False,
            'status_code': 200,
            'body': {'retcode': 200, 'status': 'failed', 'message': self._timeout, 'wording': self._timeout},
        }


class SendReplyTimeoutSnowluma(FakeSnowluma):
    def send_group_segments(self, group_id, segments, **_kwargs):
        self.group_calls.append((group_id, segments))
        return {
            'ok': False,
            'status_code': 200,
            'duration_ms': 75554,
            'body': {
                'retcode': 100,
                'status': 'failed',
                'wording': 'send reply 3568 timed out after 15000 ms',
            },
        }


class FileUploadEventCheckerSnowluma(FakeSnowluma):
    _event_checker = 'EventChecker Failed: NTEvent serviceAndMethod:NodeIKernelMsgService/sendMsg ListenerName:NodeIKernelMsgListener/onMsgInfoListUpdate'

    def upload_private_file(self, user_id, file_path, name):
        self.private_calls.append((user_id, file_path, name))
        return {
            'ok': False,
            'status_code': 200,
            'duration_ms': 60,
            'body': {'retcode': 200, 'status': 'failed', 'message': self._event_checker, 'wording': self._event_checker},
        }


def test_private_file_upload_uses_base64_payload_resource():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        fake = FakeSnowluma()
        doc = Path(td) / '铁血信条_二_委员会决策.md'
        doc.write_text('content', encoding='utf-8')
        try:
            outbound.get_snowluma_client = lambda: fake
            result = outbound.send_private_file('534612161', doc, name=doc.name, source='test_private_file_upload')
        finally:
            outbound.get_snowluma_client = old_client
        assert result['success'] is True
        assert len(fake.private_calls) == 1
        uid, file_ref, name = fake.private_calls[0]
        assert uid == '534612161'
        assert name == doc.name
        assert file_ref.startswith('base64://')
        assert _decode_base64_media(file_ref) == b'content'
        assert not file_ref.startswith('file://')
        assert not file_ref.startswith(str(doc.resolve()))


def test_private_file_upload_eventchecker_reports_unknown_success():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        fake = FileUploadEventCheckerSnowluma()
        doc = Path(td) / '铁血信条.txt'
        doc.write_text('content', encoding='utf-8')
        try:
            outbound.get_snowluma_client = lambda: fake
            result = outbound.send_private_file('534612161', doc, name=doc.name, source='main_menu_creed_file')
        finally:
            outbound.get_snowluma_client = old_client
        assert result['success'] is True
        assert result['delivery_status'] == 'unknown'
        assert result['delivery_status_unknown'] is True
        assert result['delivery_status_reason'] == 'snowluma_sendmsg_timeout_false_negative'
        assert result['transport'] == 'snowluma'
        assert result['transport_duration_ms'] == 60
        assert result['snowluma_duration_ms'] == 60
        assert len(fake.private_calls) == 1


def test_snowluma_media_segments_use_longer_transport_timeout():
    assert snowluma_client.MEDIA_SEGMENT_TIMEOUT_SECONDS == 60
    assert snowluma_client._segments_timeout([{'type': 'text', 'data': {'text': 'ok'}}]) == snowluma_client.DEFAULT_TIMEOUT_SECONDS
    assert snowluma_client._segments_timeout([{'type': 'text', 'data': {'text': '图'}}, {'type': 'image', 'data': {'file': 'base64://abc'}}]) == snowluma_client.MEDIA_SEGMENT_TIMEOUT_SECONDS


def test_private_forward_text_sends_chunked_nodes():
    fake = FakeSnowluma()
    old_transport, old_identity = outbound._outbound_message_transport, outbound.get_bot_identity
    try:
        outbound._outbound_message_transport = lambda *_args, **_kwargs: ('snowluma', fake)
        outbound.get_bot_identity = lambda: {'self_id': 'bot-a', 'name': 'Bot A'}
        result = outbound.send_private_forward_text(
            '534612161',
            '铁血信条 总览',
            '第一段\n' + ('很长的正文' * 500),
            source='test_private_forward_text',
        )
    finally:
        outbound._outbound_message_transport, outbound.get_bot_identity = old_transport, old_identity
    assert result['success'] is True
    assert len(fake.private_forward_calls) == 1
    uid, nodes = fake.private_forward_calls[0]
    assert uid == '534612161'
    assert len(nodes) >= 2
    assert all(node['type'] == 'node' for node in nodes)
    assert all(node['data']['uin'] == 'bot-a' and node['data']['name'] == 'Bot A' for node in nodes)
    assert '【铁血信条 总览】' in nodes[0]['data']['content']
    assert '(1/' in nodes[0]['data']['content']


def test_private_forward_uses_explicit_identity_and_fails_closed_when_unknown(monkeypatch):
    fake = FakeSnowluma()
    monkeypatch.setattr(outbound, '_outbound_message_transport', lambda *_args, **_kwargs: ('snowluma', fake))
    monkeypatch.setattr(outbound, 'get_bot_identity', lambda: {'self_id': 'bot-a', 'name': 'Bot A'})
    result = outbound.send_private_forward_text('user', 'title', 'text', context={'self_id': 'bot-b', 'bot_name': 'Bot B'})
    assert result['success'] is True
    assert fake.private_forward_calls[0][1][0]['data']['uin'] == 'bot-b'
    assert fake.private_forward_calls[0][1][0]['data']['name'] == 'Bot B'
    monkeypatch.setattr(outbound, 'get_bot_identity', lambda: {'self_id': '', 'name': 'Alyx'})
    result = outbound.send_private_forward_text('user', 'title', 'text')
    assert result == {'success': False, 'skipped': True, 'reason': 'bot_identity_unavailable'}
    assert len(fake.private_forward_calls) == 1


def test_bot_identity_never_falls_back_to_an_unrelated_account(monkeypatch, tmp_path):
    from alyx_interaction_runtime.app import config_service
    monkeypatch.setattr(config_service, 'active_snowluma_account_id', lambda: '')
    monkeypatch.setattr(config_service, 'resolve_bridge_config_path', lambda: tmp_path / 'missing-bridge.yaml')
    monkeypatch.setattr(config_service, 'get_snowluma_adapter_config_path', lambda: tmp_path / 'missing-adapter.yaml')
    assert config_service.get_bot_identity()['self_id'] == ''
    monkeypatch.setattr(config_service, 'active_snowluma_account_id', lambda: 'bot-c')
    assert config_service.get_bot_identity()['self_id'] == 'bot-c'


def test_group_media_directives_are_sent_as_image_segments():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        old_cache = outbound.OUTBOUND_MEDIA_CACHE_DIR
        fake = FakeSnowluma()
        image = Path(td) / 'cat.jpg'
        image.write_bytes(b'fake-jpg')
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound.OUTBOUND_MEDIA_CACHE_DIR = Path(td) / 'cache'
            result = outbound.send_group_reply(
                '123456',
                f'这些猫猫给主人看看喵\nMEDIA:{image}\n1. 好奇小猫',
                source='test_media_directive',
                context={'display_name': 'Leon'},
                mention_user_ids=['534612161'],
            )
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
            outbound.OUTBOUND_MEDIA_CACHE_DIR = old_cache
        assert result['success'] is True
        assert len(fake.group_calls) == 1
        _gid, segments = fake.group_calls[0]
        text = ''.join(seg.get('data', {}).get('text', '') for seg in segments if seg.get('type') == 'text')
        assert '这些猫猫给主人看看喵' in text
        assert '1. 好奇小猫' in text
        assert 'MEDIA:' not in text
        images = [seg for seg in segments if seg.get('type') == 'image']
        assert len(images) == 1
        file_value = str(images[0]['data']['file'])
        assert _decode_base64_media(file_value) == b'fake-jpg'


def test_group_media_directive_caption_at_digits_becomes_at_segment():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        old_cache = outbound.OUTBOUND_MEDIA_CACHE_DIR
        fake = FakeSnowluma()
        image = Path(td) / 'cat.jpg'
        image.write_bytes(b'fake-jpg')
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound.OUTBOUND_MEDIA_CACHE_DIR = Path(td) / 'cache'
            result = outbound.send_group_reply(
                '123456',
                f'@534612161 图来了喵\nMEDIA:{image}',
                source='test_media_directive_at_digits',
                context={'display_name': 'Leon'},
            )
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
            outbound.OUTBOUND_MEDIA_CACHE_DIR = old_cache
        assert result['success'] is True
        assert len(fake.group_calls) == 1
        _gid, segments = fake.group_calls[0]
        assert any(seg.get('type') == 'at' and seg.get('data', {}).get('qq') == '534612161' for seg in segments)
        text = ''.join(seg.get('data', {}).get('text', '') for seg in segments if seg.get('type') == 'text')
        assert '@534612161' not in text
        assert '图来了喵' in text
        assert len([seg for seg in segments if seg.get('type') == 'image']) == 1


def test_group_quote_reply_uses_snowluma_reply_segment_without_at_segment():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        fake = FakeSnowluma()
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            result = outbound.send_group_reply(
                '123456',
                '这梗有点会玩喵',
                source='test_observed_quote_delivery',
                context={'quote_message_id': '987654', 'observed_reply_delivery': 'snowluma_quote_no_at'},
                mention_user_ids=[],
                mention_sender=False,
            )
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        assert result['success'] is True
        assert len(fake.group_calls) == 1
        _gid, segments = fake.group_calls[0]
        assert segments[0] == {'type': 'reply', 'data': {'id': '987654'}}
        assert not any(seg.get('type') == 'at' for seg in segments)
        assert any(seg.get('type') == 'text' and seg.get('data', {}).get('text') == '这梗有点会玩喵' for seg in segments)


def test_group_audio_reply_suppresses_incompatible_quote_segment():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        old_group_access = outbound.group_message_access_decision
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        old_cache = outbound.OUTBOUND_MEDIA_CACHE_DIR
        fake = FakeSnowluma()
        audio = Path(td) / 'voice.wav'
        audio.write_bytes(b'fake-wav')
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.group_message_access_decision = lambda _group_id: (True, '')
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound.OUTBOUND_MEDIA_CACHE_DIR = Path(td) / 'cache'
            result = outbound.send_group_reply(
                '123456',
                f'AUDIO:{audio}',
                source='test_group_audio_without_quote',
                context={'quote_message_id': '987654', 'inbound_message_id': '987654'},
                mention_user_ids=[],
                mention_sender=False,
            )
        finally:
            outbound.get_snowluma_client = old_client
            outbound.group_message_access_decision = old_group_access
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
            outbound.OUTBOUND_MEDIA_CACHE_DIR = old_cache
        assert result['success'] is True
        assert len(fake.group_calls) == 1
        _gid, segments = fake.group_calls[0]
        assert [segment.get('type') for segment in segments] == ['record']
        assert not any(segment.get('type') == 'reply' for segment in segments)


def test_group_inline_media_after_plain_mention_is_sent_as_image_segment():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        old_cache = outbound.OUTBOUND_MEDIA_CACHE_DIR
        fake = FakeSnowluma()
        image = Path(td) / 'asset.jpg'
        image.write_bytes(b'fake-jpg')
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound.OUTBOUND_MEDIA_CACHE_DIR = Path(td) / 'cache'
            result = outbound.send_group_reply(
                '123456',
                f'MEDIA:{image}',
                source='test_inline_media_after_segment_prefix',
                context={'display_name': 'M团 LeonYellow'},
                mention_user_ids=['534612161'],
                mention_sender=True,
            )
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
            outbound.OUTBOUND_MEDIA_CACHE_DIR = old_cache
        assert result['success'] is True
        assert len(fake.group_calls) == 1
        _gid, segments = fake.group_calls[0]
        assert segments[:2] == [
            {'type': 'at', 'data': {'qq': '534612161'}},
            {'type': 'text', 'data': {'text': ' '}},
        ]
        text = ''.join(seg.get('data', {}).get('text', '') for seg in segments if seg.get('type') == 'text')
        assert 'MEDIA:' not in text
        assert text == ' '
        images = [seg for seg in segments if seg.get('type') == 'image']
        assert len(images) == 1
        file_value = str(images[0]['data']['file'])
        assert _decode_base64_media(file_value) == b'fake-jpg'


def test_inline_media_wording_is_sent_as_plain_text():
    class PlainTextFake(FakeSnowluma):
        def send_group_msg(self, group_id, message, **_kwargs):
            self.group_calls.append((group_id, message))
            return {'ok': self.group_ok, 'status_code': 200, 'body': {'retcode': 0 if self.group_ok else 200, 'status': 'ok' if self.group_ok else 'failed'}}

    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        fake = PlainTextFake()
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            reply = '农场 `MEDIA:farm_renders/*.jpg` 会走这个路径，测试 `MEDIA:farm.jpg` 不应吞掉正文。'
            result = outbound.send_group_reply('123456', reply, source='test_inline_media_wording_plain_text')
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        assert result['success'] is True
        assert fake.group_calls == [('123456', reply)]


def test_group_media_directives_keep_caption_when_sender_name_matches_context():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        fake = FakeSnowluma()
        image = Path(td) / 'caption.jpg'
        image.write_bytes(b'fake-jpg')
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            result = outbound.send_group_reply(
                '123456',
                f'图来了\nMEDIA:{image}',
                source='test_media_caption_no_at',
                context={'display_name': 'M团 LeonYellow', 'nickname': 'LeonYellow'},
                mention_user_ids=['534612161'],
                mention_sender=True,
            )
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        assert result['success'] is True
        _gid, segments = fake.group_calls[0]
        assert segments[:2] == [
            {'type': 'at', 'data': {'qq': '534612161'}},
            {'type': 'text', 'data': {'text': ' '}},
        ]
        text = ''.join(seg.get('data', {}).get('text', '') for seg in segments if seg.get('type') == 'text')
        assert text == ' 图来了'
        assert len([seg for seg in segments if seg.get('type') == 'image']) == 1



def test_group_media_directives_keep_text_and_image_segments():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        fake = FakeSnowluma()
        image = Path(td) / 'avatar.jpg'
        image.write_bytes(b'fake-jpg')
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            result = outbound.send_group_reply(
                '123456',
                f'注入成功\nMEDIA:{image}',
                source='test_media_caption_default',
                context={'display_name': 'Leon'},
                mention_user_ids=['534612161'],
                mention_sender=True,
            )
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        assert result['success'] is True
        _gid, segments = fake.group_calls[0]
        assert segments[:2] == [
            {'type': 'at', 'data': {'qq': '534612161'}},
            {'type': 'text', 'data': {'text': ' '}},
        ]
        text = ''.join(seg.get('data', {}).get('text', '') for seg in segments if seg.get('type') == 'text')
        assert text == ' 注入成功'
        assert len([seg for seg in segments if seg.get('type') == 'image']) == 1

def test_private_media_directives_are_sent_as_image_segments():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        fake = FakeSnowluma()
        image = Path(td) / 'cat.png'
        image.write_bytes(b'fake-png')
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            result = outbound.send_private_reply('534612161', f'图来了\nMEDIA:"{image}"', source='test_media_directive_private')
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        assert result['success'] is True
        assert len(fake.private_calls) == 1
        _uid, segments = fake.private_calls[0]
        text = ''.join(seg.get('data', {}).get('text', '') for seg in segments if seg.get('type') == 'text')
        assert text == '图来了'
        images = [seg for seg in segments if seg.get('type') == 'image']
        assert len(images) == 1
        assert _decode_base64_media(str(images[0]['data']['file'])) == b'fake-png'


def test_private_media_directives_use_original_local_file_payload():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        old_cache = outbound.OUTBOUND_MEDIA_CACHE_DIR
        fake = FakeSnowluma()
        image = Path(td) / 'cat.png'
        Image.new('RGBA', (64, 64), (255, 0, 0, 255)).save(image)
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound.OUTBOUND_MEDIA_CACHE_DIR = Path(td) / 'cache'
            result = outbound.send_private_reply('534612161', f'图来了\nMEDIA:{image}', source='test_private_media_original')
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
            outbound.OUTBOUND_MEDIA_CACHE_DIR = old_cache
        assert result['success'] is True
        _uid, segments = fake.private_calls[0]
        images = [seg for seg in segments if seg.get('type') == 'image']
        assert len(images) == 1
        file_value = str(images[0]['data']['file'])
        assert _decode_base64_media(file_value) == image.read_bytes()


def test_group_and_private_media_use_same_original_segment_path():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        old_cache = outbound.OUTBOUND_MEDIA_CACHE_DIR
        fake = FakeSnowluma()
        image = Path(td) / 'cat.png'
        Image.new('RGB', (64, 64), (0, 255, 0)).save(image)
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound.OUTBOUND_MEDIA_CACHE_DIR = Path(td) / 'cache'
            group_result = outbound.send_group_reply(
                '111840729',
                f'图来了\nMEDIA:{image}',
                source='test_same_media_path_group',
            )
            private_result = outbound.send_private_reply(
                '534612161',
                f'图来了\nMEDIA:{image}',
                source='test_same_media_path_private',
            )
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
            outbound.OUTBOUND_MEDIA_CACHE_DIR = old_cache
        assert group_result['success'] is True
        assert private_result['success'] is True
        group_file = [seg for seg in fake.group_calls[0][1] if seg.get('type') == 'image'][0]['data']['file']
        private_file = [seg for seg in fake.private_calls[0][1] if seg.get('type') == 'image'][0]['data']['file']
        assert str(group_file).startswith('base64://')
        assert str(private_file).startswith('base64://')
        assert group_file == private_file
        assert _decode_base64_media(str(group_file)) == image.read_bytes()


def test_long_report_media_directive_preserves_original_pixels(tmp_path, monkeypatch):
    class Transport:
        def __init__(self):
            self.messages = []

        def perform_action(self, action, **kwargs):
            self.messages.append((action, kwargs))
            return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok', 'data': {'message_id': 123}}}

    transport = Transport()
    monkeypatch.setattr(outbound, '_outbound_message_transport', lambda *a, **k: ('snowluma', transport))
    monkeypatch.setattr(outbound, 'group_message_access_decision', lambda _group: (True, ''))
    monkeypatch.setattr(outbound, '_emit_group_outbound_delivery', lambda *a, **k: None)
    # Windows sandbox paths contain braces; presentation cleanup is unrelated to media transport.
    monkeypatch.setattr(outbound, '_prepare_text', lambda text, _source: text)
    monkeypatch.setattr(outbound, 'OUTBOUND_DEDUPE_PATH', tmp_path / 'dedupe.json')
    monkeypatch.setattr(outbound, 'OUTBOUND_DEDUPE_LOCK_PATH', tmp_path / 'dedupe.lock')
    for size in ((1080, 8274), (8274, 1080)):
        source = tmp_path / f'final_report_{size[0]}.jpg'
        Image.new('RGB', size, (240, 245, 235)).save(source, quality=92)
        result = outbound.send_group_reply('123', f'MEDIA:{source}', source='air_task:weekly_report:segment:3')
        assert result['success']
        segments = transport.messages[-1][1]['message']
        payload = _decode_base64_media(next(seg['data']['file'] for seg in segments if seg['type'] == 'image'))
        assert payload == source.read_bytes()
        with Image.open(io.BytesIO(payload)) as image:
            assert image.size == size


def test_large_local_png_is_resized_without_jpeg_conversion():
    with tempfile.TemporaryDirectory() as td:
        old_cache = outbound.OUTBOUND_MEDIA_CACHE_DIR
        source = Path(td) / 'large.png'
        original_size = (1800, 1400)
        Image.frombytes('RGB', original_size, os.urandom(original_size[0] * original_size[1] * 3)).save(source)

        try:
            outbound.OUTBOUND_MEDIA_CACHE_DIR = Path(td) / 'cache'
            segment, meta = outbound.build_image_segment(str(source), source='test_local_image_default_jpeg')
        finally:
            outbound.OUTBOUND_MEDIA_CACHE_DIR = old_cache

        assert segment['type'] == 'image'
        rendered = _decode_base64_media(str(segment['data']['file']))
        assert len(rendered) < source.stat().st_size
        with Image.open(io.BytesIO(rendered)) as out:
            assert out.format == 'PNG' and max(out.size) <= 1024
        assert meta['image_payload_type'] == 'file_uri'
        assert 'image_optimized' not in meta


def test_local_image_original_file_uses_base64_media_payload():
    with tempfile.TemporaryDirectory() as td:
        old_cache = outbound.OUTBOUND_MEDIA_CACHE_DIR
        old_audit = outbound.audit
        events = []
        source = Path(td) / 'large.png'
        Image.frombytes('RGB', (1200, 1200), os.urandom(1200 * 1200 * 3)).save(source)
        try:
            outbound.OUTBOUND_MEDIA_CACHE_DIR = Path(td) / 'cache'
            outbound.audit = lambda event_type, **payload: events.append((event_type, payload))
            segment, meta = outbound.build_image_segment(str(source), source='test_local_image_jpeg_no_base64')
        finally:
            outbound.OUTBOUND_MEDIA_CACHE_DIR = old_cache
            outbound.audit = old_audit

        assert segment['type'] == 'image'
        rendered = _decode_base64_media(str(segment['data']['file']))
        assert len(rendered) < source.stat().st_size
        with Image.open(io.BytesIO(rendered)) as out:
            assert out.format == 'PNG' and max(out.size) <= 1024
        assert meta['image_payload_type'] == 'file_uri'
        assert 'image_optimized' not in meta
        assert any(name == 'outbound_local_media_base64_encoded' for name, _payload in events)
        assert not any(name == 'outbound_local_image_optimized' for name, _payload in events)


def test_existing_local_jpeg_is_sent_as_original_file_for_outbound():
    with tempfile.TemporaryDirectory() as td:
        old_cache = outbound.OUTBOUND_MEDIA_CACHE_DIR
        old_audit = outbound.audit
        events = []
        source = Path(td) / 'farm.jpg'
        Image.new('RGB', (960, 540), color=(48, 80, 120)).save(source, format='JPEG', quality=82)
        original_size = source.stat().st_size
        try:
            outbound.OUTBOUND_MEDIA_CACHE_DIR = Path(td) / 'cache'
            outbound.audit = lambda event_type, **payload: events.append((event_type, payload))
            segment, meta = outbound.build_image_segment(str(source), source='test_existing_jpeg_passthrough')
        finally:
            outbound.OUTBOUND_MEDIA_CACHE_DIR = old_cache
            outbound.audit = old_audit

        rendered = _decode_base64_media(str(segment['data']['file']))
        assert rendered == source.read_bytes()
        assert len(rendered) == original_size
        assert meta['image_payload_type'] == 'file_uri'
        assert 'image_optimized' not in meta
        assert not any(name == 'outbound_local_image_jpeg_passthrough' for name, _payload in events)
        assert not any(name == 'outbound_local_image_optimized' for name, _payload in events)


def test_failed_private_media_send_does_not_poison_dedupe():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        image = Path(td) / 'cat.png'
        image.write_bytes(b'fake-png')
        first = FakeSnowluma(private_ok=False)
        second = FakeSnowluma(private_ok=True)
        try:
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound.get_snowluma_client = lambda: first
            result1 = outbound.send_private_reply('534612161', f'图来了\nMEDIA:{image}', source='test_failed_media_retry')
            outbound.get_snowluma_client = lambda: second
            result2 = outbound.send_private_reply('534612161', f'图来了\nMEDIA:{image}', source='test_failed_media_retry')
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        assert result1['success'] is False
        assert result2['success'] is True
        assert len(first.private_calls) == 1
        assert len(second.private_calls) == 1


def test_unknown_private_media_send_preserves_claim_and_suppresses_retry():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        image = Path(td) / 'cat.png'
        image.write_bytes(b'fake-png')
        first = UnknownStatusSnowluma()
        second = FakeSnowluma(private_ok=True)
        try:
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound.get_snowluma_client = lambda: first
            result1 = outbound.send_private_reply('534612161', f'图来了\nMEDIA:{image}', source='air_task:test', dedupe_ttl_seconds=3600)
            outbound.get_snowluma_client = lambda: second
            result2 = outbound.send_private_reply('534612161', f'图来了\nMEDIA:{image}', source='air_task:test', dedupe_ttl_seconds=3600)
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        assert result1['success'] is False
        assert result1['delivery_status'] == 'unknown'
        assert result1['delivery_status_unknown'] is True
        assert result2['success'] is True and result2['skipped'] is True
        assert len(first.private_calls) == 1
        assert len(second.private_calls) == 0


def test_snowluma_sendmsg_timeout_private_media_preserves_claim_and_suppresses_retry():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        image = Path(td) / 'cat.png'
        image.write_bytes(b'fake-png')
        first = SendMsgTimeoutSnowluma()
        second = FakeSnowluma(private_ok=True)
        try:
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound.get_snowluma_client = lambda: first
            result1 = outbound.send_private_reply('534612161', f'图来了\nMEDIA:{image}', source='air_task:test', dedupe_ttl_seconds=3600)
            outbound.get_snowluma_client = lambda: second
            result2 = outbound.send_private_reply('534612161', f'图来了\nMEDIA:{image}', source='air_task:test', dedupe_ttl_seconds=3600)
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        assert result1['success'] is True
        assert result1['delivery_status'] == 'unknown'
        assert result1['delivery_status_unknown'] is True
        assert result2['success'] is True and result2['skipped'] is True
        assert len(first.private_calls) == 1
        assert len(second.private_calls) == 0


def test_missing_private_media_path_still_delivers_caption_text():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        fake = FakeSnowluma(private_ok=True)
        missing = Path(td) / 'missing.png'
        try:
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound.get_snowluma_client = lambda: fake
            result = outbound.send_private_reply('534612161', f'图没了但字要到\nMEDIA:{missing}', source='test_missing_media_text_rescue')
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        assert result['success'] is True
        assert len(fake.private_calls) == 0
        assert fake.private_text_calls == [('534612161', '图没了但字要到')]


def test_private_duplicate_text_is_claimed_before_send_and_suppressed():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        fake = FakeSnowluma(private_ok=True)
        try:
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound.get_snowluma_client = lambda: fake
            first = outbound.send_private_text('534612161', '重复喵', source='air_task:test', dedupe_ttl_seconds=3600)
            second = outbound.send_private_text('534612161', '重复喵', source='air_task:test', dedupe_ttl_seconds=3600)
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        assert first['success'] is True
        assert second['success'] is True and second['skipped'] is True
        assert fake.private_text_calls == [('534612161', '重复喵')]


def test_duplicate_recall_uses_snowluma_delete_msg_api():
    class RecallFake(FakeSnowluma):
        def __init__(self):
            super().__init__()
            self.deleted = []

        def delete_msg(self, message_id):
            self.deleted.append(message_id)
            return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok'}}

    fake = RecallFake()
    old_client = outbound.get_snowluma_client
    try:
        outbound.get_snowluma_client = lambda: fake
        assert outbound._recall_duplicate_message('12345', source='air_task:test', target_id='534612161', is_group=False) is True
    finally:
        outbound.get_snowluma_client = old_client
    assert fake.deleted == ['12345']


def test_post_send_duplicate_detection_recalls_newer_message_id():
    class RecallFake(FakeSnowluma):
        def __init__(self):
            super().__init__()
            self.deleted = []

        def delete_msg(self, message_id):
            self.deleted.append(message_id)
            return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok'}}

    with tempfile.TemporaryDirectory() as td:
        fake = RecallFake()
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            key = outbound._dedupe_key('534612161', 'air_task:test', '撞车喵')
            outbound._save_json(outbound.OUTBOUND_DEDUPE_PATH, {key: {'ts': 9999999999, 'status': 'sent', 'message_id': '111'}})
            outbound._dedupe_mark_sent('534612161', 'air_task:test', '撞车喵', ttl_seconds=3600, message_id='222', is_group=False)
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
    assert fake.deleted == ['222']


def test_group_sticker_reply_claims_dedupe_before_send_completes():
    with tempfile.TemporaryDirectory() as td:
        fake = FakeSnowluma()
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            first = outbound.send_group_reply(
                '111840729',
                '早上好主人！什么任务喵～宝宝已经准备好啦，尽管吩咐！[sticker:alyx_bestfriend_osakaka_shy_attention]',
                source='air_task:test',
                dedupe_ttl_seconds=3600,
            )
            second = outbound.send_group_reply(
                '111840729',
                '早上好主人！什么任务喵～宝宝已经准备好啦，尽管吩咐！[sticker:alyx_bestfriend_osakaka_shy_attention]',
                source='air_task:test',
                dedupe_ttl_seconds=3600,
            )
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
    assert first['success'] is True
    assert second['success'] is True
    assert second['skipped'] is True
    assert len(fake.group_calls) == 1


def test_group_media_reply_releases_dedupe_claim_on_send_failure():
    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / 'reply.jpg'
        image.write_bytes(b'fake-jpg')
        fake = FakeSnowluma(group_ok=False)
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            first = outbound.send_group_reply(
                '111840729',
                f'MEDIA:{image}',
                source='air_task:test',
                dedupe_ttl_seconds=3600,
            )
            second = outbound.send_group_reply(
                '111840729',
                f'MEDIA:{image}',
                source='air_task:test',
                dedupe_ttl_seconds=3600,
            )
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
    assert first['success'] is False
    assert second['success'] is False
    assert len(fake.group_calls) == 2


def test_unknown_group_media_send_preserves_claim_and_suppresses_retry():
    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / 'reply.jpg'
        image.write_bytes(b'fake-jpg')
        first = UnknownStatusSnowluma()
        second = FakeSnowluma(group_ok=True)
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        try:
            outbound.get_snowluma_client = lambda: first
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            result1 = outbound.send_group_reply(
                '111840729',
                f'MEDIA:{image}',
                source='air_task:test',
                dedupe_ttl_seconds=3600,
            )
            outbound.get_snowluma_client = lambda: second
            result2 = outbound.send_group_reply(
                '111840729',
                f'MEDIA:{image}',
                source='air_task:test',
                dedupe_ttl_seconds=3600,
            )
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
    assert result1['success'] is False
    assert result1['delivery_status'] == 'unknown'
    assert result1['delivery_status_unknown'] is True
    assert result2['success'] is True and result2['skipped'] is True
    assert len(first.group_calls) == 1
    assert len(second.group_calls) == 0


def test_proved_absent_group_reply_releases_only_uncertain_dedupe_claim():
    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / 'preview.jpg'
        image.write_bytes(b'fake-jpg')
        message = f'preview\nMEDIA:{image}'
        source = 'ironblood_arsenal_launch_notice_preview'
        context = {'run_id': 'run-1', 'group_id': '1072756612'}
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        try:
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            dedupe_value = outbound._group_reply_dedupe_value(message, source, context)
            claimed, key = outbound._dedupe_claim_or_suppress('1072756612', source, dedupe_value, ttl_seconds=86400)
            assert claimed is True
            outbound._dedupe_mark_delivery_unknown('1072756612', source, dedupe_value, key, ttl_seconds=86400)
            resolved = outbound.resolve_group_reply_delivery_absent(
                '1072756612', message, source=source, context=context,
                dedupe_ttl_seconds=86400, evidence='verified history has no exact receipt',
            )
            reclaimed, _ = outbound._dedupe_claim_or_suppress('1072756612', source, dedupe_value, ttl_seconds=86400)
        finally:
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
    assert resolved['released'] is True and resolved['retry_allowed'] is True
    assert resolved['previous_status'] == 'delivery_unknown'
    assert reclaimed is True


def test_proved_absent_group_reply_never_releases_sent_dedupe_claim():
    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / 'preview.jpg'
        image.write_bytes(b'fake-jpg')
        message = f'preview\nMEDIA:{image}'
        source = 'ironblood_arsenal_launch_notice_preview'
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        try:
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            dedupe_value = outbound._group_reply_dedupe_value(message, source, {})
            outbound._dedupe_mark_sent('1072756612', source, dedupe_value, ttl_seconds=86400, message_id='sent-1', is_group=True)
            resolved = outbound.resolve_group_reply_delivery_absent(
                '1072756612', message, source=source, context={},
                dedupe_ttl_seconds=86400, evidence='verified history has no exact receipt',
            )
        finally:
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
    assert resolved['released'] is False
    assert resolved['retry_allowed'] is False
    assert resolved['previous_status'] == 'sent'


def test_windows_instance_media_path_resolves_through_configured_container_mount(monkeypatch, tmp_path):
    mounted_state = tmp_path / 'state'
    image = mounted_state / 'merit' / 'arsenal' / 'images' / 'preview.png'
    image.parent.mkdir(parents=True)
    image.write_bytes(b'preview')
    monkeypatch.setenv('ALYX_STATE_ROOT_HOST', r'D:\AIRInstances\alyx\state')
    monkeypatch.setenv('ALYX_STATE_ROOT', str(mounted_state))
    resolved = outbound._local_media_candidate_path(
        r'D:\AIRInstances\alyx\state\merit\arsenal\images\preview.png'
    )
    assert resolved == image.resolve()
    assert resolved.read_bytes() == b'preview'


def test_direct_group_segments_sendmsg_timeout_reports_unknown_success():
    first = SendMsgTimeoutSnowluma()
    old_client = outbound.get_snowluma_client
    try:
        outbound.get_snowluma_client = lambda: first
        result = outbound.send_group_segments(
            '111840729',
            [{'type': 'image', 'data': {'file': 'base64://ZmFrZS1qcGc='}}],
            source='deer_checkin',
        )
    finally:
        outbound.get_snowluma_client = old_client
    assert result['success'] is True
    assert result['delivery_status'] == 'unknown'
    assert result['delivery_status_unknown'] is True
    assert result['delivery_status_reason'] == 'snowluma_sendmsg_timeout_false_negative'
    assert result['retcode'] == 200
    assert result['status'] == 'failed'
    assert len(first.group_calls) == 1


def test_direct_group_segments_send_reply_timeout_reports_unknown_failure():
    first = SendReplyTimeoutSnowluma()
    old_client = outbound.get_snowluma_client
    try:
        outbound.get_snowluma_client = lambda: first
        result = outbound.send_group_segments(
            '1072756612',
            [{'type': 'image', 'data': {'file': 'base64://ZmFrZS1qcGc='}}],
            source='ironblood_arsenal_launch_notice_preview',
        )
    finally:
        outbound.get_snowluma_client = old_client
    assert result['success'] is False
    assert result['delivery_status'] == 'unknown'
    assert result['delivery_status_unknown'] is True
    assert result['retcode'] == 100
    assert result['status'] == 'failed'
    assert len(first.group_calls) == 1


def test_group_sendmsg_timeout_preserves_claim_and_suppresses_retry():
    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / 'reply.jpg'
        image.write_bytes(b'fake-jpg')
        first = SendMsgTimeoutSnowluma()
        second = FakeSnowluma(group_ok=True)
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        try:
            outbound.get_snowluma_client = lambda: first
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            result1 = outbound.send_group_reply(
                '111840729',
                f'MEDIA:{image}',
                source='air_task:test',
                dedupe_ttl_seconds=3600,
            )
            outbound.get_snowluma_client = lambda: second
            result2 = outbound.send_group_reply(
                '111840729',
                f'MEDIA:{image}',
                source='air_task:test',
                dedupe_ttl_seconds=3600,
            )
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
    assert result1['success'] is True
    assert result1['delivery_status'] == 'unknown'
    assert result1['delivery_status_unknown'] is True
    assert result2['success'] is True and result2['skipped'] is True
    assert len(first.group_calls) == 1
    assert len(second.group_calls) == 0


def test_group_reply_suppress_quote_keeps_target_at_without_reply_segment():
    fake = FakeSnowluma()
    old_client = outbound.get_snowluma_client
    try:
        outbound.get_snowluma_client = lambda: fake
        result = outbound.send_group_reply(
            '111840729',
            '【牛牛锻炼】 @343282863 锻炼完成',
            source='router_reply',
            context={'inbound_message_id': '1365972718', 'suppress_quote': True},
        )
    finally:
        outbound.get_snowluma_client = old_client
    assert result['success'] is True
    assert len(fake.group_calls) == 1
    segments = fake.group_calls[0][1]
    assert not any(seg.get('type') == 'reply' for seg in segments), segments
    assert any(seg.get('type') == 'at' and (seg.get('data') or {}).get('qq') == '343282863' for seg in segments), segments


def test_group_plain_qqma_reply_at_digits_becomes_at_segment():
    fake = FakeSnowluma()
    old_client = outbound.get_snowluma_client
    try:
        outbound.get_snowluma_client = lambda: fake
        result = outbound.send_group_reply(
            '111840729',
            '收到 @3234387608 喵',
            source='air_task:test',
            context={'qqma_reply': True, 'speaker_user_id': '3234387608'},
            mention_user_ids=[],
            mention_sender=False,
        )
    finally:
        outbound.get_snowluma_client = old_client
    assert result['success'] is True
    assert len(fake.group_calls) == 1
    segments = fake.group_calls[0][1]
    assert any(seg.get('type') == 'at' and (seg.get('data') or {}).get('qq') == '3234387608' for seg in segments), segments
    text = ''.join(seg.get('data', {}).get('text', '') for seg in segments if seg.get('type') == 'text')
    assert '@3234387608' not in text
    assert '收到 ' in text
    assert ' 喵' in text

def test_air_tasks_partition_same_text_and_retry_is_idempotent():
    with tempfile.TemporaryDirectory() as td:
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        class OutputAwareFake(FakeSnowluma):
            def __init__(self):
                super().__init__()
                self.group_text_calls = []

            def perform_action(self, action, *, target_id, message=None, **_kwargs):
                if action == 'send_private_text':
                    return self.send_private_msg(target_id, message)
                if action == 'send_group_text':
                    return self.send_group_msg(target_id, message)
                raise AssertionError(f'unexpected action: {action}')

            def send_private_msg(self, user_id, message, **_kwargs):
                return super().send_private_msg(user_id, message)

            def send_group_msg(self, group_id, message, **_kwargs):
                self.group_text_calls.append((group_id, message))
                return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok'}}

        fake = OutputAwareFake()
        old_transport = outbound._outbound_message_transport
        try:
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound._outbound_message_transport = lambda *_args, **_kwargs: ('snowluma', fake)
            first = outbound.send_private_text(
                '534612161', '收到，测试消息正常。',
                source='air_task:output-1', dedupe_ttl_seconds=3600,
            )
            second_output = outbound.send_private_text(
                '534612161', '收到，测试消息正常。',
                source='air_task:output-2', dedupe_ttl_seconds=3600,
            )
            retry = outbound.send_private_text(
                '534612161', '收到，测试消息正常。',
                source='air_task:output-2', dedupe_ttl_seconds=3600,
            )
            group_first = outbound.send_group_text(
                '1072756612', '收到，测试消息正常。',
                source='air_task:group-output-1', dedupe_ttl_seconds=3600,
            )
            group_second = outbound.send_group_text(
                '1072756612', '收到，测试消息正常。',
                source='air_task:group-output-2', dedupe_ttl_seconds=3600,
            )
            group_retry = outbound.send_group_text(
                '1072756612', '收到，测试消息正常。',
                source='air_task:group-output-2', dedupe_ttl_seconds=3600,
            )
        finally:
            outbound._outbound_message_transport = old_transport
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
    assert first['success'] is True
    assert second_output['success'] is True
    assert retry['success'] is True
    assert retry['skipped'] is True and retry['reason'] == 'duplicate_suppressed'
    assert group_first['success'] is True
    assert group_second['success'] is True
    assert group_retry['success'] is True
    assert group_retry['skipped'] is True and group_retry['reason'] == 'duplicate_suppressed'
    assert fake.private_text_calls == [
        ('534612161', '收到，测试消息正常。'),
        ('534612161', '收到，测试消息正常。'),
    ]
    assert fake.group_text_calls == [
        ('1072756612', '收到，测试消息正常。'),
        ('1072756612', '收到，测试消息正常。'),
    ]


if __name__ == '__main__':
    test_group_media_directives_are_sent_as_image_segments()
    test_group_media_directive_caption_at_digits_becomes_at_segment()
    test_group_audio_reply_suppresses_incompatible_quote_segment()
    test_group_inline_media_after_plain_mention_is_sent_as_image_segment()
    test_inline_media_wording_is_sent_as_plain_text()
    test_group_media_directives_keep_caption_when_sender_name_matches_context()
    test_private_media_directives_are_sent_as_image_segments()
    test_local_images_are_sent_as_original_file_without_jpeg_conversion()
    test_local_image_original_file_uses_base64_media_payload()
    test_private_file_upload_uses_base64_payload_resource()
    test_private_forward_text_sends_chunked_nodes()
    test_private_media_directives_use_original_local_file_payload()
    test_group_and_private_media_use_same_original_segment_path()
    test_private_file_upload_eventchecker_reports_unknown_success()
    test_failed_private_media_send_does_not_poison_dedupe()
    test_unknown_private_media_send_preserves_claim_and_suppresses_retry()
    test_snowluma_sendmsg_timeout_private_media_preserves_claim_and_suppresses_retry()
    test_missing_private_media_path_still_delivers_caption_text()
    test_private_duplicate_text_is_claimed_before_send_and_suppressed()
    test_duplicate_recall_uses_snowluma_delete_msg_api()
    test_post_send_duplicate_detection_recalls_newer_message_id()
    test_group_sticker_reply_claims_dedupe_before_send_completes()
    test_group_media_reply_releases_dedupe_claim_on_send_failure()
    test_unknown_group_media_send_preserves_claim_and_suppresses_retry()
    test_direct_group_segments_sendmsg_timeout_reports_unknown_success()
    test_direct_group_segments_send_reply_timeout_reports_unknown_failure()
    test_group_sendmsg_timeout_preserves_claim_and_suppresses_retry()
    test_group_reply_suppress_quote_keeps_target_at_without_reply_segment()
    test_group_plain_qqma_reply_at_digits_becomes_at_segment()
    test_qqma_same_text_different_outputs_deliver_and_retry_suppresses()
    print('OK: outbound MEDIA directives verified')
