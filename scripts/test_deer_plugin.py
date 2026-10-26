#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.deer import runtime as deer_checkin  # noqa: E402
from plugins.deer.plugin import DEER_HANDLER_KEY, DeerPlugin  # noqa: E402
from qqa_core.plugin_host import build_default_plugin_host  # noqa: E402
from qqa_plugin_sdk import PluginContext, PluginServices  # noqa: E402
from plugins.non_at_business import runtime as non_at_group_commands
from qq_agent_service.app import router as router  # noqa: E402


def _ctx(content: str = '鹿') -> dict:
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': '534612161',
        'self_id': '2267236706',
        'message_id': 'deer-plugin-test-1',
        'content': content,
    }


def test_configured_plugin_order_and_legacy_exclusion() -> None:
    host = build_default_plugin_host(services=PluginServices())
    host.load()
    assert [loaded.name for loaded in host.plugins] == ['wotb', 'economy', 'arsenal', 'deer', 'niuniu', 'pocket_palou', 'zombie', 'farm', 'team_match', 'title', 'comfyui_wai', 'acestep_singing', 'cosyvoice_tts', 'weekly_legion_report', 'multimodal_companion', 'meme_learning', 'memory', 'image_source_test', 'all_members_counter', 'join_request_admin', 'group_card_audit', 'pdf_reader', 'ping', 'summarize', 'help', 'join_workflows', 'non_at_business', 'proactive', 'alyx_daily_welfare', 'persona_progression', 'moderation', 'startup_wake_notice', 'acl_admin']
    assert 'legacy_skills' not in {loaded.name for loaded in host.plugins}


def test_deer_plugin_claims_only_deer_commands() -> None:
    calls: list[str] = []
    original_try_handle = deer_checkin.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': f'deer handled: {content}'}

        deer_checkin.try_handle = fake_try_handle
        plugin = DeerPlugin(config={}, services=PluginServices())
        deer = plugin.on_message(PluginContext.from_legacy('鹿', _ctx()))
        non_deer = plugin.on_message(PluginContext.from_legacy('我的牛牛', _ctx('我的牛牛')))
        assert deer.type.value == 'REPLY'
        assert deer.reply == 'deer handled: 鹿'
        assert deer.plugin == 'deer'
        assert non_deer.type.value == 'PASS'
        assert calls == ['鹿']
    finally:
        deer_checkin.try_handle = original_try_handle


def test_plugin_host_routes_deer_through_canonical_chain() -> None:
    calls: list[str] = []
    original_try_handle = deer_checkin.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': f'deer plugin: {content}'}

        deer_checkin.try_handle = fake_try_handle
        host = build_default_plugin_host(services=PluginServices())
        result = host.dispatch_message(PluginContext.from_legacy('签到', _ctx('签到')))
        assert result.reply == 'deer plugin: 签到'
        assert result.plugin == 'deer'
        assert calls == ['签到']
    finally:
        deer_checkin.try_handle = original_try_handle


def test_non_at_deer_uses_top_level_plugin_boundary() -> None:
    calls: list[str] = []
    original_try_handle = deer_checkin.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': 'non-at deer handled'}

        deer_checkin.try_handle = fake_try_handle
        context = _ctx('鹿')
        context['_plugin_dispatch_named'] = lambda name, content, legacy_context: (
            DeerPlugin(services=PluginServices()).on_message(PluginContext.from_legacy(content, legacy_context)).to_legacy()
            if name == 'deer' else None
        )
        result = non_at_group_commands.route('鹿', context)
        assert result is not None
        assert result['reply'] == 'non-at deer handled'
        assert result['non_at_handler'] == 'deer'
        assert result['source'] == 'deer_non_at'
        assert calls == ['鹿']
    finally:
        deer_checkin.try_handle = original_try_handle


def test_deer_admin_schema() -> None:
    plugin = DeerPlugin(
        config={'calendar': {'render_mode': 'fast_preview', 'allow_makeup': False}},
        services=PluginServices(),
    )
    schema = plugin.admin_schema()
    assert schema['name'] == 'deer'
    assert any(item['key'] == 'calendar.render_mode' for item in schema['settings'])
    assert any(item['key'] == 'calendar.allow_makeup' for item in schema['settings'])
    assert any(action['key'] == 'repair_deer_calendar' for action in schema['actions'])


if __name__ == '__main__':
    test_configured_plugin_order_and_legacy_exclusion()
    test_deer_plugin_claims_only_deer_commands()
    test_plugin_host_routes_deer_through_canonical_chain()
    test_non_at_deer_uses_top_level_plugin_boundary()
    test_deer_admin_schema()
    print('OK: deer plugin verified')
