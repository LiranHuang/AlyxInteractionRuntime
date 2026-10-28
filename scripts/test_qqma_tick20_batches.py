from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from unittest.mock import patch
import inspect
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'qq_agent_service'))
sys.path.insert(0, str(ROOT))

from plugins.interaction_trigger import runtime as scheduler


def setup_function() -> None:
    # Unit fixtures declare an adapter identity explicitly; production uses the active adapter.
    scheduler._SELF_USER_IDS_PROVIDER = lambda: {'2267236706'}


setup_function()
from plugins.memory import assemble_qqma_tick_memory_prompt as assembler
from plugins.memory import build_l2_memory as l2


def test_active_adapter_identity_changes_self_filter_and_unavailable_fails_closed(tmp_path):
    current = {'ids': {'10001'}}
    with patch.object(scheduler, 'STATE_PATH', tmp_path / 'state.json'), \
         patch.object(scheduler, '_SELF_USER_IDS_PROVIDER', lambda: current['ids']):
        assert scheduler.record_group_batch_message(group_id='g1', user_id='10001', message_id='1')['reason'] == 'excluded_or_missing_id'
        assert scheduler.record_group_batch_message(group_id='g1', user_id='10002', message_id='2')['recorded'] is True
        current['ids'] = {'10002'}
        assert scheduler.record_group_batch_message(group_id='g1', user_id='10002', message_id='3')['reason'] == 'excluded_or_missing_id'
        assert scheduler.record_group_batch_message(group_id='g1', user_id='10001', message_id='4')['recorded'] is True
        current['ids'] = set()
        assert scheduler.record_group_batch_message(group_id='g1', user_id='10003', message_id='5')['reason'] == 'self_identity_unavailable'
        result = scheduler._enqueue_memory_build_candidates([{'subject_user_id': '10003', 'group_id': 'g1', 'confidence': 1.0}], signal={'subtype': 'active_mention_reply', 'reply_text': 'valid'})
        assert result['reason'] == 'self_identity_unavailable' and result['enqueued'] == 0
        assert scheduler._l1_recent_memory_build_candidate(group_id='g1', user_id='10003', message_id='5', text='hello') == []


def _state(path: Path) -> dict:
    return json.loads(path.read_text(encoding='utf-8'))


def _record(path: Path, group: str, count: int, start: int = 1) -> None:
    with patch.object(scheduler, 'STATE_PATH', path):
        for mid in range(start, start + count):
            scheduler.record_group_batch_message(group_id=group, user_id='1001', message_id=str(mid), text=f'message {mid}')


def _record_at(path: Path, group: str, message_id: str, now: float) -> dict:
    with patch.object(scheduler, 'STATE_PATH', path), patch.object(scheduler, '_now', return_value=now):
        return scheduler.record_group_batch_message(group_id=group, user_id='1001', message_id=message_id, text=f'message {message_id}')


def _seal_due(path: Path, now: float) -> list[dict]:
    with patch.object(scheduler, 'STATE_PATH', path), scheduler._LOCK:
        data = scheduler._read_state()
        sealed = scheduler._seal_due_partial_batches(data, now)
        if sealed:
            scheduler._write_state(data)
        return sealed


def test_disabled_memory_does_not_starve_tick_or_build_l2() -> None:
    old = [
        {'batch_id': f'old-{i}', 'group_id': 'g1', 'tick_status': 'succeeded',
         'l2_status': 'pending', 'message_ids': [str(i)], 'messages': []}
        for i in range(6)
    ]
    new = {'batch_id': 'new', 'group_id': 'g1', 'tick_status': 'pending',
           'l2_status': 'pending', 'message_ids': ['9'], 'messages': []}
    data = {'group_tick_batches': {'history': [*old, new], 'groups': {}}}
    with patch.object(scheduler, '_topic_payload', return_value={}), \
         patch.object(scheduler, '_submit_payload', return_value={'submitted': True}) as submit, \
         patch.object(scheduler, '_run_group_batch_l2') as l2, \
         patch.object(scheduler, 'audit'):
        scheduler._process_group_tick_batches(data, 100, memory_state='disabled')
    assert submit.call_count == 1
    l2.assert_not_called()
    assert new['tick_status'] == 'succeeded'
    assert all(row['l2_status'] == 'skipped' for row in [*old, new])
    assert all(row['l2_result']['reason'] == 'memory_plugin_disabled' for row in [*old, new])


def test_unavailable_memory_preserves_l2_retry_and_does_not_starve_tick() -> None:
    old = [
        {'batch_id': f'old-{i}', 'group_id': 'g1', 'tick_status': 'succeeded',
         'l2_status': 'pending', 'message_ids': [str(i)], 'messages': []}
        for i in range(6)
    ]
    new = {'batch_id': 'new', 'group_id': 'g1', 'tick_status': 'pending',
           'l2_status': 'pending', 'message_ids': ['9'], 'messages': []}
    data = {'group_tick_batches': {'history': [*old, new], 'groups': {}}}
    with patch.object(scheduler, '_topic_payload', return_value={}), \
         patch.object(scheduler, '_submit_payload', return_value={'submitted': True}) as submit, \
         patch.object(scheduler, '_run_group_batch_l2', return_value={'ok': True}) as l2, \
         patch.object(scheduler, 'audit'):
        scheduler._process_group_tick_batches(data, 100, memory_state='unavailable')
        assert submit.call_count == 1
        l2.assert_not_called()
        assert all(row['l2_status'] == 'pending' for row in [*old, new])
        scheduler._process_group_tick_batches(data, 101, memory_state='available')
        assert l2.call_count == scheduler.GROUP_TICK_MAX_BATCHES_PER_DRAIN


def test_disabled_memory_leaves_active_l2_claim_untouched() -> None:
    batch = {'batch_id': 'active', 'group_id': 'g1', 'tick_status': 'succeeded',
             'l2_status': 'running', 'l2_claim_expires_at': 200, 'message_ids': ['1'], 'messages': []}
    data = {'group_tick_batches': {'history': [batch], 'groups': {}}}
    scheduler._process_group_tick_batches(data, 100, memory_state='disabled')
    assert batch['l2_status'] == 'running'
    scheduler._process_group_tick_batches(data, 201, memory_state='disabled')
    assert batch['l2_status'] == 'skipped'


def test_disabled_memory_skip_is_durable_and_not_replayed(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'
    batch = {'batch_id': 'b1', 'group_id': 'g1', 'tick_status': 'succeeded',
             'l2_status': 'pending', 'message_ids': ['1'], 'messages': []}
    state_path.write_text(json.dumps({'group_tick_batches': {'history': [batch], 'groups': {}}}), encoding='utf-8')
    with patch.object(scheduler, 'STATE_PATH', state_path), patch.object(scheduler, '_run_group_batch_l2') as l2:
        scheduler._process_group_tick_batches(scheduler._read_state(), 100, claim_sides=True, memory_state='disabled')
        saved = scheduler._read_state()
        assert saved['group_tick_batches']['history'][0]['l2_status'] == 'skipped'
        scheduler._process_group_tick_batches(saved, 101, claim_sides=True, memory_state='available')
        l2.assert_not_called()


def test_skipped_memory_batches_follow_completed_history_retention() -> None:
    history = [
        {'batch_id': str(i), 'tick_status': 'succeeded', 'l2_status': 'skipped'}
        for i in range(scheduler.GROUP_TICK_BATCH_HISTORY_LIMIT + 2)
    ]
    state = {'history': history}
    scheduler._trim_group_batch_history(state)
    assert len(state['history']) == scheduler.GROUP_TICK_BATCH_HISTORY_LIMIT
    assert state['history'][0]['batch_id'] == '2'


def test_disabled_memory_skips_all_memory_maintenance(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'
    original = {'memory_build': {'queue': {'held': {'subject_user_id': '1001'}}}}
    state_path.write_text(json.dumps(original), encoding='utf-8')
    with patch.object(scheduler, 'STATE_PATH', state_path), \
         patch.object(scheduler, '_MEMORY_SERVICE_PROVIDER', lambda: None), \
         patch.object(scheduler, '_process_memory_build_drain', side_effect=AssertionError('disabled build')), \
         patch.object(scheduler, '_run_plugin_maintenance', return_value={}), \
         patch.object(scheduler, '_process_arsenal_catalog_update', side_effect=lambda data, _now: data), \
         patch.object(scheduler, '_process_farm_crop_reminders', side_effect=lambda data: data), \
         patch.object(scheduler, '_process_pocket_palou_work', side_effect=lambda data: data), \
         patch.object(scheduler, '_process_pocket_palou_legendary', side_effect=lambda data: data):
        result = scheduler.run_once()
    assert result['memory_build']['reason'] == 'memory_service_disabled'
    assert result['l3_build']['reason'] == 'memory_service_disabled'
    assert _state(state_path)['memory_build'] == original['memory_build']


def test_zero_one_nine_and_timeout_boundary(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    assert _seal_due(state_path, 10_000) == []
    assert _state(state_path) == {}

    _record_at(state_path, 'g1', '1', 100)
    assert _seal_due(state_path, 100 + 3 * 60 - 1) == []
    assert len(_state(state_path)['group_tick_batches']['groups']['g1']['pending']) == 1
    sealed = _seal_due(state_path, 100 + 3 * 60)
    assert [batch['message_ids'] for batch in sealed] == [['1']]
    assert sealed[0]['seal_reason'] == 'timeout_3m'
    assert sealed[0]['window_started_at'] == 100
    assert sealed[0]['window_deadline_at'] == 280
    group = _state(state_path)['group_tick_batches']['groups']['g1']
    assert group['pending'] == []
    assert 'pending_deadline_at' not in group

    for i in range(2, 11):
        _record_at(state_path, 'g1', str(i), 2000 + i)
    assert len(_state(state_path)['group_tick_batches']['groups']['g1']['pending']) == 9
    partial = _seal_due(state_path, 2002 + 3 * 60)
    assert partial[0]['message_ids'] == list(map(str, range(2, 11)))


def test_group_deadlines_are_isolated_and_reset_after_full_and_timeout(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    _record_at(state_path, 'g1', '1', 100)
    _record_at(state_path, 'g2', '1', 200)
    assert [batch['group_id'] for batch in _seal_due(state_path, 280)] == ['g1']
    data = _state(state_path)['group_tick_batches']
    assert data['groups']['g2']['pending_deadline_at'] == 380

    for mid in range(2, 11):
        _record_at(state_path, 'g2', str(mid), 200 + mid)
    data = _state(state_path)['group_tick_batches']
    full = data['history'][-1]
    assert full['seal_reason'] == 'count_10'
    assert full['batch_id'].startswith('qqma-g10-g2-')
    assert full['message_ids'] == list(map(str, range(1, 11)))
    assert data['groups']['g2']['pending'] == []
    assert 'pending_deadline_at' not in data['groups']['g2']

    _record_at(state_path, 'g2', '11', 3000)
    assert _state(state_path)['group_tick_batches']['groups']['g2']['pending_deadline_at'] == 3180
    assert _seal_due(state_path, 3179) == []
    assert _seal_due(state_path, 3180)[0]['message_ids'] == ['11']


def test_restart_migrates_overdue_pending_from_recorded_at_without_reset(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'
    pending = [
        {'message_id': str(i), 'user_id': '1001', 'text': str(i), 'recorded_at': 100 + i}
        for i in range(1, 4)
    ]
    state_path.write_text(json.dumps({'group_tick_batches': {'groups': {'g1': {'pending': pending, 'seen_message_ids': ['1', '2', '3']}}, 'history': []}}), encoding='utf-8')
    sealed = _seal_due(state_path, 281)
    assert sealed[0]['message_ids'] == ['1', '2', '3']
    assert sealed[0]['window_started_at'] == 101
    assert sealed[0]['window_deadline_at'] == 281
    assert sealed[0]['seal_reason'] == 'timeout_3m'


def test_restart_clamps_persisted_longer_deadline_to_3_minutes(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'
    pending = [{'message_id': '1', 'user_id': '1001', 'text': 'one', 'recorded_at': 100}]
    state_path.write_text(json.dumps({'group_tick_batches': {'groups': {'g1': {
        'pending': pending,
        'seen_message_ids': ['1'],
        'pending_started_at': 100,
        'pending_deadline_at': 1900,
    }}, 'history': []}}), encoding='utf-8')
    with patch.object(scheduler, 'STATE_PATH', state_path), scheduler._LOCK:
        data = scheduler._read_state()
        assert scheduler._normalize_pending_window_deadlines(data) == 1
        scheduler._write_state(data)
    persisted = _state(state_path)['group_tick_batches']['groups']['g1']
    assert persisted['pending_started_at'] == 100
    assert persisted['pending_deadline_at'] == 280
    assert _seal_due(state_path, 279) == []
    sealed = _seal_due(state_path, 280)
    assert sealed[0]['message_ids'] == ['1']
    assert sealed[0]['window_deadline_at'] == 280
    assert sealed[0]['seal_reason'] == 'timeout_3m'


def test_restart_preserves_persisted_earlier_deadline(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'
    pending = [{'message_id': '1', 'user_id': '1001', 'text': 'one', 'recorded_at': 100}]
    state_path.write_text(json.dumps({'group_tick_batches': {'groups': {'g1': {
        'pending': pending,
        'seen_message_ids': ['1'],
        'pending_started_at': 100,
        'pending_deadline_at': 240,
    }}, 'history': []}}), encoding='utf-8')
    with patch.object(scheduler, 'STATE_PATH', state_path), scheduler._LOCK:
        data = scheduler._read_state()
        assert scheduler._normalize_pending_window_deadlines(data) == 0
        scheduler._write_state(data)
    assert _state(state_path)['group_tick_batches']['groups']['g1']['pending_deadline_at'] == 240
    assert _seal_due(state_path, 239) == []
    assert _seal_due(state_path, 240)[0]['message_ids'] == ['1']


def test_late_ingress_seals_expired_window_before_starting_next(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    _record_at(state_path, 'g1', '1', 100)
    result = _record_at(state_path, 'g1', '2', 280)
    data = _state(state_path)['group_tick_batches']
    assert result['sealed_batch_ids'] == [data['history'][0]['batch_id']]
    assert len(data['history']) == 1
    assert data['history'][0]['message_ids'] == ['1']
    assert data['history'][0]['seal_reason'] == 'timeout_3m'
    assert [row['message_id'] for row in data['groups']['g1']['pending']] == ['2']
    assert data['groups']['g1']['pending_deadline_at'] == 460


def test_9_10_20_boundaries_ordered_and_restart_safe(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'
    state_path.write_text('{}', encoding='utf-8')
    _record(state_path, 'g1', 9)
    assert _state(state_path)['group_tick_batches']['history'] == []
    _record(state_path, 'g1', 11, 10)
    history = _state(state_path)['group_tick_batches']['history']
    assert [batch['message_ids'] for batch in history] == [list(map(str, range(1, 11))), list(map(str, range(11, 21)))]
    assert [batch['seal_reason'] for batch in history] == ['count_10', 'count_10']
    assert all(batch['batch_id'].startswith('qqma-g10-g1-') for batch in history)
    assert _state(state_path)['group_tick_batches']['groups']['g1']['pending'] == []
    # Reloading state through the canonical reader preserves both sealed batches.
    with patch.object(scheduler, 'STATE_PATH', state_path):
        assert len(scheduler._group_batch_state(scheduler._read_state())['history']) == 2


def test_unfinished_batches_are_never_evicted_and_snapshot_source_facts(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    with patch.object(scheduler, 'STATE_PATH', state_path):
        for batch_no in range(101):
            for offset in range(10):
                scheduler.record_group_batch_message(group_id='g1', user_id='1001', message_id=str(batch_no * 10 + offset + 1), source_facts=[{'type': 'qq_chat_image_path', 'path': '/tmp/x.png'}])
    data = _state(state_path)['group_tick_batches']
    assert len(data['history']) == 101
    assert all(item['tick_status'] == 'pending' for item in data['history'])
    assert data['history'][0]['messages'][0]['source_facts'][0]['path'] == '/tmp/x.png'


def test_newest_batch_survives_transition_from_unfinished_to_completed() -> None:
    completed = [
        {
            'batch_id': f'legacy-{index}',
            'tick_status': 'succeeded',
            'l2_status': 'succeeded',
        }
        for index in range(scheduler.GROUP_TICK_BATCH_HISTORY_LIMIT)
    ]
    newest = {'batch_id': 'newest', 'tick_status': 'running', 'l2_status': 'succeeded'}
    state = {'history': ['malformed', *completed, newest]}

    scheduler._trim_group_batch_history(state)
    assert 'malformed' not in state['history']
    assert [item['batch_id'] for item in state['history']][-1] == 'newest'
    assert len(state['history']) == scheduler.GROUP_TICK_BATCH_HISTORY_LIMIT + 1

    newest['tick_status'] = 'succeeded'
    scheduler._trim_group_batch_history(state)
    assert len(state['history']) == scheduler.GROUP_TICK_BATCH_HISTORY_LIMIT
    assert state['history'][0]['batch_id'] == 'legacy-1'
    assert state['history'][-1]['batch_id'] == 'newest'


def test_duplicate_alyx_and_cross_group_are_isolated(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    with patch.object(scheduler, 'STATE_PATH', state_path):
        for i in range(1, 10):
            scheduler.record_group_batch_message(group_id='g1', user_id='1001', message_id=str(i))
        scheduler.record_group_batch_message(group_id='g1', user_id='1001', message_id='1')
        scheduler.record_group_batch_message(group_id='g1', user_id='2267236706', message_id='alyx')
        scheduler.record_group_batch_message(group_id='g2', user_id='1001', message_id='1')
        scheduler.record_group_batch_message(group_id='g2', user_id='1001', message_id='2')
    data = _state(state_path)['group_tick_batches']
    assert data['history'] == []
    assert len(data['groups']['g1']['pending']) == 9
    assert len(data['groups']['g2']['pending']) == 2


def test_prior_pending_does_not_lose_next_batch_and_sides_retry_independently(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    _record(state_path, 'g1', 20)
    data = _state(state_path)
    calls: list[str] = []
    def submit(*args, **kwargs):
        calls.append('tick'); return {'submitted': True, 'run_id': 'r1'}
    failed_once = {'value': False}
    def l2(batch):
        calls.append(f"l2:{batch['batch_id']}")
        if not failed_once['value']:
            failed_once['value'] = True
            return {'ok': False, 'reason': 'first l2 failure'}
        return {'ok': True}
    with patch.object(scheduler, 'STATE_PATH', state_path), patch.object(scheduler, '_submit_payload', submit), patch.object(scheduler, '_run_group_batch_l2', l2):
        data = scheduler._read_state()
        scheduler._process_group_tick_batches(data, 1000)
        assert calls == ['tick', f"l2:{data['group_tick_batches']['history'][0]['batch_id']}", 'tick', f"l2:{data['group_tick_batches']['history'][1]['batch_id']}"]
        first, second = data['group_tick_batches']['history']
        assert first['tick_status'] == 'succeeded' and first['l2_status'] == 'failed'
        assert second['tick_status'] == 'succeeded' and second['l2_status'] == 'succeeded'
        # A later drain retries only the failed L2 side; successful tick is not resubmitted.
        calls.clear(); scheduler._process_group_tick_batches(data, 1015)
        assert calls == [f"l2:{first['batch_id']}"]
        assert first['l2_status'] == 'succeeded'


def test_group_direct_mention_has_no_memory_evidence_contract_private_retains_it() -> None:
    from plugins.memory.plugin import MemoryPlugin
    group_payload = {'current_speaker': {'user_id': '1001', 'group_id': 'g1'}, 'group': {'group_id': 'g1'}, 'message_id': '9001', 'reply_delivery': {'direct_bot_mention': True}}
    private_payload = {'current_speaker': {'user_id': '1001', 'group_id': ''}, 'group': {'group_id': ''}, 'message_id': '9001', 'reply_delivery': {'direct_bot_mention': False}}
    assert MemoryPlugin._memory_build_lines(group_payload, group_payload['current_speaker']) == []
    assert MemoryPlugin._memory_build_lines(private_payload, private_payload['current_speaker'])


def test_batch_submission_idempotency_key_is_stable_and_scoped() -> None:
    from qq_agent_service.app import openclaw_persistent_backend as backend
    first = scheduler._topic_payload('g1', {'batch_id': 'qqma-g10-g1-abc', 'batch_message_ids': ['1']})
    retry = scheduler._topic_payload('g1', {'batch_id': 'qqma-g10-g1-abc', 'batch_message_ids': ['1']})
    other = scheduler._topic_payload('g1', {'batch_id': 'qqma-g10-g1-def', 'batch_message_ids': ['2']})
    req1 = backend._build_worker_request(first, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    req2 = backend._build_worker_request(retry, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    req3 = backend._build_worker_request(other, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    assert req1['idempotency_key'] == req2['idempotency_key']
    assert req1['idempotency_key'] != req3['idempotency_key']
    assert req1['idempotency_key'] == 'qqma-group-tick:qqma-g10-g1-abc'


def test_legacy_g20_count20_batch_remains_processable_and_idempotent() -> None:
    ids = [str(i) for i in range(1, 21)]
    batch = {
        'batch_id': 'qqma-g20-g1-legacy',
        'group_id': 'g1',
        'message_ids': ids,
        'messages': [{'message_id': mid, 'user_id': '1001', 'text': mid} for mid in ids],
        'seal_reason': 'count_20',
        'tick_status': 'pending',
        'l2_status': 'pending',
    }
    data = {'group_tick_batches': {'groups': {}, 'history': [batch]}}
    submitted: list[tuple[str, str]] = []

    def submit(payload, *, source):
        submitted.append((source, payload['idempotency_key']))
        return {'submitted': True}

    with patch.object(scheduler, '_submit_payload', submit), patch.object(scheduler, '_run_group_batch_l2', lambda item: {'ok': True}):
        scheduler._process_group_tick_batches(data, 100)

    assert batch['tick_status'] == batch['l2_status'] == 'succeeded'
    assert submitted == [('qqma_group_tick10_batch', 'qqma-group-tick:qqma-g20-g1-legacy')]
    assert batch['batch_id'] == 'qqma-g20-g1-legacy'
    assert batch['seal_reason'] == 'count_20'


def test_submission_acceptance_crash_reuses_gateway_key_and_run() -> None:
    from qq_agent_service.app import openclaw_persistent_backend as backend
    payload = scheduler._topic_payload('g1', {'batch_id': 'batch-crash', 'batch_message_ids': ['1']})
    request = backend._build_worker_request(payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    ledger = {}
    def idempotent_worker(req):
        key = req['idempotency_key']
        if key not in ledger:
            ledger[key] = {'run_id': 'run-once', 'action': 'accepted'}
        return ledger[key]
    accepted = idempotent_worker(request)
    try:
        raise SystemExit('crash before durable scheduler persist')
    except SystemExit:
        pass
    retried = idempotent_worker(dict(request))
    assert accepted is retried
    assert list(ledger) == [request['idempotency_key']]


def test_tick_adapter_contract_accepts_batch_ids() -> None:
    from plugins.memory.service import MemoryPluginService
    from qqa_plugin_sdk.memory import MemoryService
    assert 'batch_message_ids' in inspect.signature(MemoryPluginService.assemble_tick_prompt).parameters
    assert 'batch_message_ids' in inspect.signature(MemoryService.assemble_tick_prompt).parameters
    captured = {}
    def fake_assemble(**kwargs):
        captured.update(kwargs)
        return {'prompt_text': 'ok'}
    with patch('plugins.memory.assemble_qqma_tick_memory_prompt.assemble_qqma_tick_memory_prompt', fake_assemble):
        from plugins.memory.service import MemoryPluginService
        MemoryPluginService().assemble_tick_prompt(group_id='g1', batch_message_ids=['9001', '9002'])
    assert captured['batch_message_ids'] == ['9001', '9002']


def test_main_capture_hook_runs_only_after_non_at_local_dispatch() -> None:
    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    observer = "dispatch_configured_admitted_message_observers('observed-group-message'"
    assert source.index('session_control = handle_qqma_session_control(') < source.index(observer)
    assert source.index('resolve_configured_admitted_message_ingress_router(tm_ctx)') < source.index(observer)
    assert "if str(user_id or '') != str(self_id or ''):" in source


def test_long_memory_maintenance_does_not_block_durable_group_ingress(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'
    state_path.write_text(json.dumps({'memory_build': {'l2_lifecycle': {'last_run_at': 1}}}), encoding='utf-8')
    entered = threading.Event()
    release = threading.Event()
    completed: list[dict] = []

    def slow_lifecycle(data: dict, _now: float):
        entered.set()
        assert release.wait(3), 'test did not release maintenance worker'
        return data, {'processed': True}

    with patch.object(scheduler, 'STATE_PATH', state_path), \
         patch.object(scheduler, '_MEMORY_SERVICE_PROVIDER', lambda: SimpleNamespace(
             process_l3_drain=lambda data, _now, **_kwargs: (data, {'skipped': True}),
             process_l2_lifecycle=slow_lifecycle,
             process_reliability=lambda data, _now: (data, {'skipped': True}),
         )), \
         patch.object(scheduler, '_process_group_tick_batches', lambda _data, _now, **_kwargs: {'processed': 0}), \
         patch.object(scheduler, '_process_memory_build_drain', lambda data, _now: (data, {'skipped': True})), \
         patch.object(scheduler, '_process_l2_shadow_recall_drain', lambda: {'skipped': True}), \
         patch.object(scheduler, '_run_plugin_maintenance', lambda _name, _operation: {}), \
         patch.object(scheduler, '_process_arsenal_catalog_update', lambda data, _now: data), \
         patch.object(scheduler, '_process_farm_crop_reminders', lambda data: data), \
         patch.object(scheduler, '_process_pocket_palou_work', lambda data: data), \
         patch.object(scheduler, '_process_pocket_palou_legendary', lambda data: data):
        worker = threading.Thread(target=lambda: completed.append(scheduler.run_once()), daemon=True)
        worker.start()
        assert entered.wait(1), 'maintenance did not begin'
        started = time.monotonic()
        recorded = scheduler.record_group_batch_message(group_id='g1', user_id='1001', message_id='9001', text='ordinary ingress')
        elapsed = time.monotonic() - started
        assert elapsed < 0.25, f'ingress waited on maintenance lock for {elapsed:.3f}s'
        assert recorded['recorded'] is True
        duplicate = scheduler.record_group_batch_message(group_id='g1', user_id='1001', message_id='9001', text='ordinary ingress')
        assert duplicate['duplicate'] is True
        release.set()
        worker.join(3)
        assert not worker.is_alive()

    state = _state(state_path)
    pending = state['group_tick_batches']['groups']['g1']['pending']
    assert [row['message_id'] for row in pending] == ['9001']
    assert completed and completed[0]['l2_lifecycle'] == {'processed': True}


def test_tick_failure_retries_only_tick_side() -> None:
    batch = {'batch_id': 'b', 'group_id': 'g1', 'message_ids': [str(i) for i in range(1, 11)], 'messages': [], 'tick_status': 'pending', 'l2_status': 'succeeded', 'l2_result': {'ok': True}}
    data = {'group_tick_batches': {'groups': {}, 'history': [batch]}}
    calls = []
    def submit(*args, **kwargs):
        calls.append('tick')
        if len(calls) == 1:
            return {'submitted': False, 'reason': 'temporary'}
        return {'submitted': True}
    with patch.object(scheduler, '_submit_payload', submit), patch.object(scheduler, '_run_group_batch_l2') as l2:
        scheduler._process_group_tick_batches(data, 1)
        assert batch['tick_status'] == 'failed' and batch['tick_attempts'] == 1
        scheduler._process_group_tick_batches(data, 16)
    assert calls == ['tick', 'tick']
    assert batch['tick_status'] == 'succeeded' and batch['l2_status'] == 'succeeded'
    l2.assert_not_called()


def test_tick_success_is_durable_before_l2_crash_and_restart_skips_tick(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'
    batch = {'batch_id': 'b', 'group_id': 'g1', 'message_ids': [str(i) for i in range(1, 11)], 'messages': [], 'tick_status': 'pending', 'l2_status': 'pending'}
    state_path.write_text(json.dumps({'group_tick_batches': {'groups': {}, 'history': [batch]}}), encoding='utf-8')
    tick_calls = []
    with patch.object(scheduler, 'STATE_PATH', state_path), patch.object(scheduler, '_topic_payload', lambda *args: {}), patch.object(scheduler, '_submit_payload', lambda *args, **kwargs: tick_calls.append(1) or {'submitted': True}), patch.object(scheduler, '_run_group_batch_l2', side_effect=SystemExit('crash')):
        try:
            scheduler._process_group_tick_batches(scheduler._read_state(), 1000, claim_sides=True)
        except SystemExit:
            pass
        durable = _state(state_path)['group_tick_batches']['history'][0]
        assert durable['tick_status'] == 'succeeded'
        assert durable['l2_status'] == 'running'
        with patch.object(scheduler, '_run_group_batch_l2', return_value={'ok': True}):
            scheduler._process_group_tick_batches(scheduler._read_state(), 2000, claim_sides=True)
    assert tick_calls == [1]
    assert _state(state_path)['group_tick_batches']['history'][0]['l2_status'] == 'succeeded'


def test_tick_failure_still_attempts_l2_and_retry_metadata_is_persisted() -> None:
    assert scheduler.GROUP_TICK_CLAIM_TTL_SECONDS >= 4 * 120
    batch = {'batch_id': 'b', 'group_id': 'g1', 'message_ids': [str(i) for i in range(1, 11)], 'messages': [], 'tick_status': 'pending', 'l2_status': 'pending'}
    data = {'group_tick_batches': {'groups': {}, 'history': [batch]}}
    with patch.object(scheduler, '_submit_payload', lambda *args, **kwargs: {'submitted': False, 'reason': 'temporary'}), patch.object(scheduler, '_run_group_batch_l2', lambda batch: {'ok': True}):
        scheduler._process_group_tick_batches(data, 100)
    assert batch['tick_status'] == 'failed'
    assert batch['l2_status'] == 'succeeded'
    assert batch['next_tick_attempt_at'] == 115
    assert batch['l2_attempts'] == 1


def test_timeout_batch_side_failures_retry_independently_with_stable_idempotency() -> None:
    batch = {
        'batch_id': 'timeout-batch', 'group_id': 'g1', 'message_ids': ['1'],
        'messages': [{'message_id': '1', 'user_id': '1001', 'text': 'one'}],
        'seal_reason': 'timeout_3m', 'window_started_at': 100, 'window_deadline_at': 280,
        'sealed_at': 280, 'tick_status': 'pending', 'l2_status': 'pending',
    }
    data = {'group_tick_batches': {'groups': {}, 'history': [batch]}}
    tick_keys = []
    attempts = {'tick': 0, 'l2': 0}
    def submit(payload, **kwargs):
        attempts['tick'] += 1; tick_keys.append(payload['idempotency_key'])
        return {'submitted': attempts['tick'] > 1, 'reason': 'temporary'}
    def l2(_batch):
        attempts['l2'] += 1
        return {'ok': attempts['l2'] > 1, 'reason': 'temporary'}
    with patch.object(scheduler, '_submit_payload', submit), patch.object(scheduler, '_run_group_batch_l2', l2):
        scheduler._process_group_tick_batches(data, 280)
        scheduler._process_group_tick_batches(data, 715)
    assert batch['tick_status'] == batch['l2_status'] == 'succeeded'
    assert tick_keys == ['qqma-group-tick:timeout-batch'] * 2
    assert attempts == {'tick': 2, 'l2': 2}


def test_l2_exact_batch_passes_exact_ordered_records_to_summarizer(tmp_path: Path) -> None:
    from plugins.memory import build_l2_memory as l2
    captured = {}
    records = [{'message_id': str(i), 'user_id': '1001', 'group_id': 'g1', 'text': f'batch-{i}'} for i in range(1, 11)]
    records.insert(0, {'message_id': 'outside-before', 'user_id': '1001', 'group_id': 'g1', 'text': 'outside'})
    records.append({'message_id': 'outside-after', 'user_id': '1001', 'group_id': 'g1', 'text': 'outside'})
    def fake_extract(turns, **kwargs):
        captured['turns'] = turns
        return []
    with patch.object(l2, '_extract_l2_items_with_summarizer', fake_extract), patch.object(l2, '_pin_summarizer_session_model', lambda: None), patch.object(l2, '_refresh_l2_derived_indexes', lambda **kwargs: {}):
        result = l2.build_l2_memory(excluded_user_ids=frozenset({'999999999'}), group_id='g1', db_path=tmp_path / 'l2.sqlite', staging=False, source_message_ids=[str(i) for i in range(1, 11)], source_records=records)
    assert result['source_turns_scanned'] == 10
    assert [turn.message_id for turn in captured['turns']] == [str(i) for i in range(1, 11)]
    assert [turn.text for turn in captured['turns']] == [f'batch-{i}' for i in range(1, 11)]


def test_prompt_exact_10_bypasses_old_limit_ttl_and_injected_skip() -> None:
    ids = [str(i) for i in range(1, 11)]
    ctx = {'entries': [{'message_id': mid, 'user_id': '1001', 'role': 'user', 'text': f'turn {mid}', 'ts': mid, 'qqma_prompt_injected_at': 'old'} for mid in ids]}
    with patch.object(assembler, 'recall_l2_for_front_prompt', lambda **kwargs: {'items': []}), patch.object(assembler, 'recall_l3_group_profile', lambda **kwargs: []), patch.object(assembler, 'recall_l3_user_profile', lambda **kwargs: []):
        packet = assembler.assemble_qqma_tick_memory_prompt(group_id='g1', group_recent_context=ctx, batch_message_ids=ids)
    assert packet['l1_injected_message_ids'] == ids
    assert packet['batch_message_ids'] == ids
    assert '【临时记忆】' in packet['prompt_text']
    assert '【短期记忆】' not in packet['prompt_text']


def test_full_and_partial_batches_have_exact_prompt_l2_order_parity() -> None:
    for size, reason in ((10, 'count_10'), (3, 'timeout_3m')):
        ids = [str(i) for i in range(1, size + 1)]
        messages = [{'message_id': mid, 'user_id': '1001', 'text': f'turn {mid}', 'recorded_at': i} for i, mid in enumerate(ids)]
        batch = {
            'batch_id': f'b-{size}', 'group_id': 'g1', 'message_ids': ids, 'messages': messages,
            'seal_reason': reason, 'window_started_at': 100, 'window_deadline_at': 1900, 'sealed_at': 1900,
        }
        with patch.object(scheduler, '_MEMORY_SERVICE_PROVIDER', side_effect=AssertionError('batch context must not read live memory')):
            context = scheduler._batch_recent_context(batch)
        payload = scheduler._topic_payload('g1', context)
        assert payload['batch_message_ids'] == ids
        assert [row['message_id'] for row in context['entries']] == ids
        assert [row['text'] for row in context['entries']] == [f'turn {mid}' for mid in ids]
        assert payload['batch_seal']['seal_reason'] == reason
        assert payload['batch_seal']['window_deadline_at'] == 1900
        captured = {}
        def fake_build_l2(**kwargs):
            captured.update(kwargs); return {'ok': True}
        from plugins.memory.service import MemoryPluginService
        with patch.object(scheduler, '_MEMORY_SERVICE_PROVIDER', MemoryPluginService), patch('plugins.memory.build_l2_memory.build_l2_memory', fake_build_l2):
            scheduler._run_group_batch_l2(batch)
        assert captured['source_message_ids'] == ids
        assert [row['message_id'] for row in captured['source_records']] == ids
        assert [row['text'] for row in captured['source_records']] == [f'turn {mid}' for mid in ids]

        ctx = {'entries': [{**row, 'role': 'user', 'qqma_prompt_injected_at': 'old'} for row in messages]}
        with patch.object(assembler, 'recall_l2_for_front_prompt', lambda **kwargs: {'items': []}), patch.object(assembler, 'recall_l3_group_profile', lambda **kwargs: []), patch.object(assembler, 'recall_l3_user_profile', lambda **kwargs: []):
            packet = assembler.assemble_qqma_tick_memory_prompt(group_id='g1', group_recent_context=ctx, batch_message_ids=ids)
        assert packet['l1_injected_message_ids'] == ids


def test_l2_exact_batch_exposes_validated_image_paths_to_summarizer(tmp_path: Path) -> None:
    image_path = tmp_path / 'batch-image.jpg'; image_path.write_bytes(b'jpeg')
    turns = l2._source_turns_from_exact_records([{
        'message_id': '9001', 'user_id': '1001', 'group_id': 'g1',
        'text': '图片:[media_ref=qq_image:9001:0]',
        'source_facts': [
            {'type': 'qq_chat_image_path', 'path': str(image_path), 'index': 0, 'mimeType': 'image/jpeg'},
            {'type': 'text_file_path', 'path': '/tmp/not-an-image.txt'},
            {'type': 'qq_chat_image_path', 'path': ''},
        ],
    }], expected_group_id='g1')
    assert len(turns) == 1
    assert turns[0].image_sources == [{
        'type': 'qq_chat_image_path', 'index': 0, 'path': str(image_path),
        'name': 'batch-image.jpg', 'mimeType': 'image/jpeg', 'mime_type': 'image/jpeg',
        'source': '', 'image_context': 'group_context_memory', 'is_quoted_image': False,
        'is_forward_record_image': False, 'recent_context_scope': 'group_recent_context',
        'source_message_id': '9001', 'media_ref': 'qq_image:9001:0',
    }]
    clean = l2._clean_turn_for_llm(turns[0]); assert clean is not None
    prompt = l2._summarizer_prompt(l1_1_latest_context=[], l1_2_target_turns=[dict(clean, index=0)], l1_3_older_context=[], stream_key='group:g1')
    assert '请调用 image 工具读取这些本地图片路径' in prompt
    payload = json.loads(prompt.split('IN:', 1)[1])
    assert payload['target'][0]['images'] == [{
        'path': str(image_path), 'media_ref': 'qq_image:9001:0',
        'source_message_id': '9001', 'mime_type': 'image/jpeg',
    }]
    assert '/tmp/not-an-image.txt' not in prompt
    captured = {}
    def fake_call(prompt_text, **kwargs):
        captured['prompt'] = prompt_text
        return '{"memories":[]}'
    with patch.object(l2, '_call_summarizer', fake_call), patch.object(l2, '_pin_summarizer_session_model', lambda: None), patch.object(l2, '_refresh_l2_derived_indexes', lambda **kwargs: {}):
        result = l2.build_l2_memory(
                excluded_user_ids=frozenset({'999999999'}),
            group_id='g1', db_path=tmp_path / 'l2.sqlite', staging=False,
            source_message_ids=['9001'], source_records=[{
                'message_id': '9001', 'user_id': '1001', 'group_id': 'g1',
                'text': '图片:[media_ref=qq_image:9001:0]',
                'source_facts': [{'type': 'qq_chat_image_path', 'path': str(image_path), 'index': 0, 'mimeType': 'image/jpeg'}],
            }],
        )
    assert result['source_turns_scanned'] == 1
    assert result['source_image_turns'] == 1
    assert result['source_images_available'] == 1
    assert json.loads(captured['prompt'].split('IN:', 1)[1])['target'][0]['images'][0]['path'] == str(image_path)


def test_l2_text_only_prompt_has_no_image_tool_requirement() -> None:
    turns = l2._source_turns_from_exact_records([{
        'message_id': '9002', 'user_id': '1001', 'group_id': 'g1', 'text': '普通文字消息',
    }], expected_group_id='g1')
    clean = l2._clean_turn_for_llm(turns[0]); assert clean is not None
    prompt = l2._summarizer_prompt(l1_1_latest_context=[], l1_2_target_turns=[dict(clean, index=0)], l1_3_older_context=[], stream_key='group:g1')
    assert '请调用 image 工具读取这些本地图片路径' not in prompt
    payload = json.loads(prompt.split('IN:', 1)[1])
    assert 'images' not in payload['target'][0]


def test_l2_summarizer_closes_loop_and_keeps_single_impactful_event(tmp_path: Path) -> None:
    db_path = tmp_path / 'l2.sqlite'
    con = l2.connect_l2(db_path)
    try:
        rows = [
            ('l2_old_phone', '用户1736651719使用OPPO A5手机。', '1736651719', '111840729', '{}', '533900100'),
            ('l2_old_preference', '用户1736651719偏好简短回答。', '1736651719', '111840729', '{}', '533900101'),
            ('l2_other_user', '用户999喜欢长回答。', '999', '111840729', '{}', '533900102'),
            ('l2_group_lexicon', '本群用法：“键帽”可指“贱猫”。', '', '111840729', '{"memory_kind":"group_lexicon"}', '533900103'),
        ]
        for item_id, content, uid, gid, metadata, source_id in rows:
            con.execute(
                '''
                INSERT INTO l2_items (
                    id, content, subject_user_id, group_id, scope, confidence,
                    source_type, source_ids_json, metadata_json, created_at, last_seen_at,
                    quality_flags_json, embedding_json, source_hash, status,
                    revision, semantic_fingerprint, first_seen_at, seen_count
                ) VALUES (?, ?, ?, ?, 'group', 0.9, 'test', ?, ?,
                          '2026-10-01T00:00:00+00:00', '2026-10-01T00:00:00+00:00',
                          '[]', '[]', ?, 'active', 1, ?, '2026-10-01T00:00:00+00:00', 1)
                ''',
                (item_id, content, uid, gid, json.dumps([source_id]), metadata, item_id, content),
            )
        con.commit()
    finally:
        con.close()

    captured = {}
    def fake_call(prompt_text, **kwargs):
        captured['payload'] = json.loads(prompt_text.split('IN:', 1)[1])
        return json.dumps({
            'memories': [{
                'memory_kind': 'user_fact', 'decision': 'accepted',
                'subject_user_id': '1736651719',
                'fact': '用户1736651719当前使用苹果手机，并对苹果公司持强烈负面态度。',
                'evidence_message_ids': ['533900190'], 'source_indices': [0],
                'stability': 'stable', 'confidence': 0.94,
                'group_id': '111840729', 'scope': 'group',
            }, {
                'memory_kind': 'salient_event', 'decision': 'accepted',
                'subject_user_id': '1736651719',
                'fact': '用户1736651719曾在连续游戏受挫后以强烈措辞表达极度疲惫。',
                'evidence_message_ids': ['340962209'], 'source_indices': [1],
                'stability': 'stable', 'confidence': 0.93,
                'group_id': '111840729', 'scope': 'group',
            }],
            'maintenance': [{
                'memory_id': 'l2_old_phone', 'action': 'update',
                'replacement_fact': '用户1736651719当前使用苹果手机，并对苹果公司持强烈负面态度。',
                'reason': 'new direct statement corrects device and stance',
                'confidence': 0.96, 'evidence_message_ids': ['533900190'], 'source_indices': [0],
            }, {
                'memory_id': 'l2_old_preference', 'action': 'retire',
                'replacement_fact': '', 'reason': 'user explicitly revoked the old preference',
                'confidence': 0.97, 'evidence_message_ids': ['533900191'], 'source_indices': [2],
            }],
        }, ensure_ascii=False)

    source_records = [
        {'message_id': '533900190', 'user_id': '1736651719', 'group_id': '111840729', 'timestamp': '2026-10-17T12:57:00+08:00', 'text': '我虽然用的苹果但是我要骂死这傻逼企业'},
        {'message_id': '340962209', 'user_id': '1736651719', 'group_id': '111840729', 'timestamp': '2026-10-17T22:04:00+08:00', 'text': '我要死了，输到后面直接没脾气了'},
        {'message_id': '533900191', 'user_id': '1736651719', 'group_id': '111840729', 'timestamp': '2026-10-17T22:05:00+08:00', 'text': '以后不要再只给我简短回答'},
    ]
    with patch.object(l2, '_call_summarizer', fake_call), \
         patch.object(l2, '_pin_summarizer_session_model', lambda: None), \
         patch.object(l2, 'embed_text', lambda text: [0.0] * l2.VECTOR_DIMENSIONS), \
         patch.object(l2, '_refresh_l2_derived_indexes', lambda **kwargs: {'index_test': True}):
        result = l2.build_l2_memory(
                excluded_user_ids=frozenset({'999999999'}),
            group_id='111840729', db_path=db_path, staging=False, replace_scope=False,
            source_message_ids=[row['message_id'] for row in source_records],
            source_records=source_records, max_items=5, max_llm_calls=1,
        )

    injected = {row['id'] for row in captured['payload']['existing']}
    assert injected == {'l2_old_phone', 'l2_old_preference', 'l2_group_lexicon'}
    assert result['existing_l2_injected'] == 3
    assert result['maintenance_updated'] == 1
    assert result['maintenance_retired'] == 1
    con = l2.connect_l2(db_path)
    try:
        phone = con.execute("SELECT content, revision, source_ids_json FROM l2_items WHERE id = 'l2_old_phone'").fetchone()
        assert phone['content'] == '用户1736651719当前使用苹果手机，并对苹果公司持强烈负面态度。'
        assert phone['revision'] == 2
        assert '533900190' in json.loads(phone['source_ids_json'])
        retired = con.execute("SELECT status, retirement_reason FROM l2_items WHERE id = 'l2_old_preference'").fetchone()
        assert retired['status'] == 'retired_obsolete'
        assert 'revoked' in retired['retirement_reason']
        event = con.execute(
            "SELECT metadata_json FROM l2_items WHERE status = 'active' AND source_ids_json LIKE '%340962209%'"
        ).fetchone()
        assert event is not None
        assert json.loads(event['metadata_json'])['memory_kind'] == 'salient_event'
        assert con.execute("SELECT COUNT(*) FROM l2_items WHERE status = 'active' AND content LIKE '%苹果手机%'").fetchone()[0] == 1
    finally:
        con.close()


def test_l2_deterministic_salience_keeps_one_off_enduring_sleep_distress_without_generalizing_profanity() -> None:
    from plugins.memory import build_l2_memory as l2

    turns = [
        {
            'message_id': '-1458277376', 'source_id': '-1458277376',
            'user_id': '3268854023', 'group_id': '111840729',
            'timestamp': '2026-10-15 08:08', 'text': '睡眠质量已经很久没有这么操蛋过了。',
        },
        {
            'message_id': 'battle-insult', 'source_id': 'battle-insult',
            'user_id': '3268854023', 'group_id': '111840729',
            'timestamp': '2026-10-15 08:09', 'text': '这傻逼队友',
        },
    ]
    with patch.object(l2, 'embed_text', lambda text: [0.0] * l2.VECTOR_DIMENSIONS):
        items = l2._extract_salient_event_items(turns, max_items=10)

    assert len(items) == 1
    assert items[0].source_ids == ['-1458277376']
    assert items[0].metadata['memory_kind'] == l2.MEMORY_KIND_SALIENT_EVENT
    assert items[0].metadata['salience_rule'] == 'enduring_personal_sleep_distress'
    assert '操蛋' in items[0].content


def test_timeout_snapshot_merge_preserves_concurrent_new_ingress(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    _record_at(state_path, 'g1', '1', 100)
    with patch.object(scheduler, 'STATE_PATH', state_path), scheduler._LOCK:
        work = scheduler._read_state()
        assert scheduler._seal_due_partial_batches(work, 280)
        scheduler._write_state(work)
    _record_at(state_path, 'g1', '2', 281)
    work['group_tick_batches']['history'][0]['tick_status'] = 'succeeded'
    work['group_tick_batches']['history'][0]['l2_status'] = 'succeeded'
    with patch.object(scheduler, 'STATE_PATH', state_path), scheduler._LOCK:
        merged = scheduler._merge_processed_group_batches(scheduler._read_state(), work)
        scheduler._write_state(merged)
    data = _state(state_path)['group_tick_batches']
    assert [row['message_id'] for row in data['groups']['g1']['pending']] == ['2']
    assert data['groups']['g1']['pending_deadline_at'] == 461
    assert data['history'][0]['tick_status'] == data['history'][0]['l2_status'] == 'succeeded'


def test_group_record_inbound_activity_does_not_create_legacy_counter(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    with patch.object(scheduler, 'STATE_PATH', state_path):
        scheduler.record_inbound_activity(route_scene='group', group_id='g1', user_id='1001', message_id='9001', text='legacy')
    assert 'memory_build' not in _state(state_path)


def test_tick_l2_id_parity_and_group_memory_activation_retired_private_retained(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    batch = {'batch_id': 'b', 'group_id': 'g1', 'message_ids': [str(i) for i in range(1, 11)], 'messages': [{'message_id': str(i), 'user_id': '1001', 'text': str(i)} for i in range(1, 11)], 'tick_status': 'pending', 'l2_status': 'pending'}
    payload = scheduler._topic_payload('g1', scheduler._batch_recent_context(batch) | {'entries': batch['messages']})
    assert payload['batch_message_ids'] == batch['message_ids']
    assert scheduler.evaluate_memory_build_trigger({'source_kind': 'recent_observation', 'subtype': 'ingress_recent', 'route_scene': 'group', 'group_id': 'g1', 'user_id': '1001', 'message_id': 'x'}, now=1)['enqueued'] == 0
    assert scheduler.evaluate_memory_build_trigger({'source_kind': 'model_final', 'subtype': 'active_mention_reply', 'route_scene': 'group', 'group_id': 'g1', 'reply_text': 'ok', 'evidence': {'subject_user_id': '1001', 'group_id': 'g1', 'evidence_message_ids': ['x'], 'confidence': .9}}, now=1)['enqueued'] == 0
    with patch.object(scheduler, 'STATE_PATH', state_path):
        result = scheduler.evaluate_memory_build_trigger({'source_kind': 'model_final', 'subtype': 'private_direct_reply', 'route_scene': 'private', 'user_id': '1001', 'reply_text': 'ok', 'evidence': {'subject_user_id': '1001', 'group_id': '', 'evidence_message_ids': ['9001'], 'confidence': .9}}, now=1)
    assert result['enqueued'] == 1


if __name__ == '__main__':
    import pytest
    raise SystemExit(pytest.main([__file__, '-q']))
