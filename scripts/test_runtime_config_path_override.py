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

        missing = root / 'missing.yaml'
        env = dict(os.environ)
        env['ALYX_RUNTIME_CONFIG_PATH'] = str(missing)
        env['PYTHONPATH'] = str(ROOT)
        result = subprocess.run([PYTHON, '-c', 'from qq_agent_service.app.config_service import load_runtime_config; load_runtime_config()'], cwd=ROOT, env=env, text=True, capture_output=True)
        assert result.returncode != 0
        assert 'runtime_config_path_unavailable' in result.stderr

        for invalid_bridge_path, expected_error in ((root / 'missing-bridge.yaml', 'bridge_config_path_unavailable'), (root, 'bridge_config_path_not_file')):
            env = dict(os.environ)
            env['ALYX_RUNTIME_BRIDGE_CONFIG_PATH'] = str(invalid_bridge_path)
            env['PYTHONPATH'] = str(ROOT)
            result = subprocess.run([PYTHON, '-c', 'from qq_agent_service.app.config_service import resolve_bridge_config_path; resolve_bridge_config_path()'], cwd=ROOT, env=env, text=True, capture_output=True)
            assert result.returncode != 0
            assert expected_error in result.stderr
    print('OK: all runtime config consumers share the ALYX_RUNTIME_CONFIG_PATH authority')


if __name__ == '__main__':
    main()
