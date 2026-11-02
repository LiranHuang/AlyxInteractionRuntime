#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.pocket_palou.plugin import POCKET_PALOU_HANDLER_KEY, PocketPalouPlugin  # noqa: E402
from alyx_plugin_runtime.plugin_host import build_default_plugin_host  # noqa: E402
from alyx_plugin_sdk import PluginContext, PluginServices  # noqa: E402
from plugins.pocket_palou import runtime as pocket_palou
from alyx_interaction_runtime.app import router as router  # noqa: E402


def _ctx(content: str = '口袋帕佬') -> dict:
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': '534612161',
        'self_id': '2267236706',
        'message_id': 'pocket-palou-plugin-test-1',
        'content': content,
    }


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
    test_pocket_palou_plugin_claims_only_palou_commands()
    test_plugin_host_routes_pocket_palou_through_canonical_chain()
    test_pocket_palou_admin_schema()
    print('OK: pocket palou plugin verified')
