#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from qq_agent_service.app import quota_overage, router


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


def _base_patches(model_calls: list[dict], *, charge_result: dict):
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
        Patch(router, 'check_group_level_quota', lambda *a, **k: {'allowed': False, 'enabled': True, 'group_id': 'g1', 'user_id': 'u1', 'quota': 1, 'used': 1, 'remaining': 0, 'date': '2026-05-18'}),
        Patch(router, 'increment_group_level_usage', lambda *a, **k: (_ for _ in ()).throw(AssertionError('free quota usage should not increment after quota exceeded'))),
        Patch(router, 'charge_overage_merit', lambda *a, **k: charge_result),
        Patch(router.wotb_stats, '_looks_like_wotb_command', lambda *a, **k: False),
        Patch(router.wotb_stats, 'chat_gate_wotb_identity_check', lambda *a, **k: {'allowed': True}),
        Patch(router.tank_stats, 'is_tank_stats_command', lambda *a, **k: False),
    ]


def test_quota_exhaustion_auto_charges_then_routes_without_prompt():
    calls: list[dict] = []
    patches = _base_patches(calls, charge_result={'ok': True, 'amount': 1, 'wallet_available': 9, 'tx_id': 'tx1'})
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15], patches[16]:
        reply, events = router.handle_message('group', 'u1', 'g1', '你好', message_id='quota-paid', raw_text='你好', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}])
    assert reply == 'QQMA回答'
    assert len(calls) == 1
    assert any(e.get('event_type') == 'quota_overage_merit_charged' for e in events)
    assert not any(e.get('event_type') == 'quota_overage_confirmation_requested' for e in events)


def test_quota_exhaustion_reuses_daily_unlock_without_second_charge_prompt():
    calls: list[dict] = []
    patches = _base_patches(calls, charge_result={'ok': True, 'amount': 0, 'wallet_available': None, 'tx_id': '', 'already_unlocked': True})
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15], patches[16]:
        reply, events = router.handle_message('group', 'u1', 'g1', '第二个问题', message_id='quota-free', raw_text='第二个问题', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}])
    assert reply == 'QQMA回答'
    assert len(calls) == 1
    assert any(e.get('event_type') == 'quota_overage_daily_unlock_reused' for e in events)
    assert not any(e.get('event_type') == 'quota_overage_merit_charged' for e in events)


def test_quota_exhaustion_blocks_only_when_unlock_charge_fails():
    calls: list[dict] = []
    patches = _base_patches(calls, charge_result={'ok': False, 'error': 'insufficient_available', 'amount': 1})
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15], patches[16]:
        reply, events = router.handle_message('group', 'u1', 'g1', '你好', message_id='quota-insufficient', raw_text='你好', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}])
    assert '首次超额需要 1 功勋' in reply
    assert calls == []
    assert any(e.get('event_type') == 'quota_overage_merit_charge_failed' for e in events)


def test_charge_overage_merit_deducts_once_per_day_then_reuses_unlock():
    deductions: list[dict] = []

    def fake_deduct(user_id, amount, reason, operator_user_id, tx_type='deduct'):
        deductions.append({'user_id': user_id, 'amount': amount, 'reason': reason, 'operator_user_id': operator_user_id, 'tx_type': tx_type})
        return {'available': 41}, {'tx_id': f'tx{len(deductions)}'}

    with TemporaryDirectory() as tmp:
        state_path = Path(tmp) / 'quota_overage.json'
        lock_path = Path(tmp) / 'quota_overage.lock'
        with Patch(quota_overage, 'STATE_PATH', state_path), Patch(quota_overage, 'LOCK_PATH', lock_path), Patch(quota_overage, 'deduct_merit', fake_deduct), Patch(quota_overage, 'append_audit', lambda *a, **k: None):
            first = quota_overage.charge_overage_merit('u1', 'g1', quota_info={'date': '2026-05-18', 'quota': 1, 'used': 1})
            second = quota_overage.charge_overage_merit('u1', 'g1', quota_info={'date': '2026-05-18', 'quota': 1, 'used': 1})
            next_day = quota_overage.charge_overage_merit('u1', 'g1', quota_info={'date': '2026-05-19', 'quota': 1, 'used': 1})
    assert first['ok'] and first['amount'] == 1 and first['tx_id'] == 'tx1'
    assert second['ok'] and second['amount'] == 0 and second['already_unlocked'] is True
    assert next_day['ok'] and next_day['amount'] == 1 and next_day['tx_id'] == 'tx2'
    assert len(deductions) == 2
    assert deductions[0]['reason'] == '2026-05-18 Alyx 超额对话每日解锁'
    assert deductions[1]['reason'] == '2026-05-19 Alyx 超额对话每日解锁'


if __name__ == '__main__':
    test_quota_exhaustion_auto_charges_then_routes_without_prompt()
    test_quota_exhaustion_reuses_daily_unlock_without_second_charge_prompt()
    test_quota_exhaustion_blocks_only_when_unlock_charge_fails()
    test_charge_overage_merit_deducts_once_per_day_then_reuses_unlock()
    print('OK: quota overage daily unlock gate verified')
