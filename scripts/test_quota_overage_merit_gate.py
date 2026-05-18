#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.app import router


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


def _base_patches(model_calls: list[dict], *, charge_result: dict, requested: list[dict]):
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
        Patch(router, 'build_manager_payload', lambda **kwargs: {'task_type': 'chat', 'content': kwargs.get('content', '')}),
        Patch(router, 'generate_model_reply', lambda payload, timeout_seconds=20: model_calls.append({'payload': payload, 'timeout_seconds': timeout_seconds}) or {'reply': 'QQMA回答'}),
        Patch(router, 'check_group_level_quota', lambda *a, **k: {'allowed': False, 'enabled': True, 'group_id': 'g1', 'user_id': 'u1', 'quota': 1, 'used': 1, 'remaining': 0, 'date': '2026-05-18'}),
        Patch(router, 'increment_group_level_usage', lambda *a, **k: (_ for _ in ()).throw(AssertionError('free quota usage should not increment after quota exceeded'))),
        Patch(router, 'charge_overage_merit', lambda *a, **k: charge_result),
        Patch(router, 'request_overage_confirmation', lambda *args, **kwargs: requested.append({'args': args, 'kwargs': kwargs}) or {'ok': True}),
        Patch(router.wotb_stats, '_looks_like_wotb_command', lambda *a, **k: False),
        Patch(router.wotb_stats, 'chat_gate_wotb_identity_check', lambda *a, **k: {'allowed': True}),
        Patch(router.tank_stats, 'is_tank_stats_command', lambda *a, **k: False),
    ]


def test_quota_exhaustion_first_asks_before_deducting_or_routing():
    calls: list[dict] = []
    requested: list[dict] = []
    patches = _base_patches(calls, charge_result={'ok': False, 'error': 'confirmation_required', 'amount': 1}, requested=requested)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15], patches[16], patches[17]:
        reply, events = router.handle_message('group', 'u1', 'g1', '你好', message_id='quota-first', raw_text='你好', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}])
    assert '继续对话' in reply
    assert '1 功勋' in reply
    assert len(requested) == 1
    assert calls == []
    assert any(e.get('event_type') == 'quota_overage_confirmation_requested' for e in events)


def test_confirmed_overage_charges_then_routes_to_qqma():
    calls: list[dict] = []
    requested: list[dict] = []
    patches = _base_patches(calls, charge_result={'ok': True, 'amount': 1, 'wallet_available': 9, 'tx_id': 'tx1'}, requested=requested)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15], patches[16], patches[17]:
        reply, events = router.handle_message('group', 'u1', 'g1', '你好', message_id='quota-paid', raw_text='你好', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}])
    assert reply == 'QQMA回答'
    assert len(calls) == 1
    assert requested == []
    assert any(e.get('event_type') == 'quota_overage_merit_charged' for e in events)


def test_overage_confirmation_replays_pending_message():
    calls: list[dict] = []
    requested: list[dict] = []
    patches = _base_patches(calls, charge_result={'ok': True, 'amount': 1, 'wallet_available': 8, 'tx_id': 'tx2'}, requested=requested)
    with Patch(router, 'pop_pending_overage', lambda *a, **k: {'content': '原来的问题是什么', 'message_id': 'm0'}), patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], patches[12], patches[13], patches[14], patches[15], patches[16], patches[17]:
        reply, events = router.handle_message('group', 'u1', 'g1', '继续对话', message_id='quota-confirm', raw_text='继续对话', message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}])
    assert reply == 'QQMA回答'
    assert len(calls) == 1
    assert calls[0]['payload'].get('current_user_message') == '原来的问题是什么'
    assert any(e.get('event_type') == 'quota_overage_confirmation_accepted' for e in events)


if __name__ == '__main__':
    test_quota_exhaustion_first_asks_before_deducting_or_routing()
    test_confirmed_overage_charges_then_routes_to_qqma()
    test_overage_confirmation_replays_pending_message()
    print('OK: quota overage merit gate verified')
