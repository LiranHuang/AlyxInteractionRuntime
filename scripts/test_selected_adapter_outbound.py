#!/usr/bin/env python3
"""Focused regression checks for framework outbound adapter selection."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE_ROOT = ROOT / 'alyx_interaction_runtime'
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(SERVICE_ROOT))

_RUNTIME = tempfile.TemporaryDirectory(prefix='alyx-selected-adapter-outbound-')
_RUNTIME_ROOT = Path(_RUNTIME.name) / 'runtime'
_RUNTIME_ROOT.mkdir()
(_RUNTIME_ROOT / 'alyx-runtime.runtime-config.yaml').write_text(
    'safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n',
    encoding='utf-8',
)
(_RUNTIME_ROOT / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: ""}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'snowluma.yaml').write_text('snowluma: {}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'plugins.yaml').write_text('plugins: []\n', encoding='utf-8')
_OPENCLAW_CONFIG = Path(_RUNTIME.name) / 'openclaw.json'
_OPENCLAW_CONFIG.write_text('{}\n', encoding='utf-8')
_OPENCLAW_BIN = Path(_RUNTIME.name) / 'openclaw'
_OPENCLAW_BIN.write_text('', encoding='utf-8')
os.environ.update({
    'ALYX_RUNTIME_ROOT': str(_RUNTIME_ROOT),
    'OPENCLAW_CONFIG_PATH': str(_OPENCLAW_CONFIG),
    'OPENCLAW_BIN': str(_OPENCLAW_BIN),
})

from alyx_interaction_runtime.app import outbound_service  # noqa: E402


def test_normal_outbound_uses_selected_adapter_actions_without_legacy_transport() -> None:
    calls: list[tuple[str, dict[str, object]]] = []
    def perform_action(action: str, **payload: object) -> dict[str, object]:
        calls.append((action, payload))
        return {'ok': True, 'status_code': 200, 'body': {'data': {'message_id': 1}}}
    selected_runtime = type('Runtime', (), {
        'provider_id': 'selected-adapter',
        'perform_action': staticmethod(perform_action),
        'client': object(),
    })()
    old_runtime = outbound_service.active_qq_adapter_runtime
    old_legacy_transport = outbound_service.message_transport
    try:
        outbound_service.active_qq_adapter_runtime = lambda: selected_runtime
        outbound_service.message_transport = lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError('normal outbound must not use legacy transport'),
        )
        transport, runtime = outbound_service._outbound_message_transport(
            '1072756612',
            is_group=True,
            context={'transport': 'snowluma'},
        )
    finally:
        outbound_service.active_qq_adapter_runtime = old_runtime
        outbound_service.message_transport = old_legacy_transport
    assert transport == 'selected-adapter'
    assert runtime is selected_runtime
    response = runtime.perform_action('send_group_text', target_id='1072756612', message='hello', delivery_context={})
    assert response['ok'] is True
    assert calls == [('send_group_text', {'target_id': '1072756612', 'message': 'hello', 'delivery_context': {}})]


if __name__ == '__main__':
    test_normal_outbound_uses_selected_adapter_actions_without_legacy_transport()
    print('OK: selected adapter outbound contract verified')
