#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alyx_plugin_runtime import PluginHost, load_plugin_manifests
from alyx_plugin_runtime.plugin_host import ConfiguredPluginLifecycleError, LoadedPlugin
from alyx_plugin_sdk import PluginManifest, PluginResult, PluginServices


def _spec(*, checkpoint: str = 'startup.plugins', order: int = 10, operation: str = 'test.lifecycle_start.v1', dispatch: str = 'sync', policy: str = 'audit', result_mapping: bool = False) -> dict:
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
    receipts = asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.plugins'))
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
    receipts = asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.plugins'))
    assert [receipt.classification for receipt in receipts] == ['invalid', 'dispatch_error']
    assert [payload['classification'] for event, payload in events if event == 'plugin_lifecycle_nonfatal'] == ['invalid', 'dispatch_error']

    _install_plugin('test_lifecycle_failed', SyncDecisionPlugin('failed', {'outcome': 'failed', 'error': 'known failure'}, calls))
    fatal = PluginHost([_manifest('failed', 'test_lifecycle_failed', _spec(policy='fatal'))])
    try:
        asyncio.run(fatal.dispatch_configured_lifecycle('startup', 'startup.plugins'))
    except ConfiguredPluginLifecycleError as exc:
        assert 'typed_failure' not in str(exc)
        assert 'failed' in str(exc)
    else:
        raise AssertionError('typed failure must honor fatal policy')


def test_configured_lifecycle_async_and_cancellation_contracts() -> None:
    calls: list[str] = []
    _install_plugin('test_lifecycle_async', AsyncDecisionPlugin('async', {'outcome': 'started'}, calls))
    host = PluginHost([_manifest('async', 'test_lifecycle_async', _spec(dispatch='async'))])
    assert asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.plugins'))[0].classification == 'success'
    assert calls == ['async']

    _install_plugin('test_lifecycle_nonawaitable', NonAwaitableAsyncPlugin('nonawaitable', {'outcome': 'started'}, calls))
    host = PluginHost([_manifest('nonawaitable', 'test_lifecycle_nonawaitable', _spec(dispatch='async', policy='audit'))])
    assert asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.plugins'))[0].classification == 'missing'

    _install_plugin('test_lifecycle_cancelled', CancelledAsyncPlugin())
    host = PluginHost([_manifest('cancelled', 'test_lifecycle_cancelled', _spec(dispatch='async'))])
    try:
        asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.plugins'))
    except asyncio.CancelledError:
        pass
    else:
        raise AssertionError('CancelledError must propagate unchanged')


def test_configured_lifecycle_rejects_invalid_specs_and_late_dependencies() -> None:
    invalid = _spec()
    invalid['order'] = True
    host = PluginHost([_manifest('invalid', 'does.not.exist', invalid)])
    try:
        asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.plugins'))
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
        asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.plugins'))
    except ValueError as exc:
        assert 'dependency' in str(exc)
    else:
        raise AssertionError('late lifecycle dependency must be rejected')




def test_real_configured_sync_and_async_operations() -> None:
    from plugins.arsenal.plugin import ArsenalPlugin
    from plugins.weekly_legion_report.plugin import WeeklyLegionReportPlugin

    manifests = {manifest.name: manifest for manifest in load_plugin_manifests(ROOT / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml')}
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
    receipts = asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.plugins'))
    assert [receipt.plugin for receipt in receipts] == ['arsenal', 'weekly_legion_report']
    assert all(receipt.classification == 'success' for receipt in receipts)
    assert calls == ['arsenal', 'weekly']


def test_real_configured_wotb_watcher_receipt() -> None:
    from plugins.wotb import plugin as wotb_plugin

    manifests = {manifest.name: manifest for manifest in load_plugin_manifests(ROOT / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml')}
    bridge = type('Bridge', (), {'feature_config': staticmethod(lambda feature: {'enabled': False, 'feature': feature})})()
    plugin = wotb_plugin.WotbPlugin(config=manifests['wotb'].config, services=PluginServices(framework=bridge))
    calls: list[dict] = []
    try:
        plugin.service.start_news_watcher = lambda config: calls.append(dict(config)) or {'started': False, 'reason': 'disabled'}
        host = PluginHost([manifests['wotb']])
        host.plugins = [LoadedPlugin(manifests['wotb'], plugin)]
        receipts = asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.plugins'))
    finally:
        pass
    assert len(receipts) == 1 and receipts[0].classification == 'success'
    assert receipts[0].decision == {'outcome': 'started', 'result': {'started': False, 'reason': 'disabled'}}
    assert calls == [{'enabled': False, 'feature': 'wotb_news'}]
