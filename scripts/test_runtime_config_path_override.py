from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def _write_root(root: Path) -> dict[str, Path]:
    root.mkdir(exist_ok=True)
    files = {
        'runtime': root / 'alyx-runtime.runtime-config.yaml',
        'bridge': root / 'alyx-runtime.bridge.yaml',
        'snowluma': root / 'snowluma.yaml',
        'plugins': root / 'plugins.yaml',
    }
    files['runtime'].write_text(yaml.safe_dump({
        'release_test_marker': 'external-root', 'safe_root': str(ROOT),
        'acl': {'allowed_groups': []}, 'groups': {}, 'roles': {}, 'security': {},
        'manager': {'enabled': False}, 'agent_runtime': {'active_agent_id': 'qqmanageragent'},
        'model_backend': {'mode': 'persistent'}, 'persistent_backend': {'enabled': False},
        'async_reply': {'enabled': False}, 'external_dependencies': {},
    }, allow_unicode=True), encoding='utf-8')
    files['bridge'].write_text('trigger: {self_id: ""}\n', encoding='utf-8')
    files['snowluma'].write_text(yaml.safe_dump({'snowluma': {
        'auth': {'enabled': False, 'header_name': 'Authorization', 'token': ''},
        'accounts': {'default': {'self_id': 'external-root-bot'}},
    }}), encoding='utf-8')
    files['plugins'].write_text('plugins: []\n', encoding='utf-8')
    return files


def _probe(root: Path, openclaw: Path, binary: Path, extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.update({'PYTHONPATH': str(ROOT), 'ALYX_RUNTIME_ROOT': str(root), 'OPENCLAW_CONFIG_PATH': str(openclaw), 'OPENCLAW_BIN': str(binary)})
    env.update(extra or {})
    code = '''
import json
from alyx_interaction_runtime.app.config_service import (get_audit_root, get_artifact_root, get_hot_state_root, get_runner_request_root, get_service_log_root, get_snowluma_adapter_config_path, get_state_root, get_windows_runtime_root, load_runtime_config, resolve_bridge_config_path, resolve_plugin_config_path, resolve_runtime_config_path)
print(json.dumps({'runtime': str(resolve_runtime_config_path()), 'bridge': str(resolve_bridge_config_path()), 'snowluma': str(get_snowluma_adapter_config_path()), 'plugins': str(resolve_plugin_config_path()), 'marker': load_runtime_config()['release_test_marker'], 'roots': {'state': str(get_state_root()), 'hot': str(get_hot_state_root()), 'service_log': str(get_service_log_root()), 'audit': str(get_audit_root()), 'artifact': str(get_artifact_root()), 'windows_runtime': str(get_windows_runtime_root()), 'runner_requests': str(get_runner_request_root())}}))
'''
    return subprocess.run([sys.executable, '-c', code], cwd=ROOT, env=env, text=True, capture_output=True)


def main() -> None:
    with tempfile.TemporaryDirectory() as temporary_directory:
        temporary = Path(temporary_directory)
        root = temporary / 'runtime-root'
        files = _write_root(root)
        openclaw = temporary / 'openclaw.json'
        openclaw.write_text('{}\n', encoding='utf-8')
        binary = temporary / 'openclaw'
        binary.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
        storage = {
            'ALYX_STATE_ROOT': str(temporary / 'state'),
            'ALYX_HOT_STATE_ROOT': str(temporary / 'hot'),
            'ALYX_SERVICE_LOG_ROOT': str(temporary / 'service-log'),
            'ALYX_AUDIT_ROOT': str(temporary / 'audit'),
            'ALYX_ARTIFACT_ROOT': str(temporary / 'artifacts'),
            'ALYX_WINDOWS_RUNTIME_ROOT': str(temporary / 'host-runtime'),
            'ALYX_RUNNER_REQUEST_ROOT': str(temporary / 'runner-requests'),
        }
        observed = _probe(root, openclaw, binary, storage)
        assert observed.returncode == 0, observed.stderr
        payload = json.loads(observed.stdout)
        assert payload == {
            **{name: str(path.resolve()) for name, path in files.items()},
            'marker': 'external-root',
            'roots': {
                'state': str((temporary / 'state').resolve()),
                'hot': str((temporary / 'hot').resolve()),
                'service_log': str((temporary / 'service-log').resolve()),
                'audit': str((temporary / 'audit').resolve()),
                'artifact': str((temporary / 'artifacts').resolve()),
                'windows_runtime': str((temporary / 'host-runtime').resolve()),
                'runner_requests': str((temporary / 'runner-requests').resolve()),
            },
        }

        # Exercise all missing-file paths independently without a repo fallback.
        for name, path in files.items():
            files = _write_root(root)
            path = files[name]
            path.unlink()
            failed = _probe(root, openclaw, binary, storage)
            assert failed.returncode != 0 and 'path_unavailable' in failed.stderr
        files = _write_root(root)

        legacy = _probe(root, openclaw, binary, {**storage, 'ALYX_RUNTIME_CONFIG_PATH': str(files['runtime'])})
        assert legacy.returncode != 0 and 'legacy_single_file_override_forbidden' in legacy.stderr
        missing_root = _probe(temporary / 'absent-root', openclaw, binary, storage)
        assert missing_root.returncode != 0 and 'runtime_root_unavailable' in missing_root.stderr
        files['runtime'].unlink()
        files['runtime'].mkdir()
        not_file = _probe(root, openclaw, binary, storage)
        assert not_file.returncode != 0 and 'runtime_config_path_not_file' in not_file.stderr
    print('OK: AIR configuration is loaded from one required external runtime root')


if __name__ == '__main__':
    main()
