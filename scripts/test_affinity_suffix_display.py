from pathlib import Path
import tempfile

from qq_agent_service.app import outbound_service as outbound


class FakeNapcat:
    def __init__(self):
        self.group_msgs = []
        self.group_segments = []
        self.private_msgs = []
        self.private_segments = []

    def send_group_msg(self, group_id, message):
        self.group_msgs.append((group_id, message))
        return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok'}}

    def send_group_segments(self, group_id, segments):
        self.group_segments.append((group_id, segments))
        return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok'}}

    def send_private_msg(self, user_id, message):
        self.private_msgs.append((user_id, message))
        return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok'}}

    def send_private_segments(self, user_id, segments):
        self.private_segments.append((user_id, segments))
        return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok'}}


def _with_fake(fn):
    with tempfile.TemporaryDirectory() as td:
        fake = FakeNapcat()
        old_client = outbound.get_napcat_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        old_load_profile = outbound.load_user_profile
        old_get_affinity = outbound.get_affinity_context
        try:
            outbound.get_napcat_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound.load_user_profile = lambda uid: {'user_id': str(uid), 'affinity': {'score': 64 if str(uid) == '1040395659' else 50}}
            outbound.get_affinity_context = lambda profile: {'score': int(((profile.get('affinity') or {}) if isinstance(profile, dict) else {}).get('score', 50) or 50), 'level': 'friendly'}
            fn(fake, Path(td))
        finally:
            outbound.get_napcat_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
            outbound.load_user_profile = old_load_profile
            outbound.get_affinity_context = old_get_affinity


def _segment_text(segments):
    return ''.join(seg.get('data', {}).get('text', '') for seg in segments if seg.get('type') == 'text')


def test_private_non_master_reply_gets_affinity_suffix():
    def run(fake, _td):
        res = outbound.send_private_reply('1040395659', '收到喵', source='test_affinity_private')
        assert res['success'] is True
        assert fake.private_msgs == [('1040395659', '收到喵\n(好感度:64)')]
    _with_fake(run)


def test_private_master_reply_does_not_get_affinity_suffix():
    def run(fake, _td):
        res = outbound.send_private_reply('534612161', '主人收到喵', source='test_affinity_master')
        assert res['success'] is True
        assert fake.private_msgs == [('534612161', '主人收到喵')]
    _with_fake(run)


def test_group_non_master_reply_gets_one_affinity_suffix():
    def run(fake, _td):
        res = outbound.send_group_reply(
            '1072756612',
            '已经处理啦（好感度：12）',
            source='test_affinity_group',
            context={'sender_user_id': '1040395659'},
        )
        assert res['success'] is True
        assert fake.group_msgs == [('1072756612', '已经处理啦\n(好感度:64)')]
    _with_fake(run)


def test_group_master_reply_does_not_get_affinity_suffix():
    def run(fake, _td):
        res = outbound.send_group_reply(
            '1072756612',
            '主人已经处理啦(好感度:50)',
            source='test_affinity_group_master',
            context={'sender_user_id': '534612161'},
        )
        assert res['success'] is True
        assert fake.group_msgs == [('1072756612', '主人已经处理啦')]
    _with_fake(run)


def test_media_reply_text_gets_affinity_before_image():
    def run(fake, td):
        image = td / 'cat.png'
        image.write_bytes(b'fake-png')
        res = outbound.send_group_reply(
            '1072756612',
            f'图来了\nMEDIA:{image}',
            source='test_affinity_media',
            context={'sender_user_id': '1040395659'},
        )
        assert res['success'] is True
        assert len(fake.group_segments) == 1
        text = _segment_text(fake.group_segments[0][1])
        assert text == '图来了\n(好感度:64)'
        assert any(seg.get('type') == 'image' for seg in fake.group_segments[0][1])
    _with_fake(run)


if __name__ == '__main__':
    test_private_non_master_reply_gets_affinity_suffix()
    test_private_master_reply_does_not_get_affinity_suffix()
    test_group_non_master_reply_gets_one_affinity_suffix()
    test_group_master_reply_does_not_get_affinity_suffix()
    test_media_reply_text_gets_affinity_before_image()
    print('OK: affinity suffix display verified')
