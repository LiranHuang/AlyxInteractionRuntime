#!/usr/bin/env python3
from __future__ import annotations

import tempfile
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alyx_interaction_runtime.app import openclaw_persistent_backend as backend
from alyx_interaction_runtime.app import router
from alyx_interaction_runtime.app.router import _append_delivery_effect
from plugins.economy import plugin as economy_plugin
from plugins.economy import qqma_quota_overage as quota_overage
from alyx_plugin_sdk import PluginContext, PluginServices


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
        Patch(quota_overage, 'beijing_date_str', lambda: '2026-07-20'),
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
        with patches[0], patches[1], patches[2], patches[3], patches[4], Patch(quota_overage, 'fund_receive_user', fake_fund_receive_user):
            first = quota_overage.charge_qqma_extra_usage('10001', 'g1', 'image_recognition', 'm1')
            duplicate = quota_overage.charge_qqma_extra_usage('10001', 'g1', 'image_recognition', 'm1')
            access = quota_overage.charge_daily_qqma_access('10001', 'g1', quota_info={'date': '2026-07-20'})

    assert first['ok'] is True and first['amount'] == 1
    assert duplicate['ok'] is True and duplicate['amount'] == 0 and duplicate['already_unlocked'] is True
    assert access['ok'] is True and access['access_index'] == 1
    assert [item['tx_type'] for item in calls] == ['qqma_image_recognition_extra', 'qqma_daily_access']


def _economy_for_extra_usage(*, image_recognition_cost: int = 0, image_generation_cost: int = 1, system_master: bool = False):
    return economy_plugin.EconomyPlugin(config={
        'scope': {'default': 'disabled', 'enabled_groups': ['g1']},
        'qqma_access': {'extra_usage': {
            'image_recognition_cost': image_recognition_cost,
            'image_generation_cost': image_generation_cost,
        }},
    }, services=PluginServices(framework=SimpleNamespace(is_system_master=lambda _user_id: system_master)))


def test_economy_master_bypass_never_calls_wallet():
    economy = _economy_for_extra_usage(system_master=True)
    calls: list[dict] = []
    with Patch(
        economy_plugin, 'charge_qqma_extra_usage', lambda *args, **kwargs: calls.append({'args': args, 'kwargs': kwargs})
    ):
        decision = economy.qqma_extra_usage(
            charge_type='image_generation', label='图片生成', scene='group',
            user_id='534612161', group_id='g1', message_id='m-master',
        )

    assert decision['outcome'] == 'allow' and decision['delivery_effect'] is None
    assert calls == []
    assert decision['audit_events'][0]['event_type'] == 'qqma_image_generation_extra_master_bypassed'


def test_economy_non_master_extra_charge_produces_billing_note():
    economy = _economy_for_extra_usage()
    with Patch(
        economy_plugin, 'charge_qqma_extra_usage',
        lambda *args, **kwargs: {'ok': True, 'amount': 1, 'wallet_available': 8, 'tx_id': 'tx-extra'},
    ):
        decision = economy.qqma_extra_usage(
            charge_type='image_generation', label='图片生成', scene='private',
            user_id='10001', group_id='', message_id='m-gen',
        )

    assert decision['outcome'] == 'allow'
    assert decision['delivery_effect'] == {'text': '图片生成额外扣除 1 功勋。当前可用功勋 8。', 'recipient_user_id': '10001', 'confirmed_primary_only': True}
    assert decision['audit_events'][0]['event_type'] == 'qqma_image_generation_extra_charged'


def test_economy_zero_cost_recognition_never_calls_wallet():
    economy = _economy_for_extra_usage(image_recognition_cost=0)
    with Patch(economy_plugin, 'charge_qqma_extra_usage', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('zero cost must not charge'))):
        decision = economy.qqma_extra_usage(
            charge_type='image_recognition', label='图片识别', scene='private',
            user_id='10001', group_id='', message_id='m-image-disabled',
        )

    assert decision['outcome'] == 'allow' and decision['delivery_effect'] is None
    assert decision['audit_events'][0]['event_type'] == 'qqma_image_recognition_extra_charge_disabled'


def test_economy_insufficient_extra_usage_preserves_private_reply_contract():
    economy = _economy_for_extra_usage(image_recognition_cost=1)
    with Patch(
        economy_plugin, 'charge_qqma_extra_usage',
        lambda *args, **kwargs: {'ok': False, 'error': 'insufficient_funds', 'access_context': {'wallet_available': 0}},
    ):
        decision = economy.qqma_extra_usage(
            charge_type='image_recognition', label='图片识别', scene='private',
            user_id='10001', group_id='', message_id='m-image',
        )

    assert decision['outcome'] == 'deny'
    assert '图片识别需要 1 功勋' in decision['reply']
    assert '解锁本轮 5 次对话' not in decision['reply']
    assert '回复#返回主菜单' in decision['reply']
    assert decision['audit_events'][0]['event_type'] == 'qqma_image_recognition_extra_charge_failed'


def test_router_carries_plugin_delivery_effect_after_usage_decision():
    delivery_state = {'prompt_context': {}, 'delivery_effect': None}
    audit_events: list[dict] = []
    decision = {
        'outcome': 'allow', 'reply': '', 'prompt_context': {},
        'delivery_effect': {'text': '图片识别额外扣除 1 功勋。当前可用功勋 8。', 'recipient_user_id': '10001', 'confirmed_primary_only': True},
        'audit_events': [{'event_type': 'qqma_image_recognition_extra_charged', 'payload': {}}],
    }
    with Patch(router, '_resolve_qqma_turn_entitlement', lambda *_args, **_kwargs: decision):
        allowed, reply, delivery_state = router._apply_qqma_turn_entitlement(
            phase='usage', usage_kind='image_input', scene='private',
            user_id='10001', group_id='', content='image', message_id='m-image-ok', delivery_state=delivery_state, audit_events=audit_events,
        )

    assert (allowed, reply) == (True, None)
    assert delivery_state['delivery_effect']['text'] == '图片识别额外扣除 1 功勋。当前可用功勋 8。'
    assert audit_events[-1]['event_type'] == 'qqma_image_recognition_extra_charged'


def test_async_delivery_effect_requires_confirmed_recipient_match():
    effect = {'text': '图片生成额外扣除 1 功勋。', 'recipient_user_id': '10001', 'confirmed_primary_only': True}
    assert _append_delivery_effect('完成喵', effect, '10001') == '完成喵\n（图片生成额外扣除 1 功勋。）'
    assert _append_delivery_effect('完成喵', effect, 'other') == '完成喵'
    assert _append_delivery_effect('完成喵', {**effect, 'confirmed_primary_only': False}, '10001') == '完成喵'


def test_image_generation_detection_uses_manager_tool_names():
    detect = economy_plugin._model_result_used_image_generation
    assert detect({'tool_names': ['image_generate'], 'reply': '好的喵'}) is True
    assert detect({'tool_names': ['memory_search'], 'reply': '好的喵'}) is False
    assert detect({'reply': 'MEDIA:/assets/generated/example.png'}) is True
    assert not hasattr(router, '_qqma_result_used_image_generation')


def test_model_result_charging_is_plugin_owned_and_scope_limited():
    economy = _economy_for_extra_usage()
    calls = []
    def charge(*args, **kwargs):
        calls.append((args, kwargs))
        return {'ok': True, 'amount': 1, 'wallet_available': 8, 'tx_id': 'tx-extra'}
    def invoke(group, facts):
        payload = {'phase': 'model_result', 'scene': 'group', 'group_id': group, 'user_id': '10001', 'message_id': 'm1', 'usage_facts': facts}
        context = PluginContext(content='', extras={'_alyx_internal_operation': economy_plugin.QQMA_TURN_ENTITLEMENT_OPERATION, '_alyx_internal_payload': payload})
        return economy.on_message(context).to_legacy()['decision']
    with Patch(economy_plugin, 'charge_qqma_extra_usage', charge):
        assert invoke('g1', {'tool_names': ['memory_search']})['outcome'] == 'allow'
        assert invoke('other', {'tool_names': ['image_generate']})['outcome'] == 'allow'
        assert calls == []
        assert invoke('g1', {'tool_names': ['image_generate'], 'task_type': 'chat'})['outcome'] == 'allow'
        assert len(calls) == 1 and calls[0][1]['meta']['task_type'] == 'chat'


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

    from plugins.persona_progression.plugin import PersonaProgressionPlugin, QQMA_PROMPT_FRAGMENTS_OPERATION
    from alyx_plugin_sdk import PluginContext

    decision = PersonaProgressionPlugin().on_message(PluginContext.from_legacy('', {
        '_alyx_internal_operation': QQMA_PROMPT_FRAGMENTS_OPERATION,
        '_alyx_internal_payload': {
            'task_type': 'chat',
            'current_text': '',
            'user_profile_context': payload['user_profile_context'],
        },
    })).payload['decision']
    relationship = next((item for item in decision['fragments'] if item.get('slot') == 'relationship'), {})
    prompt = '\n'.join(relationship.get('lines') or [])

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

    # The router collects the persona-owned fragments before calling the backend.
    from plugins.persona_progression.plugin import PersonaProgressionPlugin, QQMA_PROMPT_FRAGMENTS_OPERATION
    fragment_payload = {
        'task_type': 'chat', 'user_id': '10001', 'group_id': '1138387946',
        'identity_augmentation': {'user_id': '10001', 'augmentation': payload['user_profile_context']},
    }
    decision = PersonaProgressionPlugin().on_message(PluginContext.from_legacy('', {
        '_alyx_internal_operation': QQMA_PROMPT_FRAGMENTS_OPERATION,
        '_alyx_internal_payload': fragment_payload,
    })).payload['decision']
    payload['plugin_prompt_fragments'] = [
        {**fragment, 'owner': 'persona_progression', 'manifest_position': 0}
        for fragment in decision['fragments']
    ]

    result = backend.generate_reply_via_persistent_session(payload, 5)

    assert result['backend_used'] == 'fake_worker'
    assert result['reason'] == 'submitted_to_qqma_session'
    assert '【用户好感度】' in captured['message']
    assert '【当前用户消息】\n帮我画一张Alyx' in captured['message']
    assert 'qqma_injected_affinity_image_generation_gate' not in str(result)


if __name__ == '__main__':
    test_extra_usage_dedupes_and_does_not_pollute_daily_access_index()
    test_economy_master_bypass_never_calls_wallet()
    test_economy_non_master_extra_charge_produces_billing_note()
    test_economy_zero_cost_recognition_never_calls_wallet()
    test_economy_insufficient_extra_usage_preserves_private_reply_contract()
    test_router_carries_plugin_delivery_effect_after_usage_decision()
    test_async_delivery_effect_requires_confirmed_recipient_match()
    test_image_generation_detection_uses_manager_tool_names()
    test_router_no_longer_owns_image_generation_keyword_gate()
    test_backend_no_longer_owns_image_generation_affinity_gate()
    test_private_affinity_prompt_does_not_inherit_group_image_generation_gate()
    print('OK: QQMA image extra merit billing verified')
