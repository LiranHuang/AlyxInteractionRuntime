from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
PYTHON = sys.executable


def run_probe(config_path: Path) -> dict:
    probe = '''
import json
from qq_agent_service.app import async_reply, manager_client, manager_core, model_backend, openclaw_persistent_backend, router, security
from qq_agent_service.app.config_service import load_runtime_config, resolve_runtime_config_path
cfg = load_runtime_config()
print(json.dumps({
  'path': str(resolve_runtime_config_path()),
  'marker': cfg['release_test_marker'],
  'async': async_reply.load_config()['release_test_marker'],
  'manager_client': manager_client.load_config()['release_test_marker'],
  'manager_core': manager_core.load_config()['release_test_marker'],
  'model_backend': model_backend.load_config()['release_test_marker'],
  'persistent': openclaw_persistent_backend.load_config()['release_test_marker'],
  'router': router.load_config()['release_test_marker'],
  'refusal': security.refusal_reply(),
}, ensure_ascii=False))
'''
    env = dict(os.environ)
    env['ALYX_RUNTIME_CONFIG_PATH'] = str(config_path)
    env['PYTHONPATH'] = str(ROOT)
    result = subprocess.run([PYTHON, '-c', probe], cwd=ROOT, env=env, text=True, capture_output=True)
    if result.returncode:
        raise AssertionError(result.stderr)
    return __import__('json').loads(result.stdout.strip().splitlines()[-1])


def run_bridge_probe(bridge_path: Path) -> dict:
    probe = '''
import json
from qq_agent_service.app.config_service import resolve_bridge_config_path
from app.main import BRIDGE_CFG
print(json.dumps({'path': str(resolve_bridge_config_path()), 'bridge': BRIDGE_CFG}, ensure_ascii=False))
'''
    env = dict(os.environ)
    env['ALYX_RUNTIME_BRIDGE_CONFIG_PATH'] = str(bridge_path)
    env['PYTHONPATH'] = str(ROOT)
    result = subprocess.run([PYTHON, '-c', probe], cwd=ROOT, env=env, text=True, capture_output=True)
    if result.returncode:
        raise AssertionError(result.stderr)
    return __import__('json').loads(result.stdout.strip().splitlines()[-1])


def run_openclaw_config_probe(config_path: Path) -> dict:
    probe = '''
import json
from qq_agent_service.app.config_service import OPENCLAW_CONFIG_PATH
print(json.dumps({'openclaw_config_path': str(OPENCLAW_CONFIG_PATH)}))
'''
    env = dict(os.environ)
    env['OPENCLAW_CONFIG_PATH'] = str(config_path)
    env['PYTHONPATH'] = str(ROOT)
    result = subprocess.run([PYTHON, '-c', probe], cwd=ROOT, env=env, text=True, capture_output=True)
    if result.returncode:
        raise AssertionError(result.stderr)
    return __import__('json').loads(result.stdout.strip().splitlines()[-1])


def run_root_probe(config_root: Path, overrides: dict[str, Path] | None = None) -> dict:
    probe = '''
import json
import runpy
from app.main import BRIDGE_CFG, QQ_ADAPTER_RUNTIME
from qq_agent_service.app import router
from qq_agent_service.app.config_service import get_qqbot_adapter_config_path, get_snowluma_adapter_config_path, resolve_bridge_config_path, resolve_runtime_config_path
reconciler = runpy.run_path('scripts/reconcile_snowluma_account.py')
router.active_snowluma_account_id = lambda: ''
print(json.dumps({
  'runtime': str(resolve_runtime_config_path()),
  'bridge': str(resolve_bridge_config_path()),
  'snowluma': str(get_snowluma_adapter_config_path()),
  'qqbot': str(get_qqbot_adapter_config_path()),
  'reconciler': str(reconciler['SNOWLUMA_CONFIG']),
  'bridge_mapping': BRIDGE_CFG,
  'snowluma_mapping': {QQ_ADAPTER_RUNTIME.provider_id: dict(QQ_ADAPTER_RUNTIME.provider_config)},
  'router_self_id': router._bot_self_id(),
}, ensure_ascii=False))
'''
    env = dict(os.environ)
    env['ALYX_RUNTIME_ROOT'] = str(config_root)
    env['PYTHONPATH'] = str(ROOT)
    for name, path in (overrides or {}).items():
        env[name] = str(path)
    result = subprocess.run([PYTHON, '-c', probe], cwd=ROOT, env=env, text=True, capture_output=True)
    if result.returncode:
        raise AssertionError(result.stderr)
    return __import__('json').loads(result.stdout.strip().splitlines()[-1])


def expect_failure(env_updates: dict[str, str], expression: str, expected_error: str) -> None:
    env = dict(os.environ)
    env.update(env_updates)
    env['PYTHONPATH'] = str(ROOT)
    result = subprocess.run([PYTHON, '-c', expression], cwd=ROOT, env=env, text=True, capture_output=True)
    assert result.returncode != 0
    assert expected_error in result.stderr


def main() -> None:
    with tempfile.TemporaryDirectory() as temporary_directory:
        root = Path(temporary_directory)
        config_path = root / 'runtime.yaml'
        config_path.write_text(yaml.safe_dump({
            'release_test_marker': 'external-config',
            'safe_root': str(ROOT),
            'deny_patterns': ['external-deny'],
            'refusal_reply': 'external refusal',
            'agent_runtime': {'active_agent_id': 'qqmanageragent'},
            'model_backend': {'mode': 'persistent'},
            'persistent_backend': {'enabled': False},
            'manager': {'enabled': False},
            'async_reply': {'enabled': False},
        }, allow_unicode=True), encoding='utf-8')
        observed = run_probe(config_path)
        assert observed['path'] == str(config_path.resolve())
        assert observed['marker'] == 'external-config'
        assert all(observed[name] == 'external-config' for name in ('async', 'manager_client', 'manager_core', 'model_backend', 'persistent', 'router'))
        assert observed['refusal'] == 'external refusal'

        bridge_path = root / 'bridge.yaml'
        bridge_path.write_text(yaml.safe_dump({'trigger': {'self_id': ''}}), encoding='utf-8')
        bridge_observed = run_bridge_probe(bridge_path)
        assert bridge_observed == {'path': str(bridge_path.resolve()), 'bridge': {'trigger': {'self_id': ''}}}

        openclaw_config_path = root / 'openclaw.json'
        openclaw_config_path.write_text('{}\n', encoding='utf-8')
        openclaw_config_observed = run_openclaw_config_probe(openclaw_config_path)
        assert openclaw_config_observed == {'openclaw_config_path': str(openclaw_config_path)}

        external_root = root / 'alyx-runtime'
        external_root.mkdir()
        root_runtime = external_root / 'alyx-runtime.runtime-config.yaml'
        root_bridge = external_root / 'alyx-runtime.bridge.yaml'
        root_snowluma = external_root / 'snowluma.yaml'
        root_qqbot = external_root / 'qqbot_adapter.yaml'
        root_runtime.write_text(config_path.read_text(encoding='utf-8'), encoding='utf-8')
        root_bridge.write_text(yaml.safe_dump({'trigger': {'self_id': ''}}), encoding='utf-8')
        root_snowluma.write_text(yaml.safe_dump({'snowluma': {'webhook': {'enabled': True}, 'auth': {'enabled': False, 'header_name': 'Authorization', 'token': ''}, 'accounts': {'default': {'self_id': 'external-root-bot'}}}}), encoding='utf-8')
        root_qqbot.write_text(yaml.safe_dump({'enabled': False, 'inbound': {'token': ''}, 'outbound': {}, 'identity': {}}), encoding='utf-8')
        root_observed = run_root_probe(external_root)
        expected_paths = {
            'runtime': str(root_runtime.resolve()),
            'bridge': str(root_bridge.resolve()),
            'snowluma': str(root_snowluma.resolve()),
            'qqbot': str(root_qqbot.resolve()),
            'reconciler': str(root_snowluma.resolve()),
        }
        assert {key: root_observed[key] for key in expected_paths} == expected_paths
        assert root_observed['bridge_mapping'] == {'trigger': {'self_id': ''}}
        assert root_observed['snowluma_mapping'] == yaml.safe_load(root_snowluma.read_text(encoding='utf-8'))
        assert root_observed['router_self_id'] == 'external-root-bot'

        override_runtime = root / 'override-runtime.yaml'
        override_bridge = root / 'override-bridge.yaml'
        override_snowluma = root / 'override-snowluma.yaml'
        override_qqbot = root / 'override-qqbot.yaml'
        override_runtime.write_text(root_runtime.read_text(encoding='utf-8'), encoding='utf-8')
        override_bridge.write_text(root_bridge.read_text(encoding='utf-8'), encoding='utf-8')
        override_snowluma.write_text(yaml.safe_dump({'snowluma': {'auth': {'enabled': False, 'header_name': 'Authorization', 'token': ''}, 'accounts': {'default': {'self_id': 'explicit-override-bot'}}}}), encoding='utf-8')
        override_qqbot.write_text(root_qqbot.read_text(encoding='utf-8'), encoding='utf-8')
        overridden = run_root_probe(external_root, {
            'ALYX_RUNTIME_CONFIG_PATH': override_runtime,
            'ALYX_RUNTIME_BRIDGE_CONFIG_PATH': override_bridge,
            'ALYX_RUNTIME_SNOWLUMA_CONFIG_PATH': override_snowluma,
            'ALYX_RUNTIME_QQBOT_CONFIG_PATH': override_qqbot,
        })
        assert overridden['runtime'] == str(override_runtime.resolve())
        assert overridden['bridge'] == str(override_bridge.resolve())
        assert overridden['snowluma'] == str(override_snowluma.resolve())
        assert overridden['qqbot'] == str(override_qqbot.resolve())
        assert overridden['router_self_id'] == 'explicit-override-bot'

        missing = root / 'missing.yaml'
        expect_failure({'ALYX_RUNTIME_CONFIG_PATH': str(missing)}, 'from qq_agent_service.app.config_service import load_runtime_config; load_runtime_config()', 'runtime_config_path_unavailable')
        expect_failure({'ALYX_RUNTIME_BRIDGE_CONFIG_PATH': str(root)}, 'from qq_agent_service.app.config_service import resolve_bridge_config_path; resolve_bridge_config_path()', 'bridge_config_path_not_file')
        expect_failure({'ALYX_RUNTIME_ROOT': str(root / 'missing-root')}, 'from qq_agent_service.app.config_service import resolve_runtime_root; resolve_runtime_root()', 'runtime_root_unavailable')
        expect_failure({'ALYX_RUNTIME_ROOT': str(root_runtime)}, 'from qq_agent_service.app.config_service import resolve_runtime_root; resolve_runtime_root()', 'runtime_root_not_directory')
        incomplete_root = root / 'incomplete-root'
        incomplete_root.mkdir()
        expect_failure({'ALYX_RUNTIME_ROOT': str(incomplete_root)}, 'from qq_agent_service.app.config_service import get_snowluma_adapter_config_path; get_snowluma_adapter_config_path()', 'snowluma_config_path_unavailable')
        expect_failure({'ALYX_RUNTIME_SNOWLUMA_CONFIG_PATH': str(missing)}, 'from qq_agent_service.app import router; router.active_snowluma_account_id = lambda: \'\'; router._bot_self_id()', 'snowluma_config_path_unavailable')
    print('OK: all runtime config consumers share the ALYX_RUNTIME_CONFIG_PATH authority')


if __name__ == '__main__':
    main()
