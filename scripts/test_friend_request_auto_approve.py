#!/usr/bin/env python3
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE_ROOT = ROOT / 'alyx_interaction_runtime'
for path in (str(ROOT), str(SERVICE_ROOT)):
    while path in sys.path:
        sys.path.remove(path)
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(SERVICE_ROOT))

from fastapi.testclient import TestClient
from alyx_plugin_sdk import PluginServices


def run() -> dict:
    out = {'tests_passed': 0, 'tests_failed': 0, 'failed_tests': []}

    def test_case(name, fn):
        try:
            fn()
            out['tests_passed'] += 1
        except Exception as exc:
            out['tests_failed'] += 1
            out['failed_tests'].append({'name': name, 'error': str(exc)})

    m = importlib.import_module('app.main')
    app_framework_bridge = importlib.import_module('alyx_interaction_runtime.app.framework_bridge')
    router = importlib.import_module('alyx_interaction_runtime.app.router')
    join_plugin = importlib.import_module('plugins.join_workflows.plugin')
    poll_module = importlib.import_module('plugins.join_workflows.system_request_poll')

    def test_friend_request_webhook_auto_approves() -> None:
        calls: list[tuple[str, bool, str]] = []
        logs: list[tuple[str, dict]] = []

        class Client:
            def set_friend_add_request(self, flag: str, approve: bool = True, remark: str = '') -> dict:
                calls.append((str(flag), bool(approve), str(remark)))
                return {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}

        old_get = app_framework_bridge.active_qq_adapter_client
        old_audit = m.audit
        old_auth_enabled = m.QQ_ADAPTER_RUNTIME.auth.enabled
        try:
            app_framework_bridge.active_qq_adapter_client = lambda: Client()
            m.audit = lambda event_type, payload=None, **kwargs: logs.append((str(event_type), dict(payload or kwargs or {})))
            m.QQ_ADAPTER_RUNTIME = m.QQ_ADAPTER_RUNTIME.with_auth_enabled(False)
            client = TestClient(m.app)
            response = client.post('/api/v1/webhooks/snowluma', json={
                'post_type': 'request',
                'request_type': 'friend',
                'self_id': '2267236706',
                'sub_type': 'add',
                'user_id': 123456789,
                'flag': 'friend-flag-1',
                'comment': '申请添加好友',
            })
            assert response.status_code == 200, response.text
            body = response.json()
            assert body['accepted'] is True, body
            assert body['handled'] is True, body
            assert body['status'] == 'approved', body
            assert calls == [('friend-flag-1', True, '')], calls
        finally:
            app_framework_bridge.active_qq_adapter_client = old_get
            m.audit = old_audit
            m.QQ_ADAPTER_RUNTIME = m.QQ_ADAPTER_RUNTIME.with_auth_enabled(old_auth_enabled)

    def test_friend_request_webhook_empty_verification_still_auto_approves() -> None:
        calls: list[tuple[str, bool, str]] = []
        logs: list[tuple[str, dict]] = []

        class Client:
            def set_friend_add_request(self, flag: str, approve: bool = True, remark: str = '') -> dict:
                calls.append((str(flag), bool(approve), str(remark)))
                return {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}

        old_get = app_framework_bridge.active_qq_adapter_client
        old_audit = m.audit
        old_auth_enabled = m.QQ_ADAPTER_RUNTIME.auth.enabled
        try:
            app_framework_bridge.active_qq_adapter_client = lambda: Client()
            m.audit = lambda event_type, payload=None, **kwargs: logs.append((str(event_type), dict(payload or kwargs or {})))
            m.QQ_ADAPTER_RUNTIME = m.QQ_ADAPTER_RUNTIME.with_auth_enabled(False)
            client = TestClient(m.app)
            response = client.post('/api/v1/webhooks/snowluma', json={
                'post_type': 'request',
                'request_type': 'friend',
                'self_id': '2267236706',
                'sub_type': 'add',
                'user_id': 123456789,
                'flag': 'friend-flag-empty',
                'comment': '',
            })
            assert response.status_code == 200, response.text
            body = response.json()
            assert body['status'] == 'approved', body
            assert calls == [('friend-flag-empty', True, '')], calls
        finally:
            app_framework_bridge.active_qq_adapter_client = old_get
            m.audit = old_audit
            m.QQ_ADAPTER_RUNTIME = m.QQ_ADAPTER_RUNTIME.with_auth_enabled(old_auth_enabled)

    def test_friend_request_webhook_preserves_remote_rejection_as_processed_failure() -> None:
        calls: list[tuple[str, bool, str]] = []

        class Client:
            def set_friend_add_request(self, flag: str, approve: bool = True, remark: str = '') -> dict:
                calls.append((str(flag), bool(approve), str(remark)))
                return {'ok': False, 'status_code': 403, 'error': 'request expired'}

        old_get = app_framework_bridge.active_qq_adapter_client
        old_auth_enabled = m.QQ_ADAPTER_RUNTIME.auth.enabled
        try:
            app_framework_bridge.active_qq_adapter_client = lambda: Client()
            m.QQ_ADAPTER_RUNTIME = m.QQ_ADAPTER_RUNTIME.with_auth_enabled(False)
            response = TestClient(m.app).post('/api/v1/webhooks/snowluma', json={
                'post_type': 'request', 'request_type': 'friend', 'self_id': '2267236706', 'flag': 'friend-rejected',
            })
            assert response.status_code == 200, response.text
            body = response.json()
            assert body['accepted'] is True and body['handled'] is True and body['status'] == 'failed', body
            assert body['result']['status_code'] == 403, body
            assert calls == [('friend-rejected', True, '')], calls
        finally:
            app_framework_bridge.active_qq_adapter_client = old_get
            m.QQ_ADAPTER_RUNTIME = m.QQ_ADAPTER_RUNTIME.with_auth_enabled(old_auth_enabled)

    def test_doubt_friend_request_poll_reads_verification_and_auto_approves_empty_too() -> None:
        calls: list[tuple[str, bool]] = []
        logs: list[tuple[str, dict]] = []

        class Client:
            def get_doubt_friends_add_request(self, count: int = 20) -> dict:
                assert count == 20, count
                return {
                    'ok': True,
                    'status_code': 200,
                    'body': {
                        'retcode': 0,
                        'data': [
                            {'user_id': 111, 'nickname': '验证用户', 'reason': '我是Leon', 'flag': 'doubt-flag-1'},
                            {'user_id': 222, 'nickname': '空验证用户', 'reason': '', 'flag': 'doubt-flag-empty'},
                        ],
                    },
                }

            def set_doubt_friends_add_request(self, flag: str, approve: bool = True) -> dict:
                calls.append((str(flag), bool(approve)))
                return {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}

        old_get = app_framework_bridge.active_qq_adapter_client
        try:
            app_framework_bridge.active_qq_adapter_client = lambda: Client()
            plugin = join_plugin.JoinWorkflowsPlugin(services=PluginServices(framework=app_framework_bridge.build_framework_bridge(), logger=lambda event, payload: logs.append((str(event), dict(payload)))))
            result = plugin._system_request_poller.poll_doubt_friend_once()
            assert result == {'ok': True, 'polled': 2, 'handled': 2, 'skipped': 0}, result
            assert calls == [('doubt-flag-1', True), ('doubt-flag-empty', True)], calls
        finally:
            app_framework_bridge.active_qq_adapter_client = old_get

    def test_plugin_rejects_invalid_channel_without_external_approval() -> None:
        from alyx_plugin_sdk import PluginContext

        calls: list[str] = []

        class Client:
            def set_friend_add_request(self, *_args, **_kwargs) -> dict:
                calls.append('friend')
                return {'ok': True}

            def set_doubt_friends_add_request(self, *_args, **_kwargs) -> dict:
                calls.append('doubt')
                return {'ok': True}

        old_get = app_framework_bridge.active_qq_adapter_client
        try:
            app_framework_bridge.active_qq_adapter_client = lambda: Client()
            plugin = join_plugin.JoinWorkflowsPlugin(services=PluginServices(framework=app_framework_bridge.build_framework_bridge()))
            result = plugin.on_message(PluginContext(content='', extras={
                '_alyx_internal_operation': join_plugin.JOIN_WORKFLOWS_FRIEND_REQUEST_APPROVAL_OPERATION,
                '_alyx_internal_payload': {'event': {'flag': 'f1'}, 'hook': 'unexpected'},
            })).to_legacy()
            assert result is None, result
            assert calls == [], calls
        finally:
            app_framework_bridge.active_qq_adapter_client = old_get

    def test_main_rejects_malformed_receipts_and_distinguishes_plugin_failure() -> None:
        old_runtime = m.plugin_runtime
        try:
            class MalformedRuntime:
                def dispatch_configured_onebot_inbound_hook_legacy(self, *_args):
                    return {'decision': {'outcome': 'processed'}}

            m.plugin_runtime = lambda: MalformedRuntime()
            response = m._onebot_inbound_hook_response('request.friend', {'flag': 'f1'}, 'qqbot')
            assert response.status_code == 503
            assert response.body == b'{"accepted":true,"handled":false,"reason":"onebot_inbound_hook_unavailable"}'
        finally:
            m.plugin_runtime = old_runtime

    def test_webhook_and_poll_distinguish_plugin_approval_failure() -> None:
        logs: list[tuple[str, dict]] = []
        old_runtime = m.plugin_runtime
        old_audit = m.audit
        old_auth_enabled = m.QQ_ADAPTER_RUNTIME.auth.enabled
        old_poll_get = app_framework_bridge.active_qq_adapter_client
        try:
            class FailedRuntime:
                def dispatch_configured_onebot_inbound_hook_legacy(self, *_args):
                    return {'decision': {
                        'outcome': 'onebot_inbound_hook_response', 'status': 502,
                        'body': {'accepted': True, 'handled': False, 'reason': 'join_workflows_friend_request_approval_failed'},
                    }}

            m.plugin_runtime = lambda: FailedRuntime()
            m.audit = lambda event_type, payload=None, **kwargs: logs.append((str(event_type), dict(payload or kwargs or {})))
            m.QQ_ADAPTER_RUNTIME = m.QQ_ADAPTER_RUNTIME.with_auth_enabled(False)
            response = TestClient(m.app).post('/api/v1/webhooks/snowluma', json={
                'post_type': 'request', 'request_type': 'friend', 'self_id': '2267236706', 'flag': 'friend-fail',
            })
            assert response.status_code == 502, response.text
            assert response.json() == {'accepted': True, 'handled': False, 'reason': 'join_workflows_friend_request_approval_failed'}

            class PollClient:
                def get_doubt_friends_add_request(self, count: int = 20) -> dict:
                    return {'ok': True, 'body': {'data': [{'flag': 'doubt-fail'}]}}

            app_framework_bridge.active_qq_adapter_client = lambda: PollClient()
            plugin = join_plugin.JoinWorkflowsPlugin(services=PluginServices(framework=app_framework_bridge.build_framework_bridge(), logger=lambda event, payload: logs.append((str(event), dict(payload)))))
            plugin.approve_friend_request = lambda _event, _channel: {'outcome': 'failed', 'error': 'RuntimeError:network'}
            assert plugin._system_request_poller.poll_doubt_friend_once() == {'ok': False, 'polled': 1, 'handled': 0, 'skipped': 0}
            assert any(kind == 'friend_request_system_poll_plugin_failed' for kind, _payload in logs), logs
        finally:
            m.plugin_runtime = old_runtime
            m.audit = old_audit
            m.QQ_ADAPTER_RUNTIME = m.QQ_ADAPTER_RUNTIME.with_auth_enabled(old_auth_enabled)
            app_framework_bridge.active_qq_adapter_client = old_poll_get

    def test_new_friend_private_message_gets_main_menu() -> None:
        reply, events = router.handle_message(
            'private',
            '123456789',
            '',
            '你好',
            message_id='new-friend-private-probe',
            debug_skip_rate_limit=True,
            dry_run=True,
        )
        assert '我是Alyx' in reply, reply
        assert '回复数字使用服务' in reply, reply
        event_types = [event.get('event_type') for event in events]
        assert 'private_main_menu_default' in event_types, event_types

    test_case('friend_request_webhook_auto_approves', test_friend_request_webhook_auto_approves)
    test_case('friend_request_webhook_empty_verification_still_auto_approves', test_friend_request_webhook_empty_verification_still_auto_approves)
    test_case('friend_request_webhook_preserves_remote_rejection_as_processed_failure', test_friend_request_webhook_preserves_remote_rejection_as_processed_failure)
    test_case('doubt_friend_request_poll_reads_verification_and_auto_approves_empty_too', test_doubt_friend_request_poll_reads_verification_and_auto_approves_empty_too)
    test_case('plugin_rejects_invalid_channel_without_external_approval', test_plugin_rejects_invalid_channel_without_external_approval)
    test_case('main_rejects_malformed_receipts_and_distinguishes_plugin_failure', test_main_rejects_malformed_receipts_and_distinguishes_plugin_failure)
    test_case('webhook_and_poll_distinguish_plugin_approval_failure', test_webhook_and_poll_distinguish_plugin_approval_failure)
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
