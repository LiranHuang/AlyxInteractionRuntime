#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.arsenal.plugin import ARSENAL_HANDLER_KEY, ArsenalPlugin  # noqa: E402
from alyx_plugin_runtime.plugin_host import build_default_plugin_host  # noqa: E402
from alyx_plugin_sdk import PluginContext, PluginServices  # noqa: E402
from plugins.arsenal import arsenal_orders, arsenal_session_lifecycle  # noqa: E402
from plugins.wotb import binding as wotb_binding  # noqa: E402
from plugins.arsenal import runtime as ironblood_arsenal
from plugins.wotb import runtime as wotb_stats
from plugins.non_at_business import runtime as non_at_group_commands
from alyx_interaction_runtime.app import router as router  # noqa: E402


EXPECTED_ORDER = ['wotb', 'economy', 'arsenal', 'deer', 'niuniu', 'pocket_palou', 'zombie', 'farm', 'team_match', 'title', 'comfyui_wai', 'soulx_singing', 'cosyvoice_tts', 'weekly_legion_report', 'multimodal_companion', 'meme_learning', 'memory', 'all_members_counter', 'join_request_admin', 'group_card_audit', 'ping', 'summarize', 'help', 'join_workflows', 'non_at_business', 'interaction_trigger', 'alyx_daily_welfare', 'persona_progression', 'moderation', 'startup_wake_notice', 'acl_admin']


def _ctx(content: str = '铁血军火库') -> dict:
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': '534612161',
        'self_id': '2267236706',
        'message_id': 'arsenal-plugin-test-1',
        'content': content,
    }


def test_private_arsenal_image_reply_declares_bundled_delivery(monkeypatch):
    import plugins.arsenal.plugin as module
    monkeypatch.setattr(module, 'looks_like_arsenal_command', lambda *_: True)
    monkeypatch.setattr(module.ironblood_arsenal, 'try_handle', lambda *_: {
        'handled': True, 'action': 'arsenal_discount', 'reply': '选中商品\nMEDIA:/m/product.png',
    })
    ctx = {**_ctx('1'), 'scene': 'private', 'group_id': ''}
    result = ArsenalPlugin(config={}, services=PluginServices()).on_message(PluginContext.from_legacy('1', ctx)).to_legacy()
    assert result['reply_delivery']['bundle_text_images'] is True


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


def test_arsenal_plugin_claims_private_main_menu_controls_from_qqma_chat() -> None:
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
            original_try_handle = ironblood_arsenal.try_handle
            calls = []
            try:
                def fake_try_handle(content, context=None):
                    calls.append(content)
                    return {'handled': True, 'reply': f'主菜单已处理：{content}', 'action': 'private_main_menu'}

                ironblood_arsenal.try_handle = fake_try_handle
                plugin = ArsenalPlugin(config={}, services=PluginServices())
                for command in ('1', '6', '13', '0', '#', '88'):
                    arsenal_orders.set_session('10001', {'step': 'qqma_chat'})
                    context = PluginContext.from_legacy(
                        command,
                        {**_ctx(command), 'scene': 'private', 'group_id': '', 'user_id': '10001'},
                    )
                    result = plugin.on_message(context)
                    assert result.type.value == 'REPLY', (command, result.to_legacy())
                    assert result.plugin == 'arsenal'
                    assert result.reply == f'主菜单已处理：{command}'
                assert calls == ['1', '6', '13', '0', '#', '88']

                arsenal_orders.set_session('10001', {'step': 'qqma_chat'})
                prose = PluginContext.from_legacy(
                    '今天打得怎么样',
                    {**_ctx('今天打得怎么样'), 'scene': 'private', 'group_id': '', 'user_id': '10001'},
                )
                prose_result = plugin.on_message(prose)
                assert prose_result.type.value == 'PASS'

                return_session = {'step': 'arsenal_menu', 'updated_at': '2999-01-01T00:00:00+00:00'}
                for command in ('1', '6', '13'):
                    arsenal_orders.set_session('10001', {'step': 'qqma_chat', 'return_session': return_session})
                    context = PluginContext.from_legacy(
                        command,
                        {**_ctx(command), 'scene': 'private', 'group_id': '', 'user_id': '10001'},
                    )
                    result = plugin.on_message(context)
                    assert result.type.value == 'PASS', (command, result.to_legacy())
                assert calls == ['1', '6', '13', '0', '#', '88']
            finally:
                ironblood_arsenal.try_handle = original_try_handle
        finally:
            for name, value in old_paths.items():
                setattr(arsenal_orders, name, value)


def test_arsenal_plugin_real_private_chat_entry_handles_missing_binding() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        old_order_paths = {
            'ARSENAL_DIR': arsenal_orders.ARSENAL_DIR,
            'SESSIONS_PATH': arsenal_orders.SESSIONS_PATH,
            'LOCK_PATH': arsenal_orders.LOCK_PATH,
        }
        old_bindings_path = wotb_stats.BINDINGS_PATH
        old_binding_env = dict(wotb_binding._ENV)  # noqa: SLF001
        try:
            root = Path(tmp)
            arsenal_orders.ARSENAL_DIR = root
            arsenal_orders.SESSIONS_PATH = root / 'user_sessions.json'
            arsenal_orders.LOCK_PATH = root / 'orders.lock'
            wotb_stats.BINDINGS_PATH = root / 'wotb_bindings.json'
            env_without_legacy_scope_helper = {
                key: value for key, value in vars(wotb_stats).items() if key != '_get_scope_bindings'
            }
            wotb_binding.configure(env_without_legacy_scope_helper)
            arsenal_orders.set_session('10001', {'step': 'qqma_chat'})
            plugin = ArsenalPlugin(config={}, services=PluginServices())
            context = PluginContext.from_legacy(
                '1',
                {**_ctx('1'), 'scene': 'private', 'group_id': '', 'user_id': '10001'},
            )
            result = plugin.on_message(context)
            assert result.type.value == 'REPLY', result.to_legacy()
            assert result.plugin == 'arsenal'
            assert '绑定 WOTB 账号' in result.reply

            arsenal_orders.set_session('10001', {'step': 'qqma_chat'})
            arsenal_context = PluginContext.from_legacy(
                '6',
                {**_ctx('6'), 'scene': 'private', 'group_id': '', 'user_id': '10001'},
            )
            arsenal_result = plugin.on_message(arsenal_context)
            assert arsenal_result.type.value == 'REPLY', arsenal_result.to_legacy()
            assert arsenal_result.plugin == 'arsenal'
            assert '【铁血军火库】' in arsenal_result.reply
            assert (arsenal_orders.get_session('10001') or {}).get('step') == 'arsenal_menu'
        finally:
            wotb_binding.configure(old_binding_env)
            wotb_stats.BINDINGS_PATH = old_bindings_path
            for name, value in old_order_paths.items():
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
                assert result.payload.get('qqma_unread_instruction_interaction') is False
                assert result.payload.get('qqma_unread_instruction_reply') is True
                assert calls and calls[0][0] == credential_text
            finally:
                ironblood_arsenal.try_handle = original_try_handle
        finally:
            for name, value in old_paths.items():
                setattr(arsenal_orders, name, value)


def test_arsenal_claim_audit_redacts_credentials_and_keeps_commands(monkeypatch) -> None:
    events = []
    session = {'step': 'collect_credentials'}
    monkeypatch.setattr(ironblood_arsenal, '_session', lambda _user_id: dict(session))
    monkeypatch.setattr(ironblood_arsenal, 'try_handle', lambda *_: {
        'handled': True, 'reply': 'ok', 'action': 'arsenal_credentials_submitted_auto_confirmed',
    })
    plugin = ArsenalPlugin(services=PluginServices(logger=lambda event, data: events.append((event, data))))
    secret = 'unlabelled-account\nDummyPassword123!'
    context = PluginContext.from_legacy(secret, {**_ctx(secret), 'scene': 'private', 'group_id': ''})
    plugin.on_message(context)
    assert events[-1][0] == 'arsenal_plugin_claimed'
    assert events[-1][1]['command'] == '[redacted]'
    assert 'DummyPassword123!' not in repr(events)

    # Collection can return a different action (or a legacy string), and the
    # handler may change the session before the audit is written.
    def switch_session(*_):
        session['step'] = 'collect_server'
        return {'handled': True, 'reply': 'ok', 'action': 'arsenal_collect_server'}
    monkeypatch.setattr(ironblood_arsenal, 'try_handle', switch_session)
    result = plugin.on_message(context)
    assert events[-1][1]['command'] == '[redacted]'
    assert result.payload['qqma_unread_instruction_interaction'] is False
    session['step'] = 'collect_credentials'
    monkeypatch.setattr(ironblood_arsenal, 'try_handle', lambda *_: 'ok')
    result = plugin.on_message(context)
    assert events[-1][1]['command'] == '[redacted]'
    assert result.payload['qqma_unread_instruction_interaction'] is False
    assert result.payload['qqma_unread_instruction_reply'] is True

    # Action classification still protects a credential result if the session
    # snapshot is missing, while ordinary commands retain their preview.
    session['step'] = 'payment'
    monkeypatch.setattr(ironblood_arsenal, 'try_handle', lambda *_: {
        'handled': True, 'reply': 'ok', 'action': 'arsenal_collect_credentials',
    })
    command_context = PluginContext.from_legacy('军火库', {**_ctx('军火库'), 'scene': 'private', 'group_id': ''})
    plugin.on_message(command_context)
    assert events[-1][1]['command'] == '[redacted]'
    monkeypatch.setattr(ironblood_arsenal, 'try_handle', lambda *_: {
        'handled': True, 'reply': 'ok', 'action': 'arsenal_menu',
    })
    plugin.on_message(command_context)
    assert events[-1][1]['command'] == '军火库'


def test_arsenal_input_sensitivity_read_only_operation(tmp_path, monkeypatch) -> None:
    import json
    from plugins.arsenal.plugin import ARSENAL_INPUT_SENSITIVITY_OPERATION

    path = tmp_path / 'sessions.json'
    monkeypatch.setattr(arsenal_orders, 'SESSIONS_PATH', path)
    events = []
    plugin = ArsenalPlugin(services=PluginServices(logger=lambda event, data: events.append((event, data))))

    def classify(scene, user_id):
        context = PluginContext.from_legacy('', {
            **_ctx(''), '_alyx_internal_operation': ARSENAL_INPUT_SENSITIVITY_OPERATION,
            '_alyx_internal_payload': {'scene': scene, 'user_id': user_id},
        })
        result = plugin.on_message(context)
        assert result.payload['arsenal_operation'] == ARSENAL_INPUT_SENSITIVITY_OPERATION
        return result.payload['decision']['sensitivity']

    assert classify('private', 'alice') == 'unknown'  # Missing store is not proof of safety.
    assert not path.exists()
    path.write_text(json.dumps({'sessions': {
        'alice': {'step': 'collect_credentials'},
        'bob': {'step': 'payment'},
        'bad': {'step': 'future_unknown_step'},
    }}), encoding='utf-8')
    before = path.read_bytes()
    assert classify('private', 'alice') == 'sensitive'
    assert classify('private', 'bob') == 'non_sensitive'
    assert classify('private', 'other') == 'non_sensitive'
    assert classify('private', 'bad') == 'unknown'
    assert classify('private', '') == 'unknown'
    assert classify('unexpected', 'alice') == 'unknown'
    assert classify('group', 'alice') == 'non_sensitive'
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]
    assert events == []
    path.write_text('{broken', encoding='utf-8')
    assert classify('private', 'alice') == 'unknown'
    path.write_text('{"sessions": {"alice": null}}', encoding='utf-8')
    assert classify('private', 'alice') == 'unknown'


def test_arsenal_admin_schema() -> None:
    plugin = ArsenalPlugin(config={'catalog': {'mode': 'custom'}, 'orders': {'review_mode': 'manual'}}, services=PluginServices())
    schema = plugin.admin_schema()
    assert schema['name'] == 'arsenal'
    assert any(item['key'] == 'catalog.mode' for item in schema['settings'])
    assert any(item['key'] == 'orders.review_mode' for item in schema['settings'])
    assert schema['actions'] == []
    assert schema['status']['handlers'] == [ARSENAL_HANDLER_KEY]
    assert 'catalog_live_update' in schema['status']


def test_catalog_model_final_uses_air_task_correlation_and_stays_internal() -> None:
    observed: list[tuple[str, str]] = []
    notified: list[bool] = []
    original_observe = arsenal_session_lifecycle.mark_model_final_observed
    original_notify = arsenal_session_lifecycle.notify_coordinator
    try:
        arsenal_session_lifecycle.mark_model_final_observed = (
            lambda run_id, *, model_output_id: observed.append((run_id, model_output_id)) or {}
        )
        arsenal_session_lifecycle.notify_coordinator = lambda: notified.append(True)
        plugin = ArsenalPlugin(services=PluginServices())
        result = plugin.service.postprocess_qqma_output(
            {'reply': 'machine result', 'metadata': {}, 'audit_events': [], 'media': [], 'delivery_effects': []},
            {
                'task_type': 'arsenal_catalog_update_dispatch',
                'turn_context': {'model_final_correlation': {
                    'source_run_id': 'arsenal-run-1', 'task_id': 'air-task-1',
                }},
            },
        )
    finally:
        arsenal_session_lifecycle.mark_model_final_observed = original_observe
        arsenal_session_lifecycle.notify_coordinator = original_notify

    assert observed == [('arsenal-run-1', 'air-task-1')]
    assert notified == [True]
    assert result['reply'] == ''
    assert result['metadata']['air_output_disposition'] == 'handled'
    assert result['audit_events'] == [{
        'event_type': 'arsenal_catalog_update_terminal_observed',
        'payload': {'run_id': 'arsenal-run-1', 'output_id': 'air-task-1'},
    }]


if __name__ == '__main__':
    test_configured_plugin_order_and_legacy_exclusion()
    test_arsenal_plugin_claims_arsenal_commands()
    test_economy_does_not_claim_arsenal_commands()
    test_non_at_arsenal_uses_top_level_plugin_boundary()
    test_arsenal_plugin_claims_private_payment_digit_session()
    test_arsenal_plugin_claims_private_main_menu_controls_from_qqma_chat()
    test_arsenal_plugin_real_private_chat_entry_handles_missing_binding()
    test_arsenal_plugin_claims_private_credentials_session_text()
    test_arsenal_admin_schema()
    print('OK: arsenal plugin verified')
