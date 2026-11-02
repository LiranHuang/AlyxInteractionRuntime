from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    with tempfile.TemporaryDirectory() as temporary_directory:
        temporary = Path(temporary_directory)
        runtime_root = temporary / 'runtime'
        runtime_root.mkdir()
        (runtime_root / 'alyx-runtime.runtime-config.yaml').write_text(yaml.safe_dump({
            'safe_root': str(ROOT), 'acl': {'allowed_groups': []}, 'groups': {}, 'roles': {}, 'security': {},
            'manager': {'enabled': False}, 'agent_runtime': {'active_agent_id': 'qqmanageragent'},
            'model_backend': {'mode': 'persistent'}, 'persistent_backend': {'enabled': False},
            'async_reply': {'enabled': False}, 'external_dependencies': {},
        }), encoding='utf-8')
        (runtime_root / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: ""}\n', encoding='utf-8')
        (runtime_root / 'snowluma.yaml').write_text(yaml.safe_dump({'snowluma': {
            'auth': {'enabled': False, 'header_name': 'Authorization', 'token': ''},
            'accounts': {'default': {'self_id': 'external-root-bot'}},
        }}), encoding='utf-8')
        manifest = runtime_root / 'plugins.yaml'
        manifest.write_text('plugins: []\n', encoding='utf-8')
        openclaw = temporary / 'openclaw.json'
        openclaw.write_text('{}\n', encoding='utf-8')
        binary = temporary / 'openclaw'
        binary.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
        env = dict(os.environ)
        env.update({
            'PYTHONPATH': str(ROOT),
            'ALYX_RUNTIME_ROOT': str(runtime_root),
            'OPENCLAW_CONFIG_PATH': str(openclaw),
            'OPENCLAW_BIN': str(binary),
            # This retired single-file selector must be ignored; the runtime
            # root remains the sole manifest authority.
            'AIR_PLUGIN_CONFIG': str(temporary / 'forbidden-plugins.yaml'),
        })
        code = '''
import json
from alyx_interaction_runtime.app import admin_console
from alyx_interaction_runtime.app.multimodal_service_adapter import load_multimodal_provider_config
from alyx_interaction_runtime.app.plugin_dispatch import plugin_runtime
runtime = plugin_runtime()
admin_console.os.access = lambda _path, _mode: False
try:
    admin_console.update_plugin(runtime, 'missing', {})
except PermissionError as exc:
    read_only = str(exc)
else:
    read_only = ''
print(json.dumps({'runtime': str(runtime.config_path), 'multimodal': load_multimodal_provider_config(), 'read_only': read_only}))
'''
        result = subprocess.run([sys.executable, '-c', code], cwd=ROOT, env=env, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
        observed = json.loads(result.stdout)
        assert observed == {'runtime': str(manifest.resolve()), 'multimodal': {}, 'read_only': 'plugin_config_read_only'}
    print('OK: configured plugin consumers use one external, read-only-safe manifest authority')


if __name__ == '__main__':
    main()
