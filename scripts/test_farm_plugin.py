#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.farm.plugin import FARM_HANDLER_KEY, FarmPlugin  # noqa: E402
from qqa_core.plugin_host import build_default_plugin_host  # noqa: E402
from qqa_plugin_sdk import PluginContext, PluginServices  # noqa: E402
from plugins.farm import runtime as ironblood_farm
from plugins.non_at_business import runtime as non_at_group_commands
from qq_agent_service.app import router as router  # noqa: E402


def _ctx(content: str = '我的农场') -> dict:
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': '534612161',
        'self_id': '2267236706',
        'message_id': 'farm-plugin-test-1',
        'content': content,
    }


def test_configured_plugin_order_and_legacy_exclusion() -> None:
    host = build_default_plugin_host(services=PluginServices())
    host.load()
    assert [loaded.name for loaded in host.plugins] == ['wotb', 'economy', 'arsenal', 'deer', 'niuniu', 'pocket_palou', 'zombie', 'farm', 'team_match', 'title', 'comfyui_wai', 'acestep_singing', 'cosyvoice_tts', 'weekly_legion_report', 'multimodal_companion', 'meme_learning', 'memory', 'image_source_test', 'all_members_counter', 'join_request_admin', 'group_card_audit', 'pdf_reader', 'ping', 'summarize', 'help', 'join_workflows', 'non_at_business', 'proactive', 'alyx_daily_welfare', 'persona_progression', 'moderation', 'startup_wake_notice', 'acl_admin']
    assert 'legacy_skills' not in {loaded.name for loaded in host.plugins}


def test_farm_plugin_claims_only_farm_commands() -> None:
    calls: list[str] = []
    original_try_handle = ironblood_farm.try_handle
    try:
        def fake_try_handle(content, context=None):
            text = str(content)
            calls.append(text)
            if text == '我的农场':
                return {'handled': True, 'reply': f'farm handled: {text}'}
            return None

        ironblood_farm.try_handle = fake_try_handle
        plugin = FarmPlugin(config={}, services=PluginServices())
        farm = plugin.on_message(PluginContext.from_legacy('我的农场', _ctx()))
        non_farm = plugin.on_message(PluginContext.from_legacy('组队', _ctx('组队')))
        assert farm.type.value == 'REPLY'
        assert farm.reply == 'farm handled: 我的农场'
        assert farm.plugin == 'farm'
        assert non_farm.type.value == 'PASS'
        assert calls == ['我的农场', '组队']
    finally:
        ironblood_farm.try_handle = original_try_handle


def test_plugin_host_routes_farm_through_canonical_chain() -> None:
    calls: list[str] = []
    original_try_handle = ironblood_farm.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': f'farm plugin: {content}'}

        ironblood_farm.try_handle = fake_try_handle
        host = build_default_plugin_host(services=PluginServices())
        result = host.dispatch_message(PluginContext.from_legacy('农场帮助', _ctx('农场帮助')))
        assert result.reply == 'farm plugin: 农场帮助'
        assert result.plugin == 'farm'
        assert calls == ['农场帮助']
    finally:
        ironblood_farm.try_handle = original_try_handle


def test_non_at_farm_uses_top_level_plugin_boundary() -> None:
    calls: list[str] = []
    original_try_handle = ironblood_farm.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': 'non-at farm handled'}

        ironblood_farm.try_handle = fake_try_handle
        context = _ctx('我的农场')
        context['_plugin_dispatch_named'] = lambda name, content, legacy_context: (
            FarmPlugin(services=PluginServices()).on_message(PluginContext.from_legacy(content, legacy_context)).to_legacy()
            if name == 'farm' else None
        )
        result = non_at_group_commands.route('我的农场', context)
        assert result is not None
        assert result['reply'] == 'non-at farm handled'
        assert result['non_at_handler'] == 'farm'
        assert result['source'] == 'farm_non_at'
        assert calls == ['我的农场']
    finally:
        ironblood_farm.try_handle = original_try_handle


def test_farm_admin_schema() -> None:
    plugin = FarmPlugin(
        config={'economy': {'price_mode': 'balanced'}, 'growth': {'energy_mode': 'relaxed'}, 'rendering': {'status_card_mode': 'fast_preview'}},
        services=PluginServices(),
    )
    schema = plugin.admin_schema()
    assert schema['name'] == 'farm'
    assert any(item['key'] == 'economy.price_mode' for item in schema['settings'])
    assert any(item['key'] == 'growth.energy_mode' for item in schema['settings'])
    assert any(item['key'] == 'rendering.status_card_mode' for item in schema['settings'])
    assert any(action['key'] == 'repair_farm_state' for action in schema['actions'])


if __name__ == '__main__':
    test_configured_plugin_order_and_legacy_exclusion()
    test_farm_plugin_claims_only_farm_commands()
    test_plugin_host_routes_farm_through_canonical_chain()
    test_non_at_farm_uses_top_level_plugin_boundary()
    test_farm_admin_schema()
    print('OK: farm plugin verified')
