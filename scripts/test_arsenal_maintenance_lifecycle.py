#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TEST_RUNTIME = tempfile.TemporaryDirectory(prefix='alyx-arsenal-maintenance-test-')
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

from plugins.arsenal import maintenance
from plugins.arsenal.plugin import ArsenalRouteService
from alyx_plugin_sdk import PluginServices


def test_run_once_marks_catalog_scheduler_retired_and_runs_watchdog(tmp_path: Path) -> None:
    state_path = tmp_path / 'maintenance.json'
    watchdog_calls: list[float] = []
    now = 1785136200.0
    with patch.object(maintenance, 'STATE_PATH', state_path), \
         patch.object(maintenance, '_WATCHDOG_RUN_ONCE', lambda *, now: watchdog_calls.append(now) or {'ok': True}):
        result = maintenance.run_once(now=now)
    saved = json.loads(state_path.read_text(encoding='utf-8'))
    assert watchdog_calls == [now]
    assert result['recharge_watchdog']['ok'] is True
    assert saved['catalog_update'] == {
        'owner': 'windows_task_scheduler',
        'status': 'retired_from_air_maintenance',
    }
    assert not hasattr(maintenance, '_process_catalog_update')


def test_route_service_lifecycle_owns_maintenance_task() -> None:
    events: list[str] = []
    service = ArsenalRouteService(
        PluginServices(logger=lambda event, _payload: events.append(event)),
        {'poll_seconds': 1},
    )

    async def exercise() -> None:
        async def no_expiry() -> None:
            return None

        service._run_expiry_sweep = no_expiry
        with patch('plugins.arsenal.plugin.arsenal_maintenance.run_once', lambda **_kwargs: {'ok': True}), \
             patch('plugins.arsenal.plugin.arsenal_session_lifecycle.start_coordinator'), \
             patch('plugins.arsenal.plugin.arsenal_session_lifecycle.stop_coordinator'), \
             patch('plugins.arsenal.plugin.qqma_recharge_session_lifecycle.start_coordinator'), \
             patch('plugins.arsenal.plugin.qqma_recharge_session_lifecycle.stop_coordinator'), \
             patch('plugins.arsenal.plugin.start_arsenal_launch_notice_timer'), \
             patch('plugins.arsenal.plugin.stop_arsenal_launch_notice_timer'):
            status = await service.start_background_workflows()
            assert status['arsenal_maintenance']['alive'] is True
            await service.stop_background_workflows()
            assert service.lifecycle_status()['arsenal_maintenance']['alive'] is False

    asyncio.run(exercise())
    assert 'arsenal_maintenance_started' in events
    assert 'arsenal_maintenance_stopped' in events


if __name__ == '__main__':
    test_catalog_schedule_retries_only_after_canonical_window()
    test_route_service_lifecycle_owns_maintenance_task()
    print('arsenal maintenance lifecycle tests passed')
