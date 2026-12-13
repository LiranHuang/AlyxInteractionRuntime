import sqlite3
import tempfile
import json
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from alyx_interaction_runtime.app.air_task_store import AirTaskStore, TaskConflict
from alyx_interaction_runtime.app.air_model_request import MODEL_RESPONSE_CONTRACT
from alyx_interaction_runtime.app.air_task_runtime import AirTaskRuntime


def test_admission_persistence_fence_and_identity(tmp_path):
    path = tmp_path / 'tasks.sqlite3'
    runtime = AirTaskRuntime(path)
    assert runtime.open_admission('a', 'one') == {'state': 'open', 'task_id': None}
    assert runtime.open_admission('a', 'one')['state'] == 'open'
    runtime.submit('task', 'a', 's', {'text': 'x'}, activate=False, admission_id='one')
    runtime.close()
    runtime = AirTaskRuntime(path)
    assert runtime.recover_admission('a', 'one') == {'state': 'committed', 'task_id': 'task'}
    assert runtime.status('task', 'a')['state'] == 'pending'
    assert runtime.recover_admission('a', 'one')['state'] == 'committed'
    runtime.submit('task', 'a', 's', {'text': 'x'}, activate=False, admission_id='one')
    with pytest.raises(TaskConflict):
        runtime.submit('task', 'a', 's', {'text': 'different'}, activate=False, admission_id='one')
    with pytest.raises(TaskConflict):
        runtime.submit('other', 'a', 's', {}, activate=False, admission_id='one')
    assert runtime.recover_admission('a', 'late')['state'] == 'cancelled'
    assert runtime.open_admission('a', 'late')['state'] == 'cancelled'
    with pytest.raises(TaskConflict):
        runtime.submit('late-task', 'a', 's', {}, activate=False, admission_id='late')
    with pytest.raises(TaskConflict):
        runtime.submit('missing', 'a', 's', {}, activate=False, admission_id='missing')
    runtime.open_admission('a', 'two')
    with pytest.raises(TaskConflict):
        runtime.submit('task', 'a', 's', {'text': 'x'}, activate=False, admission_id='two')
    assert runtime.cancel_admission('a', 'two')['state'] == 'cancelled'
    assert runtime.status('late-task', 'a') is None
    runtime.close()


def test_admission_submit_cancel_race(tmp_path):
    path = tmp_path / 'tasks.sqlite3'
    first = AirTaskRuntime(path)
    second = AirTaskRuntime(path)
    for i in range(30):
        admission = f'a{i}'
        task = f't{i}'
        first.open_admission('account', admission)
        barrier = threading.Barrier(2)
        def submit():
            barrier.wait()
            try:
                first.submit(task, 'account', 'session', {}, activate=False, admission_id=admission)
                return True
            except TaskConflict:
                return False
        def cancel():
            barrier.wait()
            return second.cancel_admission('account', admission)
        with ThreadPoolExecutor(max_workers=2) as pool:
            submitted = pool.submit(submit)
            cancelled = pool.submit(cancel)
            won, receipt = submitted.result(), cancelled.result()
        assert receipt == ({'state': 'committed', 'task_id': task} if won else {'state': 'cancelled', 'task_id': None})
        assert (first.status(task, 'account') is not None) == won
    first.close()
    second.close()


def _model_response(reply: str) -> dict:
    return {
        'contract': MODEL_RESPONSE_CONTRACT,
        'reply': reply,
        'safety': 'ok',
        'reason': '',
        'metadata': {},
        'backend_used': 'dsh',
    }


def _model_output(reply: str) -> str:
    annotation = {
        'contract': MODEL_RESPONSE_CONTRACT,
        'safety': 'ok',
        'reason': '',
        'metadata': {},
    }
    return f"{reply}\n{json.dumps(annotation, ensure_ascii=False)}"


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
    claim = store.claim('alyx', 'adapter')
    assert claim and {k: claim[k] for k in ('task_id','session_id','payload','backend_session_id')} == {'task_id': 't', 'session_id': 'group:1', 'payload': {'text': 'hello'}, 'backend_session_id': ''}
    store = AirTaskStore(store.db)
    claim = store.claim('alyx', 'adapter')
    assert claim and {k: claim[k] for k in ('task_id','session_id','payload','backend_session_id')} == {'task_id': 't', 'session_id': 'group:1', 'payload': {'text': 'hello'}, 'backend_session_id': ''}
    assert store.claim('alyx', 'other') is None
    assert store.result('t', 'alyx') is None
    with pytest.raises(TaskConflict):
        store.complete('t', 'alyx', 'other', claim['claim_epoch'], {'text': 'answer'})
    assert store.bind_session('t', 'alyx', 'adapter', 'dsh-session-1', claim['claim_epoch']) == {
        'session_id': 'group:1', 'backend_session_id': 'dsh-session-1',
    }
    assert store.bind_session('t', 'alyx', 'adapter', 'dsh-session-1', claim['claim_epoch'])['backend_session_id'] == 'dsh-session-1'
    # Recreating the DSH session rebinds the conversation instead of bricking it.
    assert store.bind_session('t', 'alyx', 'adapter', 'dsh-session-2', claim['claim_epoch']) == {
        'session_id': 'group:1', 'backend_session_id': 'dsh-session-2',
    }
    with pytest.raises(TaskConflict):
        store.bind_session('t', 'alyx', 'other-adapter', 'dsh-session-2', claim['claim_epoch'])
    store.complete('t', 'alyx', 'adapter', claim['claim_epoch'], {'text': 'answer'})
    store.complete('t', 'alyx', 'adapter', claim['claim_epoch'], {'text': 'answer'})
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
        store.complete('t', 'alyx', 'adapter', claim['claim_epoch'], {'text': 'different'})

    store.submit('t-next', 'alyx', 'group:1', {'text': 'continued'}, delivery_context=delivery)
    store.activate('t-next', 'alyx', 'group:1')
    next_claim = store.claim('alyx', 'adapter')
    assert next_claim and next_claim['task_id'] == 't-next' and next_claim['backend_session_id'] == 'dsh-session-2'
    store.complete('t-next', 'alyx', 'adapter', next_claim['claim_epoch'], {'text': 'continued answer'})
    assert store.result('t-next', 'alyx') == {'text': 'continued answer'}


def test_claim_rebinds_a_queued_task_whose_session_was_recreated():
    """A stale session id must not wedge the queue head forever."""
    store = AirTaskStore(sqlite3.connect(':memory:'))
    store.submit('t', 'alyx', 'group:1', {'text': 'hello'})
    store.activate('t', 'alyx', 'group:1')
    claim = store.claim('alyx', 'adapter')
    store.bind_session('t', 'alyx', 'adapter', 'dsh-session-old', claim['claim_epoch'])
    # The turn is abandoned: the task goes back to the queue still carrying the
    # session id it was handed out with.
    store.db.execute(
        "UPDATE air_tasks SET state='pending', owner=NULL, claim_lease_expires_at_ms=0 WHERE task_id='t'"
    )
    store.db.commit()

    # The adapter recreated that DSH session while the task was queued.
    store.db.execute(
        "UPDATE air_session_bindings SET backend_session_id='dsh-session-new' "
        "WHERE account='alyx' AND session_id='group:1' AND owner='adapter'"
    )
    store.db.commit()
    reclaimed = store.claim('alyx', 'adapter')
    assert reclaimed is not None and reclaimed['task_id'] == 't'
    assert reclaimed['backend_session_id'] == 'dsh-session-new'
    assert store.status('t', 'alyx')['state'] == 'claimed'


def test_in_flight_claim_still_rejects_a_recreated_session_binding():
    store = AirTaskStore(sqlite3.connect(':memory:'))
    store.submit('t', 'alyx', 'group:1', {'text': 'hello'})
    store.activate('t', 'alyx', 'group:1')
    claim = store.claim('alyx', 'adapter')
    store.bind_session('t', 'alyx', 'adapter', 'dsh-session-old', claim['claim_epoch'])
    store.db.execute(
        "UPDATE air_session_bindings SET backend_session_id='dsh-session-new' "
        "WHERE account='alyx' AND session_id='group:1' AND owner='adapter'"
    )
    store.db.commit()
    with pytest.raises(TaskConflict):
        store.claim('alyx', 'adapter')


def test_output_cursor_ack_rebinds_a_recreated_session():
    """ACK after a DSH session reset must adopt the live binding, not fail."""
    store = AirTaskStore(sqlite3.connect(':memory:'))
    store.submit('t', 'alyx', 'group:1', {'text': 'hello'})
    store.activate('t', 'alyx', 'group:1')
    claim = store.claim('alyx', 'adapter')
    store.bind_session('t', 'alyx', 'adapter', 'dsh-old', claim['claim_epoch'])
    store.complete('t', 'alyx', 'adapter', claim['claim_epoch'], {'text': 'ok'})
    assert store.advance_output_cursor('alyx', 'adapter', 'group:1', 'dsh-new', 7) == {
        'session_ref': 'group:1', 'output_cursor': 7,
    }
    assert store.advance_output_cursor('alyx', 'adapter', 'group:1', 'dsh-new', 9) == {
        'session_ref': 'group:1', 'output_cursor': 9,
    }
    # An unknown session is still a real conflict.
    with pytest.raises(TaskConflict):
        store.advance_output_cursor('alyx', 'adapter', 'group:missing', 'dsh-new', 1)


def test_proactive_send_rebinds_a_recreated_session():
    """A proactive output must still publish after the DSH session was recreated."""
    store = AirTaskStore(sqlite3.connect(':memory:'))
    delivery = {'request': {'scene': 'group'}, 'router': {'scene': 'group'}}
    store.submit('t', 'alyx', 'group:1', {'text': 'hello'}, delivery_context=delivery)
    store.activate('t', 'alyx', 'group:1')
    claim = store.claim('alyx', 'adapter')
    store.bind_session('t', 'alyx', 'adapter', 'dsh-old', claim['claim_epoch'])
    store.complete('t', 'alyx', 'adapter', claim['claim_epoch'], {'text': 'ok'})
    status = store.publish_backend_output(
        account='alyx', owner='adapter', event_id='evt-1', session_ref='group:1',
        backend_session_id='dsh-new', cursor=3, reply={'text': 'proactive'},
    )
    assert status['state'] == 'completed'
    assert status['backend_session_id'] == 'dsh-new'


def test_claim_expires_queued_work_older_than_the_patience_bound():
    """Backlog older than the age bound must never enter a model session."""
    store = AirTaskStore(sqlite3.connect(':memory:'))
    store.submit('stale', 'alyx', 'group:1', {'text': 'old'})
    store.activate('stale', 'alyx', 'group:1')
    store.submit('fresh', 'alyx', 'group:2', {'text': 'new'})
    store.activate('fresh', 'alyx', 'group:2')
    expired_at = int(time.time() * 1000) - store.max_task_age_ms - 60_000
    store.db.execute("UPDATE air_tasks SET created_at_ms=? WHERE task_id='stale'", (expired_at,))
    store.db.commit()

    claim = store.claim('alyx', 'adapter')
    assert claim is not None and claim['task_id'] == 'fresh'
    stale = store.status('stale', 'alyx')
    assert stale is not None and stale['state'] == 'failed'
    assert stale['failure_reason'] == 'stale_task_age'
    assert stale['delivery_state'] == 'not_applicable'


def test_claim_keeps_work_inside_the_patience_bound():
    store = AirTaskStore(sqlite3.connect(':memory:'))
    store.submit('recent', 'alyx', 'group:1', {'text': 'new'})
    store.activate('recent', 'alyx', 'group:1')
    inside = int(time.time() * 1000) - store.max_task_age_ms + 60_000
    store.db.execute("UPDATE air_tasks SET created_at_ms=? WHERE task_id='recent'", (inside,))
    store.db.commit()
    claim = store.claim('alyx', 'adapter')
    assert claim is not None and claim['task_id'] == 'recent'


def test_failed_claim_is_idempotent_terminal_and_does_not_block_next_task():
    store = AirTaskStore(sqlite3.connect(':memory:'))
    for task_id in ('bad', 'next'):
        store.submit(task_id, 'alyx', f'private:{task_id}', {'text': task_id})
        store.activate(task_id, 'alyx', f'private:{task_id}')
    bad_claim = store.claim('alyx', 'adapter')
    assert bad_claim['task_id'] == 'bad'
    store.fail('bad', 'alyx', 'adapter', bad_claim['claim_epoch'], 'model_response_contract_mismatch')
    store.fail('bad', 'alyx', 'adapter', bad_claim['claim_epoch'], 'model_response_contract_mismatch')
    status = store.status('bad', 'alyx')
    assert status['state'] == 'failed'
    assert status['failure_reason'] == 'model_response_contract_mismatch'
    assert status['delivery_state'] == 'not_applicable'
    # Replaying a settled failure stays idempotent: the first reason wins.
    store.fail('bad', 'alyx', 'adapter', bad_claim['claim_epoch'], 'different_reason')
    status = store.status('bad', 'alyx')
    assert status['state'] == 'failed'
    assert status['failure_reason'] == 'model_response_contract_mismatch'
    assert store.claim('alyx', 'adapter')['task_id'] == 'next'


def test_dsh_adapter_claims_business_tasks_as_model_session_owner():
    store = AirTaskStore(sqlite3.connect(':memory:'))
    for task_id, task_type in (
        ('catalog', 'arsenal_catalog_update_dispatch'),
        ('recharge', 'qqma_recharge_dispatch'),
        ('chat', 'chat'),
    ):
        store.submit(task_id, 'alyx', f'private:{task_id}', {'task_type': task_type, 'text': task_id})
        store.activate(task_id, 'alyx', f'private:{task_id}')
    claimed_ids = []
    for _ in range(3):
        claimed = store.claim('alyx', 'dsh-adapter')
        assert claimed
        claimed_ids.append(claimed['task_id'])
        store.fail(claimed['task_id'], 'alyx', 'dsh-adapter', claimed['claim_epoch'], 'test_complete')
    assert set(claimed_ids) == {'catalog', 'recharge', 'chat'}
    assert store.claim('alyx', 'dsh-adapter') is None


def test_claim_excludes_tasks_already_active_in_the_same_adapter_process():
    store = AirTaskStore(sqlite3.connect(':memory:'))
    for task_id in ('running', 'next'):
        store.submit(task_id, 'alyx', f'private:{task_id}', {'text': task_id})
        store.activate(task_id, 'alyx', f'private:{task_id}')
    running = store.claim('alyx', 'adapter')
    assert running['task_id'] == 'running'

    next_task = store.claim(
        'alyx', 'adapter', excluded_task_ids=(running['task_id'],),
    )

    assert next_task['task_id'] == 'next'
    assert store.status('running', 'alyx')['claim_epoch'] == running['claim_epoch']
    recovered = store.claim('alyx', 'adapter')
    assert recovered['task_id'] == 'running'
    assert recovered['claim_epoch'] == running['claim_epoch'] + 1


def test_idle_claim_does_not_compete_for_sqlite_writer_lock(tmp_path):
    path = tmp_path / 'air-tasks.sqlite3'
    reader = sqlite3.connect(path, timeout=0.01)
    writer = sqlite3.connect(path, timeout=0.01)
    try:
        store = AirTaskStore(reader)
        writer.execute('BEGIN IMMEDIATE')

        assert store.claim('alyx', 'adapter') is None
    finally:
        writer.rollback()
        writer.close()
        reader.close()


def test_archived_rebind_resets_the_old_backend_output_cursor():
    store = AirTaskStore(sqlite3.connect(':memory:'))
    store.submit('turn', 'alyx', 'group:1', {'text': 'hello'})
    store.activate('turn', 'alyx', 'group:1')
    claim = store.claim('alyx', 'adapter')
    store.bind_session('turn', 'alyx', 'adapter', 'old-backend', claim['claim_epoch'])
    store.advance_output_cursor('alyx', 'adapter', 'group:1', 'old-backend', 197)

    store.rebind_archived_session(
        'turn', 'alyx', 'adapter', 'old-backend', 'new-backend', claim['claim_epoch'],
    )

    binding = store.list_bindings('alyx', 'adapter')[0]
    assert binding['backend_session_id'] == 'new-backend'
    assert binding['output_cursor'] == 0


def test_stale_backend_cursor_reconciliation_is_guarded_by_cas_and_latest_seq():
    store = AirTaskStore(sqlite3.connect(':memory:'))
    store.submit('turn', 'alyx', 'group:1', {'text': 'hello'})
    store.activate('turn', 'alyx', 'group:1')
    claim = store.claim('alyx', 'adapter')
    store.bind_session('turn', 'alyx', 'adapter', 'backend', claim['claim_epoch'])
    store.advance_output_cursor('alyx', 'adapter', 'group:1', 'backend', 197)

    reconciled = store.reconcile_output_cursor(
        'alyx', 'adapter', 'group:1', 'backend', 197, 48,
    )

    assert reconciled['output_cursor'] == 0
    assert store.list_bindings('alyx', 'adapter')[0]['output_cursor'] == 0
    with pytest.raises(TaskConflict):
        store.reconcile_output_cursor('alyx', 'adapter', 'group:1', 'backend', 197, 48)
    with pytest.raises(ValueError):
        store.reconcile_output_cursor('alyx', 'adapter', 'group:1', 'backend', 48, 48)


def test_delivery_poll_is_read_only_without_new_pending_work():
    store = AirTaskStore(sqlite3.connect(':memory:'))
    statements = []
    store.db.set_trace_callback(statements.append)

    assert store.claim_delivery('alyx', 'air-outbound') is None
    assert not any(statement.lstrip().upper().startswith('BEGIN') for statement in statements)

    store.submit('ready', 'alyx', 'group:1', {'text': 'hello'})
    store.activate('ready', 'alyx', 'group:1')
    claim = store.claim('alyx', 'dsh')
    store.bind_session('ready', 'alyx', 'dsh', 'dsh-session-1', claim['claim_epoch'])
    store.complete('ready', 'alyx', 'dsh', claim['claim_epoch'], _model_response('answer'))
    statements.clear()

    delivery = store.claim_delivery('alyx', 'air-outbound')
    assert delivery and delivery['task_id'] == 'ready'
    assert any(statement.lstrip().upper().startswith('BEGIN IMMEDIATE') for statement in statements)

    statements.clear()
    assert store.claim_delivery('alyx', 'air-outbound') == delivery
    assert not any(statement.lstrip().upper().startswith('BEGIN') for statement in statements)


def test_hot_task_selection_queries_are_index_backed():
    store = AirTaskStore(sqlite3.connect(':memory:'))
    indexes = {
        row[1] for row in store.db.execute("PRAGMA index_list('air_tasks')")
    }
    assert {
        'air_tasks_claim_lease_type_idx',
        'air_tasks_claim_owner_type_idx',
        'air_tasks_pending_type_idx',
        'air_tasks_delivery_owner_idx',
        'air_tasks_delivery_pending_idx',
    } <= indexes

    plans = {
        'expired': store.db.execute(
            """EXPLAIN QUERY PLAN SELECT task_id FROM air_tasks
                 WHERE account=? AND state='claimed'
                   AND claim_lease_expires_at_ms<=? AND claim_attempts>=?""",
            ('alyx', 1, 3),
        ).fetchall(),
        'owner': store.db.execute(
            """EXPLAIN QUERY PLAN SELECT task_id FROM air_tasks
                 WHERE account=? AND owner=? AND state='claimed'
                 ORDER BY priority,rowid LIMIT 1""",
            ('alyx', 'dsh'),
        ).fetchall(),
        'pending': store.db.execute(
            """EXPLAIN QUERY PLAN SELECT task_id FROM air_tasks
                 WHERE account=? AND state='pending'
                 ORDER BY priority,rowid LIMIT 1""",
            ('alyx',),
        ).fetchall(),
        'delivery': store.db.execute(
            """EXPLAIN QUERY PLAN SELECT task_id FROM air_tasks
                 WHERE account=? AND state='completed' AND delivery_state='pending'
                 ORDER BY priority,rowid LIMIT 1""",
            ('alyx',),
        ).fetchall(),
        'startup_recovery': store.db.execute(
            """EXPLAIN QUERY PLAN UPDATE air_tasks SET delivery_state='pending'
                 WHERE account=? AND state='completed'
                   AND delivery_state='waiting_result'""",
            ('alyx',),
        ).fetchall(),
    }
    for name, rows in plans.items():
        detail = ' '.join(str(row[3]) for row in rows).upper()
        assert 'USING INDEX' in detail, (name, rows)
        assert 'SCAN AIR_TASKS' not in detail, (name, rows)


def test_startup_recovery_preserves_records_for_every_account():
    db = sqlite3.connect(':memory:')
    store = AirTaskStore(db)
    for account in ('alyx', 'other-account'):
        for state in ('pending', 'completed'):
            for delivery_state in ('waiting_result', 'pending', 'delivered'):
                task_id = f'{account}:{state}:{delivery_state}'
                store.submit(task_id, account, task_id, {'content': task_id})
                db.execute(
                    'UPDATE air_tasks SET state=?,delivery_state=? WHERE task_id=?',
                    (state, delivery_state, task_id),
                )
                db.commit()
    db.commit()
    before = {row[0]: row for row in db.execute('SELECT * FROM air_tasks')}
    columns = [row[1] for row in db.execute('PRAGMA table_info(air_tasks)')]
    state_index, delivery_index = columns.index('state'), columns.index('delivery_state')
    AirTaskStore(db)
    after = {row[0]: row for row in db.execute('SELECT * FROM air_tasks')}
    assert after.keys() == before.keys()
    for task_id, row in before.items():
        expected = list(row)
        if row[state_index] == 'completed' and row[delivery_index] == 'waiting_result':
            expected[delivery_index] = 'pending'
        assert after[task_id] == tuple(expected)
    plan = db.execute('EXPLAIN QUERY PLAN SELECT DISTINCT account FROM air_tasks').fetchall()
    assert all('COVERING INDEX' in str(row[3]).upper() for row in plan), plan
    db.close()

def test_priority_lease_recovery_fencing_and_dead_letter(monkeypatch):
    store = AirTaskStore(sqlite3.connect(':memory:'))
    clock = [1_000_000]
    monkeypatch.setattr(store, '_now_ms', lambda: clock[0])
    for task_id, task_type in (('proactive', 'group_proactive_topic'), ('chat', 'chat')):
        store.submit(task_id, 'alyx', f'session:{task_id}', {'task_type': task_type})
        store.activate(task_id, 'alyx', f'session:{task_id}')
    chat = store.claim('alyx', 'adapter', lease_ms=5_000, max_attempts=2)
    assert chat['task_id'] == 'chat'
    first_epoch = chat['claim_epoch']
    takeover = store.claim('alyx', 'adapter', lease_ms=5_000, max_attempts=2)
    assert takeover['claim_epoch'] > first_epoch
    with pytest.raises(TaskConflict):
        store.heartbeat('chat', 'alyx', 'adapter', first_epoch, lease_ms=5_000)
    clock[0] += 5_001
    proactive = store.claim('alyx', 'other', lease_ms=5_000, max_attempts=2)
    assert proactive['task_id'] == 'chat' and proactive['claim_attempt'] == 2
    clock[0] += 5_001
    next_task = store.claim('alyx', 'other', lease_ms=5_000, max_attempts=2)
    assert next_task['task_id'] == 'proactive'
    assert store.status('chat', 'alyx')['state'] == 'dead_letter'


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
        first.bind_session('run-1', 'alyx', 'dsh', 'dsh-session-1', claimed['claim_epoch'])
        first.close()

        recovered = AirTaskRuntime(path)
        assert recovered.claim('alyx', 'dsh')['backend_session_id'] == 'dsh-session-1'
        response = _model_output('answer')
        reclaim = recovered.claim('alyx', 'dsh')
        recovered.complete('run-1', 'alyx', 'dsh', reclaim['claim_epoch'], response)
        assert recovered.result('run-1', 'alyx') == {
            'text': 'answer',
            'contract': MODEL_RESPONSE_CONTRACT,
            'safety': 'ok',
            'reason': '',
            'metadata': {},
            'backend_used': 'dsh',
        }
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
            recovered.complete('run-1', 'alyx', 'dsh', reclaim['claim_epoch'], _model_output('different'))
        assert recovered.claim('leon', 'dsh') is None
        recovered.close()

