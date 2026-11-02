from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from plugins.arsenal import arsenal_orders
from plugins.arsenal import qqma_recharge_session_lifecycle as lifecycle
from plugins.arsenal import qqma_recharge_dispatcher as recharge_dispatcher
from plugins.arsenal import qqma_recharge_queue as recharge_queue


def _dispatch(task_id: str = 'task-1', order_id: str = 'order-1') -> dict[str, str]:
    return {'task_id': task_id, 'source_order_id': order_id}


def _snapshot(*, exists: bool = True, run_id: str = 'run-1', active: bool = False, updated_at: int = 10, **extra: object) -> dict[str, object]:
    if not exists:
        return {'exists': False, 'key': lifecycle.RECHARGE_SESSION_KEY, 'agentId': lifecycle.RECHARGE_AGENT_ID}
    return {
        'exists': True,
        'key': lifecycle.RECHARGE_SESSION_KEY,
        'agentId': lifecycle.RECHARGE_AGENT_ID,
        'sessionId': 'session-1',
        'lifecycleRevision': 'revision-1',
        'updatedAt': updated_at,
        'lastRunId': run_id,
        'status': 'running' if active else 'done',
        'hasActiveRun': active,
        'activeRunIds': [run_id] if active else [],
        'activeWriterRunId': run_id if active else '',
        'endedAt': None if active else 99,
        'abortedLastRun': False,
        **extra,
    }


def _report(path: Path, dispatch: dict[str, str], status: str) -> Path:
    path.write_text(json.dumps({
        'status': status,
        'task_id': dispatch['task_id'],
        'source_order_id': dispatch['source_order_id'],
    }), encoding='utf-8')
    return path


@pytest.fixture(autouse=True)
def isolated_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Tests historically named the imported CLI alias; production keeps the
    # direct ``session_cli`` dependency as the sole external-session owner.
    monkeypatch.setattr(lifecycle, 'openclaw_cli', lifecycle.session_cli, raising=False)
    monkeypatch.setattr(lifecycle, 'STATE_DIR', tmp_path / 'state')
    monkeypatch.setattr(lifecycle, 'STATE_PATH', tmp_path / 'state' / 'fixed_lane.json')
    monkeypatch.setattr(lifecycle, 'RUNS_DIR', tmp_path / 'state' / 'runs')
    monkeypatch.setattr(lifecycle, 'LOCK_PATH', tmp_path / 'state' / 'fixed_lane.lock')
    monkeypatch.setattr(lifecycle, 'EXECUTION_LOCK_PATH', tmp_path / 'state' / 'fixed_lane.execution.lock')
    monkeypatch.setattr(lifecycle.qqma_desktop_lane, 'LOCK_PATH', tmp_path / 'state' / 'desktop_lane.lock')
    monkeypatch.setattr(lifecycle, '_catalog_lane_available', lambda: True)
    monkeypatch.setattr(lifecycle, '_terminal_report_path', lambda dispatch: str(tmp_path / f"{dispatch['task_id']}_terminal.json"))
    monkeypatch.setattr(lifecycle.openclaw_cli, 'reset_session', lambda *_args, **_kwargs: {'ok': True, 'key': lifecycle.RECHARGE_SESSION_KEY})
    lifecycle.stop_coordinator()
    yield
    lifecycle.stop_coordinator()


def _bound(monkeypatch: pytest.MonkeyPatch, *, dispatch: dict[str, str] | None = None, snapshot: dict[str, object] | None = None) -> dict[str, str]:
    dispatch = dispatch or _dispatch()
    snapshot = snapshot or _snapshot()
    reads = [_snapshot(exists=False), snapshot]
    monkeypatch.setattr(
        lifecycle.openclaw_cli, 'describe_session_identity',
        lambda *_args, **_kwargs: dict(reads.pop(0) if reads else snapshot),
    )
    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['acquired'] is True
    with lifecycle.submission_execution(dispatch) as claim:
        assert claim['ok'] is True
        assert lifecycle.bind_submission(dispatch, {'submitted': True, 'run_id': 'run-1'}, execution_owned=True)['ok'] is True
    return dispatch


@pytest.mark.parametrize('status', ['purchase_completed', 'aborted_by_qqma', 'product_out_of_stock'])
def test_terminal_outcomes_delete_only_after_bound_done_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str,
) -> None:
    dispatch = _bound(monkeypatch)
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda _paths, _status: True)
    report = _report(tmp_path / 'terminal.json', dispatch, status)
    calls: list[dict[str, object]] = []
    reads = [_snapshot(), _snapshot(exists=False)]
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: dict(reads.pop(0)))
    monkeypatch.setattr(
        lifecycle.openclaw_cli, 'delete_session',
        lambda *_args, **kwargs: calls.append(kwargs) or {
            'deleted': True, 'key': lifecycle.RECHARGE_SESSION_KEY,
            'archived': ['/archives/task-1.jsonl.zst'],
        },
    )

    assert lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': status, 'terminal': True})['ok'] is True
    assert lifecycle.sweep_once()['state'] == 'CLEANED'
    assert len(calls) == 1
    assert report.exists()  # cleanup never erases order evidence.
    history = lifecycle.RUNS_DIR / f"{dispatch['task_id']}.json"
    assert history.exists()
    assert json.loads(history.read_text(encoding='utf-8'))['archive_receipt']['archived']


def test_running_or_identity_drift_never_deletes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dispatch = _bound(monkeypatch)
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda _paths, _status: True)
    report = _report(tmp_path / 'terminal.json', dispatch, 'purchase_completed')
    lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': 'purchase_completed', 'terminal': True})
    calls: list[object] = []
    monkeypatch.setattr(lifecycle.openclaw_cli, 'delete_session', lambda *_args, **_kwargs: calls.append(True))
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: _snapshot(active=True))
    assert lifecycle.sweep_once()['state'] == 'RUNNING'
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: _snapshot(run_id='foreign-run'))
    # A later terminal report can only lead to the same original run identity.
    assert lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': 'purchase_completed', 'terminal': True})['ok'] is True
    assert lifecycle.sweep_once()['state'] == 'HOLD_IDENTITY_DRIFT'
    assert not calls


def test_air_mcp_recharge_session_is_retained_after_terminal_business_result(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    dispatch = _dispatch()
    reset_calls: list[object] = []
    describe_calls: list[object] = []
    delete_calls: list[object] = []
    monkeypatch.setattr(lifecycle.openclaw_cli, 'reset_session', lambda *_args, **_kwargs: reset_calls.append(True))
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: describe_calls.append(True))
    monkeypatch.setattr(lifecycle.openclaw_cli, 'delete_session', lambda *_args, **_kwargs: delete_calls.append(True))

    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['acquired'] is True
    with lifecycle.submission_execution(dispatch) as claim:
        assert claim['ok'] is True
        assert lifecycle.bind_submission(dispatch, {'submitted': True, 'run_id': 'air-task-1'}, execution_owned=True)['ok'] is True
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda _paths, _status: True)
    report = _report(tmp_path / 'terminal.json', dispatch, 'purchase_completed')
    assert lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': 'purchase_completed', 'terminal': True})['ok'] is True

    assert lifecycle.state()['state'] == 'COMPLETE'
    assert lifecycle.lane_available() is True
    assert lifecycle.sweep_once() == {'state': 'COMPLETE', 'deleted': False, 'session_retained': True}
    assert not reset_calls and not describe_calls and not delete_calls
    assert (lifecycle.RUNS_DIR / f"{dispatch['task_id']}.json").exists()


def test_recharge_submission_rejects_active_catalog_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lifecycle, '_catalog_lane_available', lambda: False)

    acquired = lifecycle.acquire_submission(_dispatch(), operator_user_id='operator')

    assert acquired == {'acquired': False, 'reason': 'qqma_desktop_lane_held:catalog'}
    assert lifecycle.state() == {}


def test_active_writer_without_last_run_id_waits_instead_of_holding_identity_drift(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    dispatch = _bound(monkeypatch)
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda _paths, _status: True)
    report = _report(tmp_path / 'terminal.json', dispatch, 'purchase_completed')
    lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': 'purchase_completed', 'terminal': True})
    active = _snapshot(
        active=True,
        lastRunId='',
        activeRunIds=[],
        activeWriterRunId='run-1',
    )
    calls: list[object] = []
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: dict(active))
    monkeypatch.setattr(lifecycle.openclaw_cli, 'delete_session', lambda *_args, **_kwargs: calls.append(True))

    result = lifecycle.sweep_once()

    assert result == {'state': 'RUNNING', 'deleted': False}
    assert lifecycle.state()['state'] == 'RUNNING'
    assert not calls


def test_matching_completed_run_recovers_identity_hold_and_deletes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    dispatch = _bound(monkeypatch)
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda _paths, _status: True)
    report = _report(tmp_path / 'terminal.json', dispatch, 'purchase_completed')
    lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': 'purchase_completed', 'terminal': True})
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'describe_session_identity',
        lambda *_args, **_kwargs: _snapshot(run_id='foreign-run'),
    )
    assert lifecycle.sweep_once()['state'] == 'HOLD_IDENTITY_DRIFT'

    reads = [_snapshot(), _snapshot(), _snapshot(exists=False)]
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'describe_session_identity',
        lambda *_args, **_kwargs: dict(reads.pop(0)),
    )
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'delete_session',
        lambda *_args, **kwargs: calls.append(kwargs) or {
            'deleted': True,
            'key': lifecycle.RECHARGE_SESSION_KEY,
            'archived': ['/archives/task-1.jsonl.zst'],
        },
    )

    result = lifecycle.sweep_once()

    assert result == {'state': 'CLEANED', 'deleted': True}
    assert len(calls) == 1
    assert calls[0]['expected_session_id'] == 'session-1'
    assert calls[0]['expected_lifecycle_revision'] == 'revision-1'


def test_foreign_run_cannot_recover_identity_hold(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    dispatch = _bound(monkeypatch)
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda _paths, _status: True)
    report = _report(tmp_path / 'terminal.json', dispatch, 'purchase_completed')
    lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': 'purchase_completed', 'terminal': True})
    foreign = _snapshot(run_id='foreign-run')
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: dict(foreign))
    calls: list[object] = []
    monkeypatch.setattr(lifecycle.openclaw_cli, 'delete_session', lambda *_args, **_kwargs: calls.append(True))

    assert lifecycle.sweep_once()['state'] == 'HOLD_IDENTITY_DRIFT'
    assert lifecycle.sweep_once()['state'] == 'HOLD_IDENTITY_DRIFT'
    assert not calls


def test_matching_identity_after_prior_delete_attempt_never_retries_delete(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    dispatch = _bound(monkeypatch)
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda _paths, _status: True)
    report = _report(tmp_path / 'terminal.json', dispatch, 'purchase_completed')
    lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': 'purchase_completed', 'terminal': True})
    record = lifecycle.state()
    record.update(
        state='HOLD_IDENTITY_DRIFT',
        identity_hold_from_state='DELETE_IN_FLIGHT',
        delete_attempts=1,
    )
    lifecycle._write(record)
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'describe_session_identity',
        lambda *_args, **_kwargs: _snapshot(),
    )
    calls: list[object] = []
    monkeypatch.setattr(lifecycle.openclaw_cli, 'delete_session', lambda *_args, **_kwargs: calls.append(True))

    result = lifecycle.sweep_once()

    assert result == {'state': 'HOLD_DELETE_OUTCOME_UNKNOWN', 'deleted': False}
    assert not calls


def test_operator_completed_order_with_verified_logout_releases_bound_lane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatch = _bound(monkeypatch)
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda _order_id: {'status': 'completed'})
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda _paths, status: status == 'order_completed_by_operator')
    calls: list[dict[str, object]] = []
    reads = [_snapshot(), _snapshot(exists=False)]
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: dict(reads.pop(0)))
    monkeypatch.setattr(
        lifecycle.openclaw_cli, 'delete_session',
        lambda *_args, **kwargs: calls.append(kwargs) or {
            'deleted': True, 'key': lifecycle.RECHARGE_SESSION_KEY,
            'archived': ['/archives/task-1.jsonl.zst'],
        },
    )

    swept = lifecycle.sweep_once()

    assert swept['state'] == 'CLEANED'
    assert len(calls) == 1
    history = json.loads((lifecycle.RUNS_DIR / 'task-1.json').read_text(encoding='utf-8'))
    assert history['terminal_evidence']['source'] == 'order_state'
    assert history['terminal_evidence']['status'] == 'order_completed_by_operator'


def test_nonterminal_order_never_releases_done_gateway_session(monkeypatch: pytest.MonkeyPatch) -> None:
    _bound(monkeypatch)
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda _order_id: {'status': 'processing'})
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda *_args: True)
    calls: list[object] = []
    monkeypatch.setattr(lifecycle.openclaw_cli, 'delete_session', lambda *_args, **_kwargs: calls.append(True))

    assert lifecycle.sweep_once()['state'] == 'RUNNING'
    assert calls == []


def test_operator_completed_order_without_verified_logout_is_held(monkeypatch: pytest.MonkeyPatch) -> None:
    _bound(monkeypatch)
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda _order_id: {'status': 'completed'})
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda *_args: False)
    calls: list[object] = []
    monkeypatch.setattr(lifecycle.openclaw_cli, 'delete_session', lambda *_args, **_kwargs: calls.append(True))

    assert lifecycle.sweep_once()['state'] == 'HOLD_TERMINAL_EVIDENCE'
    assert lifecycle.state()['last_error'] == 'terminal_order_without_verified_logout:completed'
    assert calls == []


def test_qq_master_complete_command_records_logout_evidence_and_releases_lane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatch = _bound(monkeypatch)
    monkeypatch.setattr(
        arsenal_orders,
        'get_order',
        lambda order_id: {'order_id': order_id, 'status': 'completed', 'order_type': 'wotb_recharge'},
    )
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda *_args: False)
    calls: list[dict[str, object]] = []
    reads = [_snapshot(), _snapshot(exists=False)]
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'describe_session_identity',
        lambda *_args, **_kwargs: dict(reads.pop(0)),
    )
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'delete_session',
        lambda *_args, **kwargs: calls.append(kwargs) or {
            'deleted': True,
            'key': lifecycle.RECHARGE_SESSION_KEY,
            'archived': ['/archives/task-1.jsonl.zst'],
        },
    )

    result = lifecycle.record_operator_logout_evidence(dispatch['source_order_id'], 'master-1')

    assert result['ok'] is True and result['recorded'] is True
    assert result['state'] == 'CLEANED'
    assert len(calls) == 1
    history = json.loads((lifecycle.RUNS_DIR / 'task-1.json').read_text(encoding='utf-8'))
    assert history['terminal_evidence']['source'] == 'qq_master_complete_order_command'
    assert history['terminal_evidence']['logout_evidence']['verified'] is True
    assert history['operator_logout_evidence']['order_id'] == dispatch['source_order_id']


def test_qq_master_complete_command_releases_unsubmitted_reserved_lane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatch = _dispatch()
    idle = _snapshot(run_id='', endedAt=None, status='idle')
    reads = [_snapshot(exists=False), idle]
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'describe_session_identity',
        lambda *_args, **_kwargs: dict(reads.pop(0) if reads else idle),
    )
    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['acquired'] is True
    monkeypatch.setattr(
        arsenal_orders,
        'get_order',
        lambda order_id: {'order_id': order_id, 'status': 'completed', 'order_type': 'wotb_recharge'},
    )
    delete_reads = [idle, _snapshot(exists=False)]
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'describe_session_identity',
        lambda *_args, **_kwargs: dict(delete_reads.pop(0)),
    )
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'delete_session',
        lambda *_args, **_kwargs: {
            'deleted': True,
            'key': lifecycle.RECHARGE_SESSION_KEY,
            'archived': ['/archives/task-1.jsonl.zst'],
        },
    )

    result = lifecycle.record_operator_logout_evidence(dispatch['source_order_id'], 'master-1')

    assert result['ok'] is True and result['recorded'] is True
    assert result['state'] == 'CLEANED'
    assert lifecycle.state()['state'] == 'CLEANED'


def test_cancelled_order_releases_unsubmitted_reserved_lane_without_logout_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatch = _dispatch()
    idle = _snapshot(run_id='', endedAt=None, status='idle')
    reads = [_snapshot(exists=False), idle]
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'describe_session_identity',
        lambda *_args, **_kwargs: dict(reads.pop(0) if reads else idle),
    )
    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['acquired'] is True
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda _order_id: {'status': 'cancelled'})
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda *_args: False)
    delete_reads = [idle, _snapshot(exists=False)]
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'describe_session_identity',
        lambda *_args, **_kwargs: dict(delete_reads.pop(0)),
    )
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'delete_session',
        lambda *_args, **_kwargs: {
            'deleted': True,
            'key': lifecycle.RECHARGE_SESSION_KEY,
            'archived': ['/archives/task-1.jsonl.zst'],
        },
    )

    result = lifecycle.sweep_once()

    assert result['state'] == 'CLEANED'
    assert lifecycle.state()['state'] == 'CLEANED'


def test_empty_unsubmitted_session_accepts_verified_absence_without_archive_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatch = _dispatch()
    idle = _snapshot(run_id='', endedAt=None, status='idle')
    reads = [_snapshot(exists=False), idle]
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'describe_session_identity',
        lambda *_args, **_kwargs: dict(reads.pop(0) if reads else idle),
    )
    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['acquired'] is True
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda _order_id: {'status': 'cancelled'})
    delete_reads = [idle, _snapshot(exists=False)]
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'describe_session_identity',
        lambda *_args, **_kwargs: dict(delete_reads.pop(0)),
    )
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'delete_session',
        lambda *_args, **_kwargs: {
            'deleted': True,
            'key': lifecycle.RECHARGE_SESSION_KEY,
            'archived': [],
        },
    )

    result = lifecycle.sweep_once()

    assert result['state'] == 'CLEANED'
    assert lifecycle.state()['archive_receipt'] == {
        'archived': [],
        'empty_unsubmitted_session': True,
    }


def test_reconciles_prior_empty_unsubmitted_delete_after_verified_absence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatch = _dispatch()
    idle = _snapshot(run_id='', endedAt=None, status='idle')
    reads = [_snapshot(exists=False), idle]
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'describe_session_identity',
        lambda *_args, **_kwargs: dict(reads.pop(0) if reads else idle),
    )
    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['acquired'] is True
    record = lifecycle.state()
    record.update(
        state='HOLD_DELETE_OUTCOME_UNKNOWN',
        last_error='delete_ack_without_absent_archive_receipt',
        delete_response={
            'deleted': True,
            'key': lifecycle.RECHARGE_SESSION_KEY,
            'archived': [],
        },
    )
    lifecycle._write(record)
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'describe_session_identity',
        lambda *_args, **_kwargs: _snapshot(exists=False),
    )

    result = lifecycle.sweep_once()

    assert result == {'state': 'CLEANED', 'deleted': True, 'reconciled': True}
    assert lifecycle.state()['cleanup']['confirmed_by'] == 'sessions.delete_absent_empty_unsubmitted_session'


def test_unsubmitted_reserved_lane_rejects_gateway_run_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatch = _dispatch()
    idle = _snapshot(run_id='', endedAt=None, status='idle')
    reads = [_snapshot(exists=False), idle]
    monkeypatch.setattr(
        lifecycle.openclaw_cli,
        'describe_session_identity',
        lambda *_args, **_kwargs: dict(reads.pop(0) if reads else idle),
    )
    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['acquired'] is True
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda _order_id: {'status': 'cancelled'})
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: _snapshot(run_id='foreign-run'))
    calls: list[object] = []
    monkeypatch.setattr(lifecycle.openclaw_cli, 'delete_session', lambda *_args, **_kwargs: calls.append(True))

    result = lifecycle.sweep_once()

    assert result['state'] == 'HOLD_IDENTITY_DRIFT'
    assert calls == []


def test_qq_master_complete_command_cannot_release_another_order_lane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bound(monkeypatch)
    monkeypatch.setattr(
        arsenal_orders,
        'get_order',
        lambda order_id: {'order_id': order_id, 'status': 'completed', 'order_type': 'wotb_recharge'},
    )
    calls: list[object] = []
    monkeypatch.setattr(lifecycle.openclaw_cli, 'delete_session', lambda *_args, **_kwargs: calls.append(True))

    result = lifecycle.record_operator_logout_evidence('other-order', 'master-1')

    assert result == {'ok': True, 'recorded': False, 'reason': 'different_recharge_session_order'}
    assert lifecycle.state()['state'] == 'RUNNING'
    assert calls == []


def test_second_order_cannot_claim_fixed_lane_and_legacy_session_is_not_discovered(monkeypatch: pytest.MonkeyPatch) -> None:
    first = _dispatch('task-1', 'order-1')
    reads = [_snapshot(exists=False), _snapshot()]
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: dict(reads.pop(0)))
    assert lifecycle.acquire_submission(first, operator_user_id='operator')['acquired'] is True
    denied = lifecycle.acquire_submission(_dispatch('task-2', 'order-2'), operator_user_id='operator')
    assert denied['acquired'] is False and denied['reason'] == 'fixed_recharge_session_lane_busy'
    assert lifecycle.sweep_once()['state'] == 'RESERVED'  # no describe/delete for an unbound historical lane.


def test_reset_must_create_a_revision_and_ambiguous_reset_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[object] = []
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: _snapshot(exists=False))

    def ambiguous_reset(*_args, **_kwargs):
        calls.append(True)
        raise RuntimeError('gateway_sessions_reset_ambiguous_commit:gateway_ack_timeout')

    monkeypatch.setattr(lifecycle.openclaw_cli, 'reset_session', ambiguous_reset)
    first = lifecycle.acquire_submission(_dispatch(), operator_user_id='operator')
    assert first['acquired'] is False and first['reason'] == 'fixed_recharge_session_reset_unconfirmed'
    assert lifecycle.state()['state'] == 'HOLD_RESET_UNCONFIRMED'
    assert lifecycle.acquire_submission(_dispatch(), operator_user_id='operator')['acquired'] is False
    assert calls == [True]


def test_concurrent_same_task_reservation_never_issues_a_second_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    dispatch = _dispatch()
    reads = [_snapshot(exists=False), _snapshot()]
    monkeypatch.setattr(
        lifecycle.openclaw_cli, 'describe_session_identity',
        lambda *_args, **_kwargs: dict(reads.pop(0)),
    )
    reset_entered = threading.Event()
    release_reset = threading.Event()
    reset_calls: list[object] = []

    def reset(*_args, **_kwargs):
        reset_calls.append(True)
        reset_entered.set()
        assert release_reset.wait(2.0)
        return {'ok': True, 'key': lifecycle.RECHARGE_SESSION_KEY}

    monkeypatch.setattr(lifecycle.openclaw_cli, 'reset_session', reset)
    first: list[dict[str, object]] = []
    thread = threading.Thread(target=lambda: first.append(lifecycle.acquire_submission(dispatch, operator_user_id='operator')))
    thread.start()
    assert reset_entered.wait(1.0)
    concurrent = lifecycle.acquire_submission(dispatch, operator_user_id='operator')
    assert concurrent['acquired'] is False and concurrent['reason'] == 'fixed_recharge_session_lane_busy'
    release_reset.set()
    thread.join(timeout=2.0)
    assert first and first[0]['acquired'] is True
    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['idempotent'] is True
    assert reset_calls == [True]


def test_concurrent_dispatcher_calls_submit_exactly_once(monkeypatch: pytest.MonkeyPatch) -> None:
    dispatch = _dispatch()
    reads = [_snapshot(exists=False), _snapshot(), _snapshot()]
    reads_lock = threading.Lock()

    def describe(*_args, **_kwargs):
        with reads_lock:
            return dict(reads.pop(0))

    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', describe)
    submit_entered = threading.Event()
    release_submit = threading.Event()
    submit_calls: list[object] = []

    def submit(*_args, **_kwargs):
        submit_calls.append(True)
        submit_entered.set()
        assert release_submit.wait(2.0)
        return {'submitted': True, 'run_id': 'run-1', 'reason': 'submitted_to_qqma_session'}

    monkeypatch.setattr(recharge_dispatcher, '_submit_to_recharge_session', submit)
    first: list[dict[str, object]] = []
    thread = threading.Thread(target=lambda: first.append(recharge_dispatcher.submit_recharge_dispatch(dispatch, operator_user_id='operator')))
    thread.start()
    assert submit_entered.wait(1.0)
    swept = lifecycle.sweep_once()
    assert swept['busy'] is True
    assert lifecycle.state()['state'] == 'SUBMIT_IN_FLIGHT'
    second = recharge_dispatcher.submit_recharge_dispatch(dispatch, operator_user_id='operator')
    assert second['submitted'] is False
    assert second['reason'] == 'fixed_recharge_session_lane_busy'
    release_submit.set()
    thread.join(timeout=2.0)
    assert first and first[0]['submitted'] is True
    assert submit_calls == [True]


def test_unknown_delete_reconciles_same_identity_without_duplicate_delete(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dispatch = _bound(monkeypatch)
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda _paths, _status: True)
    report = _report(tmp_path / 'terminal.json', dispatch, 'purchase_completed')
    lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': 'purchase_completed', 'terminal': True})
    attempts: list[object] = []

    def unknown(*_args, **_kwargs):
        attempts.append(True)
        raise RuntimeError('gateway_sessions_delete_outcome_unknown:gateway_ack_timeout')

    monkeypatch.setattr(lifecycle.openclaw_cli, 'delete_session', unknown)
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: _snapshot())
    assert lifecycle.sweep_once()['state'] == 'DELETE_IN_FLIGHT'
    assert lifecycle.sweep_once()['state'] == 'HOLD_DELETE_OUTCOME_UNKNOWN'
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: _snapshot(exists=False))
    assert lifecycle.sweep_once()['state'] == 'HOLD_DELETE_OUTCOME_UNKNOWN'
    assert len(attempts) == 1


def test_submission_uncertainty_and_unsafe_terminal_hold_without_delete(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dispatch = _dispatch()
    reads = [_snapshot(exists=False), _snapshot()]
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: dict(reads.pop(0)))
    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['acquired'] is True
    with lifecycle.submission_execution(dispatch) as claim:
        assert claim['ok'] is True
        assert lifecycle.bind_submission(dispatch, {'submitted': True, 'run_id': ''}, execution_owned=True)['reason'] == 'submitted_without_run_id'
    assert lifecycle.sweep_once()['state'] == 'HOLD_SUBMISSION_UNCONFIRMED'
    report = _report(tmp_path / 'terminal.json', dispatch, 'payment_unknown')
    # A submission with no run id never becomes a bound terminal owner.
    assert lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': 'payment_unknown', 'terminal': True})['reason'] == 'no_bound_recharge_session_lease'


def test_terminal_without_verified_logout_holds_artifacts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dispatch = _bound(monkeypatch)
    report = _report(tmp_path / 'terminal.json', dispatch, 'purchase_completed')
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda _paths, _status: False)
    result = lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': 'purchase_completed', 'terminal': True})
    assert result['ok'] is False
    assert lifecycle.state()['state'] == 'HOLD_TERMINAL_EVIDENCE'
    assert report.exists()


def test_safe_terminal_evidence_can_recover_hold_after_verified_logout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dispatch = _bound(monkeypatch)
    report = _report(tmp_path / 'terminal.json', dispatch, 'aborted_by_qqma')
    verified = False
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda _paths, _status: verified)

    held = lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': 'aborted_by_qqma', 'terminal': True})
    assert held['ok'] is False
    assert lifecycle.state()['state'] == 'HOLD_TERMINAL_EVIDENCE'

    verified = True
    recovered = lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': 'aborted_by_qqma', 'terminal': True})
    assert recovered['ok'] is True
    assert lifecycle.state()['state'] == 'COMPLETE'
    assert lifecycle.state()['cleanup']['confirmed_by'] == 'business_terminal_air_mcp_session_retained'


def test_terminal_before_submission_binding_cannot_arm_cleanup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dispatch = _dispatch()
    reads = [_snapshot(exists=False), _snapshot()]
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: dict(reads.pop(0)))
    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['acquired'] is True
    report = _report(tmp_path / 'terminal.json', dispatch, 'purchase_completed')
    result = lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': 'purchase_completed', 'terminal': True})
    assert result['ok'] is False and result['reason'] == 'no_bound_recharge_session_lease'
    assert lifecycle.state()['state'] == 'RESERVED'


def test_restart_after_submit_claim_holds_without_replay(monkeypatch: pytest.MonkeyPatch) -> None:
    dispatch = _dispatch()
    reads = [_snapshot(exists=False), _snapshot()]
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: dict(reads.pop(0)))
    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['acquired'] is True
    with lifecycle.submission_execution(dispatch) as claim:
        assert claim['ok'] is True
    assert lifecycle.sweep_once()['state'] == 'HOLD_SUBMISSION_UNCONFIRMED'


def test_bound_payment_unknown_cannot_enable_delete(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dispatch = _bound(monkeypatch)
    report = _report(tmp_path / 'terminal.json', dispatch, 'payment_unknown')
    result = lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': 'payment_unknown', 'terminal': True})
    assert result['ok'] is False and result['reason'] == 'terminal_evidence_not_safe'
    assert lifecycle.state()['state'] == 'HOLD_TERMINAL_EVIDENCE'


def test_real_logout_and_payment_markers_are_required(tmp_path: Path) -> None:
    paths = {'event': tmp_path / 'task_runner_event.json'}
    (tmp_path / 'task_logout_marker.json').write_text(json.dumps({
        'action': 'logout_account', 'verified_logout': True,
    }), encoding='utf-8')
    (tmp_path / 'task_payment_authorization_marker.json').write_text(json.dumps({
        'status': 'store_page_action_executed', 'action': 'coordinate_click',
        'authorization_channel': 'qqma_visual_authorization_click', 'executed': True,
        'postcondition_verified': True,
    }), encoding='utf-8')
    assert lifecycle._verified_logout_and_payment(paths, 'purchase_completed') is True
    (tmp_path / 'task_logout_marker.json').write_text(json.dumps({
        'action': 'logout_account', 'verified_logout': False,
    }), encoding='utf-8')
    assert lifecycle._verified_logout_and_payment(paths, 'purchase_completed') is False


def test_queue_acquires_fixed_lane_before_starting_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    dispatch = {
        'task_id': 'task-1', 'source_order_id': 'order-1',
        'recharge_flow_mode': recharge_queue.QQMA_INTERVENTION_RECHARGE_FLOW,
    }
    monkeypatch.setattr(recharge_queue.qqma_recharge_session_lifecycle, 'lane_available', lambda: True)
    monkeypatch.setattr(recharge_queue.arsenal_orders, 'claim_qqma_recharge_order', lambda *_args, **_kwargs: {'claimed': True})
    monkeypatch.setattr(recharge_queue.arsenal_orders, 'create_qqma_recharge_dispatch', lambda *_args, **_kwargs: dict(dispatch))
    monkeypatch.setattr(
        recharge_queue.qqma_recharge_session_lifecycle, 'acquire_submission',
        lambda *_args, **_kwargs: {'acquired': False, 'reason': 'fixed_recharge_session_existing_unowned'},
    )
    monkeypatch.setattr(recharge_queue, '_dispatch_runner', lambda *_args, **_kwargs: pytest.fail('runner must not start without lease'))
    result = recharge_queue.dispatch_order('order-1', 'operator', flow_mode=recharge_queue.QQMA_INTERVENTION_RECHARGE_FLOW)
    assert result['started'] is False and result['queued'] is True
    assert result['reason'] == 'fixed_recharge_session_existing_unowned'


def test_restart_sweep_only_reconciles_existing_record_never_submits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dispatch = _bound(monkeypatch)
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda _paths, _status: True)
    report = _report(tmp_path / 'terminal.json', dispatch, 'purchase_completed')
    lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': 'purchase_completed', 'terminal': True})
    calls: list[object] = []
    reads = [_snapshot(), _snapshot(exists=False)]
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: dict(reads.pop(0)))
    monkeypatch.setattr(
        lifecycle.openclaw_cli, 'delete_session',
        lambda *_args, **_kwargs: calls.append(True) or {
            'deleted': True, 'key': lifecycle.RECHARGE_SESSION_KEY,
            'archived': ['/archives/task-1.jsonl.zst'],
        },
    )
    lifecycle.start_coordinator()
    deadline = time.monotonic() + 2.0
    while not calls and time.monotonic() < deadline:
        time.sleep(0.01)
    lifecycle.stop_coordinator()
    assert calls == [True]
    assert lifecycle.state()['state'] == 'CLEANED'


def test_start_and_health_do_not_wait_for_blocking_describe(monkeypatch: pytest.MonkeyPatch) -> None:
    dispatch = _bound(monkeypatch)
    with lifecycle._lock():
        record = lifecycle._read()
        record.update(state='SUBMITTED_UNVERIFIED', submission_run_id='run-1')
        lifecycle._write(record)
    entered = threading.Event()
    release = threading.Event()

    def blocking_describe(*_args, **_kwargs):
        entered.set()
        assert release.wait(2.0)
        return _snapshot()

    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', blocking_describe)
    started = time.monotonic()
    lifecycle.start_coordinator()
    assert time.monotonic() - started < 0.25
    assert entered.wait(1.0)
    health_started = time.monotonic()
    assert lifecycle.coordinator_status()['alive'] is True
    assert time.monotonic() - health_started < 0.25
    release.set()
    lifecycle.stop_coordinator()


def test_restart_reconciliation_rejects_replaced_reset_incarnation(monkeypatch: pytest.MonkeyPatch) -> None:
    _bound(monkeypatch)
    with lifecycle._lock():
        record = lifecycle._read()
        record.update(state='SUBMITTED_UNVERIFIED')
        lifecycle._write(record)
    monkeypatch.setattr(
        lifecycle.openclaw_cli, 'describe_session_identity',
        lambda *_args, **_kwargs: _snapshot(lifecycleRevision='replacement-revision'),
    )
    assert lifecycle.sweep_once()['state'] == 'HOLD_SUBMISSION_UNCONFIRMED'
    assert lifecycle.state()['observed_identity']['lifecycleRevision'] == 'replacement-revision'


def test_binding_accepts_official_active_writer_with_empty_last_run(monkeypatch: pytest.MonkeyPatch) -> None:
    dispatch = _dispatch()
    created = _snapshot()
    running = _snapshot(active=True, run_id='', activeWriterRunId='run-1')
    reads = [_snapshot(exists=False), created, running]
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: dict(reads.pop(0)))
    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['acquired'] is True
    with lifecycle.submission_execution(dispatch) as claim:
        assert claim['ok'] is True
        bound = lifecycle.bind_submission(dispatch, {'submitted': True, 'run_id': 'run-1'}, execution_owned=True)
    assert bound['ok'] is True
    assert lifecycle.state()['state'] == 'RUNNING'
    assert lifecycle.state()['session_identity']['lastRunId'] == ''


def test_binding_rejects_foreign_active_writer_even_if_last_run_matches(monkeypatch: pytest.MonkeyPatch) -> None:
    dispatch = _dispatch()
    foreign = _snapshot(active=True, run_id='run-1', activeWriterRunId='foreign-run')
    reads = [_snapshot(exists=False), _snapshot(), foreign]
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: dict(reads.pop(0)))
    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['acquired'] is True
    with lifecycle.submission_execution(dispatch) as claim:
        assert claim['ok'] is True
        rejected = lifecycle.bind_submission(dispatch, {'submitted': True, 'run_id': 'run-1'}, execution_owned=True)
    assert rejected['ok'] is False and rejected['reason'] == 'submitted_run_identity_mismatch'
    assert lifecycle.state()['state'] == 'HOLD_SUBMISSION_UNCONFIRMED'


def test_unverified_binding_reconciles_official_active_writer(monkeypatch: pytest.MonkeyPatch) -> None:
    dispatch = _dispatch()
    running = _snapshot(active=True, run_id='', activeWriterRunId='run-1')
    reads: list[object] = [_snapshot(exists=False), _snapshot(), RuntimeError('describe unavailable'), running]

    def describe(*_args, **_kwargs):
        value = reads.pop(0)
        if isinstance(value, Exception):
            raise value
        return dict(value)

    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', describe)
    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['acquired'] is True
    with lifecycle.submission_execution(dispatch) as claim:
        assert claim['ok'] is True
        pending = lifecycle.bind_submission(dispatch, {'submitted': True, 'run_id': 'run-1'}, execution_owned=True)
    assert pending['ok'] is True and pending['pending_reconciliation'] is True
    assert lifecycle.sweep_once()['state'] == 'RUNNING'


def test_same_incarnation_idle_metadata_stays_pending_then_binds_active_writer(monkeypatch: pytest.MonkeyPatch) -> None:
    dispatch = _dispatch()
    idle = _snapshot(run_id='', active=False, activeWriterRunId='')
    active = _snapshot(active=True, run_id='', activeWriterRunId='run-1')
    reads = [_snapshot(exists=False), _snapshot(), idle, active]
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: dict(reads.pop(0)))
    assert lifecycle.acquire_submission(dispatch, operator_user_id='operator')['acquired'] is True
    with lifecycle.submission_execution(dispatch) as claim:
        assert claim['ok'] is True
        pending = lifecycle.bind_submission(dispatch, {'submitted': True, 'run_id': 'run-1'}, execution_owned=True)
    assert pending['ok'] is True and pending['reason'] == 'submitted_run_metadata_pending'
    assert lifecycle.state()['state'] == 'SUBMITTED_UNVERIFIED'
    assert lifecycle.sweep_once()['state'] == 'RUNNING'


def test_history_write_failure_does_not_release_active_lane(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    dispatch = _bound(monkeypatch)
    monkeypatch.setattr(lifecycle, '_verified_logout_and_payment', lambda _paths, _status: True)
    report = _report(tmp_path / 'terminal.json', dispatch, 'purchase_completed')
    assert lifecycle.mark_terminal(dispatch, {'intervention_report': report}, {'status': 'purchase_completed', 'terminal': True})['ok'] is True
    reads = [_snapshot(), _snapshot(exists=False)]
    monkeypatch.setattr(lifecycle.openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: dict(reads.pop(0)))
    monkeypatch.setattr(
        lifecycle.openclaw_cli, 'delete_session',
        lambda *_args, **_kwargs: {'deleted': True, 'key': lifecycle.RECHARGE_SESSION_KEY, 'archived': ['/archives/task-1.jsonl.zst']},
    )
    original_replace = lifecycle.os.replace

    def fail_history_replace(source, destination):
        if Path(destination).parent == lifecycle.RUNS_DIR:
            raise OSError('history write failed')
        return original_replace(source, destination)

    monkeypatch.setattr(lifecycle.os, 'replace', fail_history_replace)
    with pytest.raises(OSError, match='history write failed'):
        lifecycle.sweep_once()
    assert lifecycle.lane_available() is False
    assert lifecycle.state()['state'] == 'DELETE_IN_FLIGHT'
