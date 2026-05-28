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
        Patch(router.tank_stats, 'is_tank_stats_command', lambda *a, **k: False),
    ]


def _run_with(patches, fn):
    if not patches:
        return fn()
    with patches[0]:
        return _run_with(patches[1:], fn)


def test_paid_member_first_daily_chat_auto_charges_then_appends_notice():
    calls: list[dict] = []
    access_context = {'wallet_available': 10, 'wallet_available_after': 9, 'has_checkin_today': True, 'charged_amount': 1}
    patches = _base_patches(calls, charge_result={'ok': True, 'amount': 1, 'wallet_available': 9, 'tx_id': 'tx1', 'access_index': 1, 'access_context': access_context}, quota=0, used=0)
    reply, events = _run_with(patches, lambda: router.handle_message('group', 'u1', 'g1', '你好', message_id='quota-paid', raw_text='你好', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}]))
    assert reply == 'QQMA回答\n（已自动扣除 1 功勋与Alyx对话。当前可用对话次数5，可用功勋 9。）'
    assert len(calls) == 1
    assert calls[0]['payload']['qqma_access_context']['wallet_available_after'] == 9
    assert calls[0]['payload']['billing_note'] == '已自动扣除 1 功勋与Alyx对话。当前可用对话次数5，可用功勋 9。'
    assert any(e.get('event_type') == 'qqma_daily_access_charged' for e in events)
    assert not any(e.get('event_type') == 'quota_overage_confirmation_requested' for e in events)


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
    access_context = {'date': '2026-05-18', 'wallet_available': 0, 'has_checkin_today': False, 'last_checkin_date': '2026-05-17', 'last_chat_charge_date': '2026-05-17', 'deer_checkin_enabled': True}
    patches = _base_patches(calls, charge_result={'ok': False, 'error': 'insufficient_available', 'amount': 1, 'access_context': access_context}, quota=0, used=0)
    reply, events = _run_with(patches, lambda: router.handle_message('group', 'u1', 'g1', '你好', message_id='quota-insufficient', raw_text='你好', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}]))
    assert reply == '功勋余额不足喵，解锁今日对话需要1功勋。当前可用功勋 0。发送“鹿/🦌/鹿管”可获得今日功勋。'
    assert calls == []
    assert any(e.get('event_type') == 'qqma_daily_access_charge_failed' for e in events)


def test_paid_member_blocked_in_group_without_deer_checkin_gets_group_aware_hint():
    calls: list[dict] = []
    access_context = {'date': '2026-05-18', 'wallet_available': 0, 'has_checkin_today': False, 'deer_checkin_enabled': False}
    patches = _base_patches(calls, charge_result={'ok': False, 'error': 'insufficient_available', 'amount': 1, 'access_context': access_context}, quota=0, used=0)
    reply, events = _run_with(patches, lambda: router.handle_message('group', 'u1', 'g1', '你好', message_id='quota-insufficient-no-deer', raw_text='你好', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}]))
    assert reply == '功勋余额不足喵，解锁今日对话需要1功勋。当前可用功勋 0。本群未开启鹿管签到，不能在这里用“鹿/签到”领取功勋。请去已开启鹿管的群签到。'
    assert calls == []
    assert any(e.get('event_type') == 'qqma_daily_access_charge_failed' for e in events)


def test_leader_or_deputy_free_quota_does_not_charge():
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
    assert [r['access_index'] for r in results] == [1, 2, 3, 4, 5, 6]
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


if __name__ == '__main__':
    test_paid_member_first_daily_chat_auto_charges_then_appends_notice()
    test_paid_member_second_daily_chat_reuses_unlock_without_notice_or_charge()
    test_paid_member_blocks_when_daily_access_charge_fails()
    test_paid_member_blocked_in_group_without_deer_checkin_gets_group_aware_hint()
    test_leader_or_deputy_free_quota_does_not_charge()
    test_access_context_explains_no_checkin_and_prior_spend()
    test_charge_daily_qqma_access_charges_first_then_every_five_conversations()
    print('OK: QQMA daily access merit gate verified')
