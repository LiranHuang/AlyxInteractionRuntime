#!/usr/bin/env python3
from __future__ import annotations

import ast
import asyncio
import json
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qqa_core import PluginHost, PluginRuntime
from qqa_plugin_sdk import FrameworkBridge, PluginContext, PluginManifest, PluginResult, PluginResultType, PluginServices


def test_target_load_then_full_load_is_once_and_priority_ordered() -> None:
    import qqa_core.plugin_host as host_module

    calls: list[str] = []

    class Plugin:
        def __init__(self, name: str) -> None:
            self.name = name

        def setup(self, _services) -> None:
            calls.append(self.name)

    original = host_module.importlib.import_module

    class Module:
        pass

    def fake_import(name: str):
        module = Module()
        module.create_plugin = lambda _config, _services: Plugin(name)
        return module

    host_module.importlib.import_module = fake_import
    try:
        host = PluginHost([
            PluginManifest(name='late', module='late', priority=20),
            PluginManifest(name='target', module='target', priority=10),
            PluginManifest(name='disabled', module='disabled', enabled=False),
        ])
        assert host.get_service('late').name == 'late'
        assert calls == ['late']
        host.load()
        assert calls == ['late', 'target']
        assert [loaded.name for loaded in host.plugins] == ['target', 'late']
        host.load()
        assert calls == ['late', 'target']
    finally:
        host_module.importlib.import_module = original


def test_main_uses_only_manifest_declared_admitted_ingress_routing() -> None:
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert 'def _plugin_route_service(' not in source
    assert '.get_service(' not in source
    assert 'def _dispatch_named_plugin(' in source
    assert 'def _named_plugin_mapping_decision(' not in source
    assert 'non_at_business' not in source
    assert 'resolve_configured_admitted_message_ingress_router(tm_ctx)' in source


def test_main_has_no_retired_unowned_helpers() -> None:
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    for helper in ('_guess_task_type', '_read_json', '_write_json', '_prune_qqma_executed_message_ids', '_mark_qqma_message_executing_once'):
        assert f'def {helper}(' not in source
    for symbol in ('QQMA_EXECUTED_MESSAGE_TTL_SECONDS', 'QQMA_EXECUTED_MESSAGE_MAX', 'QQMA_EXECUTED_MESSAGE_LOCK', 'QQMA_EXECUTED_MESSAGE_IDS'):
        assert symbol not in source
    for retired_weekly_asset_symbol in ('WEEKLY_REPORTS_DIR', 'static_weekly_report', '/static/weekly_reports'):
        assert retired_weekly_asset_symbol not in source


def test_air_turn_runtime_is_the_only_router_to_delivery_orchestrator() -> None:
    main_source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    runtime_source = (ROOT / 'app/air_turn_runtime.py').read_text(encoding='utf-8')
    assert 'AirTurnRuntime(dependencies).guarded(request)' in main_source
    for retired in ('def _process_adapter_message_async(', 'def _process_adapter_message_guarded(', 'def _legacy_process_adapter_message_async('):
        assert retired not in main_source
    for retired in ('OUTBOUND_DEDUPE_PATH', 'OUTBOUND_DEDUPE_TTL_SECONDS', '_normalize_dedupe_content', '_outbound_dedupe_key', '_should_send_outbound_once'):
        assert retired not in main_source
    assert 'deps.handle_message(' in runtime_source
    assert 'deps.send_group_reply(' in runtime_source
    assert 'deps.send_private_reply(' in runtime_source


def test_weekly_public_asset_delivery_has_no_legacy_authorization_path() -> None:
    source = (ROOT / 'plugins/weekly_legion_report/runtime.py').read_text(encoding='utf-8')
    outbound = source[source.index('def _image_send_ref('):source.index('def _weekly_send_confirmed(')]
    assert 'QQAGENT_OUTBOUND_IMAGE_BASE_URL' not in outbound
    assert 'file://' not in outbound
    assert '_framework_bridge().public_asset_url(' in outbound


def test_router_has_no_unreferenced_legacy_helpers() -> None:
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    for helper in (
        '_submit_newcomer_followup_non_at_message',
        '_observed_subsession_lane',
        '_extra_usage_charge_text',
        '_text_with_at_mentions',
        '_observed_cache_message_id',
    ):
        assert f'def {helper}(' not in source
    assert 'render_text_with_at_mentions' not in source
    assert 'def _prepare_image_tool_sources(' not in source
    assert 'from qq_agent_service.app.router import _prepare_image_tool_sources' not in (ROOT / 'plugins/memory/plugin.py').read_text(encoding='utf-8')
    assert 'dispatch_named_plugin_legacy' in source
    assert 'render_text_preserving_context_mentions' in source
    assert 'hashlib.sha256(' in source
    assert 'from qq_agent_service.app.acl import acl_summary' not in source
    assert 'parse_acl_command(content)' not in source


def test_mirror_uses_only_generic_output_stages_for_arsenal_machine_output() -> None:
    mirror = (ROOT / 'qq_agent_service/app/qqma_session_mirror.py').read_text(encoding='utf-8')
    arsenal = (ROOT / 'plugins/arsenal/plugin.py').read_text(encoding='utf-8')
    manifest = (ROOT / 'qq_agent_service/config/plugins.yaml').read_text(encoding='utf-8')
    assert 'qqma_recharge_action_wrapper' not in mirror
    assert 'arsenal_session_lifecycle' not in mirror
    assert 'handle_recharge_action_output' not in mirror
    assert 'arsenal.qqma_output_postprocess.v1' in manifest
    assert 'def postprocess_qqma_output(' in arsenal
    assert "from plugins.arsenal import qqma_output" in arsenal


def test_interaction_trigger_has_no_business_maintenance_boundary() -> None:
    proactive_plugin = (ROOT / 'plugins/interaction_trigger/plugin.py').read_text(encoding='utf-8')
    proactive_runtime = (ROOT / 'plugins/interaction_trigger/runtime.py').read_text(encoding='utf-8')
    arsenal = (ROOT / 'plugins/arsenal/plugin.py').read_text(encoding='utf-8')
    manifest = (ROOT / 'qq_agent_service/config/plugins.yaml').read_text(encoding='utf-8')
    for forbidden in (
        'arsenal_catalog_update_flow', 'qqma_recharge_watchdog', 'merit_economy',
        'plugins.pocket_palou', 'plugins.farm', 'plugins.alyx_daily_welfare', 'plugins.moderation.actions',
    ):
        assert forbidden not in proactive_runtime
    assert "optional_service('arsenal')" not in proactive_plugin
    assert "optional_service('economy')" not in proactive_plugin
    assert "optional_service('farm')" not in proactive_plugin
    assert "optional_service('pocket_palou')" not in proactive_plugin
    assert "optional_service('alyx_daily_welfare')" not in proactive_plugin
    assert "optional_service('moderation')" in proactive_plugin
    assert 'def _arsenal_catalog_service(' not in proactive_runtime
    assert 'def _arsenal_recharge_service(' not in proactive_runtime
    assert 'def _economy_service(' not in proactive_runtime
    assert 'def _farm_service(' not in proactive_runtime
    assert 'def _pocket_palou_service(' not in proactive_runtime
    assert 'def _daily_welfare_service(' not in proactive_runtime
    assert 'def _moderation_service(' in proactive_runtime
    assert 'from plugins.arsenal import (' in arsenal
    assert 'maintenance as arsenal_maintenance' in arsenal
    assert 'arsenal_maintenance.run_once' in arsenal
    plugins = {item.get('name'): item for item in yaml.safe_load(manifest)['plugins']}
    trigger = plugins['interaction_trigger']
    assert trigger['module'] == 'plugins.interaction_trigger.plugin' and trigger['enabled'] is True
    assert plugins['arsenal']['config']['maintenance']['poll_seconds'] == 15
    assert plugins['economy']['config']['lifecycle']['startup']['operation'] == 'economy.maintenance_start.v1'
    assert plugins['farm']['config']['lifecycle']['startup']['operation'] == 'farm.maintenance_start.v1'
    assert plugins['pocket_palou']['config']['lifecycle']['startup']['operation'] == 'pocket_palou.maintenance_start.v1'


def test_acl_core_exposes_only_acl_facts_and_acl_admin_owns_optional_wotb_presentation() -> None:
    core = (ROOT / 'qq_agent_service/app/acl.py').read_text(encoding='utf-8')
    sdk_bridge = (ROOT / 'qqa_plugin_sdk/framework_bridge.py').read_text(encoding='utf-8')
    app_bridge = (ROOT / 'qq_agent_service/app/framework_bridge.py').read_text(encoding='utf-8')
    acl_admin = (ROOT / 'plugins/acl_admin/plugin.py').read_text(encoding='utf-8')
    for retired in ('def acl_summary(', 'get_wotb_bindings_path', '_load_global_wotb_bindings', '_division_alias', '_clan_from_binding'):
        assert retired not in core
    assert 'AclRoleSummaryReader' not in sdk_bridge
    assert 'acl_role_summary_reader' not in sdk_bridge
    assert 'def acl_role_summary(' not in sdk_bridge
    assert 'acl_summary' not in app_bridge
    assert 'acl_role_summary_reader' not in app_bridge
    assert "plugin_service('wotb')" in acl_admin
    assert 'qq_agent_service.app' not in acl_admin


def test_startup_wake_notice_uses_only_the_framework_bridge() -> None:
    source = (ROOT / 'plugins/startup_wake_notice/runtime.py').read_text(encoding='utf-8')
    for forbidden in (
        'from qq_agent_service.app.config_service import',
        'from qq_agent_service.app.group_registry import',
        'from qq_agent_service.app.outbound_service import',
    ):
        assert forbidden not in source
    assert '_framework().runtime_config()' in source
    assert "_framework().feature_groups('startup_wake_notice')" in source
    assert "_framework().feature_enabled(group_id, 'startup_wake_notice')" in source
    assert '_framework().send_group_text(' in source


def test_all_members_counter_uses_only_the_framework_bridge() -> None:
    source = (ROOT / 'plugins/all_members_counter/runtime.py').read_text(encoding='utf-8')
    for forbidden in (
        'from qq_agent_service.app.acl import',
        'from qq_agent_service.app.config_service import',
        'from qq_agent_service.app.group_registry import',
    ):
        assert forbidden not in source
    assert "_framework().feature_config('all_members_counter')" in source
    assert "_framework().feature_enabled(group_id, 'all_members_counter')" in source
    assert '_framework().is_leader_or_above(user_id)' in source
    assert '_framework().is_system_master(user_id)' in source


def test_zombie_uses_only_the_framework_bridge() -> None:
    source = (ROOT / 'plugins/zombie/runtime.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.group_registry import' not in source
    assert "_framework().feature_enabled(str(ctx.get('group_id') or ''), 'zombie_base')" in source


def test_farm_crop_reminder_sender_is_framework_bridge_owned() -> None:
    runtime_source = (ROOT / 'plugins/farm/runtime.py').read_text(encoding='utf-8')
    plugin_source = (ROOT / 'plugins/farm/plugin.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.outbound_service import' not in runtime_source
    assert 'def configure_framework_bridge(' in runtime_source
    assert 'return _framework_bridge().send_group_text(*args, **kwargs)' in runtime_source
    assert 'sender = send_func or send_group_text' in runtime_source
    assert 'ironblood_farm.configure_framework_bridge(services.framework_bridge())' in plugin_source


def test_title_owner_notice_sender_is_framework_bridge_owned() -> None:
    runtime_source = (ROOT / 'plugins/title/runtime.py').read_text(encoding='utf-8')
    plugin_source = (ROOT / 'plugins/title/plugin.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.outbound_service import' not in runtime_source
    assert 'def configure_framework_bridge(' in runtime_source
    assert 'return _framework_bridge().send_group_text(*args, **kwargs)' in runtime_source
    assert 'title_customization.configure_framework_bridge(services.framework_bridge())' in plugin_source


def test_pocket_palou_outbound_senders_are_framework_bridge_owned() -> None:
    runtime_source = (ROOT / 'plugins/pocket_palou/runtime.py').read_text(encoding='utf-8')
    plugin_source = (ROOT / 'plugins/pocket_palou/plugin.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.outbound_service import' not in runtime_source
    assert 'def configure_framework_bridge(' in runtime_source
    assert 'return _framework_bridge().send_group_text(*args, **kwargs)' in runtime_source
    assert runtime_source.count('sender = send_func or send_group_text') == 3
    assert 'pocket_palou.configure_framework_bridge(services.framework_bridge())' in plugin_source


def test_deer_calendar_segments_are_framework_bridge_owned() -> None:
    runtime_source = (ROOT / 'plugins/deer/runtime.py').read_text(encoding='utf-8')
    plugin_source = (ROOT / 'plugins/deer/plugin.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.outbound_service import' not in runtime_source
    assert 'def configure_framework_bridge(' in runtime_source
    assert 'return _framework_bridge().send_group_segments(*args, **kwargs)' in runtime_source
    assert runtime_source.count('send_group_segments(group_id, segments, source=\'deer_checkin\')') == 1
    assert 'deer_checkin.configure_framework_bridge(services.framework_bridge())' in plugin_source


def test_team_match_segments_are_framework_bridge_owned() -> None:
    runtime_source = (ROOT / 'plugins/team_match/runtime.py').read_text(encoding='utf-8')
    plugin_source = (ROOT / 'plugins/team_match/plugin.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.outbound_service import' not in runtime_source
    assert 'def configure_framework_bridge(' in runtime_source
    assert 'return _framework_bridge().send_group_segments(*args, **kwargs)' in runtime_source
    assert runtime_source.count('send_group_segments(group_id, segments, source=f\'team_match_{str(send_source or "unknown")}\')') == 1
    assert 'team_match.configure_framework_bridge(services.framework_bridge())' in plugin_source


def test_alyx_daily_welfare_group_reply_is_framework_bridge_owned() -> None:
    runtime_source = (ROOT / 'plugins/alyx_daily_welfare/runtime.py').read_text(encoding='utf-8')
    plugin_source = (ROOT / 'plugins/alyx_daily_welfare/plugin.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.outbound_service import' not in runtime_source
    assert 'def configure_framework_bridge(' in runtime_source
    assert 'return _framework_bridge().send_group_reply(*args, **kwargs)' in runtime_source
    assert runtime_source.count('sent = send_group_reply(') == 1
    assert 'runtime.configure_framework_bridge(services.framework_bridge())' in plugin_source


def test_equal_priority_target_load_converges_to_manifest_order() -> None:
    import qqa_core.plugin_host as host_module

    imported: list[str] = []
    dispatched: list[str] = []

    class Module:
        pass

    class Plugin:
        def __init__(self, name: str) -> None:
            self.name = name

        def on_message(self, _context):
            dispatched.append(self.name)
            if self.name == 'first':
                return PluginResult.pass_()
            return PluginResult.reply_('handled')

    original = host_module.importlib.import_module

    def fake_import(name: str):
        imported.append(name)
        module = Module()
        module.create_plugin = lambda _config, _services: Plugin(name)
        return module

    host_module.importlib.import_module = fake_import
    try:
        host = PluginHost([
            PluginManifest(name='first', module='first', priority=10),
            PluginManifest(name='second', module='second', priority=10),
        ])
        assert host.get_service('second').name == 'second'
        assert imported == ['second']
        assert [loaded.name for loaded in host.plugins] == ['second']
        assert host.get_service('first').name == 'first'
        assert [loaded.name for loaded in host.plugins] == ['first', 'second']
        host.load()
        assert imported == ['second', 'first']
        result = host.dispatch_message(PluginContext(content='ordinary dispatch'))
        assert result.type == PluginResultType.REPLY and result.plugin == 'second'
        assert dispatched == ['first', 'second']
    finally:
        host_module.importlib.import_module = original


def test_declared_dependency_loads_before_consumer_regardless_of_manifest_order() -> None:
    import qqa_core.plugin_host as host_module

    calls: list[str] = []

    class Plugin:
        def __init__(self, name: str) -> None:
            self.name = name
            self.service = self

        def setup(self, services) -> None:
            if self.name == 'consumer':
                assert services.plugin_service('provider').name == 'provider'
            calls.append(self.name)

    original = host_module.importlib.import_module

    class Module:
        pass

    def fake_import(name: str):
        module = Module()
        module.create_plugin = lambda _config, _services: Plugin(name)
        return module

    host_module.importlib.import_module = fake_import
    try:
        host = PluginHost([
            PluginManifest(name='consumer', module='consumer', priority=10, depends_on=['provider']),
            PluginManifest(name='provider', module='provider', priority=20),
        ])
        assert host.get_service('consumer').name == 'consumer'
        assert calls == ['provider', 'consumer']
        assert [loaded.name for loaded in host.plugins] == ['consumer', 'provider']
    finally:
        host_module.importlib.import_module = original


def test_invalid_dependency_graph_fails_closed() -> None:
    missing = PluginHost([
        PluginManifest(name='consumer', module='consumer', depends_on=['disabled']),
        PluginManifest(name='disabled', module='disabled', enabled=False),
    ])
    try:
        missing.get_service('consumer')
    except RuntimeError as exc:
        assert str(exc) == 'plugin_dependency_unavailable: consumer -> disabled'
    else:
        raise AssertionError('disabled dependency must fail closed')

    cycle = PluginHost([
        PluginManifest(name='first', module='first', depends_on=['second']),
        PluginManifest(name='second', module='second', depends_on=['first']),
    ])
    try:
        cycle.get_service('first')
    except RuntimeError as exc:
        assert str(exc).startswith('plugin_dependency_cycle:')
    else:
        raise AssertionError('dependency cycle must fail closed')


def test_event_broadcast_is_priority_ordered_enabled_only_and_failure_isolated() -> None:
    import qqa_core.plugin_host as host_module

    imported: list[str] = []
    received: list[str] = []
    audits: list[tuple[str, dict]] = []

    class Module:
        pass

    class Plugin:
        def __init__(self, name: str) -> None:
            self.name = name

        def on_event(self, event):
            received.append(self.name)
            assert event['event_type'] == 'test.event.v1'
            if self.name == 'broken':
                raise RuntimeError('expected listener failure')
            return PluginResult.handoff(plugin=self.name, payload={'seen': self.name})

    original = host_module.importlib.import_module

    def fake_import(name: str):
        assert name != 'disabled'
        imported.append(name)
        module = Module()
        module.create_plugin = lambda _config, _services: Plugin(name)
        return module

    host_module.importlib.import_module = fake_import
    try:
        host = PluginHost([
            PluginManifest(name='late', module='late', priority=30),
            PluginManifest(name='broken', module='broken', priority=20),
            PluginManifest(name='early', module='early', priority=10),
            PluginManifest(name='disabled', module='disabled', priority=1, enabled=False),
        ], services=PluginServices(logger=lambda event_type, payload: audits.append((event_type, payload))))
        runtime = PluginRuntime()
        runtime._host = host
        outcomes = runtime.emit_event({'event_type': 'test.event.v1'})
        assert imported == ['early', 'broken', 'late']
        assert received == ['early', 'broken', 'late']
        assert [item.plugin for item in outcomes] == ['early', 'broken', 'late']
        assert [item.result.type for item in outcomes] == [PluginResultType.HANDOFF, PluginResultType.ERROR, PluginResultType.HANDOFF]
        assert any(event_type == 'plugin_event_error' and payload['plugin'] == 'broken' for event_type, payload in audits)
    finally:
        host_module.importlib.import_module = original


def test_event_broadcast_uses_manifest_order_after_lazy_equal_priority_load() -> None:
    import qqa_core.plugin_host as host_module

    received: list[str] = []

    class Module:
        pass

    class Plugin:
        def __init__(self, name: str) -> None:
            self.name = name

        def on_event(self, _event):
            received.append(self.name)
            return PluginResult.handoff(plugin=self.name)

    original = host_module.importlib.import_module

    def fake_import(name: str):
        module = Module()
        module.create_plugin = lambda _config, _services: Plugin(name)
        return module

    host_module.importlib.import_module = fake_import
    try:
        host = PluginHost([
            PluginManifest(name='first', module='first', priority=10),
            PluginManifest(name='second', module='second', priority=10),
        ])
        assert host.get_service('second').name == 'second'
        outcomes = host.emit_event({'event_type': 'test.equal_priority.v1'})
        assert received == ['first', 'second']
        assert [item.plugin for item in outcomes] == ['first', 'second']
    finally:
        host_module.importlib.import_module = original


def test_domain_plugins_own_their_qqma_event_effects_and_audits() -> None:
    from plugins.meme_learning.plugin import MemeLearningPlugin
    from plugins.moderation.plugin import ModerationPlugin
    from plugins.memory import runtime as memory_runtime
    from plugins.memory.plugin import MemoryPlugin

    audits: list[tuple[str, dict]] = []
    services = PluginServices(logger=lambda event_type, payload: audits.append((event_type, payload)))

    inbound: dict = {}
    original_record = memory_runtime.record_inbound_activity
    memory_runtime.record_inbound_activity = lambda **kwargs: inbound.update(kwargs)
    try:
        memory = MemoryPlugin(services=services)
        assert memory.on_event({'event_type': 'qqa.inbound_activity.v1', 'payload': {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'text': 'hello'}}).type == PluginResultType.HANDOFF
    finally:
        memory_runtime.record_inbound_activity = original_record
    assert inbound == {'route_scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'text': 'hello'}

    meme = MemeLearningPlugin(services=services)
    observed: dict = {}
    meme.observe_qqma_metadata = lambda metadata, **kwargs: observed.update({'metadata': metadata, **kwargs}) or {'accepted': True}
    result = meme.on_event({'event_type': 'qqa.qqma_metadata_observed.v1', 'payload': {'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'text': 'hello', 'metadata': {'x': 1}}})
    assert result.type == PluginResultType.HANDOFF and result.payload == {'learning': {'accepted': True}}
    assert observed == {'metadata': {'x': 1}, 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'text': 'hello'}

    moderation = ModerationPlugin(services=services)
    applied: dict = {}
    moderation.apply_actions = lambda actions, **kwargs: applied.update({'actions': actions, **kwargs}) or [{'action': 'mute'}]
    result = moderation.on_event({'event_type': 'qqa.qqma_moderation_actions.v1', 'payload': {'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'actions': [{'action': 'mute'}], 'dry_run': True}})
    assert result.type == PluginResultType.HANDOFF and result.payload == {'results': [{'action': 'mute'}]}
    assert applied == {'actions': [{'action': 'mute'}], 'group_id': 'g1', 'source_user_id': 'u1', 'source_message_id': 'm1', 'dry_run': True}
    assert {event_type for event_type, _payload in audits} >= {'meme_learning_qqma_metadata_observed', 'qqma_moderation_actions_applied'}


def test_router_only_emits_generic_events_for_plugin_owned_effects() -> None:
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    for forbidden in ('record_inbound_activity(', 'observe_qqma_metadata(', '.apply_actions('):
        assert forbidden not in source, forbidden
    for event_type in ('qqa.inbound_activity.v1', 'qqa.qqma_metadata_observed.v1', 'qqa.qqma_moderation_actions.v1'):
        assert event_type in source, event_type
    assert 'def emit_plugin_event(' in source


def test_retired_proactive_inbound_activity_operation_is_absent_from_runtime_sources() -> None:
    main_source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    plugin_source = (ROOT / 'plugins/interaction_trigger/plugin.py').read_text(encoding='utf-8')
    assert '_proactive_inbound_activity_record' not in main_source
    assert 'def _message_has_bot_mention(' not in main_source
    assert 'proactive.inbound_activity_record.v1' not in main_source
    assert 'proactive.inbound_activity_record.v1' not in plugin_source
    assert 'INBOUND_ACTIVITY_RECORD_OPERATION' not in plugin_source


def test_plugin_runtimes_have_no_dead_snowluma_config_path_declarations() -> None:
    wotb_source = (ROOT / 'plugins/wotb/runtime.py').read_text(encoding='utf-8')
    group_card_source = (ROOT / 'plugins/group_card_audit/runtime.py').read_text(encoding='utf-8')
    assert 'SNOWLUMA_CFG_PATH' not in wotb_source
    assert 'SNOWLUMA_CFG_PATH' not in group_card_source
    assert '/home/leon/OpenClawWorkspaces/QQAgent/config/adapters/snowluma.yaml' not in wotb_source
    assert 'AUDIT_LOG_PATH = QQAGENT_ROOT /' in group_card_source


def test_wotb_news_watcher_is_plugin_owned() -> None:
    core_watcher = ROOT / 'qq_agent_service/app/wotb_news_watcher.py'
    plugin_watcher = ROOT / 'plugins/wotb/news_watcher.py'
    runtime_source = (ROOT / 'plugins/wotb/runtime.py').read_text(encoding='utf-8')
    assert not core_watcher.exists()
    assert plugin_watcher.is_file()
    assert 'from plugins.wotb.news_watcher import check_once' in runtime_source


def test_plugin_manifest_declares_equivalent_scopes_and_stable_priority_ties() -> None:
    import yaml

    plugins = yaml.safe_load((ROOT / 'qq_agent_service/config/plugins.yaml').read_text(encoding='utf-8'))['plugins']
    by_name = {entry['name']: entry for entry in plugins}
    expected_scope = {'default': 'enabled', 'enabled_groups': [], 'disabled_groups': []}
    expected_names = {
        'wotb', 'comfyui_wai', 'soulx_singing', 'cosyvoice_tts',
        'image_source_test', 'all_members_counter', 'join_request_admin', 'group_card_audit',
        'ping', 'summarize', 'help', 'join_workflows',
        'non_at_business', 'interaction_trigger', 'persona_progression', 'moderation', 'startup_wake_notice', 'acl_admin',
    }
    assert {name for name, entry in by_name.items() if entry.get('enabled') and entry.get('config', {}).get('scope') == expected_scope} >= expected_names
    for priority, expected_names in {
        44: ('title', 'comfyui_wai'),
        45: ('soulx_singing', 'cosyvoice_tts', 'weekly_legion_report'),
        46: ('multimodal_companion', 'meme_learning'),
        59: ('interaction_trigger', 'alyx_daily_welfare'),
        60: ('persona_progression', 'moderation'),
    }.items():
        assert tuple(entry['name'] for entry in plugins if entry['priority'] == priority) == expected_names


def test_prompt_fragment_operations_are_plugin_owned() -> None:
    from plugins.meme_learning.plugin import MemeLearningPlugin
    from plugins.moderation.plugin import ModerationPlugin, QQMA_GROUP_MODERATION_CONTEXT_BLOCK

    moderation = ModerationPlugin()
    result = moderation.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'moderation.qqma_prompt_fragments.v1', '_qqa_internal_payload': {'scene': 'group', 'group_id': 'g1', 'task_type': 'chat'}})).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'available', 'fragments': [{
        'slot': 'group_moderation', 'priority': 10, 'lines': QQMA_GROUP_MODERATION_CONTEXT_BLOCK.splitlines(),
    }]}
    result = moderation.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'moderation.qqma_prompt_fragments.v1', '_qqa_internal_payload': {'scene': 'group', 'group_id': 'g1', 'task_type': 'group_proactive_topic'}})).to_legacy()
    assert isinstance(result, dict) and result['decision']['fragments'][0]['priority'] == 20
    meme = MemeLearningPlugin()
    meme.prompt_context = lambda *, group_id, limit: f'{group_id}:{limit}'
    result = meme.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'meme_learning.qqma_prompt_fragments.v1', '_qqa_internal_payload': {'group_id': 'g1', 'task_type': 'chat'}})).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'available', 'fragments': [{
        'slot': 'meme_learning', 'priority': 74, 'lines': ['g1:8'],
    }]}
    result = meme.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'meme_learning.qqma_prompt_fragments.v1', '_qqa_internal_payload': {'group_id': 'g1', 'task_type': 'group_proactive_topic'}})).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'available', 'fragments': []}
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    backend_source = (ROOT / 'qq_agent_service/app/openclaw_persistent_backend.py').read_text(encoding='utf-8')
    proactive_source = (ROOT / 'plugins/interaction_trigger/plugin.py').read_text(encoding='utf-8')
    assert 'def _prompt_plugin_fragments' not in source
    assert 'moderation.qqma_prompt_capability.v1' not in source
    assert 'meme_learning.qqma_prompt_context.v1' not in source
    assert 'moderation_capability' not in source
    assert 'meme_learning_prompt_context' not in source
    assert 'QQMA_GROUP_MODERATION_CONTEXT_BLOCK' not in backend_source
    assert 'def _group_moderation_context_lines' not in backend_source
    assert 'meme_learning_prompt_context' not in backend_source
    assert 'qq_agent_service.app.plugin_dispatch' not in proactive_source
    assert "_plugin_service('moderation')" not in source
    assert "_plugin_service('meme_learning')" not in source


def test_meme_learning_management_operation_is_plugin_owned_and_fails_closed() -> None:
    from app import main
    from plugins.meme_learning.plugin import MemeLearningPlugin

    plugin = MemeLearningPlugin()
    request = {'action': 'list', 'actor_user_id': 'owner'}
    plugin.run_action = lambda received: {'ok': True, 'action': received['action']}
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'meme_learning.http_management_action.v1',
        '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'http_success', 'status': 200, 'body': {'ok': True, 'action': 'list'}}
    plugin.run_action = lambda _received: (_ for _ in ()).throw(PermissionError('owner_required'))
    denied = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'meme_learning.http_management_action.v1',
        '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(denied, dict) and denied['decision'] == {'outcome': 'http_denied', 'status': 403, 'detail': 'owner_required'}
    plugin.run_action = lambda _received: (_ for _ in ()).throw(ValueError('bad action'))
    bad_request = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'meme_learning.http_management_action.v1',
        '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(bad_request, dict) and bad_request['decision'] == {'outcome': 'http_rejected', 'status': 400, 'detail': 'bad action'}
    for producer in (
        lambda _received: (_ for _ in ()).throw(RuntimeError('state failure')),
        lambda _received: 'malformed result',
    ):
        plugin.run_action = producer
        failed = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': 'meme_learning.http_management_action.v1',
            '_qqa_internal_payload': {'request': request},
        })).to_legacy()
        assert isinstance(failed, dict) and failed['decision'] == {'outcome': 'http_failed', 'status': 500, 'detail': 'meme_learning_action_failed'}
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert 'internal_leon_meme_action' not in source
    assert '_meme_learning_management_decision' not in source
    assert 'meme_learning.management_action.v1' not in source


def test_wotb_soft_route_operations_are_plugin_owned() -> None:
    from app import main
    from plugins.wotb.plugin import WOTB_JOIN_CARD_GAME_ID_CANDIDATES_OPERATION, WotbPlugin

    plugin = WotbPlugin()
    plugin.service.handle_priority = lambda content, context: {'handled': True, 'reply': content + context['group_id']}
    plugin.service.looks_like_command = lambda text, context: text == context['content']
    plugin.service.extract_game_id_candidates_from_card = lambda text: ['_BA_Ushio_Noa_'] if text == 'card raw' else []
    cases = [
        ('wotb.priority_handle.v1', {'content': 'x', 'context': {'group_id': 'g1'}}, {'result': {'handled': True, 'reply': 'xg1'}}),
        ('wotb.command_classification.v1', {'text': 'x', 'context': {'content': 'x'}}, {'matches': True}),
    ]
    for operation, payload, expected in cases:
        result = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': operation, '_qqa_internal_payload': payload})).to_legacy()
        assert isinstance(result, dict) and result['decision'] == expected
    card_result = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': WOTB_JOIN_CARD_GAME_ID_CANDIDATES_OPERATION, '_qqa_internal_payload': {'text': 'card raw'}})).to_legacy()
    assert isinstance(card_result, dict) and card_result['decision'] == {'candidates': ['_BA_Ushio_Noa_']}

    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert '.binding_for_user(' not in source
    assert '.handle_priority(' not in source
    assert '.looks_like_command(' not in source
    main_source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    main_tree = ast.parse(main_source)
    air_source = (ROOT / 'app/air_turn_runtime.py').read_text(encoding='utf-8')
    assert '_process_adapter_message_async' not in main_source
    assert '.handle_priority(' not in air_source
    assert 'def _wotb_priority_handle' not in main_source
    retired = {
        '_wotb_join_card_game_id_candidates',
        'parse_join_request_comment',
        'extract_game_id_candidates_from_join_answer',
        '_join_wotb_identity_cfg',
        '_division_from_hint_or_clan',
        '_snowluma_api_call',
        'is_snowluma_success',
    }
    main_functions = {node.name for node in ast.walk(main_tree) if isinstance(node, ast.FunctionDef)}
    assert not (retired & main_functions)


def test_team_match_due_task_processing_is_plugin_owned_and_nonblocking() -> None:
    from app import main
    from plugins.team_match.plugin import TeamMatchPlugin

    plugin = TeamMatchPlugin()
    due_context = {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'content': 'hello'}
    seen: list[dict] = []
    plugin.service.process_due_tasks = lambda received: seen.append(dict(received))
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'team_match.due_task_processing.v1',
        '_qqa_internal_payload': {'context': due_context},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'processed': True}
    assert seen == [due_context]
    plugin.service.process_due_tasks = lambda _received: (_ for _ in ()).throw(RuntimeError('due-task failure'))
    failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'team_match.due_task_processing.v1',
        '_qqa_internal_payload': {'context': due_context},
    })).to_legacy()
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'team_match.due_task_processing.v1',
        '_qqa_internal_payload': {'context': 'bad'},
    })).to_legacy()
    assert isinstance(failed, dict) and failed['decision'] == {'outcome': 'failed'}
    assert isinstance(malformed, dict) and malformed['decision'] == {'outcome': 'failed'}

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert 'def _process_team_match_due_tasks' not in source
    assert 'def _team_match_keyword_hit' not in source
    assert 'team_match.keyword_classification.v1' not in source
    assert 'team_match_non_at_forwarding_to_qqma' not in source
    assert '_submit_selected_observed_non_at' not in source


def test_wotb_security_operations_fail_closed_and_reject_truthy_malformed_values() -> None:
    from qq_agent_service.app import router
    from plugins.wotb.plugin import WotbPlugin

    bridge_calls: list[tuple[str, str]] = []
    plugin_audits: list[tuple[str, dict]] = []
    bridge = FrameworkBridge(
        feature_config=lambda _feature: {}, project_root=ROOT, service_root=ROOT / 'qq_agent_service',
        session_key=lambda value: value, audit_event=lambda _event, _payload: None,
        preview_text=lambda value, _limit: value, safe_group_id=lambda value: value,
        worker_post_json=lambda *_args: {}, send_group_text=lambda *_args, **_kwargs: {},
        mark_group_essence=lambda _message_id: {},
        feature_enabled_lookup=lambda group_id, feature: bridge_calls.append((group_id, feature)) or (group_id == 'g1' and feature == 'chat_gate'),
    )
    plugin = WotbPlugin(services=PluginServices(framework=bridge, logger=lambda event, payload: plugin_audits.append((event, payload))))
    plugin.service.is_identity_bypass_command_text = lambda text: text == '确认绑定'
    identity_inputs: list[str] = []
    plugin.service.chat_gate_identity_check = lambda context, content: identity_inputs.append(content) or {'allowed': content == context['content']}
    bypass = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'wotb.chat_gate_bypass_decision.v1', '_qqa_internal_payload': {'text': '确认绑定', 'help_command': False, 'acl_command': False}})).to_legacy()
    gate = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'wotb.chat_gate_identity_check.v1', '_qqa_internal_payload': {'context': {'user_id': 'u1', 'content': 'x'}, 'content': 'x'}})).to_legacy()
    applicability = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'wotb.chat_gate_applicability.v1', '_qqa_internal_payload': {'context': {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1'}}})).to_legacy()
    composite = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'wotb.chat_gate_decision.v1', '_qqa_internal_payload': {'context': {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'content': 'x'}, 'content': 'x', 'bypass_text': 'x', 'help_command': False, 'acl_command': False, 'trusted_identity': False}})).to_legacy()
    assert isinstance(bypass, dict) and bypass['decision'] == {'outcome': 'bypass'}
    assert isinstance(gate, dict) and gate['decision'] == {'gate': {'allowed': True}}
    assert isinstance(applicability, dict) and applicability['decision'] == {'outcome': 'apply'}
    assert isinstance(composite, dict) and composite['decision'] == {'outcome': 'allow'}
    assert bridge_calls == [('g1', 'chat_gate')]
    raw_identity = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'wotb.chat_gate_decision.v1', '_qqa_internal_payload': {'context': {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'content': '@Alyx identity'}, 'content': '@Alyx identity', 'bypass_text': 'identity', 'help_command': False, 'acl_command': False, 'trusted_identity': False}})).to_legacy()
    assert isinstance(raw_identity, dict) and raw_identity['decision'] == {'outcome': 'allow'}
    assert identity_inputs[-1] == '@Alyx identity'
    trusted = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'wotb.chat_gate_decision.v1', '_qqa_internal_payload': {'context': {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1'}, 'content': 'ordinary @Alyx', 'bypass_text': 'ordinary', 'help_command': False, 'acl_command': False, 'trusted_identity': True}})).to_legacy()
    assert isinstance(trusted, dict) and trusted['decision'] == {'outcome': 'allow'}
    assert plugin_audits[-1] == ('chat_gate_identity_trusted_adapter_bypass', {'group_id': 'g1', 'user_id': 'u1', 'identity_source': 'qqbot_explicit_mapping'})

    denied_context = {
        'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'gate-denied',
        'content': 'ordinary question', 'mention_stripped_content': 'ordinary question',
        'help_command': False, 'trusted_identity': False,
    }
    plugin.service.handle_priority = lambda *_args: None
    plugin.service.looks_like_command = lambda *_args: False
    plugin.service.chat_gate_identity_check = lambda *_args: (_ for _ in ()).throw(AssertionError('ordinary turn must bypass WoTB identity gate'))
    ordinary = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'wotb.admitted_message_terminal.v1',
        '_qqa_internal_payload': denied_context,
    })).to_legacy()
    assert isinstance(ordinary, dict) and ordinary['decision'] == {'outcome': 'pass'}

    wotb_context = {**denied_context, 'content': '我的战绩', 'mention_stripped_content': '我的战绩'}
    plugin.service.looks_like_command = lambda *_args: True
    plugin.service.chat_gate_identity_check = lambda _context, _content: {'allowed': False, 'reply': '请先完成绑定喵。'}
    denied = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'wotb.admitted_message_terminal.v1',
        '_qqa_internal_payload': wotb_context,
    })).to_legacy()
    assert isinstance(denied, dict) and denied['decision'] == {'outcome': 'handled', 'reply': '请先完成绑定喵。'}

    plugin.service.chat_gate_identity_check = lambda *_args: (_ for _ in ()).throw(RuntimeError('unavailable'))
    unavailable = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'wotb.admitted_message_terminal.v1',
        '_qqa_internal_payload': wotb_context,
    })).to_legacy()
    assert isinstance(unavailable, dict) and unavailable['decision'] == {
        'outcome': 'handled', 'reply': '身份验证服务暂不可用，请稍后再试。',
    }
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert 'is_feature_enabled' not in source
    assert 'get_groups_for_feature' not in source
    assert 'wotb.chat_gate_bypass_decision.v1' not in source
    assert 'wotb.chat_gate_identity_check.v1' not in source
    assert "_plugin_service('wotb')" not in source


def test_help_command_classification_is_plugin_owned_and_fails_closed() -> None:
    from qq_agent_service.app import router
    from plugins.help.plugin import HelpPlugin

    plugin = HelpPlugin()
    seen_text: list[str] = []
    plugin.service.is_help_command = lambda text: seen_text.append(text) or text == 'help'
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'help.command_classification.v1',
        '_qqa_internal_payload': {'text': 'help'},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'is_help': True}
    assert seen_text == ['help']

    original = router._resolve_router_capability
    try:
        router._resolve_router_capability = lambda *_args, **_kwargs: {'is_help': 'true'}
        assert router._is_help_command('help', []) is False
        captured: list[tuple[str, dict]] = []
        router._resolve_router_capability = lambda capability, payload: captured.append((capability, dict(payload))) or {'is_help': True}
        assert router._is_help_command('help', []) is True
        assert captured == [('help-command-classification', {'text': 'help'})]
        router._resolve_router_capability = lambda *_args, **_kwargs: {'is_help': 1}
        assert router._is_help_command('help', []) is False
        router._resolve_router_capability = lambda *_args, **_kwargs: None
        assert router._is_help_command('help', []) is False
    finally:
        router._resolve_router_capability = original
    original_shared = router.shared_resolve_configured_router_capability
    try:
        router.shared_resolve_configured_router_capability = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('unavailable'))
        assert router._resolve_router_capability('help-command-classification', {'text': 'help'}) is None
        assert router._is_help_command('help', []) is False
    finally:
        router.shared_resolve_configured_router_capability = original_shared
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert "_plugin_service('help')" not in source
    assert '.is_help_command(' not in source
    projection = source[source.index('def _is_help_command'):source.index('\n\ndef _iter_file_candidates')]
    assert 'help.command_classification.v1' not in projection
    assert "_request_plugin_decision('help'" not in projection
    import yaml
    configured_help = next(item for item in yaml.safe_load((ROOT / 'qq_agent_service/config/plugins.yaml').read_text(encoding='utf-8'))['plugins'] if item['name'] == 'help')
    assert configured_help['config']['router_capabilities'] == [
        {'name': 'help-command-classification', 'operation': 'help.command_classification.v1'},
    ]


def test_help_terminal_reply_uses_manifest_declared_pre_qqma_hook() -> None:
    from qq_agent_service.app import router
    from plugins.help.plugin import HelpPlugin

    plugin = HelpPlugin()
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'help.pre_qqma_terminal_command.v1',
        '_qqa_internal_payload': {'content': 'help', 'scene': 'group', 'user_id': 'u1', 'group_id': 'g1', 'message_id': 'm1'},
    })).to_legacy()
    assert isinstance(result, dict)
    decision = result.get('decision')
    assert isinstance(decision, dict) and decision.get('outcome') == 'handled'
    assert isinstance(decision.get('reply'), str) and decision['reply'].strip()

    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert 'help_path_hit' not in source
    assert "_route_named_plugin('help', content" not in source
    assert '_resolve_pre_qqma_terminal_command({' in source


def test_team_match_keyword_classification_is_plugin_owned_and_fails_closed() -> None:
    from qq_agent_service.app import router
    from plugins.team_match.plugin import TeamMatchPlugin

    plugin = TeamMatchPlugin()
    seen: list[tuple[str, dict]] = []
    plugin.service.is_keyword_message = lambda text, context: seen.append((text, context)) or text == '我来'
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'team_match.keyword_classification.v1',
        '_qqa_internal_payload': {'text': '我来', 'context': {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1'}},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'keyword_hit': True}
    assert seen == [('我来', {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1'})]

    original = router._route_named_plugin
    try:
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'keyword_hit': 'true'}}
        assert router._request_plugin_decision('team_match', 'team_match.keyword_classification.v1', {'text': '我来'}) == {'keyword_hit': 'true'}
        router._route_named_plugin = lambda *_args, **_kwargs: None
        assert router._request_plugin_decision('team_match', 'team_match.keyword_classification.v1', {'text': '我来'}) is None
    finally:
        router._route_named_plugin = original
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert "_plugin_service('team_match')" not in source
    assert '.is_keyword_message(' not in source


def test_pdf_plugin_is_fully_retired_from_live_runtime() -> None:
    plugin_root = ROOT / 'plugins' / 'pdf_reader'
    for source_name in ('__init__.py', 'plugin.py', 'plugin.yaml', 'runtime.py'):
        assert not (plugin_root / source_name).exists()
    for path in (
        ROOT / 'qq_agent_service' / 'config' / 'plugins.yaml',
        ROOT / 'qq_agent_service' / 'app' / 'router.py',
        ROOT / 'app' / 'qqma_delivery_projection.py',
        ROOT / 'requirements.txt',
    ):
        source = path.read_text(encoding='utf-8')
        assert 'pdf_reader' not in source
        assert 'qqma_input_transform' not in source
    assert 'pypdf' not in (ROOT / 'requirements.txt').read_text(encoding='utf-8')


def test_plugin_owned_private_entry_uses_generic_terminal_and_delivery_contract() -> None:
    from plugins.arsenal.plugin import ARSENAL_PRIVATE_ENTRY_TERMINAL_OPERATION, ArsenalPlugin

    plugin = ArsenalPlugin()
    plugin.service.is_passthrough_chat = lambda _user_id: False
    plugin.service.private_main_menu = lambda user_id, _content: {
        'reply': f'menu:{user_id}', 'auto_chat': {'activated': True},
    }
    payload = {
            'content': 'hello', 'raw_text': 'hello', 'scene': 'private',
            'user_id': 'u1', 'group_id': '', 'message_id': 'm1', 'recent': [],
    }
    result = plugin.on_message(PluginContext.from_legacy('hello', {
        **payload,
        '_qqa_internal_operation': ARSENAL_PRIVATE_ENTRY_TERMINAL_OPERATION,
        '_qqa_internal_payload': payload,
    })).to_legacy()
    assert isinstance(result, dict)
    decision = result.get('decision')
    assert isinstance(decision, dict) and decision.get('outcome') == 'handled'
    assert decision.get('reply') == 'menu:u1'
    assert decision.get('post_primary_delivery') == {
        'job_id': 'private-menu:u1:m1', 'owns_job': True,
    }

    router_source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    projection_source = (ROOT / 'app' / 'qqma_delivery_projection.py').read_text(encoding='utf-8')
    runtime_source = (ROOT / 'app' / 'air_turn_runtime.py').read_text(encoding='utf-8')
    config_source = (ROOT / 'qq_agent_service' / 'config' / 'plugins.yaml').read_text(encoding='utf-8')
    for source in (router_source, projection_source, runtime_source):
        assert 'arsenal' not in source
        assert 'private_main_menu' not in source
    assert 'phase: post_plugin' in config_source
    assert ARSENAL_PRIVATE_ENTRY_TERMINAL_OPERATION in config_source
    assert 'air.primary_delivery_completed.v1' in runtime_source


def test_arsenal_record_catalog_product_is_plugin_owned_and_fails_closed() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.arsenal.plugin import ArsenalPlugin

    plugin = ArsenalPlugin()
    request = {'sku': 'sku-1', 'name': '商品'}
    seen: list[dict] = []
    plugin.service.record_catalog_product = lambda received: seen.append(dict(received)) or {'ok': True, 'recorded': True, 'run_id': 'r1'}
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.record_catalog_product.v1',
        '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {
        'outcome': 'http_success', 'status': 200,
        'body': {'ok': True, 'result': {'ok': True, 'recorded': True, 'run_id': 'r1'}},
    }
    assert seen == [request]
    plugin.service.record_catalog_product = lambda _received: {'ok': False, 'recorded': False, 'reason': 'pending'}
    pending = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.record_catalog_product.v1',
        '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(pending, dict) and pending['decision'] == {
        'outcome': 'http_success', 'status': 200,
        'body': {'ok': False, 'result': {'ok': False, 'recorded': False, 'reason': 'pending'}},
    }
    plugin.service.record_catalog_product = lambda _received: 'malformed result'
    failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.record_catalog_product.v1',
        '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(failed, dict) and failed['decision'] == {
        'outcome': 'http_failed', 'status': 500, 'detail': 'arsenal_recording_product_failed',
    }

    long_failure = 'x' * 400
    plugin.service.record_catalog_product = lambda _received: (_ for _ in ()).throw(RuntimeError(long_failure))
    service_failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.record_catalog_product.v1',
        '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(service_failed, dict) and service_failed['decision'] == {
        'outcome': 'http_failed', 'status': 500, 'detail': long_failure,
    }

    class JsonRequest:
        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body

    class BrokenJsonRequest:
        async def json(self):
            raise ValueError('not json')

    class Runtime:
        def __init__(self, host):
            self.host = host

        def dispatch_configured_http_capability_legacy(self, capability, body):
            return self.host.dispatch_configured_http_capability(capability, body).to_legacy()

    capability = {
        'operation': 'arsenal.record_catalog_product.v1',
        'body_policy': 'nonmapping_to_empty_mapping',
        'failure_detail_policy': 'failed_500_detail_300',
        'unavailable_response': {'status': 500, 'detail': 'arsenal_recording_product_failed'},
    }
    import yaml
    configured_plugins = yaml.safe_load((ROOT / 'qq_agent_service/config/plugins.yaml').read_text(encoding='utf-8'))['plugins']
    configured_arsenal = next(item for item in configured_plugins if item.get('name') == 'arsenal')
    assert configured_arsenal['config']['internal_http_capabilities']['recording-product'] == capability
    manifest = PluginManifest(name='arsenal', module='plugins.arsenal.plugin', config={
        'internal_http_capabilities': {'recording-product': capability},
    })
    host = PluginHost(manifests=[manifest], services=PluginServices())
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': manifest.name, 'priority': manifest.priority})()]
    original_runtime = main.plugin_runtime
    try:
        main.plugin_runtime = lambda: Runtime(host)
        received: list[dict] = []
        plugin.service.record_catalog_product = lambda body: received.append(dict(body)) or {'ok': True, 'recorded': True, 'run_id': 'r1'}
        assert asyncio.run(main.internal_plugin_capability('recording-product', JsonRequest(request))) == {
            'ok': True, 'result': {'ok': True, 'recorded': True, 'run_id': 'r1'},
        }
        for body in ([], 'scalar', None):
            assert asyncio.run(main.internal_plugin_capability('recording-product', JsonRequest(body))) == {
                'ok': True, 'result': {'ok': True, 'recorded': True, 'run_id': 'r1'},
            }
        assert received == [request, {}, {}, {}]
        try:
            asyncio.run(main.internal_plugin_capability('recording-product', BrokenJsonRequest()))
            raise AssertionError('malformed JSON must fail before configured capability dispatch')
        except HTTPException as exc:
            assert exc.status_code == 400 and exc.detail == 'invalid_json'
        plugin.service.record_catalog_product = lambda _body: {'ok': False, 'recorded': False}
        assert asyncio.run(main.internal_plugin_capability('recording-product', JsonRequest(request))) == {
            'ok': False, 'result': {'ok': False, 'recorded': False},
        }
        plugin.service.record_catalog_product = lambda _body: 'malformed'
        try:
            asyncio.run(main.internal_plugin_capability('recording-product', JsonRequest(request)))
            raise AssertionError('malformed service output must fail closed with the legacy token')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'arsenal_recording_product_failed'
        plugin.service.record_catalog_product = lambda _body: (_ for _ in ()).throw(RuntimeError(long_failure))
        try:
            asyncio.run(main.internal_plugin_capability('recording-product', JsonRequest(request)))
            raise AssertionError('service failure must retain the bounded legacy detail')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == long_failure[:300]

        unavailable_manifest = PluginManifest(name='arsenal', module='plugins.arsenal.plugin', enabled=False, config={
            'internal_http_capabilities': {'recording-product': capability},
        })
        main.plugin_runtime = lambda: Runtime(PluginHost(manifests=[unavailable_manifest], services=PluginServices()))
        for _reason in ('disabled',):
            try:
                asyncio.run(main.internal_plugin_capability('recording-product', JsonRequest(request)))
                raise AssertionError('unavailable capability must retain the legacy token')
            except HTTPException as exc:
                assert exc.status_code == 500 and exc.detail == 'arsenal_recording_product_failed'

        unloadable_manifest = PluginManifest(name='arsenal', module='plugins.unloadable_arsenal', config={
            'internal_http_capabilities': {'recording-product': capability},
        })
        main.plugin_runtime = lambda: Runtime(PluginHost(manifests=[unloadable_manifest], services=PluginServices()))
        try:
            asyncio.run(main.internal_plugin_capability('recording-product', JsonRequest(request)))
            raise AssertionError('unloadable capability must retain the legacy token')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'arsenal_recording_product_failed'

        class PassingPlugin:
            def on_message(self, _context):
                return PluginResult.pass_()

        pass_host = PluginHost(manifests=[manifest], services=PluginServices())
        pass_host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': PassingPlugin(), 'name': manifest.name, 'priority': manifest.priority})()]
        main.plugin_runtime = lambda: Runtime(pass_host)
        try:
            asyncio.run(main.internal_plugin_capability('recording-product', JsonRequest(request)))
            raise AssertionError('plugin PASS must retain the legacy token')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'arsenal_recording_product_failed'

        class RaisingPlugin:
            def on_message(self, _context):
                raise RuntimeError('dispatch failure')

        raising_host = PluginHost(manifests=[manifest], services=PluginServices())
        raising_host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': RaisingPlugin(), 'name': manifest.name, 'priority': manifest.priority})()]
        main.plugin_runtime = lambda: Runtime(raising_host)
        try:
            asyncio.run(main.internal_plugin_capability('recording-product', JsonRequest(request)))
            raise AssertionError('plugin dispatch error must retain the legacy token')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'arsenal_recording_product_failed'

        class MalformedPlugin:
            def on_message(self, _context):
                return PluginResult.reply_('', payload={'decision': {'outcome': 'bad'}})

        malformed_host = PluginHost(manifests=[manifest], services=PluginServices())
        malformed_host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': MalformedPlugin(), 'name': manifest.name, 'priority': manifest.priority})()]
        main.plugin_runtime = lambda: Runtime(malformed_host)
        try:
            asyncio.run(main.internal_plugin_capability('recording-product', JsonRequest(request)))
            raise AssertionError('malformed handled capability result must remain generic fail closed')
        except HTTPException as exc:
            assert exc.status_code == 502 and exc.detail == 'plugin_capability_invalid_response'
    finally:
        main.plugin_runtime = original_runtime
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert 'def _arsenal_record_catalog_product_decision(' not in source
    assert 'def internal_recording_product(' not in source
    assert "@app.post('/internal/{capability}')" in source


def test_weekly_admin_status_is_plugin_owned_and_preserves_legacy_contract() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.weekly_legion_report import runtime as weekly_runtime
    from plugins.weekly_legion_report.plugin import (
        WEEKLY_ADMIN_STATUS_OPERATION,
        WeeklyLegionReportPlugin,
    )

    original_state_base = weekly_runtime.STATE_BASE
    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            weekly_runtime.STATE_BASE = Path(temp_dir)
            plugin = WeeklyLegionReportPlugin()
            missing = plugin.on_message(PluginContext(content='', extras={
                '_qqa_internal_operation': WEEKLY_ADMIN_STATUS_OPERATION,
                '_qqa_internal_payload': {},
            })).to_legacy()
            expected_empty = {
                'status': None,
                'pending_download_count': None,
                'rejected_invalid_image': None,
                'subgroups': [],
            }
            assert isinstance(missing, dict) and missing['decision'] == {'outcome': 'success', 'result': expected_empty}

            metadata_path = Path(temp_dir) / weekly_runtime.LEGACY_ADMIN_REPORT_WEEK_ID / 'metadata.json'
            metadata_path.parent.mkdir(parents=True)
            metadata_path.write_text('{not-json', encoding='utf-8')
            malformed = plugin.on_message(PluginContext(content='', extras={
                '_qqa_internal_operation': WEEKLY_ADMIN_STATUS_OPERATION,
                '_qqa_internal_payload': {},
            })).to_legacy()
            assert isinstance(malformed, dict) and malformed['decision'] == {'outcome': 'success', 'result': expected_empty}

            expected = {
                'status': 'ready',
                'pending_download_count': 3,
                'rejected_invalid_image': 1,
                'subgroups': [{'group_id': 'g1'}],
            }
            metadata_path.write_text(json.dumps(expected), encoding='utf-8')
            valid = plugin.on_message(PluginContext(content='', extras={
                '_qqa_internal_operation': WEEKLY_ADMIN_STATUS_OPERATION,
                '_qqa_internal_payload': {},
            })).to_legacy()
            assert isinstance(valid, dict) and valid['decision'] == {'outcome': 'success', 'result': expected}
    finally:
        weekly_runtime.STATE_BASE = original_state_base

    request = object()
    original_dispatch = main._dispatch_named_plugin
    original_ensure = main.ensure_admin_request
    authorized: list[object] = []
    expected = {
        'status': 'ready',
        'pending_download_count': 3,
        'rejected_invalid_image': 1,
        'subgroups': [{'group_id': 'g1'}],
    }
    try:
        main.ensure_admin_request = lambda received: authorized.append(received)
        main._dispatch_named_plugin = lambda name, content, extras: (
            {'decision': {'outcome': 'success', 'result': expected}}
            if (name, content, extras) == ('weekly_legion_report', '', {
                '_qqa_internal_operation': WEEKLY_ADMIN_STATUS_OPERATION,
                '_qqa_internal_payload': {},
            }) else (_ for _ in ()).throw(AssertionError('unexpected plugin dispatch'))
        )
        assert asyncio.run(main.admin_weekly_report(request)) == expected
        assert authorized == [request]

        for decision, status, detail in (
            (None, 503, 'weekly_report_plugin_unavailable'),
            ({'outcome': 'failed', 'error': 'runtime_failed'}, 502, 'weekly_report_plugin_failed'),
            ({'outcome': 'failed', 'error': ''}, 503, 'weekly_report_plugin_unavailable'),
            ({'outcome': 'failed', 'error': '  '}, 503, 'weekly_report_plugin_unavailable'),
            ({'outcome': 'failed', 'error': None}, 503, 'weekly_report_plugin_unavailable'),
            ({'outcome': 'failed', 'error': 1}, 503, 'weekly_report_plugin_unavailable'),
            ({'outcome': 'failed', 'error': []}, 503, 'weekly_report_plugin_unavailable'),
            ({'outcome': 'failed', 'error': {}}, 503, 'weekly_report_plugin_unavailable'),
            ({'outcome': 'success', 'result': {'status': 'ready'}}, 503, 'weekly_report_plugin_unavailable'),
            ({'outcome': 'pass'}, 503, 'weekly_report_plugin_unavailable'),
        ):
            main._dispatch_named_plugin = lambda *_args, decision=decision: (
                {'decision': decision} if decision is not None else None
            )
            try:
                asyncio.run(main.admin_weekly_report(request))
                raise AssertionError('non-success weekly status decisions must fail closed')
            except HTTPException as exc:
                assert exc.status_code == status and exc.detail == detail

        main.ensure_admin_request = lambda _received: (_ for _ in ()).throw(HTTPException(status_code=401, detail='denied'))
        main._dispatch_named_plugin = lambda *_args: (_ for _ in ()).throw(AssertionError('dispatch must follow authorization'))
        try:
            asyncio.run(main.admin_weekly_report(request))
            raise AssertionError('authorization must run before weekly plugin dispatch')
        except HTTPException as exc:
            assert exc.status_code == 401 and exc.detail == 'denied'
    finally:
        main._dispatch_named_plugin = original_dispatch
        main.ensure_admin_request = original_ensure

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    endpoint = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'admin_weekly_report')
    endpoint_source = ast.get_source_segment(source, endpoint) or ''
    assert 'metadata.json' not in endpoint_source
    assert 'read_text' not in endpoint_source
    assert 'weekly_legion_report.admin_status.v1' not in endpoint_source
    assert '_weekly_legion_report_admin_status_decision()' in endpoint_source


def test_non_at_group_ingress_is_tick_owned_and_cannot_immediately_submit_to_qqma() -> None:
    from app import main
    from qq_agent_service.app import router

    main_source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    router_source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert '_queue_observed_non_at_group_message(' not in main_source
    assert "'reason': 'non_at_tick_owned'" in main_source
    assert "if scene == 'group' and not has_bot_mention:" in router_source
    assert "'event_type': 'non_at_group_router_tick_owned'" in router_source
    assert 'observed_non_at' not in router_source

    submitted: list[dict] = []
    original_generate = router.generate_model_reply
    try:
        router.generate_model_reply = lambda payload, **_kwargs: submitted.append(dict(payload)) or {'reply': 'must not run'}
        reply, events = router.handle_message(
            'group', 'u1', 'g1', '普通群聊消息', message_id='non-at-direct', raw_text='普通群聊消息',
        )
        assert reply == '__NO_REPLY__'
        assert submitted == []
        assert any(event.get('event_type') == 'non_at_group_router_tick_owned' for event in events)

    finally:
        router.generate_model_reply = original_generate


def test_arsenal_admin_catalog_is_plugin_owned_and_fails_closed() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.arsenal.plugin import ArsenalPlugin

    plugin = ArsenalPlugin()
    expected = {
        'categories': [{'id': 'tank', 'label': '坦克'}],
        'products': [{'sku': 'sku-1', 'name': '商品'}],
        'shop_front': {'version': 1, 'products': []},
    }
    plugin.service.admin_catalog = lambda: expected
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_catalog.v1', '_qqa_internal_payload': {},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': expected}
    plugin.service.admin_catalog = lambda: 'malformed result'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_catalog.v1', '_qqa_internal_payload': {},
    })).to_legacy()
    assert isinstance(malformed, dict) and malformed['decision'] == {'outcome': 'failed'}
    plugin.service.admin_catalog = lambda: (_ for _ in ()).throw(RuntimeError('catalog failure'))
    service_failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_catalog.v1', '_qqa_internal_payload': {},
    })).to_legacy()
    assert isinstance(service_failed, dict) and service_failed['decision'] == {
        'outcome': 'failed', 'detail': 'catalog failure', 'error_type': 'RuntimeError',
    }

    request = object()
    original = main._arsenal_admin_catalog_decision
    original_dispatch = main._dispatch_named_plugin
    original_ensure = main.ensure_admin_request
    authorized: list[object] = []
    try:
        main.ensure_admin_request = lambda received: authorized.append(received)
        main._arsenal_admin_catalog_decision = lambda: {'outcome': 'success', 'result': expected}
        assert asyncio.run(main.admin_arsenal_catalog(request)) == expected
        assert authorized == [request]
        for decision in (
            {'outcome': 'failed'},
            {'outcome': 'failed', 'detail': 'arbitrary', 'error_type': 'RuntimeError'},
            {'outcome': 'success', 'result': 'malformed'},
        ):
            main._arsenal_admin_catalog_decision = lambda decision=decision: decision
            try:
                asyncio.run(main.admin_arsenal_catalog(request))
                raise AssertionError('invalid admin catalog decision must fail closed')
            except HTTPException as exc:
                assert exc.status_code == 500 and exc.detail == 'arsenal_admin_catalog_failed'
        main._arsenal_admin_catalog_decision = lambda: None
        try:
            asyncio.run(main.admin_arsenal_catalog(request))
            raise AssertionError('missing admin catalog plugin must remain unavailable')
        except HTTPException as exc:
            assert exc.status_code == 503 and exc.detail == 'arsenal_plugin_unavailable'

        cross_boundary_plugin = ArsenalPlugin()
        cross_boundary_plugin.service.admin_catalog = lambda: (_ for _ in ()).throw(RuntimeError('x' * 400))
        main._arsenal_admin_catalog_decision = original
        main._dispatch_named_plugin = lambda _name, _content, extras: cross_boundary_plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy()
        try:
            asyncio.run(main.admin_arsenal_catalog(request))
            raise AssertionError('plugin failures must not expose admin catalog exception details')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'arsenal_admin_catalog_failed'
    finally:
        main._arsenal_admin_catalog_decision = original
        main._dispatch_named_plugin = original_dispatch
        main.ensure_admin_request = original_ensure
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    endpoint = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'admin_arsenal_catalog')
    assert "_plugin_route_service('arsenal')" not in ast.get_source_segment(source, endpoint)
    assert not any(isinstance(node, ast.Attribute) and node.attr == 'admin_catalog' for node in ast.walk(endpoint))


def test_arsenal_admin_product_delete_is_plugin_owned_and_fails_closed() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.arsenal.plugin import ArsenalPlugin

    plugin = ArsenalPlugin()
    success_receipt = {'ok': True, 'sku': 'sku-1', 'removed': True}
    plugin.service.delete_admin_product = lambda sku: success_receipt if sku == 'sku-1' else {'ok': True, 'sku': sku, 'removed': False}
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_product_delete.v1',
        '_qqa_internal_payload': {'request': {'sku': 'sku-1'}},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': success_receipt}
    plugin.service.delete_admin_product = lambda _sku: (_ for _ in ()).throw(ValueError('sku_required'))
    rejected = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_product_delete.v1', '_qqa_internal_payload': {'request': {}},
    })).to_legacy()
    assert isinstance(rejected, dict) and rejected['decision'] == {'outcome': 'rejected', 'detail': 'sku_required'}
    plugin.service.delete_admin_product = lambda _sku: 'malformed result'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_product_delete.v1',
        '_qqa_internal_payload': {'request': {'sku': 'sku-1'}},
    })).to_legacy()
    assert isinstance(malformed, dict) and malformed['decision'] == {'outcome': 'failed'}
    plugin.service.delete_admin_product = lambda _sku: (_ for _ in ()).throw(RuntimeError('delete failure'))
    service_failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_product_delete.v1',
        '_qqa_internal_payload': {'request': {'sku': 'sku-1'}},
    })).to_legacy()
    assert isinstance(service_failed, dict) and service_failed['decision'] == {
        'outcome': 'failed', 'detail': 'delete failure', 'error_type': 'RuntimeError',
    }

    request = object()
    original_dispatch = main._dispatch_named_plugin
    original_ensure = main.ensure_admin_request
    original_audit = main.audit
    authorized: list[object] = []
    audits: list[tuple[str, dict]] = []
    try:
        main.ensure_admin_request = lambda received: authorized.append(received)
        boundary_plugin = ArsenalPlugin()
        boundary_plugin.service.delete_admin_product = lambda sku: {
            'ok': True, 'sku': sku, 'removed': sku == 'sku-1',
        }
        main._dispatch_named_plugin = lambda _name, _content, extras: boundary_plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy()
        main.audit = lambda event, payload: audits.append((event, payload))
        assert asyncio.run(main.admin_arsenal_product_delete(' sku-1 ', request)) == {
            'ok': True, 'sku': 'sku-1', 'removed': True,
        }
        assert asyncio.run(main.admin_arsenal_product_delete('sku-2', request)) == {
            'ok': True, 'sku': 'sku-2', 'removed': False,
        }
        assert authorized == [request, request]
        assert audits == [
            ('admin_arsenal_product_deleted', {'sku': 'sku-1', 'removed': True}),
            ('admin_arsenal_product_deleted', {'sku': 'sku-2', 'removed': False}),
        ]

        main._dispatch_named_plugin = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('blank SKU must not dispatch'))
        try:
            asyncio.run(main.admin_arsenal_product_delete('  ', request))
            raise AssertionError('blank SKU must retain the pre-dispatch validation')
        except HTTPException as exc:
            assert exc.status_code == 400 and exc.detail == 'sku_required'
        main._dispatch_named_plugin = lambda *_args, **_kwargs: {}
        try:
            asyncio.run(main.admin_arsenal_product_delete('sku-1', request))
            raise AssertionError('missing admin delete plugin must remain unavailable')
        except HTTPException as exc:
            assert exc.status_code == 503 and exc.detail == 'arsenal_plugin_unavailable'
        for decision in (
            {'outcome': 'failed'},
            {'outcome': 'failed', 'detail': 'arbitrary', 'error_type': 'RuntimeError'},
            {'outcome': 'rejected', 'detail': []},
            {'outcome': 'success', 'result': 'malformed'},
            {'outcome': 'success', 'result': {}},
            {'outcome': 'success', 'result': {'ok': True, 'sku': 'wrong', 'removed': True}},
            {'outcome': 'success', 'result': {'ok': True, 'sku': 'sku-1', 'removed': 1}},
        ):
            main._dispatch_named_plugin = lambda *_args, decision=decision, **_kwargs: {'decision': decision}
            try:
                asyncio.run(main.admin_arsenal_product_delete('sku-1', request))
                raise AssertionError('invalid delete receipt must fail closed')
            except HTTPException as exc:
                assert exc.status_code == 500 and exc.detail == 'arsenal_admin_product_delete_failed'
        assert audits == [
            ('admin_arsenal_product_deleted', {'sku': 'sku-1', 'removed': True}),
            ('admin_arsenal_product_deleted', {'sku': 'sku-2', 'removed': False}),
        ]

        failing_plugin = ArsenalPlugin()
        failing_plugin.service.delete_admin_product = lambda _sku: (_ for _ in ()).throw(RuntimeError('x' * 400))
        main._dispatch_named_plugin = lambda _name, _content, extras: failing_plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy()
        try:
            asyncio.run(main.admin_arsenal_product_delete('sku-1', request))
            raise AssertionError('plugin failure must not expose delete exception details')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'arsenal_admin_product_delete_failed'
        main._dispatch_named_plugin = lambda *_args, **_kwargs: {'decision': {'outcome': 'rejected', 'detail': 'sku_required'}}
        try:
            asyncio.run(main.admin_arsenal_product_delete('sku-1', request))
            raise AssertionError('complete domain rejection must preserve the bounded client error')
        except HTTPException as exc:
            assert exc.status_code == 400 and exc.detail == 'sku_required'
    finally:
        main._dispatch_named_plugin = original_dispatch
        main.ensure_admin_request = original_ensure
        main.audit = original_audit
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    endpoint = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'admin_arsenal_product_delete')
    assert "_plugin_route_service('arsenal')" not in ast.get_source_segment(source, endpoint)
    assert not any(isinstance(node, ast.Attribute) and node.attr == 'delete_admin_product' for node in ast.walk(endpoint))


def test_arsenal_admin_product_save_is_plugin_owned_and_fails_closed() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.arsenal.plugin import ArsenalPlugin

    body = {'sku': 'sku-1', 'name': '商品', 'category': 'tank', 'base_price_cny': 1}
    created = {'ok': True, 'sku': 'sku-1', 'replaced': False, 'product': dict(body)}
    plugin = ArsenalPlugin()
    seen: list[dict] = []
    plugin.service.save_admin_product = lambda received: seen.append(dict(received)) or created
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_product_save.v1', '_qqa_internal_payload': {'request': body},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': created}
    assert seen == [body]
    plugin.service.save_admin_product = lambda _received: (_ for _ in ()).throw(ValueError('base_price_cny_invalid'))
    rejected = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_product_save.v1', '_qqa_internal_payload': {'request': body},
    })).to_legacy()
    assert isinstance(rejected, dict) and rejected['decision'] == {'outcome': 'rejected', 'detail': 'base_price_cny_invalid'}
    plugin.service.save_admin_product = lambda _received: 'malformed result'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_product_save.v1', '_qqa_internal_payload': {'request': body},
    })).to_legacy()
    assert isinstance(malformed, dict) and malformed['decision'] == {'outcome': 'failed'}
    plugin.service.save_admin_product = lambda _received: (_ for _ in ()).throw(RuntimeError('save failure'))
    service_failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.admin_product_save.v1', '_qqa_internal_payload': {'request': body},
    })).to_legacy()
    assert isinstance(service_failed, dict) and service_failed['decision'] == {
        'outcome': 'failed', 'detail': 'save failure', 'error_type': 'RuntimeError',
    }

    class JsonRequest:
        def __init__(self, received):
            self.received = received

        async def json(self):
            events.append('json')
            return self.received

    original_dispatch = main._dispatch_named_plugin
    original_ensure = main.ensure_admin_request
    original_audit = main.audit
    events: list[str] = []
    audits: list[tuple[str, dict]] = []
    try:
        main.ensure_admin_request = lambda _request: events.append('auth')
        boundary_plugin = ArsenalPlugin()
        boundary_plugin.service.save_admin_product = lambda received: {
            'ok': True,
            'sku': str(received['sku']),
            'replaced': str(received['sku']) == 'sku-2',
            'product': dict(received),
        }
        main._dispatch_named_plugin = lambda _name, _content, extras: boundary_plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy()
        main.audit = lambda event, payload: audits.append((event, payload))
        assert asyncio.run(main.admin_arsenal_product_save(JsonRequest(body))) == created
        replacement_body = {**body, 'sku': 'sku-2'}
        assert asyncio.run(main.admin_arsenal_product_save(JsonRequest(replacement_body))) == {
            'ok': True, 'sku': 'sku-2', 'replaced': True, 'product': replacement_body,
        }
        assert events == ['auth', 'json', 'auth', 'json']
        assert audits == [
            ('admin_arsenal_product_saved', {'sku': 'sku-1', 'replaced': False}),
            ('admin_arsenal_product_saved', {'sku': 'sku-2', 'replaced': True}),
        ]

        main._dispatch_named_plugin = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('non-object body must not dispatch'))
        try:
            asyncio.run(main.admin_arsenal_product_save(JsonRequest(['not-an-object'])))
            raise AssertionError('non-object product body must remain pre-dispatch client error')
        except HTTPException as exc:
            assert exc.status_code == 400 and exc.detail == 'product_object_required'
        for routed in ({}, None, {'decision': []}):
            main._dispatch_named_plugin = lambda *_args, routed=routed, **_kwargs: routed
            try:
                asyncio.run(main.admin_arsenal_product_save(JsonRequest(body)))
                raise AssertionError('unavailable admin save plugin must retain 503')
            except HTTPException as exc:
                assert exc.status_code == 503 and exc.detail == 'arsenal_plugin_unavailable'
        for decision in (
            {'outcome': 'failed'},
            {'outcome': 'failed', 'detail': 'arbitrary', 'error_type': 'RuntimeError'},
            {'outcome': 'rejected', 'detail': []},
            {'outcome': 'success', 'result': 'malformed'},
            {'outcome': 'success', 'result': {'ok': True, 'sku': 'sku-1', 'replaced': False}},
            {'outcome': 'success', 'result': {'ok': True, 'sku': 'sku-1', 'replaced': 0, 'product': dict(body)}},
            {'outcome': 'success', 'result': {'ok': True, 'sku': 'sku-1', 'replaced': False, 'product': {'sku': 'wrong'}}},
        ):
            main._dispatch_named_plugin = lambda *_args, decision=decision, **_kwargs: {'decision': decision}
            try:
                asyncio.run(main.admin_arsenal_product_save(JsonRequest(body)))
                raise AssertionError('invalid save receipt must fail closed')
            except HTTPException as exc:
                assert exc.status_code == 500 and exc.detail == 'arsenal_admin_product_save_failed'
        assert audits == [
            ('admin_arsenal_product_saved', {'sku': 'sku-1', 'replaced': False}),
            ('admin_arsenal_product_saved', {'sku': 'sku-2', 'replaced': True}),
        ]

        failing_plugin = ArsenalPlugin()
        failing_plugin.service.save_admin_product = lambda _received: (_ for _ in ()).throw(RuntimeError('x' * 400))
        main._dispatch_named_plugin = lambda _name, _content, extras: failing_plugin.on_message(
            PluginContext(content='', extras=extras)
        ).to_legacy()
        try:
            asyncio.run(main.admin_arsenal_product_save(JsonRequest(body)))
            raise AssertionError('plugin failure must not expose save exception details')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'arsenal_admin_product_save_failed'
        main._dispatch_named_plugin = lambda *_args, **_kwargs: {'decision': {'outcome': 'rejected', 'detail': 'base_price_cny_invalid'}}
        try:
            asyncio.run(main.admin_arsenal_product_save(JsonRequest(body)))
            raise AssertionError('complete domain rejection must preserve bounded client error')
        except HTTPException as exc:
            assert exc.status_code == 400 and exc.detail == 'base_price_cny_invalid'
    finally:
        main._dispatch_named_plugin = original_dispatch
        main.ensure_admin_request = original_ensure
        main.audit = original_audit
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    endpoint = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'admin_arsenal_product_save')
    assert "_plugin_route_service('arsenal')" not in ast.get_source_segment(source, endpoint)
    assert not any(isinstance(node, ast.Attribute) and node.attr == 'save_admin_product' for node in ast.walk(endpoint))


def test_arsenal_catalog_action_is_plugin_owned_and_fails_closed() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.arsenal.plugin import ArsenalPlugin

    plugin = ArsenalPlugin()
    request = {'action': 'advance', 'run_id': 'r1'}
    seen: list[dict] = []
    plugin.service.run_catalog_action = lambda received: seen.append(dict(received)) or {'ok': False, 'run_id': 'r1', 'status': 'waiting', 'terminal': False}
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_action.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'http_success', 'status': 200, 'body': {'ok': False, 'result': {'ok': False, 'run_id': 'r1', 'status': 'waiting', 'terminal': False}}}
    assert seen == [request]
    plugin.service.run_catalog_action = lambda _received: 'malformed result'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_action.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(malformed, dict) and malformed['decision'] == {'outcome': 'http_failed', 'status': 500, 'detail': 'arsenal_catalog_action_failed'}
    plugin.service.run_catalog_action = lambda _received: (_ for _ in ()).throw(RuntimeError('x' * 400))
    service_failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_action.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(service_failed, dict) and service_failed['decision'] == {'outcome': 'http_failed', 'status': 500, 'detail': 'x' * 400}

    class JsonRequest:
        def __init__(self, body: dict): self.body = body
        async def json(self): return self.body

    class Runtime:
        def __init__(self, host): self.host = host
        def dispatch_configured_http_capability_legacy(self, capability, body):
            return self.host.dispatch_configured_http_capability(capability, body).to_legacy()

    capability = {
        'operation': 'arsenal.catalog_action.v1',
        'failure_detail_policy': 'failed_500_detail_300',
        'unavailable_response': {'status': 500, 'detail': 'arsenal_catalog_action_failed'},
    }
    manifest = PluginManifest(name='arsenal', module='plugins.arsenal.plugin', config={'internal_http_capabilities': {'arsenal-catalog-action': capability}})
    host = PluginHost(manifests=[manifest], services=PluginServices())
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': manifest.name, 'priority': manifest.priority})()]
    original_runtime = main.plugin_runtime
    try:
        expected = {'ok': False, 'run_id': 'r1', 'status': 'waiting', 'terminal': False}
        main.plugin_runtime = lambda: Runtime(host)
        plugin.service.run_catalog_action = lambda _body: expected
        assert asyncio.run(main.internal_plugin_capability('arsenal-catalog-action', JsonRequest(request))) == {'ok': False, 'result': expected}
        try:
            asyncio.run(main.internal_plugin_capability('arsenal-catalog-action', JsonRequest({})))
            raise AssertionError('missing action must reject')
        except HTTPException as exc:
            assert exc.status_code == 400 and exc.detail == 'missing_action'
        plugin.service.run_catalog_action = lambda _body: (_ for _ in ()).throw(RuntimeError('x' * 400))
        try:
            asyncio.run(main.internal_plugin_capability('arsenal-catalog-action', JsonRequest(request)))
            raise AssertionError('service failure must preserve bounded legacy detail')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'x' * 300
    finally:
        main.plugin_runtime = original_runtime
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert 'def _arsenal_catalog_action_decision(' not in source
    assert 'def internal_arsenal_catalog_action(' not in source


def test_arsenal_qqma_recharge_action_is_plugin_owned_and_fails_closed() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.arsenal.plugin import ARSENAL_QQMA_RECHARGE_ACTION_OPERATION, ArsenalPlugin

    plugin = ArsenalPlugin()
    request = {'action': 'waiting', 'page_type': 'loading_page', 'reason': 'transition'}
    expected = {'ok': False, 'terminal': False, 'status': 'waiting'}
    seen: list[tuple[str, dict]] = []
    plugin.service.run_qqma_recharge_action = lambda received_action, received_payload: seen.append((received_action, dict(received_payload))) or expected
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': ARSENAL_QQMA_RECHARGE_ACTION_OPERATION,
        '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'http_success', 'status': 200, 'body': {'ok': True, 'result': expected}}
    assert seen == [('waiting', {'page_type': 'loading_page', 'reason': 'transition'})]
    plugin.service.run_qqma_recharge_action = lambda *_args: 'malformed result'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': ARSENAL_QQMA_RECHARGE_ACTION_OPERATION,
        '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(malformed, dict) and malformed['decision'] == {
        'outcome': 'http_failed', 'status': 500, 'detail': 'qqma_recharge_action_failed',
    }
    plugin.service.run_qqma_recharge_action = lambda *_args: (_ for _ in ()).throw(RuntimeError('recharge failure'))
    failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': ARSENAL_QQMA_RECHARGE_ACTION_OPERATION,
        '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(failed, dict) and failed['decision'] == {
        'outcome': 'http_failed', 'status': 500, 'detail': 'recharge failure',
    }

    class JsonRequest:
        def __init__(self, body): self.body = body
        async def json(self): return self.body

    class Runtime:
        def __init__(self, host): self.host = host
        def dispatch_configured_http_capability_legacy(self, capability, body):
            return self.host.dispatch_configured_http_capability(capability, body).to_legacy()

    capability = {'operation': ARSENAL_QQMA_RECHARGE_ACTION_OPERATION, 'failure_detail_policy': 'failed_500_detail_300', 'unavailable_response': {'status': 500, 'detail': 'qqma_recharge_action_failed'}}
    manifest = PluginManifest(name='arsenal', module='plugins.arsenal.plugin', config={'internal_http_capabilities': {'qqma-recharge-action': capability}})
    host = PluginHost(manifests=[manifest], services=PluginServices())
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': manifest.name, 'priority': manifest.priority})()]
    original_runtime = main.plugin_runtime
    try:
        main.plugin_runtime = lambda: Runtime(host)
        plugin.service.run_qqma_recharge_action = lambda _action, _payload: expected
        assert asyncio.run(main.internal_plugin_capability('qqma-recharge-action', JsonRequest(request))) == {'ok': True, 'result': expected}
        assert asyncio.run(main.internal_plugin_capability('qqma-recharge-action', JsonRequest({'action': 'waiting', 'page_type': 'loading_page', 'reason': 'x', 'target_type': 'shop_category'})))['ok'] is False
        try:
            asyncio.run(main.internal_plugin_capability('qqma-recharge-action', JsonRequest({})))
            raise AssertionError('missing action must reject')
        except HTTPException as exc:
            assert exc.status_code == 400 and exc.detail == 'missing_action'
        plugin.service.run_qqma_recharge_action = lambda *_args: (_ for _ in ()).throw(RuntimeError('x' * 400))
        try:
            asyncio.run(main.internal_plugin_capability('qqma-recharge-action', JsonRequest(request)))
            raise AssertionError('service failure must preserve bounded detail')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'x' * 300
    finally:
        main.plugin_runtime = original_runtime

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert 'def _arsenal_qqma_recharge_action_decision(' not in source
    assert 'def internal_qqma_recharge_action(' not in source
    assert 'run_recharge_tool_action' not in source


def test_arsenal_telegram_recharge_update_is_plugin_owned_and_fails_closed() -> None:
    from plugins.arsenal.plugin import ARSENAL_TELEGRAM_RECHARGE_UPDATE_OPERATION, ArsenalPlugin
    plugin = ArsenalPlugin()
    seen: list[tuple[dict, bool]] = []
    plugin.service.handle_telegram_recharge_update = lambda update, *, dry_run: seen.append((dict(update), dry_run)) or {'ok': True, 'handled': True}
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': ARSENAL_TELEGRAM_RECHARGE_UPDATE_OPERATION,
        '_qqa_internal_payload': {
            'request': {'message': {'text': '/start'}},
            'webhook': 'telegram/recharge',
            'query': {'dry_run': True},
        },
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': {'ok': True, 'handled': True}}
    assert seen == [({'message': {'text': '/start'}}, True)]
    plugin.service.handle_telegram_recharge_update = lambda *_args, **_kwargs: 'bad'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': ARSENAL_TELEGRAM_RECHARGE_UPDATE_OPERATION,
        '_qqa_internal_payload': {
            'request': {},
            'webhook': 'telegram/recharge',
            'query': {'dry_run': False},
        },
    })).to_legacy()
    assert isinstance(malformed, dict) and malformed['decision']['outcome'] == 'failed'
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.telegram_recharge_bot import handle_telegram_update' not in source


def test_moderation_group_recall_policy_is_plugin_owned() -> None:
    from plugins.moderation.plugin import GROUP_RECALL_POLICY_OPERATION, ModerationPlugin
    from plugins.moderation import group_recall_policy
    from qqa_plugin_sdk import FrameworkBridge
    calls: list[tuple[str, dict]] = []
    original_bridge = group_recall_policy._FRAMEWORK_BRIDGE
    original_state = group_recall_policy.STATE_PATH
    import tempfile
    from pathlib import Path
    def delete_message(message_id, group_id, user_id):
        calls.append((str(message_id), {'group_id': str(group_id), 'user_id': str(user_id)}))
        return {'ok': True, 'status_code': 200}
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            group_recall_policy.STATE_PATH = Path(tmpdir) / 'group_message_recall_restrictions.json'
            group_recall_policy.STATE_PATH.write_text('{"restricted_user_ids": ["1736651719"]}', encoding='utf-8')
            bridge = FrameworkBridge(
                feature_config=lambda _feature: {}, project_root=ROOT, service_root=ROOT / 'qq_agent_service',
                session_key=lambda value: value, audit_event=lambda _event, _payload: None,
                preview_text=lambda value, _limit: value, safe_group_id=lambda value: value,
                worker_post_json=lambda *_args: {}, send_group_text=lambda *_args, **_kwargs: {},
                mark_group_essence=lambda _message_id: {}, message_deleter=delete_message,
                beijing_iso_factory=lambda: '2026-10-27T00:00:00+08:00',
            )
            plugin = ModerationPlugin()
            plugin.setup(PluginServices(framework=bridge))
            result = plugin.on_message(PluginContext(content='', extras={
                '_qqa_internal_operation': GROUP_RECALL_POLICY_OPERATION,
                '_qqa_internal_payload': {'scene': 'group', 'group_id': '111840729', 'user_id': '1736651719', 'message_id': 'm1', 'dry_run': False},
            })).to_legacy()
            assert isinstance(result, dict)
            decision = result['decision']
            assert decision['outcome'] == 'terminal' and decision['status'] == 200
            assert decision['body']['reason'] == 'target_group_message_recall'
            assert decision['body']['target_group_recall']['handled'] is True
            assert calls == [('m1', {'group_id': '111840729', 'user_id': '1736651719'})]
            unlock = plugin.on_message(PluginContext(content='', extras={
                '_qqa_internal_operation': GROUP_RECALL_POLICY_OPERATION,                '_qqa_internal_payload': {'scene': 'private', 'user_id': '1736651719', 'text': '我忏悔自己不该乱编HHC野史故事'},
            })).to_legacy()
            assert isinstance(unlock, dict) and unlock['decision'] == {'outcome': 'pass'}
    finally:
        group_recall_policy.configure_framework_bridge(original_bridge)
        group_recall_policy.STATE_PATH = original_state
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert '_recall_target_group_message' not in source
    assert '_delete_msg_for_recall' not in source
    assert 'def _moderation_group_recall_policy(' not in source
    assert 'moderation.group_recall_policy.v1' not in source


def test_moderation_group_session_refusal_is_a_configured_router_capability() -> None:
    from plugins.moderation.plugin import ModerationPlugin

    raw_manifest = yaml.safe_load((ROOT / 'qq_agent_service/config/plugins.yaml').read_text(encoding='utf-8'))
    manifest = PluginManifest.from_dict(next(item for item in raw_manifest['plugins'] if item['name'] == 'moderation'))
    assert manifest.config['router_capabilities'] == [{
        'name': 'group-session-refusal',
        'operation': 'moderation.group_session_refusal.v1',
    }]
    plugin = ModerationPlugin()
    host = PluginHost([manifest])
    host.plugins = [type('Loaded', (), {
        'manifest': manifest, 'instance': plugin, 'name': manifest.name, 'priority': manifest.priority,
    })()]
    payload = {'scene': 'group', 'content': '阴囊发黑正常吗', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1'}
    decision = host.resolve_configured_router_capability('group-session-refusal', payload)
    assert isinstance(decision, dict) and decision.get('outcome') == 'handled'
    assert decision.get('result', {}).get('category') == 'medical_private_body'
    assert host.resolve_configured_router_capability('group-session-refusal', {**payload, 'scene': 'private'}) == {'outcome': 'pass'}
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    projection = source[source.index('def _group_session_refusal'):source.index('\n\ndef _bot_self_id')]
    assert 'moderation.group_session_refusal.v1' not in projection
    assert "_request_plugin_decision('moderation'" not in projection


def test_moderation_group_recall_transport_is_framework_bridge_owned() -> None:
    from qq_agent_service.app import framework_bridge as app_bridge

    calls: list[tuple[str, str, dict]] = []

    class QQBotClient:
        def delete_msg(self, message_id, *, group_id, user_id):
            calls.append(('qqbot', str(message_id), {'group_id': str(group_id), 'user_id': str(user_id)}))
            return {'ok': True, 'status_code': 200}

    class SnowLumaClient:
        def delete_msg(self, message_id):
            calls.append(('snowluma', str(message_id), {}))
            return {'ok': True, 'status_code': 200}

    original_transport = app_bridge.message_transport
    original_runtime = app_bridge.active_qq_adapter_runtime

    class SelectedClient:
        def delete_msg(self, *_args, **_kwargs):
            raise AssertionError('QQBot deletion must not call the selected provider client')

    try:
        app_bridge.active_qq_adapter_runtime = lambda: type('Runtime', (), {
            'client': SelectedClient(),
            'perform_action': lambda _self, action, **kwargs: (
                SnowLumaClient().delete_msg(kwargs['message_id'])
                if action == 'delete_message' else {}
            ),
        })()
        app_bridge.message_transport = lambda group_id, *, is_group, snowluma_client: (
            ('qqbot', QQBotClient()) if str(group_id) == 'g-qqbot' else ('snowluma', SnowLumaClient())
        )
        assert app_bridge._delete_message('m1', 'g-qqbot', 'u1') == {'ok': True, 'status_code': 200}
        assert app_bridge._delete_message('m2', 'g-snowluma', 'u2') == {'ok': True, 'status_code': 200}
    finally:
        app_bridge.message_transport = original_transport
        app_bridge.active_qq_adapter_runtime = original_runtime
    assert calls == [
        ('qqbot', 'm1', {'group_id': 'g-qqbot', 'user_id': 'u1'}),
        ('snowluma', 'm2', {}),
    ]
    source = (ROOT / 'plugins/moderation/group_recall_policy.py').read_text(encoding='utf-8')
    assert 'qq_agent_service.app.qqbot_transport' not in source
    assert 'qq_agent_service.app.snowluma_client' not in source
    assert 'qq_agent_service.app.time_service' not in source
    assert "_framework_bridge().delete_message(message_id, group_id=group_id, user_id=user_id)" in source
    assert "_framework_bridge().beijing_iso()" in source


def test_moderation_user_poke_reply_is_plugin_owned() -> None:
    from app import main
    from plugins.moderation import actions
    from plugins.moderation.plugin import ModerationPlugin, USER_POKE_REPLY_OPERATION

    calls: list[tuple[str, str | None]] = []

    class Client:
        def send_poke(self, user_id, group_id=None):
            calls.append((str(user_id), str(group_id) if group_id else None))
            return {'ok': True, 'status_code': 200}

    plugin = ModerationPlugin()
    original_client = actions.get_snowluma_client
    try:
        actions.get_snowluma_client = lambda: Client()
        result = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': USER_POKE_REPLY_OPERATION,
            '_qqa_internal_payload': {'event': {'self_id': 'bot', 'operator_id': 'u1', 'group_id': 'g1'}, 'hook': 'notice.poke_self', 'transport': 'qqbot'},
        })).to_legacy()
        assert isinstance(result, dict) and result['decision'] == {
            'outcome': 'onebot_inbound_hook_response', 'status': 200,
            'body': {'accepted': True, 'handled': True, 'action': 'reply_poke', 'success': True},
        }
        assert calls == [('u1', 'g1')]
        dry_run = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': USER_POKE_REPLY_OPERATION,
            '_qqa_internal_payload': {'event': {'self_id': 'bot', 'operator_id': 'u2', 'group_id': 'g1'}, 'hook': 'notice.poke_self', 'transport': 'qqbot', 'dry_run': True},
        })).to_legacy()
        assert isinstance(dry_run, dict) and dry_run['decision']['body'] == {
            'accepted': True, 'handled': True, 'action': 'reply_poke', 'dry_run': True, 'group_id': 'g1', 'user_id': 'u2',
        }
        assert calls == [('u1', 'g1')]
        bridge_fallback = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': USER_POKE_REPLY_OPERATION,
            '_qqa_internal_payload': {
                'event': {'sender_id': 'bot', 'user_id': 'u3', 'group_id': 'g1'},
                'hook': 'notice.poke_self', 'transport': 'qqbot', 'effective_self_id': 'bot',
            },
        })).to_legacy()
        assert isinstance(bridge_fallback, dict) and bridge_fallback['decision']['body']['success'] is True
        assert calls == [('u1', 'g1'), ('u3', 'g1')]
    finally:
        actions.get_snowluma_client = original_client

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    handler = source[source.index('def _handle_adapter_poke_to_self'):source.index('\n\ndef _message_user_reception_gate')]
    assert '.send_poke(' not in handler
    assert 'inbound_user_poke_reply_' not in handler
    assert '_moderation_user_poke_reply_decision' not in source
    assert 'moderation.user_poke_reply.v1' not in source


def test_group_memory_capture_is_a_manifest_declared_admitted_action() -> None:
    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    config = (ROOT / 'qq_agent_service' / 'config' / 'plugins.yaml').read_text(encoding='utf-8')
    assert 'def _capture_group_memory(' not in source
    assert 'memory.group_capture.v1' not in source
    assert source.count("dispatch_configured_admitted_message_action('group-memory-capture'") == 1
    assert 'action: group-memory-capture' in config
    assert 'operation: memory.group_capture.v1' in config


def test_admin_config_does_not_project_weekly_plugin_scope() -> None:
    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    route = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'admin_config')
    result = next(node.value for node in route.body if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict))
    keys = {str(key.value) for key in result.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)}
    assert keys == {'allowed_groups', 'private_allowed_users', 'rate_limit', 'backend_mode', 'admin_enabled'}
    assert 'weekly_report_target_groups' not in source
    assert 'get_groups_for_feature' not in source


def test_admin_knowledge_uses_memory_plugin_snapshot_owner() -> None:
    from app import main
    from plugins.memory import plugin as memory_plugin
    from qq_agent_service.app import admin_console
    from types import SimpleNamespace

    class Request:
        client = None
        async def json(self): return {'params': {}}

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert '/admin/api/knowledge' not in source and 'memory-manifest-snapshot' not in source
    original_auth = main.ensure_admin_request
    original_runtime = main.plugin_runtime
    original_load = admin_console.load_plugin_manifests
    original_audit = admin_console.audit
    original_snapshot = memory_plugin.read_knowledge_manifest_snapshot
    plugin = memory_plugin.MemoryPlugin()
    manifest = PluginManifest(name='memory', module='plugins.memory.plugin', enabled=True)
    host = SimpleNamespace(get_plugin=lambda name: plugin if name == 'memory' else None)
    runtime = SimpleNamespace(config_path='unused', host=lambda: host)
    try:
        main.ensure_admin_request = lambda _request: None
        main.plugin_runtime = lambda: runtime
        admin_console.load_plugin_manifests = lambda _path: [manifest]
        admin_console.audit = lambda *_args, **_kwargs: None
        expected = {'version': 1, 'large': 'x' * 30000}
        memory_plugin.read_knowledge_manifest_snapshot = lambda: expected
        response = asyncio.run(main.admin_plugin_action('memory', 'knowledge_manifest', Request()))
        assert response['result'] == {'manifest': expected}
        memory_plugin.read_knowledge_manifest_snapshot = lambda: {}
        assert asyncio.run(main.admin_plugin_action('memory', 'knowledge_manifest', Request()))['result'] == {'manifest': {}}
        manifest.enabled = False
        try:
            asyncio.run(main.admin_plugin_action('memory', 'knowledge_manifest', Request()))
        except Exception as exc:
            assert getattr(exc, 'status_code', None) == 503
        else:
            raise AssertionError('disabled memory action must not run')
    finally:
        main.ensure_admin_request = original_auth
        main.plugin_runtime = original_runtime
        admin_console.load_plugin_manifests = original_load
        admin_console.audit = original_audit
        memory_plugin.read_knowledge_manifest_snapshot = original_snapshot


def test_arsenal_catalog_start_is_plugin_owned_and_preserves_legacy_contract() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.arsenal.plugin import ArsenalPlugin

    plugin = ArsenalPlugin()
    request = {'nonce': 'n1', 'run_id': 'r1', 'wait_launch_seconds': 7}
    seen: list[dict] = []
    expected = {'started': False, 'run_id': 'r1', 'reason': 'already_running'}
    plugin.service.start_catalog_update = lambda received: seen.append(dict(received)) or expected
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_start.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {
        'outcome': 'http_success', 'status': 200,
        'body': {'ok': False, 'result': expected},
    }
    assert seen == [request]
    plugin.service.start_catalog_update = lambda _received: 'malformed result'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_start.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(malformed, dict) and malformed['decision'] == {
        'outcome': 'http_failed', 'status': 500, 'detail': 'arsenal_catalog_start_failed',
    }
    plugin.service.start_catalog_update = lambda _received: (_ for _ in ()).throw(ValueError('invalid wait'))
    rejected = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_start.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(rejected, dict) and rejected['decision'] == {'outcome': 'http_rejected', 'status': 400, 'detail': 'invalid wait'}
    plugin.service.start_catalog_update = lambda _received: (_ for _ in ()).throw(RuntimeError('catalog start failure'))
    service_failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_start.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(service_failed, dict) and service_failed['decision'] == {'outcome': 'http_failed', 'status': 500, 'detail': 'catalog start failure'}
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert 'def _arsenal_catalog_start_decision(' not in source
    assert 'def internal_arsenal_catalog_start(' not in source

    class JsonRequest:
        def __init__(self, body: dict): self.body = body
        async def json(self): return self.body

    class Runtime:
        def __init__(self, host): self.host = host
        def dispatch_configured_http_capability_legacy(self, capability, body):
            return self.host.dispatch_configured_http_capability(capability, body).to_legacy()

    capability = {
        'operation': 'arsenal.catalog_start.v1',
        'failure_detail_policy': 'failed_500_detail_300',
        'unavailable_response': {'status': 500, 'detail': 'arsenal_catalog_start_failed'},
    }
    manifest = PluginManifest(name='arsenal', module='plugins.arsenal.plugin', config={
        'internal_http_capabilities': {'arsenal-catalog-start': capability},
    })
    host = PluginHost(manifests=[manifest], services=PluginServices())
    host.plugins = [type('Loaded', (), {
        'manifest': manifest, 'instance': plugin, 'name': manifest.name, 'priority': manifest.priority,
    })()]
    original_runtime = main.plugin_runtime
    try:
        main.plugin_runtime = lambda: Runtime(host)
        plugin.service.start_catalog_update = lambda _body: expected
        assert asyncio.run(main.internal_plugin_capability('arsenal-catalog-start', JsonRequest(request))) == {
            'ok': False, 'result': expected,
        }
        plugin.service.start_catalog_update = lambda _body: (_ for _ in ()).throw(ValueError('invalid wait'))
        try:
            asyncio.run(main.internal_plugin_capability('arsenal-catalog-start', JsonRequest(request)))
            raise AssertionError('rejected catalog start must preserve the 400 contract')
        except HTTPException as exc:
            assert exc.status_code == 400 and exc.detail == 'invalid wait'
        plugin.service.start_catalog_update = lambda _body: 'malformed result'
        try:
            asyncio.run(main.internal_plugin_capability('arsenal-catalog-start', JsonRequest(request)))
            raise AssertionError('malformed catalog start result must fail closed')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'arsenal_catalog_start_failed'
        plugin.service.start_catalog_update = lambda _body: (_ for _ in ()).throw(RuntimeError('x' * 400))
        try:
            asyncio.run(main.internal_plugin_capability('arsenal-catalog-start', JsonRequest(request)))
            raise AssertionError('service failure must preserve bounded legacy detail')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'x' * 300
    finally:
        main.plugin_runtime = original_runtime


def test_arsenal_catalog_resume_is_plugin_owned_and_preserves_legacy_contract() -> None:
    from fastapi import HTTPException
    from app import main
    from plugins.arsenal.plugin import ArsenalPlugin

    plugin = ArsenalPlugin()
    request = {'run_id': 'r1', 'timeout_seconds': 7}
    seen: list[dict] = []
    expected = {'submitted': False, 'run_id': 'r1', 'reason': 'second_turn_forbidden'}
    plugin.service.resume_catalog_session = lambda received: seen.append(dict(received)) or expected
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_resume.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {
        'outcome': 'http_success', 'status': 200,
        'body': {'ok': False, 'result': expected},
    }
    assert seen == [request]
    plugin.service.resume_catalog_session = lambda _received: 'malformed result'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_resume.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(malformed, dict) and malformed['decision'] == {
        'outcome': 'http_failed', 'status': 500, 'detail': 'arsenal_catalog_resume_failed',
    }
    plugin.service.resume_catalog_session = lambda _received: (_ for _ in ()).throw(ValueError('missing_run_id'))
    rejected = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_resume.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(rejected, dict) and rejected['decision'] == {
        'outcome': 'http_rejected', 'status': 400, 'detail': 'missing_run_id',
    }
    plugin.service.resume_catalog_session = lambda _received: (_ for _ in ()).throw(RuntimeError('catalog resume failure'))
    service_failed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.catalog_resume.v1', '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(service_failed, dict) and service_failed['decision'] == {
        'outcome': 'http_failed', 'status': 500, 'detail': 'catalog resume failure',
    }
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert 'def _arsenal_catalog_resume_decision(' not in source
    assert 'def internal_arsenal_catalog_resume(' not in source

    class JsonRequest:
        def __init__(self, body: dict): self.body = body
        async def json(self): return self.body

    class Runtime:
        def __init__(self, host): self.host = host
        def dispatch_configured_http_capability_legacy(self, capability, body):
            return self.host.dispatch_configured_http_capability(capability, body).to_legacy()

    capability = {
        'operation': 'arsenal.catalog_resume.v1',
        'failure_detail_policy': 'failed_500_detail_300',
        'unavailable_response': {'status': 500, 'detail': 'arsenal_catalog_resume_failed'},
    }
    manifest = PluginManifest(name='arsenal', module='plugins.arsenal.plugin', config={
        'internal_http_capabilities': {'arsenal-catalog-resume': capability},
    })
    host = PluginHost(manifests=[manifest], services=PluginServices())
    host.plugins = [type('Loaded', (), {
        'manifest': manifest, 'instance': plugin, 'name': manifest.name, 'priority': manifest.priority,
    })()]
    original_runtime = main.plugin_runtime
    try:
        main.plugin_runtime = lambda: Runtime(host)
        plugin.service.resume_catalog_session = lambda _body: expected
        assert asyncio.run(main.internal_plugin_capability('arsenal-catalog-resume', JsonRequest(request))) == {
            'ok': False, 'result': expected,
        }
        plugin.service.resume_catalog_session = lambda _body: (_ for _ in ()).throw(ValueError('missing_run_id'))
        try:
            asyncio.run(main.internal_plugin_capability('arsenal-catalog-resume', JsonRequest(request)))
            raise AssertionError('rejected catalog resume must preserve the 400 contract')
        except HTTPException as exc:
            assert exc.status_code == 400 and exc.detail == 'missing_run_id'
        plugin.service.resume_catalog_session = lambda _body: 'malformed result'
        try:
            asyncio.run(main.internal_plugin_capability('arsenal-catalog-resume', JsonRequest(request)))
            raise AssertionError('malformed catalog resume result must fail closed')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'arsenal_catalog_resume_failed'
        plugin.service.resume_catalog_session = lambda _body: (_ for _ in ()).throw(RuntimeError('x' * 400))
        try:
            asyncio.run(main.internal_plugin_capability('arsenal-catalog-resume', JsonRequest(request)))
            raise AssertionError('service failure must preserve bounded legacy detail')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == 'x' * 300
    finally:
        main.plugin_runtime = original_runtime


def test_arsenal_launch_notice_gate_is_plugin_owned_and_falls_through_safely() -> None:
    from app import main
    from plugins.arsenal.plugin import ArsenalPlugin
    from qqa_core import PluginHost, load_plugin_manifests

    plugin = ArsenalPlugin()
    event = {'post_type': 'message', 'message_type': 'private', 'user_id': 'u1', 'message_id': 'm1'}
    seen: list[dict] = []
    plugin.service.handle_launch_notice = lambda received: seen.append(dict(received)) or {'handled': True, 'reason': 'approved'}
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.launch_notice_gate.v1', '_qqa_internal_payload': {'event': event},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'gate_result': {'handled': True, 'reason': 'approved'}}
    assert seen == [event]
    plugin.service.handle_launch_notice = lambda _received: 'malformed result'
    malformed = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'arsenal.launch_notice_gate.v1', '_qqa_internal_payload': {'event': event},
    })).to_legacy()
    assert not isinstance(malformed, dict) or not isinstance(malformed.get('decision'), dict)

    class JsonRequest:
        def __init__(self, body: dict):
            self.body = body
            self.headers = {
                main.QQ_ADAPTER_RUNTIME.auth.header_name: main.QQ_ADAPTER_RUNTIME.auth.token,
                'x-qqagent-transport': 'qqbot',
            }
            self.query_params = {}

        async def json(self):
            return self.body

    manifests = {manifest.name: manifest for manifest in load_plugin_manifests(ROOT / 'qq_agent_service' / 'config' / 'plugins.yaml')}
    host = PluginHost([manifests['arsenal']])
    host.plugins = [type('Loaded', (), {'manifest': manifests['arsenal'], 'instance': plugin, 'name': 'arsenal', 'priority': 35})()]
    original_gate = main._message_user_reception_gate
    original_dedupe = main.should_suppress_duplicate_inbound
    original_normalize = main.QQ_ADAPTER_RUNTIME.normalize_event
    original_runtime = main.plugin_runtime
    try:
        main._message_user_reception_gate = lambda _user_id: (True, '')
        main.should_suppress_duplicate_inbound = lambda **_kwargs: False
        main.plugin_runtime = lambda: host
        gate_calls: list[dict] = []
        plugin.service.handle_launch_notice = lambda received: gate_calls.append(dict(received)) or {'handled': True, 'reason': 'approved'}
        response = asyncio.run(main.snowluma_webhook(JsonRequest(event)))
        assert response.status_code == 200
        assert response.body == b'{"accepted":true,"handled":true,"arsenal_launch_notice_gate":{"handled":true,"reason":"approved"}}'
        assert gate_calls == [event]
        gate_calls.clear()
        main._message_user_reception_gate = lambda _user_id: (False, 'denied')
        denied = asyncio.run(main.snowluma_webhook(JsonRequest({**event, 'message_id': 'denied'})))
        assert denied.body == b'{"accepted":true,"ignored":true,"reason":"denied"}'
        assert gate_calls == []
        main._message_user_reception_gate = lambda _user_id: (True, '')
        main.should_suppress_duplicate_inbound = lambda **_kwargs: True
        duplicate = asyncio.run(main.snowluma_webhook(JsonRequest({**event, 'message_id': 'duplicate'})))
        assert duplicate.body == b'{"accepted":true,"ignored":true,"reason":"inbound_duplicate"}'
        assert gate_calls == []
        main.should_suppress_duplicate_inbound = lambda **_kwargs: False
        for gate_result in (None, {}, {'handled': False}, {'handled': 1}, {'handled': 'true'}):
            plugin.service.handle_launch_notice = lambda _received, gate_result=gate_result: gate_result
            main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_event_normalizer(lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('ordinary_ingress_reached')))
            try:
                asyncio.run(main.snowluma_webhook(JsonRequest({**event, 'message_id': f"m-{str(gate_result)}"})))
                raise AssertionError('unhandled launch-notice result must reach ordinary ingress')
            except RuntimeError as exc:
                assert str(exc) == 'ordinary_ingress_reached'
    finally:
        main._message_user_reception_gate = original_gate
        main.should_suppress_duplicate_inbound = original_dedupe
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_event_normalizer(original_normalize)
        main.plugin_runtime = original_runtime
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    inbound = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == '_adapter_webhook')
    inbound_source = ast.get_source_segment(source, inbound)
    assert "_plugin_route_service('arsenal')" not in inbound_source
    assert '.handle_launch_notice(' not in inbound_source
    for retired in ('_arsenal_launch_notice_gate_decision', 'arsenal.launch_notice_gate.v1', 'arsenal_launch_notice_gate'):
        assert retired not in inbound_source


def test_join_workflows_group_add_request_is_plugin_owned_and_preserves_webhook_contract() -> None:
    from app import main
    from plugins.join_workflows.plugin import JOIN_WORKFLOWS_GROUP_ADD_REQUEST_OPERATION, JoinWorkflowsPlugin

    events: list[tuple[str, dict]] = []
    plugin = JoinWorkflowsPlugin(services=PluginServices(logger=lambda event, payload: events.append((event, payload))))
    received: list[dict] = []
    expected = {'accepted': True, 'handled': True, 'status': 'manual_review'}

    def handle_group_add_request(event, *, audit):
        received.append(dict(event))
        audit('join_request_review_received', {'flag': event['flag']})
        return expected

    plugin.handle_group_add_request = handle_group_add_request
    operation_result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': JOIN_WORKFLOWS_GROUP_ADD_REQUEST_OPERATION,
        '_qqa_internal_payload': {'event': {'group_id': 'g1', 'user_id': 'u1', 'flag': 'f1', 'comment': 'c1'}},
    })).to_legacy()
    assert isinstance(operation_result, dict)
    assert operation_result['decision'] == {
        'outcome': 'onebot_inbound_hook_response', 'status': 200, 'body': expected,
    }
    assert received == [{'group_id': 'g1', 'user_id': 'u1', 'flag': 'f1', 'comment': 'c1'}]
    assert ('join_request_review_received', {'flag': 'f1'}) in events
    plugin.handle_group_add_request = lambda _event, *, audit: 'malformed'
    assert plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': JOIN_WORKFLOWS_GROUP_ADD_REQUEST_OPERATION,
        '_qqa_internal_payload': {'event': {}},
    })).to_legacy() is None

    class JsonRequest:
        def __init__(self, body: dict):
            self.body = body
            self.headers = {
                main.QQ_ADAPTER_RUNTIME.auth.header_name: main.QQ_ADAPTER_RUNTIME.auth.token,
                'x-qqagent-transport': 'qqbot',
            }
            self.query_params = {}

        async def json(self):
            return self.body

    from qqa_core.plugin_host import PluginHost
    manifest = PluginManifest(name='join_workflows', module='plugins.join_workflows.plugin', config={
        'onebot_inbound_hooks': {
            'request.group_add': {
                'operation': JOIN_WORKFLOWS_GROUP_ADD_REQUEST_OPERATION,
                'unavailable_response': {
                    'status': 200,
                    'body': {'accepted': True, 'handled': False, 'reason': 'join_workflows_plugin_unavailable'},
                },
            },
        },
    })
    host = PluginHost(manifests=[manifest], services=PluginServices())
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': manifest.name, 'priority': manifest.priority})()]

    class Runtime:
        def dispatch_configured_onebot_inbound_hook_legacy(self, hook, event, transport):
            return host.dispatch_configured_onebot_inbound_hook(hook, event, transport).to_legacy()

    class UnavailableRuntime:
        def dispatch_configured_onebot_inbound_hook_legacy(self, _hook, _event, _transport):
            return {'decision': {
                'outcome': 'onebot_inbound_hook_response', 'status': 200,
                'body': {'accepted': True, 'handled': False, 'reason': 'join_workflows_plugin_unavailable'},
            }}

    original_dispatch = main._dispatch_named_plugin
    original_runtime = main.plugin_runtime
    original_gate = main._message_user_reception_gate
    original_dedupe = main.should_suppress_duplicate_inbound
    try:
        main._message_user_reception_gate = lambda _user_id: (True, '')
        main.should_suppress_duplicate_inbound = lambda **_kwargs: False
        plugin.handle_group_add_request = handle_group_add_request
        main.plugin_runtime = lambda: Runtime()
        main._dispatch_named_plugin = lambda name, content, extras: (
            plugin.on_message(PluginContext(content=content, extras=extras)).to_legacy() if name == 'join_workflows' else None
        )
        response = asyncio.run(main.snowluma_webhook(JsonRequest({
            'post_type': 'request', 'request_type': 'group', 'sub_type': 'add', 'group_id': 'g2',
            'requester_uin': 'u2', 'request_id': 'f2', 'answer': 'c2',
        })))
        assert response.status_code == 200
        assert response.body == b'{"accepted":true,"handled":true,"status":"manual_review"}'
        assert received[-1] == {'post_type': 'request', 'request_type': 'group', 'sub_type': 'add', 'group_id': 'g2', 'requester_uin': 'u2', 'request_id': 'f2', 'answer': 'c2', 'user_id': 'u2', 'flag': 'f2', 'comment': 'c2'}
        main.plugin_runtime = lambda: UnavailableRuntime()
        unavailable = asyncio.run(main.snowluma_webhook(JsonRequest({
            'post_type': 'request', 'request_type': 'group', 'group_id': 'g3', 'user_id': 'u3', 'flag': 'f3',
        })))
        assert unavailable.status_code == 200
        assert unavailable.body == b'{"accepted":true,"handled":false,"reason":"join_workflows_plugin_unavailable"}'
    finally:
        main._dispatch_named_plugin = original_dispatch
        main.plugin_runtime = original_runtime
        main._message_user_reception_gate = original_gate
        main.should_suppress_duplicate_inbound = original_dedupe

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    inbound = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == '_adapter_webhook')
    inbound_source = ast.get_source_segment(source, inbound)
    assert 'QQ_ADAPTER_RUNTIME.classify_inbound_event(' in inbound_source
    assert "if request_type == 'group'" not in inbound_source
    assert "_plugin_route_service('join_workflows')" not in inbound_source
    assert '.handle_group_add_request(' not in inbound_source


def test_join_workflows_state_protocol_is_plugin_owned_and_fail_closed() -> None:
    from plugins.join_workflows import review
    main_source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    plugin_source = (ROOT / 'plugins' / 'join_workflows' / 'plugin.py').read_text(encoding='utf-8')
    poll_source = (ROOT / 'plugins' / 'join_workflows' / 'system_request_poll.py').read_text(encoding='utf-8')
    review_source = (ROOT / 'plugins' / 'join_workflows' / 'review.py').read_text(encoding='utf-8')
    assert 'def _join_workflows_maintain_state' not in main_source
    assert 'join_workflows.state_maintenance.v1' not in main_source
    assert 'JOIN_WORKFLOWS_STATE_MAINTENANCE_OPERATION' not in plugin_source
    assert 'review.cleanup_state()' in poll_source
    assert 'join_workflows_state_maintenance_failed' in poll_source
    assert 'def cleanup_state(' in review_source
    assert 'JOIN_REQ_PROCESSED_PATH' not in main_source
    assert 'JOIN_REQ_PENDING_CARD_PATH' not in main_source
    assert 'def _cleanup_join_state' not in main_source
    admin_source = (ROOT / 'plugins' / 'join_request_admin' / 'runtime.py').read_text(encoding='utf-8')
    assert 'processed_requests.json' not in admin_source
    assert 'pending_card_updates.json' not in admin_source
    assert 'def _cleanup' not in admin_source
    assert 'from qq_agent_service.app.acl import' not in admin_source
    assert '_framework().is_leader_or_above(uid)' in admin_source
    assert 'qq_agent_service.app.openclaw_persistent_backend' not in review_source
    assert 'qq_agent_service.app.outbound_service' not in review_source
    assert 'framework.submit_persistent_qqma(' in review_source
    assert 'framework.send_group_reply(' in review_source


def test_weekly_report_transport_and_session_capabilities_are_bridge_owned() -> None:
    weekly_source = (ROOT / 'plugins' / 'weekly_legion_report' / 'runtime.py').read_text(encoding='utf-8')
    assert 'qq_agent_service.app.outbound_service' not in weekly_source
    assert 'qq_agent_service.app.openclaw_persistent_backend' not in weekly_source
    assert '_framework_bridge().pin_existing_persistent_session_model(' in weekly_source
    assert '_framework_bridge().probe_persistent_worker(' in weekly_source


def test_join_workflows_group_increase_is_plugin_owned_and_preserves_notice_contract() -> None:
    from app import main
    from plugins.join_workflows.plugin import JOIN_WORKFLOWS_GROUP_INCREASE_OPERATION, JoinWorkflowsPlugin

    plugin = JoinWorkflowsPlugin()
    downstream: list[dict] = []
    terminal = {'handled': True, 'status': 'kicked_unauthorized_inviter', 'success': True}
    plugin.handle_unauthorized_inviter = lambda _event, *, audit: terminal
    plugin.handle_group_increase = lambda event, *, audit: downstream.append(dict(event)) or {'rename_result': {'handled': True}, 'welcome_result': {'handled': True}}
    operation = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': JOIN_WORKFLOWS_GROUP_INCREASE_OPERATION,
        '_qqa_internal_payload': {'event': {'group_id': 'g1', 'user_id': 'u1'}},
    })).to_legacy()
    assert isinstance(operation, dict) and operation['decision'] == {
        'outcome': 'onebot_inbound_hook_response', 'status': 200,
        'body': {'accepted': True, 'handled': True, 'invite_guard_result': terminal},
    }
    assert not downstream
    plugin.handle_unauthorized_inviter = lambda _event, *, audit: {'handled': False, 'status': 'allowed_inviter'}
    ordinary = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': JOIN_WORKFLOWS_GROUP_INCREASE_OPERATION,
        '_qqa_internal_payload': {'event': {'group_id': 'g2', 'user_id': 'u2'}},
    })).to_legacy()
    assert isinstance(ordinary, dict) and ordinary['decision'] == {
        'outcome': 'onebot_inbound_hook_response', 'status': 200,
        'body': {'accepted': True, 'handled': True, 'rename_result': {'handled': True}, 'welcome_result': {'handled': True}},
    }
    assert downstream == [{'group_id': 'g2', 'user_id': 'u2'}]

    class JsonRequest:
        def __init__(self, body: dict):
            self.body = body
            self.headers = {
                main.QQ_ADAPTER_RUNTIME.auth.header_name: main.QQ_ADAPTER_RUNTIME.auth.token,
                'x-qqagent-transport': 'qqbot',
            }
            self.query_params = {}

        async def json(self):
            return self.body

    class Runtime:
        def dispatch_configured_onebot_inbound_hook_legacy(self, _hook, event, _transport):
            user_id = str(event.get('user_id') or '')
            if user_id == 'u3':
                body = {'accepted': True, 'handled': True, 'invite_guard_result': terminal}
            elif user_id == 'u4':
                body = {'accepted': True, 'handled': True, 'rename_result': {'handled': True}, 'welcome_result': {'handled': True}}
            else:
                body = {'accepted': True, 'handled': False, 'reason': 'join_workflows_plugin_unavailable'}
            return {'decision': {'outcome': 'onebot_inbound_hook_response', 'status': 200, 'body': body}}

    original_dispatch = main._dispatch_named_plugin
    original_runtime = main.plugin_runtime
    original_gate = main._message_user_reception_gate
    original_dedupe = main.should_suppress_duplicate_inbound
    try:
        main._message_user_reception_gate = lambda _user_id: (True, '')
        main.should_suppress_duplicate_inbound = lambda **_kwargs: False
        main.plugin_runtime = lambda: Runtime()
        main._dispatch_named_plugin = lambda name, content, extras: (
            plugin.on_message(PluginContext(content=content, extras=extras)).to_legacy() if name == 'join_workflows' else None
        )
        plugin.handle_unauthorized_inviter = lambda _event, *, audit: terminal
        terminal_response = asyncio.run(main.snowluma_webhook(JsonRequest({
            'post_type': 'notice', 'notice_type': 'group_increase', 'group_id': 'g3', 'user_id': 'u3',
        })))
        assert terminal_response.status_code == 200
        assert terminal_response.body == b'{"accepted":true,"handled":true,"invite_guard_result":{"handled":true,"status":"kicked_unauthorized_inviter","success":true}}'
        plugin.handle_unauthorized_inviter = lambda _event, *, audit: {'handled': False}
        ordinary_response = asyncio.run(main.snowluma_webhook(JsonRequest({
            'post_type': 'notice', 'notice_type': 'group_increase', 'group_id': 'g4', 'user_id': 'u4',
        })))
        assert ordinary_response.status_code == 200
        assert ordinary_response.body == b'{"accepted":true,"handled":true,"rename_result":{"handled":true},"welcome_result":{"handled":true}}'
        unavailable = asyncio.run(main.snowluma_webhook(JsonRequest({
            'post_type': 'notice', 'notice_type': 'group_increase', 'group_id': 'g5', 'user_id': 'u5',
        })))
        assert unavailable.body == b'{"accepted":true,"handled":false,"reason":"join_workflows_plugin_unavailable"}'
    finally:
        main._dispatch_named_plugin = original_dispatch
        main.plugin_runtime = original_runtime
        main._message_user_reception_gate = original_gate
        main.should_suppress_duplicate_inbound = original_dedupe

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    inbound = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.AsyncFunctionDef) and node.name == '_adapter_webhook')
    inbound_source = ast.get_source_segment(source, inbound)
    assert 'QQ_ADAPTER_RUNTIME.classify_inbound_event(' in inbound_source
    assert "if post_type == 'notice' and str(body.get('notice_type', '') or '') == 'group_increase'" not in inbound_source
    assert '_handle_main_group_unauthorized_inviter(' not in inbound_source
    assert "_plugin_route_service('join_workflows')" not in inbound_source
    assert '.handle_group_increase(' not in inbound_source


def test_non_at_business_handle_is_plugin_owned_and_keeps_unhandled_fallback_open() -> None:
    from app import main
    from plugins.non_at_business.plugin import NON_AT_BUSINESS_HANDLE_OPERATION, NonAtBusinessPlugin

    plugin = NonAtBusinessPlugin()
    seen: list[tuple[str, dict]] = []
    dispatcher = lambda _name, _content, _context: None
    expected = {'handled': True, 'reply': 'local reply', 'source': 'non_at_group_command', 'non_at_handler': 'example'}
    plugin.handle_non_at = lambda content, context: seen.append((content, dict(context))) or expected
    operation = plugin.on_message(PluginContext(content='command', extras={
        '_qqa_internal_operation': NON_AT_BUSINESS_HANDLE_OPERATION,
        '_qqa_internal_payload': {'content': 'command'},
        'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', '_plugin_dispatch_named': dispatcher,
    })).to_legacy()
    assert isinstance(operation, dict) and operation['decision'] == {'result': expected}
    assert seen and seen[-1][0] == 'command' and seen[-1][1]['_plugin_dispatch_named'] is dispatcher
    plugin.handle_non_at = lambda _content, _context: None
    assert plugin.on_message(PluginContext(content='unknown', extras={
        '_qqa_internal_operation': NON_AT_BUSINESS_HANDLE_OPERATION,
    })).to_legacy() is None
    assert plugin.on_message(PluginContext(content='ordinary', extras={})).to_legacy() is None

    original_dispatch = main._dispatch_named_plugin
    try:
        plugin.handle_non_at = lambda _content, _context: expected
        main._dispatch_named_plugin = lambda name, content, extras: (
            plugin.on_message(PluginContext.from_legacy(content, extras)).to_legacy() if name == 'non_at_business' else None
        )
    finally:
        main._dispatch_named_plugin = original_dispatch

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert "_plugin_route_service('non_at_business')" not in source
    assert '.handle_non_at(' not in source
    assert 'def _non_at_business_handle_decision' not in source


def test_non_at_ingress_orchestration_is_plugin_owned_without_wotb_gate_duplication() -> None:
    from plugins.non_at_business import runtime
    from plugins.non_at_business.plugin import NON_AT_BUSINESS_ADMITTED_INGRESS_OPERATION, NonAtBusinessPlugin

    context = {'scene': 'group', 'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1'}
    original_orchestrate = runtime.orchestrate_ingress
    bridge = FrameworkBridge(
        feature_config=lambda _feature: {}, project_root=ROOT, service_root=ROOT / 'qq_agent_service',
        session_key=lambda value: value, audit_event=lambda _event, _payload: None,
        preview_text=lambda value, _limit: value, safe_group_id=lambda value: value,
        worker_post_json=lambda *_args: {}, send_group_text=lambda *_args, **_kwargs: {},
        mark_group_essence=lambda _message_id: {},
        feature_enabled_lookup=lambda _group_id, _feature: False,
    )
    try:
        runtime.orchestrate_ingress = lambda content, received, *, selector=None: (
            {'kind': 'local', 'result': {'handled': True, 'reply': 'handled', 'source': 'test_non_at'}}
            if content == '注入' and received['group_id'] == 'g1' else None
        )
        plugin = NonAtBusinessPlugin(services=PluginServices(framework=bridge))
        result = plugin.on_message(PluginContext.from_legacy('注入', {
            '_qqa_internal_operation': NON_AT_BUSINESS_ADMITTED_INGRESS_OPERATION,
            '_qqa_internal_payload': {'content': '注入'},
            **context,
        })).to_legacy()
        assert isinstance(result, dict) and result['decision'] == {
            'outcome': 'handled', 'reply': 'handled',
            'delivery': {'mode': 'group_reply', 'source': 'test_non_at', 'media_first': False},
        }
        orchestration_calls: list[str] = []
        runtime.orchestrate_ingress = lambda *_args, **_kwargs: orchestration_calls.append('called') or None
        unavailable = NonAtBusinessPlugin()
        assert unavailable.on_message(PluginContext.from_legacy('注入', {
            '_qqa_internal_operation': NON_AT_BUSINESS_ADMITTED_INGRESS_OPERATION,
            '_qqa_internal_payload': {'content': '注入'},
            **context,
        })).to_legacy() is None
        assert orchestration_calls == ['called']
    finally:
        runtime.orchestrate_ingress = original_orchestrate

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    for retired in ('def _wotb_priority_handle', 'def _process_team_match_due_tasks', 'def _wotb_gate_for_non_at_injection_command', 'def _non_at_business_handle_decision'):
        assert retired not in source
    assert 'non_at_business' not in source
    assert 'team_match.due_task_processing.v1' not in source
    assert 'wotb.priority_handle.v1' not in source
    assert 'niuniu.injection_command_classification.v1' not in source
    assert 'wotb.chat_gate_identity_check.v1' not in source
    assert 'is_feature_enabled' not in source
    assert 'chat_gate_enabled' not in source
    for retired_framework_business_literal in (
        'ironblood_farm',
        'wotb_non_at_outbound_prepare',
        'wotb_auto_bind_confirm_non_at_detected',
        'wotb_chat_gate_before_non_at_injection_checked',
        '_startup_weekly_auto_finalize',
        '_shutdown_weekly_auto_finalize',
    ):
        assert retired_framework_business_literal not in source
    router_source = (ROOT / 'qq_agent_service' / 'app' / 'router.py').read_text(encoding='utf-8')
    backend_source = (ROOT / 'qq_agent_service' / 'app' / 'openclaw_persistent_backend.py').read_text(encoding='utf-8')
    control_source = (ROOT / 'qq_agent_service' / 'app' / 'qqma_session_control.py').read_text(encoding='utf-8')
    assert 'maybe_handle_reset_command' not in router_source
    assert 'def maybe_handle_reset_command' not in backend_source
    assert '重置本群上下文' in control_source and '重置我的私聊上下文' in control_source


def test_media_generation_operations_are_plugin_owned_and_fail_closed() -> None:
    from qq_agent_service.app import router
    from plugins.soulx_singing.plugin import SoulXSingingPlugin
    from plugins.comfyui_wai.plugin import ComfyUIWAIPlugin
    from plugins.cosyvoice_tts.plugin import CosyVoiceTTSPlugin

    request = {'contract': 'qqma_cutscene', 'profile': 'alyx_sfw', 'prompt': 'scene'}
    cases = (
        (ComfyUIWAIPlugin(), 'comfyui_wai.generate.v1'),
        (CosyVoiceTTSPlugin(), 'cosyvoice_tts.generate.v1'),
        (SoulXSingingPlugin(), 'soulx_singing.generate.v1'),
    )
    for plugin, operation in cases:
        seen: list[dict] = []
        plugin.service.generate = lambda received, seen=seen: seen.append(dict(received)) or {'media_path': '/tmp/cutscene.png', 'ok': True}
        result = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': operation, '_qqa_internal_payload': {'request': request},
        })).to_legacy()
        assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': {'media_path': '/tmp/cutscene.png', 'ok': True}}
        assert seen == [request]
        plugin.service.generate = lambda _request: (_ for _ in ()).throw(ValueError('bad request'))
        rejected = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': operation, '_qqa_internal_payload': {'request': request},
        })).to_legacy()
        assert isinstance(rejected, dict) and rejected['decision'] == {'outcome': 'rejected', 'detail': 'bad request'}
        plugin.service.generate = lambda _request: (_ for _ in ()).throw(RuntimeError('backend unavailable'))
        failed = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': operation, '_qqa_internal_payload': {'request': request},
        })).to_legacy()
        assert isinstance(failed, dict) and failed.get('decision', {}).get('outcome') == 'failed'
        plugin.service.generate = lambda _request: 'malformed result'
        malformed = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': operation, '_qqa_internal_payload': {'request': request},
        })).to_legacy()
        assert isinstance(malformed, dict) and malformed.get('decision', {}).get('outcome') == 'failed'
    soulx_audits: list[tuple[str, dict]] = []
    audited_soulx = SoulXSingingPlugin(services=PluginServices(
        logger=lambda event_type, payload: soulx_audits.append((str(event_type), dict(payload))),
    ))
    audited_soulx.service.generate = lambda _request: 'malformed result'
    audited = audited_soulx.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'soulx_singing.generate.v1',
        '_qqa_internal_payload': {'request': request},
    })).to_legacy()
    assert isinstance(audited, dict) and audited['decision'] == {'outcome': 'failed'}
    assert soulx_audits == [('soulx_singing_generation_failed', {'error_type': 'invalid_result_type'})]
    original = router._route_named_plugin
    try:
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'generated': 'bad'}}
        assert router._request_plugin_decision('comfyui_wai', 'comfyui_wai.generate.v1', {'request': request}) == {'generated': 'bad'}
        router._route_named_plugin = lambda *_args, **_kwargs: None
        assert router._request_plugin_decision('comfyui_wai', 'comfyui_wai.generate.v1', {'request': request}) is None
    finally:
        router._route_named_plugin = original
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert "_plugin_service('comfyui_wai')" not in source
    assert 'wai.generate(' not in source
    main_source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert 'ComfyUIWAIError' not in main_source
    assert 'CosyVoiceTTSError' not in main_source
    assert 'SoulXSingingError' not in main_source
    comfy_http = ComfyUIWAIPlugin()
    comfy_http.service.generate = lambda _request: {'media_path': '/tmp/comfy.png', 'ok': True}
    http_result = comfy_http.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'comfyui_wai.http_generate.v1',
        '_qqa_internal_payload': {'request': request, 'capability': 'comfyui-wai-generate'},
    })).to_legacy()
    assert isinstance(http_result, dict) and http_result['decision'] == {
        'outcome': 'http_success', 'status': 200, 'body': {'media_path': '/tmp/comfy.png', 'ok': True},
    }
    cosy_http = CosyVoiceTTSPlugin()
    cosy_http.service.generate = lambda _request: {'audio_path': '/tmp/cosy.wav', 'ok': True}
    http_result = cosy_http.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'cosyvoice_tts.http_generate.v1',
        '_qqa_internal_payload': {'request': request, 'capability': 'cosyvoice-tts-generate'},
    })).to_legacy()
    assert isinstance(http_result, dict) and http_result['decision'] == {
        'outcome': 'http_success', 'status': 200, 'body': {'audio_path': '/tmp/cosy.wav', 'ok': True},
    }
    cosy_http.service.generate = lambda _request: (_ for _ in ()).throw(ValueError('invalid request'))
    http_result = cosy_http.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'cosyvoice_tts.http_generate.v1',
        '_qqa_internal_payload': {'request': request, 'capability': 'cosyvoice-tts-generate'},
    })).to_legacy()
    assert isinstance(http_result, dict) and http_result['decision'] == {
        'outcome': 'http_rejected', 'status': 400, 'detail': 'invalid request',
    }
    cosy_http.service.generate = lambda _request: (_ for _ in ()).throw(RuntimeError('backend unavailable'))
    http_result = cosy_http.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'cosyvoice_tts.http_generate.v1',
        '_qqa_internal_payload': {'request': request, 'capability': 'cosyvoice-tts-generate'},
    })).to_legacy()
    assert isinstance(http_result, dict) and http_result['decision'] == {
        'outcome': 'http_failed', 'status': 502, 'detail': 'cosyvoice_tts_generation_failed',
    }
    singing_http = SoulXSingingPlugin()
    singing_http.service.generate = lambda _request: {'audio_path': '/tmp/singing.wav', 'ok': True}
    http_result = singing_http.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'soulx_singing.http_generate.v1',
        '_qqa_internal_payload': {'request': request, 'capability': 'singing-generate'},
    })).to_legacy()
    assert isinstance(http_result, dict) and http_result['decision'] == {
        'outcome': 'http_success', 'status': 200, 'body': {'audio_path': '/tmp/singing.wav', 'ok': True},
    }
    singing_http.service.generate = lambda _request: (_ for _ in ()).throw(ValueError('invalid request'))
    http_result = singing_http.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'soulx_singing.http_generate.v1',
        '_qqa_internal_payload': {'request': request, 'capability': 'singing-generate'},
    })).to_legacy()
    assert isinstance(http_result, dict) and http_result['decision'] == {
        'outcome': 'http_rejected', 'status': 400, 'detail': 'invalid request',
    }
    singing_http.service.generate = lambda _request: (_ for _ in ()).throw(RuntimeError('backend unavailable'))
    http_result = singing_http.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'soulx_singing.http_generate.v1',
        '_qqa_internal_payload': {'request': request, 'capability': 'singing-generate'},
    })).to_legacy()
    assert isinstance(http_result, dict) and http_result['decision'] == {
        'outcome': 'http_failed', 'status': 502, 'detail': 'soulx_singing_generation_failed',
    }
    singing_http.service.generate = lambda _request: 'malformed result'
    http_result = singing_http.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'soulx_singing.http_generate.v1',
        '_qqa_internal_payload': {'request': request, 'capability': 'singing-generate'},
    })).to_legacy()
    assert isinstance(http_result, dict) and http_result['decision'] == {
        'outcome': 'http_failed', 'status': 502, 'detail': 'soulx_singing_generation_failed',
    }


def test_media_internal_endpoints_fail_closed_for_non_success_decisions() -> None:
    from fastapi import HTTPException
    from fastapi.testclient import TestClient
    from app import main

    class JsonRequest:
        async def json(self):
            return {'contract': 'test'}

    class CapabilityRuntime:
        def __init__(self, capability, decision, failure_detail_policy=''):
            self.capability = capability
            self.decision = decision
            self.failure_detail_policy = failure_detail_policy

        def dispatch_configured_http_capability_legacy(self, capability, body):
            assert capability == self.capability
            assert body == {'contract': 'test'}
            return {
                'decision': self.decision,
                '_qqa_internal_http_failure_detail_policy': self.failure_detail_policy,
            }

    original_runtime = main.plugin_runtime
    try:
        for capability in ('comfyui-wai-generate', 'cosyvoice-tts-generate', 'singing-generate'):
            main.plugin_runtime = lambda capability=capability: CapabilityRuntime(
                capability,
                {'outcome': 'http_success', 'status': 200, 'body': {'media_path': '/tmp/ok'}},
            )
            assert asyncio.run(main.internal_plugin_capability(capability, JsonRequest())) == {'media_path': '/tmp/ok'}
            response = TestClient(main.app).post(f'/internal/{capability}', json={'contract': 'test'})
            assert response.status_code == 200 and response.json() == {'media_path': '/tmp/ok'}
        for decision, status, detail in (
            ({'outcome': 'http_rejected', 'status': 400, 'detail': 'invalid request'}, 400, 'invalid request'),
            ({'outcome': 'http_denied', 'status': 403, 'detail': 'owner required'}, 403, 'owner required'),
            ({'outcome': 'http_failed', 'status': 500, 'detail': 'action failed'}, 500, 'action failed'),
            ({'outcome': 'http_failed', 'status': 502, 'detail': 'comfyui_wai_generation_failed'}, 502, 'comfyui_wai_generation_failed'),
            ({'outcome': 'success', 'result': {'media_path': '/tmp/bad'}}, 502, 'plugin_capability_invalid_response'),
            ({'outcome': 'http_success', 'status': 200.0, 'body': {'media_path': '/tmp/bad'}}, 502, 'plugin_capability_invalid_response'),
            ({'outcome': 'http_denied', 'status': 403.0, 'detail': 'owner required'}, 502, 'plugin_capability_invalid_response'),
            ({'outcome': 'http_failed', 'status': True, 'detail': 'bad status'}, 502, 'plugin_capability_invalid_response'),
        ):
            main.plugin_runtime = lambda decision=decision: CapabilityRuntime('comfyui-wai-generate', decision)
            try:
                asyncio.run(main.internal_plugin_capability('comfyui-wai-generate', JsonRequest()))
                raise AssertionError('generic capability must reject malformed or non-success plugin decisions')
            except HTTPException as exc:
                assert exc.status_code == status and exc.detail == detail
        long_failure = 'x' * 350
        main.plugin_runtime = lambda: CapabilityRuntime(
            'comfyui-wai-generate',
            {'outcome': 'http_failed', 'status': 500, 'detail': long_failure},
            'failed_500_detail_300',
        )
        try:
            asyncio.run(main.internal_plugin_capability('comfyui-wai-generate', JsonRequest()))
            raise AssertionError('declared 500 detail policy must remain an HTTP failure')
        except HTTPException as exc:
            assert exc.status_code == 500 and exc.detail == long_failure[:300]
        for status, policy in ((502, 'failed_500_detail_300'), (500, 'forged-by-plugin'), (500, ''), (403, 'failed_500_detail_300'), (400, 'failed_500_detail_300')):
            outcome = 'http_failed' if status >= 500 else ('http_denied' if status == 403 else 'http_rejected')
            main.plugin_runtime = lambda status=status, outcome=outcome, policy=policy: CapabilityRuntime(
                'comfyui-wai-generate',
                {'outcome': outcome, 'status': status, 'detail': long_failure},
                policy,
            )
            try:
                asyncio.run(main.internal_plugin_capability('comfyui-wai-generate', JsonRequest()))
                raise AssertionError('non-500 or untrusted detail policy must remain an HTTP failure')
            except HTTPException as exc:
                assert exc.status_code == status and exc.detail == long_failure[:200]
    finally:
        main.plugin_runtime = original_runtime

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert 'def internal_comfyui_wai_generate' not in source
    assert 'def internal_cosyvoice_tts_generate' not in source
    assert 'def internal_singing_generate' not in source
    assert 'def _media_generation_decision(' not in source
    assert "_media_generation_decision('cosyvoice_tts'" not in source
    assert "_media_generation_decision('soulx_singing'" not in source


def test_group_card_audit_operations_are_plugin_owned() -> None:
    from plugins.group_card_audit.plugin import GroupCardAuditPlugin
    plugin = GroupCardAuditPlugin()
    plugin.parse_group_card = lambda card, expected_game_id='': {'valid': True, 'game_id': card, 'expected': expected_game_id}
    plugin.list_group_members = lambda group_id, refresh=False: ([{'user_id': group_id}], '' if refresh else 'cached')
    parsed = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'group_card_audit.parse_card.v1', '_qqa_internal_payload': {'card': 'card', 'expected_game_id': 'id'}})).to_legacy()
    members = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'group_card_audit.list_members.v1', '_qqa_internal_payload': {'group_id': 'g1', 'refresh': True}})).to_legacy()
    assert isinstance(parsed, dict) and parsed['decision']['parsed']['game_id'] == 'card'
    assert isinstance(members, dict) and members['decision'] == {'members': [{'user_id': 'g1'}], 'error': ''}
    source = (ROOT / 'plugins/wotb/group_identity_gate.py').read_text(encoding='utf-8')
    assert "_plugin_service('group_card_audit')" not in source
    assert '.parse_group_card(' not in source and '.list_group_members(' not in source
    assert 'from qq_agent_service.app.router import _request_plugin_decision' not in source
    assert 'router._request_plugin_decision' not in source


def test_title_product_catalog_is_plugin_owned_and_fails_closed() -> None:
    from plugins.economy import merit_products
    from qq_agent_service.app import plugin_dispatch
    from plugins.title.plugin import TitlePlugin
    plugin = TitlePlugin()
    catalog = plugin.product_catalog()
    result = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'title.product_catalog.v1'})).to_legacy()
    assert isinstance(result, dict) and result['decision']['products'] == catalog
    original = plugin_dispatch.request_plugin_decision
    requests: list[tuple[str, str, dict]] = []
    try:
        plugin_dispatch.request_plugin_decision = lambda plugin, operation, payload: requests.append((plugin, operation, dict(payload))) or {'products': [{'product_id': 'x'}]}
        assert merit_products._default_products() == [{'product_id': 'x'}]
        assert requests == [('title', 'title.product_catalog.v1', {})]
        plugin_dispatch.request_plugin_decision = lambda *_args, **_kwargs: {'products': ['bad']}
        assert merit_products._default_products() == []
        plugin_dispatch.request_plugin_decision = lambda *_args, **_kwargs: None
        assert merit_products._default_products() == []
    finally:
        plugin_dispatch.request_plugin_decision = original
    source = (ROOT / 'plugins/economy/merit_products.py').read_text(encoding='utf-8')
    assert "_plugin_service('title')" not in source and '.product_catalog(' not in source
    assert 'from qq_agent_service.app.router import _request_plugin_decision' not in source
    assert 'router._request_plugin_decision' not in source
    assert not (ROOT / 'qq_agent_service/app/merit_products.py').exists()
    assert not (ROOT / 'qq_agent_service/app/merit_orders.py').exists()
    order_source = (ROOT / 'plugins/economy/merit_orders.py').read_text(encoding='utf-8')
    runtime_source = (ROOT / 'plugins/economy/runtime_merit.py').read_text(encoding='utf-8')
    assert 'qq_agent_service.app.merit_products' not in order_source
    assert 'qq_agent_service.app.merit_products' not in runtime_source
    assert 'qq_agent_service.app.merit_orders' not in runtime_source


def test_pocket_palou_operations_are_plugin_owned_and_purchase_fails_closed() -> None:
    from plugins.economy import asset_market
    from plugins.help.policy import _topic_help_reply
    from plugins.pocket_palou.plugin import PocketPalouPlugin
    plugin = PocketPalouPlugin()
    plugin.spend_palou_coins_for_purchase = lambda *_args: ({'palou_coins': 5}, {'tx_id': 't1'})
    plugin.help_text = lambda: 'palou help'
    spend = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'pocket_palou.purchase_spend.v1', '_qqa_internal_payload': {'user_id': 'u1', 'amount': 3, 'reason': 'r'}})).to_legacy()
    help_result = plugin.on_message(PluginContext(content='', extras={'_qqa_internal_operation': 'pocket_palou.help_text.v1'})).to_legacy()
    assert isinstance(spend, dict) and spend['decision']['ok'] is True and isinstance(help_result, dict) and help_result['decision']['text'] == 'palou help'
    provider = type('PocketPalouHelp', (), {'help_text': lambda _self: 'plugin help'})()
    assert _topic_help_reply('palou', False, PluginServices(service_lookup=lambda name: provider if name == 'pocket_palou' else None)) == 'plugin help'
    assert _topic_help_reply('palou', False, PluginServices(service_lookup=lambda _name: None)) == '口袋帕佬插件当前不可用喵。'
    assert not (ROOT / 'qq_agent_service/app/asset_market.py').exists()
    for path in (ROOT / 'plugins/economy/asset_market.py', ROOT / 'plugins/help/policy.py'):
        source = path.read_text(encoding='utf-8')
        assert "_plugin_service('pocket_palou')" not in source
    assert '.spend_palou_coins_for_purchase(' not in (ROOT / 'plugins/economy/asset_market.py').read_text(encoding='utf-8')
    assert '.help_text(' in (ROOT / 'plugins/help/policy.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.router import _request_plugin_decision' not in (ROOT / 'plugins/help/policy.py').read_text(encoding='utf-8')


def test_proactive_memory_build_enqueue_uses_canonical_plugin_dispatch() -> None:
    source = (ROOT / 'qq_agent_service/app/openclaw_persistent_backend.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.router import _request_plugin_decision' not in source
    assert 'router._request_plugin_decision' not in source


def test_pocket_palou_purchase_requires_complete_receipt_before_inventory_grant() -> None:
    from plugins.economy import asset_market
    from qq_agent_service.app import plugin_dispatch
    original_decision, original_find, original_apply = plugin_dispatch.request_plugin_decision, asset_market.find_purchase_product, asset_market.asset_service.apply_item_changes
    grants: list[dict] = []
    requests: list[tuple[str, str, dict]] = []
    product = {'kind': 'palou', 'item_id': 'palou:ball:test', 'price': 7, 'store': '帕佬商店', 'name': '测试球'}
    try:
        asset_market.find_purchase_product = lambda _name: dict(product)
        asset_market.asset_service.apply_item_changes = lambda *_args, **kwargs: grants.append(kwargs)
        plugin_dispatch.request_plugin_decision = lambda plugin, operation, payload: requests.append((plugin, operation, dict(payload))) or {'ok': True, 'wallet': {'palou_coins': 9}, 'tx': {'tx_id': 'tx-1'}}
        wallet, tx, purchased = asset_market.purchase('u1', '测试球')
        assert wallet['palou_coins'] == 9 and tx['tx_id'] == 'tx-1' and purchased['palou_coin_balance'] == 9
        assert len(grants) == 1 and grants[0]['meta']['fund_tx_id'] == 'tx-1'
        assert requests == [('pocket_palou', 'pocket_palou.purchase_spend.v1', {'user_id': 'u1', 'amount': 7, 'reason': '商店购买：帕佬商店 测试球×1'})]
        for decision, expected in ((None, 'pocket_palou_plugin_unavailable'), ({'ok': True, 'wallet': {}, 'tx': {}}, 'pocket_palou_plugin_unavailable'), ({'ok': False, 'error': 'coins_insufficient'}, 'coins_insufficient')):
            grants.clear()
            plugin_dispatch.request_plugin_decision = lambda *_args, **_kwargs: decision
            try:
                asset_market.purchase('u1', '测试球')
            except asset_market.asset_service.AssetError as exc:
                assert str(exc) == expected
            else:
                raise AssertionError('invalid purchase decision must fail')
            assert grants == []
    finally:
        plugin_dispatch.request_plugin_decision, asset_market.find_purchase_product, asset_market.asset_service.apply_item_changes = original_decision, original_find, original_apply
    source = (ROOT / 'plugins/economy/asset_market.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.router import _request_plugin_decision' not in source
    assert 'router._request_plugin_decision' not in source


def test_active_ingress_has_no_direct_route_runtime_owner() -> None:
    targets = [
        ROOT / 'app/main.py',
        ROOT / 'qq_agent_service/app/router.py',
        ROOT / 'qq_agent_service/app/qqma_session_mirror.py',
        ROOT / 'qq_agent_service/app/openclaw_persistent_backend.py',
        ROOT / 'plugins/wotb/group_identity_gate.py',
        ROOT / 'qq_agent_service/app/manager_client.py',
        ROOT / 'qq_agent_service/app/reply_normalizer.py',
        ROOT / 'plugins/non_at_business/runtime.py',
    ]
    forbidden = ('plugins.',)
    for path in targets:
        source = path.read_text(encoding='utf-8')
        tree = ast.parse(source)
        imports = [
            node.module or ''
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        ]
        direct_plugin_imports = [name for name in imports if name.startswith(forbidden)]
        typed_error_imports = {
            'plugins.comfyui_wai.plugin', 'plugins.cosyvoice_tts.plugin', 'plugins.soulx_singing.plugin',
        }
        assert not [name for name in direct_plugin_imports if name not in typed_error_imports], path
        if path in {ROOT / 'app/main.py', ROOT / 'qq_agent_service/app/router.py', ROOT / 'plugins/non_at_business/runtime.py'}:
            assert 'get_help_reply' not in source and 'parse_help_command' not in source, path
        assert 'runtime_action(' not in source, path
        assert "'_list_group_members'" not in source, path
    manager_source = (ROOT / 'qq_agent_service' / 'app' / 'manager_client.py').read_text(encoding='utf-8')
    assert 'def get_help_reply(' not in manager_source
    assert 'def parse_help_command(' not in manager_source
    for path in (ROOT / 'plugins' / 'help' / 'plugin.py', ROOT / 'plugins' / 'help' / 'runtime.py'):
        assert 'qq_agent_service.app.manager_core' not in path.read_text(encoding='utf-8'), path


def test_auxiliary_plugin_services_expose_only_typed_framework_contracts() -> None:
    from qqa_core import PluginRuntime
    from plugins.group_card_audit import runtime as group_card_runtime
    from plugins.group_card_audit.plugin import GroupCardAuditPlugin

    assert callable(GroupCardAuditPlugin.parse_group_card)
    assert callable(GroupCardAuditPlugin.list_group_members)
    assert not hasattr(GroupCardAuditPlugin, 'runtime_action')

    runtime = PluginRuntime()
    original_list_group_members = group_card_runtime._list_group_members
    try:
        group_card_service = runtime.get_service('group_card_audit')
        assert group_card_service is not None
        assert group_card_service.parse_group_card('')['valid'] is False
        group_card_runtime._list_group_members = lambda _group_id, refresh=False: ([{'user_id': 'u1'}], '')
        assert group_card_service.list_group_members('g1', refresh=True) == ([{'user_id': 'u1'}], '')
    finally:
        group_card_runtime._list_group_members = original_list_group_members
        runtime.reset()


def test_arsenal_domain_operations_are_plugin_owned() -> None:
    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    tree = ast.parse(source)
    direct_arsenal_imports = [
        node.module or ''
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and (node.module or '').startswith('qq_agent_service.app.arsenal')
    ]
    assert not direct_arsenal_imports
    for forbidden in (
        'arsenal_catalog_update_runner.',
        'arsenal_catalog_update_recording.',
        'arsenal_session_lifecycle.',
        'qqma_recharge_session_lifecycle.',
        'handle_arsenal_launch_notice_gate(',
    ):
        assert forbidden not in source

    from plugins.arsenal.plugin import ArsenalRouteService

    service = ArsenalRouteService()
    for method in (
        'record_catalog_product', 'run_catalog_action', 'start_catalog_update',
        'resume_catalog_session', 'start_background_workflows',
        'stop_background_workflows', 'lifecycle_status', 'handle_launch_notice',
        'admin_catalog', 'save_admin_product', 'delete_admin_product',
    ):
        assert callable(getattr(service, method, None)), method


def test_arsenal_giftcard_market_leaf_is_plugin_owned() -> None:
    legacy_path = ROOT / 'qq_agent_service/app/arsenal_giftcard_market.py'
    plugin_path = ROOT / 'plugins/arsenal/giftcard_market.py'
    runtime_source = (ROOT / 'plugins/arsenal/runtime.py').read_text(encoding='utf-8')

    assert not legacy_path.exists()
    assert plugin_path.exists()
    assert 'from plugins.arsenal import giftcard_market as arsenal_giftcard_market' in runtime_source
    assert 'qq_agent_service.app.arsenal_giftcard_market' not in runtime_source
    assert 'from plugins.arsenal.giftcard_market import' not in runtime_source


def test_arsenal_catalog_service_preserves_runner_result_contracts() -> None:
    from plugins.arsenal import plugin as arsenal_plugin

    service = arsenal_plugin.ArsenalRouteService()
    runner = arsenal_plugin.arsenal_catalog_update_runner
    recording = arsenal_plugin.arsenal_catalog_update_recording
    originals = {
        'active_run_id': runner.active_run_id,
        'validate': runner.validate_recording_product_against_current_detail,
        'tool_result': runner.recording_product_tool_result,
        'record': recording.record_product,
        'bind': recording.bind_catalog_run,
        'run': runner.run_catalog_action,
        'start': runner.start_catalog_update_from_forced_request,
        'resume': runner.resume_catalog_session,
    }
    try:
        runner.active_run_id = lambda: 'run-1'
        recording.bind_catalog_run = lambda body, active_run_id: {'bound': body, 'run_id': active_run_id}
        runner.validate_recording_product_against_current_detail = lambda run_id, payload: {'ok': True}
        recording.record_product = lambda payload: {'ok': True, 'recorded': True, 'payload': payload}
        runner.recording_product_tool_result = lambda result: {**result, 'normalized': True}
        assert service.record_catalog_product({'sku': 's1'}) == {
            'ok': True,
            'recorded': True,
            'payload': {'bound': {'sku': 's1'}, 'run_id': 'run-1'},
            'run_id': 'run-1',
            'normalized': True,
        }
        runner.run_catalog_action = lambda action, body: {'ok': True, 'action': action, 'body': body}
        assert service.run_catalog_action({'action': 'coordinate_click'}) == {
            'ok': True, 'action': 'coordinate_click', 'body': {'action': 'coordinate_click'},
        }
        runner.start_catalog_update_from_forced_request = lambda **kwargs: {'started': True, **kwargs}
        assert service.start_catalog_update({'nonce': 'n', 'run_id': 'r', 'wait_launch_seconds': 7}) == {
            'started': True, 'nonce': 'n', 'run_id': 'r', 'wait_launch_seconds': 7,
        }
        runner.resume_catalog_session = lambda run_id, timeout_seconds: {'submitted': True, 'run_id': run_id, 'timeout_seconds': timeout_seconds}
        assert service.resume_catalog_session({'run_id': 'r', 'timeout_seconds': 9}) == {
            'submitted': True, 'run_id': 'r', 'timeout_seconds': 9,
        }
    finally:
        runner.active_run_id = originals['active_run_id']
        runner.validate_recording_product_against_current_detail = originals['validate']
        runner.recording_product_tool_result = originals['tool_result']
        recording.record_product = originals['record']
        recording.bind_catalog_run = originals['bind']
        runner.run_catalog_action = originals['run']
        runner.start_catalog_update_from_forced_request = originals['start']
        runner.resume_catalog_session = originals['resume']


def test_niuniu_injection_command_classification_is_plugin_owned() -> None:
    from plugins.niuniu.plugin import NiuniuPlugin

    plugin = NiuniuPlugin()
    injection = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'niuniu.injection_command_classification.v1',
        '_qqa_internal_payload': {'text': '注入', 'context': {'message_segments': []}},
    })).to_legacy()
    assert isinstance(injection, dict) and injection['decision'] == {'is_injection_command': True}
    ordinary = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': 'niuniu.injection_command_classification.v1',
        '_qqa_internal_payload': {'text': '注入排行', 'context': {'message_segments': []}},
    })).to_legacy()
    assert isinstance(ordinary, dict) and ordinary['decision'] == {'is_injection_command': False}
    original_classifier = plugin.is_injection_command_text
    try:
        plugin.is_injection_command_text = lambda _text, _context: 'truthy'
        malformed = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': 'niuniu.injection_command_classification.v1',
            '_qqa_internal_payload': {'text': '注入', 'context': {'message_segments': []}},
        })).to_legacy()
        assert isinstance(malformed, dict) and malformed['decision'] == {'is_injection_command': False}
    finally:
        plugin.is_injection_command_text = original_classifier

def test_model_final_event_preserves_correlated_ingress_provenance(monkeypatch) -> None:
    from qq_agent_service.app import openclaw_persistent_backend as backend, plugin_dispatch, qqma_session_mirror as mirror

    events = []
    monkeypatch.setattr(plugin_dispatch, 'emit_plugin_event', lambda name, payload: events.append((name, payload)))
    monkeypatch.setattr(mirror, 'emit_plugin_event', lambda name, payload: events.append((name, payload)))
    backend._emit_model_final_event({}, {
        'message_id': '123456', 'current_speaker': {'user_id': '10001'},
    }, reply_text='direct')
    mirror._emit_model_final_event({}, {'user_id': '20002', 'scene': 'private'}, {
        'inbound_message_id': '654321', 'speaker_user_id': '10001',
    }, reply_text='mirror', output_is_interim=False)
    assert [event[1]['turn']['inbound_message_id'] for event in events] == ['123456', '654321']
    assert [event[1]['turn']['speaker_user_id'] for event in events] == ['10001', '10001']
    assert events[1][1]['turn']['route']['user_id'] == '20002'
    for path in (
        ROOT / 'qq_agent_service/app/openclaw_persistent_backend.py',
        ROOT / 'qq_agent_service/app/qqma_session_mirror.py',
    ):
        source = path.read_text(encoding='utf-8')
        assert '_enqueue_memory_build' not in source
        assert "emit_plugin_event('air.model_final.v1'" in source


def test_memory_model_final_build_is_plugin_owned() -> None:
    from plugins.memory import runtime as memory_runtime
    from plugins.memory.plugin import MemoryPlugin

    plugin = MemoryPlugin(config={'scope': {'default': 'enabled'}})
    captured: dict = {}
    original = memory_runtime.evaluate_build_trigger
    memory_runtime.evaluate_build_trigger = lambda signal: captured.update(signal=signal) or {'enqueued': 1, 'reason': 'queued'}
    try:
        result = plugin.on_event({'event_type': 'air.model_final.v1', 'payload': {
            'origin': 'persistent_backend',
            'metadata': {'memory_build_evidence': {'subject_user_id': '10001', 'evidence_message_ids': ['123456'], 'confidence': 0.9}},
            'reply_text': '收到',
            'output_is_interim': False,
            'turn': {'reply_delivery': {}, 'task_type': '', 'speaker_user_id': '10001', 'inbound_message_id': '123456', 'current_speaker': {'user_id': '10001'}, 'group': {}},
        }})
    finally:
        memory_runtime.evaluate_build_trigger = original
    assert result.reason == 'model_final_memory_build_checked'
    assert captured == {'signal': {
        'source_kind': 'model_final', 'subtype': 'private_direct_reply',
        'evidence': {'subject_user_id': '10001', 'group_id': '', 'evidence_message_ids': ['123456'], 'confidence': 0.9, 'reason': ''}, 'reply_text': '收到',
        'task_type': '', 'route_scene': 'private', 'group_id': '',
    }}
    assert plugin.on_event({'event_type': 'air.model_final.v1', 'payload': {'origin': 'persistent_backend'}}).type == PluginResultType.PASS
    interaction_source = (ROOT / 'plugins/interaction_trigger/plugin.py').read_text(encoding='utf-8')
    assert 'air.model_final.v1' not in interaction_source
    assert 'evaluate_memory_build_trigger' not in interaction_source
    for path in (
        ROOT / 'qq_agent_service/app/openclaw_persistent_backend.py',
        ROOT / 'qq_agent_service/app/qqma_session_mirror.py',
    ):
        source = path.read_text(encoding='utf-8')
        assert "_plugin_service('interaction_trigger')" not in source
        assert '.evaluate_memory_build_trigger(' not in source
        assert "'interaction_trigger.memory_build_trigger.v1'" not in source
        assert "emit_plugin_event('air.model_final.v1'" in source


def test_private_model_evidence_requires_exact_turn_provenance() -> None:
    from plugins.memory import runtime as memory_runtime
    from plugins.memory.plugin import MemoryPlugin
    from qq_agent_service.app.reply_normalizer import normalize_model_reply_with_metadata

    plugin = MemoryPlugin(config={'scope': {'default': 'enabled'}})
    calls = []
    original = memory_runtime.evaluate_build_trigger
    memory_runtime.evaluate_build_trigger = lambda signal: calls.append(signal) or {'enqueued': 1}
    evidence = {'subject_user_id': '10001', 'group_id': '', 'evidence_message_ids': ['123456'], 'confidence': 0.9}
    metadata = normalize_model_reply_with_metadata({'reply': '收到', 'memory_build_evidence': evidence})['metadata']
    turn = {'speaker_user_id': '10001', 'inbound_message_id': '123456', 'route': {'scene': 'private', 'user_id': '10001'}}
    def emit(evidence_value, turn_value):
        return plugin.on_event({'event_type': 'air.model_final.v1', 'payload': {
            'origin': 'session_mirror', 'metadata': {'memory_build_evidence': evidence_value},
            'reply_text': '收到', 'turn': turn_value,
        }})
    try:
        assert emit(metadata['memory_build_evidence'], turn).reason == 'model_final_memory_build_checked'
        assert len(calls) == 1 and calls[0]['evidence']['subject_user_id'] == '10001'
        assert emit({**evidence, 'subject_user_id': '20002'}, turn).reason == 'model_final_memory_provenance_mismatch'
        assert emit({**evidence, 'evidence_message_ids': ['123456', '999999']}, turn).reason == 'model_final_memory_provenance_mismatch'
        assert emit({**evidence, 'group_id': 'invalid'}, turn).reason == 'model_final_memory_provenance_mismatch'
        assert emit(evidence, {**turn, 'inbound_message_id': ''}).reason == 'model_final_memory_provenance_mismatch'
        assert emit(evidence, {**turn, 'route': {'scene': 'private', 'user_id': '20002'}}).reason == 'model_final_memory_provenance_mismatch'
        assert len(calls) == 1
    finally:
        memory_runtime.evaluate_build_trigger = original


def test_group_model_evidence_uses_group_batch_memory_path_only() -> None:
    from plugins.memory import runtime as memory_runtime
    from plugins.memory.plugin import MemoryPlugin

    plugin = MemoryPlugin(config={'scope': {'default': 'enabled'}})
    calls = []
    original = memory_runtime.evaluate_build_trigger
    memory_runtime.evaluate_build_trigger = lambda signal: calls.append(signal) or {'enqueued': 1}
    turn = {'reply_delivery': {'direct_bot_mention': True}, 'route': {'scene': 'group', 'group_id': '10002'}}
    def emit(ids):
        return plugin.on_event({'event_type': 'air.model_final.v1', 'payload': {
            'origin': 'session_mirror', 'reply_text': '收到', 'turn': turn,
            'metadata': {'memory_build_evidence': {'subject_user_id': '10001', 'group_id': '10002', 'evidence_message_ids': ids, 'confidence': 0.9}},
        }})
    try:
        assert emit(['123456', 'qqa-in-999999']).reason == 'model_final_memory_not_eligible'
        assert emit(['qqa-in-999999']).reason == 'model_final_memory_not_eligible'
        assert calls == []
    finally:
        memory_runtime.evaluate_build_trigger = original


def test_model_memory_build_respects_memory_plugin_scope(monkeypatch) -> None:
    from plugins.memory import runtime as memory_runtime
    from plugins.memory.plugin import MemoryPlugin

    memory = MemoryPlugin(config={'scope': {'default': 'enabled', 'private_enabled': False, 'disabled_groups': ['10002']}})
    calls = []
    monkeypatch.setattr(memory_runtime, 'evaluate_build_trigger', lambda payload: calls.append(payload) or {'enqueued': 1})
    assert memory._scope_enabled('') is False
    assert memory._scope_enabled('10002') is False
    assert memory._scope_enabled('10003') is True
    event = {'event_type': 'air.model_final.v1', 'payload': {
        'origin': 'persistent_backend', 'reply_text': '收到',
        'turn': {'speaker_user_id': '10001', 'inbound_message_id': '123456'},
        'metadata': {'memory_build_evidence': {'subject_user_id': '10001', 'evidence_message_ids': ['123456'], 'confidence': 0.9}},
    }}
    assert memory.on_event(event).reason == 'memory_scope_disabled'
    assert calls == []
    memory.config['scope']['private_enabled'] = True
    memory.on_event(event)
    assert len(calls) == 1 and calls[-1]['evidence']['subject_user_id'] == '10001'


def _retired_proactive_group_batch_record_is_plugin_owned_and_preserves_capture_failure_boundary() -> None:
    from app import main
    from plugins.interaction_trigger.plugin import GROUP_BATCH_RECORD_OPERATION, InteractionTriggerPlugin

    plugin = InteractionTriggerPlugin()
    record = {
        'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'text': 'recent text',
        'source_facts': [{'type': 'qq_chat_image_path', 'path': '/tmp/image.png'}],
    }
    captured: dict = {}
    plugin.record_group_batch_message = lambda **kwargs: captured.update(kwargs) or {'recorded': True}
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': GROUP_BATCH_RECORD_OPERATION,
        '_qqa_internal_payload': {'record': record},
    })).to_legacy()
    assert isinstance(result, dict)
    assert result['decision'] == {'outcome': 'success', 'result': {'recorded': True}}
    assert captured == record
    assert plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': GROUP_BATCH_RECORD_OPERATION,
        '_qqa_internal_payload': {'record': 'bad'},
    })).to_legacy() is None
    for producer, expected_error in (
        (lambda **_kwargs: 'bad result', 'invalid_group_batch_record_result'),
        (lambda **_kwargs: (_ for _ in ()).throw(RuntimeError('runtime failed')), 'RuntimeError:runtime failed'),
    ):
        plugin.record_group_batch_message = producer
        failed = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': GROUP_BATCH_RECORD_OPERATION,
            '_qqa_internal_payload': {'record': record},
        })).to_legacy()
        assert isinstance(failed, dict)
        assert failed['decision'] == {'outcome': 'failed', 'error': expected_error}

    original_dispatch = main._dispatch_named_plugin
    try:
        for routed in (
            None,
            {},
            {'decision': 'bad'},
            {'decision': {'outcome': 'success', 'result': 'bad'}},
            {'decision': {'outcome': 'failed'}},
            {'decision': {'outcome': 'failed', 'error': ''}},
            {'decision': {'outcome': 'failed', 'error': ['not', 'a', 'string']}},
        ):
            main._dispatch_named_plugin = lambda _name, _content, _extras, routed=routed: routed
            assert main._proactive_group_batch_record('g1', 'u1', 'm1', 'text', record['source_facts']) is None
        main._dispatch_named_plugin = lambda _name, _content, _extras: {
            'decision': {'outcome': 'failed', 'error': 'RuntimeError:runtime failed'},
        }
        try:
            main._proactive_group_batch_record('g1', 'u1', 'm1', 'text', record['source_facts'])
        except RuntimeError as exc:
            assert 'runtime failed' in str(exc)
        else:
            raise AssertionError('failed proactive operation must preserve capture failure audit boundary')
    finally:
        main._dispatch_named_plugin = original_dispatch

    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    assert 'def _capture_group_memory(' not in source
    assert 'memory.group_capture.v1' not in source
    assert source.count("dispatch_configured_admitted_message_action('group-memory-capture'") == 1


def test_main_has_no_retired_newcomer_followup_wrapper() -> None:
    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    assert 'def _join_workflows_newcomer_followup_active(' not in source


def test_join_workflows_friend_approval_is_strictly_plugin_owned() -> None:
    from app import main
    from qqa_core.plugin_host import PluginHost
    from plugins.join_workflows.plugin import JOIN_WORKFLOWS_FRIEND_REQUEST_APPROVAL_OPERATION, JoinWorkflowsPlugin

    calls: list[tuple[str, str, dict]] = []

    class Client:
        def set_friend_add_request(self, flag, *, approve, remark):
            calls.append(('friend', str(flag), {'approve': approve, 'remark': remark}))
            return {'ok': True}

        def set_doubt_friends_add_request(self, flag, *, approve):
            calls.append(('doubt', str(flag), {'approve': approve}))
            return {'ok': True}

    bridge = FrameworkBridge(
        feature_config=lambda _feature: {}, project_root=ROOT, service_root=ROOT / 'qq_agent_service',
        session_key=lambda value: value, audit_event=lambda _event, _payload: None, preview_text=lambda value, _limit: value,
        safe_group_id=lambda value: value, worker_post_json=lambda *_args: {}, send_group_text=lambda *_args, **_kwargs: {}, mark_group_essence=lambda _message_id: {},
        friend_request_setter=lambda flag, approve, remark: Client().set_friend_add_request(flag, approve=approve, remark=remark),
        doubt_friend_request_setter=lambda flag, approve: Client().set_doubt_friends_add_request(flag, approve=approve),
    )
    plugin = JoinWorkflowsPlugin(services=PluginServices(framework=bridge))
    original_runtime = main.plugin_runtime
    try:
        result = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': JOIN_WORKFLOWS_FRIEND_REQUEST_APPROVAL_OPERATION,
            '_qqa_internal_payload': {'event': {'flag': 'friend-1'}, 'hook': 'request.friend', 'transport': 'qqbot'},
        })).to_legacy()
        assert result['decision'] == {
            'outcome': 'onebot_inbound_hook_response', 'status': 200,
            'body': {'accepted': True, 'handled': True, 'status': 'approved', 'result': {'ok': True}},
        }
        assert calls == [('friend', 'friend-1', {'approve': True, 'remark': ''})]
        manifest = PluginManifest(name='join_workflows', module='plugins.join_workflows.plugin', config={
            'onebot_inbound_hooks': {
                'request.friend': {
                    'operation': JOIN_WORKFLOWS_FRIEND_REQUEST_APPROVAL_OPERATION,
                    'unavailable_response': {
                        'status': 503,
                        'body': {'accepted': True, 'handled': False, 'reason': 'join_workflows_plugin_unavailable'},
                    },
                },
            },
        })
        host = PluginHost(manifests=[manifest], services=PluginServices())
        host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': manifest.name, 'priority': manifest.priority})()]

        class Runtime:
            def dispatch_configured_onebot_inbound_hook_legacy(self, hook, event, transport):
                return host.dispatch_configured_onebot_inbound_hook(hook, event, transport).to_legacy()

        main.plugin_runtime = lambda: Runtime()
        response = main._onebot_inbound_hook_response('request.friend', {'flag': 'friend-2'}, 'qqbot')
        assert response.status_code == 200
        assert json.loads(response.body) == {
            'accepted': True, 'handled': True, 'status': 'approved', 'result': {'ok': True},
        }
        assert calls[-1] == ('friend', 'friend-2', {'approve': True, 'remark': ''})
    finally:
        main.plugin_runtime = original_runtime

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert 'def _join_workflows_friend_request_approval_decision' not in source
    assert 'def _friend_request_event_from_payload' not in source
    assert 'set_friend_add_request' not in source
    assert 'set_doubt_friends_add_request' not in source


def test_arsenal_lifecycle_health_status_is_plugin_owned_and_preserves_health_contract() -> None:
    from app import main
    from plugins.arsenal.plugin import ARSENAL_LIFECYCLE_STATUS_OPERATION, ArsenalPlugin

    plugin = ArsenalPlugin()
    expected = {
        'arsenal_session_lifecycle': {'alive': True, 'source': 'arsenal'},
        'qqma_recharge_session_lifecycle': {'alive': True, 'source': 'recharge'},
    }
    ensures: list[bool] = []
    plugin.service.lifecycle_status = lambda *, ensure: ensures.append(ensure) or expected
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': ARSENAL_LIFECYCLE_STATUS_OPERATION,
        '_qqa_internal_payload': {'ensure': True},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': expected}
    assert ensures == [True]
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': ARSENAL_LIFECYCLE_STATUS_OPERATION,
        '_qqa_internal_payload': {'ensure': 1},
    })).to_legacy()
    assert isinstance(result, dict) and result['decision'] == {'outcome': 'success', 'result': expected}
    assert ensures == [True, False]

    original_status = main.qqma_mirror_listener_status
    original_runtime = main.plugin_runtime
    try:
        main.qqma_mirror_listener_status = lambda: {'alive': True}
        main.plugin_runtime = lambda: type('Runtime', (), {'collect_configured_health_projections': lambda _self: expected})()
        health = asyncio.run(main.health())
        assert health == {
            'status': 'ok',
            'service': 'qqagent-unified',
            'qqma_mirror_listener': {'alive': True},
            **expected,
        }
    finally:
        main.qqma_mirror_listener_status = original_status
        main.plugin_runtime = original_runtime

    source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    assert "_plugin_route_service('arsenal')" not in source
    for retired in ('_arsenal_lifecycle_status_for_health', 'arsenal.lifecycle_status.v1', 'arsenal_session_lifecycle', 'qqma_recharge_session_lifecycle'):
        assert retired not in source




def test_join_workflows_owns_newcomer_followup_operations() -> None:
    from plugins.join_workflows.plugin import JoinWorkflowsPlugin
    from plugins.join_workflows import newcomer_followup

    plugin = JoinWorkflowsPlugin()
    original_active = newcomer_followup.active_item
    original_submit = newcomer_followup.submit_newcomer_non_at_message
    try:
        newcomer_followup.active_item = lambda group_id, user_id: {'group_id': group_id, 'user_id': user_id} if group_id == 'g1' else None
        active = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': 'join_workflows.newcomer_followup_active.v1',
            '_qqa_internal_payload': {'scene': 'group', 'has_bot_mention': True, 'group_id': 'g1', 'user_id': 'u1'},
        })).to_legacy()
        inactive = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': 'join_workflows.newcomer_followup_active.v1',
            '_qqa_internal_payload': {'group_id': 'g2', 'user_id': 'u1'},
        })).to_legacy()
        assert isinstance(active, dict) and active['decision']['active'] is True and active['decision']['directive']['bypass_entitlement'] is True
        assert isinstance(inactive, dict) and inactive['decision'] == {'active': False}
        submitted: list[dict] = []
        newcomer_followup.submit_newcomer_non_at_message = lambda **kwargs: submitted.append(kwargs) or {'submitted': True, 'reason': 'active_newcomer_followup'}
        result = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': 'join_workflows.newcomer_followup_submit.v1',
            '_qqa_internal_payload': {'group_id': 'g1', 'user_id': 'u1', 'text': 'hello', 'message_id': 'm1', 'recent': [], 'current_speaker': {'name': 'n'}},
        })).to_legacy()
        assert isinstance(result, dict) and result['decision'] == {'result': {'submitted': True, 'reason': 'active_newcomer_followup'}}
        assert submitted == [{'group_id': 'g1', 'user_id': 'u1', 'text': 'hello', 'message_id': 'm1', 'recent': [], 'current_speaker': {'name': 'n'}}]
    finally:
        newcomer_followup.active_item = original_active
        newcomer_followup.submit_newcomer_non_at_message = original_submit

    raw_manifest = yaml.safe_load((ROOT / 'qq_agent_service/config/plugins.yaml').read_text(encoding='utf-8'))
    join_manifest = PluginManifest.from_dict(next(item for item in raw_manifest['plugins'] if item['name'] == 'join_workflows'))
    assert join_manifest.config['router_capabilities'] == [{
        'name': 'newcomer-followup-active',
        'operation': 'join_workflows.newcomer_followup_active.v1',
    }]
    original_active = newcomer_followup.active_item
    try:
        newcomer_followup.active_item = lambda group_id, user_id: {'group_id': group_id, 'user_id': user_id} if group_id == 'g1' else None
        host = PluginHost([join_manifest])
        host.plugins = [type('Loaded', (), {
            'manifest': join_manifest, 'instance': plugin, 'name': join_manifest.name, 'priority': join_manifest.priority,
        })()]
        assert host.resolve_configured_router_capability('newcomer-followup-active', {'scene': 'group', 'has_bot_mention': True, 'group_id': 'g1', 'user_id': 'u1'})['active'] is True
        assert host.resolve_configured_router_capability('newcomer-followup-active', {'group_id': 'g2', 'user_id': 'u1'}) == {'active': False}
        from qq_agent_service.app import router
        original_resolver = router._resolve_router_capability
        try:
            router._resolve_router_capability = host.resolve_configured_router_capability
            directive = router._configured_direct_turn_directive('group', 'g1', 'u1', True, 'm1')
            assert directive['task_type'] == 'newcomer_group_chat'
            assert directive['bypass_entitlement'] is True
            assert directive['context']['newcomer_followup']['route'] == 'direct_mention_newcomer_session'
            assert router._configured_direct_turn_directive('group', 'g1', 'u1', False, 'm1') is None
            assert router._configured_direct_turn_directive('private', 'g1', 'u1', True, 'm1') is None
            assert router._configured_direct_turn_directive('group', 'g2', 'u1', True, 'm1') is None
        finally:
            router._resolve_router_capability = original_resolver
    finally:
        newcomer_followup.active_item = original_active

    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert 'def active_newcomer_followup(' not in source
    assert 'def submit_newcomer_non_at_message(' not in source
    projection = source[source.index('def _configured_direct_turn_directive'):source.index('def _canonical_group_id')]
    assert '_resolve_router_capability(' in projection
    assert 'newcomer-followup-active' in projection
    assert 'join_workflows.newcomer_followup_active.v1' not in projection
    assert "_request_plugin_decision('join_workflows'" not in projection


def test_join_workflows_welcome_and_followup_use_only_framework_bridge() -> None:
    welcome_source = (ROOT / 'plugins/join_workflows/welcome.py').read_text(encoding='utf-8')
    followup_source = (ROOT / 'plugins/join_workflows/newcomer_followup.py').read_text(encoding='utf-8')
    plugin_source = (ROOT / 'plugins/join_workflows/plugin.py').read_text(encoding='utf-8')
    sdk_source = (ROOT / 'qqa_plugin_sdk/framework_bridge.py').read_text(encoding='utf-8')
    app_bridge_source = (ROOT / 'qq_agent_service/app/framework_bridge.py').read_text(encoding='utf-8')
    assert not (ROOT / 'qq_agent_service/app/newcomer_followup.py').exists()
    for forbidden in (
        'from qq_agent_service.app.config_service import',
        'from qq_agent_service.app.group_registry import',
        'from qq_agent_service.app.outbound_service import',
        'from qq_agent_service.app.newcomer_followup import',
    ):
        assert forbidden not in welcome_source
    assert 'from qq_agent_service.app.model_backend import' not in followup_source
    assert 'from qq_agent_service.app.router import' not in followup_source
    assert "SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'qq_agent_service'" in followup_source
    assert 'cfg = _framework_bridge().runtime_config()' in welcome_source
    assert "return _framework_bridge().feature_enabled(gid, 'join_welcome')" in welcome_source
    assert 'return _framework_bridge().send_group_text(*args, **kwargs)' in welcome_source
    assert 'return _framework_bridge().send_group_image(*args, **kwargs)' in welcome_source
    assert 'return _framework_bridge().send_group_mixed_text_image(*args, **kwargs)' in welcome_source
    assert followup_source.count('result = _framework_bridge().submit_persistent_qqma(payload, timeout_seconds)') == 2
    assert '_framework_bridge().build_qqma_prompt_payload(' in followup_source
    assert 'qqma_prompt_payload_builder' in sdk_source
    assert 'qqma_prompt_payload_builder=_build_qqma_prompt_payload' in app_bridge_source
    assert 'newcomer_followup.configure_framework_bridge(framework)' in plugin_source
    assert 'welcome.configure_framework_bridge(framework)' in plugin_source


def test_join_workflows_card_rename_uses_only_framework_bridge() -> None:
    card_source = (ROOT / 'plugins/join_workflows/card_rename.py').read_text(encoding='utf-8')
    plugin_source = (ROOT / 'plugins/join_workflows/plugin.py').read_text(encoding='utf-8')
    sdk_source = (ROOT / 'qqa_plugin_sdk/framework_bridge.py').read_text(encoding='utf-8')
    app_bridge_source = (ROOT / 'qq_agent_service/app/framework_bridge.py').read_text(encoding='utf-8')
    for forbidden in (
        'from qq_agent_service.app.config_service import',
        'from qq_agent_service.app.group_registry import',
        'from qq_agent_service.app.snowluma_client import',
    ):
        assert forbidden not in card_source
    assert 'cfg = _framework_bridge().runtime_config()' in card_source
    assert "_framework_bridge().feature_enabled(gid, 'join_card_rename')" in card_source
    assert "_framework_bridge().feature_enabled(gid, 'join_request_auto_approve')" in card_source
    assert "_framework_bridge().set_group_card(group_id, user_id, card, timeout_seconds=12)" in card_source
    assert 'card_rename.configure_framework_bridge(framework)' in plugin_source
    assert sdk_source.count('def set_group_card(') == 1
    assert 'group_card_setter=_set_group_card' in app_bridge_source
    assert app_bridge_source.count("'/set_group_card'") == 1


def test_join_workflows_system_request_poll_uses_only_framework_bridge() -> None:
    poll_source = (ROOT / 'plugins/join_workflows/system_request_poll.py').read_text(encoding='utf-8')
    sdk_source = (ROOT / 'qqa_plugin_sdk/framework_bridge.py').read_text(encoding='utf-8')
    app_bridge_source = (ROOT / 'qq_agent_service/app/framework_bridge.py').read_text(encoding='utf-8')
    for forbidden in (
        'from qq_agent_service.app.config_service import',
        'from qq_agent_service.app.group_registry import',
        'from qq_agent_service.app.snowluma_client import',
    ):
        assert forbidden not in poll_source
    assert 'return self._plugin.services.framework_bridge()' in poll_source
    assert 'self._framework().list_doubt_friend_requests(20)' in poll_source
    assert 'self._framework().list_group_system_messages(timeout_seconds=12)' in poll_source
    assert "self._framework().feature_enabled(group_id, 'join_request_review')" in poll_source
    assert "self._framework().feature_enabled(group_id, 'join_request_auto_approve')" in poll_source
    assert 'config = self._framework().runtime_config()' in poll_source
    assert 'review.processed_status' in poll_source and 'review.cleanup_state' in poll_source
    assert sdk_source.count('def list_doubt_friend_requests(') == 1
    assert sdk_source.count('def list_group_system_messages(') == 1
    assert 'doubt_friend_request_lister=_list_doubt_friend_requests' in app_bridge_source
    assert 'group_system_message_lister=_list_group_system_messages' in app_bridge_source
    assert app_bridge_source.count("'get_group_system_msg'") == 1


def test_join_workflows_entry_uses_only_framework_bridge() -> None:
    plugin_source = (ROOT / 'plugins/join_workflows/plugin.py').read_text(encoding='utf-8')
    sdk_source = (ROOT / 'qqa_plugin_sdk/framework_bridge.py').read_text(encoding='utf-8')
    app_bridge_source = (ROOT / 'qq_agent_service/app/framework_bridge.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app.config_service import' not in plugin_source
    assert 'from qq_agent_service.app.snowluma_client import' not in plugin_source
    assert 'config = framework.runtime_config()' in plugin_source
    assert 'self.services.framework_bridge().kick_group_member(group_id, user_id, reject_add_request=False, timeout_seconds=12)' in plugin_source
    assert 'framework.set_doubt_friends_add_request(flag, approve=True)' in plugin_source
    assert "framework.set_friend_add_request(flag, approve=True, remark='')" in plugin_source
    for method in ('kick_group_member', 'set_friend_add_request', 'set_doubt_friends_add_request'):
        assert sdk_source.count(f'def {method}(') == 1
    assert "'set_group_kick'" in app_bridge_source
    assert 'group_member_kicker=_kick_group_member' in app_bridge_source
    assert 'friend_request_setter=_set_friend_add_request' in app_bridge_source
    assert 'doubt_friend_request_setter=_set_doubt_friends_add_request' in app_bridge_source


def test_join_workflows_review_uses_only_framework_bridge() -> None:
    review_source = (ROOT / 'plugins/join_workflows/review.py').read_text(encoding='utf-8')
    plugin_source = (ROOT / 'plugins/join_workflows/plugin.py').read_text(encoding='utf-8')
    sdk_source = (ROOT / 'qqa_plugin_sdk/framework_bridge.py').read_text(encoding='utf-8')
    app_bridge_source = (ROOT / 'qq_agent_service/app/framework_bridge.py').read_text(encoding='utf-8')
    for forbidden in (
        'from qq_agent_service.app.config_service import',
        'from qq_agent_service.app.group_registry import',
        'from qq_agent_service.app.snowluma_client import',
        'from qq_agent_service.app.qqbot_transport import',
    ):
        assert forbidden not in review_source
    assert 'cfg = _framework_bridge().runtime_config()' in review_source
    assert "framework.feature_enabled(gid, 'join_request_review')" in review_source
    assert "framework.feature_enabled(gid, 'join_request_auto_approve')" in review_source
    assert '_framework_bridge().review_group_add_request(' in review_source
    assert 'review.configure_framework_bridge(framework)' in plugin_source
    assert sdk_source.count('def review_group_add_request(') == 1
    assert 'group_add_request_reviewer=_review_group_add_request' in app_bridge_source
    assert app_bridge_source.count("'/set_group_add_request'") == 1




def test_session_mirror_uses_typed_moderation_event_results() -> None:
    from types import SimpleNamespace
    from qq_agent_service.app import qqma_session_mirror as mirror

    payloads: list[dict] = []
    original = mirror.emit_plugin_event
    try:
        mirror.emit_plugin_event = lambda event_type, payload: payloads.append({'event_type': event_type, **payload}) or [
            SimpleNamespace(plugin='other', result=PluginResult.handoff(payload={'results': [{'wrong': True}]})),
            SimpleNamespace(plugin='moderation', result=PluginResult.handoff(payload={'results': [{'ok': True}]})),
        ]
        assert mirror._moderation_event_results(
            [{'action': 'mute'}], group_id='g1', source_user_id='u1', source_message_id='m1', dry_run=True,
        ) == [{'ok': True}]
        assert payloads == [{
            'event_type': 'qqa.qqma_moderation_actions.v1', 'actions': [{'action': 'mute'}],
            'group_id': 'g1', 'user_id': 'u1', 'message_id': 'm1', 'dry_run': True,
        }]
        mirror.emit_plugin_event = lambda *_args, **_kwargs: [
            SimpleNamespace(plugin='moderation', result=PluginResult.handoff(payload={'results': ['malformed']})),
        ]
        assert mirror._moderation_event_results(
            [{'action': 'mute'}], group_id='g1', source_user_id='u1', source_message_id='m1', dry_run=False,
        ) == []
    finally:
        mirror.emit_plugin_event = original

    source = (ROOT / 'qq_agent_service/app/qqma_session_mirror.py').read_text(encoding='utf-8')
    assert "_plugin_service('moderation')" not in source
    assert '.apply_actions(' not in source
    assert source.count('_moderation_event_results(') == 3


def test_router_delegates_arsenal_instruction_memory_to_configured_memory_plugin() -> None:
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    memory_source = (ROOT / 'plugins/memory/plugin.py').read_text(encoding='utf-8')
    config = (ROOT / 'qq_agent_service/config/plugins.yaml').read_text(encoding='utf-8')
    assert 'memory.mark_router_instruction_interaction.v1' not in source
    assert "shared_dispatch_configured_admitted_message_action('router-instruction-interaction'" in source
    assert "shared_dispatch_configured_admitted_message_action('profile-seen'" in source
    assert "shared_dispatch_configured_admitted_message_action('router-turn-context'" in source
    assert 'persona_progression.record_user_seen.v1' not in source
    assert 'memory.record_router_turn_context.v1' not in source
    assert 'admitted_message_actions:' in config
    assert 'action: router-instruction-interaction' in config
    assert 'operation: memory.mark_router_instruction_interaction.v1' in config
    assert 'from qq_agent_service.app.qqma_memory_v2.user_recent_context import record_user_recent_context' not in source
    assert 'from plugins.memory.user_recent_context import record_user_recent_context' not in source
    assert 'ROUTER_INSTRUCTION_INTERACTION_OPERATION' in memory_source
    assert 'def mark_router_instruction_interaction(' in memory_source
    operation_body = memory_source.split('def mark_router_instruction_interaction(', 1)[1].split('    @staticmethod', 1)[0]
    assert 'record_user_recent_context(' in operation_body
    assert 'upgrade_only=True' in operation_body
    assert 'append_user_memory(' not in operation_body


def test_router_delegates_forward_incident_persistence_to_memory_plugin() -> None:
    from plugins.memory.plugin import MemoryPlugin

    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    memory_source = (ROOT / 'plugins/memory/plugin.py').read_text(encoding='utf-8')
    raw_manifest = yaml.safe_load((ROOT / 'qq_agent_service/config/plugins.yaml').read_text(encoding='utf-8'))
    manifest = PluginManifest.from_dict(next(item for item in raw_manifest['plugins'] if item['name'] == 'memory'))
    forward_spec = {
        'action': 'expanded-forward-message',
        'operation': 'memory.record_forward_incident.v1',
        'receipt': 'wrote_boolean',
    }
    assert forward_spec in manifest.config['admitted_message_actions']
    plugin = MemoryPlugin()
    plugin.record_forward_incident = lambda _payload: {'recorded': False, 'event_id': ''}
    host = PluginHost([manifest])
    host.plugins = [type('Loaded', (), {
        'manifest': manifest, 'instance': plugin, 'name': manifest.name, 'priority': manifest.priority,
    })()]
    assert host.dispatch_configured_admitted_message_observers('expanded-forward-message', {'message_id': 'm1'}) == 0
    plugin.record_forward_incident = lambda _payload: {'recorded': True, 'event_id': 'test-id'}
    assert host.dispatch_configured_admitted_message_observers('expanded-forward-message', {'message_id': 'm1'}) == 1
    assert 'memory.record_forward_incident.v1' not in source
    assert "dispatch_configured_admitted_message_observers('expanded-forward-message'" in source
    assert 'from qq_agent_service.app.qqma_memory_v2.forward_incident_index import record_forward_incident' not in source
    assert 'from plugins.memory.forward_incident_index import record_forward_incident' not in source
    assert 'FORWARD_INCIDENT_OPERATION' in memory_source
    assert 'def record_forward_incident(payload:' in memory_source


def test_retired_direct_memory_fact_capability_is_absent() -> None:
    retired = (
        'memory.resolve_router_direct_fact.v1',
        'ROUTER_DIRECT_FACT_OPERATION',
        'resolve_router_direct_fact',
        'direct_fact',
        'qqma_direct_response_resolver',
        'qqma_direct_response_resolvers',
        'memory.qqma_direct_response.v1',
    )
    for relative_path in (
        'qq_agent_service/app/router.py',
        'plugins/memory/plugin.py',
        'qq_agent_service/app/plugin_dispatch.py',
        'qqa_core/plugin_host.py',
        'qqa_plugin_sdk/manifest.py',
        'qq_agent_service/config/plugins.yaml',
    ):
        source = (ROOT / relative_path).read_text(encoding='utf-8')
        for retired_symbol in retired:
            assert retired_symbol not in source, (relative_path, retired_symbol)


def test_admitted_message_terminal_handler_is_generic_and_pre_observation() -> None:
    router_source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    plugin_source = (ROOT / 'plugins/all_members_counter/plugin.py').read_text(encoding='utf-8')
    config_source = (ROOT / 'qq_agent_service/config/plugins.yaml').read_text(encoding='utf-8')
    assert 'all_members_counter' not in router_source
    terminal_index = router_source.index('pre_observation_terminal = _dispatch_admitted_message_terminal_handlers(')
    observation_index = router_source.index("_emit_plugin_event('qqa.inbound_activity.v1'", terminal_index)
    assert terminal_index < observation_index
    assert "ADMITTED_MESSAGE_TERMINAL_OPERATION = 'all_members_counter.admitted_message_terminal.v1'" in plugin_source
    assert 'phase: pre_observation' in config_source

    post_context_index = router_source.index('post_context_terminal = _dispatch_admitted_message_terminal_handlers(')
    late_terminal_index = router_source.index("terminal_reply = _resolve_pre_qqma_terminal_command(", post_context_index)
    generic_plugin_index = router_source.index('skill_reply = _route_plugins(', post_context_index)
    assert observation_index < post_context_index < late_terminal_index < generic_plugin_index
    assert 'wotb.priority_handle.v1' not in router_source
    assert 'priority_wotb' not in router_source
    assert 'wotb.admitted_message_terminal.v1' in (ROOT / 'plugins/wotb/plugin.py').read_text(encoding='utf-8')
    assert 'wotb-pre-observation-terminal' in config_source
    assert 'phase: pre_observation' in config_source
    assert '_wotb_chat_gate_' not in router_source


def test_router_has_no_retired_observed_frequency_or_group_memory_seams() -> None:
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    for symbol in (
        'HIGH_FREQUENCY_OBSERVED_WINDOW_SECONDS',
        'HIGH_FREQUENCY_OBSERVED_THRESHOLD',
        '_HIGH_FREQUENCY_OBSERVED_WINDOWS',
        '_observed_high_frequency_key',
        '_record_observed_user_message_for_high_frequency',
        '_reset_observed_high_frequency_state_for_tests',
        '_observed_message_summary_for_high_frequency',
        '_submit_observed_non_at_to_qqma',
        'get_group_recent_context',
        'append_group_memory',
        'group_memory_path',
    ):
        assert symbol not in source
    assert "'event_type': 'non_at_group_router_tick_owned'" in source


def test_qqma_session_control_is_framework_native_and_single_owned() -> None:
    main_source = (ROOT / 'app/main.py').read_text(encoding='utf-8')
    router_source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    native_source = (ROOT / 'qq_agent_service/app/qqma_session_control.py').read_text(encoding='utf-8')
    assert not (ROOT / 'plugins/qqma_session_control/plugin.py').exists()
    assert not (ROOT / 'plugins/qqma_session_control/runtime.py').exists()
    for source in (main_source, router_source):
        assert 'def _qqma_session_control_decision' not in source
        assert 'qqma_session_control.handle_command.v1' not in source
        assert 'handle_qqma_session_control' in source
    assert 'def handle_qqma_session_control' in native_source
    assert 'SLASH_COMMANDS' in native_source
    assert 'rotate_conversation_session' in native_source
    assert '_reset_current_conversation' in native_source
    assert "'namespace': 'native.qqma_session_control'" in native_source
    assert "'plugin': 'qqma_session_control'" not in native_source


def test_router_uses_generic_plugin_prompt_context_enrichment() -> None:
    router_source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    dispatch_source = (ROOT / 'qq_agent_service/app/plugin_dispatch.py').read_text(encoding='utf-8')
    backend_source = (ROOT / 'qq_agent_service/app/openclaw_persistent_backend.py').read_text(encoding='utf-8')
    assert 'collect_qqma_prompt_context(' in router_source
    assert 'collect_qqma_identity_augmentation(' in router_source
    assert 'def _cat_feeding_context_from_economy(' not in router_source
    assert 'def _persona_profile_context_for_qqma(' not in router_source
    assert 'persona_progression.qqma_profile_context.v1' not in router_source
    assert "'cat_feeding_inventory':" not in router_source
    assert 'def collect_qqma_prompt_context(' in dispatch_source
    assert 'def collect_qqma_identity_augmentation(' in dispatch_source
    assert 'def run_qqma_output_postprocessors(' in dispatch_source
    assert 'run_qqma_output_postprocessors(' in router_source
    for retired in (
        'def _project_qqma_possible_scene_metadata(',
        'def _project_qqma_wardrobe_metadata(',
        'def _project_qqma_cat_item_changes(',
        'def _project_qqma_affinity_metadata(',
        'def _persona_generated_media_path(',
        'persona_progression.apply_qqma_possible_scene_metadata.v1',
        'persona_progression.apply_qqma_wardrobe_metadata.v1',
        'persona_progression.apply_qqma_affinity_metadata.v1',
        'persona_progression.generate_qqma_cutscene.v1',
        'economy.qqma_cat_item_changes.v1',
    ):
        assert retired not in router_source, retired
    assert 'def _plugin_worker_context(' in backend_source
    assert 'def _identity_augmentation_profile_context(' in backend_source


def test_plugin_owned_qqma_execution_profiles_replace_backend_task_tables() -> None:
    from qq_agent_service.app.plugin_dispatch import collect_qqma_execution_profile, _valid_qqma_execution_profile
    from qq_agent_service.app.qqma_session_mirror import _turn_delivery_policy
    from plugins.arsenal.plugin import ArsenalRouteService
    from plugins.join_workflows.plugin import _qqma_execution_profile as join_execution_profile

    raw_manifest = yaml.safe_load((ROOT / 'qq_agent_service/config/plugins.yaml').read_text(encoding='utf-8'))
    manifests = {item['name']: PluginManifest.from_dict(item) for item in raw_manifest['plugins']}
    assert manifests['arsenal'].qqma_execution_profile == {'operation': 'arsenal.qqma_execution_profile.v1'}
    assert manifests['join_workflows'].qqma_execution_profile == {'operation': 'join_workflows.qqma_execution_profile.v1'}

    arsenal = ArsenalRouteService()
    recharge = arsenal.qqma_execution_profile({'task_type': 'qqma_recharge_dispatch'})
    assert recharge and recharge['session_lane'] == 'recharge'
    assert recharge['message_mode'] == 'current_user_message'
    assert recharge['force_direct_image'] is True
    assert recharge['delivery_policy'] == {'suppress_final_output': True}
    catalog = arsenal.qqma_execution_profile({'task_type': 'arsenal_catalog_update_dispatch'})
    assert catalog and catalog['session_lane'] == 'arsenal_catalog_update'
    assert catalog['image_source_role'] == 'grid_cell_selection'
    assert catalog['source_facts_mode'] == 'selected_image_facts'
    assert catalog['delivery_policy'] == {
        'suppress_terminal_failure_notice': True,
        'suppress_typing_status': True,
    }
    review_payload = {'group_id': '111840729', 'user_id': '42'}
    join = join_execution_profile({'task_type': 'join_request_review', 'join_request_review_payload': review_payload})
    assert join and join['session_lane'] == 'join_request_review'
    assert join['delivery_policy'] == {'suppress_final_output': True}
    validated_join = _valid_qqma_execution_profile(join)
    assert validated_join and _turn_delivery_policy({'reply_delivery': {'_air_delivery_policy': validated_join['delivery_policy']}})['suppress_final_output'] is True
    assert join['request_context']['join_request_review_payload'] == review_payload

    class Runtime:
        def qqma_execution_profile_contributors(self):
            return [{'plugin': 'example', 'operation': 'example.execution_profile.v1', 'manifest_position': 1}]

        @staticmethod
        def dispatch_named_legacy(_plugin, _content, _context):
            return {'decision': {'outcome': 'available', 'profile': {'session_lane': 'dedicated', 'message_mode': 'current_user_message'}}}

    resolved = collect_qqma_execution_profile({'task_type': 'custom'}, runtime=Runtime())
    assert resolved['owner'] == 'example'
    assert resolved['session_lane'] == 'dedicated'

    backend_source = (ROOT / 'qq_agent_service/app/openclaw_persistent_backend.py').read_text(encoding='utf-8')
    assert 'def _with_resolved_execution_profile(' in backend_source
    assert 'def _conversation_lane_for_payload(' in backend_source
    for retired_backend_branch in (
        "task_type == 'qqma_recharge_dispatch'",
        "task_type == 'arsenal_catalog_update_dispatch'",
        "task_type == 'join_request_review'",
        'qqma_recharge_main_control_system_prompt',
        'arsenal_session_lifecycle.mark_turn_submitted',
    ):
        assert retired_backend_branch not in backend_source


def test_persona_wardrobe_state_is_plugin_owned() -> None:
    legacy_path = ROOT / 'qq_agent_service/app/qqma_memory_v2/alyx_wardrobe.py'
    plugin_path = ROOT / 'plugins/persona_progression/wardrobe.py'
    persona_source = (ROOT / 'plugins/persona_progression/plugin.py').read_text(encoding='utf-8')
    router_source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    mirror_source = (ROOT / 'qq_agent_service/app/qqma_session_mirror.py').read_text(encoding='utf-8')

    assert not legacy_path.exists()
    assert plugin_path.exists()
    assert 'from plugins.persona_progression.wardrobe import apply_wardrobe_update, get_wardrobe_state' in persona_source
    for source in (router_source, mirror_source):
        assert 'alyx_wardrobe' not in source
        assert 'apply_wardrobe_update(' not in source
        assert 'get_wardrobe_state(' not in source


def test_economy_state_is_plugin_owned() -> None:
    legacy_root = ROOT / 'qq_agent_service/app'
    plugin_root = ROOT / 'plugins/economy/state'
    names = ('asset_service.py', 'merit_ledger.py', 'merit_economy.py', 'merit_wallet.py', 'user_warehouse.py')
    for name in names:
        assert not (legacy_root / name).exists()
        assert (plugin_root / name).exists()
    retired_imports = (
        'qq_agent_service.app.asset_service',
        'qq_agent_service.app.merit_ledger',
        'qq_agent_service.app.merit_economy',
        'qq_agent_service.app.merit_wallet',
        'qq_agent_service.app.user_warehouse',
    )
    for source in [*(ROOT / 'plugins').rglob('*.py'), *(ROOT / 'qq_agent_service/app').rglob('*.py')]:
        text = source.read_text(encoding='utf-8')
        assert not any(retired in text for retired in retired_imports), source


if __name__ == '__main__':
    test_target_load_then_full_load_is_once_and_priority_ordered()
    test_main_uses_only_manifest_declared_admitted_ingress_routing()
    test_main_has_no_retired_unowned_helpers()
    test_air_turn_runtime_is_the_only_router_to_delivery_orchestrator()
    test_weekly_public_asset_delivery_has_no_legacy_authorization_path()
    test_router_has_no_unreferenced_legacy_helpers()
    test_startup_wake_notice_uses_only_the_framework_bridge()
    test_all_members_counter_uses_only_the_framework_bridge()
    test_zombie_uses_only_the_framework_bridge()
    test_farm_crop_reminder_sender_is_framework_bridge_owned()
    test_title_owner_notice_sender_is_framework_bridge_owned()
    test_pocket_palou_outbound_senders_are_framework_bridge_owned()
    test_deer_calendar_segments_are_framework_bridge_owned()
    test_team_match_segments_are_framework_bridge_owned()
    test_alyx_daily_welfare_group_reply_is_framework_bridge_owned()
    test_equal_priority_target_load_converges_to_manifest_order()
    test_declared_dependency_loads_before_consumer_regardless_of_manifest_order()
    test_invalid_dependency_graph_fails_closed()
    test_event_broadcast_is_priority_ordered_enabled_only_and_failure_isolated()
    test_event_broadcast_uses_manifest_order_after_lazy_equal_priority_load()
    test_domain_plugins_own_their_qqma_event_effects_and_audits()
    test_router_only_emits_generic_events_for_plugin_owned_effects()
    test_prompt_fragment_operations_are_plugin_owned()
    test_meme_learning_management_operation_is_plugin_owned_and_fails_closed()
    test_wotb_soft_route_operations_are_plugin_owned()
    test_team_match_due_task_processing_is_plugin_owned_and_nonblocking()
    test_wotb_security_operations_fail_closed_and_reject_truthy_malformed_values()
    test_help_command_classification_is_plugin_owned_and_fails_closed()
    test_help_terminal_reply_uses_manifest_declared_pre_qqma_hook()
    test_team_match_keyword_classification_is_plugin_owned_and_fails_closed()
    test_pdf_plugin_is_fully_retired_from_live_runtime()
    test_plugin_owned_private_entry_uses_generic_terminal_and_delivery_contract()
    test_arsenal_record_catalog_product_is_plugin_owned_and_fails_closed()
    test_non_at_group_ingress_is_tick_owned_and_cannot_immediately_submit_to_qqma()
    test_arsenal_catalog_action_is_plugin_owned_and_fails_closed()
    test_arsenal_qqma_recharge_action_is_plugin_owned_and_fails_closed()
    test_arsenal_telegram_recharge_update_is_plugin_owned_and_fails_closed()
    test_moderation_group_recall_policy_is_plugin_owned()
    test_moderation_group_session_refusal_is_a_configured_router_capability()
    test_moderation_group_recall_transport_is_framework_bridge_owned()
    test_moderation_user_poke_reply_is_plugin_owned()
    test_group_memory_capture_is_a_manifest_declared_admitted_action()
    test_admin_config_does_not_project_weekly_plugin_scope()
    test_arsenal_catalog_start_is_plugin_owned_and_preserves_legacy_contract()
    test_arsenal_catalog_resume_is_plugin_owned_and_preserves_legacy_contract()
    test_arsenal_launch_notice_gate_is_plugin_owned_and_falls_through_safely()
    test_join_workflows_group_add_request_is_plugin_owned_and_preserves_webhook_contract()
    test_join_workflows_state_protocol_is_plugin_owned_and_fail_closed()
    test_join_workflows_group_increase_is_plugin_owned_and_preserves_notice_contract()
    test_non_at_business_handle_is_plugin_owned_and_keeps_unhandled_fallback_open()
    test_non_at_ingress_orchestration_is_plugin_owned_without_wotb_gate_duplication()
    test_media_generation_operations_are_plugin_owned_and_fail_closed()
    test_media_internal_endpoints_fail_closed_for_non_success_decisions()
    test_group_card_audit_operations_are_plugin_owned()
    test_title_product_catalog_is_plugin_owned_and_fails_closed()
    test_pocket_palou_operations_are_plugin_owned_and_purchase_fails_closed()
    test_proactive_memory_build_enqueue_uses_canonical_plugin_dispatch()
    test_pocket_palou_purchase_requires_complete_receipt_before_inventory_grant()
    test_active_ingress_has_no_direct_route_runtime_owner()
    test_auxiliary_plugin_services_expose_only_typed_framework_contracts()
    test_arsenal_domain_operations_are_plugin_owned()
    test_arsenal_giftcard_market_leaf_is_plugin_owned()
    test_arsenal_catalog_service_preserves_runner_result_contracts()
    test_proactive_model_final_memory_build_is_plugin_owned()
    test_main_has_no_retired_newcomer_followup_wrapper()
    test_join_workflows_friend_approval_is_strictly_plugin_owned()
    test_retired_proactive_inbound_activity_operation_is_absent_from_runtime_sources()
    test_arsenal_lifecycle_health_status_is_plugin_owned_and_preserves_health_contract()
    test_join_workflows_owns_newcomer_followup_operations()
    test_join_workflows_welcome_and_followup_use_only_framework_bridge()
    test_join_workflows_card_rename_uses_only_framework_bridge()
    test_join_workflows_system_request_poll_uses_only_framework_bridge()
    test_join_workflows_entry_uses_only_framework_bridge()
    test_join_workflows_review_uses_only_framework_bridge()
    test_plugin_runtimes_have_no_dead_snowluma_config_path_declarations()
    test_plugin_manifest_declares_equivalent_scopes_and_stable_priority_ties()
    test_session_mirror_uses_typed_moderation_event_results()
    test_router_delegates_arsenal_instruction_memory_to_configured_memory_plugin()
    test_router_delegates_forward_incident_persistence_to_memory_plugin()
    test_retired_direct_memory_fact_capability_is_absent()
    test_admitted_message_terminal_handler_is_generic_and_pre_observation()
    test_router_has_no_retired_observed_frequency_or_group_memory_seams()
    test_qqma_session_control_is_framework_native_and_single_owned()
    test_router_uses_generic_plugin_prompt_context_enrichment()
    test_plugin_owned_qqma_execution_profiles_replace_backend_task_tables()
    test_persona_wardrobe_state_is_plugin_owned()
    test_economy_state_is_plugin_owned()
    print('OK: Stage 9.14b PluginRuntime closure passed')
