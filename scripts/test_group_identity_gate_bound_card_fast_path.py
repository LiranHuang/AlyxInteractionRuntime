#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import os
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'alyx_interaction_runtime'))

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

from plugins.wotb import group_identity_gate as gate  # noqa: E402


def main() -> None:
    original_load = gate._load_json  # noqa: SLF001
    original_build = gate.build_group_card_identity_index
    build_calls: list[str] = []

    def load_json(path, default):
        if path == gate.BINDINGS_PATH:
            return {
                'global': {
                    'u1': {'nickname': 'Yorigami_Shion_Very_Poor', 'server': 'asia'},
                    'u2': {'nickname': 'Other_Player', 'server': 'asia'},
                }
            }
        return default

    def fail_build(group_id: str, *, force_refresh: bool = False):
        build_calls.append(group_id)
        raise AssertionError('bound account identity gate should not build full group identity index')

    try:
        gate._load_json = load_json  # noqa: SLF001
        gate.build_group_card_identity_index = fail_build
        result = gate.identity_gate_check(
            '111840729',
            'u1',
            '我的战绩',
        )
        assert result['allowed'] is True
        assert result['reason'] == 'bound_account_query'
        mismatch = gate.identity_gate_check(
            '111840729',
            'u1',
            '我的战绩',
        )
        assert mismatch['allowed'] is True
        assert mismatch['reason'] == 'bound_account_query'
        assert build_calls == []
    finally:
        gate._load_json = original_load  # noqa: SLF001
        gate.build_group_card_identity_index = original_build

    print('OK: bound account identity gate skips full group index')


if __name__ == '__main__':
    main()
