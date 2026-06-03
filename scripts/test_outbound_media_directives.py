from pathlib import Path
import tempfile

from qq_agent_service.app import outbound_service as outbound


class FakeNapcat:
    def __init__(self, *, private_ok=True, group_ok=True):
        self.group_calls = []
        self.private_calls = []
        self.private_forward_calls = []
        self.private_text_calls = []
        self.private_ok = private_ok
        self.group_ok = group_ok

    def send_group_segments(self, group_id, segments):
        self.group_calls.append((group_id, segments))
        return {'ok': self.group_ok, 'status_code': 200, 'body': {'retcode': 0 if self.group_ok else 200, 'status': 'ok' if self.group_ok else 'failed'}}

    def send_group_msg(self, group_id, message):
        raise AssertionError('MEDIA replies must not be sent as plain group text')

    def send_private_segments(self, user_id, segments):
        self.private_calls.append((user_id, segments))
        return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok'}}

    def send_private_msg(self, user_id, message):
        self.private_text_calls.append((user_id, message))
        return {'ok': self.private_ok, 'status_code': 200, 'body': {'retcode': 0 if self.private_ok else 200, 'status': 'ok' if self.private_ok else 'failed'}}

    def upload_private_file(self, user_id, file_path, name):
        self.private_calls.append((user_id, file_path, name))
        return {'ok': self.private_ok, 'status_code': 200, 'body': {'retcode': 0 if self.private_ok else 200, 'status': 'ok' if self.private_ok else 'failed'}}

    def send_private_forward_msg(self, user_id, messages):
        self.private_forward_calls.append((user_id, messages))
        return {'ok': self.private_ok, 'status_code': 200, 'body': {'retcode': 0 if self.private_ok else 200, 'status': 'ok' if self.private_ok else 'failed', 'data': {'message_id': 123}}}


def test_private_file_upload_uses_napcat_base64_resource():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_napcat_client
        fake = FakeNapcat()
        doc = Path(td) / '铁血信条_二_委员会决策.md'
        doc.write_text('content', encoding='utf-8')
        try:
            outbound.get_napcat_client = lambda: fake
            result = outbound.send_private_file('534612161', doc, name=doc.name, source='test_private_file_upload')
        finally:
            outbound.get_napcat_client = old_client
        assert result['success'] is True
        assert len(fake.private_calls) == 1
        uid, file_ref, name = fake.private_calls[0]
        assert uid == '534612161'
        assert name == doc.name
        assert str(file_ref).startswith('base64://')
        assert str(doc.resolve()) not in str(file_ref)


def test_private_forward_text_sends_chunked_nodes():
    old_client = outbound.get_napcat_client
    fake = FakeNapcat()
    try:
        outbound.get_napcat_client = lambda: fake
        result = outbound.send_private_forward_text(
            '534612161',
            '铁血信条 总览',
            '第一段\n' + ('很长的正文' * 500),
            source='test_private_forward_text',
        )
    finally:
        outbound.get_napcat_client = old_client
    assert result['success'] is True
    assert len(fake.private_forward_calls) == 1
    uid, nodes = fake.private_forward_calls[0]
    assert uid == '534612161'
    assert len(nodes) >= 2
    assert all(node['type'] == 'node' for node in nodes)
    assert '【铁血信条 总览】' in nodes[0]['data']['content']
    assert '(1/' in nodes[0]['data']['content']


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
        assert text == ''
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


def test_group_media_caption_is_dropped_for_pure_image_format():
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
        assert text == ''
        assert len([seg for seg in segments if seg.get('type') == 'image']) == 1


def test_group_media_caption_can_be_kept_by_explicit_skill_opt_in():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_napcat_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        fake = FakeNapcat()
        image = Path(td) / 'avatar.jpg'
        image.write_bytes(b'fake-jpg')
        try:
            outbound.get_napcat_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            result = outbound.send_group_reply(
                '123456',
                f'注入成功\nMEDIA:{image}',
                source='test_media_caption_opt_in',
                context={'display_name': 'Leon', 'allow_group_media_caption': True},
            )
        finally:
            outbound.get_napcat_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        assert result['success'] is True
        _gid, segments = fake.group_calls[0]
        text = ''.join(seg.get('data', {}).get('text', '') for seg in segments if seg.get('type') == 'text')
        assert text == '注入成功'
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
    test_group_media_caption_is_dropped_for_pure_image_format()
    test_private_media_directives_are_sent_as_image_segments()
    test_private_file_upload_uses_napcat_base64_resource()
    test_private_forward_text_sends_chunked_nodes()
    print('OK: outbound MEDIA directives verified')


def test_private_duplicate_text_is_claimed_before_send_and_suppressed():
    with tempfile.TemporaryDirectory() as td:
        old_client = outbound.get_napcat_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        fake = FakeNapcat(private_ok=True)
        try:
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound.get_napcat_client = lambda: fake
            first = outbound.send_private_text('534612161', '重复喵', source='qqma_session_mirror', dedupe_ttl_seconds=3600)
            second = outbound.send_private_text('534612161', '重复喵', source='qqma_session_mirror', dedupe_ttl_seconds=3600)
        finally:
            outbound.get_napcat_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
        assert first['success'] is True
        assert second['success'] is True and second['skipped'] is True
        assert fake.private_text_calls == [('534612161', '重复喵')]

def test_duplicate_recall_uses_napcat_delete_msg_api():
    class RecallFake(FakeNapcat):
        def __init__(self):
            super().__init__()
            self.deleted = []
        def delete_msg(self, message_id):
            self.deleted.append(message_id)
            return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok'}}
    fake = RecallFake()
    old_client = outbound.get_napcat_client
    try:
        outbound.get_napcat_client = lambda: fake
        assert outbound._recall_duplicate_message('12345', source='qqma_session_mirror', target_id='534612161', is_group=False) is True
    finally:
        outbound.get_napcat_client = old_client
    assert fake.deleted == ['12345']

def test_post_send_duplicate_detection_recalls_newer_message_id():
    class RecallFake(FakeNapcat):
        def __init__(self):
            super().__init__()
            self.deleted = []
        def delete_msg(self, message_id):
            self.deleted.append(message_id)
            return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok'}}
    with tempfile.TemporaryDirectory() as td:
        fake = RecallFake()
        old_client = outbound.get_napcat_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        try:
            outbound.get_napcat_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            key = outbound._dedupe_key('534612161', 'qqma_session_mirror', '撞车喵')
            outbound._save_json(outbound.OUTBOUND_DEDUPE_PATH, {key: {'ts': 9999999999, 'status': 'sent', 'message_id': '111'}})
            outbound._dedupe_mark_sent('534612161', 'qqma_session_mirror', '撞车喵', ttl_seconds=3600, message_id='222', is_group=False)
        finally:
            outbound.get_napcat_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
    assert fake.deleted == ['222']
