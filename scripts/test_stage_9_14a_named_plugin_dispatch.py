#!/usr/bin/env python3
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alyx_plugin_runtime import PluginHost, PluginRuntime
from alyx_plugin_runtime.plugin_host import LoadedPlugin
from alyx_plugin_sdk import PluginContext, PluginManifest, PluginResult, PluginServices


def _loaded(name: str, instance: object) -> LoadedPlugin:
    return LoadedPlugin(PluginManifest(name=name, module='test.plugin'), instance)


class ReplyPlugin:
    name = 'counter'

    def on_message(self, context: PluginContext) -> PluginResult:
        return PluginResult.reply_('counted', plugin=self.name, payload={'handled': True, 'reply': 'counted'})


class PassPlugin:
    name = 'counter'

    def on_message(self, context: PluginContext) -> PluginResult:
        return PluginResult.pass_(plugin=self.name)


class BrokenPlugin:
    name = 'counter'

    def on_message(self, context: PluginContext) -> PluginResult:
        raise RuntimeError('expected failure')


def test_named_dispatch_handles_only_the_target() -> None:
    events: list[tuple[str, dict]] = []
    host = PluginHost(manifests=[], services=PluginServices(logger=lambda event, payload: events.append((event, payload))))
    host.plugins = [_loaded('counter', ReplyPlugin())]
    result = host.dispatch_named_message('counter', PluginContext(content='x', message_id='m1'))
    assert result.reply == 'counted'
    assert result.plugin == 'counter'
    assert any(event == 'plugin_dispatch_handled' and payload['plugin'] == 'counter' for event, payload in events)

    runtime = PluginRuntime()
    runtime._host = host
    assert runtime.dispatch_named_legacy('counter', 'x', {'message_id': 'm2'}) == {'handled': True, 'reply': 'counted', 'plugin': 'counter'}


def test_named_dispatch_passes_without_a_runtime_fallback() -> None:
    host = PluginHost(manifests=[])
    host.plugins = [_loaded('counter', PassPlugin())]
    result = host.dispatch_named_message('counter', PluginContext(content='x'))
    assert result.type.value == 'PASS'
    assert result.reason == 'named_plugin_not_handled'

    missing = host.dispatch_named_message('missing', PluginContext(content='x'))
    assert missing.type.value == 'PASS'
    assert missing.reason == 'named_plugin_not_handled'


def test_disabled_named_plugin_passes_without_importing_it() -> None:
    host = PluginHost(manifests=[PluginManifest(name='disabled', module='does.not.exist', enabled=False)])
    result = host.dispatch_named_message('disabled', PluginContext(content='x'))
    assert result.type.value == 'PASS'
    assert host.plugins == []


def test_named_dispatch_errors_follow_normal_audit_policy() -> None:
    events: list[tuple[str, dict]] = []
    host = PluginHost(manifests=[], services=PluginServices(logger=lambda event, payload: events.append((event, payload))))
    host.plugins = [_loaded('counter', BrokenPlugin())]
    result = host.dispatch_named_message('counter', PluginContext(content='x'))
    assert result.type.value == 'PASS'
    assert any(event == 'plugin_dispatch_error' and payload['plugin'] == 'counter' for event, payload in events)
    assert any(event == 'plugin_dispatch_passed' for event, _ in events)


def test_router_has_no_direct_all_members_counter_runtime_dependency() -> None:
    router = ROOT / 'alyx_interaction_runtime/app/router.py'
    tree = ast.parse(router.read_text(encoding='utf-8'))
    imports = [
        alias.name if isinstance(node, ast.Import) else str(node.module or '')
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in (node.names if isinstance(node, ast.Import) else [node])
    ]
    assert not any(name == 'plugins.all_members_counter' or name.startswith('plugins.all_members_counter.') for name in imports)
    source = router.read_text(encoding='utf-8')
    assert 'all_members_counter.try_handle' not in source
    assert 'all_members_counter' not in source
    assert 'dispatch_configured_admitted_message_terminal_handlers' in source
    assert "_route_named_plugin('wotb'" not in source
    assert 'wotb.command_classification.v1' not in source
    assert 'wotb_hard_route_' not in source


if __name__ == '__main__':
    test_named_dispatch_handles_only_the_target()
    test_named_dispatch_passes_without_a_runtime_fallback()
    test_disabled_named_plugin_passes_without_importing_it()
    test_named_dispatch_errors_follow_normal_audit_policy()
    test_router_has_no_direct_all_members_counter_runtime_dependency()
    print('OK: Stage 9.14a named plugin dispatch passed')
