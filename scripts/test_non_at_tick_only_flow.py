#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path
from plugins.interaction_trigger.plugin import classify_conversation_trigger

from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[1]


def _load_main():
    spec = importlib.util.spec_from_file_location('alyx_main_non_at_tick_test', ROOT / 'app' / 'main.py')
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
        'guarded': main._run_adapter_turn_guarded,
        'audit': main.audit,
    }
    try:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False)
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(lambda _self_id: (True, '', {'generation': 1}))
        main.group_message_access_decision = lambda _group_id: (True, '')
        main.plugin_runtime = lambda: type('Runtime', (), {
            'resolve_configured_router_capability': lambda _self, _name, payload: classify_conversation_trigger(payload),
            'dispatch_configured_admitted_message_observers': lambda _self, action, payload: captured.append({'action': action, 'payload': payload}) or 1,
            'dispatch_configured_admitted_message_ingress_gates': lambda _self, _event: None,
            'dispatch_configured_post_normalization_message_gate': lambda _self, _gate, _payload: None,
            'resolve_configured_admitted_message_ingress_router': lambda _self, _payload: None,
        })()
        main._run_adapter_turn_guarded = lambda *args, **kwargs: dispatched.append((args, kwargs))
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
        assert len(captured) == 1 and captured[0]['action'] == 'observed-group-message'
        assert dispatched == [], 'ordinary non-@ ingress must never create an immediate QQMA route'
    finally:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(originals['auth'])
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(originals['validate'])
        main.group_message_access_decision = originals['group_gate']
        main.plugin_runtime = originals['runtime']
        main._run_adapter_turn_guarded = originals['guarded']
        main.audit = originals['audit']


def test_handled_non_at_plugin_command_is_observed_before_delivery() -> None:
    main = _load_main()
    captured: list[dict] = []
    sent: list[str] = []
    originals = {
        'auth': main.QQ_ADAPTER_RUNTIME.auth.enabled,
        'validate': main.QQ_ADAPTER_RUNTIME.validate_inbound_account,
        'group_gate': main.group_message_access_decision,
        'runtime': main.plugin_runtime,
        'session': main.handle_qqma_session_control,
        'send_group_text': main.send_group_text,
        'send_group_reply': main.send_group_reply,
        'audit': main.audit,
    }
    try:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False)
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(lambda _self_id: (True, '', {'generation': 1}))
        main.group_message_access_decision = lambda _group_id: (True, '')
        main.plugin_runtime = lambda: type('Runtime', (), {
            'resolve_configured_router_capability': lambda _self, _name, payload: classify_conversation_trigger(payload),
            'dispatch_configured_admitted_message_observers': lambda _self, action, payload: captured.append({'action': action, 'payload': payload}) or 1,
            'dispatch_configured_admitted_message_ingress_gates': lambda _self, _event: None,
            'dispatch_configured_post_normalization_message_gate': lambda _self, _gate, _payload: None,
            'resolve_configured_admitted_message_ingress_router': lambda _self, _payload: {
                'plugin': 'non_at_business',
                'reply': '农场已打开',
                'delivery': {'mode': 'group_reply', 'source': 'farm'},
            },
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
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'message', 'message_type': 'group', 'group_id': 111840729,
            'user_id': 534612161, 'self_id': 2267236706, 'message_id': f'farm-{time.time_ns()}',
            'time': int(time.time()), 'raw_message': '我的农场',
            'message': [{'type': 'text', 'data': {'text': '我的农场'}}],
            'sender': {'nickname': 'Leon', 'card': 'Leon', 'role': 'owner'},
        })
        assert response.json()['handled'] is True
        assert len(captured) == 1
        assert captured[0]['payload']['raw_text'] == '我的农场'
        assert sent == ['已重置', '农场已打开']
    finally:
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(originals['auth'])
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(originals['validate'])
        main.group_message_access_decision = originals['group_gate']
        main.plugin_runtime = originals['runtime']
        main.handle_qqma_session_control = originals['session']
        main.send_group_text = originals['send_group_text']
        main.send_group_reply = originals['send_group_reply']
        main.audit = originals['audit']


def test_native_session_control_survives_missing_trigger_plugin(monkeypatch) -> None:
    main = _load_main()
    main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False).with_inbound_account_validator(lambda _self_id: (True, '', {'generation': 1}))
    monkeypatch.setattr(main, 'group_message_access_decision', lambda _group_id: (True, ''))
    monkeypatch.setattr(main, 'audit', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(main, 'handle_qqma_session_control', lambda **kwargs: {'outcome': 'handled', 'reply': 'ok'} if kwargs['content'] == '/new' else None)
    sent = []
    monkeypatch.setattr(main, 'send_group_text', lambda _gid, text, **_kwargs: sent.append(text))
    monkeypatch.setattr(main, 'plugin_runtime', lambda: type('Runtime', (), {
        'dispatch_configured_admitted_message_ingress_gates': lambda _self, _event: None,
        'resolve_configured_router_capability': lambda _self, _name, _payload: None,
    })())
    event = {'post_type': 'message', 'message_type': 'group', 'group_id': 111840729,
             'user_id': 534612161, 'self_id': 2267236706, 'time': int(time.time()),
             'message_id': f'session-{time.time_ns()}', 'raw_message': '/new',
             'message': [{'type': 'text', 'data': {'text': '/new'}}]}
    response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json=event)
    assert response.status_code == 200 and response.json()['reason'] == 'qqma_session_control'
    assert sent == ['ok']
    event.update(message_id=f'chat-{time.time_ns()}', raw_message='ordinary', message=[{'type': 'text', 'data': {'text': 'ordinary'}}])
    response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json=event)
    assert response.status_code == 503 and response.json()['reason'] == 'conversation_trigger_unavailable'


if __name__ == '__main__':
    test_webhook_non_at_records_memory_without_immediate_qqma_dispatch()
    test_handled_non_at_session_and_plugin_commands_skip_observation_capture()
    print('OK: non-@ webhook remains tick-owned')
