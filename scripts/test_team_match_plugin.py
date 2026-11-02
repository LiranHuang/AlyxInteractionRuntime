#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.team_match.plugin import TEAM_MATCH_HANDLER_KEY, TeamMatchPlugin  # noqa: E402
from alyx_plugin_runtime.plugin_host import build_default_plugin_host  # noqa: E402
from alyx_plugin_sdk import FrameworkBridge, PluginContext, PluginServices  # noqa: E402
from plugins.team_match import runtime as team_match  # noqa: E402
from plugins.non_at_business import runtime as non_at_group_commands
from alyx_interaction_runtime.app import router as router  # noqa: E402


def _ctx(content: str = '组队') -> dict:
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': '534612161',
        'self_id': '2267236706',
        'message_id': 'team-match-plugin-test-1',
        'content': content,
    }


def _services(sender=lambda *_args, **_kwargs: {'success': True}) -> PluginServices:
    bridge = FrameworkBridge(
        feature_config=lambda _feature: {}, project_root=ROOT, service_root=ROOT / 'alyx_interaction_runtime',
        session_key=lambda value: value, audit_event=lambda _event, _payload: None,
        preview_text=lambda value, _limit: value, safe_group_id=lambda value: value,
        worker_post_json=lambda *_args: {}, send_group_text=lambda *_args, **_kwargs: {},
        mark_group_essence=lambda _message_id: {}, group_segments_sender=sender,
    )
    return PluginServices(framework=bridge)


def test_configured_plugin_order_and_legacy_exclusion() -> None:
    host = build_default_plugin_host(services=_services())
    host.load()
    assert [loaded.name for loaded in host.plugins] == ['wotb', 'economy', 'arsenal', 'deer', 'niuniu', 'pocket_palou', 'zombie', 'farm', 'team_match', 'title', 'comfyui_wai', 'soulx_singing', 'cosyvoice_tts', 'weekly_legion_report', 'multimodal_companion', 'meme_learning', 'memory', 'all_members_counter', 'join_request_admin', 'group_card_audit', 'ping', 'summarize', 'help', 'join_workflows', 'non_at_business', 'interaction_trigger', 'alyx_daily_welfare', 'persona_progression', 'moderation', 'startup_wake_notice', 'acl_admin']
    assert 'legacy_skills' not in {loaded.name for loaded in host.plugins}


def test_team_match_plugin_claims_only_team_commands() -> None:
    calls: list[str] = []
    original_try_handle = team_match.try_handle
    try:
        def fake_try_handle(content, context=None):
            text = str(content)
            calls.append(text)
            if text == '组队':
                return {'handled': True, 'reply': f'team handled: {text}'}
            return None

        team_match.try_handle = fake_try_handle
        plugin = TeamMatchPlugin(config={}, services=_services())
        team = plugin.on_message(PluginContext.from_legacy('组队', _ctx()))
        non_team = plugin.on_message(PluginContext.from_legacy('我的农场', _ctx('我的农场')))
        assert team.type.value == 'REPLY'
        assert team.reply == 'team handled: 组队'
        assert team.plugin == 'team_match'
        assert non_team.type.value == 'PASS'
        assert calls == ['组队', '我的农场']
    finally:
        team_match.try_handle = original_try_handle


def test_plugin_host_routes_team_match_through_canonical_chain() -> None:
    calls: list[str] = []
    original_try_handle = team_match.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': f'team plugin: {content}'}

        team_match.try_handle = fake_try_handle
        host = build_default_plugin_host(services=_services())
        result = host.dispatch_message(PluginContext.from_legacy('组队', _ctx('组队')))
        assert result.reply == 'team plugin: 组队'
        assert result.plugin == 'team_match'
        assert calls == ['组队']
    finally:
        team_match.try_handle = original_try_handle


def test_team_match_sender_uses_plugin_setup_framework_bridge() -> None:
    sent: list[tuple[str, list[dict], dict]] = []
    old_bridge = team_match._FRAMEWORK_BRIDGE
    old_dedupe = team_match._should_suppress_outbound_duplicate

    def sender(group_id: str, segments: list[dict], **kwargs) -> dict:
        sent.append((group_id, segments, kwargs))
        return {'success': True}

    try:
        TeamMatchPlugin().setup(_services(sender))
        team_match._should_suppress_outbound_duplicate = lambda *_args, **_kwargs: False
        assert team_match._send_group_text(
            '1072756612', '匹配已开始', ['534612161'], send_source='bridge_test', user_id='534612161',
        ) is True
        assert sent == [(
            '1072756612',
            [
                {'type': 'at', 'data': {'qq': '534612161'}},
                {'type': 'text', 'data': {'text': ' 匹配已开始'}},
            ],
            {'source': 'team_match_bridge_test'},
        )]
        assert team_match._send_group_text(
            '1072756612', '仅预览', ['534612161'], dry_run=True, send_source='dry_run',
        ) is True
        assert len(sent) == 1
        team_match.configure_framework_bridge(None)
        try:
            team_match._send_group_text('1072756612', '必须失败', send_source='missing_bridge')
        except RuntimeError as exc:
            assert str(exc) == 'team match framework bridge is not configured'
        else:
            raise AssertionError('missing framework bridge must fail closed')
    finally:
        team_match.configure_framework_bridge(old_bridge)
        team_match._should_suppress_outbound_duplicate = old_dedupe


def test_non_at_team_match_uses_top_level_plugin_boundary() -> None:
    calls: list[str] = []
    original_try_handle = team_match.try_handle
    try:
        def fake_try_handle(content, context=None):
            calls.append(str(content))
            return {'handled': True, 'reply': 'non-at team handled'}

        team_match.try_handle = fake_try_handle
        ctx = _ctx('组队')
        ctx['_plugin_dispatch_named'] = lambda name, content, context: TeamMatchPlugin(services=PluginServices()).on_message(PluginContext.from_legacy(content, context)).to_legacy() if name == 'team_match' else None
        result = non_at_group_commands.route('组队', ctx)
        assert result is not None
        assert result['reply'] == 'non-at team handled'
        assert result['non_at_handler'] == 'team_match'
        assert result['source'] == 'team_match_non_at'
        assert calls == ['组队']
    finally:
        team_match.try_handle = original_try_handle


def test_team_match_admin_schema() -> None:
    plugin = TeamMatchPlugin(
        config={'matching': {'mode': 'conservative'}, 'tick': {'enabled': False}},
        services=PluginServices(),
    )
    schema = plugin.admin_schema()
    assert schema['name'] == 'team_match'
    assert any(item['key'] == 'matching.mode' for item in schema['settings'])
    assert any(item['key'] == 'tick.enabled' for item in schema['settings'])
    assert any(action['key'] == 'run_team_match_tick' for action in schema['actions'])


if __name__ == '__main__':
    test_configured_plugin_order_and_legacy_exclusion()
    test_team_match_plugin_claims_only_team_commands()
    test_plugin_host_routes_team_match_through_canonical_chain()
    test_team_match_sender_uses_plugin_setup_framework_bridge()
    test_non_at_team_match_uses_top_level_plugin_boundary()
    test_team_match_admin_schema()
    print('OK: team match plugin verified')
