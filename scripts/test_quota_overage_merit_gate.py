#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from qq_agent_service.app import asset_service, quota_overage, router


class Patch:
    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)

    def __exit__(self, *_):
        setattr(self.obj, self.name, self.old)


def _base_patches(model_calls: list[dict], *, charge_result: dict, quota: int = 0, used: int = 0):
    return [
        Patch(router, 'has_access', lambda user_id: True),
        Patch(router, 'check_rate_limit', lambda *a, **k: True),
        Patch(router, 'get_recent', lambda *a, **k: []),
        Patch(router, 'update_user_seen', lambda *a, **k: None),
        Patch(router, 'get_help_reply', lambda *a, **k: ('', '')),
        Patch(router, 'skill_route', lambda *a, **k: None),
        Patch(router, 'should_async', lambda *a, **k: (False, 'chat', 'group:g1', False)),
        Patch(router, 'try_acquire', lambda *a, **k: True),
        Patch(router, 'release', lambda *a, **k: None),
        Patch(router, 'build_manager_payload', lambda **kwargs: {'task_type': 'chat', 'content': kwargs.get('content', ''), 'current_user_message': kwargs.get('content', '')}),
        Patch(router, 'generate_model_reply', lambda payload, timeout_seconds=20: model_calls.append({'payload': payload, 'timeout_seconds': timeout_seconds}) or {'reply': 'QQMA回答'}),
        Patch(router, 'check_group_level_quota', lambda *a, **k: {'allowed': used < quota if quota >= 0 else True, 'enabled': True, 'group_id': 'g1', 'user_id': 'u1', 'quota': quota, 'used': used, 'remaining': max(0, quota - used), 'date': '2026-05-18'}),
        Patch(router, 'increment_group_level_usage', lambda *a, **k: {'ok': True}),
        Patch(router, 'charge_daily_qqma_access', lambda *a, **k: charge_result),
        Patch(router, 'get_daily_qqma_access_context', lambda *a, **k: {'date': '2026-05-18', 'wallet_available': 0, 'has_checkin_today': False, 'last_checkin_date': '2026-05-17', 'last_chat_charge_date': '2026-05-17'}),
        Patch(router.wotb_stats, '_looks_like_wotb_command', lambda *a, **k: False),
        Patch(router.wotb_stats, 'chat_gate_wotb_identity_check', lambda *a, **k: {'allowed': True}),
    ]


def _run_with(patches, fn):
    if not patches:
        return fn()
    with patches[0]:
        return _run_with(patches[1:], fn)


def test_paid_member_first_daily_chat_auto_charges_without_frontend_notice():
    calls: list[dict] = []
    access_context = {'wallet_available': 10, 'wallet_available_after': 9, 'has_checkin_today': True, 'charged_amount': 1}
    patches = _base_patches(calls, charge_result={'ok': True, 'amount': 1, 'wallet_available': 9, 'tx_id': 'tx1', 'access_index': 1, 'access_context': access_context}, quota=0, used=0)
    reply, events = _run_with(patches, lambda: router.handle_message('group', 'u1', 'g1', '你好', message_id='quota-paid', raw_text='你好', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}]))
    assert reply == 'QQMA回答'
    assert len(calls) == 1
    assert calls[0]['payload']['qqma_access_context']['wallet_available_after'] == 9
    assert calls[0]['payload']['reply_delivery']['direct_bot_mention'] is True
    assert calls[0]['payload']['billing_note'] == '已自动扣除 1 功勋与Alyx对话。当前可用对话次数5，可用功勋 9。'
    assert any(e.get('event_type') == 'qqma_daily_access_charged' for e in events)
    assert not any(e.get('event_type') == 'quota_overage_confirmation_requested' for e in events)


def test_frontend_billing_note_hides_daily_access_but_keeps_extra_usage():
    note = '已自动扣除 1 功勋与Alyx对话。当前可用对话次数5，可用功勋 9。；图片生成额外扣除 1 功勋。当前可用功勋 8。'
    assert quota_overage.frontend_billing_note_text(note) == '图片生成额外扣除 1 功勋。当前可用功勋 8。'
    image_note = '已自动扣除 1 功勋与Alyx对话。当前可用对话次数5，可用功勋 9。；图片识别额外扣除 1 功勋。当前可用功勋 8。'
    assert quota_overage.frontend_billing_note_text(image_note) == ''


def test_paid_member_second_daily_chat_reuses_unlock_without_notice_or_charge():
    calls: list[dict] = []
    patches = _base_patches(calls, charge_result={'ok': True, 'amount': 0, 'wallet_available': None, 'tx_id': '', 'already_unlocked': True}, quota=0, used=0)
    reply, events = _run_with(patches, lambda: router.handle_message('group', 'u1', 'g1', '第二个问题', message_id='quota-free', raw_text='第二个问题', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}]))
    assert reply == 'QQMA回答'
    assert len(calls) == 1
    assert any(e.get('event_type') == 'qqma_daily_access_reused' for e in events)
    assert not any(e.get('event_type') == 'qqma_daily_access_charged' for e in events)


def test_paid_member_blocks_when_daily_access_charge_fails():
    calls: list[dict] = []
    access_context = {'date': '2026-05-18', 'wallet_available': 0, 'has_checkin_today': False, 'last_checkin_date': '2026-05-17', 'last_chat_charge_date': '2026-05-17'}
    patches = _base_patches(calls, charge_result={'ok': False, 'error': 'insufficient_available', 'amount': 1, 'access_context': access_context}, quota=0, used=0)
    reply, events = _run_with(patches, lambda: router.handle_message('group', 'u1', 'g1', '你好', message_id='quota-insufficient', raw_text='你好', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}]))
    assert reply == '功勋余额不足喵，解锁本轮 5 次对话需要1功勋，或私聊免费对话，当前可用功勋 0。发送“签到/鹿/🦌”可获得今日功勋。\n发送[我的资产]查看余额'
    assert calls == []
    assert any(e.get('event_type') == 'qqma_daily_access_charge_failed' for e in events)


def test_insufficient_text_adds_return_hint_only_for_private_chat():
    access_context = {'wallet_available': 0}
    group_reply = quota_overage.daily_access_insufficient_text(access_context)
    private_reply = quota_overage.daily_access_insufficient_text(access_context, include_private_menu_return=True)
    assert group_reply.count('发送[我的资产]查看余额') == 1, group_reply
    assert private_reply.count('发送[我的资产]查看余额') == 1, private_reply
    assert '或私聊免费对话' in group_reply, group_reply
    assert '或私聊免费对话' in private_reply, private_reply
    assert '回复#返回主菜单' not in group_reply, group_reply
    assert private_reply.count('回复#返回主菜单') == 1, private_reply


def test_allowed_group_quota_does_not_charge():
    calls: list[dict] = []
    patches = _base_patches(calls, charge_result={'ok': False, 'error': 'should_not_charge'}, quota=5, used=0)
    reply, events = _run_with(patches, lambda: router.handle_message('group', 'u1', 'g1', '额度内问题', message_id='quota-free-role', raw_text='额度内问题', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}]))
    assert reply == 'QQMA回答'
    assert len(calls) == 1
    assert not any(e.get('event_type') == 'qqma_daily_access_charged' for e in events)


def test_access_context_explains_no_checkin_and_prior_spend():
    with TemporaryDirectory() as tmp:
        assets_path = Path(tmp) / 'assets.json'
        lock_path = Path(tmp) / 'assets.lock'
        assets_path.write_text('''{
  "version": 1,
  "users": {"u1": {"wallet": {"user_id": "u1", "available": 0, "lifetime_spent": 1}, "items": {}}},
  "orders": {},
  "migrations": {},
  "transactions": [
    {"tx_id": "c1", "user_id": "u1", "type": "checkin", "reason": "鹿管每日签到", "amount": 1, "balance_after": 1, "created_at": "2026-05-17T08:00:00+08:00"},
    {"tx_id": "q1", "user_id": "u1", "type": "qqma_daily_access", "reason": "2026-05-17 Alyx 当日第 1 次对话准入", "amount": -1, "balance_after": 0, "created_at": "2026-05-17T09:00:00+08:00"}
  ]
}''', encoding='utf-8')
        with Patch(asset_service, 'ASSETS_PATH', assets_path), Patch(asset_service, 'LOCK_PATH', lock_path), Patch(quota_overage, 'append_audit', lambda *a, **k: None):
            ctx = quota_overage.get_daily_qqma_access_context('u1', 'g1', quota_info={'date': '2026-05-18'})
    assert ctx['wallet_available'] == 0
    assert ctx['has_checkin_today'] is False
    assert ctx['last_checkin_date'] == '2026-05-17'
    assert ctx['last_chat_charge_date'] == '2026-05-17'
    reason = quota_overage.qqma_access_reason_facts(ctx)
    assert '今天还没有签到获得功勋' in reason
    assert '余额已用完' in reason


def test_charge_daily_qqma_access_charges_first_then_every_five_conversations():
    deductions: list[dict] = []

    def fake_fund_receive_user(user_id, amount, reason, operator_user_id, tx_type='fund_receive'):
        deductions.append({'user_id': user_id, 'amount': amount, 'reason': reason, 'operator_user_id': operator_user_id, 'tx_type': tx_type})
        return {'available': 41}, {'tx_id': f'tx{len(deductions)}'}

    with TemporaryDirectory() as tmp:
        state_path = Path(tmp) / 'qqma_daily_access.json'
        lock_path = Path(tmp) / 'qqma_daily_access.lock'
        with Patch(quota_overage, 'STATE_PATH', state_path), Patch(quota_overage, 'LOCK_PATH', lock_path), Patch(quota_overage, 'fund_receive_user', fake_fund_receive_user), Patch(quota_overage, 'get_daily_qqma_access_context', lambda *a, **k: {'wallet_available': 42, 'has_checkin_today': True}), Patch(quota_overage, 'append_audit', lambda *a, **k: None):
            results = [quota_overage.charge_daily_qqma_access('u1', 'g1', quota_info={'date': '2026-05-18', 'quota': 0, 'used': 0}) for _ in range(6)]
            next_day = quota_overage.charge_daily_qqma_access('u1', 'g1', quota_info={'date': '2026-05-19', 'quota': 0, 'used': 0})
            state = quota_overage._load_json(state_path, {})
    assert [r['amount'] for r in results] == [1, 0, 0, 0, 0, 1]
    assert [r['access_index'] for r in results] == list(range(1, 7))
    assert results[0]['tx_id'] == 'tx1'
    assert results[5]['tx_id'] == 'tx2'
    assert next_day['ok'] and next_day['amount'] == 1 and next_day['tx_id'] == 'tx3' and next_day['access_index'] == 1
    assert len(deductions) == 3
    assert deductions[0]['reason'] == '2026-05-18 Alyx 当日第 1 次对话准入'
    assert deductions[0]['operator_user_id'] == 'qqma_daily_access'
    assert deductions[0]['tx_type'] == 'qqma_daily_access'
    assert deductions[1]['reason'] == '2026-05-18 Alyx 当日第 6 次对话准入'
    assert deductions[2]['reason'] == '2026-05-19 Alyx 当日第 1 次对话准入'
    rows = [x for x in state.get('charges', []) if x.get('date') == '2026-05-18']
    assert len(rows) == 6
    assert [x.get('charge_due') for x in rows] == [True, False, False, False, False, True]


def test_charge_daily_qqma_access_private_first_ten_free_then_every_five():
    deductions: list[dict] = []

    def fake_fund_receive_user(user_id, amount, reason, operator_user_id, tx_type='fund_receive'):
        deductions.append({'user_id': user_id, 'amount': amount, 'reason': reason, 'operator_user_id': operator_user_id, 'tx_type': tx_type})
        return {'available': 8}, {'tx_id': f'tx{len(deductions)}'}

    with TemporaryDirectory() as tmp:
        state_path = Path(tmp) / 'qqma_daily_access.json'
        lock_path = Path(tmp) / 'qqma_daily_access.lock'
        with Patch(quota_overage, 'STATE_PATH', state_path), Patch(quota_overage, 'LOCK_PATH', lock_path), Patch(quota_overage, 'fund_receive_user', fake_fund_receive_user), Patch(quota_overage, 'get_daily_qqma_access_context', lambda *a, **k: {'wallet_available': 9, 'has_checkin_today': True}), Patch(quota_overage, 'append_audit', lambda *a, **k: None):
            results = [
                quota_overage.charge_daily_qqma_access(
                    'u1',
                    '',
                    quota_info={'date': '2026-05-18'},
                    free_accesses=quota_overage.QQMA_PRIVATE_DAILY_FREE_ACCESSES,
                )
                for _ in range(16)
            ]
            state = quota_overage._load_json(state_path, {})
    assert [r['amount'] for r in results] == [0] * 10 + [1] + [0] * 4 + [1]
    assert [r['access_index'] for r in results] == list(range(1, 17))
    assert results[0]['already_unlocked'] is True
    assert results[10]['tx_id'] == 'tx1'
    assert results[15]['tx_id'] == 'tx2'
    assert len(deductions) == 2
    assert deductions[0]['reason'] == '2026-05-18 Alyx 当日第 11 次对话准入'
    assert deductions[1]['reason'] == '2026-05-18 Alyx 当日第 16 次对话准入'
    rows = [x for x in state.get('charges', []) if x.get('date') == '2026-05-18']
    assert [x.get('charge_due') for x in rows] == [False] * 10 + [True] + [False] * 4 + [True]
    assert {x.get('free_accesses') for x in rows} == {10}


def test_private_qqma_access_handler_appends_billing_only_after_free_window():
    deductions: list[dict] = []

    def fake_fund_receive_user(user_id, amount, reason, operator_user_id, tx_type='fund_receive'):
        deductions.append({'user_id': user_id, 'amount': amount, 'reason': reason, 'operator_user_id': operator_user_id, 'tx_type': tx_type})
        return {'available': 4}, {'tx_id': f'tx{len(deductions)}'}

    with TemporaryDirectory() as tmp:
        state_path = Path(tmp) / 'qqma_daily_access.json'
        lock_path = Path(tmp) / 'qqma_daily_access.lock'
        audit_events: list[dict] = []
        with Patch(quota_overage, 'STATE_PATH', state_path), Patch(quota_overage, 'LOCK_PATH', lock_path), Patch(quota_overage, 'fund_receive_user', fake_fund_receive_user), Patch(quota_overage, 'current_quota_day', lambda: '2026-05-18'), Patch(quota_overage, 'get_daily_qqma_access_context', lambda *a, **k: {'wallet_available': 5, 'has_checkin_today': True}), Patch(quota_overage, 'append_audit', lambda *a, **k: None), Patch(router, 'is_system_master', lambda *a, **k: False):
            results = [
                router._handle_private_qqma_access('u_private', '私聊问题', f'm{i}', audit_events)
                for i in range(11)
            ]
    assert [ok for ok, _reply, _quota in results] == [True] * 11
    assert [((quota or {}).get('billing_note') or '') for _ok, _reply, quota in results[:10]] == [''] * 10
    assert '已自动扣除 1 功勋与Alyx对话' in str((results[10][2] or {}).get('billing_note') or '')
    assert len(deductions) == 1
    assert deductions[0]['reason'] == '2026-05-18 Alyx 当日第 11 次对话准入'
    assert any(e.get('event_type') == 'private_qqma_daily_access_charged' for e in audit_events)


def test_private_qqma_master_access_uses_lightweight_context():
    audit_events: list[dict] = []
    with Patch(router, 'is_system_master', lambda *a, **k: True), \
         Patch(router, 'get_daily_qqma_access_context', lambda *a, **k: (_ for _ in ()).throw(AssertionError('system master bypass must not scan access context before QQMA submit'))):
        allowed, reply, quota_info = router._handle_private_qqma_access('534612161', '私聊问题', 'm-master', audit_events)
    assert allowed is True
    assert reply is None
    access_context = (quota_info or {}).get('access_context') or {}
    assert access_context.get('master_quota_bypassed') is True
    assert access_context.get('master_bypassed') is True
    assert access_context.get('required_merit') == 0
    assert any(e.get('event_type') == 'private_qqma_master_quota_bypassed' for e in audit_events)
    assert any((e.get('payload') or {}).get('access_context_source') == 'master_quota_lightweight' for e in audit_events)


def test_global_qqma_access_blocklist_blocks_group_private_and_observed_routes():
    with TemporaryDirectory() as tmp:
        blocklist_path = Path(tmp) / 'qqma_access_blocklist.json'
        blocklist_path.write_text('{"version":1,"blocked_user_ids":["u_block"]}\n', encoding='utf-8')
        audit_events: list[dict] = []
        with Patch(quota_overage, 'ACCESS_BLOCKLIST_PATH', blocklist_path), \
             Patch(router, 'check_group_level_quota', lambda *a, **k: (_ for _ in ()).throw(AssertionError('blocked user must not reach quota'))), \
             Patch(router, 'charge_daily_qqma_access', lambda *a, **k: (_ for _ in ()).throw(AssertionError('blocked user must not be charged'))):
            group_allowed, group_reply, group_info = router._handle_group_quota_for_qqma('g1', 'u_block', '聊天', 'm1', audit_events)
            private_allowed, private_reply, private_info = router._handle_private_qqma_access('u_block', '聊天', 'm2', audit_events)
        assert group_allowed is False
        assert private_allowed is False
        assert group_info == {'access_blocked': True}
        assert private_info == {'access_blocked': True}
        assert group_reply == quota_overage.qqma_access_blocked_reply()
        assert private_reply == quota_overage.qqma_access_blocked_reply()
        assert group_reply == '__NO_REPLY__'
        assert private_reply == '__NO_REPLY__'
        assert [e.get('payload', {}).get('route') for e in audit_events if e.get('event_type') == 'qqma_access_blocked'] == ['group_quota', 'private_access']

        with Patch(quota_overage, 'ACCESS_BLOCKLIST_PATH', blocklist_path), \
             Patch(router, 'generate_model_reply', lambda *a, **k: (_ for _ in ()).throw(AssertionError('blocked observed route must not call QQMA'))):
            observed_events = router._submit_observed_non_at_to_qqma(
                content='看这个',
                cleaned='看这个',
                scene='group',
                user_id='u_block',
                group_id='g1',
                message_id='m3',
                display_name='blocked',
                sender_card='blocked',
                nickname='blocked',
                current_speaker={'user_id': 'u_block'},
                recent=[],
            )
        assert any(e.get('event_type') == 'qqma_access_blocked' and e.get('payload', {}).get('route') == 'observed_non_at' for e in observed_events)


if __name__ == '__main__':
    test_paid_member_first_daily_chat_auto_charges_without_frontend_notice()
    test_frontend_billing_note_hides_daily_access_but_keeps_extra_usage()
    test_paid_member_second_daily_chat_reuses_unlock_without_notice_or_charge()
    test_paid_member_blocks_when_daily_access_charge_fails()
    test_insufficient_text_adds_return_hint_only_for_private_chat()
    test_allowed_group_quota_does_not_charge()
    test_access_context_explains_no_checkin_and_prior_spend()
    test_charge_daily_qqma_access_charges_first_then_every_five_conversations()
    test_charge_daily_qqma_access_private_first_ten_free_then_every_five()
    test_private_qqma_access_handler_appends_billing_only_after_free_window()
    test_private_qqma_master_access_uses_lightweight_context()
    test_global_qqma_access_blocklist_blocks_group_private_and_observed_routes()
    print('OK: QQMA daily access merit gate verified')
