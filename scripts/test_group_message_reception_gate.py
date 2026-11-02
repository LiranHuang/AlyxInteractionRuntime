#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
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
import app as alyx_app
from alyx_interaction_runtime.app import config_service, outbound_service
from alyx_interaction_runtime.app.config_service import group_message_access_decision, load_runtime_config, private_message_access_decision

assert str(Path(alyx_app.__file__).resolve()).startswith(str((ROOT / 'app').resolve()))


def _load_main():
    module_name = 'alyx_app_main_for_group_reception_test'
    spec = importlib.util.spec_from_file_location(module_name, ROOT / 'app' / 'main.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def test_group_message_access_uses_allowed_groups_as_single_ingress_egress_list() -> None:
    old_load = config_service.load_runtime_config
    try:
        config_service.load_runtime_config = lambda: {
            'acl': {'allowed_groups': ['1072756612', '766842021']},
            'groups': {
                'registry': {
                    '1072756612': {'enabled': True, 'features': {'chat': True}},
                    '766842021': {'enabled': False, 'features': {'chat': True}},
                }
            },
        }
        assert group_message_access_decision('1072756612') == (True, '')
        assert group_message_access_decision('766842021') == (True, '')
        assert group_message_access_decision('1051881741') == (False, 'group_not_allowed')
    finally:
        config_service.load_runtime_config = old_load


def test_canonical_acl_includes_arc_group() -> None:
    config = load_runtime_config()
    allowed_groups = config['acl']['allowed_groups']
    assert '1138387946' in {str(group_id) for group_id in allowed_groups}
    assert group_message_access_decision('1138387946') == (True, '')


def test_unlisted_group_is_rejected_before_capture_and_allowed_group_passes() -> None:
    old_load = config_service.load_runtime_config
    try:
        config_service.load_runtime_config = lambda: {'acl': {'allowed_groups': ['1072756612']}}
        assert group_message_access_decision('1138387947') == (False, 'group_not_allowed')
        assert group_message_access_decision('1072756612') == (True, '')
    finally:
        config_service.load_runtime_config = old_load


def test_private_message_access_is_instance_wide_and_fail_closed_on_invalid_config() -> None:
    old_load = config_service.load_runtime_config
    try:
        config_service.load_runtime_config = lambda: {'acl': {}}
        assert private_message_access_decision() == (True, '')
        config_service.load_runtime_config = lambda: {'acl': {'private_messages_enabled': False}}
        assert private_message_access_decision() == (False, 'private_messages_disabled')
        config_service.load_runtime_config = lambda: {'acl': {'private_messages_enabled': 'false'}}
        assert private_message_access_decision() == (False, 'private_messages_config_invalid')
    finally:
        config_service.load_runtime_config = old_load


def test_group_outbound_uses_the_same_allowed_groups_decision() -> None:
    calls: list[tuple[str, str]] = []

    class FakeTransport:
        def send_group_msg(self, group_id, message, **_kwargs):
            calls.append((str(group_id), str(message)))
            return {'ok': True, 'status_code': 200, 'body': {'data': {'message_id': 'outbound-1'}}, 'duration_ms': 1}

        def send_group_segments(self, group_id, segments, **_kwargs):
            calls.append((str(group_id), '[segments]'))
            return {'ok': True, 'status_code': 200, 'body': {'data': {'message_id': 'outbound-2'}}, 'duration_ms': 1}

    old_load = config_service.load_runtime_config
    old_transport = outbound_service._outbound_message_transport
    old_write_memory = outbound_service._write_group_outbound_memory
    old_audit = outbound_service.audit
    try:
        config_service.load_runtime_config = lambda: {
            'acl': {'allowed_groups': ['1051881741']},
            'groups': {'registry': {}},
        }
        outbound_service._outbound_message_transport = lambda *_args, **_kwargs: ('snowluma', FakeTransport())
        outbound_service._write_group_outbound_memory = lambda *_args, **_kwargs: None
        outbound_service.audit = lambda *_args, **_kwargs: None

        allowed = outbound_service.send_group_text('1051881741', '名单内消息', source='unit_group_access')
        denied_text = outbound_service.send_group_text('894271601', '名单外消息', source='unit_group_access')
        denied_segments = outbound_service.send_group_segments('894271601', [{'type': 'text', 'data': {'text': '名单外消息'}}], source='unit_group_access')

        assert allowed['success'] is True, allowed
        assert calls == [('1051881741', '名单内消息')], calls
        assert denied_text == {'success': False, 'skipped': True, 'reason': 'group_not_allowed', 'delivery_status': 'blocked'}
        assert denied_segments == {'success': False, 'skipped': True, 'reason': 'group_not_allowed', 'delivery_status': 'blocked'}
    finally:
        config_service.load_runtime_config = old_load
        outbound_service._outbound_message_transport = old_transport
        outbound_service._write_group_outbound_memory = old_write_memory
        outbound_service.audit = old_audit




def test_webhook_denies_group_missing_from_allowed_groups_before_raw_message_route() -> None:
    main = _load_main()
    logs: list[tuple[str, dict]] = []
    old_load = config_service.load_runtime_config
    old_audit = main.audit
    old_auth_enabled = main.QQ_ADAPTER_RUNTIME.auth.enabled
    try:
        config_service.load_runtime_config = lambda: {
            'acl': {'allowed_groups': ['1072756612']},
            'groups': {
                'registry': {
                    '1072756612': {'enabled': True, 'features': {'chat': True}},
                    '766842021': {'enabled': True, 'features': {'chat': True}},
                }
            },
        }
        main.audit = lambda event_type, payload=None, **kwargs: logs.append((str(event_type), dict(payload or kwargs or {})))
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False)
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'message',
            'message_type': 'group',
            'self_id': str(main.BRIDGE_CFG.get('trigger', {}).get('self_id') or ''),
            'group_id': '766842021',
            'user_id': '534612161',
            'message_id': 'unit-disabled-group-message',
            'raw_message': '这条不应进入路由',
            'message': [{'type': 'text', 'data': {'text': '这条不应进入路由'}}],
        })
        assert response.status_code == 200, response.text
        assert response.json() == {'accepted': True, 'ignored': True, 'reason': 'group_not_allowed'}
        event_types = [event_type for event_type, _payload in logs]
        assert 'inbound_group_message_reception_denied' in event_types, event_types
        assert 'inbound_snowluma_raw' not in event_types, event_types
        assert 'inbound_snowluma_envelope' not in event_types, event_types
    finally:
        config_service.load_runtime_config = old_load
        main.audit = old_audit
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(old_auth_enabled)


def test_webhook_denies_acl_blacklisted_user_before_any_alyx_route() -> None:
    main = _load_main()
    logs: list[tuple[str, dict]] = []
    old_load = main.load_runtime_config
    old_audit = main.audit
    old_auth_enabled = main.QQ_ADAPTER_RUNTIME.auth.enabled
    old_handle_message = main.handle_message
    try:
        main.load_runtime_config = lambda: {
            'acl': {
                'allowed_groups': ['1072756612'],
                'blocked_user_ids': ['2737433832'],
            },
        }
        main.audit = lambda event_type, payload=None, **kwargs: logs.append((str(event_type), dict(payload or kwargs or {})))
        main.handle_message = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('ACL-blacklisted user must not enter AIR routing'))
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False)
        assert main._message_user_reception_gate('2737433832') == (False, 'user_blacklisted')
        assert main._message_user_reception_gate('2737433833') == (True, '')
        for message_type, group_id in (('group', '1072756612'), ('private', '')):
            response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
                'post_type': 'message',
                'message_type': message_type,
                'self_id': str(main.BRIDGE_CFG.get('trigger', {}).get('self_id') or ''),
                'group_id': group_id,
                'user_id': '2737433832',
                'message_id': f'unit-acl-blacklist-{message_type}',
                'raw_message': '这条不应进入 AIR',
                'message': [{'type': 'text', 'data': {'text': '这条不应进入 AIR'}}],
            })
            assert response.status_code == 200, response.text
            assert response.json() == {'accepted': True, 'ignored': True, 'reason': 'user_blacklisted'}
        event_types = [event_type for event_type, _payload in logs]
        assert event_types.count('inbound_message_user_reception_denied') == 2, event_types
        assert 'inbound_snowluma_raw' not in event_types, event_types
        assert 'inbound_snowluma_envelope' not in event_types, event_types
    finally:
        main.load_runtime_config = old_load
        main.audit = old_audit
        main.handle_message = old_handle_message
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(old_auth_enabled)


def test_private_messages_disabled_stops_ingress_and_private_reply_before_transport() -> None:
    main = _load_main()
    logs: list[tuple[str, dict]] = []
    old_load = config_service.load_runtime_config
    old_audit = main.audit
    old_outbound_audit = outbound_service.audit
    old_auth_enabled = main.QQ_ADAPTER_RUNTIME.auth.enabled
    old_transport = outbound_service._outbound_message_transport
    try:
        config_service.load_runtime_config = lambda: {'acl': {'private_messages_enabled': False}}
        main.audit = lambda event_type, payload=None, **kwargs: logs.append((str(event_type), dict(payload or kwargs or {})))
        outbound_service.audit = lambda event_type, payload=None, **kwargs: logs.append((str(event_type), dict(payload or kwargs or {})))
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False)
        outbound_service._outbound_message_transport = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('disabled private delivery must not reach transport'))

        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'message',
            'message_type': 'private',
            'self_id': str(main.BRIDGE_CFG.get('trigger', {}).get('self_id') or ''),
            'user_id': '534612161',
            'message_id': 'unit-private-disabled',
            'raw_message': '这条不应进入 AIR',
            'message': [{'type': 'text', 'data': {'text': '这条不应进入 AIR'}}],
        })
        assert response.status_code == 200, response.text
        assert response.json() == {'accepted': True, 'ignored': True, 'reason': 'private_messages_disabled'}
        assert outbound_service.send_private_text('534612161', '不应发送', source='unit-private-disabled') == {
            'success': False, 'skipped': True, 'reason': 'private_messages_disabled', 'delivery_status': 'blocked',
        }
        assert outbound_service.send_private_reply('534612161', '不应回复', source='unit-private-disabled') == {
            'success': False, 'skipped': True, 'reason': 'private_messages_disabled', 'delivery_status': 'blocked',
        }
        event_types = [event_type for event_type, _payload in logs]
        assert 'inbound_private_message_reception_denied' in event_types, event_types
        assert 'inbound_snowluma_raw' not in event_types, event_types
        assert event_types.count('outbound_private_message_access_denied') == 2, event_types
    finally:
        config_service.load_runtime_config = old_load
        main.audit = old_audit
        outbound_service.audit = old_outbound_audit
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(old_auth_enabled)
        outbound_service._outbound_message_transport = old_transport
