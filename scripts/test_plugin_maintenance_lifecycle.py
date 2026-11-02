#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TEST_RUNTIME = tempfile.TemporaryDirectory(prefix='alyx-plugin-maintenance-test-')
_RUNTIME_ROOT = Path(_TEST_RUNTIME.name) / 'runtime'
_RUNTIME_ROOT.mkdir()
for _name, _content in {
    'alyx-runtime.runtime-config.yaml': 'safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n',
    'alyx-runtime.bridge.yaml': 'trigger: {self_id: ""}\n',
    'snowluma.yaml': 'snowluma: {}\n',
    'plugins.yaml': 'plugins: []\n',
}.items():
    (_RUNTIME_ROOT / _name).write_text(_content, encoding='utf-8')
_OPENCLAW_CONFIG = Path(_TEST_RUNTIME.name) / 'openclaw.json'
_OPENCLAW_BIN = Path(_TEST_RUNTIME.name) / 'openclaw'
_OPENCLAW_CONFIG.write_text('{}\n', encoding='utf-8')
_OPENCLAW_BIN.write_text('', encoding='utf-8')
for _key, _value in {
    'ALYX_RUNTIME_ROOT': str(_RUNTIME_ROOT),
    'OPENCLAW_CONFIG_PATH': str(_OPENCLAW_CONFIG),
    'OPENCLAW_BIN': str(_OPENCLAW_BIN),
}.items():
    os.environ.setdefault(_key, _value)

from plugins.economy.plugin import (
    ECONOMY_MAINTENANCE_START_OPERATION,
    ECONOMY_MAINTENANCE_STOP_OPERATION,
    EconomyPlugin,
)
from plugins.farm.plugin import (
    FARM_MAINTENANCE_START_OPERATION,
    FARM_MAINTENANCE_STOP_OPERATION,
    FarmPlugin,
)
from plugins.pocket_palou.plugin import (
    POCKET_PALOU_MAINTENANCE_START_OPERATION,
    POCKET_PALOU_MAINTENANCE_STOP_OPERATION,
    PocketPalouPlugin,
)
from alyx_plugin_runtime import PluginHost, load_plugin_manifests
from alyx_plugin_runtime.plugin_host import LoadedPlugin
from alyx_plugin_sdk import PluginContext


def _operation(name: str) -> PluginContext:
    return PluginContext.from_legacy('', {'_alyx_internal_operation': name})


def _exercise(plugin, start_operation: str, stop_operation: str, callback_name: str) -> None:
    called = threading.Event()
    setattr(plugin, callback_name, lambda **_kwargs: called.set() or {'ok': True})
    started = plugin.on_message(_operation(start_operation)).payload['decision']
    assert started['outcome'] == 'started' and started['result']['alive'] is True
    assert called.wait(2.0), f'{plugin.name} maintenance callback did not run'
    stopped = plugin.on_message(_operation(stop_operation)).payload['decision']
    assert stopped['outcome'] == 'stopped' and stopped['result']['alive'] is False


def test_business_plugins_own_their_periodic_maintenance() -> None:
    _exercise(
        EconomyPlugin(config={'maintenance': {'weekly_tax_poll_seconds': 1}}),
        ECONOMY_MAINTENANCE_START_OPERATION,
        ECONOMY_MAINTENANCE_STOP_OPERATION,
        'run_weekly_user_asset_tax',
    )
    _exercise(
        FarmPlugin(config={'maintenance': {'crop_reminder_interval_seconds': 1}}),
        FARM_MAINTENANCE_START_OPERATION,
        FARM_MAINTENANCE_STOP_OPERATION,
        'process_crop_completion',
    )
    _exercise(
        PocketPalouPlugin(config={'maintenance': {'work_interval_seconds': 1}}),
        POCKET_PALOU_MAINTENANCE_START_OPERATION,
        POCKET_PALOU_MAINTENANCE_STOP_OPERATION,
        'process_work_completion',
    )


def test_manifests_declare_plugin_owned_lifecycles() -> None:
    manifests = {
        item.name: item
        for item in load_plugin_manifests(ROOT / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml')
    }
    expected = {
        'economy': (ECONOMY_MAINTENANCE_START_OPERATION, ECONOMY_MAINTENANCE_STOP_OPERATION),
        'farm': (FARM_MAINTENANCE_START_OPERATION, FARM_MAINTENANCE_STOP_OPERATION),
        'pocket_palou': (POCKET_PALOU_MAINTENANCE_START_OPERATION, POCKET_PALOU_MAINTENANCE_STOP_OPERATION),
    }
    for name, operations in expected.items():
        lifecycle = manifests[name].config['lifecycle']
        assert lifecycle['startup']['operation'] == operations[0]
        assert lifecycle['shutdown']['operation'] == operations[1]
        assert lifecycle['startup']['checkpoint'] == 'startup.plugins'


def test_air_plugin_runtime_dispatches_business_lifecycles() -> None:
    manifests = {
        item.name: item
        for item in load_plugin_manifests(ROOT / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml')
        if item.name in {'economy', 'farm', 'pocket_palou'}
    }
    plugins = {
        'economy': EconomyPlugin(config=manifests['economy'].config),
        'farm': FarmPlugin(config=manifests['farm'].config),
        'pocket_palou': PocketPalouPlugin(config=manifests['pocket_palou'].config),
    }
    called = {name: threading.Event() for name in plugins}
    plugins['economy'].run_weekly_user_asset_tax = lambda: called['economy'].set() or {'ok': True}
    plugins['farm'].process_crop_completion = lambda **_kwargs: called['farm'].set() or {'ok': True}
    plugins['pocket_palou'].process_work_completion = lambda: called['pocket_palou'].set() or {'ok': True}
    host = PluginHost(list(manifests.values()))
    host.plugins = [LoadedPlugin(manifests[name], plugins[name]) for name in manifests]
    started = asyncio.run(host.dispatch_configured_lifecycle('startup', 'startup.plugins'))
    assert [receipt.plugin for receipt in started] == ['economy', 'pocket_palou', 'farm']
    assert all(receipt.classification == 'success' for receipt in started)
    assert all(event.wait(2.0) for event in called.values())
    stopped = asyncio.run(host.dispatch_configured_lifecycle('shutdown', 'shutdown.plugins'))
    assert [receipt.plugin for receipt in stopped] == ['economy', 'pocket_palou', 'farm']
    assert all(receipt.classification == 'success' for receipt in stopped)


def test_interaction_trigger_has_no_migrated_business_maintenance() -> None:
    plugin_source = (ROOT / 'plugins' / 'interaction_trigger' / 'plugin.py').read_text(encoding='utf-8')
    runtime_source = (ROOT / 'plugins' / 'interaction_trigger' / 'runtime.py').read_text(encoding='utf-8')
    forbidden = (
        "optional_service('economy')",
        "optional_service('farm')",
        "optional_service('pocket_palou')",
        '_economy_service',
        '_farm_service',
        '_pocket_palou_service',
        '_process_farm_crop_reminders',
        '_process_pocket_palou_work',
        '_process_pocket_palou_legendary',
        'economy.weekly_user_asset_tax.v1',
    )
    combined = plugin_source + runtime_source
    assert all(token not in combined for token in forbidden)


if __name__ == '__main__':
    test_business_plugins_own_their_periodic_maintenance()
    test_manifests_declare_plugin_owned_lifecycles()
    test_air_plugin_runtime_dispatches_business_lifecycles()
    test_interaction_trigger_has_no_migrated_business_maintenance()
    print('plugin maintenance lifecycle tests passed')
