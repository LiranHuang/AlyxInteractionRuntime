#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[1]


def _load_main():
    spec = importlib.util.spec_from_file_location('qqa_main_non_at_tick_test', ROOT / 'app' / 'main.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_webhook_non_at_records_memory_without_immediate_qqma_dispatch() -> None:
    main = _load_main()
    captured: list[dict] = []
    dispatched: list[tuple] = []
    originals = {
        'auth': main.QQ_ADAPTER_RUNTIME.auth.enabled,
        'validate': main.QQ_ADAPTER_RUNTIME.validate_inbound_account,
        'group_gate': main.group_message_access_decision,
        'runtime': main.plugin_runtime,
        'guarded': main._process_snowluma_message_guarded,
        'non_at_ingress': main._non_at_business_ingress_decision,
        'audit': main.audit,
    }
    try:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False)
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(lambda _self_id: (True, '', {'generation': 1}))
        main.group_message_access_decision = lambda _group_id: (True, '')
        main.plugin_runtime = lambda: type('Runtime', (), {
            'dispatch_configured_admitted_message_action': lambda _self, action, payload: captured.append({'action': action, 'payload': payload}) or True,
            'dispatch_configured_admitted_message_ingress_gates': lambda _self, _event: None,
            'dispatch_configured_post_normalization_message_gate': lambda _self, _gate, _payload: None,
        })()
        main._process_snowluma_message_guarded = lambda *args, **kwargs: dispatched.append((args, kwargs))
        main._non_at_business_ingress_decision = lambda *_args, **_kwargs: None
        main.audit = lambda *_args, **_kwargs: None
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'message', 'message_type': 'group', 'group_id': 111840729,
            'user_id': 534612161, 'self_id': 2267236706,
            'message_id': f'non-at-tick-{time.time_ns()}', 'time': int(time.time()),
            'raw_message': '普通群聊，等待下一轮主动 tick。',
            'message': [{'type': 'text', 'data': {'text': '普通群聊，等待下一轮主动 tick。'}}],
            'sender': {'nickname': 'Leon', 'card': 'Leon', 'role': 'owner'},
        })
        assert response.status_code == 200, response.text
        assert response.json() == {'accepted': True, 'ignored': True, 'reason': 'non_at_tick_owned'}
        assert captured, 'ordinary group traffic must remain available to the proactive memory owner'
        assert dispatched == [], 'ordinary non-@ ingress must never create an immediate QQMA route'
    finally:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(originals['auth'])
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(originals['validate'])
        main.group_message_access_decision = originals['group_gate']
        main.plugin_runtime = originals['runtime']
        main._process_snowluma_message_guarded = originals['guarded']
        main._non_at_business_ingress_decision = originals['non_at_ingress']
        main.audit = originals['audit']


def test_handled_non_at_session_and_plugin_commands_skip_observation_capture() -> None:
    main = _load_main()
    captured: list[dict] = []
    sent: list[str] = []
    originals = {
        'auth': main.QQ_ADAPTER_RUNTIME.auth.enabled,
        'validate': main.QQ_ADAPTER_RUNTIME.validate_inbound_account,
        'group_gate': main.group_message_access_decision,
        'runtime': main.plugin_runtime,
        'session': main.handle_qqma_session_control,
        'non_at_ingress': main._non_at_business_ingress_decision,
        'send_group_text': main.send_group_text,
        'send_group_reply': main.send_group_reply,
        'audit': main.audit,
    }
    try:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False)
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(lambda _self_id: (True, '', {'generation': 1}))
        main.group_message_access_decision = lambda _group_id: (True, '')
        main.plugin_runtime = lambda: type('Runtime', (), {
            'dispatch_configured_admitted_message_action': lambda _self, action, payload: captured.append({'action': action, 'payload': payload}) or True,
            'dispatch_configured_admitted_message_ingress_gates': lambda _self, _event: None,
            'dispatch_configured_post_normalization_message_gate': lambda _self, _gate, _payload: None,
        })()
        main.send_group_text = lambda _group_id, text, **_kwargs: sent.append(text)
        main.send_group_reply = lambda _group_id, text, **_kwargs: sent.append(text)
        main.audit = lambda *_args, **_kwargs: None

        main.handle_qqma_session_control = lambda **_kwargs: {'outcome': 'handled', 'reply': '已重置'}
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'message', 'message_type': 'group', 'group_id': 111840729,
            'user_id': 534612161, 'self_id': 2267236706, 'message_id': f'reset-{time.time_ns()}',
            'time': int(time.time()), 'raw_message': '/reset',
            'message': [{'type': 'text', 'data': {'text': '/reset'}}],
            'sender': {'nickname': 'Leon', 'card': 'Leon', 'role': 'owner'},
        })
        assert response.json()['reason'] == 'qqma_session_control'
        assert captured == []

        main.handle_qqma_session_control = lambda **_kwargs: None
        main._non_at_business_ingress_decision = lambda *_args, **_kwargs: {
            'kind': 'local', 'result': {'handled': True, 'reply': '农场已打开', 'non_at_handler': 'farm'},
        }
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'message', 'message_type': 'group', 'group_id': 111840729,
            'user_id': 534612161, 'self_id': 2267236706, 'message_id': f'farm-{time.time_ns()}',
            'time': int(time.time()), 'raw_message': '我的农场',
            'message': [{'type': 'text', 'data': {'text': '我的农场'}}],
            'sender': {'nickname': 'Leon', 'card': 'Leon', 'role': 'owner'},
        })
        assert response.json()['handled'] is True
        assert captured == []
        assert sent == ['已重置', '农场已打开']
    finally:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(originals['auth'])
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(originals['validate'])
        main.group_message_access_decision = originals['group_gate']
        main.plugin_runtime = originals['runtime']
        main.handle_qqma_session_control = originals['session']
        main._non_at_business_ingress_decision = originals['non_at_ingress']
        main.send_group_text = originals['send_group_text']
        main.send_group_reply = originals['send_group_reply']
        main.audit = originals['audit']


if __name__ == '__main__':
    test_webhook_non_at_records_memory_without_immediate_qqma_dispatch()
    test_handled_non_at_session_and_plugin_commands_skip_observation_capture()
    print('OK: non-@ webhook remains tick-owned')
