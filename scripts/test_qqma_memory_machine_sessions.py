from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from qq_agent_service.app.qqma_memory_v2 import build_l2_memory as l2
from qq_agent_service.app.qqma_memory_v2 import build_l3_user_profile as l3
from qq_agent_service.app.qqma_memory_v2 import machine_session_lifecycle as lifecycle
from qq_agent_service.app.qqma_memory_v2 import openclaw_cli


AGENT = 'qqmanageragent'
MODEL = 'openai/gpt-5.6-luna'


def test_openclaw_snapshot_exposes_machine_limit_metrics_and_pin_owner() -> None:
    key = lifecycle.session_key_for_lane('l2_summarizer')
    response = {'ok': True, 'result': {'session': {
        **_snapshot(key, 's1', tokens=1234, messages=7),
        'contextBudgetStatus': {'messageCount': 7},
    }}}
    proc = SimpleNamespace(returncode=0, stdout=json.dumps(response), stderr='')
    with patch.object(openclaw_cli.subprocess, 'run', return_value=proc):
        snapshot = openclaw_cli.describe_session_identity(key, agent_id=AGENT)
    assert snapshot['totalTokens'] == 1234 and snapshot['messageCount'] == 7

    patch_response = SimpleNamespace(returncode=0, stdout=json.dumps({'ok': True}), stderr='')
    with patch.object(openclaw_cli.subprocess, 'run', return_value=patch_response) as run, \
         patch('qq_agent_service.app.config_service.set_session_model_override', return_value=True), \
         patch.object(openclaw_cli, 'assert_memory_session_model') as verify:
        openclaw_cli.pin_memory_session_model(key, MODEL, agent_id=AGENT)
    params = json.loads(run.call_args.args[0][5])
    assert params == {'key': key, 'agentId': AGENT, 'model': MODEL}
    verify.assert_called_once_with(key, MODEL, agent_id=AGENT, thinking_level=None)


def _snapshot(key: str, session_id: str, *, active: bool = False, tokens: int = 0, messages: int = 0) -> dict:
    return {
        'exists': True,
        'key': key,
        'agentId': AGENT,
        'sessionId': session_id,
        'lifecycleRevision': f'rev-{session_id}',
        'updatedAt': 100,
        'status': 'running' if active else 'idle',
        'hasActiveRun': active,
        'activeRunIds': ['run-1'] if active else [],
        'activeWriterRunId': 'run-1' if active else '',
        'lastRunId': '',
        'endedAt': None,
        'abortedLastRun': None,
        'snapshotAt': 101,
        'totalTokens': tokens,
        'messageCount': messages,
    }


class FakeGateway:
    def __init__(self, sessions: dict[str, dict] | None = None) -> None:
        self.sessions = dict(sessions or {})
        self.deleted: list[str] = []
        self.pin_calls: list[dict] = []
        self.next_id = 1
        self.delete_raises_after_commit = False
        self.archive_limit_error = False
        self.archive_limit_replacement: dict | None = None
        self.fallback_raises_after_commit = False
        self.fallback_fails = False
        self.delete_transcript_calls: list[bool] = []

    def list(self, *, agent_id: str | None = None, limit: int = 1000, timeout_seconds: int = 0) -> list[dict]:
        assert agent_id == AGENT and limit == 5000
        return [
            {'key': key, 'agentId': AGENT, 'sessionId': row['sessionId']}
            for key, row in self.sessions.items()
        ]

    def describe(self, key: str, *, agent_id: str, timeout_seconds: int = 0) -> dict:
        assert agent_id == AGENT
        return dict(self.sessions.get(key) or {'exists': False, 'key': key, 'agentId': AGENT})

    def delete(self, key: str, **kwargs) -> dict:
        row = self.sessions[key]
        assert kwargs['agent_id'] == AGENT
        assert kwargs['expected_session_id'] == row['sessionId']
        assert kwargs['expected_lifecycle_revision'] == row['lifecycleRevision']
        assert kwargs['expected_session_updated_at'] == row['updatedAt']
        delete_transcript = bool(kwargs['delete_transcript'])
        self.delete_transcript_calls.append(delete_transcript)
        if delete_transcript and self.archive_limit_error:
            if self.archive_limit_replacement is not None:
                self.sessions[key] = dict(self.archive_limit_replacement)
            raise RuntimeError(f'gateway_sessions_delete_failed:Error: {lifecycle.ARCHIVE_LIMIT_ERROR}')
        if not delete_transcript and self.fallback_fails:
            raise RuntimeError('gateway_sessions_delete_failed:fallback_rejected')
        self.deleted.append(key)
        del self.sessions[key]
        if self.delete_raises_after_commit or (not delete_transcript and self.fallback_raises_after_commit):
            raise RuntimeError('gateway_sessions_delete_outcome_unknown:local_ack_timeout')
        return {'ok': True, 'key': key, 'deleted': True}

    def pin(self, key: str, model: str, **kwargs) -> None:
        self.pin_calls.append({'key': key, 'model': model, **kwargs})
        if key not in self.sessions:
            session_id = f'new-{self.next_id}'
            self.next_id += 1
            self.sessions[key] = _snapshot(key, session_id)


def _patch_gateway(fake: FakeGateway, state_path: Path, lock_path: Path):
    return (
        patch.object(lifecycle, 'STATE_PATH', state_path),
        patch.object(lifecycle, 'LOCK_PATH', lock_path),
        patch.object(lifecycle.openclaw_cli, 'list_session_identities', fake.list),
        patch.object(lifecycle.openclaw_cli, 'describe_session_identity', fake.describe),
        patch.object(lifecycle.openclaw_cli, 'delete_session', fake.delete),
        patch.object(lifecycle.openclaw_cli, 'pin_memory_session_model', fake.pin),
    )


def _enter_all(stack, patches) -> None:
    for item in patches:
        stack.enter_context(item)


def test_daily_keys_and_owned_key_filter_are_lane_isolated() -> None:
    first = datetime.fromisoformat('2026-10-25T00:01:00+08:00')
    second = datetime.fromisoformat('2026-10-26T00:01:00+08:00')
    a = lifecycle.session_key_for_lane('l2_summarizer', now=first)
    b = lifecycle.session_key_for_lane('l2_summarizer', now=second)
    quality = lifecycle.session_key_for_lane('l2_quality_review', now=first)
    assert a != b and a != quality
    assert lifecycle.owned_lane_for_key(a) == 'l2_summarizer'
    assert lifecycle.owned_lane_for_key('agent:qqmanageragent:qqma-recharge') == ''
    assert lifecycle.owned_lane_for_key('agent:qqmanageragent:main') == ''
    assert lifecycle.owned_lane_for_key('agent:qqmanageragent:qqma-memory-v2-l2-summarizer-dbad') == ''


def test_prepare_deletes_only_old_owned_sessions_and_pins_bounded_current(tmp_path: Path) -> None:
    legacy = 'agent:qqmanageragent:qqma-memory-v2-l2-summarizer-gpt-5-4-mini'
    old_daily = 'agent:qqmanageragent:qqma-memory-v2-l3-graph-d20261024'
    chat = 'agent:qqmanageragent:main'
    recharge = 'agent:qqmanageragent:qqma-recharge'
    fake = FakeGateway({
        legacy: _snapshot(legacy, 'legacy'),
        old_daily: _snapshot(old_daily, 'old-graph'),
        chat: _snapshot(chat, 'chat'),
        recharge: _snapshot(recharge, 'recharge'),
    })
    from contextlib import ExitStack
    with ExitStack() as stack:
        _enter_all(stack, _patch_gateway(fake, tmp_path / 'state.json', tmp_path / 'state.lock'))
        key = lifecycle.prepare_machine_session('l2_summarizer', MODEL)
    assert set(fake.deleted) == {legacy, old_daily}
    assert chat in fake.sessions and recharge in fake.sessions
    assert key in fake.sessions
    assert fake.pin_calls == [{
        'key': key,
        'model': MODEL,
        'agent_id': AGENT,
    }]


def test_active_obsolete_session_blocks_instead_of_racing_delete(tmp_path: Path) -> None:
    legacy = 'agent:qqmanageragent:qqma-memory-v2-l2-quality-review-gpt-5-4-mini'
    fake = FakeGateway({legacy: _snapshot(legacy, 'active', active=True)})
    from contextlib import ExitStack
    with ExitStack() as stack:
        _enter_all(stack, _patch_gateway(fake, tmp_path / 'state.json', tmp_path / 'state.lock'))
        try:
            lifecycle.prepare_machine_session('l2_quality_review', MODEL)
        except RuntimeError as exc:
            assert str(exc).startswith('machine_session_cleanup_blocked_active_run:')
        else:
            raise AssertionError('active obsolete machine session must block cleanup')
    assert fake.deleted == [] and fake.pin_calls == []
    state = json.loads((tmp_path / 'state.json').read_text(encoding='utf-8'))
    assert state['cleanup'][-1]['outcome'] == 'blocked_active_run'


def test_same_day_prepare_retries_obsolete_cleanup_after_active_run_finishes(tmp_path: Path) -> None:
    legacy = 'agent:qqmanageragent:qqma-memory-v2-l2-quality-review-gpt-5-4-mini'
    fake = FakeGateway({legacy: _snapshot(legacy, 'active', active=True)})
    state_path = tmp_path / 'state.json'
    from contextlib import ExitStack
    with ExitStack() as stack:
        _enter_all(stack, _patch_gateway(fake, state_path, tmp_path / 'state.lock'))
        try:
            lifecycle.prepare_machine_session('l2_quality_review', MODEL)
        except RuntimeError as exc:
            assert str(exc).startswith('machine_session_cleanup_blocked_active_run:')
        else:
            raise AssertionError('first prepare must stop while the obsolete session is active')
        first_state = json.loads(state_path.read_text(encoding='utf-8'))
        assert first_state.get('last_sweep_date') is None
        fake.sessions[legacy] = _snapshot(legacy, 'active', active=False)
        current_key = lifecycle.prepare_machine_session('l2_quality_review', MODEL)
    assert fake.deleted == [legacy]
    assert current_key in fake.sessions
    final_state = json.loads(state_path.read_text(encoding='utf-8'))
    assert final_state['last_sweep_date'] == lifecycle._date_stamp()


def test_unknown_delete_outcome_is_reconciled_without_blind_retry(tmp_path: Path) -> None:
    legacy = 'agent:qqmanageragent:qqma-memory-v2-l3-graph-extractor-gpt-5-6-luna'
    fake = FakeGateway({legacy: _snapshot(legacy, 'legacy')})
    fake.delete_raises_after_commit = True
    from contextlib import ExitStack
    with ExitStack() as stack:
        _enter_all(stack, _patch_gateway(fake, tmp_path / 'state.json', tmp_path / 'state.lock'))
        lifecycle.prepare_machine_session('l3_graph', MODEL)
    assert fake.deleted == [legacy]
    state = json.loads((tmp_path / 'state.json').read_text(encoding='utf-8'))
    assert any(row['outcome'] == 'deleted_reconciled' for row in state['cleanup'])


def test_archive_limit_uses_one_fresh_cas_delete_without_transcript_archive(tmp_path: Path) -> None:
    legacy = 'agent:qqmanageragent:qqma-memory-v2-l2-summarizer-gpt-5-4-mini'
    fake = FakeGateway({legacy: _snapshot(legacy, 'oversized')})
    fake.archive_limit_error = True
    from contextlib import ExitStack
    state_path = tmp_path / 'state.json'
    with ExitStack() as stack:
        _enter_all(stack, _patch_gateway(fake, state_path, tmp_path / 'state.lock'))
        lifecycle.prepare_machine_session('l2_summarizer', MODEL)
    assert fake.delete_transcript_calls[:2] == [True, False]
    assert fake.deleted == [legacy]
    state = json.loads(state_path.read_text(encoding='utf-8'))
    outcomes = [row['outcome'] for row in state['cleanup']]
    assert outcomes[:2] == ['archive_limit_fallback_attempted', 'deleted_without_transcript_archive']


def test_archive_wording_without_exact_limit_does_not_fallback(tmp_path: Path) -> None:
    legacy = 'agent:qqmanageragent:qqma-memory-v2-l2-summarizer-gpt-5-4-mini'
    fake = FakeGateway({legacy: _snapshot(legacy, 'oversized')})
    from contextlib import ExitStack
    state_path = tmp_path / 'state.json'
    with ExitStack() as stack:
        _enter_all(stack, _patch_gateway(fake, state_path, tmp_path / 'state.lock'))
        with patch.object(lifecycle.openclaw_cli, 'delete_session', side_effect=RuntimeError('gateway_sessions_delete_failed:archive encoding unavailable')):
            try:
                lifecycle.prepare_machine_session('l2_summarizer', MODEL)
            except RuntimeError as exc:
                assert str(exc).startswith('machine_session_delete_unresolved:')
            else:
                raise AssertionError('generic archive errors must remain fail closed')
    assert fake.delete_transcript_calls == []


def test_archive_limit_fallback_stops_on_changed_or_active_identity(tmp_path: Path) -> None:
    legacy = 'agent:qqmanageragent:qqma-memory-v2-l2-summarizer-gpt-5-4-mini'
    cases = [
        (_snapshot(legacy, 'replacement'), 'machine_session_archive_limit_identity_changed:'),
        (_snapshot(legacy, 'oversized', active=True), 'machine_session_archive_limit_active_run:'),
    ]
    from contextlib import ExitStack
    for index, (replacement, expected) in enumerate(cases):
        fake = FakeGateway({legacy: _snapshot(legacy, 'oversized')})
        fake.archive_limit_error = True
        fake.archive_limit_replacement = replacement
        with ExitStack() as stack:
            _enter_all(stack, _patch_gateway(fake, tmp_path / f'state-{index}.json', tmp_path / f'state-{index}.lock'))
            try:
                lifecycle.prepare_machine_session('l2_summarizer', MODEL)
            except RuntimeError as exc:
                assert str(exc).startswith(expected)
            else:
                raise AssertionError('changed or active fallback identity must block deletion')
        assert fake.delete_transcript_calls == [True]


def test_archive_limit_fallback_unknown_outcome_reconciles_without_third_delete(tmp_path: Path) -> None:
    legacy = 'agent:qqmanageragent:qqma-memory-v2-l2-summarizer-gpt-5-4-mini'
    fake = FakeGateway({legacy: _snapshot(legacy, 'oversized')})
    fake.archive_limit_error = True
    fake.fallback_raises_after_commit = True
    from contextlib import ExitStack
    state_path = tmp_path / 'state.json'
    with ExitStack() as stack:
        _enter_all(stack, _patch_gateway(fake, state_path, tmp_path / 'state.lock'))
        lifecycle.prepare_machine_session('l2_summarizer', MODEL)
    assert fake.delete_transcript_calls == [True, False]
    state = json.loads(state_path.read_text(encoding='utf-8'))
    assert any(row['outcome'] == 'deleted_without_transcript_archive_reconciled' for row in state['cleanup'])


def test_archive_limit_fallback_failure_remains_unresolved(tmp_path: Path) -> None:
    legacy = 'agent:qqmanageragent:qqma-memory-v2-l2-summarizer-gpt-5-4-mini'
    fake = FakeGateway({legacy: _snapshot(legacy, 'oversized')})
    fake.archive_limit_error = True
    fake.fallback_fails = True
    from contextlib import ExitStack
    with ExitStack() as stack:
        _enter_all(stack, _patch_gateway(fake, tmp_path / 'state.json', tmp_path / 'state.lock'))
        try:
            lifecycle.prepare_machine_session('l2_summarizer', MODEL)
        except RuntimeError as exc:
            assert str(exc).startswith('machine_session_archive_limit_delete_unresolved:')
        else:
            raise AssertionError('failed no-archive fallback must remain unresolved')
    assert fake.delete_transcript_calls == [True, False]


def test_gateway_and_event_limits_rotate_exact_current_incarnation(tmp_path: Path) -> None:
    key = lifecycle.session_key_for_lane('l3_group_profile')
    fake = FakeGateway({
        key: _snapshot(key, 'oversized', tokens=lifecycle.MACHINE_SESSION_MAX_TOTAL_TOKENS),
    })
    state_path = tmp_path / 'state.json'
    state_path.write_text(json.dumps({
        'schema_version': 1,
        'last_sweep_date': lifecycle._date_stamp(),
        'cleanup': [],
        'lanes': {'l3_group_profile': {
            'key': key,
            'session_id': 'oversized',
            'completed_events': 2,
            'pinned_model': MODEL,
        }},
    }), encoding='utf-8')
    from contextlib import ExitStack
    with ExitStack() as stack:
        _enter_all(stack, _patch_gateway(fake, state_path, tmp_path / 'state.lock'))
        lifecycle.prepare_machine_session('l3_group_profile', MODEL)
        replacement_id = fake.sessions[key]['sessionId']
        state = json.loads(state_path.read_text(encoding='utf-8'))
        state['lanes']['l3_group_profile']['completed_events'] = lifecycle.MACHINE_SESSION_MAX_COMPLETED_EVENTS - 1
        state_path.write_text(json.dumps(state), encoding='utf-8')
        result = lifecycle.complete_machine_session_event('l3_group_profile', key)
    assert 'oversized' != replacement_id
    assert fake.deleted == [key, key]
    assert result['retired'] is True and result['limit_reason'] == 'completed_events'
    assert key not in fake.sessions


def test_history_message_limit_rotates_without_touching_chat_session(tmp_path: Path) -> None:
    key = lifecycle.session_key_for_lane('l2_quality_review')
    chat = 'agent:qqmanageragent:qqbot:direct:1001'
    fake = FakeGateway({
        key: _snapshot(key, 'history-full', messages=lifecycle.MACHINE_SESSION_MAX_HISTORY_MESSAGES),
        chat: _snapshot(chat, 'chat'),
    })
    state_path = tmp_path / 'state.json'
    state_path.write_text(json.dumps({
        'schema_version': 1,
        'last_sweep_date': lifecycle._date_stamp(),
        'cleanup': [],
        'lanes': {'l2_quality_review': {
            'key': key,
            'session_id': 'history-full',
            'completed_events': 1,
            'pinned_model': MODEL,
        }},
    }), encoding='utf-8')
    from contextlib import ExitStack
    with ExitStack() as stack:
        _enter_all(stack, _patch_gateway(fake, state_path, tmp_path / 'state.lock'))
        lifecycle.prepare_machine_session('l2_quality_review', MODEL)
    assert fake.deleted == [key]
    assert chat in fake.sessions and fake.sessions[chat]['sessionId'] == 'chat'
    state = json.loads(state_path.read_text(encoding='utf-8'))
    assert state['cleanup'][-1]['reason'] == 'hard_limit:history_messages'


def test_prompt_prefix_is_invariant_with_variable_payload_and_l3_families_are_distinct() -> None:
    common = {'index': 0, 'user_id': '1001', 'group_id': 'private', 'message_id': 'm1', 'text': '偏好简洁回复'}
    private_prompt = l2._summarizer_prompt(
        l1_1_latest_context=[], l1_2_target_turns=[common], l1_3_older_context=[],
        stream_key='private:1001', existing_l2_context=[],
    )
    group_prompt = l2._summarizer_prompt(
        l1_1_latest_context=[{**common, 'index': 1, 'message_id': 'm2'}],
        l1_2_target_turns=[{**common, 'group_id': '111', 'message_id': 'm3'}],
        l1_3_older_context=[], stream_key='group:111',
        existing_l2_context=[{'id': 'l2_1', 'fact': '1001 偏好简洁回复'}],
    )
    assert private_prompt.split('IN:', 1)[0] == group_prompt.split('IN:', 1)[0]

    item = l3.L2SourceItem(
        id='l2_1', content='1001 偏好简洁回复', subject_user_id='1001', group_id='111',
        scope='group', confidence=0.9, source_type='group', source_ids=['m1'],
        created_at='2026-10-25T00:00:00Z', last_seen_at='2026-10-25T00:00:00Z',
        quality_flags=[], metadata={},
    )
    user = l3._l3_extractor_prompt(user_id='1001', items=[item])
    batch = l3._l3_batch_extractor_prompt(items_by_user={'1001': [item]})
    group = l3._group_l3_extractor_prompt(group_id='111', items=[item])
    graph = l3._l3_graph_extractor_prompt(items=[item])
    assert all('输入 JSON：\n' in prompt for prompt in (user, batch, group, graph))
    assert len({
        l3.L3_USER_PROFILE_LANE,
        l3.L3_USER_PROFILE_BATCH_LANE,
        l3.L3_GROUP_PROFILE_LANE,
        l3.L3_GRAPH_LANE,
    }) == 4


if __name__ == '__main__':
    import pytest
    raise SystemExit(pytest.main([__file__, '-q']))
