#!/usr/bin/env python3
"""Focused Router regressions for provider-owned AIR actions."""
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
sys.path.insert(0, str(SERVICE)); sys.path.insert(0, str(ROOT))

_TEMP = tempfile.TemporaryDirectory(prefix='alyx-router-action-test-')
_RUNTIME = Path(_TEMP.name)
(_RUNTIME / 'alyx-runtime.runtime-config.yaml').write_text('safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n', encoding='utf-8')
(_RUNTIME / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: ""}\n', encoding='utf-8')
(_RUNTIME / 'snowluma.yaml').write_text('snowluma: {}\n', encoding='utf-8')
(_RUNTIME / 'plugins.yaml').write_text('plugins: []\n', encoding='utf-8')
_OPENCLAW = _RUNTIME / 'openclaw.json'; _OPENCLAW.write_text('{}\n', encoding='utf-8')
_OPENCLAW_BIN = _RUNTIME / 'openclaw'; _OPENCLAW_BIN.write_text('', encoding='utf-8')
os.environ.update({'ALYX_RUNTIME_ROOT': str(_RUNTIME), 'OPENCLAW_CONFIG_PATH': str(_OPENCLAW), 'OPENCLAW_BIN': str(_OPENCLAW_BIN)})

from app.adapters.napcat_adapter import build_napcat_action_dispatcher  # noqa: E402
from app.adapters.snowluma_adapter import build_snowluma_action_dispatcher  # noqa: E402
from qq_agent_service.app import router  # noqa: E402


class Runtime:
    def __init__(self, source: Path) -> None:
        self.source = source
        self.calls: list[tuple[str, dict[str, object]]] = []
    def perform_action(self, action: str, **payload: object) -> dict[str, object]:
        self.calls.append((action, payload))
        if action == 'get_message':
            return {'ok': True, 'body': {'data': {'message': [{'type': 'text', 'data': {'text': 'quoted'}}], 'sender': {'nickname': 'sender'}, 'user_id': '8'}}}
        if action == 'resolve_inbound_file':
            return {'ok': True, 'source_kind': 'host_file', 'source': str(self.source), 'file_name': 'example.txt'}
        if action == 'group_member_identity':
            return {'ok': True, 'card': 'card', 'nickname': 'name', 'title': '', 'role': 'member'}
        raise AssertionError(action)


def main() -> None:
    source = _RUNTIME / 'example.txt'; source.write_text('hello', encoding='utf-8')
    runtime = Runtime(source)
    original = router.active_qq_adapter_runtime
    router.active_qq_adapter_runtime = lambda: runtime
    try:
        quoted, _attachments, _audit = router._resolve_quoted_message([{'type': 'reply', 'data': {'id': '123'}}], 'current')
        assert quoted and quoted['text'] == 'quoted' and quoted['nickname'] == 'sender'
        assert router._selected_adapter_file_to_host_path('file-id', 'example.txt', 'current', 0) == source.resolve()
        identity = router._read_group_member_identity_for_prompt(scene='group', group_id='7', user_id='9', transport='snowluma')
        assert identity['card'] == 'card'
    finally:
        router.active_qq_adapter_runtime = original
    assert [name for name, _payload in runtime.calls] == ['get_message', 'resolve_inbound_file', 'group_member_identity']

    class NapCatFileClient:
        def get_file(self, _file_id: str) -> dict[str, object]:
            return {'ok': True, 'body': {'data': {'file': '/not/host/readable.txt'}}}
    receipt = build_napcat_action_dispatcher(NapCatFileClient())('resolve_inbound_file', {'file_id': 'x', 'name': 'x.txt'})
    assert receipt == {'ok': False, 'error': 'napcat_file_not_host_readable', 'body': {'data': {'file': '/not/host/readable.txt'}}}

    class SnowFileClient:
        def get_file(self, _file_id: str) -> dict[str, object]:
            return {'ok': True, 'body': {'data': {'url': 'https://files.invalid/example.txt', 'file_name': 'example.txt'}}}
    snow_receipt = build_snowluma_action_dispatcher(SnowFileClient())('resolve_inbound_file', {'file_id': 'x', 'name': 'x.txt'})
    assert snow_receipt == {'ok': True, 'source_kind': 'url', 'source': 'https://files.invalid/example.txt', 'file_name': 'example.txt'}


if __name__ == '__main__':
    main()
    print('OK: Router consumes provider-owned AIR actions')
