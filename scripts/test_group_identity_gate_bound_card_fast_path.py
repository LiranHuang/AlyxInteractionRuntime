#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app import group_identity_gate as gate  # noqa: E402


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
