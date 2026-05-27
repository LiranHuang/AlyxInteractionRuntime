from pathlib import Path
import tempfile

from qq_agent_service.app import outbound_service as outbound


class FakeNapcat:
    def __init__(self):
        self.group_calls = []
        self.private_calls = []

    def send_group_segments(self, group_id, segments):
        self.group_calls.append((group_id, segments))
        return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok'}}

    def send_group_msg(self, group_id, message):
        raise AssertionError('MEDIA replies must not be sent as plain group text')

    def send_private_segments(self, user_id, segments):
        self.private_calls.append((user_id, segments))
        return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok'}}

    def send_private_msg(self, user_id, message):
        raise AssertionError('MEDIA replies must not be sent as plain private text')


def test_group_media_directives_are_sent_as_image_segments():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_napcat_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        fake = FakeNapcat()
        image = Path(td) / 'cat.jpg'
        image.write_bytes(b'fake-jpg')
        try:
            outbound.get_napcat_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            result = outbound.send_group_reply(
                '123456',
                f'这些猫猫给主人看看喵\nMEDIA:{image}\n1. 好奇小猫',
                source='test_media_directive',
                context={'display_name': 'Leon'},
                mention_user_ids=['534612161'],
            )
        finally:
            outbound.get_napcat_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        assert result['success'] is True
        assert len(fake.group_calls) == 1
        _gid, segments = fake.group_calls[0]
        assert not any(seg.get('type') == 'at' for seg in segments)
        text = ''.join(seg.get('data', {}).get('text', '') for seg in segments if seg.get('type') == 'text')
        assert 'MEDIA:' not in text
        assert '这些猫猫' in text
        images = [seg for seg in segments if seg.get('type') == 'image']
        assert len(images) == 1
        assert str(images[0]['data']['file']).startswith('base64://')


def test_group_inline_media_after_plain_mention_is_sent_as_image_segment():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_napcat_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        fake = FakeNapcat()
        image = Path(td) / 'asset.jpg'
        image.write_bytes(b'fake-jpg')
        try:
            outbound.get_napcat_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            result = outbound.send_group_reply(
                '123456',
                f'@M团 LeonYellow MEDIA:{image}',
                source='test_inline_media_after_segment_prefix',
                context={'display_name': 'M团 LeonYellow'},
                mention_user_ids=['534612161'],
                mention_sender=True,
            )
        finally:
            outbound.get_napcat_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        assert result['success'] is True
        assert len(fake.group_calls) == 1
        _gid, segments = fake.group_calls[0]
        assert not any(seg.get('type') == 'at' for seg in segments)
        text = ''.join(seg.get('data', {}).get('text', '') for seg in segments if seg.get('type') == 'text')
        assert 'MEDIA:' not in text
        assert text == ''
        images = [seg for seg in segments if seg.get('type') == 'image']
        assert len(images) == 1
        assert str(images[0]['data']['file']).startswith('base64://')


def test_group_media_caption_does_not_prepend_mention_segments():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_napcat_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        fake = FakeNapcat()
        image = Path(td) / 'caption.jpg'
        image.write_bytes(b'fake-jpg')
        try:
            outbound.get_napcat_client = lambda: fake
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
            outbound.get_napcat_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        assert result['success'] is True
        _gid, segments = fake.group_calls[0]
        assert not any(seg.get('type') == 'at' for seg in segments)
        text = ''.join(seg.get('data', {}).get('text', '') for seg in segments if seg.get('type') == 'text')
        assert text == '图来了'
        assert len([seg for seg in segments if seg.get('type') == 'image']) == 1


def test_private_media_directives_are_sent_as_image_segments():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_napcat_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        fake = FakeNapcat()
        image = Path(td) / 'cat.png'
        image.write_bytes(b'fake-png')
        try:
            outbound.get_napcat_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            result = outbound.send_private_reply('534612161', f'图来了\nMEDIA:"{image}"', source='test_media_directive_private')
        finally:
            outbound.get_napcat_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        assert result['success'] is True
        assert len(fake.private_calls) == 1
        _uid, segments = fake.private_calls[0]
        text = ''.join(seg.get('data', {}).get('text', '') for seg in segments if seg.get('type') == 'text')
        assert text == '图来了'
        images = [seg for seg in segments if seg.get('type') == 'image']
        assert len(images) == 1
        assert str(images[0]['data']['file']).startswith('base64://')


if __name__ == '__main__':
    test_group_media_directives_are_sent_as_image_segments()
    test_group_inline_media_after_plain_mention_is_sent_as_image_segment()
    test_group_media_caption_does_not_prepend_mention_segments()
    test_private_media_directives_are_sent_as_image_segments()
    print('OK: outbound MEDIA directives verified')
