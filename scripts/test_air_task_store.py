import sqlite3
import tempfile
from pathlib import Path

import pytest

from qq_agent_service.app.air_task_store import AirTaskStore, TaskConflict
from qq_agent_service.app.air_model_request import MODEL_RESPONSE_CONTRACT
from qq_agent_service.app.air_task_runtime import AirTaskRuntime


def _model_response(reply: str) -> dict:
    return {
        'contract': MODEL_RESPONSE_CONTRACT,
        'reply': reply,
        'safety': 'ok',
        'reason': '',
        'metadata': {},
        'backend_used': 'dsh',
    }


def test_task_identity_account_isolation_and_reply_idempotency():
    store = AirTaskStore(sqlite3.connect(':memory:'))
    delivery = {'scene': 'group', 'target_id': '1'}
    store.submit('t', 'alyx', 'group:1', {'text': 'hello'}, delivery_context=delivery)
    store.submit('t', 'alyx', 'group:1', {'text': 'hello'}, delivery_context=delivery)
    with pytest.raises(TaskConflict):
        store.submit('t', 'leon', 'group:1', {'text': 'hello'}, delivery_context=delivery)
    with pytest.raises(TaskConflict):
        store.submit('t', 'alyx', 'group:1', {'text': 'hello'}, delivery_context={'scene': 'private'})
    assert store.staged('alyx') == [{'task_id': 't', 'session_id': 'group:1', 'payload': {'text': 'hello'}}]
    assert store.staged('leon') == []
    assert store.claim('alyx', 'adapter') is None
    with pytest.raises(TaskConflict):
        store.activate('t', 'alyx', 'group:other')
    store.activate('t', 'alyx', 'group:1')
    store.activate('t', 'alyx', 'group:1')
    assert store.staged('alyx') == []
    assert store.claim('leon', 'adapter') is None
    assert store.claim('alyx', 'adapter') == {'task_id': 't', 'session_id': 'group:1', 'payload': {'text': 'hello'}, 'backend_session_id': ''}
    store = AirTaskStore(store.db)
    assert store.claim('alyx', 'adapter') == {'task_id': 't', 'session_id': 'group:1', 'payload': {'text': 'hello'}, 'backend_session_id': ''}
    assert store.claim('alyx', 'other') is None
    assert store.result('t', 'alyx') is None
    with pytest.raises(TaskConflict):
        store.complete('t', 'alyx', 'other', {'text': 'answer'})
    assert store.bind_session('t', 'alyx', 'adapter', 'dsh-session-1') == {
        'session_id': 'group:1', 'backend_session_id': 'dsh-session-1',
    }
    assert store.bind_session('t', 'alyx', 'adapter', 'dsh-session-1')['backend_session_id'] == 'dsh-session-1'
    with pytest.raises(TaskConflict):
        store.bind_session('t', 'alyx', 'adapter', 'other-session')
    store.complete('t', 'alyx', 'adapter', {'text': 'answer'})
    store.complete('t', 'alyx', 'adapter', {'text': 'answer'})
    assert store.result('t', 'alyx') == {'text': 'answer'}
    assert store.status('t', 'alyx')['delivery_state'] == 'pending'
    claimed_delivery = store.claim_delivery('alyx', 'air-outbound')
    assert claimed_delivery == {
        'task_id': 't', 'session_id': 'group:1', 'payload': {'text': 'hello'},
        'reply': {'text': 'answer'},
        'delivery_context': delivery, 'prepared_delivery': None, 'delivery_attempt': 1,
    }
    prepared = {'reply': 'final answer', 'audit_events': []}
    assert store.prepare_delivery('t', 'alyx', 'air-outbound', prepared) == prepared
    assert store.prepare_delivery('t', 'alyx', 'air-outbound', prepared) == prepared
    with pytest.raises(TaskConflict):
        store.prepare_delivery('t', 'alyx', 'air-outbound', {'reply': 'different'})
    store = AirTaskStore(store.db)
    claimed_delivery['prepared_delivery'] = prepared
    assert store.claim_delivery('alyx', 'air-outbound') == claimed_delivery
    assert store.claim_delivery('alyx', 'other-outbound') is None
    store.mark_delivered('t', 'alyx', 'air-outbound', {'message_id': 'qq-1'})
    store.mark_delivered('t', 'alyx', 'air-outbound', {'message_id': 'qq-1'})
    assert store.status('t', 'alyx')['delivery_state'] == 'delivered'
    with pytest.raises(TaskConflict):
        store.mark_delivered('t', 'alyx', 'air-outbound', {'message_id': 'qq-2'})
    assert store.result('t', 'leon') is None
    with pytest.raises(TaskConflict):
        store.complete('t', 'alyx', 'adapter', {'text': 'different'})

    store.submit('t-next', 'alyx', 'group:1', {'text': 'continued'}, delivery_context=delivery)
    store.activate('t-next', 'alyx', 'group:1')
    assert store.claim('alyx', 'adapter') == {
        'task_id': 't-next', 'session_id': 'group:1', 'payload': {'text': 'continued'},
        'backend_session_id': 'dsh-session-1',
    }
    store.complete('t-next', 'alyx', 'adapter', {'text': 'continued answer'})
    assert store.result('t-next', 'alyx') == {'text': 'continued answer'}


def test_failed_claim_is_idempotent_terminal_and_does_not_block_next_task():
    store = AirTaskStore(sqlite3.connect(':memory:'))
    for task_id in ('bad', 'next'):
        store.submit(task_id, 'alyx', f'private:{task_id}', {'text': task_id})
        store.activate(task_id, 'alyx', f'private:{task_id}')
    assert store.claim('alyx', 'adapter')['task_id'] == 'bad'
    store.fail('bad', 'alyx', 'adapter', 'model_response_contract_mismatch')
    store.fail('bad', 'alyx', 'adapter', 'model_response_contract_mismatch')
    status = store.status('bad', 'alyx')
    assert status['state'] == 'failed'
    assert status['failure_reason'] == 'model_response_contract_mismatch'
    assert status['delivery_state'] == 'not_applicable'
    with pytest.raises(TaskConflict):
        store.fail('bad', 'alyx', 'adapter', 'different_reason')
    assert store.claim('alyx', 'adapter')['task_id'] == 'next'


def test_staged_recovery_across_connections():
    uri = 'file:air-task-recovery-test?mode=memory&cache=shared'
    first = sqlite3.connect(uri, uri=True)
    second = sqlite3.connect(uri, uri=True)
    try:
        AirTaskStore(first).submit('run-1', 'alyx', 'session-1', {'text': 'hello'})
        first.close()
        recovered = AirTaskStore(second)
        assert recovered.staged('alyx')[0]['task_id'] == 'run-1'
        assert recovered.claim('alyx', 'adapter') is None
        recovered.activate('run-1', 'alyx', 'session-1')
        assert recovered.claim('alyx', 'adapter')['task_id'] == 'run-1'
    finally:
        second.close()


def test_runtime_persists_claim_binding_and_reply_across_restart():
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / 'air_tasks.sqlite3'
        first = AirTaskRuntime(path)
        first.submit('run-1', 'alyx', 'group:1', {'text': 'hello'}, activate=True)
        claimed = first.claim('alyx', 'dsh')
        assert claimed and claimed['backend_session_id'] == ''
        first.bind_session('run-1', 'alyx', 'dsh', 'dsh-session-1')
        first.close()

        recovered = AirTaskRuntime(path)
        assert recovered.claim('alyx', 'dsh')['backend_session_id'] == 'dsh-session-1'
        response = _model_response('answer')
        recovered.complete('run-1', 'alyx', 'dsh', response)
        assert recovered.result('run-1', 'alyx') == response
        assert recovered.status('run-1', 'alyx')['state'] == 'completed'
        first_delivery = recovered.claim_delivery('alyx', 'air-outbound')
        assert first_delivery and first_delivery['delivery_attempt'] == 1
        recovered.close()

        recovered = AirTaskRuntime(path)
        assert recovered.claim_delivery('alyx', 'air-outbound') == first_delivery
        recovered.release_delivery('run-1', 'alyx', 'air-outbound', 'snowluma_unavailable')
        second_delivery = recovered.claim_delivery('alyx', 'air-outbound')
        assert second_delivery and second_delivery['delivery_attempt'] == 2
        delivered = recovered.mark_delivered(
            'run-1', 'alyx', 'air-outbound', {'message_id': 'qq-1'},
        )
        assert delivered['delivery_state'] == 'delivered'
        assert delivered['delivery_attempts'] == 2
        assert delivered['delivery_error'] == ''
        with pytest.raises(TaskConflict):
            recovered.complete('run-1', 'alyx', 'dsh', _model_response('different'))
        assert recovered.claim('leon', 'dsh') is None
        recovered.close()
