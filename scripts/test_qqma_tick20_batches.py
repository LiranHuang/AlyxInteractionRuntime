from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch
import inspect
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'qq_agent_service'))
sys.path.insert(0, str(ROOT))

from plugins.proactive import runtime as scheduler
from qq_agent_service.app.qqma_memory_v2 import assemble_qqma_tick_memory_prompt as assembler
from qq_agent_service.app.qqma_memory_v2 import build_l2_memory as l2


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


def test_zero_one_nineteen_and_timeout_boundary(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    assert _seal_due(state_path, 10_000) == []
    assert _state(state_path) == {}

    _record_at(state_path, 'g1', '1', 100)
    assert _seal_due(state_path, 100 + 10 * 60 - 1) == []
    assert len(_state(state_path)['group_tick_batches']['groups']['g1']['pending']) == 1
    sealed = _seal_due(state_path, 100 + 10 * 60)
    assert [batch['message_ids'] for batch in sealed] == [['1']]
    assert sealed[0]['seal_reason'] == 'timeout_10m'
    assert sealed[0]['window_started_at'] == 100
    assert sealed[0]['window_deadline_at'] == 700
    group = _state(state_path)['group_tick_batches']['groups']['g1']
    assert group['pending'] == []
    assert 'pending_deadline_at' not in group

    for i in range(2, 21):
        _record_at(state_path, 'g1', str(i), 2000 + i)
    assert len(_state(state_path)['group_tick_batches']['groups']['g1']['pending']) == 19
    partial = _seal_due(state_path, 2002 + 10 * 60)
    assert partial[0]['message_ids'] == list(map(str, range(2, 21)))


def test_group_deadlines_are_isolated_and_reset_after_full_and_timeout(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    _record_at(state_path, 'g1', '1', 100)
    _record_at(state_path, 'g2', '1', 200)
    assert [batch['group_id'] for batch in _seal_due(state_path, 700)] == ['g1']
    data = _state(state_path)['group_tick_batches']
    assert data['groups']['g2']['pending_deadline_at'] == 800

    for mid in range(2, 21):
        _record_at(state_path, 'g2', str(mid), 200 + mid)
    data = _state(state_path)['group_tick_batches']
    full = data['history'][-1]
    assert full['seal_reason'] == 'count_20'
    assert full['message_ids'] == list(map(str, range(1, 21)))
    assert data['groups']['g2']['pending'] == []
    assert 'pending_deadline_at' not in data['groups']['g2']

    _record_at(state_path, 'g2', '21', 3000)
    assert _state(state_path)['group_tick_batches']['groups']['g2']['pending_deadline_at'] == 3600
    assert _seal_due(state_path, 3599) == []
    assert _seal_due(state_path, 3600)[0]['message_ids'] == ['21']


def test_restart_migrates_overdue_pending_from_recorded_at_without_reset(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'
    pending = [
        {'message_id': str(i), 'user_id': '1001', 'text': str(i), 'recorded_at': 100 + i}
        for i in range(1, 4)
    ]
    state_path.write_text(json.dumps({'group_tick_batches': {'groups': {'g1': {'pending': pending, 'seen_message_ids': ['1', '2', '3']}}, 'history': []}}), encoding='utf-8')
    sealed = _seal_due(state_path, 701)
    assert sealed[0]['message_ids'] == ['1', '2', '3']
    assert sealed[0]['window_started_at'] == 101
    assert sealed[0]['window_deadline_at'] == 701
    assert sealed[0]['seal_reason'] == 'timeout_10m'


def test_restart_clamps_persisted_30_minute_deadline_to_10_minutes(tmp_path: Path) -> None:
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
    assert persisted['pending_deadline_at'] == 700
    assert _seal_due(state_path, 699) == []
    sealed = _seal_due(state_path, 700)
    assert sealed[0]['message_ids'] == ['1']
    assert sealed[0]['window_deadline_at'] == 700
    assert sealed[0]['seal_reason'] == 'timeout_10m'


def test_late_ingress_seals_expired_window_before_starting_next(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    _record_at(state_path, 'g1', '1', 100)
    result = _record_at(state_path, 'g1', '2', 700)
    data = _state(state_path)['group_tick_batches']
    assert result['sealed_batch_ids'] == [data['history'][0]['batch_id']]
    assert len(data['history']) == 1
    assert data['history'][0]['message_ids'] == ['1']
    assert data['history'][0]['seal_reason'] == 'timeout_10m'
    assert [row['message_id'] for row in data['groups']['g1']['pending']] == ['2']
    assert data['groups']['g1']['pending_deadline_at'] == 1300


def test_19_20_40_boundaries_ordered_and_restart_safe(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'
    state_path.write_text('{}', encoding='utf-8')
    _record(state_path, 'g1', 19)
    assert _state(state_path)['group_tick_batches']['history'] == []
    _record(state_path, 'g1', 21, 20)
    history = _state(state_path)['group_tick_batches']['history']
    assert [batch['message_ids'] for batch in history] == [list(map(str, range(1, 21))), list(map(str, range(21, 41)))]
    assert _state(state_path)['group_tick_batches']['groups']['g1']['pending'] == []
    # Reloading state through the canonical reader preserves both sealed batches.
    with patch.object(scheduler, 'STATE_PATH', state_path):
        assert len(scheduler._group_batch_state(scheduler._read_state())['history']) == 2


def test_unfinished_batches_are_never_evicted_and_snapshot_source_facts(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    with patch.object(scheduler, 'STATE_PATH', state_path):
        for batch_no in range(101):
            for offset in range(20):
                scheduler.record_group_batch_message(group_id='g1', user_id='1001', message_id=str(batch_no * 20 + offset + 1), source_facts=[{'type': 'qq_chat_image_path', 'path': '/tmp/x.png'}])
    data = _state(state_path)['group_tick_batches']
    assert len(data['history']) == 101
    assert all(item['tick_status'] == 'pending' for item in data['history'])
    assert data['history'][0]['messages'][0]['source_facts'][0]['path'] == '/tmp/x.png'


def test_duplicate_alyx_and_cross_group_are_isolated(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    with patch.object(scheduler, 'STATE_PATH', state_path):
        for i in range(1, 20):
            scheduler.record_group_batch_message(group_id='g1', user_id='1001', message_id=str(i))
        scheduler.record_group_batch_message(group_id='g1', user_id='1001', message_id='1')
        scheduler.record_group_batch_message(group_id='g1', user_id='2267236706', message_id='alyx')
        scheduler.record_group_batch_message(group_id='g2', user_id='1001', message_id='1')
        scheduler.record_group_batch_message(group_id='g2', user_id='1001', message_id='2')
    data = _state(state_path)['group_tick_batches']
    assert data['history'] == []
    assert len(data['groups']['g1']['pending']) == 19
    assert len(data['groups']['g2']['pending']) == 2


def test_prior_pending_does_not_lose_next_batch_and_sides_retry_independently(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    _record(state_path, 'g1', 40)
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
    from qq_agent_service.app.openclaw_persistent_backend import _memory_build_evidence_contract_lines
    group_payload = {'current_speaker': {'user_id': '1001', 'group_id': 'g1'}, 'group': {'group_id': 'g1'}, 'message_id': '9001', 'reply_delivery': {'direct_bot_mention': True}}
    private_payload = {'current_speaker': {'user_id': '1001', 'group_id': ''}, 'group': {'group_id': ''}, 'message_id': '9001', 'reply_delivery': {'direct_bot_mention': False}}
    assert _memory_build_evidence_contract_lines(group_payload) == []
    assert _memory_build_evidence_contract_lines(private_payload)


def test_batch_submission_idempotency_key_is_stable_and_scoped() -> None:
    from qq_agent_service.app import openclaw_persistent_backend as backend
    first = scheduler._topic_payload('g1', {'batch_id': 'qqma-g20-g1-abc', 'batch_message_ids': ['1']})
    retry = scheduler._topic_payload('g1', {'batch_id': 'qqma-g20-g1-abc', 'batch_message_ids': ['1']})
    other = scheduler._topic_payload('g1', {'batch_id': 'qqma-g20-g1-def', 'batch_message_ids': ['2']})
    req1 = backend._build_worker_request(first, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    req2 = backend._build_worker_request(retry, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    req3 = backend._build_worker_request(other, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    assert req1['idempotency_key'] == req2['idempotency_key']
    assert req1['idempotency_key'] != req3['idempotency_key']
    assert req1['idempotency_key'] == 'qqma-group-tick:qqma-g20-g1-abc'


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
    from qq_agent_service.app.plugin_service_adapters import MemoryServiceAdapter
    from qqa_plugin_sdk.memory import MemoryService
    assert 'batch_message_ids' in inspect.signature(MemoryServiceAdapter.assemble_tick_prompt).parameters
    assert 'batch_message_ids' in inspect.signature(MemoryService.assemble_tick_prompt).parameters
    backend_source = (ROOT / 'qq_agent_service' / 'app' / 'openclaw_persistent_backend.py').read_text(encoding='utf-8')
    assert "if not gid:\n        source = 'active_mention_reply'" in backend_source
    captured = {}
    def fake_assemble(**kwargs):
        captured.update(kwargs)
        return {'prompt_text': 'ok'}
    with patch('qq_agent_service.app.qqma_memory_v2.assemble_qqma_tick_memory_prompt.assemble_qqma_tick_memory_prompt', fake_assemble):
        from qq_agent_service.app.plugin_service_adapters import MemoryServiceAdapter
        MemoryServiceAdapter().assemble_tick_prompt(group_id='g1', batch_message_ids=['9001', '9002'])
    assert captured['batch_message_ids'] == ['9001', '9002']


def test_main_capture_hook_precedes_group_early_returns() -> None:
    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    assert source.index('group_memory_recorded = False') < source.index('target_group_recall = _recall_target_group_message')
    assert source.index("record_group_recent_context(str(group_id") < source.index('qqma_proactive_scheduler.record_group_batch_message(')
    assert "if scene == 'group':\n        tm_ctx = {" in source


def test_tick_failure_retries_only_tick_side() -> None:
    batch = {'batch_id': 'b', 'group_id': 'g1', 'message_ids': [str(i) for i in range(1, 21)], 'messages': [], 'tick_status': 'pending', 'l2_status': 'succeeded', 'l2_result': {'ok': True}}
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
    batch = {'batch_id': 'b', 'group_id': 'g1', 'message_ids': [str(i) for i in range(1, 21)], 'messages': [], 'tick_status': 'pending', 'l2_status': 'pending'}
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
    batch = {'batch_id': 'b', 'group_id': 'g1', 'message_ids': [str(i) for i in range(1, 21)], 'messages': [], 'tick_status': 'pending', 'l2_status': 'pending'}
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
        'seal_reason': 'timeout_10m', 'window_started_at': 100, 'window_deadline_at': 700,
        'sealed_at': 700, 'tick_status': 'pending', 'l2_status': 'pending',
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
        scheduler._process_group_tick_batches(data, 700)
        scheduler._process_group_tick_batches(data, 715)
    assert batch['tick_status'] == batch['l2_status'] == 'succeeded'
    assert tick_keys == ['qqma-group-tick:timeout-batch'] * 2
    assert attempts == {'tick': 2, 'l2': 2}


def test_l2_exact_batch_passes_exact_ordered_records_to_summarizer(tmp_path: Path) -> None:
    from qq_agent_service.app.qqma_memory_v2 import build_l2_memory as l2
    captured = {}
    records = [{'message_id': str(i), 'user_id': '1001', 'group_id': 'g1', 'text': f'batch-{i}'} for i in range(1, 21)]
    records.insert(0, {'message_id': 'outside-before', 'user_id': '1001', 'group_id': 'g1', 'text': 'outside'})
    records.append({'message_id': 'outside-after', 'user_id': '1001', 'group_id': 'g1', 'text': 'outside'})
    def fake_extract(turns, **kwargs):
        captured['turns'] = turns
        return []
    with patch.object(l2, '_extract_l2_items_with_summarizer', fake_extract), patch.object(l2, '_pin_summarizer_session_model', lambda: None), patch.object(l2, '_refresh_l2_derived_indexes', lambda **kwargs: {}):
        result = l2.build_l2_memory(group_id='g1', db_path=tmp_path / 'l2.sqlite', staging=False, source_message_ids=[str(i) for i in range(1, 21)], source_records=records)
    assert result['source_turns_scanned'] == 20
    assert [turn.message_id for turn in captured['turns']] == [str(i) for i in range(1, 21)]
    assert [turn.text for turn in captured['turns']] == [f'batch-{i}' for i in range(1, 21)]


def test_prompt_exact_20_bypasses_old_limit_ttl_and_injected_skip() -> None:
    ids = [str(i) for i in range(1, 21)]
    ctx = {'entries': [{'message_id': mid, 'user_id': '1001', 'role': 'user', 'text': f'turn {mid}', 'ts': mid, 'qqma_prompt_injected_at': 'old'} for mid in ids]}
    with patch.object(assembler, 'recall_l2_for_front_prompt', lambda **kwargs: {'items': []}), patch.object(assembler, 'recall_l3_group_profile', lambda **kwargs: []), patch.object(assembler, 'recall_l3_user_profile', lambda **kwargs: []):
        packet = assembler.assemble_qqma_tick_memory_prompt(group_id='g1', group_recent_context=ctx, batch_message_ids=ids)
    assert packet['l1_injected_message_ids'] == ids
    assert packet['batch_message_ids'] == ids
    assert '【临时记忆】' in packet['prompt_text']
    assert '【短期记忆】' not in packet['prompt_text']


def test_full_and_partial_batches_have_exact_prompt_l2_order_parity() -> None:
    for size, reason in ((20, 'count_20'), (3, 'timeout_10m')):
        ids = [str(i) for i in range(1, size + 1)]
        messages = [{'message_id': mid, 'user_id': '1001', 'text': f'turn {mid}', 'recorded_at': i} for i, mid in enumerate(ids)]
        batch = {
            'batch_id': f'b-{size}', 'group_id': 'g1', 'message_ids': ids, 'messages': messages,
            'seal_reason': reason, 'window_started_at': 100, 'window_deadline_at': 1900, 'sealed_at': 1900,
        }
        with patch.object(scheduler, 'get_group_recent_context', return_value={
            'entries': [{'message_id': mid, 'user_id': '1001', 'text': f'changed-live-{mid}'} for mid in ids],
        }):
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
        with patch('qq_agent_service.app.qqma_memory_v2.build_l2_memory.build_l2_memory', fake_build_l2):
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
    assert str(image_path) in captured['prompt']


def test_l2_text_only_prompt_has_no_image_tool_requirement() -> None:
    turns = l2._source_turns_from_exact_records([{
        'message_id': '9002', 'user_id': '1001', 'group_id': 'g1', 'text': '普通文字消息',
    }], expected_group_id='g1')
    clean = l2._clean_turn_for_llm(turns[0]); assert clean is not None
    prompt = l2._summarizer_prompt(l1_1_latest_context=[], l1_2_target_turns=[dict(clean, index=0)], l1_3_older_context=[], stream_key='group:g1')
    assert '请调用 image 工具读取这些本地图片路径' not in prompt
    payload = json.loads(prompt.split('IN:', 1)[1])
    assert 'images' not in payload['target'][0]


def test_timeout_snapshot_merge_preserves_concurrent_new_ingress(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    _record_at(state_path, 'g1', '1', 100)
    with patch.object(scheduler, 'STATE_PATH', state_path), scheduler._LOCK:
        work = scheduler._read_state()
        assert scheduler._seal_due_partial_batches(work, 700)
        scheduler._write_state(work)
    _record_at(state_path, 'g1', '2', 701)
    work['group_tick_batches']['history'][0]['tick_status'] = 'succeeded'
    work['group_tick_batches']['history'][0]['l2_status'] = 'succeeded'
    with patch.object(scheduler, 'STATE_PATH', state_path), scheduler._LOCK:
        merged = scheduler._merge_processed_group_batches(scheduler._read_state(), work)
        scheduler._write_state(merged)
    data = _state(state_path)['group_tick_batches']
    assert [row['message_id'] for row in data['groups']['g1']['pending']] == ['2']
    assert data['groups']['g1']['pending_deadline_at'] == 1301
    assert data['history'][0]['tick_status'] == data['history'][0]['l2_status'] == 'succeeded'


def test_group_record_inbound_activity_does_not_create_legacy_counter(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    with patch.object(scheduler, 'STATE_PATH', state_path):
        scheduler.record_inbound_activity(route_scene='group', group_id='g1', user_id='1001', message_id='9001', text='legacy')
    assert 'memory_build' not in _state(state_path)


def test_tick_l2_id_parity_and_group_memory_activation_retired_private_retained(tmp_path: Path) -> None:
    state_path = tmp_path / 'state.json'; state_path.write_text('{}', encoding='utf-8')
    batch = {'batch_id': 'b', 'group_id': 'g1', 'message_ids': [str(i) for i in range(1, 21)], 'messages': [{'message_id': str(i), 'user_id': '1001', 'text': str(i)} for i in range(1, 21)], 'tick_status': 'pending', 'l2_status': 'pending'}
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
