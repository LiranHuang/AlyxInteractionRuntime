#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qqa_core import PluginHost, load_plugin_manifests
from qqa_core.plugin_host import ConfiguredPluginLifecycleError, LoadedPlugin
from qqa_plugin_sdk import PluginManifest, PluginResult, PluginServices


def _spec(*, checkpoint: str = 'startup.pre_mirror', order: int = 10, operation: str = 'test.lifecycle_start.v1', dispatch: str = 'sync', policy: str = 'audit', result_mapping: bool = False) -> dict:
    success = {'keys': ['outcome'], 'outcomes': ['started'], 'value_types': {}}
    if result_mapping:
        success = {'keys': ['outcome', 'result'], 'outcomes': ['started'], 'value_types': {'result': 'mapping'}}
    return {
        'checkpoint': checkpoint,
        'order': order,
        'operation': operation,
        'dispatch': dispatch,
        'success': success,
        'failure': {'keys': ['outcome', 'error'], 'outcome': 'failed', 'value_types': {'error': 'nonempty_string'}},
        'on_missing': policy,
        'on_invalid': policy,
        'on_failed': policy,
        'on_dispatch_error': policy,
    }


def _manifest(name: str, module: str, spec: dict, *, depends_on: list[str] | None = None, enabled: bool = True) -> PluginManifest:
    return PluginManifest(name=name, module=module, enabled=enabled, depends_on=depends_on or [], config={'lifecycle': {'startup': spec}})


def _install_plugin(module_name: str, instance: object) -> None:
    module = types.ModuleType(module_name)
    module.create_plugin = lambda _config, _services: instance
    sys.modules[module_name] = module


class SyncDecisionPlugin:
    def __init__(self, name: str, decision: dict, calls: list[str]) -> None:
        self.name = name
        self.decision = decision
        self.calls = calls

    def on_message(self, _context):
        self.calls.append(self.name)
        return PluginResult.reply_('', plugin=self.name, payload={'decision': self.decision})


class AsyncDecisionPlugin(SyncDecisionPlugin):
    async def on_async_operation(self, _context):
        self.calls.append(self.name)
        return PluginResult.reply_('', plugin=self.name, payload={'decision': self.decision})


class NonAwaitableAsyncPlugin(SyncDecisionPlugin):
    def on_async_operation(self, _context):
        self.calls.append(self.name)
        return PluginResult.reply_('', plugin=self.name, payload={'decision': self.decision})


class CancelledAsyncPlugin:
    name = 'cancelled'

    async def on_async_operation(self, _context):
        raise asyncio.CancelledError()


def test_configured_lifecycle_orders_target_plugins_without_eager_loading() -> None:
    calls: list[str] = []
    _install_plugin('test_lifecycle_first', SyncDecisionPlugin('first', {'outcome': 'started'}, calls))
    _install_plugin('test_lifecycle_second', SyncDecisionPlugin('second', {'outcome': 'started'}, calls))
    events: list[tuple[str, dict]] = []
    host = PluginHost([
        _manifest('first', 'test_lifecycle_first', _spec(order=10)),
        _manifest('second', 'test_lifecycle_second', _spec(order=10)),
        PluginManifest(name='unrelated', module='does.not.exist', config={}),
        _manifest('disabled', 'does.not.exist', _spec(order=1), enabled=False),
    ], services=PluginServices(logger=lambda event, payload: events.append((event, payload))))
    receipts = asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.pre_mirror'))
    assert calls == ['first', 'second']
    assert [receipt.plugin for receipt in receipts] == ['first', 'second']
    assert all(receipt.classification == 'success' for receipt in receipts)
    assert all(loaded.name != 'unrelated' for loaded in host.plugins)
    assert not any(event == 'plugin_lifecycle_nonfatal' for event, _payload in events)


def test_configured_lifecycle_validates_types_and_policy_classes() -> None:
    calls: list[str] = []
    _install_plugin('test_lifecycle_invalid', SyncDecisionPlugin('invalid', {'outcome': 'started', 'result': 'not-a-mapping'}, calls))
    events: list[tuple[str, dict]] = []
    host = PluginHost([
        _manifest('invalid', 'test_lifecycle_invalid', _spec(result_mapping=True, policy='audit')),
        _manifest('missing', 'does.not.exist', _spec(order=20, policy='audit')),
    ], services=PluginServices(logger=lambda event, payload: events.append((event, payload))))
    receipts = asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.pre_mirror'))
    assert [receipt.classification for receipt in receipts] == ['invalid', 'dispatch_error']
    assert [payload['classification'] for event, payload in events if event == 'plugin_lifecycle_nonfatal'] == ['invalid', 'dispatch_error']

    _install_plugin('test_lifecycle_failed', SyncDecisionPlugin('failed', {'outcome': 'failed', 'error': 'known failure'}, calls))
    fatal = PluginHost([_manifest('failed', 'test_lifecycle_failed', _spec(policy='fatal'))])
    try:
        asyncio.run(fatal.dispatch_configured_lifecycle('startup', 'startup.pre_mirror'))
    except ConfiguredPluginLifecycleError as exc:
        assert 'typed_failure' not in str(exc)
        assert 'failed' in str(exc)
    else:
        raise AssertionError('typed failure must honor fatal policy')


def test_configured_lifecycle_async_and_cancellation_contracts() -> None:
    calls: list[str] = []
    _install_plugin('test_lifecycle_async', AsyncDecisionPlugin('async', {'outcome': 'started'}, calls))
    host = PluginHost([_manifest('async', 'test_lifecycle_async', _spec(dispatch='async'))])
    assert asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.pre_mirror'))[0].classification == 'success'
    assert calls == ['async']

    _install_plugin('test_lifecycle_nonawaitable', NonAwaitableAsyncPlugin('nonawaitable', {'outcome': 'started'}, calls))
    host = PluginHost([_manifest('nonawaitable', 'test_lifecycle_nonawaitable', _spec(dispatch='async', policy='audit'))])
    assert asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.pre_mirror'))[0].classification == 'missing'

    _install_plugin('test_lifecycle_cancelled', CancelledAsyncPlugin())
    host = PluginHost([_manifest('cancelled', 'test_lifecycle_cancelled', _spec(dispatch='async'))])
    try:
        asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.pre_mirror'))
    except asyncio.CancelledError:
        pass
    else:
        raise AssertionError('CancelledError must propagate unchanged')


def test_configured_lifecycle_rejects_invalid_specs_and_late_dependencies() -> None:
    invalid = _spec()
    invalid['order'] = True
    host = PluginHost([_manifest('invalid', 'does.not.exist', invalid)])
    try:
        asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.pre_mirror'))
    except ValueError as exc:
        assert 'order' in str(exc)
    else:
        raise AssertionError('boolean lifecycle order must be rejected')

    provider = _spec(order=20)
    consumer = _spec(order=10)
    host = PluginHost([
        _manifest('consumer', 'does.not.exist', consumer, depends_on=['provider']),
        _manifest('provider', 'does.not.exist', provider),
    ])
    try:
        asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.pre_mirror'))
    except ValueError as exc:
        assert 'dependency' in str(exc)
    else:
        raise AssertionError('late lifecycle dependency must be rejected')


def test_real_manifest_and_main_lifecycle_boundary() -> None:
    manifests = {manifest.name: manifest for manifest in load_plugin_manifests(ROOT / 'qq_agent_service' / 'config' / 'plugins.yaml')}
    assert manifests['arsenal'].config['lifecycle']['startup']['dispatch'] == 'async'
    assert manifests['arsenal'].config['health_projection'] == {
        'operation': 'arsenal.lifecycle_status.v1',
        'payload': {'ensure': True},
        'result_keys': {
            'arsenal_session_lifecycle': {'unavailable': {'alive': False, 'reason': 'arsenal_plugin_unavailable'}},
            'qqma_recharge_session_lifecycle': {'unavailable': {'alive': False, 'reason': 'arsenal_plugin_unavailable'}},
        },
        'on_failed': 'raise',
    }
    assert manifests['weekly_legion_report'].config['lifecycle']['startup']['success']['value_types']['result'] == 'mapping'
    assert manifests['proactive'].config['lifecycle']['shutdown']['checkpoint'] == 'shutdown.post_mirror_stop'
    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    lifecycle = source[source.index("async def _startup_weekly_auto_finalize()"):source.index('WEEKLY_REPORTS_DIR =')]
    assert lifecycle.index("'startup.pre_mirror'") < lifecycle.index('start_qqma_mirror_listener(') < lifecycle.index("'startup.post_mirror'")
    assert lifecycle.index("'startup.post_mirror'") < lifecycle.index('start_private_history_reconciler(') < lifecycle.index("'startup.post_history'")
    assert lifecycle.index("'shutdown.pre_history_stop'") < lifecycle.index('stop_private_history_reconciler()') < lifecycle.index("'shutdown.pre_mirror_stop'") < lifecycle.index('stop_qqma_mirror_listener()') < lifecycle.index("'shutdown.post_mirror_stop'")
    for forbidden in ('arsenal.lifecycle_', 'weekly_legion_report.lifecycle_', 'proactive.lifecycle_', 'join_workflows.system_request_poll_', 'wotb.news_watcher_', 'alyx_daily_welfare.startup_', 'startup_wake_notice.lifecycle_'):
        assert forbidden not in lifecycle
    assert 'collect_configured_health_projections()' in source
    assert '_arsenal_lifecycle_status_for_health' not in source
    assert 'arsenal.lifecycle_status.v1' not in source


def test_real_configured_sync_and_async_operations() -> None:
    from plugins.arsenal.plugin import ArsenalPlugin
    from plugins.weekly_legion_report.plugin import WeeklyLegionReportPlugin

    manifests = {manifest.name: manifest for manifest in load_plugin_manifests(ROOT / 'qq_agent_service' / 'config' / 'plugins.yaml')}
    calls: list[str] = []
    arsenal = ArsenalPlugin(config=manifests['arsenal'].config)
    weekly = WeeklyLegionReportPlugin(config=manifests['weekly_legion_report'].config)

    async def start_arsenal():
        calls.append('arsenal')
        return {'alive': True}

    arsenal.service.start_background_workflows = start_arsenal
    weekly.start_background_workflows = lambda: calls.append('weekly') or {'started': True}
    host = PluginHost([manifests['arsenal'], manifests['weekly_legion_report']])
    host.plugins = [
        LoadedPlugin(manifests['arsenal'], arsenal),
        LoadedPlugin(manifests['weekly_legion_report'], weekly),
    ]
    receipts = asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.pre_mirror'))
    assert [receipt.plugin for receipt in receipts] == ['arsenal', 'weekly_legion_report']
    assert all(receipt.classification == 'success' for receipt in receipts)
    assert calls == ['arsenal', 'weekly']


def test_real_configured_wotb_watcher_receipt() -> None:
    from plugins.wotb import plugin as wotb_plugin

    manifests = {manifest.name: manifest for manifest in load_plugin_manifests(ROOT / 'qq_agent_service' / 'config' / 'plugins.yaml')}
    plugin = wotb_plugin.WotbPlugin(config=manifests['wotb'].config)
    original_config = wotb_plugin.get_feature_config
    calls: list[dict] = []
    try:
        wotb_plugin.get_feature_config = lambda feature: {'enabled': False, 'feature': feature}
        plugin.service.start_news_watcher = lambda config: calls.append(dict(config)) or {'started': False, 'reason': 'disabled'}
        host = PluginHost([manifests['wotb']])
        host.plugins = [LoadedPlugin(manifests['wotb'], plugin)]
        receipts = asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.post_history'))
    finally:
        wotb_plugin.get_feature_config = original_config
    assert len(receipts) == 1 and receipts[0].classification == 'success'
    assert receipts[0].decision == {'outcome': 'started', 'result': {'started': False, 'reason': 'disabled'}}
    assert calls == [{'enabled': False, 'feature': 'wotb_news'}]


if __name__ == '__main__':
    test_configured_lifecycle_orders_target_plugins_without_eager_loading()
    test_configured_lifecycle_validates_types_and_policy_classes()
    test_configured_lifecycle_async_and_cancellation_contracts()
    test_configured_lifecycle_rejects_invalid_specs_and_late_dependencies()
    test_real_manifest_and_main_lifecycle_boundary()
    test_real_configured_sync_and_async_operations()
    test_real_configured_wotb_watcher_receipt()
    print('OK: configured plugin lifecycle verified')
