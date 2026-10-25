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
        'auth': main.SNOWLUMA_CFG['snowluma']['auth']['enabled'],
        'validate': main.validate_snowluma_inbound_account,
        'group_gate': main.group_message_access_decision,
        'capture': main._capture_group_memory,
        'guarded': main._process_snowluma_message_guarded,
        'moderation': main._moderation_group_recall_policy,
        'wotb_priority': main._wotb_priority_handle,
        'team_due': main._process_team_match_due_tasks,
        'wotb_gate': main._wotb_gate_for_non_at_injection_command,
        'non_at': main._non_at_business_handle_decision,
        'team_hit': main._team_match_keyword_hit,
        'audit': main.audit,
    }
    try:
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = False
        main.validate_snowluma_inbound_account = lambda _self_id: (True, '', {'generation': 1})
        main.group_message_access_decision = lambda _group_id: (True, '')
        main._capture_group_memory = lambda *args, **kwargs: captured.append({'args': args, 'kwargs': kwargs}) or True
        main._process_snowluma_message_guarded = lambda *args, **kwargs: dispatched.append((args, kwargs))
        main._moderation_group_recall_policy = lambda _payload: None
        main._wotb_priority_handle = lambda *_args: None
        main._process_team_match_due_tasks = lambda _context: None
        main._wotb_gate_for_non_at_injection_command = lambda *_args: None
        main._non_at_business_handle_decision = lambda *_args: None
        main._team_match_keyword_hit = lambda *_args: False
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
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = originals['auth']
        main.validate_snowluma_inbound_account = originals['validate']
        main.group_message_access_decision = originals['group_gate']
        main._capture_group_memory = originals['capture']
        main._process_snowluma_message_guarded = originals['guarded']
        main._moderation_group_recall_policy = originals['moderation']
        main._wotb_priority_handle = originals['wotb_priority']
        main._process_team_match_due_tasks = originals['team_due']
        main._wotb_gate_for_non_at_injection_command = originals['wotb_gate']
        main._non_at_business_handle_decision = originals['non_at']
        main._team_match_keyword_hit = originals['team_hit']
        main.audit = originals['audit']


if __name__ == '__main__':
    test_webhook_non_at_records_memory_without_immediate_qqma_dispatch()
    print('OK: non-@ webhook remains tick-owned')
