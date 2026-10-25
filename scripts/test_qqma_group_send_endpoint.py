from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import multiprocessing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import main
from qq_agent_service.app import outbound_service as outbound


@dataclass
class FakeGroupClient:
    responses: list[dict[str, Any]] = field(default_factory=list)
    calls: list[tuple[str, str, Any]] = field(default_factory=list)

    def _next(self) -> dict[str, Any]:
        if self.responses:
            return self.responses.pop(0)
        return {
            'ok': True,
            'status_code': 200,
            'duration_ms': 5,
            'body': {'status': 'ok', 'data': {'message_id': f'msg-{len(self.calls)}'}},
        }

    def send_group_msg(self, group_id: str, text: str, **_kwargs: Any) -> dict[str, Any]:
        self.calls.append(('text', group_id, text))
        return self._next()

    def send_group_segments(self, group_id: str, segments: list[dict[str, Any]], **_kwargs: Any) -> dict[str, Any]:
        self.calls.append(('segments', group_id, segments))
        return self._next()


def _claim_worker(state_path: str, lock_path: str, barrier: Any, queue: Any, key: str) -> None:
    outbound.QQMA_GROUP_SEND_IDEMPOTENCY_PATH = Path(state_path)
    outbound.QQMA_GROUP_SEND_IDEMPOTENCY_LOCK_PATH = Path(lock_path)
    barrier.wait()
    result = outbound._qqma_group_send_claim(
        '111840729',
        'same payload',
        key,
    )
    queue.put(str(result.get('decision') or ''))


@pytest.fixture()
def exact_lane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeGroupClient:
    client = FakeGroupClient()
    monkeypatch.setattr(outbound, 'OUTBOUND_DEDUPE_PATH', tmp_path / 'outbound_dedupe.json')
    monkeypatch.setattr(outbound, 'QQMA_GROUP_SEND_IDEMPOTENCY_PATH', tmp_path / 'qqma_group_send_idempotency.json')
    monkeypatch.setattr(outbound, 'QQMA_GROUP_SEND_IDEMPOTENCY_LOCK_PATH', tmp_path / 'qqma_group_send_idempotency.lock')
    monkeypatch.setattr(outbound, 'group_message_access_decision', lambda _group_id: (True, ''))
    monkeypatch.setattr(outbound, '_outbound_message_transport', lambda *_args, **_kwargs: ('snowluma', client))
    monkeypatch.setattr(outbound, '_write_group_outbound_memory', lambda *_args, **_kwargs: None)
    return client


def _send(client: FakeGroupClient, *, key: str = 'correction-111840729-20261025', text: str = 'exact text') -> dict[str, Any]:
    return outbound.send_group_text_exact(
        '111840729',
        text,
        idempotency_key=key,
        authorization_reason='verified owner request',
    )


def test_exact_text_and_repeated_native_mentions_survive_without_reply_normalization(exact_lane: FakeGroupClient) -> None:
    original = '  @1990236739 找到了。\n\n@1990236739 __NO_REPLY__ stays literal.  '
    result = _send(exact_lane, text=original)

    assert result['success'] is True
    assert result['outcome'] == 'sent'
    assert result['delivery_status'] == 'success'
    assert result['group_id'] == '111840729'
    assert result['text_sha256'] == hashlib.sha256(original.encode('utf-8')).hexdigest()
    assert len(exact_lane.calls) == 1
    mode, group_id, segments = exact_lane.calls[0]
    assert mode == 'segments'
    assert group_id == '111840729'
    assert segments == [
        {'type': 'text', 'data': {'text': '  '}},
        {'type': 'at', 'data': {'qq': '1990236739'}},
        {'type': 'text', 'data': {'text': ' 找到了。\n\n'}},
        {'type': 'at', 'data': {'qq': '1990236739'}},
        {'type': 'text', 'data': {'text': ' __NO_REPLY__ stays literal.  '}},
    ]


def test_same_key_group_and_text_is_deduplicated_with_original_result(exact_lane: FakeGroupClient) -> None:
    first = _send(exact_lane)
    second = _send(exact_lane)

    assert len(exact_lane.calls) == 1
    assert first['outcome'] == 'sent'
    assert second['success'] is True
    assert second['outcome'] == 'deduplicated'
    assert second['deduplicated'] is True
    assert second['reason'] == 'duplicate_suppressed'
    assert second['message_id'] == first['message_id']


def test_same_key_with_different_payload_conflicts_without_second_send(exact_lane: FakeGroupClient) -> None:
    _send(exact_lane, text='first')
    conflict = _send(exact_lane, text='changed')

    assert len(exact_lane.calls) == 1
    assert conflict['success'] is False
    assert conflict['outcome'] == 'blocked'
    assert conflict['reason'] == 'idempotency_conflict'


def test_distinct_keys_allow_distinct_intended_identical_sends(exact_lane: FakeGroupClient) -> None:
    first = _send(exact_lane, key='correction-111840729-first')
    second = _send(exact_lane, key='correction-111840729-second')

    assert len(exact_lane.calls) == 2
    assert first['outcome'] == second['outcome'] == 'sent'


def test_unknown_delivery_is_persisted_and_never_replayed(exact_lane: FakeGroupClient) -> None:
    exact_lane.responses.append({'ok': False, 'status_code': 0, 'error': 'timeout', 'body': {}})
    first = _send(exact_lane)
    second = _send(exact_lane)

    assert len(exact_lane.calls) == 1
    assert first['success'] is False
    assert first['outcome'] == 'delivery_unknown'
    assert first['retry_safe'] is False
    assert second['success'] is False
    assert second['outcome'] == 'delivery_unknown'
    assert second['deduplicated'] is True


def test_confirmed_failure_is_persisted_and_never_replayed(exact_lane: FakeGroupClient) -> None:
    exact_lane.responses.append({
        'ok': False,
        'status_code': 400,
        'body': {'status': 'failed', 'retcode': 100, 'message': 'rejected'},
    })
    first = _send(exact_lane)
    second = _send(exact_lane)

    assert first['success'] is False
    assert first['outcome'] == 'failed'
    assert second['outcome'] == 'failed'
    assert second['deduplicated'] is True
    assert len(exact_lane.calls) == 1


def test_claim_never_expires_and_cannot_replay(exact_lane: FakeGroupClient, monkeypatch: pytest.MonkeyPatch) -> None:
    first = _send(exact_lane)
    monkeypatch.setattr(outbound.time, 'time', lambda: 9_999_999_999.0)
    second = _send(exact_lane)

    assert first['outcome'] == 'sent'
    assert second['outcome'] == 'deduplicated'
    assert len(exact_lane.calls) == 1


def test_fresh_process_observes_persisted_claim(tmp_path: Path) -> None:
    state_path = tmp_path / 'qqma_group_send_idempotency.json'
    lock_path = tmp_path / 'qqma_group_send_idempotency.lock'
    outbound.QQMA_GROUP_SEND_IDEMPOTENCY_PATH = state_path
    outbound.QQMA_GROUP_SEND_IDEMPOTENCY_LOCK_PATH = lock_path
    first = outbound._qqma_group_send_claim(
        '111840729',
        'same payload',
        'correction-111840729-restart',
    )
    assert first['decision'] == 'claimed'

    ctx = multiprocessing.get_context('fork')
    barrier = ctx.Barrier(1)
    queue = ctx.Queue()
    process = ctx.Process(
        target=_claim_worker,
        args=(str(state_path), str(lock_path), barrier, queue, 'correction-111840729-restart'),
    )
    process.start()
    process.join(timeout=10)
    assert process.exitcode == 0
    assert queue.get(timeout=2) == 'duplicate'


def test_multiprocess_claim_is_atomic(tmp_path: Path) -> None:
    ctx = multiprocessing.get_context('fork')
    barrier = ctx.Barrier(2)
    queue = ctx.Queue()
    state_path = str(tmp_path / 'qqma_group_send_idempotency.json')
    lock_path = str(tmp_path / 'qqma_group_send_idempotency.lock')
    processes = [
        ctx.Process(
            target=_claim_worker,
            args=(state_path, lock_path, barrier, queue, 'correction-111840729-multiprocess'),
        ),
        ctx.Process(
            target=_claim_worker,
            args=(state_path, lock_path, barrier, queue, 'correction-111840729-multiprocess'),
        ),
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=10)
        assert process.exitcode == 0
    assert sorted([queue.get(timeout=2), queue.get(timeout=2)]) == ['claimed', 'duplicate']


def test_corrupt_idempotency_state_fails_closed_without_send(exact_lane: FakeGroupClient) -> None:
    outbound.QQMA_GROUP_SEND_IDEMPOTENCY_PATH.write_text('{broken', encoding='utf-8')
    with pytest.raises(RuntimeError, match='idempotency_state_corrupt'):
        _send(exact_lane)
    assert exact_lane.calls == []


def test_structurally_corrupt_idempotency_state_fails_closed_without_send(exact_lane: FakeGroupClient) -> None:
    storage_key = outbound._qqma_group_send_storage_key('correction-111840729-existing')
    valid_pending = {
        'ts': 1_700_000_000.0,
        'status': 'pending',
        'message_id': '',
        'group_id': '111840729',
        'text_sha256': hashlib.sha256(b'existing').hexdigest(),
        'result': {},
    }
    corrupt_states = [
        {'not-a-storage-key': dict(valid_pending)},
        {storage_key: {**valid_pending, 'group_id': 'not-a-group'}},
        {storage_key: {**valid_pending, 'text_sha256': 'not-a-sha256'}},
        {storage_key: {**valid_pending, 'status': 'unknown-status'}},
        {storage_key: {**valid_pending, 'result': {'unexpected': True}}},
        {storage_key: {**valid_pending, 'extra': 'field'}},
    ]
    for state in corrupt_states:
        outbound.QQMA_GROUP_SEND_IDEMPOTENCY_PATH.write_text(
            json.dumps(state),
            encoding='utf-8',
        )
        with pytest.raises(RuntimeError, match='idempotency_state_corrupt'):
            _send(exact_lane)
    assert exact_lane.calls == []


def test_finished_idempotency_result_must_bind_to_entry(exact_lane: FakeGroupClient) -> None:
    key = 'correction-111840729-existing'
    storage_key = outbound._qqma_group_send_storage_key(key)
    text_sha256 = hashlib.sha256(b'existing').hexdigest()
    result = {
        'success': True,
        'outcome': 'sent',
        'delivery_status': 'success',
        'reason': '',
        'group_id': '222222222',
        'idempotency_key': key,
        'text_sha256': text_sha256,
        'deduplicated': False,
        'retry_safe': False,
        'message_id': 'msg-1',
        'transport': 'snowluma',
        'status_code': 200,
        'retcode': 0,
    }
    corrupt_results = [
        result,
        {**result, 'group_id': '111840729', 'transport': 'other'},
        {**result, 'group_id': '111840729', 'idempotency_key': 'different-valid-key-1234'},
        {**result, 'group_id': '111840729', 'retcode': {'bad': 'type'}},
    ]
    for corrupt_result in corrupt_results:
        state = {
            storage_key: {
                'ts': 1_700_000_000.0,
                'status': 'sent',
                'message_id': 'msg-1',
                'group_id': '111840729',
                'text_sha256': text_sha256,
                'result': corrupt_result,
            },
        }
        outbound.QQMA_GROUP_SEND_IDEMPOTENCY_PATH.write_text(json.dumps(state), encoding='utf-8')
        with pytest.raises(RuntimeError, match='idempotency_state_corrupt'):
            _send(exact_lane)
    assert exact_lane.calls == []


def test_transport_exception_is_persisted_as_unknown_without_replay(exact_lane: FakeGroupClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def raise_timeout(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        exact_lane.calls.append(('text', '111840729', 'exact text'))
        raise TimeoutError('transport timed out')

    monkeypatch.setattr(exact_lane, 'send_group_msg', raise_timeout)
    first = _send(exact_lane)
    second = _send(exact_lane)

    assert len(exact_lane.calls) == 1
    assert first['outcome'] == 'delivery_unknown'
    assert first['reason'] == 'transport_exception'
    assert second['outcome'] == 'delivery_unknown'
    assert second['deduplicated'] is True


def test_qqa_acl_remains_final_authority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeGroupClient()
    monkeypatch.setattr(outbound, 'OUTBOUND_DEDUPE_PATH', tmp_path / 'outbound_dedupe.json')
    monkeypatch.setattr(outbound, 'group_message_access_decision', lambda _group_id: (False, 'group_not_allowed'))
    monkeypatch.setattr(outbound, '_outbound_message_transport', lambda *_args, **_kwargs: ('snowluma', client))

    result = _send(client)
    assert result['outcome'] == 'blocked'
    assert result['reason'] == 'group_not_allowed'
    assert client.calls == []


def test_controlled_endpoint_requires_token_and_rejects_foreign_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('QQMA_GROUP_SEND_TOKEN', 'expected-secret')
    client = TestClient(main.app)
    payload = {
        'lane': 'qqma_group_send_v1',
        'group_id': '111840729',
        'text': 'message',
        'idempotency_key': 'correction-111840729-20261025',
        'authorization_reason': 'verified owner request',
    }

    assert client.post('/api/v1/messages/send', json=payload).status_code == 401
    response = client.post(
        '/api/v1/messages/send',
        headers={'x-qqma-group-send-token': 'expected-secret'},
        json={**payload, 'transport': 'snowluma'},
    )
    assert response.status_code == 400
    assert response.json()['detail'] == 'qqma_group_send_foreign_fields'


def test_controlled_endpoint_binds_and_returns_confirmed_result(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('QQMA_GROUP_SEND_TOKEN', 'expected-secret')
    observed: list[dict[str, Any]] = []

    def fake_send(group_id: str, text: str, **kwargs: Any) -> dict[str, Any]:
        observed.append({'group_id': group_id, 'text': text, **kwargs})
        return {
            'success': True,
            'outcome': 'sent',
            'delivery_status': 'success',
            'reason': '',
            'group_id': group_id,
            'idempotency_key': kwargs['idempotency_key'],
            'text_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
            'deduplicated': False,
            'retry_safe': False,
            'message_id': 'msg-1',
            'transport': 'snowluma',
        }

    monkeypatch.setattr(main, 'send_group_text_exact', fake_send)
    payload = {
        'lane': 'qqma_group_send_v1',
        'group_id': '111840729',
        'text': '@1990236739 exact\n\nbody',
        'idempotency_key': 'correction-111840729-20261025',
        'authorization_reason': 'verified owner request',
    }
    response = TestClient(main.app).post(
        '/api/v1/messages/send',
        headers={'x-qqma-group-send-token': 'expected-secret'},
        json=payload,
    )

    assert response.status_code == 200
    assert response.json()['accepted'] is True
    assert response.json()['result']['message_id'] == 'msg-1'
    assert observed == [{
        'group_id': '111840729',
        'text': '@1990236739 exact\n\nbody',
        'idempotency_key': 'correction-111840729-20261025',
        'authorization_reason': 'verified owner request',
    }]


@pytest.mark.parametrize(
    ('outcome', 'delivery_status'),
    [
        ('delivery_unknown', 'unknown'),
        ('pending', 'unknown'),
    ],
)
def test_controlled_endpoint_never_accepts_unconfirmed_outcome(
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
    delivery_status: str,
) -> None:
    monkeypatch.setenv('QQMA_GROUP_SEND_TOKEN', 'expected-secret')

    def fake_send(group_id: str, text: str, **kwargs: Any) -> dict[str, Any]:
        return {
            'success': False,
            'outcome': outcome,
            'delivery_status': delivery_status,
            'reason': outcome,
            'group_id': group_id,
            'idempotency_key': kwargs['idempotency_key'],
            'text_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
            'deduplicated': outcome == 'pending',
            'retry_safe': False,
            'message_id': '',
            'transport': 'snowluma',
        }

    monkeypatch.setattr(main, 'send_group_text_exact', fake_send)
    response = TestClient(main.app).post(
        '/api/v1/messages/send',
        headers={'x-qqma-group-send-token': 'expected-secret'},
        json={
            'lane': 'qqma_group_send_v1',
            'group_id': '111840729',
            'text': 'message',
            'idempotency_key': 'correction-111840729-20261025',
            'authorization_reason': 'verified owner request',
        },
    )
    assert response.status_code == 502
    assert response.json()['accepted'] is False
    assert response.json()['result']['outcome'] == outcome


@pytest.mark.parametrize(
    ('field', 'value', 'detail'),
    [
        ('group_id', 111840729, 'invalid_group_id'),
        ('idempotency_key', 1234567890123456, 'invalid_idempotency_key'),
        ('authorization_reason', 123, 'invalid_authorization_reason'),
    ],
)
def test_controlled_endpoint_rejects_non_string_schema_fields(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: Any,
    detail: str,
) -> None:
    monkeypatch.setenv('QQMA_GROUP_SEND_TOKEN', 'expected-secret')
    payload: dict[str, Any] = {
        'lane': 'qqma_group_send_v1',
        'group_id': '111840729',
        'text': 'message',
        'idempotency_key': 'correction-111840729-20261025',
        'authorization_reason': 'verified owner request',
    }
    payload[field] = value
    response = TestClient(main.app).post(
        '/api/v1/messages/send',
        headers={'x-qqma-group-send-token': 'expected-secret'},
        json=payload,
    )
    assert response.status_code == 400
    assert response.json()['detail'] == detail


@pytest.mark.parametrize(
    ('field', 'value', 'detail'),
    [
        ('group_id', ' 111840729 ', 'invalid_group_id'),
        ('idempotency_key', ' correction-111840729-20261025 ', 'invalid_idempotency_key'),
        ('authorization_reason', ' verified owner request ', 'invalid_authorization_reason'),
    ],
)
def test_controlled_endpoint_rejects_padded_schema_fields(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: str,
    detail: str,
) -> None:
    monkeypatch.setenv('QQMA_GROUP_SEND_TOKEN', 'expected-secret')
    payload = {
        'lane': 'qqma_group_send_v1',
        'group_id': '111840729',
        'text': 'message',
        'idempotency_key': 'correction-111840729-20261025',
        'authorization_reason': 'verified owner request',
    }
    payload[field] = value
    response = TestClient(main.app).post(
        '/api/v1/messages/send',
        headers={'x-qqma-group-send-token': 'expected-secret'},
        json=payload,
    )
    assert response.status_code == 400
    assert response.json()['detail'] == detail


def test_controlled_endpoint_rejects_media_directives(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('QQMA_GROUP_SEND_TOKEN', 'expected-secret')
    response = TestClient(main.app).post(
        '/api/v1/messages/send',
        headers={'x-qqma-group-send-token': 'expected-secret'},
        json={
            'lane': 'qqma_group_send_v1',
            'group_id': '111840729',
            'text': 'MEDIA:/tmp/image.png',
            'idempotency_key': 'correction-111840729-20261025',
            'authorization_reason': 'verified owner request',
        },
    )
    assert response.status_code == 400
    assert response.json()['detail'] == 'media_directives_not_allowed'
