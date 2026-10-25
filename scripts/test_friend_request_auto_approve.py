#!/usr/bin/env python3
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE_ROOT = ROOT / 'qq_agent_service'
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient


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
    router = importlib.import_module('qq_agent_service.app.router')

    def test_friend_request_webhook_auto_approves() -> None:
        calls: list[tuple[str, bool, str]] = []
        logs: list[tuple[str, dict]] = []

        class Client:
            def set_friend_add_request(self, flag: str, approve: bool = True, remark: str = '') -> dict:
                calls.append((str(flag), bool(approve), str(remark)))
                return {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}

        old_get = m.get_snowluma_client
        old_audit = m.audit
        old_auth_enabled = m.SNOWLUMA_CFG['snowluma']['auth']['enabled']
        try:
            m.get_snowluma_client = lambda: Client()
            m.audit = lambda event_type, payload=None, **kwargs: logs.append((str(event_type), dict(payload or kwargs or {})))
            m.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = False
            client = TestClient(m.app)
            response = client.post('/api/v1/webhooks/snowluma', json={
                'post_type': 'request',
                'request_type': 'friend',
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
            event_types = [event_type for event_type, _payload in logs]
            assert 'friend_request_auto_approve_started' in event_types, event_types
            assert 'friend_request_auto_approve_response' in event_types, event_types
            started = [payload for event_type, payload in logs if event_type == 'friend_request_auto_approve_started'][0]
            assert started['source'] == 'webhook', started
            assert started['verification_preview'] == '申请添加好友', started
            assert started['verification_empty'] is False, started
            assert 'inbound_snowluma_system_event_ignored' not in event_types, event_types
        finally:
            m.get_snowluma_client = old_get
            m.audit = old_audit
            m.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = old_auth_enabled

    def test_friend_request_webhook_empty_verification_still_auto_approves() -> None:
        calls: list[tuple[str, bool, str]] = []
        logs: list[tuple[str, dict]] = []

        class Client:
            def set_friend_add_request(self, flag: str, approve: bool = True, remark: str = '') -> dict:
                calls.append((str(flag), bool(approve), str(remark)))
                return {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}

        old_get = m.get_snowluma_client
        old_audit = m.audit
        old_auth_enabled = m.SNOWLUMA_CFG['snowluma']['auth']['enabled']
        try:
            m.get_snowluma_client = lambda: Client()
            m.audit = lambda event_type, payload=None, **kwargs: logs.append((str(event_type), dict(payload or kwargs or {})))
            m.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = False
            client = TestClient(m.app)
            response = client.post('/api/v1/webhooks/snowluma', json={
                'post_type': 'request',
                'request_type': 'friend',
                'sub_type': 'add',
                'user_id': 123456789,
                'flag': 'friend-flag-empty',
                'comment': '',
            })
            assert response.status_code == 200, response.text
            body = response.json()
            assert body['status'] == 'approved', body
            assert calls == [('friend-flag-empty', True, '')], calls
            started = [payload for event_type, payload in logs if event_type == 'friend_request_auto_approve_started'][0]
            assert started['verification_preview'] == '', started
            assert started['verification_empty'] is True, started
        finally:
            m.get_snowluma_client = old_get
            m.audit = old_audit
            m.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = old_auth_enabled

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

        old_get = m.get_snowluma_client
        old_audit = m.audit
        try:
            m.get_snowluma_client = lambda: Client()
            m.audit = lambda event_type, payload=None, **kwargs: logs.append((str(event_type), dict(payload or kwargs or {})))
            result = m.poll_snowluma_doubt_friend_requests_once()
            assert result == {'ok': True, 'polled': 2, 'handled': 2, 'skipped': 0}, result
            assert calls == [('doubt-flag-1', True), ('doubt-flag-empty', True)], calls
            started = [payload for event_type, payload in logs if event_type == 'friend_request_auto_approve_started']
            assert [payload['verification_preview'] for payload in started] == ['我是Leon', ''], started
            assert [payload['verification_empty'] for payload in started] == [False, True], started
            assert all(payload['source'] == 'doubt_poll' for payload in started), started
        finally:
            m.get_snowluma_client = old_get
            m.audit = old_audit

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
    test_case('doubt_friend_request_poll_reads_verification_and_auto_approves_empty_too', test_doubt_friend_request_poll_reads_verification_and_auto_approves_empty_too)
    test_case('new_friend_private_message_gets_main_menu', test_new_friend_private_message_gets_main_menu)
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
