#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.niuniu.plugin import NIUNIU_HANDLER_KEY, NiuniuPlugin  # noqa: E402
from qqa_core.plugin_host import build_default_plugin_host  # noqa: E402
from qqa_plugin_sdk import PluginContext, PluginServices  # noqa: E402
from plugins.niuniu import runtime as niuniu_duel
from plugins.non_at_business import runtime as non_at_group_commands
from qq_agent_service.app import router as router  # noqa: E402


def _ctx(content: str = '我的牛牛') -> dict:
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': '534612161',
        'self_id': '2267236706',
        'message_id': 'niuniu-plugin-test-1',
        'content': content,
    }


def test_configured_plugin_order_and_legacy_exclusion() -> None:
    host = build_default_plugin_host(services=PluginServices())
    host.load()
    assert [loaded.name for loaded in host.plugins] == ['wotb', 'economy', 'arsenal', 'deer', 'niuniu', 'pocket_palou', 'zombie', 'farm', 'team_match', 'title', 'comfyui_wai', 'acestep_singing', 'cosyvoice_tts', 'weekly_legion_report', 'multimodal_companion', 'meme_learning', 'memory', 'image_source_test', 'all_members_counter', 'join_request_admin', 'group_card_audit', 'pdf_reader', 'ping', 'summarize', 'help', 'join_workflows', 'non_at_business', 'proactive', 'alyx_daily_welfare', 'persona_progression', 'moderation', 'startup_wake_notice', 'acl_admin']
    assert 'legacy_skills' not in {loaded.name for loaded in host.plugins}


def test_niuniu_plugin_claims_only_niuniu_commands() -> None:
    calls: list[str] = []
    original_try_handle = niuniu_duel.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': f'niuniu handled: {content}'}

        niuniu_duel.try_handle = fake_try_handle
        plugin = NiuniuPlugin(config={}, services=PluginServices())
        niuniu = plugin.on_message(PluginContext.from_legacy('我的牛牛', _ctx()))
        non_niuniu = plugin.on_message(PluginContext.from_legacy('ping', {'scene': 'private'}))
        assert niuniu.type.value == 'REPLY'
        assert niuniu.reply == 'niuniu handled: 我的牛牛'
        assert niuniu.plugin == 'niuniu'
        assert non_niuniu.type.value == 'PASS'
        assert calls == ['我的牛牛']
    finally:
        niuniu_duel.try_handle = original_try_handle


def test_plugin_host_routes_niuniu_through_canonical_chain() -> None:
    calls: list[str] = []
    original_try_handle = niuniu_duel.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': f'niuniu plugin: {content}'}

        niuniu_duel.try_handle = fake_try_handle
        host = build_default_plugin_host(services=PluginServices())
        result = host.dispatch_message(PluginContext.from_legacy('牛牛帮助', _ctx('牛牛帮助')))
        assert result.reply == 'niuniu plugin: 牛牛帮助'
        assert result.plugin == 'niuniu'
        assert calls == ['牛牛帮助']
    finally:
        niuniu_duel.try_handle = original_try_handle


def test_non_at_niuniu_uses_top_level_plugin_boundary() -> None:
    calls: list[str] = []
    original_try_handle = niuniu_duel.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': 'non-at niuniu handled'}

        niuniu_duel.try_handle = fake_try_handle
        context = _ctx('我的牛牛')
        context['_plugin_dispatch_named'] = lambda name, content, legacy_context: (
            NiuniuPlugin(services=PluginServices()).on_message(PluginContext.from_legacy(content, legacy_context)).to_legacy()
            if name == 'niuniu' else None
        )
        result = non_at_group_commands.route('我的牛牛', context)
        assert result is not None
        assert result['reply'] == 'non-at niuniu handled'
        assert result['non_at_handler'] == 'niuniu'
        assert result['source'] == 'niuniu_non_at'
        assert calls == ['我的牛牛']
    finally:
        niuniu_duel.try_handle = original_try_handle


def test_niuniu_admin_schema() -> None:
    plugin = NiuniuPlugin(
        config={'economy': {'item_prices': {'viagra': 7}}, 'balance': {'user_cooldown_seconds': 9}},
        services=PluginServices(),
    )
    schema = plugin.admin_schema()
    assert schema['name'] == 'niuniu'
    assert any(item['key'] == 'economy.item_prices.viagra' for item in schema['settings'])
    assert any(item['key'] == 'balance.user_cooldown_seconds' for item in schema['settings'])
    assert any(action['key'] == 'inspect_niuniu_state' for action in schema['actions'])
    assert callable(getattr(plugin, 'admin_action', None))


if __name__ == '__main__':
    test_configured_plugin_order_and_legacy_exclusion()
    test_niuniu_plugin_claims_only_niuniu_commands()
    test_plugin_host_routes_niuniu_through_canonical_chain()
    test_non_at_niuniu_uses_top_level_plugin_boundary()
    test_niuniu_admin_schema()
    print('OK: niuniu plugin verified')
