#!/usr/bin/env python3
from __future__ import annotations

import tempfile
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SERVICE_ROOT = ROOT / 'qq_agent_service'
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from qq_agent_service.app import openclaw_persistent_backend as backend
from qq_agent_service.app import quota_overage, router


class Patch:
    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)
        return self

    def __exit__(self, *_):
        setattr(self.obj, self.name, self.old)


def _patch_quota_state(tmp: Path):
    return (
        Patch(quota_overage, 'STATE_PATH', tmp / 'qqma_daily_access.json'),
        Patch(quota_overage, 'LOCK_PATH', tmp / 'qqma_daily_access.lock'),
        Patch(quota_overage, 'ACCESS_BLOCKLIST_PATH', tmp / 'qqma_access_blocklist.json'),
        Patch(quota_overage, 'current_quota_day', lambda: '2026-07-20'),
        Patch(quota_overage, 'get_daily_qqma_access_context', lambda user_id, group_id='', quota_info=None: {
            'user_id': str(user_id or ''),
            'group_id': str(group_id or ''),
            'date': '2026-07-20',
            'wallet_available': 10,
        }),
        Patch(quota_overage, 'append_audit', lambda *a, **k: None),
    )


def test_extra_usage_dedupes_and_does_not_pollute_daily_access_index():
    calls: list[dict] = []

    def fake_fund_receive_user(user_id, amount, reason, operator_user_id, tx_type='fund_receive'):
        calls.append({
            'user_id': user_id,
            'amount': amount,
            'reason': reason,
            'operator_user_id': operator_user_id,
            'tx_type': tx_type,
        })
        return {'available': 10 - len(calls)}, {'tx_id': f'tx-{len(calls)}'}

    with tempfile.TemporaryDirectory() as td:
        patches = _patch_quota_state(Path(td))
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], Patch(quota_overage, 'fund_receive_user', fake_fund_receive_user):
            first = quota_overage.charge_qqma_extra_usage('10001', 'g1', 'image_recognition', 'm1')
            duplicate = quota_overage.charge_qqma_extra_usage('10001', 'g1', 'image_recognition', 'm1')
            access = quota_overage.charge_daily_qqma_access('10001', 'g1', quota_info={'date': '2026-07-20'})

    assert first['ok'] is True and first['amount'] == 1
    assert duplicate['ok'] is True and duplicate['amount'] == 0 and duplicate['already_unlocked'] is True
    assert access['ok'] is True and access['access_index'] == 1
    assert [item['tx_type'] for item in calls] == ['qqma_image_recognition_extra', 'qqma_daily_access']


def test_router_master_bypass_reuses_existing_system_master_gate():
    calls: list[dict] = []

    def fake_charge(*args, **kwargs):
        calls.append({'args': args, 'kwargs': kwargs})
        return {'ok': True, 'amount': 1, 'wallet_available': 8, 'tx_id': 'tx-extra'}

    audit_events: list[dict] = []
    quota_info = {'billing_note': ''}
    with Patch(router, 'charge_qqma_extra_usage', fake_charge):
        ok, reply = router._charge_qqma_extra_usage_for_turn(
            charge_type='image_generation',
            label='图片生成',
            amount=1,
            scene='group',
            user_id='534612161',
            group_id='1072756612',
            message_id='m-master',
            quota_info=quota_info,
            audit_events=audit_events,
        )

    assert ok is True
    assert reply is None
    assert calls == []
    assert audit_events[-1]['event_type'] == 'qqma_image_generation_extra_master_bypassed'
    assert quota_info['billing_note'] == ''


def test_router_non_master_extra_charge_appends_billing_note():
    def fake_charge(*args, **kwargs):
        return {'ok': True, 'amount': 1, 'wallet_available': 8, 'tx_id': 'tx-extra'}

    audit_events: list[dict] = []
    quota_info = {'billing_note': '已自动扣除 1 功勋与Alyx对话。'}
    with Patch(router, 'charge_qqma_extra_usage', fake_charge), Patch(router, 'is_system_master', lambda user_id: False):
        ok, reply = router._charge_qqma_extra_usage_for_turn(
            charge_type='image_generation',
            label='图片生成',
            amount=1,
            scene='private',
            user_id='10001',
            group_id='',
            message_id='m-gen',
            quota_info=quota_info,
            audit_events=audit_events,
        )

    assert ok is True
    assert reply is None
    assert '已自动扣除 1 功勋与Alyx对话。；图片生成额外扣除 1 功勋。当前可用功勋 8。' == quota_info['billing_note']
    assert audit_events[-1]['event_type'] == 'qqma_image_generation_extra_charged'


def test_router_image_recognition_extra_charge_is_disabled_without_wallet_call():
    calls: list[dict] = []

    def fake_charge(*args, **kwargs):
        calls.append({'args': args, 'kwargs': kwargs})
        return {'ok': False, 'error': 'should_not_charge'}

    audit_events: list[dict] = []
    quota_info = {'billing_note': ''}
    with Patch(router, 'charge_qqma_extra_usage', fake_charge), Patch(router, 'is_system_master', lambda user_id: False):
        ok, reply = router._charge_qqma_extra_usage_for_turn(
            charge_type='image_recognition',
            label='图片识别',
            amount=router.QQMA_IMAGE_RECOGNITION_EXTRA_COST,
            scene='private',
            user_id='10001',
            group_id='',
            message_id='m-image-disabled',
            quota_info=quota_info,
            audit_events=audit_events,
        )

    assert router.QQMA_IMAGE_RECOGNITION_EXTRA_COST == 0
    assert ok is True
    assert reply is None
    assert calls == []
    assert quota_info['billing_note'] == ''
    assert audit_events[-1]['event_type'] == 'qqma_image_recognition_extra_charge_disabled'


def test_router_image_recognition_extra_charge_failure_uses_specific_reply():
    def fake_charge(*args, **kwargs):
        return {
            'ok': False,
            'error': 'insufficient_funds',
            'access_context': {'wallet_available': 0},
        }

    audit_events: list[dict] = []
    with Patch(router, 'charge_qqma_extra_usage', fake_charge), Patch(router, 'is_system_master', lambda user_id: False):
        ok, reply = router._charge_qqma_extra_usage_for_turn(
            charge_type='image_recognition',
            label='图片识别',
            amount=1,
            scene='private',
            user_id='10001',
            group_id='',
            message_id='m-image',
            quota_info={},
            audit_events=audit_events,
        )

    assert ok is False
    assert reply is not None
    assert '图片识别需要 1 功勋' in reply
    assert '解锁本轮 5 次对话' not in reply
    assert '回复#返回主菜单' in reply
    assert audit_events[-1]['event_type'] == 'qqma_image_recognition_extra_charge_failed'


def test_router_image_recognition_extra_charge_keeps_backend_note_hidden_frontend():
    def fake_charge(*args, **kwargs):
        return {'ok': True, 'amount': 1, 'wallet_available': 8, 'tx_id': 'tx-image'}

    audit_events: list[dict] = []
    quota_info = {'billing_note': ''}
    with Patch(router, 'charge_qqma_extra_usage', fake_charge), Patch(router, 'is_system_master', lambda user_id: False):
        ok, reply = router._charge_qqma_extra_usage_for_turn(
            charge_type='image_recognition',
            label='图片识别',
            amount=1,
            scene='private',
            user_id='10001',
            group_id='',
            message_id='m-image-ok',
            quota_info=quota_info,
            audit_events=audit_events,
        )

    assert ok is True
    assert reply is None
    assert quota_info['billing_note'] == '图片识别额外扣除 1 功勋。当前可用功勋 8。'
    assert router.frontend_billing_note_text(quota_info['billing_note']) == ''
    assert audit_events[-1]['event_type'] == 'qqma_image_recognition_extra_charged'


def test_image_generation_detection_uses_manager_tool_names():
    result = {'profile': {'manager_tools': {'tool_names': ['image_generate']}}}
    assert router._qqma_result_used_image_generation(result, '好的喵') is True
    assert router._qqma_result_used_image_generation({'profile': {'manager_tools': {'tool_names': ['memory_search']}}}, '好的喵') is False


def test_router_no_longer_owns_image_generation_keyword_gate():
    assert not hasattr(router, '_looks_like_image_generation_request')
    assert not hasattr(router, '_looks_like_qqma_image_generation_request')
    assert not hasattr(router, '_image_generation_affinity_allowed')


def test_backend_no_longer_owns_image_generation_affinity_gate():
    assert not hasattr(backend, '_looks_like_qqma_image_generation_request')
    assert not hasattr(backend, '_qqma_injected_affinity_image_generation_gate')
    assert not hasattr(backend, 'QQMA_IMAGE_GENERATION_ALLOWED_RELATION_STAGES')


def test_private_affinity_prompt_does_not_inherit_group_image_generation_gate():
    payload = {
        'current_speaker': {'user_id': '10001', 'group_id': 'private'},
        'user_profile_context': {
            'affinity': {
                'level': 'neutral',
                'status': {
                    'level': 'neutral',
                    'stage': '普通',
                    'tone_rule': '普通友好交流',
                },
            },
        },
    }

    prompt = '\n'.join(backend._user_affinity_prompt_lines(payload))

    assert '关系: level=neutral；stage=普通' in prompt
    assert '图片生成关系门槛' not in prompt
    assert 'required_relation_level=best_friend/soulmate' not in prompt


def test_persistent_backend_submits_image_generation_to_qqma_llm(monkeypatch):
    captured = {}

    def fake_run_worker(req, *args):
        captured['message'] = req['message']
        return {
            'reply_suppressed': True,
            'run_id': 'run-image-generation',
            'backend_used': 'fake_worker',
        }

    monkeypatch.setattr(backend, '_run_server_worker', fake_run_worker)
    monkeypatch.setattr(backend, '_run_subprocess_worker', fake_run_worker)
    payload = {
        'message_id': 'm-generate',
        'current_speaker': {'user_id': '10001', 'group_id': '1138387946'},
        'user': {'user_id': '10001'},
        'group': {'group_id': '1138387946'},
        'current_user_message': '帮我画一张Alyx',
        'user_profile_context': {
            'affinity': {
                'status': {'visible_status': '(好感度: 50 | 普通)'},
            },
        },
        'persistent_submit_only': True,
    }

    result = backend.generate_reply_via_persistent_session(payload, 5)

    assert result['backend_used'] == 'fake_worker'
    assert result['reason'] == 'submitted_to_qqma_session'
    assert '【用户好感度】' in captured['message']
    assert '【当前用户消息】\n帮我画一张Alyx' in captured['message']
    assert 'qqma_injected_affinity_image_generation_gate' not in str(result)


if __name__ == '__main__':
    test_extra_usage_dedupes_and_does_not_pollute_daily_access_index()
    test_router_master_bypass_reuses_existing_system_master_gate()
    test_router_non_master_extra_charge_appends_billing_note()
    test_router_image_recognition_extra_charge_is_disabled_without_wallet_call()
    test_router_image_recognition_extra_charge_failure_uses_specific_reply()
    test_router_image_recognition_extra_charge_keeps_backend_note_hidden_frontend()
    test_image_generation_detection_uses_manager_tool_names()
    test_router_no_longer_owns_image_generation_keyword_gate()
    test_backend_no_longer_owns_image_generation_affinity_gate()
    test_private_affinity_prompt_does_not_inherit_group_image_generation_gate()
    print('OK: QQMA image extra merit billing verified')
