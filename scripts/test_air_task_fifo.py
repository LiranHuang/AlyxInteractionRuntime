import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from alyx_interaction_runtime.app.air_task_store import AirTaskStore, TaskConflict


def test_session_fifo_staged_exclusion_and_cross_session_priority():
    store = AirTaskStore(sqlite3.connect(':memory:'))
    store.submit('head', 'a', 's', {'task_type': 'group_proactive_topic'})
    store.submit('later', 'a', 's', {'task_type': 'chat'}, activate=True)
    store.submit('other-low', 'a', 'other', {'task_type': 'group_proactive_topic'}, activate=True)
    store.submit('other-high', 'a', 'third', {'task_type': 'chat'}, activate=True)
    claim = store.claim('a', 'one')
    assert claim['task_id'] == 'other-high'
    store.fail('other-high', 'a', 'one', claim['claim_epoch'], 'test')
    claim = store.claim('a', 'one')
    assert claim['task_id'] == 'other-low'
    store.fail('other-low', 'a', 'one', claim['claim_epoch'], 'test')
    assert store.claim('a', 'one') is None
    store.activate('head', 'a', 's')
    assert store.claim('a', 'one', excluded_task_ids=('head',)) is None
    claim = store.claim('a', 'one')
    assert claim['task_id'] == 'head'
    assert store.claim('a', 'two') is None
    assert store.claim('a', 'one', excluded_task_ids=('head',)) is None
    store.fail('head', 'a', 'one', claim['claim_epoch'], 'test')
    assert store.claim('a', 'two')['task_id'] == 'later'


def test_expiry_reclaim_and_fencing_preserve_session_fifo(monkeypatch):
    store = AirTaskStore(sqlite3.connect(':memory:'))
    clock = [1_000_000]
    monkeypatch.setattr(store, '_now_ms', lambda: clock[0])
    store.submit('head', 'a', 's', {'task_type': 'group_proactive_topic'}, activate=True)
    store.submit('later', 'a', 's', {'task_type': 'chat'}, activate=True)
    first = store.claim('a', 'old', lease_ms=5000, max_attempts=2)
    reclaim = store.claim('a', 'old', lease_ms=5000, max_attempts=2)
    assert reclaim['task_id'] == 'head' and reclaim['claim_epoch'] > first['claim_epoch']
    with pytest.raises(TaskConflict):
        store.complete('head', 'a', 'old', first['claim_epoch'], {})
    clock[0] += 5001
    recovered = store.claim('a', 'new', lease_ms=5000, max_attempts=2)
    assert recovered['task_id'] == 'head' and recovered['claim_attempt'] == 2
    with pytest.raises(TaskConflict):
        store.complete('head', 'a', 'old', reclaim['claim_epoch'], {})
    clock[0] += 5001
    assert store.claim('a', 'new', lease_ms=5000, max_attempts=2)['task_id'] == 'later'
    assert store.status('head', 'a')['state'] == 'dead_letter'


def test_concurrent_connections_cannot_claim_same_session(tmp_path):
    path = tmp_path / 'tasks.sqlite3'
    db = sqlite3.connect(path)
    store = AirTaskStore(db)
    for i in range(20):
        store.submit(f't{i}', 'a', 's', {'task_type': 'chat'}, activate=True)
    db.close()
    barrier = threading.Barrier(8)
    def claim(i):
        connection = sqlite3.connect(path, timeout=10)
        try:
            worker = AirTaskStore(connection)
            barrier.wait(timeout=10)
            return worker.claim('a', f'owner-{i}')
        finally:
            connection.close()
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(claim, range(8)))
    assert [item['task_id'] for item in claims if item] == ['t0']
    db = sqlite3.connect(path)
    try:
        assert db.execute("SELECT count(*) FROM air_tasks WHERE state='claimed'").fetchone()[0] == 1
    finally:
        db.close()
