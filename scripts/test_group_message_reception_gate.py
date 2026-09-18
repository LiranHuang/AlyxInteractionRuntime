#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE_ROOT = ROOT / 'qq_agent_service'
for path in (str(ROOT), str(SERVICE_ROOT)):
    while path in sys.path:
        sys.path.remove(path)
sys.path.insert(0, str(SERVICE_ROOT))
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
import yaml
import app as qqagent_app

assert str(Path(qqagent_app.__file__).resolve()).startswith(str((ROOT / 'app').resolve()))


def _load_main():
    module_name = 'qqa_app_main_for_group_reception_test'
    spec = importlib.util.spec_from_file_location(module_name, ROOT / 'app' / 'main.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def test_group_message_reception_gate_uses_allowed_groups_as_single_entry_list() -> None:
    main = _load_main()
    old_load = main.load_runtime_config
    try:
        main.load_runtime_config = lambda: {
            'acl': {'allowed_groups': ['1072756612', '766842021']},
            'groups': {
                'registry': {
                    '1072756612': {'enabled': True, 'features': {'chat': True}},
                    '766842021': {'enabled': False, 'features': {'chat': True}},
                }
            },
        }
        assert main._group_message_reception_gate('1072756612') == (True, '')
        assert main._group_message_reception_gate('766842021') == (True, '')
        assert main._group_message_reception_gate('1051881741') == (False, 'group_not_allowed')
    finally:
        main.load_runtime_config = old_load


def test_acl_mirrors_exclude_removed_group_and_match() -> None:
    configs = [
        yaml.safe_load((ROOT / 'config' / 'qqagent.yaml').read_text()),
        yaml.safe_load((SERVICE_ROOT / 'config' / 'config.yaml').read_text()),
    ]
    allowed_lists = [config['acl']['allowed_groups'] for config in configs]
    assert allowed_lists[0] == allowed_lists[1]
    assert '1138387946' not in {str(group_id) for group_id in allowed_lists[0]}


def test_removed_group_is_rejected_before_capture_and_allowed_group_passes() -> None:
    main = _load_main()
    old_load = main.load_runtime_config
    try:
        main.load_runtime_config = lambda: {'acl': {'allowed_groups': ['1072756612']}}
        assert main._group_message_reception_gate('1138387946') == (False, 'group_not_allowed')
        assert main._group_message_reception_gate('1072756612') == (True, '')
    finally:
        main.load_runtime_config = old_load


def test_webhook_denies_group_missing_from_allowed_groups_before_raw_message_route() -> None:
    main = _load_main()
    logs: list[tuple[str, dict]] = []
    old_load = main.load_runtime_config
    old_audit = main.audit
    old_auth_enabled = main.NAPCAT_CFG['napcat']['auth']['enabled']
    try:
        main.load_runtime_config = lambda: {
            'acl': {'allowed_groups': ['1072756612']},
            'groups': {
                'registry': {
                    '1072756612': {'enabled': True, 'features': {'chat': True}},
                    '766842021': {'enabled': True, 'features': {'chat': True}},
                }
            },
        }
        main.audit = lambda event_type, payload=None, **kwargs: logs.append((str(event_type), dict(payload or kwargs or {})))
        main.NAPCAT_CFG['napcat']['auth']['enabled'] = False
        response = TestClient(main.app).post('/api/v1/webhooks/napcat', json={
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
        assert 'inbound_napcat_raw' not in event_types, event_types
        assert 'inbound_napcat_envelope' not in event_types, event_types
    finally:
        main.load_runtime_config = old_load
        main.audit = old_audit
        main.NAPCAT_CFG['napcat']['auth']['enabled'] = old_auth_enabled


if __name__ == '__main__':
    test_group_message_reception_gate_uses_allowed_groups_as_single_entry_list()
    test_webhook_denies_group_missing_from_allowed_groups_before_raw_message_route()
    print('OK: group message reception gate verified')
