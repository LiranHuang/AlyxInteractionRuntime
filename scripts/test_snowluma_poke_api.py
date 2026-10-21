#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from fastapi.testclient import TestClient
from qq_agent_service.app.snowluma_client import SnowlumaClientService
from qq_agent_service.app import qqma_session_mirror


def _load_runtime_main():
    for path in (str(ROOT), str(ROOT / 'qq_agent_service')):
        while path in sys.path:
            sys.path.remove(path)
    sys.path.insert(0, str(ROOT / 'qq_agent_service'))
    sys.path.insert(0, str(ROOT))
    module_name = 'qqa_app_main_for_poke_test'
    spec = importlib.util.spec_from_file_location(module_name, ROOT / 'app' / 'main.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def test_send_poke_uses_snowluma_group_api_when_group_id_present() -> None:
    calls: list[dict] = []
    client = SnowlumaClientService.__new__(SnowlumaClientService)
    client.call_api = lambda action, payload, timeout=12: calls.append({'action': action, 'payload': payload, 'timeout': timeout}) or {'ok': True}

    ret = client.send_poke('1002', group_id='1072756612')

    assert ret['ok'] is True
    assert calls == [{
        'action': 'group_poke',
        'payload': {'group_id': 1072756612, 'user_id': 1002},
        'timeout': 5,
    }]


def test_send_poke_uses_snowluma_private_api_without_group_id() -> None:
    calls: list[dict] = []
    client = SnowlumaClientService.__new__(SnowlumaClientService)
    client.call_api = lambda action, payload, timeout=12: calls.append({'action': action, 'payload': payload, 'timeout': timeout}) or {'ok': True}

    ret = client.send_poke('1002')

    assert ret['ok'] is True
    assert calls == [{
        'action': 'send_poke',
        'payload': {'user_id': 1002},
        'timeout': 5,
    }]


def test_mirror_group_poke_calls_snowluma_group_poke_path() -> None:
    calls: list[dict] = []

    class FakeClient:
        def send_poke(self, user_id, group_id=None):
            calls.append({'user_id': user_id, 'group_id': group_id})
            return {'ok': True, 'status_code': 200}

    old = qqma_session_mirror.get_snowluma_client
    try:
        qqma_session_mirror.get_snowluma_client = lambda: FakeClient()
        ret = qqma_session_mirror._send_group_poke('1072756612', '1002', route_key='r1', session_id='s1', output_id='o1')
    finally:
        qqma_session_mirror.get_snowluma_client = old

    assert ret['success'] is True
    assert calls == [{'user_id': '1002', 'group_id': '1072756612'}]


def test_webhook_replies_to_group_poke_targeting_self() -> None:
    main = _load_runtime_main()
    calls: list[dict] = []
    logs: list[tuple[str, dict]] = []

    class FakeClient:
        def send_poke(self, user_id, group_id=None):
            calls.append({'user_id': user_id, 'group_id': group_id})
            return {'ok': True, 'status_code': 200}

    old_get_client = main.get_snowluma_client
    old_load = main.load_runtime_config
    old_audit = main.audit
    old_auth_enabled = main.SNOWLUMA_CFG['snowluma']['auth']['enabled']
    try:
        main.get_snowluma_client = lambda: FakeClient()
        main.load_runtime_config = lambda: {'acl': {'allowed_groups': ['1072756612']}}
        main.audit = lambda event_type, payload=None, **kwargs: logs.append((str(event_type), dict(payload or kwargs or {})))
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = False

        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'notice',
            'notice_type': 'notify',
            'sub_type': 'poke',
            'self_id': '2267236706',
            'group_id': '1072756612',
            'user_id': '534612161',
            'target_id': '2267236706',
        })
    finally:
        main.get_snowluma_client = old_get_client
        main.load_runtime_config = old_load
        main.audit = old_audit
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = old_auth_enabled

    assert response.status_code == 200, response.text
    assert response.json() == {'accepted': True, 'handled': True, 'action': 'reply_poke', 'success': True}
    assert calls == [{'user_id': '534612161', 'group_id': '1072756612'}]
    assert any(event_type == 'inbound_user_poke_reply_sent' for event_type, _payload in logs)
    assert not any(event_type == 'inbound_snowluma_system_event_ignored' for event_type, _payload in logs)


def test_webhook_uses_operator_id_as_poke_actor_when_present() -> None:
    main = _load_runtime_main()
    calls: list[dict] = []

    class FakeClient:
        def send_poke(self, user_id, group_id=None):
            calls.append({'user_id': user_id, 'group_id': group_id})
            return {'ok': True, 'status_code': 200}

    old_get_client = main.get_snowluma_client
    old_load = main.load_runtime_config
    old_auth_enabled = main.SNOWLUMA_CFG['snowluma']['auth']['enabled']
    try:
        main.get_snowluma_client = lambda: FakeClient()
        main.load_runtime_config = lambda: {'acl': {'allowed_groups': ['1072756612']}}
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = False

        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'notice',
            'notice_type': 'notify',
            'sub_type': 'poke',
            'self_id': '2267236706',
            'group_id': '1072756612',
            'user_id': '999999999',
            'operator_id': '534612161',
            'target_id': '2267236706',
        })
    finally:
        main.get_snowluma_client = old_get_client
        main.load_runtime_config = old_load
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = old_auth_enabled

    assert response.status_code == 200, response.text
    assert response.json() == {'accepted': True, 'handled': True, 'action': 'reply_poke', 'success': True}
    assert calls == [{'user_id': '534612161', 'group_id': '1072756612'}]


def test_webhook_ignores_poke_not_targeting_self() -> None:
    main = _load_runtime_main()
    calls: list[dict] = []
    old_get_client = main.get_snowluma_client
    old_auth_enabled = main.SNOWLUMA_CFG['snowluma']['auth']['enabled']
    try:
        main.get_snowluma_client = lambda: type('FakeClient', (), {'send_poke': lambda self, user_id, group_id=None: calls.append({'user_id': user_id, 'group_id': group_id}) or {'ok': True}})()
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = False

        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'notice',
            'notice_type': 'notify',
            'sub_type': 'poke',
            'self_id': '2267236706',
            'group_id': '1072756612',
            'user_id': '534612161',
            'target_id': '1002',
        })
    finally:
        main.get_snowluma_client = old_get_client
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = old_auth_enabled

    assert response.status_code == 200, response.text
    assert response.json() == {'accepted': True, 'ignored': True, 'reason': 'notice:notify:poke'}
    assert calls == []


def test_webhook_replies_to_private_poke_targeting_self() -> None:
    main = _load_runtime_main()
    calls: list[dict] = []

    class FakeClient:
        def send_poke(self, user_id, group_id=None):
            calls.append({'user_id': user_id, 'group_id': group_id})
            return {'ok': True, 'status_code': 200}

    old_get_client = main.get_snowluma_client
    old_auth_enabled = main.SNOWLUMA_CFG['snowluma']['auth']['enabled']
    try:
        main.get_snowluma_client = lambda: FakeClient()
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = False

        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'notice',
            'notice_type': 'notify',
            'sub_type': 'poke',
            'self_id': '2267236706',
            'user_id': '534612161',
            'target_id': '2267236706',
        })
    finally:
        main.get_snowluma_client = old_get_client
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = old_auth_enabled

    assert response.status_code == 200, response.text
    assert response.json() == {'accepted': True, 'handled': True, 'action': 'reply_poke', 'success': True}
    assert calls == [{'user_id': '534612161', 'group_id': None}]


if __name__ == '__main__':
    test_send_poke_uses_snowluma_group_api_when_group_id_present()
    test_send_poke_uses_snowluma_private_api_without_group_id()
    test_mirror_group_poke_calls_snowluma_group_poke_path()
    test_webhook_replies_to_group_poke_targeting_self()
    test_webhook_uses_operator_id_as_poke_actor_when_present()
    test_webhook_ignores_poke_not_targeting_self()
    test_webhook_replies_to_private_poke_targeting_self()
    print('OK: Snowluma poke API verified')
