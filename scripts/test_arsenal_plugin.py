#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.arsenal.plugin import ARSENAL_HANDLER_KEY, ArsenalPlugin  # noqa: E402
from qqa_core.plugin_host import build_default_plugin_host  # noqa: E402
from qqa_plugin_sdk import PluginContext, PluginServices  # noqa: E402
from qq_agent_service.app import arsenal_orders  # noqa: E402
from plugins.arsenal import runtime as ironblood_arsenal
from plugins.non_at_business import runtime as non_at_group_commands
from qq_agent_service.app import router as router  # noqa: E402


EXPECTED_ORDER = ['wotb', 'economy', 'arsenal', 'deer', 'niuniu', 'pocket_palou', 'zombie', 'farm', 'team_match', 'title', 'weekly_legion_report', 'multimodal_companion', 'meme_learning', 'memory', 'image_source_test', 'all_members_counter', 'join_request_admin', 'group_card_audit', 'group_level', 'pdf_reader', 'ping', 'summarize', 'help', 'join_workflows', 'non_at_business', 'proactive', 'moderation']


def _ctx(content: str = '铁血军火库') -> dict:
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': '534612161',
        'self_id': '2267236706',
        'message_id': 'arsenal-plugin-test-1',
        'content': content,
    }


def test_configured_plugin_order_and_legacy_exclusion() -> None:
    host = build_default_plugin_host(services=PluginServices())
    host.load()
    assert [loaded.name for loaded in host.plugins][: len(EXPECTED_ORDER)] == EXPECTED_ORDER
    assert 'legacy_skills' not in {loaded.name for loaded in host.plugins}


def test_arsenal_plugin_claims_arsenal_commands() -> None:
    original_try_handle = ironblood_arsenal.try_handle
    try:
        ironblood_arsenal.try_handle = lambda content, context=None: {'handled': True, 'reply': f'arsenal handled: {content}'}
        plugin = ArsenalPlugin(config={}, services=PluginServices())
        result = plugin.on_message(PluginContext.from_legacy('铁血军火库', _ctx()))
        assert result.type.value == 'REPLY'
        assert result.plugin == 'arsenal'
        assert result.reply == 'arsenal handled: 铁血军火库'
        assert result.payload.get('arsenal_handler') == 'ironblood_arsenal'
    finally:
        ironblood_arsenal.try_handle = original_try_handle


def test_economy_does_not_claim_arsenal_commands() -> None:
    original_try_handle = ironblood_arsenal.try_handle
    try:
        ironblood_arsenal.try_handle = lambda content, context=None: {'handled': True, 'reply': f'arsenal handled: {content}'}
        result = router._route_plugins('铁血军火库', _ctx())
        assert isinstance(result, dict)
        assert result.get('handled') is True
        assert result.get('reply') == 'arsenal handled: 铁血军火库'
        assert result.get('plugin') == 'arsenal' or result.get('arsenal_handler') == 'ironblood_arsenal'
    finally:
        ironblood_arsenal.try_handle = original_try_handle


def test_non_at_arsenal_uses_top_level_plugin_boundary() -> None:
    original_try_handle = ironblood_arsenal.try_handle
    try:
        ironblood_arsenal.try_handle = lambda content, context=None: {'handled': True, 'reply': 'non-at arsenal handled'}
        ctx = _ctx('军火库')
        ctx['_plugin_dispatch_named'] = lambda name, content, context: ArsenalPlugin(services=PluginServices()).on_message(PluginContext.from_legacy(content, context)).to_legacy() if name == 'arsenal' else None
        result = non_at_group_commands.route('军火库', ctx)
        assert result is not None
        assert result['reply'] == 'non-at arsenal handled'
        assert result['non_at_handler'] == 'arsenal'
        assert result['source'] == 'arsenal_non_at'
    finally:
        ironblood_arsenal.try_handle = original_try_handle


def test_arsenal_plugin_claims_private_payment_digit_session() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        old_paths = {
            'ARSENAL_DIR': arsenal_orders.ARSENAL_DIR,
            'SESSIONS_PATH': arsenal_orders.SESSIONS_PATH,
            'LOCK_PATH': arsenal_orders.LOCK_PATH,
        }
        try:
            root = Path(tmp)
            arsenal_orders.ARSENAL_DIR = root
            arsenal_orders.SESSIONS_PATH = root / 'user_sessions.json'
            arsenal_orders.LOCK_PATH = root / 'orders.lock'
            arsenal_orders.set_session('10001', {'step': 'payment', 'order_id': 'ARMTEST001'})
            original_try_handle = ironblood_arsenal.try_handle
            calls = []
            try:
                def fake_try_handle(content, context=None):
                    calls.append((content, dict(context or {})))
                    return {'handled': True, 'reply': '付款分支已接管', 'action': 'arsenal_payment_wait'}

                ironblood_arsenal.try_handle = fake_try_handle
                plugin = ArsenalPlugin(config={}, services=PluginServices())
                context = PluginContext.from_legacy('1', {**_ctx('1'), 'scene': 'private', 'group_id': '', 'user_id': '10001'})
                result = plugin.on_message(context)
                assert result.type.value == 'REPLY'
                assert result.plugin == 'arsenal'
                assert result.reply == '付款分支已接管'
                assert calls and calls[0][0] == '1'
            finally:
                ironblood_arsenal.try_handle = original_try_handle
        finally:
            for name, value in old_paths.items():
                setattr(arsenal_orders, name, value)


def test_arsenal_plugin_claims_private_credentials_session_text() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        old_paths = {
            'ARSENAL_DIR': arsenal_orders.ARSENAL_DIR,
            'SESSIONS_PATH': arsenal_orders.SESSIONS_PATH,
            'LOCK_PATH': arsenal_orders.LOCK_PATH,
        }
        try:
            root = Path(tmp)
            arsenal_orders.ARSENAL_DIR = root
            arsenal_orders.SESSIONS_PATH = root / 'user_sessions.json'
            arsenal_orders.LOCK_PATH = root / 'orders.lock'
            arsenal_orders.set_session('10001', {'step': 'collect_credentials', 'order_id': 'ARMTEST002'})
            original_try_handle = ironblood_arsenal.try_handle
            calls = []
            try:
                def fake_try_handle(content, context=None):
                    calls.append((content, dict(context or {})))
                    return {'handled': True, 'reply': '凭据分支已接管', 'action': 'arsenal_credentials_submitted'}

                ironblood_arsenal.try_handle = fake_try_handle
                plugin = ArsenalPlugin(config={}, services=PluginServices())
                credential_text = 'test@example.com\nDummyPassword123!'
                context = PluginContext.from_legacy(
                    credential_text,
                    {**_ctx(credential_text), 'scene': 'private', 'group_id': '', 'user_id': '10001', 'raw_text': credential_text},
                )
                result = plugin.on_message(context)
                assert result.type.value == 'REPLY'
                assert result.plugin == 'arsenal'
                assert result.reply == '凭据分支已接管'
                assert calls and calls[0][0] == credential_text
            finally:
                ironblood_arsenal.try_handle = original_try_handle
        finally:
            for name, value in old_paths.items():
                setattr(arsenal_orders, name, value)


def test_arsenal_admin_schema() -> None:
    plugin = ArsenalPlugin(config={'catalog': {'mode': 'custom'}, 'orders': {'review_mode': 'manual'}}, services=PluginServices())
    schema = plugin.admin_schema()
    assert schema['name'] == 'arsenal'
    assert any(item['key'] == 'catalog.mode' for item in schema['settings'])
    assert any(item['key'] == 'orders.review_mode' for item in schema['settings'])
    assert schema['actions'] == []
    assert schema['status']['handlers'] == [ARSENAL_HANDLER_KEY]
    assert 'catalog_live_update' in schema['status']


if __name__ == '__main__':
    test_configured_plugin_order_and_legacy_exclusion()
    test_arsenal_plugin_claims_arsenal_commands()
    test_economy_does_not_claim_arsenal_commands()
    test_non_at_arsenal_uses_top_level_plugin_boundary()
    test_arsenal_plugin_claims_private_payment_digit_session()
    test_arsenal_plugin_claims_private_credentials_session_text()
    test_arsenal_admin_schema()
    print('OK: arsenal plugin verified')
