#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
SERVICE_ROOT = ROOT / 'qq_agent_service'
for path in (str(ROOT), str(SERVICE_ROOT)):
    while path in sys.path:
        sys.path.remove(path)
sys.path.insert(0, str(SERVICE_ROOT))
sys.path.insert(0, str(ROOT))

from qq_agent_service.app import inbound_dedupe_service
from qq_agent_service.app.private_history_reconciler import PrivateHistoryReconciler


class FakeSnowlumaClient:
    snowluma_account_id = '2267236706'

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def get_friend_msg_history(self, user_id: str, count: int = 50) -> dict:
        return {'ok': True, 'body': {'data': {'messages': list(self.rows)}}}

    def get_friend_list(self) -> dict:
        return {'ok': True, 'body': {'data': [{'user_id': 534612161}]}}


def _row(message_id: int, text: str, ts: int, sender_id: int = 534612161) -> dict:
    return {
        'message_id': message_id,
        'time': ts,
        'message_type': 'private',
        'sub_type': 'friend',
        'user_id': sender_id,
        'raw_message': text,
        'message': [{'type': 'text', 'data': {'text': text}}],
        'sender': {'user_id': sender_id, 'nickname': 'Leon'},
    }


def test_missed_private_history_messages_are_recovered_once() -> None:
    now = int(time.time())
    client = FakeSnowlumaClient()
    dispatched: list[dict] = []
    with tempfile.TemporaryDirectory() as td:
        reconciler = PrivateHistoryReconciler(
            client=client,
            config={'history_count': 50, 'replay_max_age_seconds': 900},
            priority_user_ids=['534612161'],
            auth_header='Authorization',
            auth_token='test',
            state_path=Path(td) / 'state.json',
            dispatch=lambda event: dispatched.append(event) is None,
        )
        client.rows = [_row(100, '基线消息', now - 20)]
        seeded = reconciler.reconcile_user('534612161', now=now)
        assert seeded == {'ok': True, 'seeded': True, 'recovered': 0}
        assert dispatched == []

        client.rows = [
            _row(100, '基线消息', now - 20),
            _row(-1375416284, '想跟我的宝宝干一炮', now - 10),
            _row(1405501163, '宝宝帮主人查一下为什么“想跟我的宝宝干一炮”这一句没有转发进你的会话中', now - 5),
            _row(200, '机器人自己发出的消息', now - 2, sender_id=2267236706),
            _row(300, '过期消息', now - 1000),
        ]
        recovered = reconciler.reconcile_user('534612161', now=now)
        assert recovered == {'ok': True, 'seeded': False, 'recovered': 2}
        assert [str(item['message_id']) for item in dispatched] == ['-1375416284', '1405501163']
        assert all(item['_qqagent_history_reconciled'] is True for item in dispatched)

        repeated = reconciler.reconcile_user('534612161', now=now + 1)
        assert repeated == {'ok': True, 'seeded': False, 'recovered': 0}
        assert len(dispatched) == 2


def _load_main():
    module_name = 'qqa_app_main_for_history_reconcile_test'
    spec = importlib.util.spec_from_file_location(module_name, ROOT / 'app' / 'main.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def test_history_and_realtime_ingress_share_atomic_dedupe() -> None:
    main = _load_main()
    old_auth_enabled = main.QQ_ADAPTER_RUNTIME.auth.enabled
    old_validate = main.QQ_ADAPTER_RUNTIME.validate_inbound_account
    old_process = main._process_adapter_message_guarded
    old_state_path = inbound_dedupe_service.STATE_PATH
    with tempfile.TemporaryDirectory() as td:
        try:
            main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False).with_inbound_account_validator(lambda self_id: (True, '', {'generation': 3}))
            main._process_adapter_message_guarded = lambda *args, **kwargs: None
            inbound_dedupe_service.STATE_PATH = Path(td) / 'dedupe.json'
            payload = _row(987654321, '实时漏报后由历史补回', int(time.time()))
            payload.update({'post_type': 'message', 'self_id': 2267236706, 'target_id': 2267236706})
            client = TestClient(main.app)
            first = client.post('/api/v1/webhooks/snowluma', headers={'x-qqagent-transport': 'snowluma_history'}, json=payload)
            assert first.status_code == 200, first.text
            assert first.json().get('queued') is True, first.json()
            payload['raw_message'] = '同一消息的实时格式化文本不同'
            payload['message'] = [{'type': 'text', 'data': {'text': payload['raw_message']}}]
            duplicate = client.post('/api/v1/webhooks/snowluma', headers={'x-qqagent-transport': 'snowluma'}, json=payload)
            assert duplicate.status_code == 200, duplicate.text
            assert duplicate.json().get('reason') == 'inbound_duplicate', duplicate.json()
        finally:
            inbound_dedupe_service.STATE_PATH = old_state_path
            main._process_adapter_message_guarded = old_process
            main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(old_validate).with_auth_enabled(old_auth_enabled)


def test_system_request_polling_has_one_serial_owner() -> None:
    main_source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    poll_source = (ROOT / 'plugins' / 'join_workflows' / 'system_request_poll.py').read_text(encoding='utf-8')
    plugin_config = (ROOT / 'qq_agent_service' / 'config' / 'plugins.yaml').read_text(encoding='utf-8')
    assert 'def _start_system_request_poll_thread()' not in main_source
    assert 'join_workflows.system_request_poll_lifecycle_start.v1' in plugin_config
    assert 'serialized_alternating' in poll_source
    assert 'def _start_join_request_system_poll_thread()' not in poll_source
    assert 'def _start_friend_request_system_poll_thread()' not in poll_source


def test_inbound_dedupe_is_atomic_under_race() -> None:
    old_state_path = inbound_dedupe_service.STATE_PATH
    with tempfile.TemporaryDirectory() as td:
        try:
            inbound_dedupe_service.STATE_PATH = Path(td) / 'dedupe.json'
            def run_once(_index: int) -> bool:
                return inbound_dedupe_service.should_suppress_duplicate_inbound(
                    scene='private',
                    user_id='534612161',
                    group_id='',
                    message_id='concurrent-mid',
                    content='same event',
                )
            with ThreadPoolExecutor(max_workers=12) as pool:
                results = list(pool.map(run_once, range(24)))
            assert results.count(False) == 1, results
            assert results.count(True) == 23, results
        finally:
            inbound_dedupe_service.STATE_PATH = old_state_path


if __name__ == '__main__':
    test_missed_private_history_messages_are_recovered_once()
    test_history_and_realtime_ingress_share_atomic_dedupe()
    test_system_request_polling_has_one_serial_owner()
    test_inbound_dedupe_is_atomic_under_race()
    print('OK: private history reconciliation and serialized poll owner verified')
