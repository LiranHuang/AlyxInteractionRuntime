#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.zombie.plugin import ZOMBIE_HANDLER_KEY, ZombiePlugin  # noqa: E402
from qqa_core.plugin_host import build_default_plugin_host  # noqa: E402
from qqa_plugin_sdk import PluginContext, PluginServices  # noqa: E402
from plugins.non_at_business import runtime as non_at_group_commands
from qq_agent_service.app import router as router
from plugins.zombie import runtime as zombie_base  # noqa: E402


def _ctx(content: str = '末日') -> dict:
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': '534612161',
        'self_id': '2267236706',
        'message_id': 'zombie-plugin-test-1',
        'content': content,
    }


def test_configured_plugin_order_and_legacy_exclusion() -> None:
    host = build_default_plugin_host(services=PluginServices())
    host.load()
    assert [loaded.name for loaded in host.plugins] == ['wotb', 'economy', 'arsenal', 'deer', 'niuniu', 'pocket_palou', 'zombie', 'farm', 'team_match', 'title', 'comfyui_wai', 'acestep_singing', 'cosyvoice_tts', 'weekly_legion_report', 'multimodal_companion', 'meme_learning', 'memory', 'image_source_test', 'all_members_counter', 'join_request_admin', 'group_card_audit', 'pdf_reader', 'ping', 'summarize', 'help', 'join_workflows', 'non_at_business', 'proactive', 'alyx_daily_welfare', 'persona_progression', 'moderation', 'startup_wake_notice', 'acl_admin']
    assert 'legacy_skills' not in {loaded.name for loaded in host.plugins}


def test_zombie_plugin_claims_only_zombie_commands() -> None:
    calls: list[str] = []
    original_try_handle = zombie_base.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': f'zombie handled: {content}'}

        zombie_base.try_handle = fake_try_handle
        plugin = ZombiePlugin(config={}, services=PluginServices())
        zombie = plugin.on_message(PluginContext.from_legacy('末日', _ctx()))
        explore = plugin.on_message(PluginContext.from_legacy('探索 超市', _ctx('探索 超市')))
        non_zombie = plugin.on_message(PluginContext.from_legacy('口袋帕佬', _ctx('口袋帕佬')))
        assert zombie.type.value == 'REPLY'
        assert zombie.reply == 'zombie handled: 末日'
        assert explore.type.value == 'REPLY'
        assert explore.reply == 'zombie handled: 探索 超市'
        assert non_zombie.type.value == 'PASS'
        assert calls == ['末日', '探索 超市']
    finally:
        zombie_base.try_handle = original_try_handle


def test_plugin_host_routes_zombie_through_canonical_chain() -> None:
    calls: list[str] = []
    original_try_handle = zombie_base.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': f'zombie plugin: {content}'}

        zombie_base.try_handle = fake_try_handle
        host = build_default_plugin_host(services=PluginServices())
        result = host.dispatch_message(PluginContext.from_legacy('基地', _ctx('基地')))
        assert result.reply == 'zombie plugin: 基地'
        assert result.plugin == 'zombie'
        assert calls == ['基地']
    finally:
        zombie_base.try_handle = original_try_handle


def test_non_at_zombie_uses_top_level_plugin_boundary() -> None:
    calls: list[str] = []
    original_try_handle = zombie_base.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': 'non-at zombie handled'}

        zombie_base.try_handle = fake_try_handle
        context = _ctx('末日')
        context['_plugin_dispatch_named'] = lambda name, content, legacy_context: (
            ZombiePlugin(services=PluginServices()).on_message(PluginContext.from_legacy(content, legacy_context)).to_legacy()
            if name == 'zombie' else None
        )
        result = non_at_group_commands.route('末日', context)
        assert result is not None
        assert result['reply'] == 'non-at zombie handled'
        assert result['non_at_handler'] == 'zombie'
        assert result['source'] == 'zombie_non_at'
        assert calls == ['末日']
    finally:
        zombie_base.try_handle = original_try_handle


def test_zombie_admin_schema() -> None:
    plugin = ZombiePlugin(
        config={'balance': {'action_recovery_mode': 'relaxed', 'resource_pool_mode': 'scarce'}},
        services=PluginServices(),
    )
    schema = plugin.admin_schema()
    assert schema['name'] == 'zombie'
    assert any(item['key'] == 'balance.action_recovery_mode' for item in schema['settings'])
    assert any(item['key'] == 'balance.resource_pool_mode' for item in schema['settings'])
    assert any(action['key'] == 'repair_zombie_state' for action in schema['actions'])


if __name__ == '__main__':
    test_configured_plugin_order_and_legacy_exclusion()
    test_zombie_plugin_claims_only_zombie_commands()
    test_plugin_host_routes_zombie_through_canonical_chain()
    test_non_at_zombie_uses_top_level_plugin_boundary()
    test_zombie_admin_schema()
    print('OK: zombie plugin verified')
