#!/usr/bin/env python3
from __future__ import annotations

import importlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (str(ROOT), str(ROOT / 'alyx_interaction_runtime')):
    while path in sys.path:
        sys.path.remove(path)
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / 'alyx_interaction_runtime'))

from alyx_plugin_sdk import FrameworkBridge, PluginContext, PluginServices


def _bridge(client, runtime_config: dict, feature_enabled) -> FrameworkBridge:
    return FrameworkBridge(
        feature_config=lambda _feature: {},
        project_root=ROOT,
        service_root=ROOT / 'alyx_interaction_runtime',
        session_key=lambda value: value,
        audit_event=lambda _event, _payload: None,
        preview_text=lambda value, _limit: value,
        safe_group_id=lambda value: value,
        worker_post_json=lambda *_args: {},
        send_group_text=lambda *_args, **_kwargs: {'success': True},
        mark_group_essence=lambda _message_id: {},
        runtime_config_loader=lambda: dict(runtime_config),
        feature_enabled_lookup=feature_enabled,
        doubt_friend_request_lister=lambda count: client.get_doubt_friends_add_request(count=count),
        group_system_message_lister=lambda timeout_seconds: client.call_background_api('get_group_system_msg', {}, timeout=timeout_seconds),
    )


def run() -> dict:
    poll_module = importlib.import_module('plugins.join_workflows.system_request_poll')
    join_plugin = importlib.import_module('plugins.join_workflows.plugin')
    review = importlib.import_module('plugins.join_workflows.review')
    out = {'tests_passed': 0, 'tests_failed': 0, 'failed_tests': []}
    logs: list[tuple[str, dict]] = []
    handled: list[dict] = []
    fresh_request_id = int(time.time() * 1_000_000)
    stale_request_id = int((time.time() - 14 * 24 * 60 * 60) * 1_000_000)

    class Client:
        def get_doubt_friends_add_request(self, count: int) -> dict:
            assert count == 20
            return {'ok': True, 'status_code': 200, 'body': {'data': [{'flag': 'friend-1', 'user_id': 'u1'}]}}

        def call_background_api(self, action: str, payload: dict, timeout: int = 12) -> dict:
            assert action == 'get_group_system_msg'
            assert timeout == 12
            return {'ok': True, 'status_code': 200, 'body': {'status': 'ok', 'retcode': 0, 'data': {'join_requests': [
                {'request_id': fresh_request_id, 'invitor_uin': 2598066179, 'group_id': 111840729, 'message': '问题：所在分团+游戏昵称\n答案：hhc goddeity', 'checked': False, 'requester_nick': '探路者'},
                {'request_id': 1779000000000, 'invitor_uin': 743269882, 'group_id': 894271601, 'message': '答案：old checked request', 'checked': True},
                {'request_id': stale_request_id, 'invitor_uin': 2922134687, 'group_id': 111840729, 'message': '问题：所在分团+游戏昵称\n答案：HHC\nm1z_1m', 'checked': False},
            ]}}}

    original_status = review.processed_status
    original_cleanup = review.cleanup_state
    try:
        client = Client()
        runtime_config = {'join_request_review': {'enabled': True}}
        bridge = _bridge(
            client,
            runtime_config,
            lambda group_id, feature: str(group_id) == '111840729' and feature in {'join_request_review', 'join_request_auto_approve'},
        )
        review.processed_status = lambda _flag: ''
        plugin = join_plugin.JoinWorkflowsPlugin(services=PluginServices(framework=bridge, logger=lambda event, payload: logs.append((str(event), dict(payload)))))
        plugin.setup(plugin.services)

        def decision(event: dict, *, audit) -> dict:
            handled.append(dict(event))
            return {'accepted': True, 'handled': True, 'status': 'approved'}

        plugin.handle_group_add_request = decision
        friend_calls: list[dict] = []
        plugin.approve_friend_request = lambda event, source: friend_calls.append({'event': dict(event), 'source': source}) or {'outcome': 'processed', 'result': {'status': 'approved'}}
        friend = plugin._system_request_poller.poll_doubt_friend_once()
        assert friend == {'ok': True, 'polled': 1, 'handled': 1, 'skipped': 0}, friend
        assert friend_calls == [{'event': {'flag': 'friend-1', 'user_id': 'u1', 'verification': '', 'nickname': '', 'source': 'doubt_poll'}, 'source': 'doubt_friend_request'}], friend_calls
        result = plugin._system_request_poller.poll_group_join_once()
        assert result == {'ok': True, 'polled': 3, 'handled': 1, 'skipped': 2}, result
        assert len(handled) == 1, handled
        event = handled[0]
        assert event['post_type'] == 'request'
        assert event['request_type'] == 'group'
        assert event['sub_type'] == 'add'
        assert event['group_id'] == '111840729'
        assert event['user_id'] == '2598066179'
        assert event['flag'] == str(fresh_request_id)
        assert 'hhc goddeity' in event['comment']
        assert any(evt == 'join_request_system_poll_dispatch_started' for evt, _ in logs), logs
        assert any(evt == 'join_request_system_poll_row_skipped' and payload.get('reason') == 'stale_request_id' and payload.get('flag') == str(stale_request_id) for evt, payload in logs), logs

        plugin.handle_group_add_request = lambda _event, *, audit: None
        unavailable = plugin._system_request_poller.poll_group_join_once()
        assert unavailable == {'ok': True, 'polled': 3, 'handled': 0, 'skipped': 3}, unavailable
        assert any(evt == 'join_request_system_poll_plugin_unavailable' and payload.get('flag') == str(fresh_request_id) for evt, payload in logs), logs

        review.processed_status = lambda _flag: 'approved'
        processed = plugin._system_request_poller.poll_group_join_once()
        assert processed == {'ok': True, 'polled': 3, 'handled': 0, 'skipped': 3}, processed
        assert any(evt == 'join_request_system_poll_row_skipped' and payload.get('reason') == 'already_processed' and payload.get('flag') == str(fresh_request_id) for evt, payload in logs), logs

        class StopAfterTwoPolls:
            def __init__(self) -> None:
                self.waits: list[int] = []

            def is_set(self) -> bool:
                return len(self.waits) >= 2

            def wait(self, seconds: int) -> None:
                self.waits.append(int(seconds))

        scheduler = poll_module.SystemRequestPoller(plugin)
        try:
            scheduler._stop = StopAfterTwoPolls()
            dispatch_order: list[str] = []
            review.cleanup_state = lambda: dispatch_order.append('cleanup') or {'removed_processed': 2, 'removed_pending': 3}
            scheduler.poll_doubt_friend_once = lambda: dispatch_order.append('friend') or {'ok': True}
            review.processed_status = lambda _flag: ''

            lifecycle_log_start = len(logs)
            class BrokenGroupClient(Client):
                def call_background_api(self, action: str, payload: dict, timeout: int = 12) -> dict:
                    assert action == 'get_group_system_msg' and timeout == 12
                    dispatch_order.append('join')
                    raise ConnectionError('system-message source unavailable')

            plugin.services.framework = _bridge(
                BrokenGroupClient(),
                runtime_config,
                lambda group_id, feature: str(group_id) == '111840729' and feature in {'join_request_review', 'join_request_auto_approve'},
            )
            handled_before = len(handled)
            plugin.handle_group_add_request = lambda event, *, audit: handled.append(dict(event)) or {'accepted': True, 'handled': True}
            scheduler._run()
            assert dispatch_order == ['cleanup', 'friend', 'cleanup', 'join'], dispatch_order
            assert scheduler._stop.waits == [30, 60], scheduler._stop.waits
            assert len(handled) == handled_before, handled
            lifecycle_logs = logs[lifecycle_log_start:]
            assert any(event == 'system_request_poll_error' and payload.get('kind') == 'join' for event, payload in lifecycle_logs), lifecycle_logs
            assert sum(event == 'join_workflows_state_maintenance_completed' for event, _payload in lifecycle_logs) == 2, lifecycle_logs
            assert not any(event == 'join_request_system_poll_plugin_unavailable' for event, _payload in lifecycle_logs), lifecycle_logs

            class StopAfterOnePoll:
                def __init__(self) -> None:
                    self.waits: list[int] = []

                def is_set(self) -> bool:
                    return bool(self.waits)

                def wait(self, seconds: int) -> None:
                    self.waits.append(int(seconds))

            scheduler = poll_module.SystemRequestPoller(plugin)
            scheduler._stop = StopAfterOnePoll()
            review.cleanup_state = lambda: (_ for _ in ()).throw(RuntimeError('cleanup_failed'))
            scheduler.poll_doubt_friend_once = lambda: dispatch_order.append('friend_after_cleanup_failure') or {'ok': True}
            lifecycle_log_start = len(logs)
            scheduler._run()
            lifecycle_logs = logs[lifecycle_log_start:]
            assert dispatch_order[-1] == 'friend_after_cleanup_failure', dispatch_order
            assert any(event == 'join_workflows_state_maintenance_failed' and payload.get('error_type') == 'RuntimeError' for event, payload in lifecycle_logs), lifecycle_logs
        finally:
            pass

        class Poller:
            def start(self) -> str:
                return 'started'

            def stop(self) -> str:
                return 'stopped'

        plugin._system_request_poller = Poller()
        start = plugin.on_message(PluginContext(content='', extras={'_alyx_internal_operation': join_plugin.JOIN_WORKFLOWS_SYSTEM_REQUEST_POLL_START_OPERATION})).to_legacy()
        stop = plugin.on_message(PluginContext(content='', extras={'_alyx_internal_operation': join_plugin.JOIN_WORKFLOWS_SYSTEM_REQUEST_POLL_STOP_OPERATION})).to_legacy()
        assert isinstance(start, dict) and start['decision'] == {'outcome': 'started'}, start
        assert isinstance(stop, dict) and stop['decision'] == {'outcome': 'stopped'}, stop

        main_source = (Path(__file__).resolve().parents[1] / 'app' / 'main.py').read_text(encoding='utf-8')
        poll_source = Path(poll_module.__file__).read_text(encoding='utf-8')
        assert 'def _start_system_request_poll_thread()' not in main_source
        assert 'def poll_snowluma_system_join_requests_once()' not in main_source
        assert '_join_workflows_system_request_poll_lifecycle' not in main_source
        assert 'from app.main' not in poll_source
        assert 'class SystemRequestPoller' in poll_source
        assert 'review.processed_status' in poll_source
        out['tests_passed'] += 1
    except Exception as exc:
        out['tests_failed'] += 1
        out['failed_tests'].append({'name': 'system_poll_plugin_ownership', 'error': str(exc)})
    finally:
        review.processed_status = original_status
        review.cleanup_state = original_cleanup
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
