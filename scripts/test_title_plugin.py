#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.title import runtime as title_customization  # noqa: E402
from plugins.title.plugin import TITLE_HANDLER_KEY, TitlePlugin  # noqa: E402
from qqa_core.plugin_host import build_default_plugin_host  # noqa: E402
from qqa_plugin_sdk import PluginContext, PluginServices  # noqa: E402
from plugins.non_at_business import runtime as non_at_group_commands
from qq_agent_service.app import router as router  # noqa: E402


EXPECTED_ORDER = ['wotb', 'economy', 'arsenal', 'deer', 'niuniu', 'pocket_palou', 'zombie', 'farm', 'team_match', 'title', 'comfyui_wai', 'acestep_singing', 'cosyvoice_tts', 'weekly_legion_report', 'multimodal_companion', 'meme_learning', 'memory', 'image_source_test', 'all_members_counter', 'join_request_admin', 'group_card_audit', 'pdf_reader', 'ping', 'summarize', 'help', 'join_workflows', 'non_at_business', 'proactive', 'alyx_daily_welfare', 'persona_progression', 'moderation', 'startup_wake_notice', 'acl_admin']


def _ctx(content: str = '本群南梁 确认') -> dict:
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': '534612161',
        'self_id': '2267236706',
        'message_id': 'title-plugin-test-1',
        'content': content,
    }


def test_configured_plugin_order_and_legacy_exclusion() -> None:
    host = build_default_plugin_host(services=PluginServices())
    host.load()
    assert [loaded.name for loaded in host.plugins][: len(EXPECTED_ORDER)] == EXPECTED_ORDER
    assert 'legacy_skills' not in {loaded.name for loaded in host.plugins}


def test_title_plugin_claims_title_confirmation() -> None:
    calls: list[str] = []
    original_try_handle = title_customization.try_handle
    try:
        def fake_try_handle(content, context=None):
            text = str(content)
            calls.append(text)
            if text == '本群南梁 确认':
                return {'handled': True, 'reply': 'title handled'}
            return None

        title_customization.try_handle = fake_try_handle
        plugin = TitlePlugin(config={}, services=PluginServices())
        title = plugin.on_message(PluginContext.from_legacy('本群南梁 确认', _ctx()))
        non_title = plugin.on_message(PluginContext.from_legacy('组队', _ctx('组队')))
        assert title.type.value == 'REPLY'
        assert title.reply == 'title handled'
        assert title.plugin == 'title'
        assert non_title.type.value == 'PASS'
        assert calls == ['本群南梁 确认', '组队']
    finally:
        title_customization.try_handle = original_try_handle


def test_plugin_host_routes_title_through_canonical_chain() -> None:
    calls: list[str] = []
    original_try_handle = title_customization.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': f'title plugin: {content}'}

        title_customization.try_handle = fake_try_handle
        host = build_default_plugin_host(services=PluginServices())
        result = host.dispatch_message(PluginContext.from_legacy('本群南梁 确认', _ctx()))
        assert result.reply == 'title plugin: 本群南梁 确认'
        assert result.plugin == 'title'
        assert calls == ['本群南梁 确认']
    finally:
        title_customization.try_handle = original_try_handle


def test_non_at_title_uses_top_level_plugin_boundary() -> None:
    calls: list[str] = []
    original_try_handle = title_customization.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': 'non-at title handled'}

        title_customization.try_handle = fake_try_handle
        context = _ctx()
        context['_plugin_dispatch_named'] = lambda name, content, legacy_context: (
            TitlePlugin(services=PluginServices()).on_message(PluginContext.from_legacy(content, legacy_context)).to_legacy()
            if name == 'title' else None
        )
        result = non_at_group_commands.route('本群南梁 确认', context)
        assert result is not None
        assert result['reply'] == 'non-at title handled'
        assert result['non_at_handler'] == 'title'
        assert result['source'] == 'title_non_at'
        assert calls == ['本群南梁 确认']
    finally:
        title_customization.try_handle = original_try_handle


def test_title_admin_schema() -> None:
    plugin = TitlePlugin(
        config={'title_rules': {'max_chars': 6}, 'expiry': {'check_interval_seconds': 120}},
        services=PluginServices(),
    )
    schema = plugin.admin_schema()
    assert schema['name'] == 'title'
    assert any(item['key'] == 'title_rules.max_chars' for item in schema['settings'])
    assert any(item['key'] == 'expiry.check_interval_seconds' for item in schema['settings'])
    assert any(action['key'] == 'run_title_expiry_check' for action in schema['actions'])


if __name__ == '__main__':
    test_configured_plugin_order_and_legacy_exclusion()
    test_title_plugin_claims_title_confirmation()
    test_plugin_host_routes_title_through_canonical_chain()
    test_non_at_title_uses_top_level_plugin_boundary()
    test_title_admin_schema()
    print('OK: title plugin verified')
