#!/usr/bin/env python3
from __future__ import annotations

import json

from qq_agent_service.app import qqma_session_mirror as mirror


class Patch:
    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)
        return self

    def __exit__(self, *_):
        setattr(self.obj, self.name, self.old)


def _review_payload(decision: str = 'reject') -> dict:
    return {
        'suggested_decision': decision,
        'confidence': 0.86,
        'parsed': {
            'division_hint': 'A团',
            'game_id': 'alwayslove251',
            'likely_standard_division': '',
            'likely_clan_tag': '',
        },
        'risk_flags': ['not_managed_clan'],
        'reason': '申请信息不匹配',
        'recommended_card': '',
    }


def test_join_request_review_schema_detection():
    strict_json = json.dumps(_review_payload(), ensure_ascii=False)
    python_dict = str(_review_payload())
    normal_qqma_reply = json.dumps({
        'user_id': '2582158170',
        'reply': '这是正常可见回复，不该被机器审核抑制。',
        'safety': 'ok',
        'reason': '',
        'affinity': {'delta_affinity': 0, 'delta_trust': 0, 'confidence': 0.5},
        'item_changes': [],
    }, ensure_ascii=False)

    assert mirror._looks_like_join_request_review_machine_output(strict_json)
    assert mirror._looks_like_join_request_review_machine_output(python_dict)
    assert not mirror._looks_like_join_request_review_machine_output(normal_qqma_reply)
    assert not mirror._looks_like_join_request_review_machine_output('建议 reject，但这是普通说明文字')


def test_mirror_suppresses_runless_machine_review_even_when_turn_correlation_is_wrong():
    output = {
        'id': 'machine-review-output-1',
        'text': str(_review_payload()),
        'timestamp_ms': 1_779_980_512_345,
        'run_id': '',
    }
    route = {
        'route_key': 'group:111840729',
        'session_id': 'agent:qqmanageragent:conv:caaafcaca5d5',
        'scene': 'group',
        'group_id': '111840729',
        'active_run_ids': ['newcomer-run'],
        'qqma_poll_until_ms': 9_999_999_999_999,
        'qqma_last_submit_ms': 1_779_980_500_000,
        'last_seen_timestamp_ms': 1_779_980_400_000,
        'last_seen_output_ids': [],
    }
    cursor_updates: list[dict] = []
    audits: list[tuple[str, dict]] = []

    def fail_send(*_args, **_kwargs):
        raise AssertionError('machine review JSON must not be sent to QQ')

    with Patch(mirror, '_post_json', lambda *_a, **_k: {'outputs': [output]}), \
         Patch(mirror, '_turn_context_for_output', lambda *_a, **_k: {'task_type': 'newcomer_joined'}), \
         Patch(mirror, 'send_group_reply', fail_send), \
         Patch(mirror, 'update_route_cursor', lambda route_key, **kwargs: cursor_updates.append({'route_key': route_key, **kwargs})), \
         Patch(mirror, 'complete_route_runs', lambda *_a, **_k: None), \
         Patch(mirror, 'extend_route_observe_window', lambda *_a, **_k: None), \
         Patch(mirror, 'audit', lambda event_type, **payload: audits.append((event_type, payload))):
        delivered = mirror._scan_route(route, worker_url='http://127.0.0.1:18916', dry_run=False)

    assert delivered == 0
    assert cursor_updates == [{'route_key': 'group:111840729', 'output_id': 'machine-review-output-1', 'timestamp_ms': 1_779_980_512_345}]
    suppressed = [payload for event, payload in audits if event == 'qqma_mirror_machine_review_output_suppressed']
    assert suppressed and suppressed[-1]['suppress_reason'] == 'join_review_schema'


def test_mirror_suppresses_qqma_recharge_dispatch_machine_output():
    output = {
        'id': 'recharge-output-1',
        'text': 'qqma_task_accepted_runner_owned：runner event_path=/tmp/e; allowed_commands=advance_runner',
        'timestamp_ms': 1_779_980_512_345,
        'run_id': 'recharge-run',
    }
    route = {
        'route_key': 'private:534612161',
        'session_id': 'agent:qqmanageragent:recharge',
        'scene': 'private',
        'user_id': '534612161',
        'active_run_ids': ['recharge-run'],
        'qqma_poll_until_ms': 9_999_999_999_999,
        'qqma_last_submit_ms': 1_779_980_500_000,
        'last_seen_timestamp_ms': 1_779_980_400_000,
        'last_seen_output_ids': [],
    }
    cursor_updates: list[dict] = []
    completed_runs: list[list[str]] = []
    audits: list[tuple[str, dict]] = []

    def fail_send(*_args, **_kwargs):
        raise AssertionError('QQMA recharge machine output must not be sent to QQ')

    with Patch(mirror, '_post_json', lambda *_a, **_k: {'outputs': [output]}), \
         Patch(mirror, '_turn_context_for_output', lambda *_a, **_k: {'task_type': 'qqma_recharge_dispatch'}), \
         Patch(mirror, 'send_private_reply', fail_send), \
         Patch(mirror, 'update_route_cursor', lambda route_key, **kwargs: cursor_updates.append({'route_key': route_key, **kwargs})), \
         Patch(mirror, 'complete_route_runs', lambda _route_key, run_ids: completed_runs.append(list(run_ids))), \
         Patch(mirror, 'extend_route_observe_window', lambda *_a, **_k: None), \
         Patch(mirror, 'audit', lambda event_type, **payload: audits.append((event_type, payload))):
        delivered = mirror._scan_route(route, worker_url='http://127.0.0.1:18916', dry_run=False)

    assert delivered == 0
    assert cursor_updates == [{'route_key': 'private:534612161', 'output_id': 'recharge-output-1', 'timestamp_ms': 1_779_980_512_345}]
    assert completed_runs == []
    suppressed = [payload for event, payload in audits if event == 'qqma_mirror_machine_review_output_suppressed']
    assert suppressed and suppressed[-1]['task_type'] == 'qqma_recharge_dispatch'
    assert suppressed[-1]['suppress_reason'] == 'turn_task_type'
    recharge_trace_events = [event for event, _payload in audits if event.startswith('qqma_recharge_session_outputs_') or event == 'qqma_recharge_session_output_observed']
    assert 'qqma_recharge_session_outputs_poll_started' in recharge_trace_events
    assert 'qqma_recharge_session_outputs_polled' in recharge_trace_events
    assert 'qqma_recharge_session_output_observed' in recharge_trace_events


if __name__ == '__main__':
    test_join_request_review_schema_detection()
    test_mirror_suppresses_runless_machine_review_even_when_turn_correlation_is_wrong()
    test_mirror_suppresses_qqma_recharge_dispatch_machine_output()
    print('OK: QQMA machine review JSON is suppressed before QQ outbound')
