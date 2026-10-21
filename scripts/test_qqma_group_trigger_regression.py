"""Regression replay for Snowluma group @ and reply-to-bot ingress."""
from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE_ROOT = ROOT / 'qq_agent_service'
sys.path[:0] = [str(ROOT), str(SERVICE_ROOT)]
from fastapi.testclient import TestClient


def load_main():
    name = 'qqa_app_main_group_trigger_regression'
    spec = importlib.util.spec_from_file_location(name, ROOT / 'app' / 'main.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def replay(main, event: dict) -> tuple[dict, dict]:
    captured: dict = {}
    old = {
        'auth': main.SNOWLUMA_CFG['snowluma']['auth']['enabled'],
        'validate': main.validate_snowluma_inbound_account,
        'gate': main.group_message_access_decision,
        'guarded': main._process_snowluma_message_guarded,
        'audit': main.audit,
    }
    try:
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = False
        main.validate_snowluma_inbound_account = lambda self_id: (True, '', {'generation': 1})
        main.group_message_access_decision = lambda group_id: (True, '')
        main.audit = lambda *args, **kwargs: None
        def capture(*args, **kwargs):
            captured['args'] = args
            captured['kwargs'] = kwargs
        main._process_snowluma_message_guarded = capture
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json=event)
        assert response.status_code == 200, response.text
        for _ in range(30):
            if captured:
                break
            time.sleep(.02)
        assert captured, response.json()
        return response.json(), captured
    finally:
        main.SNOWLUMA_CFG['snowluma']['auth']['enabled'] = old['auth']
        main.validate_snowluma_inbound_account = old['validate']
        main.group_message_access_decision = old['gate']
        main._process_snowluma_message_guarded = old['guarded']
        main.audit = old['audit']


def main_test() -> None:
    main = load_main()
    bot = '2267236706'
    base = {'post_type': 'message', 'message_type': 'group', 'group_id': 111840729,
            'user_id': 534612161, 'self_id': int(bot), 'time': int(time.time()),
            'sender': {'user_id': 534612161, 'nickname': 'tester'}}

    at = {**base, 'message_id': f'replay-at-{time.time_ns()}',
          'raw_message': '[CQ:at,qq=2267236706] hello',
          'message': [{'type': 'at', 'data': {'qq': bot}}, {'type': 'text', 'data': {'text': ' hello'}}]}
    _, captured = replay(main, at)
    # The route's last argument is reply_to_bot_mention; @ must not set it.
    assert captured['args'][-1] is False, captured

    class FakeSnowluma:
        def get_msg(self, message_id):
            return {'data': {'message_id': int(message_id), 'sender': {'user_id': int(bot), 'nickname': 'Alyx'}}}
    old_client = main.get_snowluma_client
    main.get_snowluma_client = lambda: FakeSnowluma()
    try:
        reply = {**base, 'message_id': f'replay-reply-{time.time_ns()}',
                 'raw_message': '[CQ:reply,id=987654] follow-up',
                 'message': [{'type': 'reply', 'data': {'id': '987654'}},
                             {'type': 'text', 'data': {'text': ' follow-up'}}]}
        _, captured = replay(main, reply)
        assert captured['args'][-1] is True, captured
    finally:
        main.get_snowluma_client = old_client


if __name__ == '__main__':
    main_test()
    print('OK: group @ and reply-to-bot enter QQMA dispatch')
