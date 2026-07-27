from pathlib import Path
import tempfile

from qq_agent_service.app import outbound_service as outbound


class FakeNapcat:
    def __init__(self):
        self.private_msgs = []
        self.private_segments = []

    def send_private_msg(self, user_id, message):
        self.private_msgs.append((user_id, message))
        return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok', 'data': {'message_id': '9001'}}}

    def send_private_segments(self, user_id, segments):
        self.private_segments.append((user_id, segments))
        return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok', 'data': {'message_id': '9002'}}}


def _with_fake(fn):
    with tempfile.TemporaryDirectory() as td:
        fake = FakeNapcat()
        old_client = outbound.get_napcat_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        old_append_turn = outbound.append_turn
        old_record_user_recent_context = outbound.record_user_recent_context
        try:
            outbound.get_napcat_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            fn(fake)
        finally:
            outbound.get_napcat_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
            outbound.append_turn = old_append_turn
            outbound.record_user_recent_context = old_record_user_recent_context


def test_private_order_notice_writes_conversation_and_user_recent_context() -> None:
    conversation_calls = []
    recent_calls = []

    def run(fake):
        outbound.append_turn = lambda *args, **kwargs: conversation_calls.append(args)
        outbound.record_user_recent_context = lambda *args, **kwargs: recent_calls.append((args, kwargs))

        result = outbound.send_private_reply(
            '1844718750',
            '你的铁血军火库订单已完成：ARM2026071807100793EC\n邮箱凭据已清除。',
            source='ironblood_arsenal_user_notice',
        )

        assert result['success'] is True
        assert fake.private_msgs == [('1844718750', '你的铁血军火库订单已完成：ARM2026071807100793EC\n邮箱凭据已清除。')]

    _with_fake(run)

    assert conversation_calls == [
        ('1844718750', '', 'assistant', '你的铁血军火库订单已完成：ARM2026071807100793EC 邮箱凭据已清除。')
    ]
    assert recent_calls == [
        (
            ('1844718750',),
            {
                'group_id': '',
                'scene': 'private',
                'role': 'assistant',
                'text': '你的铁血军火库订单已完成：ARM2026071807100793EC 邮箱凭据已清除。',
                'message_id': '9001',
            },
        )
    ]


def test_private_sensitive_outbound_is_not_written_to_context() -> None:
    conversation_calls = []
    recent_calls = []

    def run(_fake):
        outbound.append_turn = lambda *args, **kwargs: conversation_calls.append(args)
        outbound.record_user_recent_context = lambda *args, **kwargs: recent_calls.append((args, kwargs))

        result = outbound.send_private_reply('534612161', '登录密码：secret', source='ironblood_arsenal_master_notice')

        assert result['success'] is True

    _with_fake(run)

    assert conversation_calls == []
    assert recent_calls == []


def test_private_segments_write_text_to_context() -> None:
    conversation_calls = []
    recent_calls = []

    def run(_fake):
        outbound.append_turn = lambda *args, **kwargs: conversation_calls.append(args)
        outbound.record_user_recent_context = lambda *args, **kwargs: recent_calls.append((args, kwargs))

        result = outbound.send_private_segments(
            '1844718750',
            [{'type': 'text', 'data': {'text': '你的铁血军火库订单已确认收款：ARM2026071807100793EC'}}],
            source='private_sticker_reply_mixed',
        )

        assert result['success'] is True

    _with_fake(run)

    assert conversation_calls == [
        ('1844718750', '', 'assistant', '你的铁血军火库订单已确认收款：ARM2026071807100793EC')
    ]
    assert recent_calls[0][1]['message_id'] == '9002'
