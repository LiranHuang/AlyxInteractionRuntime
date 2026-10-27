#!/usr/bin/env python3
"""Focused AIR action regressions for QQMA mirror typing and poke delivery."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / 'qq_agent_service'
for path in (str(ROOT), str(SERVICE)):
    while path in sys.path:
        sys.path.remove(path)
sys.path.insert(0, str(SERVICE))
sys.path.insert(0, str(ROOT))

_TEMP = tempfile.TemporaryDirectory(prefix='alyx-mirror-action-test-')
_RUNTIME = Path(_TEMP.name)
(_RUNTIME / 'alyx-runtime.runtime-config.yaml').write_text('safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n', encoding='utf-8')
(_RUNTIME / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: ""}\n', encoding='utf-8')
(_RUNTIME / 'snowluma.yaml').write_text('snowluma: {}\n', encoding='utf-8')
(_RUNTIME / 'plugins.yaml').write_text('plugins: []\n', encoding='utf-8')
_OPENCLAW = _RUNTIME / 'openclaw.json'; _OPENCLAW.write_text('{}\n', encoding='utf-8')
_OPENCLAW_BIN = _RUNTIME / 'openclaw'; _OPENCLAW_BIN.write_text('', encoding='utf-8')
os.environ.update({'ALYX_RUNTIME_ROOT': str(_RUNTIME), 'OPENCLAW_CONFIG_PATH': str(_OPENCLAW), 'OPENCLAW_BIN': str(_OPENCLAW_BIN)})

from qq_agent_service.app import qqma_session_mirror as mirror  # noqa: E402


class FakeRuntime:
    provider_id = 'snowluma'
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
    def perform_action(self, action: str, **payload: object) -> dict[str, object]:
        self.calls.append((action, payload))
        return {'ok': True, 'status_code': 200, 'body': {}}


def main() -> None:
    runtime = FakeRuntime()
    original_runtime = mirror.active_qq_adapter_runtime
    original_audit = mirror.audit
    mirror.active_qq_adapter_runtime = lambda: runtime
    mirror.audit = lambda *_args, **_kwargs: None
    try:
        mirror._TYPING_STATUS_LAST_SENT_MS.clear()
        assert mirror._send_private_typing_status('12345', route_key='route-a') is True
        assert mirror._send_group_poke('10001', '12345', route_key='route-b') == {'success': True, 'result': {'ok': True, 'status_code': 200, 'body': {}}, 'delivery_status': 'success'}
    finally:
        mirror.active_qq_adapter_runtime = original_runtime
        mirror.audit = original_audit
    assert runtime.calls == [
        ('typing', {'target_id': '12345', 'event_type': 1}),
        ('poke', {'target_id': '12345', 'group_id': '10001'}),
    ]


if __name__ == '__main__':
    main()
    print('OK: QQMA mirror uses selected AIR adapter actions')
