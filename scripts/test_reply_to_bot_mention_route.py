#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import time
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE_ROOT = ROOT / 'alyx_interaction_runtime'
for path in (str(ROOT), str(SERVICE_ROOT)):
    while path in sys.path:
        sys.path.remove(path)
sys.path.insert(0, str(SERVICE_ROOT))
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient


def _load_main():
    module_name = 'alyx_app_main_for_reply_to_bot_test'
    spec = importlib.util.spec_from_file_location(module_name, ROOT / 'app' / 'main.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def test_reply_to_bot_enters_main_route_without_cq_at_self() -> None:
    main = _load_main()
    captured: dict[str, object] = {}
    old_auth_enabled = main.QQ_ADAPTER_RUNTIME.auth.enabled
    old_validate = main.QQ_ADAPTER_RUNTIME.validate_inbound_account
    old_group_gate = main.group_message_access_decision
    old_client = main.QQ_ADAPTER_RUNTIME.client
    old_guarded = main._run_adapter_turn_guarded
    old_audit = main.audit
    try:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False).with_inbound_account_validator(lambda self_id: (True, '', {'generation': 9}))
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_client(type('FakeClient', (), {
            'get_msg': lambda _self, _message_id: {'body': {'data': {
                'user_id': 2267236706,
                'sender': {'user_id': 2267236706, 'nickname': 'Alyx', 'card': 'Alyx'},
            }}},
        })())
        main.group_message_access_decision = lambda group_id: (True, '')
        main.audit = lambda event_type, payload=None, **kwargs: None

        def fake_guarded(*args, **kwargs):
            captured['args'] = args
            captured['kwargs'] = kwargs

        main._run_adapter_turn_guarded = fake_guarded
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'message',
            'message_type': 'group',
            'group_id': 111840729,
            'user_id': 534612161,
            'self_id': 2267236706,
            'message_id': f'reply-to-bot-route-{time.time_ns()}',
            'time': int(time.time()),
            'raw_message': '[CQ:reply,id=-1] 还在吗',
            'message': [
                {'type': 'reply', 'data': {'id': '-1'}},
                {'type': 'text', 'data': {'text': ' 还在吗'}},
            ],
            'sender': {'nickname': 'Leon', 'card': 'Leon', 'role': 'owner'},
        })
        assert response.status_code == 200, response.text
        body = response.json()
        assert body.get('processed') is True or body.get('queued') is True, body
        import time as _time
        for _ in range(20):
            if 'args' in captured:
                break
            _time.sleep(0.05)
        args = captured.get('args')
        assert isinstance(args, tuple) and len(args) == 1, captured
        assert args[0].reply_to_bot_mention is True, args
    finally:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(old_auth_enabled).with_inbound_account_validator(old_validate)
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_client(old_client)
        main.group_message_access_decision = old_group_gate
        main._run_adapter_turn_guarded = old_guarded
        main.audit = old_audit


def test_reply_to_non_bot_does_not_become_bot_mention() -> None:
    main = _load_main()
    class FakeClient:
        def get_msg(self, message_id):
            return {'ok': True, 'body': {'status': 'ok', 'retcode': 0, 'data': {
                'message_id': int(message_id),
                'user_id': 1558650100,
                'sender': {'user_id': 1558650100, 'nickname': 'Xx.', 'card': '总部 NuyoahXWX'},
            }}}
    old_client = main.QQ_ADAPTER_RUNTIME.client
    try:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_client(FakeClient())
        hit, info = main.QQ_ADAPTER_RUNTIME.reply_targets_self([{'type': 'reply', 'data': {'id': '-415199637'}}], '2267236706')
        assert hit is False
        assert info['quoted_user_id'] == '1558650100', info
    finally:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_client(old_client)


def test_provider_reply_lookup_preserves_wrapper_and_failure_tolerance() -> None:
    main = _load_main()
    old_client = main.QQ_ADAPTER_RUNTIME.client
    responses = [
        {'body': {'data': {'user_id': 2267236706, 'sender': {'nickname': 'Alyx'}}}},
        {'data': {'user_id': 2267236706, 'sender': {'nickname': 'Alyx'}}},
        {'body': {'message': {'sender_id': 2267236706, 'sender': {'nickname': 'Alyx'}}}},
    ]
    try:
        for response in responses:
            main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_client(type('FakeClient', (), {
                'get_msg': lambda _self, _message_id, response=response: response,
            })())
            hit, info = main.QQ_ADAPTER_RUNTIME.reply_targets_self([{'type': 'reply', 'data': {'id': '7'}}], '2267236706')
            assert hit is True, (response, info)
            assert info['ok'] is True

        calls: list[str] = []
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_client(type('FakeClient', (), {
            'get_msg': lambda _self, message_id: calls.append(str(message_id)) or (_ for _ in ()).throw(RuntimeError('offline')),
        })())
        hit, info = main.QQ_ADAPTER_RUNTIME.reply_targets_self([{'type': 'reply', 'data': {'id': '8'}}], '2267236706')
        assert hit is False and info['error_type'] == 'RuntimeError'
        hit, info = main.QQ_ADAPTER_RUNTIME.reply_targets_self([{'type': 'reply', 'data': {'id': 'not-numeric'}}], '2267236706')
        assert hit is False and info == {}
        assert calls == ['8']
    finally:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_client(old_client)


def test_main_has_no_provider_reply_lookup_helper() -> None:
    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    assert 'def _message_replies_to_bot' not in source
    assert 'def _extract_reply_segment_id' not in source
    assert '.client.get_msg(' not in source
    assert 'QQ_ADAPTER_RUNTIME.reply_targets_self(' in source



if __name__ == '__main__':
    test_reply_to_bot_enters_main_route_without_cq_at_self()
    test_reply_to_non_bot_does_not_become_bot_mention()
    test_provider_reply_lookup_preserves_wrapper_and_failure_tolerance()
    test_main_has_no_provider_reply_lookup_helper()
    print('OK: reply-to-bot mention routing verified')
