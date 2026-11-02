#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from plugins.economy.state import asset_service
from alyx_interaction_runtime.app import router
from plugins.economy import qqma_quota_overage as quota_overage
from plugins.economy import plugin as economy_module
from plugins.economy.plugin import EconomyPlugin
from alyx_plugin_sdk import PluginServices
from types import SimpleNamespace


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
    def entitlement_decision(payload: dict):
        if payload.get('phase') != 'admission' or payload.get('scene') != 'group':
            return None
        quota_info = {
            'quota': quota, 'used': used, 'remaining': -1 if quota < 0 else max(0, quota - used),
            'level': 20, 'role': 'member', 'group_id': 'g1', 'user_id': 'u1', 'date': '2026-05-18',
        }
        events = [{'event_type': 'group_quota_checked', 'payload': {'group_id': 'g1', 'user_id': 'u1', 'allowed': used < quota if quota >= 0 else True}}]
        if quota < 0 or used < quota:
            return {'outcome': 'allow', 'reply': '', 'prompt_context': {}, 'delivery_effect': None, 'audit_events': events}
        context = charge_result.get('access_context') if isinstance(charge_result.get('access_context'), dict) else {'wallet_available': 0}
        if charge_result.get('ok'):
            event_type = 'qqma_daily_access_reused' if charge_result.get('already_unlocked') else 'qqma_daily_access_charged'
            events.append({'event_type': event_type, 'payload': {'access_context': context}})
            note = ''
            if int(charge_result.get('amount') or 0) > 0:
                note = quota_overage.daily_access_charge_text(int(charge_result['amount']), charge_result.get('wallet_available'), charge_result.get('access_index'), charged_user_id='u1')
            return {'outcome': 'allow', 'reply': '', 'prompt_context': context, 'delivery_effect': {'text': quota_overage.frontend_billing_note_text(note), 'recipient_user_id': str(payload.get('user_id') or ''), 'confirmed_primary_only': True} if quota_overage.frontend_billing_note_text(note) else None, 'audit_events': events}
        events.append({'event_type': 'qqma_daily_access_charge_failed', 'payload': {'access_context': context}})
        return {'outcome': 'deny', 'reply': quota_overage.daily_access_insufficient_text(context), 'prompt_context': context, 'delivery_effect': None, 'audit_events': events}

    return [
        Patch(router, 'has_access', lambda user_id: True),
        Patch(router, 'check_rate_limit', lambda *a, **k: True),
        Patch(router, 'get_recent', lambda *a, **k: []),
        Patch(router, '_record_user_seen', lambda *a, **k: None),
        Patch(router, '_read_group_member_identity_for_prompt', lambda *a, **_kwargs: None),
        Patch(router, '_dispatch_admitted_message_terminal_handlers', lambda *_args, **_kwargs: None),
        Patch(router, '_route_plugins', lambda *a, **k: None),
        Patch(router, 'should_async', lambda *a, **k: (False, 'chat', 'group:g1', False)),
        Patch(router, 'try_acquire', lambda *a, **k: True),
        Patch(router, 'release', lambda *a, **k: None),
        Patch(router, 'build_manager_payload', lambda **kwargs: {'task_type': 'chat', 'content': kwargs.get('content', ''), 'current_user_message': kwargs.get('content', '')}),
        Patch(router, 'generate_model_reply', lambda payload, timeout_seconds=20: model_calls.append({'payload': payload, 'timeout_seconds': timeout_seconds}) or {'reply': 'QQMA回答'}),
        Patch(router, '_resolve_qqma_turn_entitlement', entitlement_decision),
        Patch(router, '_route_named_plugin', lambda *a, **k: None),
    ]


def _run_with(patches, fn):
    if not patches:
        return fn()
    with patches[0]:
        return _run_with(patches[1:], fn)


def test_paid_member_first_daily_chat_carries_the_economy_billing_note():
    calls: list[dict] = []
    access_context = {'wallet_available': 10, 'wallet_available_after': 9, 'has_checkin_today': True, 'charged_amount': 1}
    patches = _base_patches(calls, charge_result={'ok': True, 'amount': 1, 'wallet_available': 9, 'tx_id': 'tx1', 'access_index': 1, 'access_context': access_context}, quota=0, used=0)
    reply, events = _run_with(patches, lambda: router.handle_message('group', 'u1', 'g1', '你好', message_id='quota-paid', raw_text='你好', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}]))
    assert reply.startswith('QQMA回答')
    assert len(calls) == 1
    assert calls[0]['payload']['turn_prompt_context']['wallet_available_after'] == 9
    assert calls[0]['payload']['reply_delivery']['direct_bot_mention'] is True
    assert calls[0]['payload']['delivery_effect'] is None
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


def test_insufficient_notice_is_once_until_the_next_positive_charge():
    control = {'insufficient': True, 'tx': 0}

    def fake_fund_receive_user(user_id, amount, reason, operator_user_id, tx_type='fund_receive'):
        if control['insufficient']:
            raise quota_overage.EconomyError('insufficient available merit')
        control['tx'] += 1
        return {'available': 4}, {'tx_id': f'tx{control["tx"]}'}

    with TemporaryDirectory() as tmp:
        state_path = Path(tmp) / 'qqma_daily_access.json'
        lock_path = Path(tmp) / 'qqma_daily_access.lock'
        with Patch(quota_overage, 'STATE_PATH', state_path), \
             Patch(quota_overage, 'LOCK_PATH', lock_path), \
             Patch(quota_overage, 'fund_receive_user', fake_fund_receive_user), \
             Patch(quota_overage, 'get_daily_qqma_access_context', lambda *a, **k: {'wallet_available': 0}), \
             Patch(quota_overage, 'append_audit', lambda *a, **k: None):
            first = quota_overage.charge_daily_qqma_access('u1', 'g1', quota_info={'date': '2026-05-18'})
            repeated = quota_overage.charge_qqma_extra_usage('u1', 'g1', 'image_generation', 'image-1')
            control['insufficient'] = False
            paid = quota_overage.charge_daily_qqma_access('u1', 'g1', quota_info={'date': '2026-05-18'})
            control['insufficient'] = True
            rearmed = quota_overage.charge_qqma_extra_usage('u1', 'g1', 'image_generation', 'image-2')
            state = quota_overage._load_json(state_path, {})

    assert first['ok'] is False and first['notify_insufficient'] is True
    assert repeated['ok'] is False and repeated['notify_insufficient'] is False
    assert paid['ok'] is True and paid['amount'] == 1 and paid['insufficient_notice_reset'] is True
    assert rearmed['ok'] is False and rearmed['notify_insufficient'] is True
    assert state['version'] == 4
    assert state['insufficient_notices']['u1']['charge_type'] == 'image_generation'


def test_economy_plugin_silences_repeated_insufficient_receipts_in_every_lane():
    economy = EconomyPlugin({
        'scope': {'default': 'enabled', 'enabled_groups': [], 'disabled_groups': []},
        'qqma_access': {
            'group_level_quota': {'enabled': True, 'default_daily_quota': 0},
            'private_daily_free_accesses': 10,
            'extra_usage': {'image_generation_cost': 1},
        },
    }, services=PluginServices(framework=SimpleNamespace(is_system_master=lambda _user: False)))
    group_results = iter((
        {'ok': False, 'error': 'insufficient available merit', 'access_context': {'wallet_available': 0}, 'notify_insufficient': True},
        {'ok': False, 'error': 'insufficient available merit', 'access_context': {'wallet_available': 0}, 'notify_insufficient': False},
    ))
    with Patch(economy_module.group_level_quota, 'check_group_level_quota', lambda *a, **k: {'allowed': False, 'quota': 0, 'used': 1}), \
         Patch(economy_module, 'charge_daily_qqma_access', lambda *a, **k: next(group_results)):
        first = economy.qqma_group_access(group_id='g1', user_id='u1', content='问题1', message_id='m1')
        repeated = economy.qqma_group_access(group_id='g1', user_id='u1', content='问题2', message_id='m2')
    assert '功勋余额不足' in first['reply']
    assert repeated['outcome'] == 'deny' and repeated['reply'] == 'NO_REPLY'
    assert repeated['audit_events'][-1]['payload']['insufficient_notice_sent'] is False
    repeated_receipt = router._turn_entitlement_receipt_or_none(repeated)
    assert repeated_receipt is not None and repeated_receipt['allowed'] is False
    assert repeated_receipt['reply'] == 'NO_REPLY'

    silent_failure = {'ok': False, 'error': 'insufficient available merit', 'access_context': {'wallet_available': 0}, 'notify_insufficient': False}
    with Patch(economy_module, 'charge_daily_qqma_access', lambda *a, **k: dict(silent_failure)):
        private = economy.qqma_private_access(user_id='u1', content='私聊问题', message_id='pm1')
    with Patch(economy_module, 'charge_qqma_extra_usage', lambda *a, **k: dict(silent_failure)):
        extra = economy.qqma_extra_usage(
            charge_type='image_generation', label='图片生成', scene='group',
            user_id='u1', group_id='g1', message_id='im1',
        )
    assert private['outcome'] == 'deny' and private['reply'] == 'NO_REPLY'
    assert extra['outcome'] == 'deny' and extra['reply'] == 'NO_REPLY'


def test_private_qqma_access_handler_charges_only_after_the_free_window():
    deductions: list[dict] = []

    def fake_fund_receive_user(user_id, amount, reason, operator_user_id, tx_type='fund_receive'):
        deductions.append({'user_id': user_id, 'amount': amount, 'reason': reason, 'operator_user_id': operator_user_id, 'tx_type': tx_type})
        return {'available': 4}, {'tx_id': f'tx{len(deductions)}'}

    with TemporaryDirectory() as tmp:
        state_path = Path(tmp) / 'qqma_daily_access.json'
        lock_path = Path(tmp) / 'qqma_daily_access.lock'
        audit_events: list[dict] = []
        economy = EconomyPlugin({'scope': {'default': 'disabled', 'enabled_groups': [], 'disabled_groups': []}, 'qqma_access': {'private_daily_free_accesses': 10}}, services=PluginServices(framework=SimpleNamespace(is_system_master=lambda _user: False)))
        with Patch(quota_overage, 'STATE_PATH', state_path), Patch(quota_overage, 'LOCK_PATH', lock_path), Patch(quota_overage, 'fund_receive_user', fake_fund_receive_user), Patch(quota_overage, 'beijing_date_str', lambda: '2026-05-18'), Patch(quota_overage, 'get_daily_qqma_access_context', lambda *a, **k: {'wallet_available': 5, 'has_checkin_today': True}), Patch(quota_overage, 'append_audit', lambda *a, **k: None):
            results = []
            for i in range(11):
                decision = economy.qqma_private_access(user_id='u_private', content='私聊问题', message_id=f'm{i}')
                results.append((decision['outcome'] == 'allow', decision.get('reply') or None, {'prompt_context': decision.get('prompt_context', {}), 'delivery_effect': decision.get('delivery_effect')}))
    assert [ok for ok, _reply, _quota in results] == [True] * 11
    assert [((quota or {}).get('delivery_effect') or {}) for _ok, _reply, quota in results[:10]] == [{}] * 10
    assert (results[10][2] or {}).get('delivery_effect') is None
    assert len(deductions) == 1
    assert deductions[0]['reason'] == '2026-05-18 Alyx 当日第 11 次对话准入'
    assert results[-1][0] is True


def test_private_qqma_master_access_uses_lightweight_context():
    audit_events: list[dict] = []
    def master_receipt(payload):
        assert payload.get('phase') == 'admission' and payload.get('scene') == 'private'
        return {
            'outcome': 'allow', 'reply': '', 'prompt_context': {
                'type': 'qqma_daily_access_context', 'user_id': payload['user_id'], 'group_id': '',
                'required_merit': 0, 'master_quota_bypassed': True, 'master_bypassed': True,
            },
            'delivery_effect': None,
            'audit_events': [{'event_type': 'private_qqma_master_quota_bypassed', 'payload': {'access_context_source': 'economy_plugin'}}],
        }
    with Patch(router, '_resolve_qqma_turn_entitlement', master_receipt):
        allowed, reply, quota_info = router._handle_private_turn_entitlement('534612161', '私聊问题', 'm-master', audit_events)
    assert allowed is True
    assert reply is None
    access_context = (quota_info or {}).get('prompt_context') or {}
    assert access_context.get('master_quota_bypassed') is True
    assert access_context.get('master_bypassed') is True
    assert access_context.get('required_merit') == 0
    assert any(e.get('event_type') == 'private_qqma_master_quota_bypassed' for e in audit_events)
    assert any((e.get('payload') or {}).get('access_context_source') == 'economy_plugin' for e in audit_events)


if __name__ == '__main__':
    test_paid_member_first_daily_chat_carries_the_economy_billing_note()
    test_frontend_billing_note_hides_daily_access_but_keeps_extra_usage()
    test_paid_member_second_daily_chat_reuses_unlock_without_notice_or_charge()
    test_paid_member_blocks_when_daily_access_charge_fails()
    test_insufficient_text_adds_return_hint_only_for_private_chat()
    test_allowed_group_quota_does_not_charge()
    test_access_context_explains_no_checkin_and_prior_spend()
    test_charge_daily_qqma_access_charges_first_then_every_five_conversations()
    test_charge_daily_qqma_access_private_first_ten_free_then_every_five()
    test_insufficient_notice_is_once_until_the_next_positive_charge()
    test_economy_plugin_silences_repeated_insufficient_receipts_in_every_lane()
    test_private_qqma_access_handler_charges_only_after_the_free_window()
    test_private_qqma_master_access_uses_lightweight_context()
    print('OK: QQMA daily access merit gate verified')
