#!/usr/bin/env python3
from pathlib import Path
import os
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'alyx_interaction_runtime')]

_RUNTIME = tempfile.TemporaryDirectory()
_RUNTIME_PATH = Path(_RUNTIME.name)
_RUNTIME_ROOT = _RUNTIME_PATH / 'runtime'
_RUNTIME_ROOT.mkdir()
for _name, _text in {
    'alyx-runtime.runtime-config.yaml': (
        'safe_root: .\nacl: {allowed_groups: []}\n'
        'agent_runtime: {active_agent_id: qqmanageragent}\n'
        f'external_dependencies: {{qqmanageragent: {{wotb_state_root: "{(_RUNTIME_PATH / "wotb").as_posix()}"}}}}\n'
    ),
    'alyx-runtime.bridge.yaml': 'trigger: {self_id: ""}\n',
    'snowluma.yaml': 'snowluma: {}\n',
    'plugins.yaml': 'plugins: []\n',
}.items():
    (_RUNTIME_ROOT / _name).write_text(_text, encoding='utf-8')
_OPENCLAW_CONFIG = _RUNTIME_PATH / 'openclaw.json'
_OPENCLAW_CONFIG.write_text('{}\n', encoding='utf-8')
_OPENCLAW_BIN = _RUNTIME_PATH / 'openclaw'
_OPENCLAW_BIN.write_text('', encoding='utf-8')
os.environ.update({'ALYX_RUNTIME_ROOT': str(_RUNTIME_ROOT), 'OPENCLAW_CONFIG_PATH': str(_OPENCLAW_CONFIG), 'OPENCLAW_BIN': str(_OPENCLAW_BIN)})

from plugins.wotb import group_identity_gate as gate
from alyx_interaction_runtime.app import plugin_dispatch


def main() -> None:
    originals = (gate._load_json, gate._load_bindings_bucket, gate._cache_path, gate._log, plugin_dispatch.request_plugin_decision)
    writes: list[str] = []
    calls: list[tuple] = []

    class Cache:
        def __init__(self, cached=None): self.cached = cached
        def exists(self): return self.cached is not None
        def read_text(self, **_kwargs): return self.cached
        def write_text(self, *_args, **_kwargs): writes.append('cache_write')

    cache = Cache()
    try:
        gate._load_json = lambda *_args: {}
        gate._load_bindings_bucket = lambda: {'u1': {'nickname': 'Alpha'}}
        gate._cache_path = lambda _gid: cache
        gate._log = lambda *_args, **_kwargs: None

        def valid_dispatch(name, operation, payload):
            calls.append((name, operation, payload))
            if operation.endswith('list_members.v1'):
                return {'members': [{'user_id': 'u1', 'card': 'Alpha', 'nickname': 'N'}], 'error': ''}
            return {'parsed': {'valid': True, 'game_id': 'Alpha'}}

        plugin_dispatch.request_plugin_decision = valid_dispatch
        out = gate.build_group_card_identity_index('g1', force_refresh=True)
        assert out['index']['alpha']['members'][0]['bound_match_card'] is True
        assert calls[0] == ('group_card_audit', 'group_card_audit.list_members.v1', {'group_id': 'g1', 'refresh': True})
        assert calls[1][2]['card'] == 'Alpha' and writes == ['cache_write']

        writes.clear(); calls.clear()
        def malformed_list(name, operation, _payload):
            calls.append((name, operation))
            return {'members': 'bad', 'error': ''}
        plugin_dispatch.request_plugin_decision = malformed_list
        assert gate.build_group_card_identity_index('g2', force_refresh=True)['error'] == 'group_card_audit_plugin_unavailable'
        assert writes == [] and calls == [('group_card_audit', 'group_card_audit.list_members.v1')]

        writes.clear()
        plugin_dispatch.request_plugin_decision = lambda *_args, **_kwargs: {'members': [], 'error': 'upstream_error'}
        assert gate.build_group_card_identity_index('g3', force_refresh=True)['error'] == 'upstream_error' and writes == ['cache_write']

        writes.clear()
        plugin_dispatch.request_plugin_decision = lambda _name, operation, _payload: {'members': [{'user_id': 'u1', 'card': 'Alpha'}], 'error': ''} if operation.endswith('list_members.v1') else {'parsed': {'valid': 'yes', 'game_id': 'Alpha'}}
        assert gate.build_group_card_identity_index('g4', force_refresh=True)['index'] == {}
    finally:
        gate._load_json, gate._load_bindings_bucket, gate._cache_path, gate._log, plugin_dispatch.request_plugin_decision = originals
    source = (ROOT / 'plugins' / 'wotb' / 'group_identity_gate.py').read_text(encoding='utf-8')
    assert 'from alyx_interaction_runtime.app.router import _request_plugin_decision' not in source
    assert 'router._request_plugin_decision' not in source
    assert not (ROOT / 'alyx_interaction_runtime' / 'app' / 'group_identity_gate.py').exists()
    print('OK: group identity index fails closed on malformed plugin decisions')


if __name__ == '__main__':
    main()
