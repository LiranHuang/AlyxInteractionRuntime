from copy import deepcopy
from threading import Event, Thread
from unittest.mock import patch

import pytest

from plugins.interaction_trigger import runtime

from alyx_interaction_runtime.app import air_task_runtime

@pytest.fixture(autouse=True)
def admission_db(tmp_path, monkeypatch):
    task_runtime = air_task_runtime.AirTaskRuntime(tmp_path / 'admissions.sqlite3')
    monkeypatch.setattr(air_task_runtime, 'get_air_task_runtime', lambda: task_runtime)
    yield task_runtime
    task_runtime.close()

def reserve_context(**kwargs):
    return runtime.recent_unread_context_for_message(**kwargs, account_id='test-account')

def consume_context(*, group_id, message_id):
    state = runtime._read_state().get('group_tick_batches', {})
    reservation = state.get('direct_reservations', {}).get(group_id)
    if not reservation or reservation['message_id'] != message_id:
        return {'consumed': False, 'reason': 'reservation_missing'}
    admission = reservation['admission_id']
    air_task_runtime.get_air_task_runtime().submit('test-' + admission, 'test-account', 'session', {}, activate=True, admission_id=admission)
    result = runtime.finish_direct_reservation(group_id=group_id, message_id=message_id, admission_id=admission)
    return {'consumed': result['state'] == 'committed', 'message_ids': reservation['message_ids']}

def release_context(*, group_id, message_id):
    reservation = runtime._read_state().get('group_tick_batches', {}).get('direct_reservations', {}).get(group_id)
    if not reservation or reservation['message_id'] != message_id:
        return False
    return runtime.finish_direct_reservation(group_id=group_id, message_id=message_id, admission_id=reservation['admission_id'])['state'] == 'cancelled'


def make_batch():
    rows = [{'message_id': str(i), 'user_id': '10001', 'text': str(i)} for i in range(1, 4)]
    return runtime._sealed_batch('g', rows, seal_reason='count_10', sealed_at=10, window_started_at=1, window_deadline_at=20)


def save(batch):
    runtime._write_state({'group_tick_batches': {'groups': {}, 'history': [batch]}})


def history():
    return runtime._read_state()['group_tick_batches']['history']


def test_consume_before_claim_rejects_stale_snapshot(tmp_path):
    with patch.object(runtime, 'STATE_PATH', tmp_path / 'state.json'):
        batch = make_batch()
        save(batch)
        reserve_context(group_id='g', message_id='2')
        assert consume_context(group_id='g', message_id='2')['message_ids'] == ['1', '2']
        assert not runtime._claim_batch_side(batch, 'tick', 100)
        assert history()[0]['message_ids'] == ['3']
        assert not runtime._claim_batch_side({}, 'tick', 100)


@pytest.mark.parametrize('side,expires', [('tick', 200), ('tick', 1), ('tick', None), ('l2', 200)])
def test_claim_before_consume_preserves_original(tmp_path, side, expires):
    with patch.object(runtime, 'STATE_PATH', tmp_path / 'state.json'):
        batch = make_batch()
        batch[f'{side}_status'] = 'running'
        if expires is not None:
            batch[f'{side}_claim_expires_at'] = expires
        save(batch)
        original = deepcopy(history())
        assert reserve_context(group_id='g', message_id='2') == {}
        assert consume_context(group_id='g', message_id='2')['reason'] == 'reservation_missing'
        assert history() == original


def test_legacy_pending_batch_consumed_and_submitted_batch_preserved(tmp_path):
    with patch.object(runtime, 'STATE_PATH', tmp_path / 'state.json'):
        batch = make_batch()
        for key in ('tick_status', 'l2_status', 'tick_attempts', 'l2_attempts'):
            batch.pop(key)
        save(batch)
        assert reserve_context(group_id='g', message_id='2')['batch_message_ids'] == ['1', '2']
        assert consume_context(group_id='g', message_id='2')['consumed']
        batch = make_batch()
        batch['tick_status'] = 'succeeded'
        save(batch)
        assert not consume_context(group_id='g', message_id='2')['consumed']
        assert history() == [batch]


def test_expired_claim_cannot_overwrite_new_attempt(tmp_path):
    with patch.object(runtime, 'STATE_PATH', tmp_path / 'state.json'):
        batch = make_batch()
        save(batch)
        first, second = deepcopy(batch), deepcopy(batch)
        assert runtime._claim_batch_side(first, 'tick', 100)
        assert runtime._claim_batch_side(second, 'tick', 100 + runtime.GROUP_TICK_CLAIM_TTL_SECONDS + 1)
        first['tick_status'] = 'succeeded'
        runtime._persist_batch_side(first, 'tick')
        assert history()[0]['tick_status'] == 'running'
        assert history()[0]['tick_attempts'] == 2
        second['tick_status'] = 'succeeded'
        runtime._persist_batch_side(second, 'tick')
        assert history()[0]['tick_status'] == 'succeeded'


def test_stale_snapshot_does_not_submit_removed_batch(tmp_path):
    with patch.object(runtime, 'STATE_PATH', tmp_path / 'state.json'), patch.object(runtime, '_submit_payload') as submit:
        batch = make_batch()
        save(batch)
        work = runtime._read_state()
        reserve_context(group_id='g', message_id='3')
        assert consume_context(group_id='g', message_id='3')['consumed']
        runtime._process_group_tick_batches(work, 100, claim_sides=True)
        submit.assert_not_called()
        assert history() == []


def test_running_submission_survives_concurrent_direct_consume(tmp_path):
    entered, release = Event(), Event()
    def submit(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return {'submitted': True}
    with patch.object(runtime, 'STATE_PATH', tmp_path / 'state.json'), patch.object(runtime, '_submit_payload', side_effect=submit):
        batch = make_batch()
        save(batch)
        worker = Thread(target=runtime.run_once)
        worker.start()
        try:
            assert entered.wait(5)
            assert consume_context(group_id='g', message_id='2')['reason'] == 'reservation_missing'
            assert history()[0]['batch_id'] == batch['batch_id']
        finally:
            release.set()
            worker.join(5)
        assert not worker.is_alive()
        assert history()[0]['tick_status'] == 'succeeded'
        assert history()[0]['message_ids'] == ['1', '2', '3']
