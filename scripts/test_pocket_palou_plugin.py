#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.pocket_palou.plugin import POCKET_PALOU_HANDLER_KEY, PocketPalouPlugin  # noqa: E402
from qqa_core.plugin_host import build_default_plugin_host  # noqa: E402
from qqa_plugin_sdk import PluginContext, PluginServices  # noqa: E402
from plugins.non_at_business import runtime as non_at_group_commands
from plugins.pocket_palou import runtime as pocket_palou
from qq_agent_service.app import router as router  # noqa: E402


def _ctx(content: str = '口袋帕佬') -> dict:
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': '534612161',
        'self_id': '2267236706',
        'message_id': 'pocket-palou-plugin-test-1',
        'content': content,
    }


def test_configured_plugin_order_and_legacy_exclusion() -> None:
    host = build_default_plugin_host(services=PluginServices())
    host.load()
    assert [loaded.name for loaded in host.plugins] == ['wotb', 'economy', 'arsenal', 'deer', 'niuniu', 'pocket_palou', 'zombie', 'farm', 'team_match', 'title', 'weekly_legion_report', 'multimodal_companion', 'meme_learning', 'memory', 'image_source_test', 'all_members_counter', 'join_request_admin', 'group_card_audit', 'group_level', 'pdf_reader', 'ping', 'summarize', 'help', 'join_workflows', 'non_at_business', 'proactive', 'moderation']
    assert 'legacy_skills' not in {loaded.name for loaded in host.plugins}


def test_pocket_palou_plugin_claims_only_palou_commands() -> None:
    calls: list[str] = []
    original_try_handle = pocket_palou.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': f'palou handled: {content}'}

        pocket_palou.try_handle = fake_try_handle
        plugin = PocketPalouPlugin(config={}, services=PluginServices())
        palou = plugin.on_message(PluginContext.from_legacy('口袋帕佬', _ctx()))
        non_palou = plugin.on_message(PluginContext.from_legacy('我的牛牛', _ctx('我的牛牛')))
        assert palou.type.value == 'REPLY'
        assert palou.reply == 'palou handled: 口袋帕佬'
        assert palou.plugin == 'pocket_palou'
        assert non_palou.type.value == 'PASS'
        assert calls == ['口袋帕佬']
    finally:
        pocket_palou.try_handle = original_try_handle


def test_plugin_host_routes_pocket_palou_through_canonical_chain() -> None:
    calls: list[str] = []
    original_try_handle = pocket_palou.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': f'palou plugin: {content}'}

        pocket_palou.try_handle = fake_try_handle
        host = build_default_plugin_host(services=PluginServices())
        result = host.dispatch_message(PluginContext.from_legacy('帕佬帮助', _ctx('帕佬帮助')))
        assert result.reply == 'palou plugin: 帕佬帮助'
        assert result.plugin == 'pocket_palou'
        assert calls == ['帕佬帮助']
    finally:
        pocket_palou.try_handle = original_try_handle


def test_non_at_pocket_palou_uses_top_level_plugin_boundary() -> None:
    calls: list[str] = []
    original_try_handle = pocket_palou.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': 'non-at palou handled'}

        pocket_palou.try_handle = fake_try_handle
        result = non_at_group_commands.route('口袋帕佬', _ctx('口袋帕佬'))
        assert result is not None
        assert result['reply'] == 'non-at palou handled'
        assert result['non_at_handler'] == 'pocket_palou'
        assert result['source'] == 'pocket_palou_non_at'
        assert calls == ['口袋帕佬']
    finally:
        pocket_palou.try_handle = original_try_handle


def test_pocket_palou_admin_schema() -> None:
    plugin = PocketPalouPlugin(
        config={'economy': {'price_mode': 'custom'}, 'balance': {'capture_mode': 'stable', 'duel_mode': 'experimental'}},
        services=PluginServices(),
    )
    schema = plugin.admin_schema()
    assert schema['name'] == 'pocket_palou'
    assert any(item['key'] == 'economy.price_mode' for item in schema['settings'])
    assert any(item['key'] == 'balance.capture_mode' for item in schema['settings'])
    assert any(item['key'] == 'balance.duel_mode' for item in schema['settings'])
    assert any(action['key'] == 'run_legendary_announcement_tick' for action in schema['actions'])


if __name__ == '__main__':
    test_configured_plugin_order_and_legacy_exclusion()
    test_pocket_palou_plugin_claims_only_palou_commands()
    test_plugin_host_routes_pocket_palou_through_canonical_chain()
    test_non_at_pocket_palou_uses_top_level_plugin_boundary()
    test_pocket_palou_admin_schema()
    print('OK: pocket palou plugin verified')
