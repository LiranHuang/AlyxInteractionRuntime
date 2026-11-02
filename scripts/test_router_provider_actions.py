#!/usr/bin/env python3
"""Focused Router regressions for provider-owned AIR actions."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / 'alyx_interaction_runtime'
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
from alyx_interaction_runtime.app import router  # noqa: E402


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
        assert Path(runtime.perform_action('resolve_inbound_file', file_id='file-id')['source']).resolve() == source.resolve()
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


def test_snowluma_file_copy_uses_only_explicit_instance_container(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.adapters import snowluma_adapter

    class Client:
        def get_file(self, _file_id):
            return {'ok': True, 'body': {'data': {'file': '/unshared/file.txt'}}}

    calls = []
    def copy(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=b'fixture')
    monkeypatch.setattr(snowluma_adapter.subprocess, 'run', copy)
    for container in ('snow-one', 'snow-two'):
        dst = tmp_path / container / 'file.txt'
        result = build_snowluma_action_dispatcher(Client(), container_name=container)(
            'resolve_inbound_file', {'file_id': 'id', 'destination': str(dst)}
        )
        assert result['ok'] and result['source_kind'] == 'inline'
        assert calls[-1][1:3] == ['exec', container] and calls[-1][-1] == '/unshared/file.txt'
    for invalid in ('', '-other', 'other:payload'):
        result = build_snowluma_action_dispatcher(Client(), container_name=invalid)(
            'resolve_inbound_file', {'file_id': 'id', 'destination': str(tmp_path / 'denied.txt')}
        )
        assert result == {'ok': False, 'error': 'snowluma_container_unconfigured'}
    assert len(calls) == 2
    monkeypatch.setattr(snowluma_adapter.subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=b'x' * (256 * 1024 + 1)))
    result = build_snowluma_action_dispatcher(Client(), container_name='snow-one')('resolve_inbound_file', {'file_id': 'id'})
    assert result == {'ok': False, 'error': 'text_file_too_large'}


def test_adapter_runtime_binds_each_instance_container(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app import adapter_runtime
    from app.adapters import snowluma_adapter
    from alyx_interaction_runtime.app import config_service, snowluma_client

    class Client:
        def get_file(self, _file_id):
            return {'ok': True, 'body': {'data': {'file': '/unshared/file.txt'}}}

    config = tmp_path / 'snowluma.yaml'
    monkeypatch.setattr(config_service, 'get_snowluma_adapter_config_path', lambda: config)
    monkeypatch.setattr(snowluma_client, 'get_snowluma_client', lambda: Client())
    calls = []
    def copy(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=b'fixture')
    monkeypatch.setattr(snowluma_adapter.subprocess, 'run', copy)
    runtimes = []
    for container in ('snow-one', 'snow-two'):
        config.write_text('snowluma:\n  container_name: ' + container + '\n  auth: {enabled: false, header_name: Authorization, token: ""}\n', encoding='utf-8')
        runtimes.append(adapter_runtime.build_qq_adapter_runtime(public_asset_url_resolver=lambda *_args: None, adapter_id='snowluma'))
    for runtime, container in zip(runtimes, ('snow-one', 'snow-two')):
        result = runtime.perform_action('resolve_inbound_file', file_id='id', destination=str(tmp_path / (container + '.txt')))
        assert result['ok'] and calls[-1][1:3] == ['exec', container] and calls[-1][-1] == '/unshared/file.txt'
    (tmp_path / 'file.txt').write_text('mounted', encoding='utf-8')
    config.write_text('snowluma:\n  file_mount:\n    source_root: /unshared\n    local_root: ' + str(tmp_path) + '\n  auth: {enabled: false, header_name: Authorization, token: ""}\n', encoding='utf-8')
    runtime = adapter_runtime.build_qq_adapter_runtime(public_asset_url_resolver=lambda *_args: None, adapter_id='snowluma')
    result = runtime.perform_action('resolve_inbound_file', file_id='id')
    assert Path(result['source']).read_text(encoding='utf-8') == 'mounted'


def test_snowluma_file_mount_is_instance_scoped_and_confined(tmp_path, monkeypatch):
    from app.adapters import snowluma_adapter

    class Client:
        source = '/app/files/message.txt'
        def get_file(self, _file_id):
            return {'ok': True, 'body': {'data': {'file': self.source}}}

    client = Client()
    first, second = tmp_path / 'first', tmp_path / 'second'
    first.mkdir(); second.mkdir()
    (first / 'message.txt').write_text('first', encoding='utf-8')
    (second / 'message.txt').write_text('second', encoding='utf-8')
    def no_docker(*_args, **_kwargs):
        raise AssertionError('mapped files must not invoke docker')
    monkeypatch.setattr(snowluma_adapter.subprocess, 'run', no_docker)
    for root, expected in ((first, 'first'), (second, 'second')):
        dispatcher = build_snowluma_action_dispatcher(client, file_mount={'source_root': '/app/files', 'local_root': str(root)})
        receipt = dispatcher('resolve_inbound_file', {'file_id': '1'})
        assert receipt['ok'] and Path(receipt['source']).read_text(encoding='utf-8') == expected
        client.source = '/app/files/../other.txt'
        assert dispatcher('resolve_inbound_file', {'file_id': '1'})['error'] == 'snowluma_file_outside_mount'
        client.source = '/app/files2/message.txt'
        assert dispatcher('resolve_inbound_file', {'file_id': '1'})['error'] == 'snowluma_file_outside_mount'
        client.source = '/app/files/missing.txt'
        assert dispatcher('resolve_inbound_file', {'file_id': '1'})['error'] == 'snowluma_file_not_mounted'
        client.source = '/app/files/message.txt'
    (first / 'escape.txt').symlink_to(second / 'message.txt')
    client.source = '/app/files/escape.txt'
    dispatcher = build_snowluma_action_dispatcher(client, file_mount={'source_root': '/app/files', 'local_root': str(first)})
    assert dispatcher('resolve_inbound_file', {'file_id': '1'})['error'] == 'snowluma_file_not_mounted'


if __name__ == '__main__':
    main()
    print('OK: Router consumes provider-owned AIR actions')
