from pathlib import Path
import tempfile

from alyx_interaction_runtime.app import outbound_service as outbound


class FakeSnowluma:
    def __init__(self):
        self.private_msgs = []
        self.private_segments = []

    def send_private_msg(self, user_id, message, **_kwargs):
        self.private_msgs.append((user_id, message))
        return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok', 'data': {'message_id': '9001'}}}

    def send_private_segments(self, user_id, segments, **_kwargs):
        self.private_segments.append((user_id, segments))
        return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok', 'data': {'message_id': '9002'}}}


def _with_fake(fn):
    with tempfile.TemporaryDirectory() as td:
        fake = FakeSnowluma()
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        old_append_turn = outbound.append_turn
        old_record_user_recent_context = outbound.record_user_recent_context
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            fn(fake)
        finally:
            outbound.get_snowluma_client = old_client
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
                    'instruction_interaction': True,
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


def test_non_friend_private_text_falls_back_to_group_temporary_session() -> None:
    conversation_calls = []
    recent_calls = []

    class TemporaryFakeSnowluma(FakeSnowluma):
        def __init__(self):
            super().__init__()
            self.api_calls = []

        def send_private_msg(self, user_id, message, **_kwargs):
            self.private_msgs.append((user_id, message))
            return {
                'ok': False,
                'status_code': 200,
                'body': {
                    'retcode': 100,
                    'status': 'failed',
                    'wording': 'send private message rejected: result=16 err=发送失败，请先添加对方为好友',
                },
            }

        def call_api(self, action, payload, timeout=10, **_kwargs):
            self.api_calls.append((action, payload, timeout))
            if action == 'get_group_list':
                return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'data': [{'group_id': 111840729}]}}
            if action == 'get_group_member_info':
                return {
                    'ok': True,
                    'status_code': 200,
                    'body': {'retcode': 0, 'data': {'group_id': 111840729, 'user_id': 768571962, 'nickname': 'Road', 'card': '总部 t50zgo', 'join_time': 1784540252}},
                }
            if action == 'send_private_msg':
                return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok', 'data': {'message_id': 'tmp-9003'}}}
            raise AssertionError(action)

    def run(_fake):
        fake = TemporaryFakeSnowluma()
        outbound.get_snowluma_client = lambda: fake
        outbound.append_turn = lambda *args, **kwargs: conversation_calls.append(args)
        outbound.record_user_recent_context = lambda *args, **kwargs: recent_calls.append((args, kwargs))

        result = outbound.send_private_reply('768571962', '军火库菜单', source='router_reply')

        assert result['success'] is True
        assert result['delivery_route'] == 'temporary_private'
        assert ('send_private_msg', {'user_id': 768571962, 'group_id': 111840729, 'message': '军火库菜单'}, 20) in fake.api_calls

    _with_fake(run)

    assert conversation_calls == [('768571962', '', 'assistant', '军火库菜单')]
    assert recent_calls[0][1]['message_id'] == 'tmp-9003'


def test_verify_identify_fail_private_text_falls_back_to_group_temporary_session() -> None:
    class TemporaryFakeSnowluma(FakeSnowluma):
        def __init__(self):
            super().__init__()
            self.api_calls = []

        def send_private_msg(self, user_id, message, **_kwargs):
            self.private_msgs.append((user_id, message))
            return {
                'ok': False,
                'status_code': 200,
                'body': {
                    'retcode': 100,
                    'status': 'failed',
                    'wording': 'verify identify fail',
                },
            }

        def call_api(self, action, payload, timeout=10, **_kwargs):
            self.api_calls.append((action, payload, timeout))
            if action == 'get_group_list':
                return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'data': [{'group_id': 111840729}]}}
            if action == 'get_group_member_info':
                return {
                    'ok': True,
                    'status_code': 200,
                    'body': {'retcode': 0, 'data': {'group_id': 111840729, 'user_id': 670572603, 'nickname': 'Buyer', 'join_time': 1784540252}},
                }
            if action == 'send_private_msg':
                return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok', 'data': {'message_id': 'tmp-9004'}}}
            raise AssertionError(action)

    def run(_fake):
        fake = TemporaryFakeSnowluma()
        outbound.get_snowluma_client = lambda: fake

        result = outbound.send_private_reply('670572603', '进阶战令确认页', source='router_reply')

        assert result['success'] is True
        assert result['delivery_route'] == 'temporary_private'
        assert ('send_private_msg', {'user_id': 670572603, 'group_id': 111840729, 'message': '进阶战令确认页'}, 20) in fake.api_calls

    _with_fake(run)


def test_temporary_private_candidates_prefer_official_groups_before_group_list() -> None:
    class CandidateFakeSnowluma:
        def call_api(self, action, payload, timeout=10, **_kwargs):
            assert action == 'get_group_list'
            return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'data': [{'group_id': 894271601}, {'group_id': 111840729}]}}

    candidates = outbound._temporary_private_group_candidates(CandidateFakeSnowluma(), '768571962', {})

    assert candidates[:3] == ['111840729', '469117293', '894271601']


def test_temporary_private_media_timeout_does_not_retry_another_group() -> None:
    class TimeoutFakeSnowluma:
        def __init__(self):
            self.api_calls = []

        def call_api(self, action, payload, timeout=10, **_kwargs):
            self.api_calls.append((action, payload, timeout))
            if action == 'get_group_member_info':
                return {
                    'ok': True,
                    'status_code': 200,
                    'body': {
                        'retcode': 0,
                        'data': {
                            'group_id': payload['group_id'],
                            'user_id': payload['user_id'],
                            'nickname': 'Buyer',
                            'join_time': 1784540252,
                        },
                    },
                }
            if action == 'send_private_msg':
                return {
                    'ok': False,
                    'status_code': 0,
                    'body': {'error': 'timed out'},
                    'error': 'timed out',
                    'duration_ms': 60000,
                }
            raise AssertionError(action)

    fake = TimeoutFakeSnowluma()
    old_candidates = outbound._temporary_private_group_candidates
    try:
        outbound._temporary_private_group_candidates = lambda *_args, **_kwargs: ['111840729', '469117293']
        result = outbound._send_temporary_private_message(
            fake,
            '2728549930',
            [
                {'type': 'text', 'data': {'text': '王牌小队确认页'}},
                {'type': 'image', 'data': {'file': 'file:///tmp/ace-team.png'}},
            ],
            {},
        )
    finally:
        outbound._temporary_private_group_candidates = old_candidates

    assert result['ok'] is False
    sends = [call for call in fake.api_calls if call[0] == 'send_private_msg']
    assert len(sends) == 1
    assert sends[0][1]['group_id'] == 111840729
    assert sends[0][2] == 60


def test_non_friend_private_no_temporary_group_releases_dedupe_claim() -> None:
    class NoTemporaryFakeSnowluma(FakeSnowluma):
        def send_private_msg(self, user_id, message, **_kwargs):
            self.private_msgs.append((user_id, message))
            return {
                'ok': False,
                'status_code': 200,
                'body': {
                    'retcode': 100,
                    'status': 'failed',
                    'wording': 'send private message rejected: result=16 err=发送失败，请先添加对方为好友',
                },
            }

        def call_api(self, action, payload, timeout=10, **_kwargs):
            if action == 'get_group_list':
                return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'data': []}}
            if action == 'get_group_member_info':
                return {'ok': False, 'status_code': 200, 'body': {'retcode': 100, 'data': None}}
            raise AssertionError(action)

    def run(fake):
        result1 = outbound.send_private_reply('768571962', '军火库菜单', source='router_reply')
        result2 = outbound.send_private_reply('768571962', '军火库菜单', source='router_reply')

        assert result1['success'] is False
        assert result2['success'] is False
        assert len(fake.private_msgs) == 2

    with tempfile.TemporaryDirectory() as td:
        fake = NoTemporaryFakeSnowluma()
        old_client = outbound.get_snowluma_client
        old_dedupe = outbound.OUTBOUND_DEDUPE_PATH
        try:
            outbound.get_snowluma_client = lambda: fake
            outbound.OUTBOUND_DEDUPE_PATH = Path(td) / 'dedupe.json'
            run(fake)
        finally:
            outbound.get_snowluma_client = old_client
            outbound.OUTBOUND_DEDUPE_PATH = old_dedupe
