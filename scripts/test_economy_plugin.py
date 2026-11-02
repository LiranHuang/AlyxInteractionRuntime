#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.economy.plugin import ECONOMY_HANDLER_KEYS, EconomyPlugin  # noqa: E402
from alyx_plugin_runtime.plugin_host import build_default_plugin_host  # noqa: E402
from alyx_plugin_sdk import FrameworkBridge, PluginContext, PluginServices  # noqa: E402
from plugins.economy import runtime_item_usage as item_usage
from plugins.economy import runtime_merit as merit_system
from plugins.non_at_business.plugin import NON_AT_BUSINESS_INGRESS_OPERATION, NonAtBusinessPlugin
from plugins.non_at_business import runtime as non_at_group_commands
from alyx_interaction_runtime.app import router as router  # noqa: E402


EXPECTED_ORDER = ['wotb', 'economy', 'arsenal', 'deer', 'niuniu', 'pocket_palou', 'zombie', 'farm', 'team_match', 'title', 'comfyui_wai', 'soulx_singing', 'cosyvoice_tts', 'weekly_legion_report', 'multimodal_companion', 'meme_learning', 'memory', 'all_members_counter', 'join_request_admin', 'group_card_audit', 'ping', 'summarize', 'help', 'join_workflows', 'non_at_business', 'interaction_trigger', 'alyx_daily_welfare', 'persona_progression', 'moderation', 'startup_wake_notice', 'acl_admin']


def _ctx(content: str = '我的资产') -> dict:
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': '534612161',
        'self_id': '2267236706',
        'message_id': 'economy-plugin-test-1',
        'content': content,
    }


def test_configured_plugin_order_and_legacy_exclusion() -> None:
    host = build_default_plugin_host(services=PluginServices())
    host.load()
    assert [loaded.name for loaded in host.plugins][: len(EXPECTED_ORDER)] == EXPECTED_ORDER
    assert 'legacy_skills' not in {loaded.name for loaded in host.plugins}


def test_economy_plugin_claims_assets() -> None:
    original_try_handle = merit_system.try_handle
    try:
        merit_system.try_handle = lambda content, context=None: {'handled': True, 'reply': f'assets handled: {content}'}
        plugin = EconomyPlugin(config={'scope': {'enabled_groups': ['1072756612']}}, services=PluginServices())
        result = plugin.on_message(PluginContext.from_legacy('我的资产', _ctx()))
        assert result.type.value == 'REPLY'
        assert result.plugin == 'economy'
        assert result.reply == 'assets handled: 我的资产'
        assert result.payload.get('economy_handler') == 'merit_system'
    finally:
        merit_system.try_handle = original_try_handle


def test_economy_plugin_claims_item_usage_before_games() -> None:
    original_try_handle = item_usage.try_handle
    try:
        item_usage.try_handle = lambda content, context=None: {'handled': True, 'reply': f'item used: {content}'}
        host = build_default_plugin_host(services=PluginServices())
        result = host.dispatch_message(PluginContext.from_legacy('使用道具 护裆', _ctx('使用道具 护裆')))
        assert result.type.value == 'REPLY'
        assert result.plugin == 'economy'
        assert result.reply == 'item used: 使用道具 护裆'
    finally:
        item_usage.try_handle = original_try_handle


def test_non_at_economy_uses_top_level_plugin_boundary() -> None:
    original_try_handle = merit_system.try_handle

    def dispatch_named(name: str, content: str, context: dict) -> dict | None:
        if name != 'economy':
            return None
        return EconomyPlugin(config={'scope': {'enabled_groups': ['1072756612']}}, services=PluginServices()).on_message(
            PluginContext.from_legacy(content, context)
        ).to_legacy()

    try:
        merit_system.try_handle = lambda content, context=None: {'handled': True, 'reply': 'non-at economy handled'}
        context = _ctx('我的资产')
        context['_plugin_dispatch_named'] = dispatch_named
        result = non_at_group_commands.route('我的资产', context)
        assert result is not None
        assert result['reply'] == 'non-at economy handled'
        assert result['non_at_handler'] == 'economy'
        assert result['source'] == 'economy_non_at'
    finally:
        merit_system.try_handle = original_try_handle


def test_non_at_ingress_strips_outer_operation_before_economy_asset_command() -> None:
    original_try_handle = merit_system.try_handle
    dispatched: list[tuple[str, str, dict]] = []
    feature_calls: list[tuple[str, str]] = []
    bridge = FrameworkBridge(
        feature_config=lambda _feature: {}, project_root=ROOT, service_root=ROOT / 'alyx_interaction_runtime',
        session_key=lambda value: value, audit_event=lambda _event, _payload: None,
        preview_text=lambda value, _limit: value, safe_group_id=lambda value: value,
        worker_post_json=lambda *_args: {}, send_group_text=lambda *_args, **_kwargs: {},
        mark_group_essence=lambda _message_id: {},
        feature_enabled_lookup=lambda group_id, feature: feature_calls.append((group_id, feature)) or False,
    )

    def dispatch_named(name: str, content: str, context: dict) -> dict:
        dispatched.append((name, content, dict(context)))
        if name == 'economy':
            return EconomyPlugin(config={'scope': {'enabled_groups': ['1072756612']}}, services=PluginServices()).on_message(
                PluginContext.from_legacy(content, context)
            ).to_legacy()
        return {'decision': {'outcome': 'pass'}}

    try:
        merit_system.try_handle = lambda content, context=None: {'handled': True, 'reply': f'assets handled: {content}'}
        context = _ctx('我的资产')
        context.update({
            '_plugin_dispatch_named': dispatch_named,
            '_alyx_internal_operation': NON_AT_BUSINESS_INGRESS_OPERATION,
            '_alyx_internal_payload': {'content': '我的资产'},
        })
        result = NonAtBusinessPlugin(config={}, services=PluginServices(framework=bridge)).on_message(
            PluginContext.from_legacy('', context)
        )
        assert result.type.value == 'REPLY'
        decision = result.payload.get('decision')
        assert isinstance(decision, dict) and decision.get('outcome') == 'handled'
        local = decision.get('result')
        assert isinstance(local, dict) and local.get('reply') == 'assets handled: 我的资产'
        assert feature_calls == [('1072756612', 'chat_gate')]

        economy_calls = [call for call in dispatched if call[0] == 'economy']
        assert len(economy_calls) == 1
        economy_context = economy_calls[0][2]
        assert '_alyx_internal_operation' not in economy_context
        assert '_alyx_internal_payload' not in economy_context
        assert economy_context.get('_plugin_dispatch_named') is dispatch_named
        assert economy_context.get('scene') == 'group'
        assert economy_context.get('group_id') == '1072756612'
    finally:
        merit_system.try_handle = original_try_handle


def test_non_at_typed_operation_keeps_its_explicit_operation_envelope() -> None:
    captured: dict[str, object] = {}

    def dispatch_named(name: str, content: str, context: dict) -> dict:
        captured.update({'name': name, 'content': content, 'context': dict(context)})
        return {'decision': {'outcome': 'pass'}}

    outer_context = _ctx('普通文本')
    outer_context.update({
        '_plugin_dispatch_named': dispatch_named,
        '_alyx_internal_operation': NON_AT_BUSINESS_INGRESS_OPERATION,
        '_alyx_internal_payload': {'content': '普通文本'},
    })
    result = non_at_group_commands._named_operation(
        'wotb', 'wotb.priority_handle.v1', {'content': '普通文本'}, outer_context
    )
    assert result == {'outcome': 'pass'}
    assert captured['name'] == 'wotb'
    typed_context = captured['context']
    assert isinstance(typed_context, dict)
    assert typed_context.get('_alyx_internal_operation') == 'wotb.priority_handle.v1'
    assert typed_context.get('_alyx_internal_payload') == {'content': '普通文本'}
    assert typed_context.get('group_id') == '1072756612'
    assert typed_context.get('_plugin_dispatch_named') is dispatch_named


def test_economy_admin_schema() -> None:
    plugin = EconomyPlugin(config={'wallet': {'ledger_mode': 'strict'}, 'catalog': {'purchase_mode': 'custom'}}, services=PluginServices())
    schema = plugin.admin_schema()
    assert schema['name'] == 'economy'
    assert any(item['key'] == 'wallet.ledger_mode' for item in schema['settings'])
    assert any(item['key'] == 'catalog.purchase_mode' for item in schema['settings'])
    assert any(action['key'] == 'inspect_wallet' for action in schema['actions'])
    assert schema['status']['economy_service'] == 'alyx_plugin_sdk.EconomyService'
    assert all('arsenal' not in str(item).lower() for item in schema['settings'])


if __name__ == '__main__':
    test_configured_plugin_order_and_legacy_exclusion()
    test_economy_plugin_claims_assets()
    test_economy_plugin_claims_item_usage_before_games()
    test_non_at_economy_uses_top_level_plugin_boundary()
    test_non_at_ingress_strips_outer_operation_before_economy_asset_command()
    test_non_at_typed_operation_keeps_its_explicit_operation_envelope()
    test_economy_admin_schema()
    print('OK: economy plugin verified')
