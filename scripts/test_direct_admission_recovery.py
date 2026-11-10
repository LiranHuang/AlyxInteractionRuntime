import threading
import multiprocessing

import pytest

from alyx_interaction_runtime.app.air_task_runtime import AirTaskRuntime
from alyx_interaction_runtime.app import air_task_runtime
from plugins.interaction_trigger import runtime


def _reserve_in_child(state_path, db_path, conn, commit):
    from pathlib import Path
    from alyx_interaction_runtime.app import air_task_runtime as task_module
    from plugins.interaction_trigger import runtime as trigger
    trigger.STATE_PATH = Path(state_path)
    tasks = task_module.AirTaskRuntime(db_path)
    task_module.get_air_task_runtime = lambda: tasks
    admission = trigger.recent_unread_context_for_message(group_id='g', message_id='2', account_id='a')['_air_admission_id']
    if commit:
        tasks.submit('child-task', 'a', 'group:g', {}, activate=True, admission_id=admission)
    conn.send(admission)
    conn.recv()


@pytest.mark.parametrize('commit', [False, True])
def test_real_process_death_recovery_and_late_submit(setup, tmp_path, commit):
    context = multiprocessing.get_context('spawn')
    parent, child = context.Pipe()
    process = context.Process(target=_reserve_in_child, args=(str(runtime.STATE_PATH), str(tmp_path / 'tasks.sqlite3'), child, commit))
    process.start()
    child.close()
    try:
        assert parent.poll(20)
        admission = parent.recv()
        runtime.run_once()
        assert setup.open_admission('a', admission)['state'] == ('committed' if commit else 'open')
        assert runtime._read_state()['group_tick_batches']['direct_reservations']['g']['admission_id'] == admission
        process.terminate()
        process.join(10)
        assert not process.is_alive()
        runtime._recover_local_direct_reservations()
        assert not runtime._read_state()['group_tick_batches']['direct_reservations']
        assert setup.open_admission('a', admission)['state'] == ('committed' if commit else 'cancelled')
        if not commit:
            with pytest.raises(ValueError):
                setup.submit('late', 'a', 'group:g', {}, activate=True, admission_id=admission)
            assert runtime._read_state()['group_tick_batches']['history'][0]['message_ids'] == ['1', '2', '3']
        else:
            assert runtime._read_state()['group_tick_batches']['history'][0]['message_ids'] == ['3']
    finally:
        if process.is_alive():
            process.terminate()
            process.join(10)
        parent.close()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, 'STATE_PATH', tmp_path / 'scheduler.json')
    task_runtime = AirTaskRuntime(tmp_path / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
    monkeypatch.setattr(air_task_runtime, 'get_air_task_runtime', lambda: task_runtime)
    rows = [{'message_id': str(i), 'user_id': '100', 'text': str(i), 'recorded_at': 1} for i in range(1, 4)]
    batch = runtime._sealed_batch('g', rows, seal_reason='count_10', sealed_at=10, window_started_at=1, window_deadline_at=20)
    runtime._write_state({'group_tick_batches': {'groups': {}, 'history': [batch]}})
    yield task_runtime
    task_runtime.close()


def reserve():
    return runtime.recent_unread_context_for_message(group_id='g', message_id='2', account_id='a')['_air_admission_id']


def test_missing_qq_id_is_stable_internal_entry_and_fenced(setup, monkeypatch):
    monkeypatch.setattr(runtime, '_SELF_USER_IDS_PROVIDER', lambda: {'999'})
    runtime._write_state({'group_tick_batches': {'groups': {}, 'history': []}})
    args = dict(group_id='g', user_id='100', message_id='', text='hello', ingress_event_id='accepted-1')
    assert runtime.record_group_batch_message(**args)['recorded']
    assert runtime.record_group_batch_message(**args)['duplicate']
    context = runtime.recent_unread_context_for_message(group_id='g', message_id='', account_id='a', ingress_event_id='accepted-1')
    admission = context.pop('_air_admission_id')
    entry = context.pop('_air_current_entry_id')
    assert entry.startswith('ingress-') and context['entries'][0]['message_id'] == ''
    assert context['batch_message_ids'] == []
    assert runtime._topic_payload('g', context)['reply_delivery']['allowed_reply_targets'] == []
    task = {'group_recent_context': context, 'current_speaker': {'user_id': '100', 'group_id': 'g', 'entry_id': entry, 'message_id': ''}, 'current_user_message': 'hello', 'reply_delivery': {'direct_bot_mention': True}, '_air_session_id': 'group:g', '_openclaw_ingress': {'account_id': 'a'}, 'message_id': 'internal-task'}
    setup.submit_model_task(task, {}, admission_id=admission)
    assert runtime.finish_direct_reservation(group_id='g', message_id='', entry_id=entry, admission_id=admission)['state'] == 'committed'
    assert not runtime._read_state()['group_tick_batches']['groups']['g']['pending']


def test_missing_qq_id_payload_mismatch_stays_held(setup, monkeypatch):
    monkeypatch.setattr(runtime, '_SELF_USER_IDS_PROVIDER', lambda: {'999'})
    runtime._write_state({'group_tick_batches': {'groups': {}, 'history': []}})
    runtime.record_group_batch_message(group_id='g', user_id='100', message_id='', text='hello', ingress_event_id='e')
    context = runtime.recent_unread_context_for_message(group_id='g', message_id='', account_id='a', ingress_event_id='e')
    admission = context.pop('_air_admission_id'); entry = context.pop('_air_current_entry_id')
    setup.submit('task', 'a', 'group:g', {'group_recent_context': context, 'current_speaker': {'entry_id': 'wrong'}}, activate=True, admission_id=admission)
    with pytest.raises(RuntimeError, match='payload identity mismatch'):
        runtime.finish_direct_reservation(group_id='g', message_id='', entry_id=entry, admission_id=admission)
    assert runtime._read_state()['group_tick_batches']['direct_reservations']['g']['entry_id'] == entry


def test_group_pair_at_nine_seals_without_losing_order(setup, monkeypatch):
    monkeypatch.setattr(runtime, '_SELF_USER_IDS_PROVIDER', lambda: {'999'})
    runtime._write_state({'group_tick_batches': {'groups': {}, 'history': []}})
    for i in range(9):
        runtime.record_group_batch_message(group_id='g', user_id='100', message_id=str(i + 1), text='x')
    result = runtime.record_group_instruction_pair(group_id='g', user_id='100', message_id='10', user_text='command', assistant_text='reply', delivery_id='delivery')
    assert result['recorded']
    assert runtime.record_group_instruction_pair(group_id='g', user_id='100', message_id='10', user_text='command', assistant_text='reply', delivery_id='delivery')['duplicate']
    data = runtime._read_state()['group_tick_batches']
    assert len(data['history'][0]['messages']) == 9
    rows = data['groups']['g']['pending']
    assert [(r['role'], r['text']) for r in rows] == [('user', 'command'), ('assistant', 'reply')]
    assert rows[0]['message_id'] == '10' and rows[1]['message_id'] == ''
    with pytest.raises(RuntimeError, match='earlier group batch'):
        runtime.recent_unread_context_for_message(group_id='g', message_id='10', account_id='a')
    assert runtime._claim_batch_side(data['history'][0], 'tick', runtime._now())


def test_pair_remains_whole_after_active_reservation_recovery(setup, monkeypatch):
    monkeypatch.setattr(runtime, '_SELF_USER_IDS_PROVIDER', lambda: {'999'})
    runtime._write_state({'group_tick_batches': {'groups': {}, 'history': []}})
    for i in range(1, 10):
        runtime.record_group_batch_message(group_id='g', user_id='100', message_id=str(i), text='x')
    admission = runtime.recent_unread_context_for_message(group_id='g', message_id='9', account_id='a')['_air_admission_id']
    runtime.record_group_instruction_pair(group_id='g', user_id='100', message_id='10', user_text='command', assistant_text='reply', delivery_id='d')
    data = runtime._read_state()['group_tick_batches']
    assert not data['history'] and len(data['groups']['g']['pending']) == 11
    assert runtime.finish_direct_reservation(group_id='g', message_id='9', admission_id=admission)['state'] == 'cancelled'
    with runtime._state_lock():
        state = runtime._read_state()
        runtime._seal_due_partial_batches(state, runtime._now())
        runtime._write_state(state)
    data = runtime._read_state()['group_tick_batches']
    assert len(data['history'][0]['messages']) == 9
    assert [row['text'] for row in data['groups']['g']['pending']] == ['command', 'reply']
    assert runtime._claim_batch_side(data['history'][0], 'tick', runtime._now())


def test_direct_cannot_consume_only_user_half_of_pair(setup, monkeypatch):
    monkeypatch.setattr(runtime, '_SELF_USER_IDS_PROVIDER', lambda: {'999'})
    runtime._write_state({'group_tick_batches': {'groups': {}, 'history': []}})
    runtime.record_group_instruction_pair(group_id='g', user_id='100', message_id='10', user_text='command', assistant_text='reply', delivery_id='d')
    with pytest.raises(RuntimeError, match='split instruction pair'):
        runtime.recent_unread_context_for_message(group_id='g', message_id='10', account_id='a')
    runtime.record_group_batch_message(group_id='g', user_id='100', message_id='11', text='next')
    context = runtime.recent_unread_context_for_message(group_id='g', message_id='11', account_id='a')
    assert [row['text'] for row in context['entries']] == ['command', 'reply', 'next']
    runtime.finish_direct_reservation(group_id='g', message_id='11', admission_id=context['_air_admission_id'])


def test_active_reservation_not_cancelled_then_finish_fences_late_submit(setup):
    admission = reserve()
    runtime.run_once()
    assert setup.open_admission('a', admission)['state'] == 'open'
    assert runtime.finish_direct_reservation(group_id='g', message_id='2', admission_id=admission)['state'] == 'cancelled'
    with pytest.raises(ValueError):
        setup.submit('task', 'a', 'group:g', {}, activate=True, admission_id=admission)
    assert len(runtime._read_state()['group_tick_batches']['history'][0]['messages']) == 3


def test_committed_reservation_consumed_and_remainder_preserved(setup):
    admission = reserve()
    setup.submit('task', 'a', 'group:g', {}, activate=True, admission_id=admission)
    assert runtime.finish_direct_reservation(group_id='g', message_id='2', admission_id=admission)['state'] == 'committed'
    assert runtime._read_state()['group_tick_batches']['history'][0]['message_ids'] == ['3']
    assert runtime.finish_direct_reservation(group_id='g', message_id='2', admission_id=admission)['state'] == 'reservation_missing'


def test_unknown_process_is_not_cancelled(setup, monkeypatch):
    admission = reserve()
    monkeypatch.setattr(runtime, '_PROCESS_ID', 'new-process')
    runtime.run_once()
    assert setup.open_admission('a', admission)['state'] == 'open'
    assert runtime._read_state()['group_tick_batches']['direct_reservations']['g']['admission_id'] == admission
    runtime._ACTIVE_DIRECT_ADMISSIONS.discard(admission)


def test_committed_unknown_process_is_consumed_on_restart(setup, monkeypatch):
    admission = reserve()
    setup.submit('task', 'a', 'group:g', {}, activate=True, admission_id=admission)
    runtime._ACTIVE_DIRECT_ADMISSIONS.discard(admission)
    monkeypatch.setattr(runtime, '_PROCESS_ID', 'new-process')
    monkeypatch.setattr(runtime, '_submit_payload', lambda *args, **kwargs: {'submitted': True})
    runtime.run_once()
    assert not runtime._read_state()['group_tick_batches']['direct_reservations']
    assert all('2' not in row.get('message_ids', []) for row in runtime._read_state()['group_tick_batches']['history'])


def test_failed_recovery_remains_held_and_scheduler_retries(setup, monkeypatch):
    admission = reserve()
    original = setup.recover_admission
    monkeypatch.setattr(setup, 'recover_admission', lambda *args: (_ for _ in ()).throw(RuntimeError('unavailable')))
    with pytest.raises(RuntimeError):
        runtime.finish_direct_reservation(group_id='g', message_id='2', admission_id=admission)
    assert runtime._read_state()['group_tick_batches']['direct_reservations']['g']['admission_id'] == admission
    monkeypatch.setattr(setup, 'recover_admission', original)
    monkeypatch.setattr(runtime, '_submit_payload', lambda *args, **kwargs: {'submitted': True})
    runtime.run_once()
    assert setup.open_admission('a', admission)['state'] == 'cancelled'
    assert not runtime._read_state()['group_tick_batches']['direct_reservations']


def test_unknown_owner_legacy_reservation_stays_held(setup):
    data = runtime._read_state()
    data['group_tick_batches']['direct_reservations'] = {'g': {'message_id': '2', 'message_ids': ['1', '2']}}
    runtime._write_state(data)
    runtime.run_once()
    assert runtime._read_state()['group_tick_batches']['direct_reservations']['g']['message_id'] == '2'
