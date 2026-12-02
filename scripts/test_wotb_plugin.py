#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import help_plugin_test_support as _test_support  # noqa: F401,E402
from plugins.wotb.plugin import WOTB_ADMITTED_MESSAGE_TERMINAL_OPERATION, WOTB_HANDLER_KEY, WotbPlugin  # noqa: E402
from plugins.wotb import runtime as wotb_runtime  # noqa: E402
from alyx_plugin_runtime.plugin_host import LoadedPlugin, PluginHost, build_default_plugin_host  # noqa: E402
from alyx_plugin_sdk import FrameworkBridge, PluginContext, PluginManifest, PluginServices  # noqa: E402
from alyx_interaction_runtime.app import router as router  # noqa: E402


def _ctx() -> dict:
    return {
        'scene': 'group',
        'group_id': '111840729',
        'user_id': '534612161',
        'self_id': '2267236706',
        'message_id': 'wotb-plugin-test-1',
        'message_segments': [
            {'type': 'at', 'data': {'qq': '2598066179', 'name': 'V团 SteveN_SHIJ', 'display': 'V团 SteveN_SHIJ'}},
        ],
    }


def _framework_bridge(*, chat_gate: bool = False) -> FrameworkBridge:
    return FrameworkBridge(
        feature_config=lambda _feature: {}, project_root=ROOT, service_root=ROOT / 'alyx_interaction_runtime',
        session_key=lambda value: value, audit_event=lambda _event, _payload: None,
        preview_text=lambda value, _limit: value, safe_group_id=lambda value: value,
        worker_post_json=lambda *_args: {}, send_group_text=lambda *_args, **_kwargs: {},
        mark_group_essence=lambda _message_id: {},
        feature_enabled_lookup=lambda _group_id, feature: bool(chat_gate and feature == 'chat_gate'),
    )


def test_configured_plugin_order_and_legacy_exclusion() -> None:
    host = build_default_plugin_host(services=PluginServices())
    host.load()
    assert [loaded.name for loaded in host.plugins] == ['wotb', 'economy', 'arsenal', 'deer', 'niuniu', 'pocket_palou', 'zombie', 'farm', 'team_match', 'title', 'comfyui_wai', 'soulx_singing', 'cosyvoice_tts', 'weekly_legion_report', 'multimodal_companion', 'meme_learning', 'memory', 'all_members_counter', 'join_request_admin', 'group_card_audit', 'ping', 'summarize', 'help', 'join_workflows', 'non_at_business', 'interaction_trigger', 'alyx_daily_welfare', 'persona_progression', 'moderation', 'startup_wake_notice', 'acl_admin']
    assert 'legacy_skills' not in {loaded.name for loaded in host.plugins}


def test_wotb_plugin_claims_query_and_binding_commands() -> None:
    calls: list[str] = []
    original_try_handle = wotb_runtime.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': f'wotb handled: {content}'}

        wotb_runtime.try_handle = fake_try_handle
        plugin = WotbPlugin(config={}, services=PluginServices())
        query = plugin.on_message(PluginContext.from_legacy('我的战绩', _ctx()))
        bind = plugin.on_message(PluginContext.from_legacy('绑定账号 LeonYellow', _ctx()))
        non_wotb = plugin.on_message(PluginContext.from_legacy('ping', {'scene': 'private'}))

        assert query.type.value == 'REPLY'
        assert query.reply == 'wotb handled: 我的战绩'
        assert bind.type.value == 'REPLY'
        assert bind.reply == 'wotb handled: 绑定账号 LeonYellow'
        assert non_wotb.type.value == 'PASS'
        assert calls == ['我的战绩', '绑定账号 LeonYellow']
    finally:
        wotb_runtime.try_handle = original_try_handle


def test_plugin_host_routes_wotb_through_canonical_chain() -> None:
    calls: list[str] = []
    original_try_handle = wotb_runtime.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': f'wotb unified: {content}'}

        wotb_runtime.try_handle = fake_try_handle
        host = build_default_plugin_host(services=PluginServices())
        query = host.dispatch_message(PluginContext.from_legacy('查战绩 SteveN_SHIJ', _ctx()))
        bind = host.dispatch_message(PluginContext.from_legacy('绑定账号 LeonYellow', _ctx()))
        assert query.reply == 'wotb unified: 查战绩 SteveN_SHIJ'
        assert query.plugin == 'wotb'
        assert bind.reply == 'wotb unified: 绑定账号 LeonYellow'
        assert bind.plugin == 'wotb'
        assert calls == ['查战绩 SteveN_SHIJ', '绑定账号 LeonYellow']
    finally:
        wotb_runtime.try_handle = original_try_handle


def test_wotb_post_context_terminal_handler_preserves_mention_stripped_classification_and_original_execution_context() -> None:
    calls: list[tuple[str, dict]] = []
    audits: list[tuple[str, dict]] = []
    original_looks_like = wotb_runtime._looks_like_wotb_command  # noqa: SLF001
    original_try_handle = wotb_runtime.try_handle
    try:
        def fake_looks_like(text, context):
            assert context['content'] == '@Alyx 绑定账号 LeonYellow'
            return text == '绑定账号 LeonYellow'

        def fake_try_handle(content, context=None):
            calls.append((str(content), dict(context or {})))
            return {'handled': True, 'reply': ''}

        wotb_runtime._looks_like_wotb_command = fake_looks_like  # noqa: SLF001
        wotb_runtime.try_handle = fake_try_handle
        services = PluginServices(framework=_framework_bridge(), logger=lambda event_type, payload: audits.append((event_type, payload)))
        manifest = PluginManifest(name='wotb', module='plugins.wotb.plugin', config={
            'admitted_message_terminal_handler': {
                'name': 'wotb-post-context-terminal',
                'operation': WOTB_ADMITTED_MESSAGE_TERMINAL_OPERATION,
                'order': 30,
                'phase': 'post_context',
            },
        })
        plugin = WotbPlugin(services=services)
        plugin.service.handle_priority = lambda *_args: None
        host = PluginHost([manifest], services=services)
        host.plugins = [LoadedPlugin(manifest, plugin)]
        payload = {
            **_ctx(),
            'content': '@Alyx 绑定账号 LeonYellow',
            'raw_text': '@Alyx 绑定账号 LeonYellow',
            'mention_stripped_content': '绑定账号 LeonYellow',
        }
        assert host.dispatch_configured_admitted_message_terminal_handlers(payload, phase='post_context') == {
            'plugin': 'wotb', 'reply': '',
            'audit_events': [
                {'event_type': 'wotb_hard_route_triggered', 'payload': {'content': '绑定账号 LeonYellow', 'message_id': 'wotb-plugin-test-1'}},
                {'event_type': 'wotb_hard_route_handled', 'payload': {'handled': True, 'has_reply': False, 'message_id': 'wotb-plugin-test-1'}},
            ],
        }
        assert calls == [('绑定账号 LeonYellow', {key: value for key, value in payload.items() if key != 'mention_stripped_content'})]
        for event_type in ('wotb_hard_route_triggered', 'wotb_hard_route_handled', 'plugin_dispatch_handled'):
            audit_payload = next(payload for observed_type, payload in audits if observed_type == event_type)
            assert (audit_payload['message_id'], audit_payload['group_id'], audit_payload['user_id']) == ('wotb-plugin-test-1', '111840729', '534612161')
        assert host.dispatch_configured_admitted_message_terminal_handlers({**payload, 'mention_stripped_content': '普通聊天'}, phase='post_context') is None
    finally:
        wotb_runtime._looks_like_wotb_command = original_looks_like  # noqa: SLF001
        wotb_runtime.try_handle = original_try_handle


def test_wotb_terminal_prioritizes_unbind_and_binding_confirmation() -> None:
    services = PluginServices(framework=_framework_bridge())
    plugin = WotbPlugin(services=services)
    manifest = PluginManifest(name='wotb', module='plugins.wotb.plugin', config={
        'admitted_message_terminal_handler': {
            'name': 'wotb-post-context-terminal', 'operation': WOTB_ADMITTED_MESSAGE_TERMINAL_OPERATION,
            'order': 30, 'phase': 'post_context',
        },
    })
    host = PluginHost([manifest], services=services)
    host.plugins = [LoadedPlugin(manifest, plugin)]
    payload = {**_ctx(), 'sender_role': 'owner', 'content': '@Alyx 确认绑定', 'mention_stripped_content': '确认绑定', 'recent': [{'role': 'user'}]}
    seen = []
    plugin.service.handle_priority = lambda text, context: (seen.append((text, context)) or {'handled': True, 'reply': ''})
    plugin.service.looks_like_command = lambda *_args: (_ for _ in ()).throw(AssertionError('priority must terminate'))
    assert host.dispatch_configured_admitted_message_terminal_handlers(payload, phase='post_context') == {'plugin': 'wotb', 'reply': ''}
    assert seen[0][0] == '确认绑定'
    assert seen[0][1]['sender_role'] == 'owner'
    assert 'recent' not in seen[0][1] and 'mention_stripped_content' not in seen[0][1]
    plugin.service.handle_priority = lambda *_args: {'handled': True, 'reply': '已解绑'}
    assert host.dispatch_configured_admitted_message_terminal_handlers(payload, phase='post_context') == {'plugin': 'wotb', 'reply': '已解绑'}

    original_try_handle = wotb_runtime.try_handle
    try:
        wotb_runtime.try_handle = lambda text, context: {'handled': True, 'reply': f'executed:{text}'}
        plugin.service.looks_like_command = lambda text, context: text == '确认绑定'
        for priority in (lambda *_args: None, lambda *_args: (_ for _ in ()).throw(RuntimeError('priority unavailable'))):
            plugin.service.handle_priority = priority
            result = host.dispatch_configured_admitted_message_terminal_handlers(payload, phase='post_context')
            assert result and result['reply'] == 'executed:确认绑定'
    finally:
        wotb_runtime.try_handle = original_try_handle


def test_wotb_identity_gate_does_not_block_ordinary_qqma_turns() -> None:
    plugin = WotbPlugin(services=PluginServices(framework=_framework_bridge(chat_gate=True)))
    ordinary = {**_ctx(), 'content': '@Alyx 普通聊天', 'mention_stripped_content': '普通聊天'}
    plugin.service.handle_priority = lambda *_args: None
    plugin.service.looks_like_command = lambda *_args: False
    plugin.service.chat_gate_identity_check = lambda *_args: (_ for _ in ()).throw(AssertionError('ordinary turn must not reach identity gate'))
    assert plugin.on_message(PluginContext(content='', extras={
        '_alyx_internal_operation': WOTB_ADMITTED_MESSAGE_TERMINAL_OPERATION,
        '_alyx_internal_payload': ordinary,
    })).to_legacy()['decision'] == {'outcome': 'pass'}

    plugin.service.looks_like_command = lambda *_args: True
    plugin.service.chat_gate_identity_check = lambda *_args: {'allowed': False, 'reply': '请先完成绑定喵。'}
    assert plugin.on_message(PluginContext(content='', extras={
        '_alyx_internal_operation': WOTB_ADMITTED_MESSAGE_TERMINAL_OPERATION,
        '_alyx_internal_payload': {**ordinary, 'content': '@Alyx 我的战绩', 'mention_stripped_content': '我的战绩'},
    })).to_legacy()['decision'] == {'outcome': 'handled', 'reply': '请先完成绑定喵。'}


def test_account_terminal_executes_with_bot_mention_without_targeting_bot() -> None:
    plugin = WotbPlugin(services=PluginServices(framework=_framework_bridge(chat_gate=True)))
    payload = {
        **_ctx(),
        'message_segments': [{'type': 'at', 'data': {'qq': '2267236706'}}],
        'content': '@2267236706 绑定WOTB账号 LeonYellow',
        'mention_stripped_content': '绑定WOTB账号 LeonYellow',
    }
    with patch.object(wotb_runtime, '_load_pending_entry', return_value=(None, False)), \
            patch.object(wotb_runtime, '_load_pending_delegate_bindings', return_value={}), \
            patch.object(wotb_runtime.wotb_pending, 'purge_expired_detail_queries'), \
            patch.object(wotb_runtime, 'is_feature_enabled', return_value=True), \
            patch.object(wotb_runtime, 'has_user_binding', return_value=False), \
            patch.object(wotb_runtime, '_bind_account', return_value='self bind reached') as bind, \
            patch.object(wotb_runtime.wotb_binding, '_unbind_target', return_value=(True, True)) as unbind, \
            patch.object(wotb_runtime, '_is_leader_or_above', return_value=False), \
            patch.object(wotb_runtime, '_log'):
        result = plugin.on_message(PluginContext(content='', extras={
            '_alyx_internal_operation': WOTB_ADMITTED_MESSAGE_TERMINAL_OPERATION,
            '_alyx_internal_payload': payload,
        })).to_legacy()['decision']
        assert result['outcome'] == 'handled' and result['reply'] == 'self bind reached'
        assert bind.call_args.args[1] == 'LeonYellow'
        assert bind.call_args.kwargs == {}
        for target, expected in ((None, '你的'), ('2598066179', '只有团长及以上')):
            segments = list(payload['message_segments'])
            if target:
                segments.append({'type': 'at', 'data': {'qq': target}})
            unbind_payload = {**payload, 'content': '@2267236706 解绑WOTB账号',
                              'mention_stripped_content': '解绑WOTB账号', 'message_segments': segments}
            result = plugin.on_message(PluginContext(content='', extras={
                '_alyx_internal_operation': WOTB_ADMITTED_MESSAGE_TERMINAL_OPERATION,
                '_alyx_internal_payload': unbind_payload,
            })).to_legacy()['decision']
            assert result['outcome'] == 'handled' and expected in result['reply']
        assert unbind.call_count == 1 and unbind.call_args.args[1] == '534612161'


def test_non_wotb_ping_plugin_still_routes() -> None:
    result = router._route_plugins('ping', {'scene': 'private'})
    assert result == {'handled': True, 'reply': 'pong', 'plugin': 'ping'}


def test_wotb_admin_schema() -> None:
    plugin = WotbPlugin(config={'query_provider': 'blitzstars_only'}, services=PluginServices())
    schema = plugin.admin_schema()
    assert schema['name'] == 'wotb'
    assert any(item['key'] == 'query_provider' for item in schema['settings'])
    assert any(action['key'] == 'inspect_binding_health' for action in schema['actions'])
    assert callable(getattr(plugin, 'admin_action', None))


if __name__ == '__main__':
    test_configured_plugin_order_and_legacy_exclusion()
    test_wotb_plugin_claims_query_and_binding_commands()
    test_plugin_host_routes_wotb_through_canonical_chain()
    test_wotb_post_context_terminal_handler_preserves_mention_stripped_classification_and_original_execution_context()
    test_wotb_terminal_prioritizes_unbind_and_binding_confirmation()
    test_wotb_identity_gate_does_not_block_ordinary_qqma_turns()
    test_account_terminal_executes_with_bot_mention_without_targeting_bot()
    test_non_wotb_ping_plugin_still_routes()
    test_wotb_admin_schema()
    print('OK: unified WOTB plugin verified')
