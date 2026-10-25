#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.economy import plugin as economy_module
from plugins.economy.plugin import EconomyPlugin
from qqa_core import PluginRuntime
from qqa_plugin_sdk import PluginContext
from qq_agent_service.app import router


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


def _plugin(groups: list[str]) -> EconomyPlugin:
    return EconomyPlugin({
        'scope': {'default': 'disabled', 'enabled_groups': groups, 'disabled_groups': []},
        'qqma_access': {
            'group_level_quota': {'enabled': True, 'default_daily_quota': 5, 'reset_timezone': 'Asia/Shanghai'},
            'extra_usage': {'image_recognition_cost': 0, 'image_generation_cost': 1},
        },
    })


def test_acl_allowed_but_economy_disabled_group_has_zero_economy_effect() -> None:
    economy = _plugin([])
    blocked = '1149589927'
    with Patch(economy_module, 'check_group_level_quota', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('disabled group must not check quota'))), \
         Patch(economy_module, 'increment_group_level_usage', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('disabled group must not increment quota'))), \
         Patch(economy_module, 'charge_daily_qqma_access', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('disabled group must not charge daily access'))), \
         Patch(economy_module, 'charge_qqma_extra_usage', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('disabled group must not charge image usage'))):
        access = economy.qqma_group_access(group_id=blocked, user_id='10001', content='hello', message_id='m-disabled')
        extra = economy.qqma_extra_usage(charge_type='image_generation', label='图片生成', scene='group', user_id='10001', group_id=blocked, message_id='m-image')
    assert access['allowed'] is True
    assert access['quota_info']['economy_enabled'] is False
    assert access['audit_events'][0]['event_type'] == 'economy_qqma_group_scope_bypassed'
    assert extra['allowed'] is True
    assert extra['billing_note'] == ''
    assert extra['audit_events'][0]['event_type'] == 'economy_qqma_extra_scope_bypassed'


def test_production_economy_config_is_explicit_group_opt_in() -> None:
    runtime = PluginRuntime(config_path=ROOT / 'qq_agent_service' / 'config' / 'plugins.yaml')
    economy = runtime.get_service('economy')
    assert isinstance(economy, EconomyPlugin)
    assert economy.group_enabled('1149589927') is False
    assert economy.config['scope']['default'] == 'disabled'
    assert economy.config['scope']['enabled_groups'] == []
    assert economy.config['qqma_access']['private_daily_free_accesses'] == 10
    service_config = (ROOT / 'qq_agent_service' / 'config' / 'config.yaml').read_text(encoding='utf-8')
    assert '\ngroup_level_quota:' not in service_config


def test_economy_commands_are_inert_in_a_group_outside_the_allowlist() -> None:
    economy = _plugin([])
    result = economy.on_message(PluginContext(content='我的功勋', scene='group', group_id='1149589927', user_id='10001', message_id='m-command'))
    assert result.reason == 'group_not_enabled'


def test_explicitly_enabled_group_retains_quota_increment() -> None:
    economy = _plugin(['g-paid'])
    calls: list[tuple] = []
    with Patch(economy_module, 'check_group_level_quota', lambda *args, **kwargs: {'allowed': True, 'quota': 5, 'used': 0, 'level': 20, 'role': 'member'}), \
         Patch(economy_module, 'increment_group_level_usage', lambda *args, **kwargs: calls.append(args) or {'used': 1}):
        decision = economy.qqma_group_access(group_id='g-paid', user_id='10001', content='hello', message_id='m-enabled')
    assert decision['allowed'] is True
    assert calls == [('g-paid', '10001')]
    assert decision['audit_events'][0]['event_type'] == 'group_quota_checked'


def test_private_daily_access_is_owned_by_the_economy_plugin() -> None:
    economy = _plugin([])
    calls: list[dict] = []
    with Patch(economy_module, 'is_system_master', lambda user_id: False), \
         Patch(economy_module, 'charge_daily_qqma_access', lambda *args, **kwargs: calls.append({'args': args, 'kwargs': kwargs}) or {'ok': True, 'amount': 0, 'already_unlocked': True, 'access_context': {'wallet_available': 9}}):
        decision = economy.qqma_private_access(user_id='10001', content='私聊问题', message_id='m-private')
    assert decision['allowed'] is True
    assert decision['quota_info']['access_context']['wallet_available'] == 9
    assert calls == [{'args': ('10001', '', 1), 'kwargs': {'quota_info': {}, 'free_accesses': 10}}]
    assert decision['audit_events'][0]['event_type'] == 'private_qqma_daily_access_reused'


def test_router_only_delegates_group_access_and_extra_charging_to_economy_service() -> None:
    calls: list[dict] = []

    def route_named(name, _content, context):
        assert name == 'economy'
        operation = context['_qqa_internal_operation']
        payload = context['_qqa_internal_payload']
        calls.append({'operation': operation, 'payload': payload})
        decision = {'allowed': True, 'audit_events': []}
        if operation == 'economy.qqma_group_access.v1':
            decision['quota_info'] = {'economy_enabled': False}
        else:
            decision['billing_note'] = ''
        return {'handled': True, 'decision': decision}

    with Patch(router, '_route_named_plugin', route_named):
        allowed, reply, quota_info = router._handle_group_quota_for_qqma('g1', 'u1', 'chat', 'm1', [])
        extra_allowed, extra_reply = router._charge_qqma_extra_usage_for_turn(
            charge_type='image_generation', label='图片生成', scene='group', user_id='u1',
            group_id='g1', message_id='m2', quota_info={}, audit_events=[],
        )
    assert allowed is True and reply is None and quota_info == {'economy_enabled': False}
    assert extra_allowed is True and extra_reply is None
    assert calls == [
        {'operation': 'economy.qqma_group_access.v1', 'payload': {'group_id': 'g1', 'user_id': 'u1', 'content': 'chat', 'message_id': 'm1'}},
        {'operation': 'economy.qqma_extra_usage.v1', 'payload': {'charge_type': 'image_generation', 'label': '图片生成', 'scene': 'group', 'user_id': 'u1', 'group_id': 'g1', 'message_id': 'm2', 'meta': {}}},
    ]


def test_economy_plugin_exposes_all_qqma_operations_through_internal_context() -> None:
    economy = _plugin([])
    calls: list[tuple[str, dict]] = []
    economy.qqma_group_access = lambda **kwargs: calls.append(('group', kwargs)) or {'allowed': True, 'audit_events': []}
    economy.qqma_private_access = lambda **kwargs: calls.append(('private', kwargs)) or {'allowed': True, 'audit_events': []}
    economy.qqma_extra_usage = lambda **kwargs: calls.append(('extra', kwargs)) or {'allowed': True, 'audit_events': []}
    economy.qqma_private_access_context = lambda **kwargs: calls.append(('context', kwargs)) or {'wallet_available': 8}
    for operation, payload in (
        ('economy.qqma_group_access.v1', {'group_id': 'g1', 'user_id': 'u1', 'content': 'group', 'message_id': 'm1'}),
        ('economy.qqma_private_access.v1', {'user_id': 'u1', 'content': 'private', 'message_id': 'm2'}),
        ('economy.qqma_extra_usage.v1', {'charge_type': 'image_generation', 'label': '图片生成', 'scene': 'group', 'user_id': 'u1', 'group_id': 'g1', 'message_id': 'm3', 'meta': {'kind': 'test'}}),
        ('economy.qqma_private_access_context.v1', {'user_id': 'u1'}),
    ):
        result = economy.on_message(PluginContext(content='', extras={'_qqa_internal_operation': operation, '_qqa_internal_payload': payload}))
        legacy = result.to_legacy()
        assert isinstance(legacy, dict) and legacy['economy_operation'] == operation and isinstance(legacy['decision'], dict)
    assert calls == [
        ('group', {'group_id': 'g1', 'user_id': 'u1', 'content': 'group', 'message_id': 'm1'}),
        ('private', {'user_id': 'u1', 'content': 'private', 'message_id': 'm2'}),
        ('extra', {'charge_type': 'image_generation', 'label': '图片生成', 'scene': 'group', 'user_id': 'u1', 'group_id': 'g1', 'message_id': 'm3', 'meta': {'kind': 'test'}}),
        ('context', {'user_id': 'u1'}),
    ]


def test_router_preserves_economy_unavailable_bypasses() -> None:
    events: list[dict] = []
    with Patch(router, '_route_named_plugin', lambda *_args, **_kwargs: None):
        allowed, reply, quota_info = router._handle_group_quota_for_qqma('g1', 'u1', 'chat', 'm1', events)
        extra_allowed, extra_reply = router._charge_qqma_extra_usage_for_turn(
            charge_type='image_generation', label='图片生成', scene='group', user_id='u1',
            group_id='g1', message_id='m2', quota_info={}, audit_events=events,
        )
        private_allowed, private_reply, private_quota = router._handle_private_qqma_access('u1', 'chat', 'm3', events)
        context = router._request_plugin_decision('economy', 'economy.qqma_private_access_context.v1', {'user_id': 'u1'})
    assert (allowed, reply, quota_info) == (True, None, {'economy_enabled': False, 'service_unavailable': True})
    assert (extra_allowed, extra_reply) == (True, None)
    assert (private_allowed, private_reply, private_quota) == (True, None, {'economy_enabled': False, 'service_unavailable': True})
    assert context is None
    assert [item['event_type'] for item in events] == [
        'economy_qqma_group_service_unavailable_bypassed',
        'economy_qqma_extra_service_unavailable_bypassed',
        'economy_qqma_private_service_unavailable_bypassed',
    ]


def test_router_has_no_direct_group_quota_or_extra_wallet_imports() -> None:
    source = (ROOT / 'qq_agent_service' / 'app' / 'router.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.group_level_quota import' not in source
    assert 'charge_qqma_extra_usage(' not in source
    assert 'charge_daily_qqma_access(' not in source
    assert 'check_group_level_quota(' not in source
    assert 'increment_group_level_usage(' not in source
    assert "_plugin_service('economy')" not in source
    assert 'qqma_group_access(' not in source
    assert 'qqma_private_access(' not in source
    assert 'qqma_extra_usage(' not in source
    assert 'qqma_private_access_context(' not in source


if __name__ == '__main__':
    test_acl_allowed_but_economy_disabled_group_has_zero_economy_effect()
    test_production_economy_config_is_explicit_group_opt_in()
    test_economy_commands_are_inert_in_a_group_outside_the_allowlist()
    test_explicitly_enabled_group_retains_quota_increment()
    test_private_daily_access_is_owned_by_the_economy_plugin()
    test_router_only_delegates_group_access_and_extra_charging_to_economy_service()
    test_economy_plugin_exposes_all_qqma_operations_through_internal_context()
    test_router_preserves_economy_unavailable_bypasses()
    test_router_has_no_direct_group_quota_or_extra_wallet_imports()
    print('OK: economy QQMA group scope verified')
