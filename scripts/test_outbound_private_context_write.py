from pathlib import Path
import tempfile
from unittest.mock import patch

from alyx_interaction_runtime.app import outbound_service as outbound


class FakeSnowluma:
    def __init__(self):
        self.private_msgs = []
        self.private_segments = []

    def perform_action(self, action, **kwargs):
        if action == 'send_private_text':
            return self.send_private_msg(kwargs['target_id'], kwargs['message'])
        if action == 'send_private_segments':
            return self.send_private_segments(kwargs['target_id'], kwargs['message'])
        if action == 'onebot_call':
            return self.call_api(kwargs['name'], kwargs['params'], timeout=kwargs['timeout'])
        raise AssertionError(action)

    def send_private_msg(self, user_id, message, **_kwargs):
        self.private_msgs.append((user_id, message))
        return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok', 'data': {'message_id': '9001'}}}

    def send_private_segments(self, user_id, segments, **_kwargs):
        self.private_segments.append((user_id, segments))
        return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'status': 'ok', 'data': {'message_id': '9002'}}}


def _with_fake(fn):
    with tempfile.TemporaryDirectory() as td:
        fake = FakeSnowluma()
        with patch.object(outbound, '_outbound_message_transport', lambda *_a, **_k: ('snowluma', fake)), \
             patch.object(outbound, 'OUTBOUND_DEDUPE_PATH', Path(td) / 'dedupe.json'), \
             patch.object(outbound, 'OUTBOUND_DEDUPE_LOCK_PATH', Path(td) / 'dedupe.lock'), \
             patch.object(outbound, 'private_message_access_decision', lambda: (True, '')), \
             patch.object(outbound, 'reply_has_sticker_tokens', lambda _text: False), \
             patch.object(outbound, 'append_turn', lambda *_a, **_k: None), \
             patch.object(outbound, 'emit_plugin_event', lambda *_a, **_k: None), \
             patch.object(outbound, 'audit', lambda *_a, **_k: None):
            fn(fake)


def test_private_instruction_delivery_success_failure_duplicate_and_sensitive(monkeypatch, tmp_path) -> None:
    calls, events, audits = [], [], []
    fake = FakeSnowluma()
    monkeypatch.setattr(outbound, '_outbound_message_transport', lambda *_a, **_k: ('qqbot', fake))
    monkeypatch.setattr(outbound, 'private_message_access_decision', lambda: (True, ''))
    monkeypatch.setattr(outbound, 'reply_has_sticker_tokens', lambda _text: False)
    monkeypatch.setattr(outbound, 'OUTBOUND_DEDUPE_PATH', tmp_path / 'dedupe.json')
    monkeypatch.setattr(outbound, 'OUTBOUND_DEDUPE_LOCK_PATH', tmp_path / 'dedupe.lock')
    from alyx_interaction_runtime.app import state as state_module

    receipts: dict[tuple[str, str, str], dict] = {}

    def fake_once(account_id, user_id, delivery_id, text, *, message_id=None, instruction_interaction=True):
        key = (account_id, user_id, delivery_id)
        if key in receipts:
            return {'recorded': False, 'duplicate': True}
        receipts[key] = {'text': text, 'message_id': message_id, 'instruction': instruction_interaction}
        calls.append(((user_id, '', 'assistant', text), {
            'instruction_interaction': instruction_interaction, 'account_id': account_id, 'message_id': message_id,
        }))
        return {'recorded': True, 'duplicate': False}

    monkeypatch.setattr(state_module, 'append_private_outbound_once', fake_once)
    monkeypatch.setattr(outbound, 'append_turn', lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(outbound, 'emit_plugin_event', lambda *a: events.append(a))
    monkeypatch.setattr(outbound, 'audit', lambda *a, **k: audits.append((a, k)))
    context = {'private_instruction_reply': True, 'private_instruction_account_id': 'test-account'}
    result = outbound.send_private_reply('111', '订单完成', source='router_reply', context=context)
    assert result['success'] is True
    outbound.send_private_reply('111', '订单完成', source='router_reply', context=context)
    assert calls == [(('111', '', 'assistant', '订单完成'), {'instruction_interaction': True, 'account_id': 'test-account', 'message_id': '9001'})]
    assert any(a and a[0] == 'private_instruction_outbound_recorded' for a, _ in audits)
    assert len(events) == 1 and events[0][0] == 'air.outbound_delivered.v1'
    outbound.send_private_reply('222', '普通回复', source='router_reply', context={})
    assert calls[-1] == (('222', '', 'assistant', '普通回复'), {})
    outbound.send_private_reply('111', '密码 secret', source='router_reply', context=context)
    assert len(calls) == 2 and len(events) == 2
    assert not any('密码 secret' in repr(item) for item in audits)
    fake.send_private_msg = lambda *_a, **_k: {'ok': False, 'status_code': 500, 'body': {}}
    outbound.send_private_reply('111', '失败回复', source='router_reply', context=context)
    assert len(calls) == 2 and len(events) == 2


def test_private_order_notice_writes_conversation_and_user_recent_context() -> None:
    conversation_calls = []
    recent_calls = []

    def run(fake):
        outbound.append_turn = lambda *args, **kwargs: conversation_calls.append(args)
        outbound.emit_plugin_event = lambda *args, **kwargs: recent_calls.append((args, kwargs))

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
        (('air.outbound_delivered.v1', {
            'user_id': '1844718750', 'group_id': '', 'scene': 'private',
            'text': '你的铁血军火库订单已完成：ARM2026071807100793EC 邮箱凭据已清除。',
            'message_id': '9001', 'source': 'ironblood_arsenal_user_notice',
        }), {})
    ]


def test_private_sensitive_outbound_is_not_written_to_context() -> None:
    conversation_calls = []
    recent_calls = []

    def run(_fake):
        outbound.append_turn = lambda *args, **kwargs: conversation_calls.append(args)
        outbound.emit_plugin_event = lambda *args, **kwargs: recent_calls.append((args, kwargs))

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
        outbound.emit_plugin_event = lambda *args, **kwargs: recent_calls.append((args, kwargs))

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
    assert recent_calls[0][0][1]['message_id'] == '9002'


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
        outbound._outbound_message_transport = lambda *_a, **_k: ('snowluma', fake)
        outbound.append_turn = lambda *args, **kwargs: conversation_calls.append(args)
        outbound.emit_plugin_event = lambda *args, **kwargs: recent_calls.append((args, kwargs))

        result = outbound.send_private_reply('768571962', '军火库菜单', source='router_reply')

        assert result['success'] is True
        assert result['delivery_route'] == 'temporary_private'
        assert ('send_private_msg', {'user_id': 768571962, 'group_id': 111840729, 'message': '军火库菜单'}, 20) in fake.api_calls

    _with_fake(run)

    assert conversation_calls == [('768571962', '', 'assistant', '军火库菜单')]
    assert recent_calls[0][0][1]['message_id'] == 'tmp-9003'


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
        outbound._outbound_message_transport = lambda *_a, **_k: ('snowluma', fake)

        result = outbound.send_private_reply('670572603', '进阶战令确认页', source='router_reply')

        assert result['success'] is True
        assert result['delivery_route'] == 'temporary_private'
        assert ('send_private_msg', {'user_id': 670572603, 'group_id': 111840729, 'message': '进阶战令确认页'}, 20) in fake.api_calls

    _with_fake(run)


def test_temporary_private_candidates_prefer_official_groups_before_group_list() -> None:
    class CandidateFakeSnowluma(FakeSnowluma):
        def call_api(self, action, payload, timeout=10, **_kwargs):
            assert action == 'get_group_list'
            return {'ok': True, 'status_code': 200, 'body': {'retcode': 0, 'data': [{'group_id': 894271601}, {'group_id': 111840729}]}}

    with patch('alyx_interaction_runtime.app.group_registry.get_official_groups', return_value=['111840729', '469117293']), \
         patch('alyx_interaction_runtime.app.group_registry.get_groups_for_feature', return_value=[]):
        candidates = outbound._temporary_private_group_candidates(CandidateFakeSnowluma(), '768571962', {})

    assert candidates[:3] == ['111840729', '469117293', '894271601']


def test_temporary_private_media_timeout_does_not_retry_another_group() -> None:
    class TimeoutFakeSnowluma(FakeSnowluma):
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

    def setup(_fake):
        fake = NoTemporaryFakeSnowluma()
        outbound._outbound_message_transport = lambda *_a, **_k: ('snowluma', fake)
        run(fake)

    _with_fake(setup)
