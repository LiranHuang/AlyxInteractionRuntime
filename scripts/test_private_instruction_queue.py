from concurrent.futures import ThreadPoolExecutor
import multiprocessing
import json
import subprocess
import sys

import pytest

from alyx_interaction_runtime.app import state


def _crash_private_owner(path, db, pipe):
    from pathlib import Path
    from alyx_interaction_runtime.app import state, air_task_runtime
    state.STATE_PATH = Path(path)
    task = air_task_runtime.AirTaskRuntime(db, model_output_fields_provider=lambda: [])
    air_task_runtime.get_air_task_runtime = lambda: task
    state.reserve_private_instruction_turns('a', 'u', 'crashed')
    pipe.send(True)
    pipe.recv()


def test_crashed_private_owner_recovers_before_next_reservation(private_runtime):
    state.append_turn('u', '', 'user', 'first', instruction_interaction=True, account_id='a')
    ctx = multiprocessing.get_context('spawn')
    parent, child = ctx.Pipe()
    proc = ctx.Process(target=_crash_private_owner, args=(str(state.STATE_PATH), str(private_runtime.path), child))
    proc.start()
    child.close()
    try:
        assert parent.poll(20) and parent.recv()
        with pytest.raises(RuntimeError, match='already active'):
            state.reserve_private_instruction_turns('a', 'u', 'next')
        proc.terminate()
        proc.join(10)
        rows = state.reserve_private_instruction_turns('a', 'u', 'next')
        assert [row['text'] for row in rows] == ['first']
        with pytest.raises(ValueError):
            _submit_private(private_runtime, 'a', 'u', 'crashed', rows)
        assert state.finish_private_instruction_reservation('a', 'u', 'next')['state'] == 'cancelled'
    finally:
        if proc.is_alive():
            proc.terminate()
            proc.join(10)
        parent.close()


def test_private_outbound_once_is_atomic_and_survives_history_trimming(private_runtime):
    def record(_):
        return state.append_private_outbound_once('a', 'u', 'delivery', 'reply', message_id='123')
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(record, range(16)))
    assert sum(result['recorded'] for result in results) == 1
    assert sum(result['duplicate'] for result in results) == 15
    rows = state.reserve_private_instruction_turns('a', 'u', 'outbound-once')
    assert len(rows) == 1 and rows[0]['text'] == 'reply' and rows[0]['message_id'] == '123'
    _submit_private(private_runtime, 'a', 'u', 'outbound-once', rows)
    assert state.finish_private_instruction_reservation('a', 'u', 'outbound-once')['state'] == 'committed'
    for i in range(25):
        state.append_turn('u', '', 'user', f'new-{i}', account_id='a')
    assert all(row.get('content') != 'reply' for row in state.get_recent('u', '', limit=30))
    assert record(0)['duplicate']
    for kwargs in ({'text': 'different', 'message_id': '123'},
                   {'text': 'reply', 'message_id': '124'},
                   {'text': 'reply', 'message_id': '123', 'instruction_interaction': False}):
        with pytest.raises(RuntimeError, match='identity collision'):
            state.append_private_outbound_once('a', 'u', 'delivery', **kwargs)
    assert state.append_private_outbound_once('b', 'u', 'delivery', 'reply')['recorded']
    assert state.append_private_outbound_once('a', 'other', 'delivery', 'reply')['recorded']


def test_private_outbound_once_failed_save_does_not_record(private_runtime, monkeypatch):
    save = state._save
    def fail(_):
        raise OSError('write failed')
    monkeypatch.setattr(state, '_save', fail)
    with pytest.raises(OSError, match='write failed'):
        state.append_private_outbound_once('a', 'u', 'd', 'reply')
    monkeypatch.setattr(state, '_save', save)
    assert state.append_private_outbound_once('a', 'u', 'd', 'reply')['recorded']
    assert state.append_private_outbound_once('a', 'u', 'd', 'reply')['duplicate']
    assert len(state.private_unread_instruction_turns('u', account_id='a')) == 1


def test_private_pair_identity_and_real_message_ids(private_runtime):
    result = state.append_private_instruction_pair('a', 'u', 'command', 'result', '100', None)
    assert result['recorded']
    assert state.append_private_instruction_pair('a', 'u', 'command', 'result', '100', None)['duplicate']
    with pytest.raises(RuntimeError):
        state.append_private_instruction_pair('a', 'u', 'changed', 'result', '100', None)
    rows = state.private_unread_instruction_turns('u', account_id='a')
    assert rows[0]['message_id'] == '100'
    assert rows[1]['entry_id'] == rows[1]['id'] and 'message_id' not in rows[1]
    assert state.append_private_instruction_pair('a', 'u', 'other', 'result')['recorded']
    assert state.append_private_instruction_pair('a', 'u', 'other', 'result')['recorded']


@pytest.mark.parametrize('inbound', ['101', None])
def test_private_pair_crossing_batch_boundary_is_consumed_together(private_runtime, inbound):
    for i in range(11):
        state.append_turn('u', '', 'user', f'single-{i}', instruction_interaction=True, account_id='a')
    state.append_private_instruction_pair('a', 'u', 'paired command', 'paired reply', inbound)
    state.append_turn('u', '', 'user', 'later', instruction_interaction=True, account_id='a')
    rows = state.reserve_private_instruction_turns('a', 'u', 'boundary')
    assert len(rows) == 13
    assert [row['text'] for row in rows[-2:]] == ['paired command', 'paired reply']
    _submit_private(private_runtime, 'a', 'u', 'boundary', rows)
    assert state.finish_private_instruction_reservation('a', 'u', 'boundary')['state'] == 'committed'
    assert [row['text'] for row in state.private_unread_instruction_turns('u', account_id='a')] == ['later']


def test_legacy_inbound_pair_crossing_boundary(private_runtime):
    for i in range(11):
        state.append_turn('u', '', 'user', f'single-{i}', instruction_interaction=True, account_id='a')
    state.append_private_instruction_pair('a', 'u', 'old command', 'old reply', 'old-id')
    data = json.loads(state.STATE_PATH.read_text(encoding='utf-8'))
    for row in data['p:u'][-2:]:
        del row['pair_id']
    state.STATE_PATH.write_text(json.dumps(data), encoding='utf-8')
    rows = state.reserve_private_instruction_turns('a', 'u', 'legacy-pair')
    assert [row['text'] for row in rows[-2:]] == ['old command', 'old reply']
    assert len(rows) == 13
    assert state.finish_private_instruction_reservation('a', 'u', 'legacy-pair')['state'] == 'cancelled'


def test_private_unread_backlog_is_fifo_and_not_evicted(tmp_path, monkeypatch):
    monkeypatch.setattr(state, 'STATE_PATH', tmp_path / 'state.json')
    for i in range(25):
        state.append_turn('111', '', 'user', f'command-{i}', instruction_interaction=True)
    for i in range(30):
        state.append_turn('111', '', 'user', f'ordinary-{i}')
    state.append_turn('222', '', 'user', 'other', instruction_interaction=True)
    first = state.private_unread_instruction_turns('111')
    assert [x['text'] for x in first] == [f'command-{i}' for i in range(12)]
    state.consume_private_instruction_turns('111', [x['id'] for x in first])
    second = state.private_unread_instruction_turns('111')
    assert [x['text'] for x in second] == [f'command-{i}' for i in range(12, 24)]
    assert [x['text'] for x in state.private_unread_instruction_turns('222')] == ['other']


def test_long_instruction_tail_reaches_model(tmp_path, monkeypatch):
    from alyx_interaction_runtime.app.air_model_request import build_model_request
    monkeypatch.setattr(state, 'STATE_PATH', tmp_path / 'state.json')
    message = '甲' * 1300 + '不可忽略的末尾'
    state.append_turn('111', '', 'user', message, instruction_interaction=True)
    rows = state.private_unread_instruction_turns('111')
    rendered = build_model_request({'current_user_message': '继续', 'current_speaker': {'user_id': '111'}, 'private_instruction_context': rows})['content'][0]['text']
    assert message in rendered


def test_corrupted_state_never_gets_overwritten(tmp_path, monkeypatch):
    path = tmp_path / 'state.json'
    path.write_text('{broken', encoding='utf-8')
    monkeypatch.setattr(state, 'STATE_PATH', path)
    with pytest.raises(RuntimeError, match='conversation state unreadable'):
        state.append_turn('111', '', 'user', 'new')
    assert path.read_text(encoding='utf-8') == '{broken'


def test_parallel_private_appends_do_not_overwrite(tmp_path, monkeypatch):
    monkeypatch.setattr(state, 'STATE_PATH', tmp_path / 'state.json')
    def add(i):
        state.append_turn('111', '', 'user', f'command-{i}', instruction_interaction=True)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(add, range(30)))
    first = state.private_unread_instruction_turns('111')
    seen = [row['text'] for row in first]
    state.consume_private_instruction_turns('111', [row['id'] for row in first])
    second = state.private_unread_instruction_turns('111')
    seen.extend(row['text'] for row in second)
    state.consume_private_instruction_turns('111', [row['id'] for row in second])
    seen.extend(row['text'] for row in state.private_unread_instruction_turns('111'))
    assert set(seen) == {f'command-{i}' for i in range(30)}
    assert len(seen) == 30


@pytest.fixture
def private_runtime(tmp_path, monkeypatch):
    from alyx_interaction_runtime.app import air_task_runtime
    monkeypatch.setattr(state, 'STATE_PATH', tmp_path / 'state.json')
    runtime = air_task_runtime.AirTaskRuntime(tmp_path / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
    monkeypatch.setattr(air_task_runtime, 'get_air_task_runtime', lambda: runtime)
    yield runtime
    runtime.close()


def _submit_private(runtime, account, user, admission, rows, *, message='next'):
    return runtime.submit_model_task({
        'message_id': message,
        'current_user_message': '继续',
        'current_speaker': {'user_id': user},
        'private_instruction_context': rows,
        '_openclaw_ingress': {'account_id': account},
        '_air_session_id': f'private:{user}',
        '_air_execution_profile': {'message_mode': 'current_user_message'},
    }, {}, admission_id=admission)


def test_private_reservation_commit_is_precise_and_account_isolated(private_runtime):
    state.append_turn('u', '', 'user', 'legacy', instruction_interaction=True)
    for i in range(15):
        state.append_turn('u', '', 'user', f'a-{i}', instruction_interaction=True, account_id='a')
    state.append_turn('u', '', 'user', 'b', instruction_interaction=True, account_id='b')
    rows = state.reserve_private_instruction_turns('a', 'u', 'one')
    assert [r['text'] for r in rows] == [f'a-{i}' for i in range(12)]
    with pytest.raises(RuntimeError, match='already active'):
        state.reserve_private_instruction_turns('a', 'u', 'one')
    with pytest.raises(RuntimeError, match='already active'):
        state.reserve_private_instruction_turns('a', 'u', 'two')
    assert [r['text'] for r in state.reserve_private_instruction_turns('b', 'u', 'other')] == ['b']
    _submit_private(private_runtime, 'a', 'u', 'one', rows)
    assert state.finish_private_instruction_reservation('a', 'u', 'one')['state'] == 'committed'
    assert [r['text'] for r in state.private_unread_instruction_turns('u', account_id='a')] == ['a-12', 'a-13', 'a-14']
    assert [r['text'] for r in state.private_unread_instruction_turns('u')] == ['legacy']
    assert state.finish_private_instruction_reservation('b', 'u', 'other')['state'] == 'cancelled'
    assert [r['text'] for r in state.private_unread_instruction_turns('u', account_id='b')] == ['b']


def test_private_reservation_mismatch_never_consumes(private_runtime):
    state.append_turn('u', '', 'user', 'first', instruction_interaction=True, account_id='a')
    rows = state.reserve_private_instruction_turns('a', 'u', 'mismatch')
    _submit_private(private_runtime, 'a', 'u', 'mismatch', [])
    with pytest.raises(RuntimeError, match='snapshot mismatch'):
        state.finish_private_instruction_reservation('a', 'u', 'mismatch')
    assert state.private_unread_instruction_turns('u', account_id='a') == rows
    with pytest.raises(RuntimeError, match='snapshot mismatch'):
        state.reserve_private_instruction_turns('a', 'u', 'next')


def test_private_mark_uses_account_and_message_identity(private_runtime):
    state.append_turn('u', '', 'user', 'same', account_id='a', message_id='1')
    state.append_turn('u', '', 'user', 'same', account_id='a', message_id='2')
    state.append_turn('u', '', 'user', 'same', account_id='b', message_id='1')
    assert state.mark_private_instruction_turn('u', 'same', account_id='a', message_id='1')
    assert not state.mark_private_instruction_turn('u', 'same', account_id='b', message_id='missing')
    assert len(state.private_unread_instruction_turns('u', account_id='a')) == 1
    assert state.private_unread_instruction_turns('u', account_id='b') == []
    with pytest.raises(ValueError):
        state.mark_private_instruction_turn('u', 'same', account_id='a')


def test_private_internal_entry_identity_exactly_marks_and_commits(private_runtime):
    state.append_turn('u', '', 'user', 'same', account_id='a', entry_id='event-1')
    state.append_turn('u', '', 'user', 'same', account_id='a', entry_id='event-2')
    state.append_turn('u', '', 'user', 'same', account_id='b', entry_id='event-1')
    assert state.mark_private_instruction_turn('u', 'same', account_id='a', entry_id='event-1')
    assert not state.mark_private_instruction_turn('u', 'wrong', account_id='a', entry_id='event-2')
    assert not state.mark_private_instruction_turn('u', 'same', account_id='a', entry_id='event-2', message_id='invented')
    rows = state.reserve_private_instruction_turns('a', 'u', 'entry-test')
    assert len(rows) == 1 and rows[0]['text'] == 'same' and 'message_id' not in rows[0]
    assert rows[0]['entry_id'] == rows[0]['id']
    _submit_private(private_runtime, 'a', 'u', 'entry-test', rows)
    assert state.finish_private_instruction_reservation('a', 'u', 'entry-test')['state'] == 'committed'
    assert state.private_unread_instruction_turns('u', account_id='a') == []
    assert state.private_unread_instruction_turns('u', account_id='b') == []
    stored = json.loads(state.STATE_PATH.read_text(encoding='utf-8'))['p:u']
    assert stored[0]['event_entry_id'] == 'event-1' and 'message_id' not in stored[0]
    assert not stored[1].get('instruction_interaction') and not stored[2].get('instruction_interaction')


def test_private_internal_entry_duplicate_is_serialized(private_runtime):
    def add(_):
        try:
            state.append_turn('u', '', 'user', 'same', account_id='a', entry_id='event')
            return 'added'
        except RuntimeError:
            return 'collision'
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(add, range(8)))
    assert results.count('added') == 1 and results.count('collision') == 7
    assert state.mark_private_instruction_turn('u', 'same', account_id='a', entry_id='event')
    assert state.mark_private_instruction_turn('u', 'same', account_id='a', entry_id='event')
    assert len(state.private_unread_instruction_turns('u', account_id='a')) == 1
    with pytest.raises(ValueError):
        state.mark_private_instruction_turn('u', 'same', entry_id='event')


def test_cross_process_uncommitted_reservation_fails_closed(private_runtime, tmp_path):
    state.append_turn('u', '', 'user', 'first', instruction_interaction=True, account_id='a')
    rows = state.reserve_private_instruction_turns('a', 'u', 'foreign')
    code = '''from pathlib import Path
from alyx_interaction_runtime.app import state, air_task_runtime
state.STATE_PATH = Path(__import__('sys').argv[1])
runtime = air_task_runtime.AirTaskRuntime(__import__('sys').argv[2], model_output_fields_provider=lambda: [])
air_task_runtime.get_air_task_runtime = lambda: runtime
assert state.finish_private_instruction_reservation('a','u','foreign')['state'] == 'owner_active'
runtime.close()
'''
    subprocess.run([sys.executable, '-c', code, str(state.STATE_PATH), str(private_runtime.path)], check=True)
    assert state.private_unread_instruction_turns('u', account_id='a') == rows
    assert state.finish_private_instruction_reservation('a', 'u', 'foreign')['state'] == 'cancelled'


def test_committed_reservation_recovers_across_process(private_runtime):
    state.append_turn('u', '', 'user', 'first', instruction_interaction=True, account_id='a')
    rows = state.reserve_private_instruction_turns('a', 'u', 'committed')
    _submit_private(private_runtime, 'a', 'u', 'committed', rows)
    code = '''from pathlib import Path
from alyx_interaction_runtime.app import state, air_task_runtime
state.STATE_PATH = Path(__import__('sys').argv[1])
runtime = air_task_runtime.AirTaskRuntime(__import__('sys').argv[2], model_output_fields_provider=lambda: [])
air_task_runtime.get_air_task_runtime = lambda: runtime
assert state.finish_private_instruction_reservation('a','u','committed')['state'] == 'owner_active'
runtime.close()
'''
    subprocess.run([sys.executable, '-c', code, str(state.STATE_PATH), str(private_runtime.path)], check=True)
    assert state.finish_private_instruction_reservation('a', 'u', 'committed')['state'] == 'committed'
    assert state.private_unread_instruction_turns('u', account_id='a') == []


def test_nested_state_lock_is_reentrant(private_runtime):
    @state._state_transaction
    def nested():
        state.append_turn('u', '', 'user', 'nested', instruction_interaction=True, account_id='a')
    nested()
    assert len(state.private_unread_instruction_turns('u', account_id='a')) == 1


def test_cancelled_admission_fences_late_submit(private_runtime):
    state.append_turn('u', '', 'user', 'first', instruction_interaction=True, account_id='a')
    rows = state.reserve_private_instruction_turns('a', 'u', 'cancel')
    assert state.finish_private_instruction_reservation('a', 'u', 'cancel')['state'] == 'cancelled'
    with pytest.raises(Exception, match='admission is not open'):
        _submit_private(private_runtime, 'a', 'u', 'cancel', rows)
    assert state.private_unread_instruction_turns('u', account_id='a') == rows
