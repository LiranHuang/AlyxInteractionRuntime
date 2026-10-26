#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.economy.plugin import ECONOMY_HANDLER_KEYS, EconomyPlugin  # noqa: E402
from qqa_core.plugin_host import build_default_plugin_host  # noqa: E402
from qqa_plugin_sdk import PluginContext, PluginServices  # noqa: E402
from plugins.economy import runtime_item_usage as item_usage
from plugins.economy import runtime_merit as merit_system
from plugins.non_at_business import runtime as non_at_group_commands
from qq_agent_service.app import router as router  # noqa: E402


EXPECTED_ORDER = ['wotb', 'economy', 'arsenal', 'deer', 'niuniu', 'pocket_palou', 'zombie', 'farm', 'team_match', 'title', 'comfyui_wai', 'acestep_singing', 'cosyvoice_tts', 'weekly_legion_report', 'multimodal_companion', 'meme_learning', 'memory', 'image_source_test', 'all_members_counter', 'join_request_admin', 'group_card_audit', 'pdf_reader', 'ping', 'summarize', 'help', 'join_workflows', 'non_at_business', 'proactive', 'alyx_daily_welfare', 'persona_progression', 'moderation', 'startup_wake_notice', 'acl_admin']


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
        plugin = EconomyPlugin(config={}, services=PluginServices())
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
    try:
        merit_system.try_handle = lambda content, context=None: {'handled': True, 'reply': 'non-at economy handled'}
        result = non_at_group_commands.route('我的资产', _ctx('我的资产'))
        assert result is not None
        assert result['reply'] == 'non-at economy handled'
        assert result['non_at_handler'] == 'economy'
        assert result['source'] == 'economy_non_at'
    finally:
        merit_system.try_handle = original_try_handle


def test_economy_admin_schema() -> None:
    plugin = EconomyPlugin(config={'wallet': {'ledger_mode': 'strict'}, 'catalog': {'purchase_mode': 'custom'}}, services=PluginServices())
    schema = plugin.admin_schema()
    assert schema['name'] == 'economy'
    assert any(item['key'] == 'wallet.ledger_mode' for item in schema['settings'])
    assert any(item['key'] == 'catalog.purchase_mode' for item in schema['settings'])
    assert any(action['key'] == 'inspect_wallet' for action in schema['actions'])
    assert schema['status']['economy_service'] == 'qqa_plugin_sdk.EconomyService'
    assert all('arsenal' not in str(item).lower() for item in schema['settings'])


if __name__ == '__main__':
    test_configured_plugin_order_and_legacy_exclusion()
    test_economy_plugin_claims_assets()
    test_economy_plugin_claims_item_usage_before_games()
    test_non_at_economy_uses_top_level_plugin_boundary()
    test_economy_admin_schema()
    print('OK: economy plugin verified')
