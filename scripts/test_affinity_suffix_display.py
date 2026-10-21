from pathlib import Path
import tempfile

from qq_agent_service.app import outbound_service as outbound


class FakeSnowluma:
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
        fake = FakeSnowluma()
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        old_load_profile = outbound.load_user_profile
        old_get_affinity = outbound.get_affinity_context
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            outbound.load_user_profile = lambda uid: {'user_id': str(uid), 'affinity': {'score': 64 if str(uid) == '1040395659' else 50}}

            def fake_affinity_context(profile):
                score = int(((profile.get('affinity') or {}) if isinstance(profile, dict) else {}).get('score', 50) or 50)
                return {'score': score, 'level': 'friendly', 'stage': '熟悉', 'status': {'visible_status': f'(好感度: {score} | 熟悉)'}}

            outbound.get_affinity_context = fake_affinity_context
            fn(fake, Path(td))
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
            outbound.load_user_profile = old_load_profile
            outbound.get_affinity_context = old_get_affinity


def _segment_text(segments):
    return ''.join(seg.get('data', {}).get('text', '') for seg in segments if seg.get('type') == 'text')


def _segment_ats(segments):
    return [seg.get('data', {}).get('qq') for seg in segments if seg.get('type') == 'at']


def test_private_qqma_reply_gets_canonical_affinity_suffix():
    def run(fake, _td):
        res = outbound.send_private_reply('1040395659', '收到喵', source='qqma_session_mirror', context={'qqma_reply': True})
        assert res['success'] is True
        assert fake.private_msgs == [('1040395659', '收到喵\n(好感度: 64 | 熟悉)')]
    _with_fake(run)


def test_private_qqa_reply_does_not_get_affinity_suffix():
    def run(fake, _td):
        res = outbound.send_private_reply('1040395659', '今天的 Alyx 对话次数用完了\n(好感度:64)', source='router_reply')
        assert res['success'] is True
        assert fake.private_msgs == [('1040395659', '今天的 Alyx 对话次数用完了')]
    _with_fake(run)


def test_private_master_qqma_reply_gets_canonical_affinity_suffix():
    def run(fake, _td):
        res = outbound.send_private_reply('534612161', '主人收到喵', source='qqma_session_mirror', context={'qqma_reply': True})
        assert res['success'] is True
        assert fake.private_msgs == [('534612161', '主人收到喵\n(好感度: 50 | 熟悉)')]
    _with_fake(run)


def test_group_qqma_reply_strips_affinity_suffix():
    def run(fake, _td):
        res = outbound.send_group_reply(
            '1072756612',
            '已经处理啦(好感度: 12 | 普通)',
            source='qqma_session_mirror',
            context={'sender_user_id': '1040395659', 'qqma_reply': True},
        )
        assert res['success'] is True
        assert fake.group_msgs == [('1072756612', '已经处理啦\n(好感度: 64 | 熟悉)')]
    _with_fake(run)


def test_group_reply_numeric_inline_at_becomes_snowluma_at_segment():
    def run(fake, _td):
        res = outbound.send_group_reply(
            '1072756612',
            '@1149413828 R团长 KousakaRe1na，有人找你喵。',
            source='test_numeric_inline_at',
            context={'sender_user_id': '534612161', 'qqma_reply': True},
        )
        assert res['success'] is True
        assert fake.group_msgs == []
        assert len(fake.group_segments) == 1
        segments = fake.group_segments[0][1]
        assert _segment_ats(segments) == ['1149413828']
        assert '@1149413828' not in _segment_text(segments)
        assert 'R团长 KousakaRe1na，有人找你喵。' in _segment_text(segments)
        assert '(好感度: 50 | 熟悉)' in _segment_text(segments)
    _with_fake(run)


def test_group_reply_numeric_at_after_punctuation_becomes_snowluma_at_segment():
    def run(fake, _td):
        text = '收到喵；@2493579363 也先别拿 Buldspider 做这种压力会话。'
        res = outbound.send_group_reply(
            '1072756612',
            text,
            source='test_numeric_at_after_punctuation',
            context={'sender_user_id': '534612161', 'qqma_reply': True},
        )
        assert res['success'] is True
        assert fake.group_msgs == []
        assert len(fake.group_segments) == 1
        segments = fake.group_segments[0][1]
        assert _segment_ats(segments) == ['2493579363']
        assert '@2493579363' not in _segment_text(segments)
        assert '收到喵；' in _segment_text(segments)
        assert '也先别拿 Buldspider 做这种压力会话。' in _segment_text(segments)
        assert '(好感度: 50 | 熟悉)' in _segment_text(segments)
    _with_fake(run)


def test_group_reply_embedded_word_at_digits_stays_plain_text():
    def run(fake, _td):
        res = outbound.send_group_reply(
            '1072756612',
            'debug email a@2493579363 不应转 at',
            source='test_embedded_word_at_digits',
            context={'sender_user_id': '534612161', 'qqma_reply': True},
        )
        assert res['success'] is True
        assert fake.group_segments == []
        assert fake.group_msgs == [('1072756612', 'debug email a@2493579363 不应转 at\n(好感度: 50 | 熟悉)')]
    _with_fake(run)


def test_group_reply_cq_at_stays_plain_text():
    def run(fake, _td):
        res = outbound.send_group_reply(
            '1072756612',
            '查到了，R团团长是 `R团长 KousakaRe1na`，QQ `1149413828`。\n[CQ:at,qq=1149413828] YK 找你喵。',
            source='test_cq_at_directive',
            context={'sender_user_id': '534612161', 'qqma_reply': True},
        )
        assert res['success'] is True
        assert fake.group_segments == []
        assert len(fake.group_msgs) == 1
        assert '[CQ:at,qq=1149413828]' in fake.group_msgs[0][1]
        assert '(好感度: 50 | 熟悉)' in fake.group_msgs[0][1]
    _with_fake(run)


def test_group_reply_plain_name_at_prefix_is_not_at_segment():
    def run(fake, _td):
        res = outbound.send_group_reply(
            '1072756612',
            '@R团 Kv2smasher R团长 KousakaRe1na，有人找你喵。',
            source='test_plain_name_at_not_segment',
            context={'sender_user_id': '534612161', 'qqma_reply': True},
        )
        assert res['success'] is True
        assert fake.group_segments == []
        assert fake.group_msgs == [('1072756612', 'Kv2smasher R团长 KousakaRe1na，有人找你喵。\n(好感度: 50 | 熟悉)')]
    _with_fake(run)


def test_group_qqa_reply_does_not_get_affinity_suffix():
    def run(fake, _td):
        res = outbound.send_group_reply(
            '1072756612',
            '今天的 Alyx 对话次数用完了\n(好感度:64)',
            source='router_reply',
            context={'sender_user_id': '1040395659'},
        )
        assert res['success'] is True
        assert fake.group_msgs == [('1072756612', '今天的 Alyx 对话次数用完了')]
    _with_fake(run)


def test_group_master_qqma_reply_gets_canonical_affinity_suffix():
    def run(fake, _td):
        res = outbound.send_group_reply(
            '1072756612',
            '主人已经处理啦(好感度: 50 | 普通)',
            source='qqma_session_mirror',
            context={'sender_user_id': '534612161', 'qqma_reply': True},
        )
        assert res['success'] is True
        assert fake.group_msgs == [('1072756612', '主人已经处理啦\n(好感度: 50 | 熟悉)')]
    _with_fake(run)


def test_group_qqma_interim_reply_suppresses_affinity_suffix():
    def run(fake, _td):
        res = outbound.send_group_reply(
            '1072756612',
            '我先查一下喵',
            source='qqma_session_mirror',
            context={'sender_user_id': '1040395659', 'qqma_reply': True, 'suppress_affinity_display': True},
        )
        assert res['success'] is True
        assert fake.group_msgs == [('1072756612', '我先查一下喵')]
    _with_fake(run)


def test_private_qqma_interim_reply_suppresses_affinity_suffix():
    def run(fake, _td):
        res = outbound.send_private_reply(
            '1040395659',
            '我先查一下喵',
            source='qqma_session_mirror',
            context={'qqma_reply': True, 'suppress_affinity_display': True},
        )
        assert res['success'] is True
        assert fake.private_msgs == [('1040395659', '我先查一下喵')]
    _with_fake(run)


def test_qqma_media_reply_appends_affinity_to_caption():
    def run(fake, td):
        image = td / 'cat.png'
        image.write_bytes(b'fake-png')
        res = outbound.send_group_reply(
            '1072756612',
            f'图来了\nMEDIA:{image}',
            source='qqma_session_mirror',
            context={'sender_user_id': '1040395659', 'qqma_reply': True},
        )
        assert res['success'] is True
        assert len(fake.group_segments) == 1
        text = _segment_text(fake.group_segments[0][1])
        assert text == '图来了\n(好感度: 64 | 熟悉)'
        assert any(seg.get('type') == 'image' for seg in fake.group_segments[0][1])
    _with_fake(run)



def test_router_qqma_direct_reply_gets_affinity_suffix():
    def run(fake, _td):
        res = outbound.send_group_reply(
            '1072756612',
            '直返回答',
            source='router_reply',
            context={'sender_user_id': '1040395659', 'qqma_reply': True},
        )
        assert res['success'] is True
        assert fake.group_msgs == [('1072756612', '直返回答\n(好感度: 64 | 熟悉)')]
    _with_fake(run)



def test_router_qqma_direct_reply_mentions_json_user_and_uses_target_affinity():
    def run(fake, _td):
        res = outbound.send_group_reply(
            '1072756612',
            '按收藏强度和稀有度算喵',
            source='router_reply',
            context={'sender_user_id': '111111', 'qqma_reply_user_id': '1040395659', 'qqma_reply': True},
            mention_user_ids=['1040395659'],
            mention_sender=False,
        )
        assert res['success'] is True
        assert len(fake.group_segments) == 1
        segments = fake.group_segments[0][1]
        assert segments[0] == {'type': 'at', 'data': {'qq': '1040395659'}}
        assert _segment_text(segments) == ' 按收藏强度和稀有度算喵\n(好感度: 64 | 熟悉)'
    _with_fake(run)

def test_group_reply_without_speaker_id_does_not_guess_default_affinity():
    def run(fake, _td):
        res = outbound.send_group_reply(
            '1072756612',
            '系统生成内容',
            source='qqma_session_mirror',
            context={'session_id': 'missing-turn', 'qqma_reply': True},
        )
        assert res['success'] is True
        assert fake.group_msgs == [('1072756612', '系统生成内容')]
    _with_fake(run)




def test_observed_group_reply_gets_affinity_suffix():
    def run(fake, _td):
        res = outbound.send_group_reply(
            '1072756612',
            '旁听答复',
            source='qqma_session_mirror',
            context={'sender_user_id': '1040395659', 'qqma_reply': True, 'task_type': 'observed_group_chat', 'lane': 'observed'},
        )
        assert res['success'] is True
        assert fake.group_msgs == [('1072756612', '旁听答复\n(好感度: 64 | 熟悉)')]
    _with_fake(run)


def test_system_group_text_strips_leaked_affinity_suffix():
    def run(fake, _td):
        res = outbound.send_group_text(
            '1072756612',
            '📋 HHC 第21周汇报\n后续操作：转发主群 + 结算功勋奖励\n(好感度: 50 | 普通)',
            source='weekly_report_generate_finished',
            context={'requested_by': '534612161'},
        )
        assert res['success'] is True
        assert fake.group_msgs == [('1072756612', '📋 HHC 第21周汇报\n后续操作：转发主群 + 结算功勋奖励')]
    _with_fake(run)


def test_system_private_text_strips_leaked_affinity_suffix():
    def run(fake, _td):
        res = outbound.send_private_text('534612161', '系统通知\n(好感度: 50 | 普通)', source='system_notice')
        assert res['success'] is True
        assert fake.private_msgs == [('534612161', '系统通知')]
    _with_fake(run)


if __name__ == '__main__':
    test_private_qqma_reply_gets_canonical_affinity_suffix()
    test_private_qqa_reply_does_not_get_affinity_suffix()
    test_private_master_qqma_reply_gets_canonical_affinity_suffix()
    test_group_qqma_reply_strips_affinity_suffix()
    test_group_reply_numeric_inline_at_becomes_snowluma_at_segment()
    test_group_reply_numeric_at_after_punctuation_becomes_snowluma_at_segment()
    test_group_reply_embedded_word_at_digits_stays_plain_text()
    test_group_reply_cq_at_stays_plain_text()
    test_group_reply_plain_name_at_prefix_is_not_at_segment()
    test_group_qqa_reply_does_not_get_affinity_suffix()
    test_group_master_qqma_reply_gets_canonical_affinity_suffix()
    test_group_qqma_interim_reply_suppresses_affinity_suffix()
    test_private_qqma_interim_reply_suppresses_affinity_suffix()
    test_qqma_media_reply_appends_affinity_to_caption()
    test_router_qqma_direct_reply_gets_affinity_suffix()
    test_router_qqma_direct_reply_mentions_json_user_and_uses_target_affinity()
    test_group_reply_without_speaker_id_does_not_guess_default_affinity()
    test_observed_group_reply_gets_affinity_suffix()
    test_system_group_text_strips_leaked_affinity_suffix()
    test_system_private_text_strips_leaked_affinity_suffix()
    print('OK: affinity suffix display verified')
