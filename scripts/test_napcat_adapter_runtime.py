from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> None:
    with tempfile.TemporaryDirectory() as temporary_directory:
        runtime_root = Path(temporary_directory)
        openclaw_config = runtime_root / 'openclaw.json'
        openclaw_config.write_text('{}\n', encoding='utf-8')
        (runtime_root / 'alyx-runtime.runtime-config.yaml').write_text('acl:\n  allowed_groups: ["10001"]\n', encoding='utf-8')
        (runtime_root / 'alyx-runtime.bridge.yaml').write_text('trigger:\n  self_id: "30001"\n', encoding='utf-8')
        (runtime_root / 'plugins.yaml').write_text('plugins: []\n', encoding='utf-8')
        (runtime_root / 'napcat.yaml').write_text(
            'napcat:\n  self_id: "30001"\n  onebot_base: "http://127.0.0.1:5700"\n  access_token: "outbound"\n  auth:\n    enabled: true\n    header_name: X-NapCat-Token\n    token: inbound\n',
            encoding='utf-8',
        )
        previous_root, previous_adapter, previous_openclaw = os.environ.get('ALYX_RUNTIME_ROOT'), os.environ.get('ALYX_INBOUND_ADAPTER'), os.environ.get('OPENCLAW_CONFIG_PATH')
        os.environ['ALYX_RUNTIME_ROOT'] = str(runtime_root)
        os.environ['ALYX_INBOUND_ADAPTER'] = 'napcat'
        os.environ['OPENCLAW_CONFIG_PATH'] = str(openclaw_config)
        try:
            from app.adapter_runtime import build_qq_adapter_runtime
            runtime = build_qq_adapter_runtime(public_asset_url_resolver=lambda path, _base: f'https://assets.invalid/{Path(path).name}')
            assert runtime.provider_id == 'napcat'
            assert runtime.inbound_request_authorized('inbound', '') is True
            assert runtime.inbound_request_authorized('wrong', '') is False
            accepted = runtime.admit_inbound({'post_type': 'message', 'message_type': 'group', 'self_id': '30001'}, requested_transport='napcat')
            assert accepted.outcome == 'accepted'
            rejected = runtime.admit_inbound({'post_type': 'message', 'message_type': 'group', 'self_id': '99999'}, requested_transport='napcat')
            assert rejected.outcome == 'ignored' and rejected.reason == 'napcat_self_id_mismatch'
            envelope = runtime.normalize_admitted_event({'post_type': 'message', 'message_type': 'group', 'self_id': '30001', 'group_id': 10001, 'user_id': 20001, 'message_id': 7, 'message': [{'type': 'text', 'data': {'text': 'hello'}}]}, 'group', accepted)
            assert envelope['source']['system'] == 'napcat' and envelope['content']['text'] == 'hello'
            payload = runtime.outbound_payload({'conversation_ref': {'id': '10001'}, 'content_type': 'text', 'content': {'text': '@20001 hi'}}, scene='group')
            assert payload == {'message_type': 'group', 'group_id': '10001', 'message': [{'type': 'at', 'data': {'qq': '20001'}}, {'type': 'text', 'data': {'text': ' hi'}}]}
            calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []
            class FakeClient:
                def send_group_msg(self, *args: object, **kwargs: object) -> dict[str, object]:
                    calls.append(('send_group_msg', args, kwargs))
                    return {'ok': True, 'status_code': 200, 'body': {}}
            from app.adapters.napcat_adapter import build_napcat_action_dispatcher
            assert build_napcat_action_dispatcher(FakeClient())('send_group_text', {'target_id': '10001', 'message': 'hello'})['ok'] is True
            assert calls == [('send_group_msg', ('10001', 'hello'), {})]
        finally:
            if previous_root is None: os.environ.pop('ALYX_RUNTIME_ROOT', None)
            else: os.environ['ALYX_RUNTIME_ROOT'] = previous_root
            if previous_adapter is None: os.environ.pop('ALYX_INBOUND_ADAPTER', None)
            else: os.environ['ALYX_INBOUND_ADAPTER'] = previous_adapter
            if previous_openclaw is None: os.environ.pop('OPENCLAW_CONFIG_PATH', None)
            else: os.environ['OPENCLAW_CONFIG_PATH'] = previous_openclaw
    print('OK: NapCat selected adapter contract is isolated and fail-closed')


if __name__ == '__main__':
    main()
