import sqlite3

import pytest

from qq_agent_service.app.air_task_store import AirTaskStore, TaskConflict


def test_task_identity_account_isolation_and_reply_idempotency():
    store = AirTaskStore(sqlite3.connect(':memory:'))
    store.submit('t', 'alyx', 'group:1', {'text': 'hello'})
    store.submit('t', 'alyx', 'group:1', {'text': 'hello'})
    with pytest.raises(TaskConflict):
        store.submit('t', 'leon', 'group:1', {'text': 'hello'})
    assert store.claim('alyx', 'adapter') is None
    with pytest.raises(TaskConflict):
        store.activate('t', 'alyx', 'group:other')
    store.activate('t', 'alyx', 'group:1')
    store.activate('t', 'alyx', 'group:1')
    assert store.claim('leon', 'adapter') is None
    assert store.claim('alyx', 'adapter') == {'task_id': 't', 'session_id': 'group:1', 'payload': {'text': 'hello'}}
    store = AirTaskStore(store.db)
    assert store.claim('alyx', 'adapter') == {'task_id': 't', 'session_id': 'group:1', 'payload': {'text': 'hello'}}
    assert store.claim('alyx', 'other') is None
    assert store.result('t', 'alyx') is None
    with pytest.raises(TaskConflict):
        store.complete('t', 'alyx', 'other', {'text': 'answer'})
    store.complete('t', 'alyx', 'adapter', {'text': 'answer'})
    store.complete('t', 'alyx', 'adapter', {'text': 'answer'})
    assert store.result('t', 'alyx') == {'text': 'answer'}
    assert store.result('t', 'leon') is None
    with pytest.raises(TaskConflict):
        store.complete('t', 'alyx', 'adapter', {'text': 'different'})
