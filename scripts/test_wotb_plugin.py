#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.wotb.plugin import WOTB_HANDLER_KEY, WotbPlugin  # noqa: E402
from plugins.wotb import runtime as wotb_runtime  # noqa: E402
from qqa_core.plugin_host import build_default_plugin_host  # noqa: E402
from qqa_plugin_sdk import PluginContext, PluginServices  # noqa: E402
from qq_agent_service.app import router as router  # noqa: E402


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


def test_configured_plugin_order_and_legacy_exclusion() -> None:
    host = build_default_plugin_host(services=PluginServices())
    host.load()
    assert [loaded.name for loaded in host.plugins] == ['wotb', 'economy', 'arsenal', 'deer', 'niuniu', 'pocket_palou', 'zombie', 'farm', 'team_match', 'title', 'comfyui_wai', 'acestep_singing', 'cosyvoice_tts', 'weekly_legion_report', 'multimodal_companion', 'meme_learning', 'memory', 'image_source_test', 'all_members_counter', 'join_request_admin', 'group_card_audit', 'pdf_reader', 'ping', 'summarize', 'help', 'join_workflows', 'non_at_business', 'proactive', 'alyx_daily_welfare', 'persona_progression', 'moderation', 'startup_wake_notice', 'acl_admin']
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
    test_non_wotb_ping_plugin_still_routes()
    test_wotb_admin_schema()
    print('OK: unified WOTB plugin verified')
