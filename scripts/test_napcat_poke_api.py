#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app.napcat_client import NapCatClientService
from qq_agent_service.app import qqma_session_mirror


def test_send_poke_uses_napcat_group_api_when_group_id_present() -> None:
    calls: list[dict] = []
    client = NapCatClientService.__new__(NapCatClientService)
    client.call_api = lambda action, payload, timeout=12: calls.append({'action': action, 'payload': payload, 'timeout': timeout}) or {'ok': True}

    ret = client.send_poke('1002', group_id='1072756612')

    assert ret['ok'] is True
    assert calls == [{
        'action': 'group_poke',
        'payload': {'group_id': 1072756612, 'user_id': 1002},
        'timeout': 5,
    }]


def test_send_poke_uses_napcat_private_api_without_group_id() -> None:
    calls: list[dict] = []
    client = NapCatClientService.__new__(NapCatClientService)
    client.call_api = lambda action, payload, timeout=12: calls.append({'action': action, 'payload': payload, 'timeout': timeout}) or {'ok': True}

    ret = client.send_poke('1002')

    assert ret['ok'] is True
    assert calls == [{
        'action': 'send_poke',
        'payload': {'user_id': 1002},
        'timeout': 5,
    }]


def test_mirror_group_poke_calls_napcat_group_poke_path() -> None:
    calls: list[dict] = []

    class FakeClient:
        def send_poke(self, user_id, group_id=None):
            calls.append({'user_id': user_id, 'group_id': group_id})
            return {'ok': True, 'status_code': 200}

    old = qqma_session_mirror.get_napcat_client
    try:
        qqma_session_mirror.get_napcat_client = lambda: FakeClient()
        ret = qqma_session_mirror._send_group_poke('1072756612', '1002', route_key='r1', session_id='s1', output_id='o1')
    finally:
        qqma_session_mirror.get_napcat_client = old

    assert ret['success'] is True
    assert calls == [{'user_id': '1002', 'group_id': '1072756612'}]


if __name__ == '__main__':
    test_send_poke_uses_napcat_group_api_when_group_id_present()
    test_send_poke_uses_napcat_private_api_without_group_id()
    test_mirror_group_poke_calls_napcat_group_poke_path()
    print('OK: NapCat poke API verified')
