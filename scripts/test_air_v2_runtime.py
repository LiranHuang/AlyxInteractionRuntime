"""Focused AIR V2 low-latency and ordered-segment contract checks."""
from __future__ import annotations

import tempfile
import threading
import time
from pathlib import Path

from app.air_turn_runtime import AdapterTurnRequest
from alyx_interaction_runtime.app.air_task_runtime import AirTaskRuntime
from scripts.test_air_turn_runtime import _delivery_events, _request, _runtime


def _payload() -> dict:
    return {
        'content': 'hello',
        'current_user_message': 'hello',
        'task_type': 'chat',
        '_air_session_id': 'g:1:u:2',
        '_openclaw_ingress': {'message_id': 'message-1', 'account_id': 'alyx'},
    }


def _delivery_context() -> dict:
    return {
        'request': {
            'envelope': {
                'message_id': 'message-1', 'timestamp': '',
                'metadata': {'account_id': 'alyx', 'raw_message_id': 'message-1'},
                'account_ref': {'account_id': 'alyx'},
            },
            'body': {}, 'allow_debug_skip_rate_limit': False,
            'raw_text': 'hello', 'clean_content': 'hello', 'message_segments': [],
            'scene': 'group', 'user_id': '2', 'group_id': '1',
            'display_name': 'two', 'sender_card': '', 'nickname': '',
            'sender_title': '', 'sender_role': 'member',
            'ingress_started_at': time.time(), 'reply_to_bot_mention': False,
        },
        'router': {
            'scene': 'group', 'user_id': '2', 'group_id': '1',
            'content': 'hello', 'message_id': 'message-1', 'current_text': 'hello',
            'delivery_state': {'prompt_context': {}, 'delivery_effect': None},
            'task_type': 'chat',
        },
    }


def test_wait_and_claim_wakes_on_durable_submission() -> None:
    with tempfile.TemporaryDirectory() as directory:
        runtime = AirTaskRuntime(Path(directory) / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
        result: list[dict | None] = []
        waiter = threading.Thread(
            target=lambda: result.append(runtime.wait_and_claim('alyx', 'dsh:alyx', wait_seconds=1.0)),
        )
        started = time.monotonic()
        waiter.start()
        time.sleep(0.05)
        runtime.submit('v2-task', 'alyx', 'g:1:u:2', _payload(), activate=True)
        waiter.join(0.5)
        elapsed = time.monotonic() - started
        assert not waiter.is_alive()
        assert result[0] is not None and result[0]['task_id'] == 'v2-task'
        assert elapsed < 0.5
        runtime.close()


def test_wait_and_claim_is_bounded_when_idle() -> None:
    with tempfile.TemporaryDirectory() as directory:
        runtime = AirTaskRuntime(Path(directory) / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
        started = time.monotonic()
        assert runtime.wait_and_claim('alyx', 'dsh:alyx', wait_seconds=0.05) is None
        assert time.monotonic() - started < 0.3
        runtime.close()


def test_wait_and_claim_delivery_wakes_on_completion() -> None:
    with tempfile.TemporaryDirectory() as directory:
        runtime = AirTaskRuntime(Path(directory) / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
        runtime.submit('delivery-task', 'alyx', 'g:1:u:2', _payload(), activate=True)
        task = runtime.claim('alyx', 'dsh:alyx')
        assert task is not None
        runtime.bind_session('delivery-task', 'alyx', 'dsh:alyx', 'backend', task['claim_epoch'])
        result: list[dict | None] = []
        waiter = threading.Thread(
            target=lambda: result.append(runtime.wait_and_claim_delivery('alyx', 'air-outbound', wait_seconds=1.0)),
        )
        waiter.start()
        time.sleep(0.05)
        runtime.complete('delivery-task', 'alyx', 'dsh:alyx', task['claim_epoch'], 'hello')
        waiter.join(0.5)
        assert not waiter.is_alive()
        assert result[0] is not None and result[0]['task_id'] == 'delivery-task'
        runtime.close()


def test_bidirectional_message_contract_preserves_visible_text_and_internal_json() -> None:
    with tempfile.TemporaryDirectory() as directory:
        runtime = AirTaskRuntime(
            Path(directory) / 'tasks.sqlite3',
            model_output_fields_provider=lambda: [{
                'plugin': 'test-plugin', 'field': 'affinity_delta',
                'schema': {'type': 'integer'},
            }],
        )
        runtime.submit(
            'seed-task', 'alyx', 'group:1', _payload(), activate=True,
            delivery_context=_delivery_context(),
        )
        claimed = runtime.receive_message('alyx', 'dsh:alyx', wait_seconds=0)
        message = claimed['message']
        assert message['contract'] == 'air-message.v1'
        assert message['message_id'] == 'seed-task' and message['session_ref'] == 'group:1'
        runtime.bind_session(
            'seed-task', 'alyx', 'dsh:alyx', 'dsh-session-1', message['claim_epoch'],
        )
        try:
            runtime.send_message(
                account='alyx', owner='dsh:alyx', message_id='seed-task:bad-reply',
                session_ref='group:1', backend_session_id='wrong-session',
                reply_to='seed-task', claim_epoch=message['claim_epoch'], output='wrong',
            )
            raise AssertionError('mismatched backend binding was accepted')
        except ValueError as exc:
            assert str(exc) == 'AIR reply binding mismatch'
        runtime.send_message(
            account='alyx', owner='dsh:alyx', message_id='seed-task:reply',
            session_ref='group:1', backend_session_id='dsh-session-1',
            reply_to='seed-task', claim_epoch=message['claim_epoch'], output='seed reply',
        )
        first = runtime.wait_and_claim_delivery('alyx', 'air-outbound', wait_seconds=0)
        assert first is not None
        runtime.mark_delivered('seed-task', 'alyx', 'air-outbound', {'delivered': True})

        output = 'first paragraph\n\nsecond paragraph\n' + (
            '{"contract":"air-model-response.v1","safety":"ok","reason":"",'
            '"metadata":{"affinity_delta":2}}'
        )
        status = runtime.send_message(
            account='alyx', owner='dsh:alyx', message_id='dsh-session-1:42',
            session_ref='group:1', backend_session_id='dsh-session-1', cursor=42,
            output=output,
        )
        assert status['state'] == 'completed'
        published = runtime.wait_and_claim_delivery('alyx', 'air-outbound', wait_seconds=0)
        assert published is not None
        assert published['reply']['text'] == 'first paragraph\n\nsecond paragraph'
        assert published['reply']['metadata'] == {'affinity_delta': 2}
        assert published['delivery_context']['router']['message_id'] == ''
        assert published['delivery_context']['router']['group_id'] == '1'
        duplicate = runtime.send_message(
            account='alyx', owner='dsh:alyx', message_id='dsh-session-1:42',
            session_ref='group:1', backend_session_id='dsh-session-1', cursor=42,
            output=output,
        )
        assert duplicate['task_id'] == published['task_id']
        bindings = runtime.receive_message('alyx', 'dsh:alyx', wait_seconds=0)['bindings']
        assert len(bindings) == 1
        assert bindings[0]['session_ref'] == 'group:1'
        assert bindings[0]['backend_session_id'] == 'dsh-session-1'
        assert bindings[0]['output_cursor'] == 42
        runtime.close()


def test_ordered_segments_use_the_canonical_outbound_owner() -> None:
    runtime, calls = _runtime()
    outcome = runtime.deliver(
        _request(), 'whole reply', _delivery_events(),
        delivery_source='air_task:v2-task', dedupe_ttl_seconds=604800,
        reply_segments=['first message', 'second message'],
    )
    assert [entry[0][1] for entry in calls['group_sends']] == [
        'formatted:first message', 'formatted:second message',
    ]
    assert [entry[1]['source'] for entry in calls['group_sends']] == [
        'air_task:v2-task:segment:1', 'air_task:v2-task:segment:2',
    ]
    assert outcome['terminal'] is True and outcome['delivered'] is True
    assert len(outcome['receipt']['segments']) == 2


def test_segment_delivery_stops_on_the_first_failed_receipt() -> None:
    runtime, calls = _runtime(primary_delivered=False)
    outcome = runtime.deliver(
        _request(), 'whole reply', _delivery_events(),
        delivery_source='air_task:v2-task', reply_segments=['first', 'second'],
    )
    assert len(calls['group_sends']) == 1
    assert outcome['terminal'] is False and outcome['delivered'] is False
