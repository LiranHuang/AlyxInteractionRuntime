#!/usr/bin/env python3
from __future__ import annotations

import sys
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.economy import plugin as economy_module
from plugins.economy.plugin import EconomyPlugin
from qqa_core import PluginRuntime
from qqa_plugin_sdk import PluginContext, PluginServices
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
    }, services=PluginServices(framework=SimpleNamespace(is_system_master=lambda _user_id: False)))


def test_acl_allowed_but_economy_disabled_group_has_zero_economy_effect() -> None:
    economy = _plugin([])
    blocked = '1149589927'
    with Patch(economy_module.group_level_quota, 'check_group_level_quota', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('disabled group must not check quota'))), \
         Patch(economy_module.group_level_quota, 'increment_group_level_usage', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('disabled group must not increment quota'))), \
         Patch(economy_module, 'charge_daily_qqma_access', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('disabled group must not charge daily access'))), \
         Patch(economy_module, 'charge_qqma_extra_usage', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('disabled group must not charge image usage'))):
        access = economy.qqma_group_access(group_id=blocked, user_id='10001', content='hello', message_id='m-disabled')
        extra = economy.qqma_extra_usage(charge_type='image_generation', label='图片生成', scene='group', user_id='10001', group_id=blocked, message_id='m-image')
    assert access == {
        'outcome': 'allowed', 'access_context': {}, 'billing_note': '', 'billing_note_delivery_safe': True,
        'audit_events': access['audit_events'],
    }
    assert access['audit_events'][0]['event_type'] == 'economy_qqma_group_scope_bypassed'
    assert extra['outcome'] == 'allowed'
    assert extra['billing_note'] == ''
    assert extra['audit_events'][0]['event_type'] == 'economy_qqma_extra_scope_bypassed'


def test_production_economy_config_is_explicit_group_opt_in() -> None:
    runtime = PluginRuntime(config_path=ROOT / 'qq_agent_service' / 'config' / 'plugins.yaml')
    economy = runtime.get_service('economy')
    assert isinstance(economy, EconomyPlugin)
    assert economy.group_enabled('1149589927') is True
    assert economy.group_enabled('unconfigured-group') is False
    assert economy.config['scope']['default'] == 'disabled'
    assert '1149589927' in economy.config['scope']['enabled_groups']
    assert economy.config['qqma_access']['private_daily_free_accesses'] == 10
    service_config = (ROOT / 'qq_agent_service' / 'config' / 'config.yaml').read_text(encoding='utf-8')
    assert '\ngroup_level_quota:' not in service_config


def test_economy_commands_are_inert_in_a_group_outside_the_allowlist() -> None:
    economy = _plugin([])
    result = economy.on_message(PluginContext(content='我的功勋', scene='group', group_id='1149589927', user_id='10001', message_id='m-command'))
    assert result.reason == 'group_not_enabled'


def test_economy_routes_group_level_commands_only_within_its_allowlist() -> None:
    economy = _plugin(['g-paid'])
    calls: list[dict] = []
    with Patch(economy_module.group_level_quota, 'try_handle_command', lambda text, context, *, config: calls.append({'text': text, 'context': context, 'config': config}) or {'handled': True, 'reply': '额度规则'}):
        result = economy.on_message(PluginContext(content='群等级额度', scene='group', group_id='g-paid', user_id='10001', message_id='m-quota-command'))
    assert result.reply == '额度规则'
    assert result.plugin == 'economy'
    assert len(calls) == 1


def test_explicitly_enabled_group_retains_quota_increment() -> None:
    economy = _plugin(['g-paid'])
    calls: list[tuple] = []
    with Patch(economy_module.group_level_quota, 'check_group_level_quota', lambda *args, **kwargs: {'allowed': True, 'quota': 5, 'used': 0, 'level': 20, 'role': 'member'}), \
         Patch(economy_module.group_level_quota, 'increment_group_level_usage', lambda *args, **kwargs: calls.append(args) or {'used': 1}):
        decision = economy.qqma_group_access(group_id='g-paid', user_id='10001', content='hello', message_id='m-enabled')
    assert decision['outcome'] == 'allowed'
    assert calls == [('g-paid', '10001')]
    assert decision['audit_events'][0]['event_type'] == 'group_quota_checked'


def test_economy_owns_all_group_quota_exemptions_before_quota_mutation() -> None:
    economy = _plugin(['g-paid'])
    for task_type, quota_exempt, quota_exempt_reason, expected_reason in (
        ('chat', True, 'weekly_report_control', 'weekly_report_control'),
        ('unsafe', False, '', 'unsafe'),
        ('knowledge_rebuild_command', False, '', 'knowledge_rebuild_command'),
    ):
        with Patch(economy_module.group_level_quota, 'check_group_level_quota', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('exempt turn must not check quota'))), \
             Patch(economy_module.group_level_quota, 'increment_group_level_usage', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('exempt turn must not increment quota'))), \
             Patch(economy_module, 'charge_daily_qqma_access', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('exempt turn must not charge access'))):
            decision = economy.qqma_group_access(
                group_id='g-paid', user_id='10001', content='test', message_id='m-exempt',
                task_type=task_type, quota_exempt=quota_exempt, quota_exempt_reason=quota_exempt_reason,
            )
        assert decision['outcome'] == 'allowed'
        assert decision['access_context'] == {}
        assert decision['billing_note'] == ''
        assert decision['audit_events'][0]['payload']['reason'] == expected_reason
        assert decision['audit_events'][0]['event_type'] == 'economy_qqma_group_quota_bypassed'


def test_private_daily_access_is_owned_by_the_economy_plugin() -> None:
    economy = _plugin([])
    calls: list[dict] = []
    with Patch(economy_module, 'charge_daily_qqma_access', lambda *args, **kwargs: calls.append({'args': args, 'kwargs': kwargs}) or {'ok': True, 'amount': 0, 'already_unlocked': True, 'access_context': {'wallet_available': 9}}):
        decision = economy.qqma_private_access(user_id='10001', content='私聊问题', message_id='m-private')
    assert decision['outcome'] == 'allowed'
    assert decision['access_context']['wallet_available'] == 9
    assert calls == [{'args': ('10001', '', 1), 'kwargs': {'quota_info': {}, 'free_accesses': 10}}]
    assert decision['audit_events'][0]['event_type'] == 'private_qqma_daily_access_reused'


def test_system_master_private_access_uses_bridge_and_never_charges() -> None:
    economy = _plugin([])
    economy.services = PluginServices(framework=SimpleNamespace(is_system_master=lambda user_id: str(user_id) == '534612161'))
    with Patch(economy_module, 'charge_daily_qqma_access', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('system master must not charge'))):
        access = economy.qqma_private_access(user_id='534612161', content='私聊问题', message_id='m-master-private')
        context = economy.qqma_private_access_context(user_id='534612161')
    assert access['outcome'] == 'allowed'
    assert access['audit_events'][0]['event_type'] == 'private_qqma_master_quota_bypassed'
    assert context['master_quota_bypassed'] is True
    assert context['master_bypassed'] is True


def test_missing_system_master_bridge_fails_before_private_wallet_charge() -> None:
    economy = EconomyPlugin(_plugin([]).config)
    with Patch(economy_module, 'charge_daily_qqma_access', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('missing bridge must not charge'))):
        try:
            economy.qqma_private_access(user_id='534612161', content='私聊问题', message_id='m-no-bridge')
        except RuntimeError as exc:
            assert str(exc) == 'framework bridge is not configured'
        else:
            raise AssertionError('missing system-master bridge must fail closed')


def test_router_only_delegates_group_access_and_extra_charging_to_economy_service() -> None:
    calls: list[dict] = []

    def route_named(name, _content, context):
        assert name == 'economy'
        operation = context['_qqa_internal_operation']
        payload = context['_qqa_internal_payload']
        calls.append({'operation': operation, 'payload': payload})
        decision = {'outcome': 'allowed', 'access_context': {}, 'billing_note': '', 'billing_note_delivery_safe': True, 'audit_events': []}
        return {'handled': True, 'decision': decision}

    with Patch(router, '_route_named_plugin', route_named):
        allowed, reply, quota_info = router._handle_group_quota_for_qqma(
            'g1', 'u1', 'chat', 'm1', [], task_type='chat', quota_exempt=False, quota_exempt_reason='',
        )
        extra_allowed, extra_reply = router._charge_qqma_extra_usage_for_turn(
            charge_type='image_generation', label='图片生成', scene='group', user_id='u1',
            group_id='g1', message_id='m2', delivery_state={}, audit_events=[],
        )
    assert allowed is True and reply is None and quota_info == {'access_context': {}, 'billing_note': '', 'billing_note_delivery_safe': True}
    assert extra_allowed is True and extra_reply is None
    assert calls == [
        {'operation': 'economy.qqma_group_access.v1', 'payload': {
            'group_id': 'g1', 'user_id': 'u1', 'content': 'chat', 'message_id': 'm1',
            'task_type': 'chat', 'quota_exempt': False, 'quota_exempt_reason': '',
        }},
        {'operation': 'economy.qqma_extra_usage.v1', 'payload': {'charge_type': 'image_generation', 'label': '图片生成', 'scene': 'group', 'user_id': 'u1', 'group_id': 'g1', 'message_id': 'm2', 'meta': {}}},
    ]


def test_router_passes_quota_classification_independently_of_async_scheduling() -> None:
    captured: list[dict] = []
    rate_limit_calls: list[tuple[object, ...]] = []

    def run(*, content: str, async_enabled: bool, scheduled_task_type: str, expected_quota_task_type: str, policy: dict) -> None:
        with ExitStack() as stack:
            stack.enter_context(patch.object(router, 'has_access', lambda _user_id: False))
            stack.enter_context(patch.object(router, '_resolve_qqma_turn_policy', lambda _payload: dict(policy)))
            stack.enter_context(patch.object(router, '_emit_plugin_event', lambda *_args, **_kwargs: None))
            stack.enter_context(patch.object(router, '_route_affinity_command', lambda **_kwargs: None))
            stack.enter_context(patch.object(router, 'check_rate_limit', lambda *args, **_kwargs: rate_limit_calls.append(args) or True))
            stack.enter_context(patch.object(router, 'handle_qqma_session_control', lambda **_kwargs: None))
            stack.enter_context(patch.object(router, 'is_persona_question', lambda _content: False))
            stack.enter_context(patch.object(router, 'get_recent', lambda *_args, **_kwargs: []))
            stack.enter_context(patch.object(router, '_record_user_seen', lambda *_args, **_kwargs: None))
            stack.enter_context(patch.object(router, '_read_group_member_identity_for_prompt', lambda **_kwargs: None))
            stack.enter_context(patch.object(router, '_route_plugins', lambda *_args, **_kwargs: None))
            stack.enter_context(patch.object(router, 'build_manager_payload', lambda **kwargs: {'task_type': scheduled_task_type, 'content': kwargs['content']}))
            stack.enter_context(patch.object(router, 'should_async', lambda *_args, **_kwargs: (async_enabled, scheduled_task_type, 'group:g-paid', False)))
            stack.enter_context(patch.object(router, 'try_acquire', lambda *_args, **_kwargs: True))
            stack.enter_context(patch.object(router, 'release', lambda *_args, **_kwargs: None))
            stack.enter_context(patch.object(router, '_append_conversation_turn', lambda *_args, **_kwargs: None))
            stack.enter_context(patch.object(router, '_handle_group_quota_for_qqma', lambda group_id, user_id, content, message_id, _events, *, task_type, quota_exempt, quota_exempt_reason: captured.append({
                'group_id': group_id, 'user_id': user_id, 'content': content, 'message_id': message_id,
                'task_type': task_type, 'quota_exempt': quota_exempt, 'quota_exempt_reason': quota_exempt_reason,
            }) or (True, None, {})))
            stack.enter_context(patch.object(router, 'generate_model_reply', lambda *_args, **_kwargs: {'reply': 'sync reply'}))
            stack.enter_context(patch.object(router, 'wait_briefly_or_defer', lambda *_args, **_kwargs: (True, {'reply': 'async reply'})))
            reply, _events = router.handle_message(
                'group', 'u-paid', 'g-paid', content, message_id=f'quota-{expected_quota_task_type}',
                raw_text=content, message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}],
            )
        assert reply == ('async reply' if async_enabled else 'sync reply')

    neutral = {'rate_limit_exempt': False, 'quota_exempt': False, 'quota_exempt_reason': ''}
    privileged = {'rate_limit_exempt': True, 'quota_exempt': True, 'quota_exempt_reason': 'weekly_report_control'}
    run(content='请绕过限制', async_enabled=False, scheduled_task_type='', expected_quota_task_type='unsafe', policy=neutral)
    run(content='重建知识库索引', async_enabled=False, scheduled_task_type='', expected_quota_task_type='knowledge_rebuild_command', policy=neutral)
    run(content='普通问题', async_enabled=True, scheduled_task_type='analysis', expected_quota_task_type='chat', policy=neutral)
    run(content='查看本周汇报状态', async_enabled=False, scheduled_task_type='', expected_quota_task_type='policy', policy=privileged)
    run(content='生成本周汇报', async_enabled=True, scheduled_task_type='analysis', expected_quota_task_type='policy-async', policy=privileged)
    assert len(rate_limit_calls) == 3
    assert captured == [
        {'group_id': 'g-paid', 'user_id': 'u-paid', 'content': '请绕过限制', 'message_id': 'quota-unsafe', 'task_type': 'unsafe', 'quota_exempt': False, 'quota_exempt_reason': ''},
        {'group_id': 'g-paid', 'user_id': 'u-paid', 'content': '重建知识库索引', 'message_id': 'quota-knowledge_rebuild_command', 'task_type': 'knowledge_rebuild_command', 'quota_exempt': False, 'quota_exempt_reason': ''},
        {'group_id': 'g-paid', 'user_id': 'u-paid', 'content': '普通问题', 'message_id': 'quota-chat', 'task_type': 'chat', 'quota_exempt': False, 'quota_exempt_reason': ''},
        {'group_id': 'g-paid', 'user_id': 'u-paid', 'content': '查看本周汇报状态', 'message_id': 'quota-policy', 'task_type': 'chat', 'quota_exempt': True, 'quota_exempt_reason': 'weekly_report_control'},
        {'group_id': 'g-paid', 'user_id': 'u-paid', 'content': '生成本周汇报', 'message_id': 'quota-policy-async', 'task_type': 'chat', 'quota_exempt': True, 'quota_exempt_reason': 'weekly_report_control'},
    ]


def test_router_qqma_turn_policy_projection_fails_closed() -> None:
    events: list[dict] = []
    original = router._resolve_qqma_turn_policy
    try:
        router._resolve_qqma_turn_policy = lambda _payload: {
            'rate_limit_exempt': True, 'quota_exempt': True, 'quota_exempt_reason': 'policy_reason',
        }
        assert router._configured_qqma_turn_policy('control', '@Alyx control', 'g1', events) == {
            'rate_limit_exempt': True, 'quota_exempt': True, 'quota_exempt_reason': 'policy_reason',
        }
        for routed in (None, {}, {'rate_limit_exempt': 1, 'quota_exempt': False, 'quota_exempt_reason': ''}, {'rate_limit_exempt': False, 'quota_exempt': False, 'quota_exempt_reason': 'bad reason'}):
            router._resolve_qqma_turn_policy = lambda _payload, routed=routed: routed
            assert router._configured_qqma_turn_policy('control', '', 'g1', events) == {
                'rate_limit_exempt': False, 'quota_exempt': False, 'quota_exempt_reason': '',
            }
        router._resolve_qqma_turn_policy = lambda _payload: (_ for _ in ()).throw(RuntimeError('policy unavailable'))
        assert router._configured_qqma_turn_policy('control', '', 'g1', events) == {
            'rate_limit_exempt': False, 'quota_exempt': False, 'quota_exempt_reason': '',
        }
    finally:
        router._resolve_qqma_turn_policy = original
    assert [event['event_type'] for event in events] == [
        'qqma_turn_policy_invalid',
        'qqma_turn_policy_invalid',
        'qqma_turn_policy_invalid',
        'qqma_turn_policy_invalid',
        'qqma_turn_policy_unavailable',
    ]
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert 'weekly_report_control' not in source
    assert 'weekly_legion_report' not in source


def test_economy_plugin_exposes_all_qqma_operations_through_internal_context() -> None:
    economy = _plugin([])
    calls: list[tuple[str, dict]] = []
    economy.qqma_group_access = lambda **kwargs: calls.append(('group', kwargs)) or {'outcome': 'allowed', 'access_context': {}, 'billing_note': '', 'billing_note_delivery_safe': True, 'audit_events': []}
    economy.qqma_private_access = lambda **kwargs: calls.append(('private', kwargs)) or {'outcome': 'allowed', 'access_context': {}, 'billing_note': '', 'billing_note_delivery_safe': True, 'audit_events': []}
    economy.qqma_extra_usage = lambda **kwargs: calls.append(('extra', kwargs)) or {'outcome': 'allowed', 'access_context': {}, 'billing_note': '', 'billing_note_delivery_safe': True, 'audit_events': []}
    economy.qqma_private_access_context = lambda **kwargs: calls.append(('context', kwargs)) or {'wallet_available': 8}
    for operation, payload in (
        ('economy.qqma_group_access.v1', {
            'group_id': 'g1', 'user_id': 'u1', 'content': 'group', 'message_id': 'm1',
            'task_type': 'unsafe', 'quota_exempt': True, 'quota_exempt_reason': 'policy_reason',
        }),
        ('economy.qqma_private_access.v1', {'user_id': 'u1', 'content': 'private', 'message_id': 'm2'}),
        ('economy.qqma_extra_usage.v1', {'charge_type': 'image_generation', 'label': '图片生成', 'scene': 'group', 'user_id': 'u1', 'group_id': 'g1', 'message_id': 'm3', 'meta': {'kind': 'test'}}),
        ('economy.qqma_private_access_context.v1', {'user_id': 'u1'}),
    ):
        result = economy.on_message(PluginContext(content='', extras={'_qqa_internal_operation': operation, '_qqa_internal_payload': payload}))
        legacy = result.to_legacy()
        assert isinstance(legacy, dict) and legacy['economy_operation'] == operation and isinstance(legacy['decision'], dict)
    assert calls == [
        ('group', {
            'group_id': 'g1', 'user_id': 'u1', 'content': 'group', 'message_id': 'm1',
            'task_type': 'unsafe', 'quota_exempt': True, 'quota_exempt_reason': 'policy_reason',
        }),
        ('private', {'user_id': 'u1', 'content': 'private', 'message_id': 'm2'}),
        ('extra', {'charge_type': 'image_generation', 'label': '图片生成', 'scene': 'group', 'user_id': 'u1', 'group_id': 'g1', 'message_id': 'm3', 'meta': {'kind': 'test'}}),
        ('context', {'user_id': 'u1'}),
    ]


def test_router_preserves_economy_unavailable_bypasses() -> None:
    events: list[dict] = []
    with Patch(router, '_route_named_plugin', lambda *_args, **_kwargs: None):
        allowed, reply, quota_info = router._handle_group_quota_for_qqma(
            'g1', 'u1', 'chat', 'm1', events, task_type='chat', quota_exempt=False, quota_exempt_reason='',
        )
        extra_allowed, extra_reply = router._charge_qqma_extra_usage_for_turn(
            charge_type='image_generation', label='图片生成', scene='group', user_id='u1',
            group_id='g1', message_id='m2', delivery_state={}, audit_events=events,
        )
        private_allowed, private_reply, private_quota = router._handle_private_qqma_access('u1', 'chat', 'm3', events)
        context = router._request_plugin_decision('economy', 'economy.qqma_private_access_context.v1', {'user_id': 'u1'})
    assert (allowed, reply, quota_info) == (True, None, {'access_context': {}, 'billing_note': '', 'billing_note_delivery_safe': False})
    assert (extra_allowed, extra_reply) == (True, None)
    assert (private_allowed, private_reply, private_quota) == (True, None, {'access_context': {}, 'billing_note': '', 'billing_note_delivery_safe': False})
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
    assert 'def _quota_exempt' not in source
    assert 'from qq_agent_service.app.quota_overage import' not in source
    assert 'daily_access_insufficient_text' not in source
    assert 'frontend_billing_note_text' not in source
    assert 'def _quota_exceeded_reply' not in source
    assert 'def _append_quota_billing_note' not in source
    economy_source = (ROOT / 'plugins' / 'economy' / 'plugin.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.group_level_quota import' not in economy_source
    assert 'from plugins.economy import group_level_quota' in economy_source
    assert 'qq_agent_service.app.quota_overage' not in economy_source
    assert 'from plugins.economy.qqma_quota_overage import' in economy_source
    assert not (ROOT / 'qq_agent_service' / 'app' / 'quota_overage.py').exists()
    mirror_source = (ROOT / 'qq_agent_service' / 'app' / 'qqma_session_mirror.py').read_text(encoding='utf-8')
    assert 'quota_overage' not in mirror_source
    assert "ctx.get('billing_note_delivery_safe') is True" in mirror_source
    assert not (ROOT / 'plugins' / 'group_level' / '__init__.py').exists()
    assert not (ROOT / 'qq_agent_service' / 'app' / 'group_level_quota.py').exists()


if __name__ == '__main__':
    test_acl_allowed_but_economy_disabled_group_has_zero_economy_effect()
    test_production_economy_config_is_explicit_group_opt_in()
    test_economy_commands_are_inert_in_a_group_outside_the_allowlist()
    test_economy_routes_group_level_commands_only_within_its_allowlist()
    test_explicitly_enabled_group_retains_quota_increment()
    test_economy_owns_all_group_quota_exemptions_before_quota_mutation()
    test_private_daily_access_is_owned_by_the_economy_plugin()
    test_router_only_delegates_group_access_and_extra_charging_to_economy_service()
    test_router_passes_quota_classification_independently_of_async_scheduling()
    test_router_qqma_turn_policy_projection_fails_closed()
    test_economy_plugin_exposes_all_qqma_operations_through_internal_context()
    test_router_preserves_economy_unavailable_bypasses()
    test_router_has_no_direct_group_quota_or_extra_wallet_imports()
    print('OK: economy QQMA group scope verified')
