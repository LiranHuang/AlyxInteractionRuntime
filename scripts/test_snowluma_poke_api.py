#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (str(ROOT), str(ROOT / 'qq_agent_service')):
    while path in sys.path:
        sys.path.remove(path)
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / 'qq_agent_service'))

from fastapi.testclient import TestClient
from qqa_plugin_sdk import PluginContext, PluginServices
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


def _install_moderation_poke_dispatch(main):
    from plugins.moderation.plugin import ModerationPlugin

    plugin = ModerationPlugin()
    original_dispatch = main._dispatch_named_plugin
    main._dispatch_named_plugin = lambda name, content, extras: (
        plugin.on_message(PluginContext.from_legacy(content, extras)).to_legacy() if name == 'moderation' else None
    )
    return original_dispatch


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
    from plugins.moderation import actions
    calls: list[dict] = []

    class FakeClient:
        def send_poke(self, user_id, group_id=None):
            calls.append({'user_id': user_id, 'group_id': group_id})
            return {'ok': True, 'status_code': 200}

    old_get_client = actions.get_snowluma_client
    old_dispatch = _install_moderation_poke_dispatch(main)
    old_load = main.load_runtime_config
    old_auth_enabled = main.SNOWLUMA_CFG['snowluma']['auth']['enabled']
    try:
        actions.get_snowluma_client = lambda: FakeClient()
        main.load_runtime_config = lambda: {'acl': {'allowed_groups': ['1072756612']}}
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
        actions.get_snowluma_client = old_get_client
        main._dispatch_named_plugin = old_dispatch
        main.load_runtime_config = old_load
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = old_auth_enabled

    assert response.status_code == 200, response.text
    assert response.json() == {'accepted': True, 'handled': True, 'action': 'reply_poke', 'success': True}
    assert calls == [{'user_id': '534612161', 'group_id': '1072756612'}]


def test_webhook_uses_operator_id_as_poke_actor_when_present() -> None:
    main = _load_runtime_main()
    from plugins.moderation import actions
    calls: list[dict] = []

    class FakeClient:
        def send_poke(self, user_id, group_id=None):
            calls.append({'user_id': user_id, 'group_id': group_id})
            return {'ok': True, 'status_code': 200}

    old_get_client = actions.get_snowluma_client
    old_dispatch = _install_moderation_poke_dispatch(main)
    old_load = main.load_runtime_config
    old_auth_enabled = main.SNOWLUMA_CFG['snowluma']['auth']['enabled']
    try:
        actions.get_snowluma_client = lambda: FakeClient()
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
        actions.get_snowluma_client = old_get_client
        main._dispatch_named_plugin = old_dispatch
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
    from plugins.moderation import actions
    calls: list[dict] = []

    class FakeClient:
        def send_poke(self, user_id, group_id=None):
            calls.append({'user_id': user_id, 'group_id': group_id})
            return {'ok': True, 'status_code': 200}

    old_get_client = actions.get_snowluma_client
    old_dispatch = _install_moderation_poke_dispatch(main)
    old_auth_enabled = main.SNOWLUMA_CFG['snowluma']['auth']['enabled']
    try:
        actions.get_snowluma_client = lambda: FakeClient()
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
        actions.get_snowluma_client = old_get_client
        main._dispatch_named_plugin = old_dispatch
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = old_auth_enabled

    assert response.status_code == 200, response.text
    assert response.json() == {'accepted': True, 'handled': True, 'action': 'reply_poke', 'success': True}
    assert calls == [{'user_id': '534612161', 'group_id': None}]


def test_webhook_poke_plugin_unavailable_never_falls_back_to_direct_send() -> None:
    main = _load_runtime_main()
    calls: list[dict] = []
    original_dispatch = main._dispatch_named_plugin
    old_auth_enabled = main.SNOWLUMA_CFG['snowluma']['auth']['enabled']
    try:
        main._dispatch_named_plugin = lambda *_args, **_kwargs: None
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = False
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'notice', 'notice_type': 'notify', 'sub_type': 'poke',
            'self_id': '2267236706', 'user_id': '534612161', 'target_id': '2267236706',
        })
    finally:
        main._dispatch_named_plugin = original_dispatch
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = old_auth_enabled

    assert response.status_code == 503, response.text
    assert response.json() == {'accepted': True, 'handled': False, 'reason': 'moderation_plugin_unavailable'}
    assert calls == []


def test_webhook_poke_remote_rejection_is_processed_failure() -> None:
    main = _load_runtime_main()
    from plugins.moderation import actions
    calls: list[dict] = []

    class FakeClient:
        def send_poke(self, user_id, group_id=None):
            calls.append({'user_id': user_id, 'group_id': group_id})
            return {'ok': False, 'status_code': 403}

    old_get_client = actions.get_snowluma_client
    old_dispatch = _install_moderation_poke_dispatch(main)
    old_auth_enabled = main.SNOWLUMA_CFG['snowluma']['auth']['enabled']
    try:
        actions.get_snowluma_client = lambda: FakeClient()
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = False
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'notice', 'notice_type': 'notify', 'sub_type': 'poke',
            'self_id': '2267236706', 'user_id': '534612161', 'target_id': '2267236706',
        })
    finally:
        actions.get_snowluma_client = old_get_client
        main._dispatch_named_plugin = old_dispatch
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = old_auth_enabled

    assert response.status_code == 200, response.text
    assert response.json() == {'accepted': True, 'handled': True, 'action': 'reply_poke', 'success': False}
    assert calls == [{'user_id': '534612161', 'group_id': None}]


def test_webhook_poke_dry_run_preserves_identity_and_suppresses_send() -> None:
    main = _load_runtime_main()
    from plugins.moderation import actions
    calls: list[dict] = []

    class FakeClient:
        def send_poke(self, user_id, group_id=None):
            calls.append({'user_id': user_id, 'group_id': group_id})
            return {'ok': True}

    old_get_client = actions.get_snowluma_client
    old_dispatch = _install_moderation_poke_dispatch(main)
    old_load = main.load_runtime_config
    old_dry_run = main.staging_outbound_dry_run
    old_auth_enabled = main.SNOWLUMA_CFG['snowluma']['auth']['enabled']
    try:
        actions.get_snowluma_client = lambda: FakeClient()
        main.load_runtime_config = lambda: {'acl': {'allowed_groups': ['1072756612']}}
        main.staging_outbound_dry_run = lambda: True
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = False
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'notice', 'notice_type': 'notify', 'sub_type': 'poke', 'self_id': '2267236706',
            'group_id': '1072756612', 'user_id': '534612161', 'target_id': '2267236706',
        })
    finally:
        actions.get_snowluma_client = old_get_client
        main._dispatch_named_plugin = old_dispatch
        main.load_runtime_config = old_load
        main.staging_outbound_dry_run = old_dry_run
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = old_auth_enabled

    assert response.status_code == 200, response.text
    assert response.json() == {
        'accepted': True, 'handled': True, 'dry_run': True, 'action': 'reply_poke',
        'group_id': '1072756612', 'user_id': '534612161',
    }
    assert calls == []


def test_moderation_poke_audit_preserves_remote_failure_details() -> None:
    from plugins.moderation import actions
    from plugins.moderation.plugin import ModerationPlugin, USER_POKE_REPLY_OPERATION

    audits: list[tuple[str, dict]] = []

    class FakeClient:
        def send_poke(self, _user_id, group_id=None):
            assert group_id == '1072756612'
            return {'ok': False, 'status_code': 403, 'error': 'request rejected'}

    old_get_client = actions.get_snowluma_client
    try:
        actions.get_snowluma_client = lambda: FakeClient()
        plugin = ModerationPlugin(services=PluginServices(logger=lambda event, payload: audits.append((event, payload))))
        result = plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': USER_POKE_REPLY_OPERATION,
            '_qqa_internal_payload': {'group_id': '1072756612', 'user_id': '534612161', 'dry_run': False},
        })).to_legacy()
    finally:
        actions.get_snowluma_client = old_get_client

    assert isinstance(result, dict) and result['decision']['result'] == {'handled': True, 'action': 'reply_poke', 'success': False}
    assert ('inbound_user_poke_reply_failed', {
        'group_id': '1072756612', 'user_id': '534612161', 'error_type': 'api_failed',
        'status_code': 403, 'error': 'request rejected',
    }) in audits


if __name__ == '__main__':
    test_send_poke_uses_snowluma_group_api_when_group_id_present()
    test_send_poke_uses_snowluma_private_api_without_group_id()
    test_mirror_group_poke_calls_snowluma_group_poke_path()
    test_webhook_replies_to_group_poke_targeting_self()
    test_webhook_uses_operator_id_as_poke_actor_when_present()
    test_webhook_ignores_poke_not_targeting_self()
    test_webhook_replies_to_private_poke_targeting_self()
    test_webhook_poke_plugin_unavailable_never_falls_back_to_direct_send()
    test_webhook_poke_remote_rejection_is_processed_failure()
    test_webhook_poke_dry_run_preserves_identity_and_suppresses_send()
    test_moderation_poke_audit_preserves_remote_failure_details()
    print('OK: Snowluma poke API verified')
