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
    with Patch(economy_module, 'is_qqma_access_blocked', lambda user_id: False), \
         Patch(economy_module, 'check_group_level_quota', lambda *args, **kwargs: {'allowed': True, 'quota': 5, 'used': 0, 'level': 20, 'role': 'member'}), \
         Patch(economy_module, 'increment_group_level_usage', lambda *args, **kwargs: calls.append(args) or {'used': 1}):
        decision = economy.qqma_group_access(group_id='g-paid', user_id='10001', content='hello', message_id='m-enabled')
    assert decision['allowed'] is True
    assert calls == [('g-paid', '10001')]
    assert decision['audit_events'][0]['event_type'] == 'group_quota_checked'


def test_private_daily_access_is_owned_by_the_economy_plugin() -> None:
    economy = _plugin([])
    calls: list[dict] = []
    with Patch(economy_module, 'is_qqma_access_blocked', lambda user_id: False), \
         Patch(economy_module, 'is_system_master', lambda user_id: False), \
         Patch(economy_module, 'charge_daily_qqma_access', lambda *args, **kwargs: calls.append({'args': args, 'kwargs': kwargs}) or {'ok': True, 'amount': 0, 'already_unlocked': True, 'access_context': {'wallet_available': 9}}):
        decision = economy.qqma_private_access(user_id='10001', content='私聊问题', message_id='m-private')
    assert decision['allowed'] is True
    assert decision['quota_info']['access_context']['wallet_available'] == 9
    assert calls == [{'args': ('10001', '', 1), 'kwargs': {'quota_info': {}, 'free_accesses': 10}}]
    assert decision['audit_events'][0]['event_type'] == 'private_qqma_daily_access_reused'


def test_router_only_delegates_group_access_and_extra_charging_to_economy_service() -> None:
    calls: list[dict] = []

    class Service:
        def qqma_group_access(self, **kwargs):
            calls.append({'access': kwargs})
            return {'allowed': True, 'quota_info': {'economy_enabled': False}, 'audit_events': []}

        def qqma_extra_usage(self, **kwargs):
            calls.append({'extra': kwargs})
            return {'allowed': True, 'billing_note': '', 'audit_events': []}

    with Patch(router, '_plugin_service', lambda name: Service() if name == 'economy' else None):
        allowed, reply, quota_info = router._handle_group_quota_for_qqma('g1', 'u1', 'chat', 'm1', [])
        extra_allowed, extra_reply = router._charge_qqma_extra_usage_for_turn(
            charge_type='image_generation', label='图片生成', scene='group', user_id='u1',
            group_id='g1', message_id='m2', quota_info={}, audit_events=[],
        )
    assert allowed is True and reply is None and quota_info == {'economy_enabled': False}
    assert extra_allowed is True and extra_reply is None
    assert calls == [
        {'access': {'group_id': 'g1', 'user_id': 'u1', 'content': 'chat', 'message_id': 'm1'}},
        {'extra': {'charge_type': 'image_generation', 'label': '图片生成', 'scene': 'group', 'user_id': 'u1', 'group_id': 'g1', 'message_id': 'm2', 'meta': {}}},
    ]


def test_router_has_no_direct_group_quota_or_extra_wallet_imports() -> None:
    source = (ROOT / 'qq_agent_service' / 'app' / 'router.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.group_level_quota import' not in source
    assert 'charge_qqma_extra_usage(' not in source
    assert 'charge_daily_qqma_access(' not in source
    assert 'check_group_level_quota(' not in source
    assert 'increment_group_level_usage(' not in source


if __name__ == '__main__':
    test_acl_allowed_but_economy_disabled_group_has_zero_economy_effect()
    test_production_economy_config_is_explicit_group_opt_in()
    test_economy_commands_are_inert_in_a_group_outside_the_allowlist()
    test_explicitly_enabled_group_retains_quota_increment()
    test_private_daily_access_is_owned_by_the_economy_plugin()
    test_router_only_delegates_group_access_and_extra_charging_to_economy_service()
    test_router_has_no_direct_group_quota_or_extra_wallet_imports()
    print('OK: economy QQMA group scope verified')
