from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from plugins.arsenal import arsenal_session_lifecycle as lifecycle


def _snapshot(
        *, run_id: str = 'run-1', session_key: str | None = None,
        session_id: str = 'session-1', revision: str = 'revision-1', updated_at: int = 123) -> dict:
    return {
        'exists': True,
        'key': session_key or lifecycle.session_key_for_run(run_id),
        'agentId': lifecycle.AGENT_ID,
        'sessionId': session_id,
        'lifecycleRevision': revision,
        'updatedAt': updated_at,
        'status': 'idle',
        'hasActiveRun': False,
        'activeRunIds': [],
        'activeWriterRunId': '',
        'snapshotAt': updated_at + 1,
    }


def _session_key(run_id: str = 'run-1') -> str:
    record = lifecycle.load_record(run_id)
    return str(record.get('session_key') or lifecycle.session_key_for_run(run_id))


def _bind_legacy_identity(run_id: str, snapshot: dict) -> dict:
    """Exercise Gateway cleanup for records admitted before the AIR MCP cutover."""
    record = lifecycle.load_record(run_id)
    record['session_backend'] = 'gateway'
    lifecycle._write_json(lifecycle._record_path(run_id), record)
    return lifecycle.bind_session_identity(run_id, snapshot)


def _gateway_done_snapshot(**changes: object) -> dict:
    return {
        **_snapshot(),
        'status': 'done',
        'activeWriterRunId': 'turn-1',
        'lastRunId': 'turn-1',
        'endedAt': 456,
        'abortedLastRun': False,
        **changes,
    }


def _gateway_failed_snapshot(**changes: object) -> dict:
    return {
        **_gateway_done_snapshot(),
        'status': 'failed',
        **changes,
    }


@pytest.fixture(autouse=True)
def isolated_recharge_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep catalog lifecycle tests independent from the production recharge lane."""
    monkeypatch.setattr(lifecycle.qqma_recharge_session_lifecycle, 'lane_available', lambda: True)


def test_failed_session_is_quiescent_only_for_explicit_failed_cleanup() -> None:
    record = {'openclaw_run_id': 'turn-1'}
    failed = _gateway_done_snapshot(status='failed')
    assert lifecycle._session_quiescence_blocker(record, failed) == 'session_not_quiescent'
    assert lifecycle._session_quiescence_blocker(record, failed, allow_failed=True) == ''


def test_abort_before_submission_can_release_business_failed_lease(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    active = tmp_path / 'active.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': active,
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    monkeypatch.setattr(lifecycle.qqma_desktop_lane, 'LOCK_PATH', state / 'desktop_lane.lock')
    monkeypatch.setattr(lifecycle.qqma_recharge_session_lifecycle, 'lane_available', lambda: True)
    record = lifecycle.acquire_run('run-1')
    lifecycle.hold_run('run-1', reason='operator abort before submission', state='BUSINESS_FAILED')
    status_path = Path(record['artifact_root']) / 'runner_status.json'
    status_path.parent.mkdir(parents=True, exist_ok=True)
    status_path.write_text(json.dumps({
        'run_id': 'run-1',
        'terminal': True,
        'status': 'aborted_by_qqma',
        'reason': 'operator abort before submission',
    }), encoding='utf-8')

    released = lifecycle.release_unsubmitted('run-1', reason='operator abort before submission')

    assert released['state'] == 'BUSINESS_FAILED'
    assert released['lease']['released_at']
    assert lifecycle.load_lease()['released_at'] == released['lease']['released_at']
    assert json.loads(status_path.read_text(encoding='utf-8'))['status'] == 'aborted_by_qqma'


def test_native_catalog_submission_needs_no_air_or_dsh_session_identity(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    monkeypatch.setattr(lifecycle.qqma_desktop_lane, 'LOCK_PATH', state / 'desktop_lane.lock')

    acquired = lifecycle.acquire_run('run-native')
    submitted = lifecycle.mark_native_owner_started('run-native', 'run-native')

    assert acquired['session_backend'] == 'air_mcp'
    assert submitted['session_backend'] == 'windows_native_owner'
    assert not acquired['expected_session_id']
    assert not acquired['expected_lifecycle_revision']
    assert submitted['state'] == 'TURN_RUNNING'
    assert submitted['openclaw_run_id'] == 'run-native'


def test_terminal_dsh_submission_without_native_task_releases_exact_lease(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.native_owner import enqueue
    from alyx_interaction_runtime.native_owner.store import NativeTaskStore

    state = tmp_path / 'lifecycle'
    active = tmp_path / 'active.json'
    native_db = tmp_path / 'native.sqlite3'
    NativeTaskStore.open(str(native_db)).db.close()
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': active,
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    monkeypatch.setattr(lifecycle.qqma_desktop_lane, 'LOCK_PATH', state / 'desktop_lane.lock')
    monkeypatch.setattr(enqueue, 'native_owner_db_path', lambda: native_db)
    artifacts = tmp_path / 'artifacts' / 'run-native'
    lifecycle.acquire_run('run-native', artifact_root=artifacts, operator_user_id='master')
    lifecycle._write_json(active, {'run_id': 'run-native', 'lifecycle_epoch': 1})
    lifecycle.mark_native_submission_pending('run-native', 'arsenal-session-1')
    receipt = {
        'accepted': False,
        'terminal': True,
        'task_id': 'run-native',
        'session_id': 'arsenal-session-1',
        'terminal_state': 'NONE',
        'failure': 'direct_arsenal_non_success_terminal:none',
        'output': 'model ended after a local tool admission failure',
    }

    released = lifecycle.release_terminal_native_submission_without_task(
        'run-native', operator_user_id='master', dsh_receipt=receipt,
    )

    assert released['state'] == 'BUSINESS_FAILED'
    assert released['lease']['released_at']
    assert released['turn']['submission_state'] == 'terminal_without_native_task'
    cleanup = released['native_no_task_cleanup']['receipt']
    assert cleanup['native_task_absent'] is True
    assert cleanup['session_retained_for_audit'] is True
    assert not active.exists()
    status = json.loads((artifacts / 'runner_status.json').read_text(encoding='utf-8'))
    assert status['status'] == 'dsh_turn_completed_without_native_task'
    assert lifecycle.acquire_run('run-next')['lifecycle_epoch'] == 2


@pytest.mark.parametrize('terminal_state,failure', [('NONE', 'direct_arsenal_non_success_terminal:none'), ('HELD_AMBIGUOUS', 'direct_arsenal_non_success_terminal:HELD_AMBIGUOUS')])
def test_terminal_dsh_submission_cancels_exact_pristine_queued_task_then_releases(tmp_path, monkeypatch, terminal_state, failure) -> None:
    from alyx_interaction_runtime.native_owner import enqueue
    from alyx_interaction_runtime.native_owner.contracts import NativeTaskSpec
    from alyx_interaction_runtime.native_owner.store import NativeTaskStore

    state = tmp_path / 'lifecycle'
    active = tmp_path / 'active.json'
    native_db = tmp_path / 'native.sqlite3'
    store = NativeTaskStore.open(str(native_db))
    payload = {
        'task_id': 'run-native', 'run_id': 'run-native',
        'task_type': 'arsenal_catalog_update_dispatch',
        'idempotency_key': 'arsenal-direct:run-native',
    }
    store.enqueue(NativeTaskSpec(
        task_id='run-native', task_type='arsenal_catalog_update_dispatch',
        business_id='run-native', dispatch_id='arsenal-direct:run-native', payload=payload,
    ))
    store.db.close()
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': active,
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    monkeypatch.setattr(lifecycle.qqma_desktop_lane, 'LOCK_PATH', state / 'desktop_lane.lock')
    monkeypatch.setattr(enqueue, 'native_owner_db_path', lambda: native_db)
    artifacts = tmp_path / 'artifacts' / 'run-native'
    lifecycle.acquire_run('run-native', artifact_root=artifacts, operator_user_id='master')
    lifecycle._write_json(active, {'run_id': 'run-native', 'lifecycle_epoch': 1})
    lifecycle.mark_native_submission_pending('run-native', 'arsenal-session-1')
    receipt = {
        'accepted': False, 'terminal': True, 'task_id': 'run-native',
        'session_id': 'arsenal-session-1', 'terminal_state': terminal_state,
        'failure': failure,
        'output': 'model ended after native open could not claim the occupied lane',
    }

    released = lifecycle.release_terminal_native_submission(
        'run-native', operator_user_id='master', dsh_receipt=receipt,
    )

    assert released['state'] == 'BUSINESS_FAILED'
    assert released['lease']['released_at']
    assert released['turn']['submission_state'] == 'terminal_with_pristine_queued_task_cancelled'
    cleanup = released['native_no_task_cleanup']['receipt']
    assert cleanup['native_task_absent'] is False
    assert cleanup['native_task_cancelled_before_claim'] is True
    assert cleanup['native_terminal_receipt']['claim_epoch'] == 0
    reopened = NativeTaskStore.open_readonly(str(native_db))
    try:
        status = reopened.status('run-native')
        assert status['state'] == 'CANCELLED'
        assert status['claim_epoch'] == 0
        assert status['terminal_receipt']['terminal_state'] == 'CANCELLED'
        assert reopened.tool_invocations('run-native', 0) == []
    finally:
        reopened.db.close()
    runner_status = json.loads((artifacts / 'runner_status.json').read_text(encoding='utf-8'))
    assert runner_status['status'] == 'dsh_turn_completed_with_queued_native_task_cancelled'
    assert not active.exists()
    assert lifecycle.acquire_run('run-next')['lifecycle_epoch'] == 2


def test_terminal_dsh_submission_releases_exact_prestart_native_claim(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.native_owner import enqueue
    from alyx_interaction_runtime.native_owner.contracts import NativeTaskSpec
    from alyx_interaction_runtime.native_owner.store import NativeTaskStore

    state = tmp_path / 'lifecycle'
    active = tmp_path / 'active.json'
    native_db = tmp_path / 'native.sqlite3'
    store = NativeTaskStore.open(str(native_db))
    payload = {
        'task_id': 'run-native', 'run_id': 'run-native',
        'task_type': 'arsenal_catalog_update_dispatch',
        'idempotency_key': 'arsenal-direct:run-native',
    }
    store.enqueue(NativeTaskSpec(
        task_id='run-native', task_type='arsenal_catalog_update_dispatch',
        business_id='run-native', dispatch_id='arsenal-direct:run-native', payload=payload,
    ))
    claim = store.claim_task('run-native', 'native-bridge:opening', lease_ms=100_000)
    store.db.close()
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': active,
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    monkeypatch.setattr(lifecycle.qqma_desktop_lane, 'LOCK_PATH', state / 'desktop_lane.lock')
    monkeypatch.setattr(enqueue, 'native_owner_db_path', lambda: native_db)
    artifacts = tmp_path / 'artifacts' / 'run-native'
    lifecycle.acquire_run('run-native', artifact_root=artifacts, operator_user_id='master')
    lifecycle._write_json(active, {'run_id': 'run-native', 'lifecycle_epoch': 1})
    lifecycle.mark_native_submission_pending('run-native', 'arsenal-session-1')
    receipt = {
        'accepted': False, 'terminal': True, 'task_id': 'run-native',
        'session_id': 'arsenal-session-1', 'terminal_state': 'NONE',
        'failure': 'direct_arsenal_non_success_terminal:none',
        'output': 'initialize failed before a native bridge session or invocation existed',
    }

    released = lifecycle.release_terminal_native_submission(
        'run-native', operator_user_id='master', dsh_receipt=receipt,
    )

    assert released['state'] == 'BUSINESS_FAILED'
    assert released['lease']['released_at']
    assert released['turn']['submission_state'] == 'terminal_with_prestart_native_claim_released'
    cleanup = released['native_no_task_cleanup']['receipt']
    assert cleanup['native_task_absent'] is False
    assert cleanup['native_task_cancelled_before_claim'] is False
    assert cleanup['native_task_released_before_action'] is True
    assert cleanup['native_terminal_receipt']['claim_epoch'] == claim['claim_epoch']
    assert cleanup['native_operator_release']['claim_epoch'] == claim['claim_epoch']
    reopened = NativeTaskStore.open_readonly(str(native_db))
    try:
        status = reopened.status('run-native')
        assert status['state'] == 'HELD_AMBIGUOUS'
        assert status['claim_owner'] == ''
        assert status['lease_expires_at_ms'] is None
        assert reopened.tool_invocations('run-native', claim['claim_epoch']) == []
        assert reopened.get_operator_release('run-native', claim['claim_epoch']) is not None
    finally:
        reopened.db.close()
    runner_status = json.loads((artifacts / 'runner_status.json').read_text(encoding='utf-8'))
    assert runner_status['status'] == 'dsh_turn_completed_with_prestart_native_claim_released'
    assert not active.exists()
    assert lifecycle.acquire_run('run-next')['lifecycle_epoch'] == 2


def test_refused_native_submission_without_task_releases_exact_lease(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.native_owner import enqueue
    from alyx_interaction_runtime.native_owner.store import NativeTaskStore

    state = tmp_path / 'lifecycle'
    active = tmp_path / 'active.json'
    native_db = tmp_path / 'native.sqlite3'
    NativeTaskStore.open(str(native_db)).db.close()
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': active,
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    monkeypatch.setattr(lifecycle.qqma_desktop_lane, 'LOCK_PATH', state / 'desktop_lane.lock')
    monkeypatch.setattr(enqueue, 'native_owner_db_path', lambda: native_db)
    artifacts = tmp_path / 'artifacts' / 'run-native'
    lifecycle.acquire_run('run-native', artifact_root=artifacts, operator_user_id='master')
    lifecycle._write_json(active, {'run_id': 'run-native', 'lifecycle_epoch': 1})
    lifecycle.mark_native_submission_pending('run-native', 'arsenal-session-1')

    released = lifecycle.release_refused_native_submission_without_task(
        'run-native',
        operator_user_id='master',
        session_id='arsenal-session-1',
        transport_error='URLError: connection refused',
    )

    assert released['state'] == 'BUSINESS_FAILED'
    assert released['lease']['released_at']
    assert released['turn']['submission_state'] == 'connection_refused_before_acceptance'
    cleanup = released['native_no_task_cleanup']['receipt']
    assert cleanup['source'] == 'tcp_connection_refused_before_acceptance'
    assert cleanup['native_task_absent'] is True
    assert not active.exists()
    status = json.loads((artifacts / 'runner_status.json').read_text(encoding='utf-8'))
    assert status['status'] == 'dsh_connection_refused_before_acceptance'
    assert status['submitted'] is False
    assert lifecycle.acquire_run('run-next')['lifecycle_epoch'] == 2


def test_catalog_acquire_rejects_active_recharge_lane(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    monkeypatch.setattr(lifecycle.qqma_desktop_lane, 'LOCK_PATH', state / 'desktop_lane.lock')
    monkeypatch.setattr(lifecycle.qqma_recharge_session_lifecycle, 'lane_available', lambda: False)

    with pytest.raises(lifecycle.LifecycleConflict, match='qqma_desktop_lane_held:recharge'):
        lifecycle.acquire_run('run-1')

    assert lifecycle.load_lease() == {}


def test_gateway_failed_turn_without_output_becomes_durable_failed_terminal(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    status = artifacts / 'runner_status.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    _write(status, {'run_id': 'run-1', 'terminal': False, 'status': 'store_page_action_executed'})
    lifecycle.acquire_run('run-1', artifact_root=artifacts)
    _bind_legacy_identity('run-1', _snapshot())
    lifecycle.mark_turn_submitted('run-1', 'turn-1')

    reconciled = lifecycle.reconcile_gateway_nonterminal_turn_end('run-1', _gateway_failed_snapshot())

    assert reconciled['state'] == 'BUSINESS_FAILED'
    assert reconciled['failure_reason'] == 'openclaw_gateway_turn_failed_without_terminal_output'
    assert reconciled['turn']['completion_receipt']['status'] == 'failed'
    assert lifecycle._has_completion_receipt(reconciled) is True
    terminal = json.loads(status.read_text(encoding='utf-8'))
    assert terminal['terminal'] is True
    assert terminal['ok'] is False
    assert terminal['status'] == 'gateway_turn_failed'
    assert terminal['gateway_terminal']['openclaw_run_id'] == 'turn-1'


@pytest.mark.parametrize('changes', [
    {'status': 'running', 'hasActiveRun': True, 'activeRunIds': ['turn-1']},
    {'sessionId': 'replacement'},
    {'lifecycleRevision': 'replacement-revision'},
    {'lastRunId': 'foreign-turn'},
    {'endedAt': None},
    {'abortedLastRun': True},
])
def test_gateway_failed_turn_does_not_close_unproven_or_foreign_failure(tmp_path, monkeypatch, changes) -> None:
    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    lifecycle.acquire_run('run-1', artifact_root=artifacts)
    _bind_legacy_identity('run-1', _snapshot())
    lifecycle.mark_turn_submitted('run-1', 'turn-1')

    try:
        lifecycle.reconcile_gateway_nonterminal_turn_end('run-1', _gateway_failed_snapshot(**changes))
    except (lifecycle.LifecycleConflict, lifecycle.LifecycleInvariantError):
        pass
    assert lifecycle.load_record('run-1')['state'] == 'TURN_RUNNING'


def test_gateway_done_without_business_terminal_becomes_durable_failed_terminal(
        tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    status = artifacts / 'runner_status.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    _write(status, {
        'run_id': 'run-1', 'terminal': False,
        'status': 'store_page_action_executed',
    })
    lifecycle.acquire_run('run-1', artifact_root=artifacts)
    _bind_legacy_identity('run-1', _snapshot())
    lifecycle.mark_turn_submitted('run-1', 'turn-1')

    reconciled = lifecycle.reconcile_gateway_nonterminal_turn_end(
        'run-1', _gateway_done_snapshot())

    assert reconciled['state'] == 'BUSINESS_FAILED'
    assert reconciled['failure_reason'] == (
        'openclaw_gateway_turn_stopped_without_business_terminal')
    assert reconciled['turn']['completion_receipt']['status'] == 'done'
    assert lifecycle._has_completion_receipt(reconciled) is True
    terminal = json.loads(status.read_text(encoding='utf-8'))
    assert terminal['terminal'] is True
    assert terminal['ok'] is False
    assert terminal['status'] == 'gateway_turn_stopped_nonterminal'


def test_unconfirmed_candidate_turn_stays_running_and_late_ack_upgrades_same_identity(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    lifecycle.acquire_run('run-1', artifact_root=tmp_path / 'artifacts' / 'run-1')
    _bind_legacy_identity('run-1', _snapshot())

    unconfirmed = lifecycle.mark_turn_submitted(
        'run-1', 'turn-1', submission_confirmed=False)

    assert unconfirmed['state'] == 'TURN_RUNNING'
    assert unconfirmed['turn']['submission_state'] == 'unconfirmed'
    assert unconfirmed['turn']['submission_acknowledged_at'] is None

    confirmed = lifecycle.mark_turn_submitted('run-1', 'turn-1')

    assert confirmed['state'] == 'TURN_RUNNING'
    assert confirmed['turn']['submission_state'] == 'confirmed'
    assert confirmed['turn']['submission_acknowledged_at']


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding='utf-8')


def _prepare_business_durable_turn(root: Path) -> None:
    artifacts = root / 'artifacts' / 'run-1'
    final_apply = artifacts / 'final_apply.json'
    ledger = artifacts / 'shop_front.json'
    status = artifacts / 'runner_status.json'
    _write(final_apply, {'ok': True, 'added_skus': ['sku-1']})
    _write(ledger, {'products': [{'sku': 'sku-1'}]})
    _write(status, {'terminal': True, 'verified_logout': True})
    lifecycle.acquire_run('run-1', artifact_root=artifacts)
    _bind_legacy_identity('run-1', _snapshot())
    lifecycle.mark_turn_submitted('run-1', 'turn-1')
    lifecycle.mark_business_durable(
        'run-1', final_apply_path=final_apply, product_ledger_path=ledger,
        notice_path=artifacts / 'missing-notice.json', notice_state='none', logout_evidence_path=status,
    )


def test_late_business_terminal_recovers_only_legacy_unconfirmed_submission_hold(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    final_apply = artifacts / 'final_apply.json'
    ledger = artifacts / 'shop_front.json'
    status = artifacts / 'runner_status.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    _write(final_apply, {'ok': True})
    _write(ledger, {'products': []})
    _write(status, {'run_id': 'run-1', 'terminal': True})
    lifecycle.acquire_run('run-1', artifact_root=artifacts)
    _bind_legacy_identity('run-1', _snapshot())
    lifecycle.hold_run(
        'run-1', reason='submission_unconfirmed:persistent_unavailable',
        candidate_openclaw_run_id='turn-1')

    recovered = lifecycle.mark_business_durable(
        'run-1', final_apply_path=final_apply, product_ledger_path=ledger,
        notice_path=artifacts / 'missing-notice.json', notice_state='none',
        logout_evidence_path=status)

    assert recovered['state'] == 'TURN_EXIT_WAIT'
    assert recovered['business']['catalog_applied'] is True
    assert recovered['business']['logout_verified'] is True
    assert recovered['turn']['submission_state'] == 'confirmed_by_business_terminal'
    assert recovered['late_submission_recovered_at']
    assert 'failure_reason' not in recovered


def test_business_terminal_does_not_recover_unrelated_cleanup_hold(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    final_apply = artifacts / 'final_apply.json'
    ledger = artifacts / 'shop_front.json'
    status = artifacts / 'runner_status.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    _write(final_apply, {'ok': True})
    _write(ledger, {'products': []})
    _write(status, {'run_id': 'run-1', 'terminal': True})
    lifecycle.acquire_run('run-1', artifact_root=artifacts)
    _bind_legacy_identity('run-1', _snapshot())
    lifecycle.hold_run(
        'run-1', reason='gateway_sessions_delete_failed:permanent',
        candidate_openclaw_run_id='turn-1')

    with pytest.raises(lifecycle.LifecycleInvariantError, match='business_durable_requires_running_turn'):
        lifecycle.mark_business_durable(
            'run-1', final_apply_path=final_apply, product_ledger_path=ledger,
            notice_path=artifacts / 'missing-notice.json', notice_state='none',
            logout_evidence_path=status)


def test_gateway_terminal_receipt_unblocks_only_a_successful_tool_ending_turn() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / 'lifecycle'
        with (
            patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
            patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
            patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
        ):
            _prepare_business_durable_turn(root)
            reconciled = lifecycle.reconcile_gateway_terminal_receipt('run-1', _gateway_done_snapshot())
            turn = reconciled['turn']
            assert turn['final_delivery_status'] == 'pending'
            assert turn['terminal_output_id'] == ''
            assert turn['completion_receipt']['source'] == 'gateway_terminal'
            assert turn['completion_receipt']['ended_at'] == 456
            assert lifecycle._has_completion_receipt(reconciled) is True
            assert reconciled['state'] == 'TURN_EXIT_WAIT'
            assert reconciled['delete']['outcome'] == 'not_started'
            request = lifecycle.build_delete_request('run-1', _gateway_done_snapshot(updatedAt=789))
            assert request['expectedSessionUpdatedAt'] == 789
            assert lifecycle.load_record('run-1')['state'] == 'DELETE_READY'


def test_gateway_done_receipt_unblocks_terminal_business_failure_without_final_text(
        tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    status = artifacts / 'runner_status.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    _write(status, {'terminal': True, 'run_id': 'run-1', 'status': 'aborted_by_qqma'})
    lifecycle.acquire_run('run-1', artifact_root=artifacts)
    _bind_legacy_identity('run-1', _snapshot())
    lifecycle.mark_turn_submitted('run-1', 'turn-1')
    lifecycle.hold_run('run-1', reason='model aborted scan', state='BUSINESS_FAILED')

    reconciled = lifecycle.reconcile_gateway_terminal_receipt(
        'run-1', _gateway_done_snapshot())

    assert reconciled['state'] == 'BUSINESS_FAILED'
    assert reconciled['turn']['final_delivery_status'] == 'pending'
    assert reconciled['turn']['completion_receipt']['status'] == 'done'
    assert reconciled['turn']['completion_receipt']['openclaw_run_id'] == 'turn-1'
    assert lifecycle._has_completion_receipt(reconciled) is True


@pytest.mark.parametrize('changes,error_type', [
    ({'lastRunId': 'foreign-turn'}, lifecycle.LifecycleInvariantError),
    ({'sessionId': 'replacement'}, lifecycle.LifecycleConflict),
    ({'lifecycleRevision': 'replacement-revision'}, lifecycle.LifecycleConflict),
    ({'abortedLastRun': True}, lifecycle.LifecycleInvariantError),
    ({'activeWriterRunId': 'foreign-turn'}, lifecycle.LifecycleInvariantError),
])
def test_gateway_terminal_receipt_rejects_incomplete_or_foreign_gateway_facts(changes, error_type) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / 'lifecycle'
        with (
            patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
            patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
            patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
        ):
            _prepare_business_durable_turn(root)
            with pytest.raises(error_type):
                lifecycle.reconcile_gateway_terminal_receipt('run-1', _gateway_done_snapshot(**changes))
            record = lifecycle.load_record('run-1')
            assert record['state'] == 'TURN_EXIT_WAIT'
            assert record['turn']['final_delivery_status'] == 'pending'
            assert record['turn']['terminal_output_id'] == ''
            assert record['turn']['completion_receipt'] is None
            with pytest.raises(lifecycle.LifecycleInvariantError, match='delete_ready_barrier_incomplete'):
                lifecycle.build_delete_request('run-1', _gateway_done_snapshot())


@pytest.mark.parametrize('changes', [
    {'status': 'running', 'hasActiveRun': True, 'activeRunIds': ['turn-1']},
    {'status': 'done', 'hasActiveRun': True},
    {'status': 'done', 'activeRunIds': ['turn-1']},
    {'endedAt': None},
    {'abortedLastRun': None},
    {'lastRunId': ''},
    {'status': ''},
])
def test_gateway_terminal_receipt_waits_for_incomplete_terminal_facts(changes) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / 'lifecycle'
        with (
            patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
            patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
            patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
        ):
            _prepare_business_durable_turn(root)
            record = lifecycle.reconcile_gateway_terminal_receipt('run-1', _gateway_done_snapshot(**changes))
            assert record['state'] == 'TURN_EXIT_WAIT'
            assert record['turn']['completion_receipt'] is None
            assert record['delete']['outcome'] == 'not_started'


def test_process_all_waits_for_running_gateway_then_advances_after_same_run_done(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    state = tmp_path / 'lifecycle'
    archive = tmp_path / 'official-archive.zst'
    archive.write_bytes(b'official archive')
    monkeypatch.setattr(lifecycle, 'LIFECYCLE_ROOT', state)
    monkeypatch.setattr(lifecycle, 'LEASE_PATH', state / 'lease.json')
    monkeypatch.setattr(lifecycle, 'LOCK_PATH', state / 'lock')
    monkeypatch.setattr(lifecycle, 'ACTIVE_RUN_PATH', tmp_path / 'active-run.json')
    _prepare_business_durable_turn(tmp_path)
    phase = {'done': False, 'deleted': False}
    delete_calls: list[dict] = []
    other_rows = [{'key': 'agent:other:session', 'agentId': 'other', 'sessionId': 'other-1'}]

    def describe(*_args, **_kwargs):
        if phase['deleted']:
            return {'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID}
        if phase['done']:
            return _gateway_done_snapshot(updatedAt=789)
        return _gateway_done_snapshot(status='running', hasActiveRun=True, activeRunIds=['turn-1'])

    def delete(*_args, **kwargs):
        delete_calls.append(kwargs)
        phase['deleted'] = True
        return {'ok': True, 'deleted': True, 'key': lifecycle.session_key_for_run('run-1'), 'archived': [str(archive)]}

    monkeypatch.setattr(openclaw_cli, 'describe_session_identity', describe)
    monkeypatch.setattr(openclaw_cli, 'list_session_identities', lambda **_kwargs: other_rows)
    monkeypatch.setattr(openclaw_cli, 'delete_session', delete)

    first = lifecycle.process_all_once()
    assert first[0]['state'] == 'TURN_EXIT_WAIT'
    assert lifecycle.load_record('run-1')['turn']['completion_receipt'] is None
    assert delete_calls == []

    phase['done'] = True
    second = lifecycle.process_all_once()
    assert second[0]['state'] == 'CLEANED'
    assert len(delete_calls) == 1


def test_competing_coordinator_skips_a_live_delete_rpc_without_marking_unknown(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    state = tmp_path / 'lifecycle'
    archive = tmp_path / 'official-archive.zst'
    archive.write_bytes(b'official archive')
    monkeypatch.setattr(lifecycle, 'LIFECYCLE_ROOT', state)
    monkeypatch.setattr(lifecycle, 'LEASE_PATH', state / 'lease.json')
    monkeypatch.setattr(lifecycle, 'LOCK_PATH', state / 'lock')
    monkeypatch.setattr(lifecycle, 'ACTIVE_RUN_PATH', tmp_path / 'active-run.json')
    _prepare_business_durable_turn(tmp_path)
    entered_delete = threading.Event()
    release_delete = threading.Event()
    deleted = {'value': False}
    delete_calls: list[dict] = []
    errors: list[BaseException] = []
    other_rows = [{'key': 'agent:other:session', 'agentId': 'other', 'sessionId': 'other-1'}]

    def describe(*_args, **_kwargs):
        if deleted['value']:
            return {'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID}
        return _gateway_done_snapshot(updatedAt=789)

    def slow_delete(*_args, **kwargs):
        delete_calls.append(kwargs)
        entered_delete.set()
        assert release_delete.wait(5)
        deleted['value'] = True
        return {'ok': True, 'deleted': True, 'key': lifecycle.session_key_for_run('run-1'), 'archived': [str(archive)]}

    monkeypatch.setattr(openclaw_cli, 'describe_session_identity', describe)
    monkeypatch.setattr(openclaw_cli, 'list_session_identities', lambda **_kwargs: other_rows)
    monkeypatch.setattr(openclaw_cli, 'delete_session', slow_delete)

    def primary() -> None:
        try:
            lifecycle.process_run_once('run-1')
        except BaseException as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    worker = threading.Thread(target=primary)
    worker.start()
    assert entered_delete.wait(5)
    assert lifecycle.load_record('run-1')['state'] == 'DELETE_IN_FLIGHT'

    # This simulates an independent coordinator tick.  It cannot acquire the
    # per-run OS lock, so it neither changes state nor sends another delete.
    assert lifecycle.process_all_once() == []
    assert lifecycle.load_record('run-1')['state'] == 'DELETE_IN_FLIGHT'
    assert len(delete_calls) == 1

    release_delete.set()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert not errors
    assert lifecycle.load_record('run-1')['state'] == 'CLEANED'
    assert len(delete_calls) == 1


def test_run_execution_lock_is_visible_to_another_process(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(lifecycle, 'LIFECYCLE_ROOT', tmp_path / 'lifecycle')
    run_id = 'run-cross-process-lock'
    with lifecycle._run_execution_lock(run_id) as acquired:
        assert acquired
        probe = (
            'import fcntl, pathlib, sys\n'
            'path = pathlib.Path(sys.argv[1])\n'
            'with path.open("a+b") as handle:\n'
            '    try:\n'
            '        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)\n'
            '    except BlockingIOError:\n'
            '        raise SystemExit(0)\n'
            '    raise SystemExit(1)\n'
        )
        result = subprocess.run([sys.executable, '-c', probe, str(lifecycle._run_execution_lock_path(run_id))],
                                check=False, timeout=5)
    assert result.returncode == 0


def test_unlocked_orphaned_inflight_becomes_unknown_without_an_automatic_delete(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    state = tmp_path / 'lifecycle'
    monkeypatch.setattr(lifecycle, 'LIFECYCLE_ROOT', state)
    monkeypatch.setattr(lifecycle, 'LEASE_PATH', state / 'lease.json')
    monkeypatch.setattr(lifecycle, 'LOCK_PATH', state / 'lock')
    _prepare_business_durable_turn(tmp_path)
    lifecycle.reconcile_gateway_terminal_receipt('run-1', _gateway_done_snapshot())
    lifecycle.capture_predelete_digest('run-1', [])
    lifecycle.build_delete_request('run-1', _gateway_done_snapshot(updatedAt=789))
    lifecycle.begin_delete('run-1')

    result = lifecycle.process_all_once()
    assert len(result) == 1
    assert result[0]['state'] == 'DELETE_UNKNOWN'
    record = lifecycle.load_record('run-1')
    assert record['delete']['outcome'] == 'unknown'
    assert record['delete']['attempt'] == 1
    assert record['delete']['request'] is not None
    assert record['delete']['next_retry_at'] is None

    # A later coordinator tick, even well past the former 30-second window,
    # preserves the ambiguity rather than issuing a second delete.
    original_time = time.time
    monkeypatch.setattr(lifecycle.time, 'time', lambda: original_time() + 31)
    with patch.object(openclaw_cli, 'delete_session', side_effect=AssertionError('orphaned delete must not retry')):
        repeated = lifecycle.process_all_once()
    assert repeated[0]['state'] == 'DELETE_UNKNOWN'
    assert lifecycle.load_record('run-1')['delete']['attempt'] == 1


def test_air_model_final_remains_a_completion_receipt() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / 'lifecycle'
        with (
            patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
            patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
            patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
        ):
            _prepare_business_durable_turn(root)
            lifecycle.mark_model_final_observed('turn-1', model_output_id='output-1')
            record = lifecycle.load_record('run-1')
            assert record['turn']['completion_receipt']['source'] == 'air_model_final'
            assert lifecycle._has_completion_receipt(record) is True
            unchanged = lifecycle.reconcile_gateway_terminal_receipt('run-1', _gateway_done_snapshot())
            assert unchanged['turn']['completion_receipt']['source'] == 'air_model_final'
            assert lifecycle.build_delete_request('run-1', _snapshot(updated_at=789))['expectedSessionUpdatedAt'] == 789


def test_late_air_model_final_preserves_the_prior_gateway_terminal_audit() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / 'lifecycle'
        with (
            patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
            patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
            patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
        ):
            _prepare_business_durable_turn(root)
            lifecycle.reconcile_gateway_terminal_receipt('run-1', _gateway_done_snapshot())
            lifecycle.mark_model_final_observed('turn-1', model_output_id='late-output-1')
            turn = lifecycle.load_record('run-1')['turn']
            assert turn['completion_receipt']['source'] == 'air_model_final'
            assert turn['completion_receipt']['terminal_output_id'] == 'late-output-1'
            assert turn['gateway_terminal_receipt']['source'] == 'gateway_terminal'
            assert turn['gateway_terminal_receipt']['ended_at'] == 456


@pytest.mark.parametrize('failure', ['', 'active', 'identity', 'writer', 'timeout', 'verify_timeout', 'archive', 'catalog_changed', 'other_changed', 'replacement', 'repair_then_retry', 'changed_retry', 'cas_changed_retry'])
@pytest.mark.parametrize('terminal_status', ['killed', 'done'])
def test_explicit_failed_cleanup_preserves_terminal_and_fails_closed(tmp_path, monkeypatch, failure, terminal_status):
    from plugins.arsenal import arsenal_catalog, arsenal_catalog_update_recording
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    state = tmp_path / 'lifecycle'
    root = tmp_path / 'artifacts'
    for name, path in {'LIFECYCLE_ROOT': state, 'LEASE_PATH': state / 'lease.json',
                       'LOCK_PATH': state / 'lock', 'ACTIVE_RUN_PATH': tmp_path / 'active.json'}.items():
        monkeypatch.setattr(lifecycle, name, path)
    monkeypatch.setattr(arsenal_catalog, 'SHOP_FRONT_PATH', tmp_path / 'catalog.json')
    monkeypatch.setattr(arsenal_catalog_update_recording, 'RUNS_ROOT', tmp_path / 'recordings')
    _write(arsenal_catalog.SHOP_FRONT_PATH, {'products': ['existing']})
    _write(root / 'runner_status.json', {'terminal': True, 'run_id': 'run-1', 'status': 'aborted'})
    _write(lifecycle.ACTIVE_RUN_PATH, {'run_id': 'run-1'})
    lifecycle.acquire_run('run-1', artifact_root=root, operator_user_id='master')
    _bind_legacy_identity('run-1', _snapshot())
    lifecycle.mark_turn_submitted('run-1', 'turn-1')
    lifecycle.hold_run('run-1', reason='manual abort', state='BUSINESS_FAILED')
    snapshot = {**_snapshot(), 'status': terminal_status, 'activeWriterRunId': 'turn-1'}
    if failure == 'cas_changed_retry':
        snapshot['lastRunId'] = 'turn-1'
    if failure == 'active':
        snapshot['hasActiveRun'] = True
    if failure == 'identity':
        snapshot['sessionId'] = 'replacement'
    if failure == 'writer':
        snapshot['activeWriterRunId'] = 'another-turn'
    archive = tmp_path / 'official-archive.zst'
    archive.write_bytes(b'official archive')
    calls = []
    deleted = False

    def describe(*args, **kwargs):
        if not deleted:
            return snapshot
        if failure == 'replacement':
            return _snapshot(session_id='replacement')
        return {'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID}

    def delete(*args, **kwargs):
        nonlocal deleted
        calls.append(kwargs)
        if failure == 'timeout':
            raise RuntimeError('gateway_sessions_delete_outcome_unknown:local_ack_timeout')
        if failure == 'cas_changed_retry' and len(calls) == 1:
            snapshot['updatedAt'] += 1
            raise RuntimeError('gateway_sessions_delete_failed:Session changed before deletion. Retry.')
        if failure in {'repair_then_retry', 'changed_retry'} and len(calls) == 1:
            raise RuntimeError('gateway_sessions_delete_failed:Error: Archive exceeds size limit')
        deleted = True
        if failure == 'catalog_changed':
            _write(arsenal_catalog.SHOP_FRONT_PATH, {'products': ['changed']})
        return {'ok': True, 'deleted': True, 'key': lifecycle.session_key_for_run('run-1'),
                'archived': [] if failure == 'archive' else [str(archive)]}

    monkeypatch.setattr(openclaw_cli, 'describe_session_identity', describe)
    monkeypatch.setattr(openclaw_cli, 'delete_session', delete)
    verification_timeouts = 0
    def identities(**kwargs):
        nonlocal verification_timeouts
        if deleted and failure == 'verify_timeout' and not verification_timeouts:
            verification_timeouts += 1
            raise RuntimeError('gateway_sessions_list_failed:ETIMEDOUT')
        return [{'key': 'agent:other:main', 'agentId': 'other',
                 'sessionId': 'changed' if deleted and failure == 'other_changed' else 'other-1'}]
    monkeypatch.setattr(openclaw_cli, 'list_session_identities', identities)
    # Automatic coordinator must not touch a failed run before or after manual cleanup.
    assert lifecycle.process_all_once() == []
    if failure:
        with pytest.raises((RuntimeError, lifecycle.LifecycleInvariantError, lifecycle.LifecycleConflict)):
            lifecycle.cleanup_failed_session('run-1', operator_user_id='master', reason='user approved cleanup')
        assert lifecycle.load_lease()['released_at'] is None
        assert lifecycle.ACTIVE_RUN_PATH.exists()
        if calls:
            with pytest.raises(lifecycle.LifecycleInvariantError, match='already_attempted'):
                lifecycle.cleanup_failed_session('run-1', operator_user_id='master', reason='retry')
            assert len(calls) == 1
            if failure == 'verify_timeout':
                result = lifecycle.cleanup_failed_session('run-1', operator_user_id='master', reason='verify persisted success receipt only', verify_existing_receipt=True)
                assert result['manual_cleanup']['outcome'] == 'cleaned'
                assert result['manual_cleanup']['verification_attempts'] == 2
                assert 'ETIMEDOUT' in result['manual_cleanup']['reconciliation']['previous_error']
                assert lifecycle.load_lease()['released_at'] is not None
                assert len(calls) == 1  # No second delete, reset, or model turn.
            elif failure == 'repair_then_retry':
                result = lifecycle.cleanup_failed_session('run-1', operator_user_id='master', reason='explicit retry after repair', retry_after_repair=True)
                assert result['manual_cleanup']['outcome'] == 'cleaned'
                assert result['manual_cleanup_history'][0]['outcome'] == 'held_for_manual_reconciliation'
                assert lifecycle.load_lease()['released_at'] is not None
                assert len(calls) == 2
            elif failure == 'changed_retry':
                snapshot['updatedAt'] += 1
                with pytest.raises(lifecycle.LifecycleConflict, match='retry_identity_changed'):
                    lifecycle.cleanup_failed_session('run-1', operator_user_id='master', reason='retry after repair', retry_after_repair=True)
                assert len(calls) == 1
                assert lifecycle.load_lease()['released_at'] is None
            elif failure == 'cas_changed_retry':
                result = lifecycle.cleanup_failed_session(
                    'run-1', operator_user_id='master',
                    reason='retry one explicit CAS rejection', retry_after_repair=True)
                assert result['manual_cleanup']['outcome'] == 'cleaned'
                assert result['manual_cleanup']['cas_updated_at_refresh'] == {
                    'previous': snapshot['updatedAt'] - 1,
                    'current': snapshot['updatedAt'],
                }
                assert result['manual_cleanup_history'][0]['outcome'] == 'held_for_manual_reconciliation'
                assert lifecycle.load_lease()['released_at'] is not None
                assert len(calls) == 2
            elif failure == 'timeout':
                with pytest.raises(lifecycle.LifecycleInvariantError, match='already_attempted'):
                    lifecycle.cleanup_failed_session('run-1', operator_user_id='master', reason='retry after repair', retry_after_repair=True)
                assert len(calls) == 1
            if failure in {'timeout', 'archive', 'catalog_changed', 'other_changed', 'replacement'}:
                with pytest.raises(lifecycle.LifecycleInvariantError):
                    lifecycle.cleanup_failed_session('run-1', operator_user_id='master', reason='receipt-only verification cannot bypass missing proof', verify_existing_receipt=True)
                assert len(calls) == 1
                assert lifecycle.load_lease()['released_at'] is None
                if failure == 'other_changed':
                    with pytest.raises(lifecycle.LifecycleInvariantError, match='requires_existing_receipt'):
                        lifecycle.cleanup_failed_session('run-1', operator_user_id='master', reason='no blanket delete permission', accept_other_session_drift=True)
                    with pytest.raises(lifecycle.LifecycleInvariantError, match='operator_mismatch'):
                        lifecycle.cleanup_failed_session('run-1', operator_user_id='other', reason='wrong owner', verify_existing_receipt=True, accept_other_session_drift=True)
                    result = lifecycle.cleanup_failed_session('run-1', operator_user_id='master', reason='explicit one-run approval: retain identity difference', verify_existing_receipt=True, accept_other_session_drift=True)
                    cleanup = result['manual_cleanup']
                    assert cleanup['outcome'] == 'cleaned'
                    assert cleanup['verification']['other_sessions_unchanged'] is False
                    accepted = cleanup['accepted_other_session_drift']
                    assert accepted['run_id'] == 'run-1'
                    assert accepted['session_id'] == 'session-1'
                    assert accepted['operator_user_id'] == 'master'
                    assert accepted['unchanged_proven'] is False
                    assert accepted['digest_before'] != accepted['digest_after']
                    assert lifecycle.load_lease()['released_at'] is not None
                    assert lifecycle.acquire_run('run-2')['lifecycle_epoch'] == 2
                    assert 'accepted_other_session_drift' not in lifecycle.load_record('run-2')
                else:
                    with pytest.raises(lifecycle.LifecycleInvariantError):
                        lifecycle.cleanup_failed_session('run-1', operator_user_id='master', reason='approval cannot bypass target/archive/business proof', verify_existing_receipt=True, accept_other_session_drift=True)
                    assert lifecycle.load_lease()['released_at'] is None
                assert len(calls) == 1
        else:
            assert failure in {'active', 'identity', 'writer'}
    else:
        result = lifecycle.cleanup_failed_session('run-1', operator_user_id='master', reason='user approved cleanup')
        assert result['manual_cleanup']['outcome'] == 'cleaned'
        assert all(result['manual_cleanup']['verification'].values())
        assert lifecycle.load_lease()['released_at'] is not None
        assert not lifecycle.ACTIVE_RUN_PATH.exists()
        assert calls[0]['expected_session_id'] == 'session-1'
        assert calls[0]['expected_lifecycle_revision'] == 'revision-1'
        assert calls[0]['expected_session_updated_at'] == 123
        assert calls[0]['delete_transcript'] is True
        assert lifecycle.acquire_run('run-2')['lifecycle_epoch'] == 2
    assert lifecycle.load_record('run-1')['state'] == 'BUSINESS_FAILED'
    assert lifecycle.load_record('run-1')['business']['catalog_applied'] is False
    assert lifecycle.load_record('run-1')['failure_reason'] == 'manual abort'
    assert json.loads((root / 'runner_status.json').read_text())['status'] == 'aborted'
    assert lifecycle.process_all_once() == []


@pytest.mark.parametrize('terminal_status,writer', [('idle', ''), ('done', ''), ('done', 'turn-1')])
def test_lifecycle_fences_identity_and_builds_exact_delete_request(terminal_status, writer) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / 'lifecycle'
        artifacts = root / 'artifacts' / 'run-1'
        final_apply = artifacts / 'final_apply.json'
        ledger = artifacts / 'shop_front.json'
        notice = artifacts / 'launch_notice_delivery.json'
        status = artifacts / 'runner_status.json'
        archive = artifacts / 'session-1.jsonl.deleted.zst'
        _write(final_apply, {'ok': True, 'added_skus': ['sku-1']})
        _write(ledger, {'products': [{'sku': 'sku-1'}]})
        _write(notice, {'pending_approval': True, 'run_id': 'run-1'})
        _write(status, {'terminal': True, 'verified_logout': True})
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_bytes(b'zstd-archive')
        with (
            patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
            patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
            patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
        ):
            acquired = lifecycle.acquire_run('run-1', artifact_root=artifacts)
            assert acquired['state'] == 'LEASED' and acquired['lifecycle_epoch'] == 1
            _bind_legacy_identity('run-1', _snapshot())
            lifecycle.mark_turn_submitted('run-1', 'turn-1')
            assert lifecycle.mark_turn_submitted('run-1', 'turn-1')['state'] == 'TURN_RUNNING'
            lifecycle.mark_business_durable(
                'run-1', final_apply_path=final_apply, product_ledger_path=ledger,
                notice_path=notice, notice_state='pending', logout_evidence_path=status,
            )
            lifecycle.mark_model_final_observed('turn-1', model_output_id='output-1')
            # Master approval may advance independently while session cleanup
            # runs; that monotonic notification transition must remain valid.
            _write(notice, {'run_id': 'run-1', 'status': 'sent', 'sent': True})
            request = lifecycle.build_delete_request('run-1', {
                **_snapshot(updated_at=456), 'status': terminal_status, 'activeWriterRunId': writer,
            })
            other_rows = [
                {'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID, 'sessionId': 'session-1'},
                {'key': 'agent:other:session', 'agentId': 'other', 'sessionId': 'other-1'},
            ]
            lifecycle.capture_predelete_digest('run-1', other_rows)
            assert lifecycle.begin_delete('run-1') == request
            lifecycle.record_delete_success('run-1', {
                'ok': True,
                'key': lifecycle.session_key_for_run('run-1'),
                'deleted': True,
                'archived': [str(archive)],
            })
            with patch.object(lifecycle, 'ACTIVE_RUN_PATH', root / 'active_run.json'):
                cleaned = lifecycle.validate_and_clean(
                    'run-1',
                    target_snapshot={'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID},
                    rows=[other_rows[1]],
                )
            record = lifecycle.load_record('run-1')

        assert request == {
            'key': lifecycle.session_key_for_run('run-1'),
            'agentId': lifecycle.AGENT_ID,
            'deleteTranscript': True,
            'expectedSessionId': 'session-1',
            'expectedLifecycleRevision': 'revision-1',
            'expectedSessionUpdatedAt': 456,
        }
        assert cleaned['state'] == 'CLEANED'
        assert record['state'] == 'CLEANED'
        assert record['business']['notice_state'] == 'pending'
        assert record['turn']['terminal_output_id'] == 'output-1'
        assert record['delete']['request'] == request
        assert record['verification']['passed'] is True
        assert record['verification']['archive_paths_readable'] is True


def test_sequential_runs_scope_identity_digest_delete_and_watch_to_owned_key() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / 'lifecycle'
        with (
            patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
            patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
            patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
        ):
            first = lifecycle.acquire_run('run-1')
            first_key = first['session_key']
            lifecycle.release_unsubmitted('run-1', reason='sequential regression setup')

            second = lifecycle.acquire_run('run-2', operator_user_id='operator')
            second_key = second['session_key']
            assert first_key == lifecycle.session_key_for_run('run-1')
            assert second_key == lifecycle.session_key_for_run('run-2')
            assert first_key != second_key

            _bind_legacy_identity('run-2', _snapshot(run_id='run-2', session_key=second_key))
            lifecycle.mark_turn_submitted('run-2', 'turn-2')
            rows = [
                {'key': first_key, 'agentId': lifecycle.AGENT_ID, 'sessionId': 'old-session'},
                {'key': second_key, 'agentId': lifecycle.AGENT_ID, 'sessionId': 'session-1'},
                {'key': 'agent:other', 'agentId': 'other', 'sessionId': 'other-1'},
            ]
            record = lifecycle.load_record('run-2')
            record['state'] = 'TURN_EXIT_WAIT'
            record['business']['catalog_applied'] = True
            record['business']['logout_verified'] = True
            record['turn']['final_delivery_status'] = 'final_delivered'
            lifecycle._write_json(lifecycle._record_path('run-2'), record)

            digest = lifecycle.capture_predelete_digest('run-2', rows)
            assert digest == lifecycle._identity_digest(rows, second_key)
            assert digest != lifecycle._identity_digest(rows, first_key)
            request = lifecycle.build_delete_request(
                'run-2', _snapshot(run_id='run-2', session_key=second_key))
            assert request['key'] == second_key
            assert request['key'] != first_key

            record = lifecycle.load_record('run-2')
            record['state'] = 'TURN_RUNNING'
            record['turn']['final_delivery_status'] = 'pending'
            record['turn']['terminal_output_id'] = None
            record['delete']['request'] = None
            lifecycle._write_json(lifecycle._record_path('run-2'), record)
            route_module = types.ModuleType('alyx_interaction_runtime.app.qqma_session_routes')
            activate = Mock()
            route_module.activate_route_polling = activate
            with patch.dict(sys.modules, {
                'alyx_interaction_runtime.app.qqma_session_routes': route_module,
            }):
                assert lifecycle.restore_lifecycle_watches() == 1
            activate.assert_called_once_with(
                scene='private', group_id=None, user_id='operator', session_id=second_key,
                lane='arsenal_catalog_update', run_id='turn-2',
                timeout_ms=24 * 60 * 60 * 1000, final_delivery_required=True,
            )


def test_second_run_and_rebound_identity_fail_closed() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / 'lifecycle'
        with (
            patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
            patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
            patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
        ):
            lifecycle.acquire_run('run-1')
            try:
                lifecycle.acquire_run('run-2')
            except lifecycle.LifecycleConflict as exc:
                assert str(exc) == 'arsenal_session_lease_held:run-1'
            else:
                raise AssertionError('a second run must not acquire the fixed key')
            _bind_legacy_identity('run-1', _snapshot())
            lifecycle.mark_turn_submitted('run-1', 'turn-1')
            record = lifecycle.load_record('run-1')
            record['state'] = 'TURN_EXIT_WAIT'
            record['business']['catalog_applied'] = True
            record['business']['logout_verified'] = True
            record['turn']['final_delivery_status'] = 'final_delivered'
            lifecycle._write_json(lifecycle._record_path('run-1'), record)
            try:
                lifecycle.build_delete_request('run-1', _snapshot(session_id='replacement'))
            except lifecycle.LifecycleConflict as exc:
                assert str(exc) == 'delete_ready_identity_mismatch'
            else:
                raise AssertionError('a replacement session must never be adopted')
            assert lifecycle.load_record('run-1')['state'] == 'IDENTITY_MISMATCH_HELD'


def test_delete_barrier_rejects_non_idle_or_wrong_owner_snapshot() -> None:
    for mutation, expected_error, expected_state in [
        ({'status': 'running'}, lifecycle.LifecycleInvariantError, 'TURN_EXIT_WAIT'),
        ({'status': 'killed', 'activeWriterRunId': 'turn-1'}, lifecycle.LifecycleInvariantError, 'TURN_EXIT_WAIT'),
        ({'status': 'done', 'activeWriterRunId': 'foreign'}, lifecycle.LifecycleInvariantError, 'TURN_EXIT_WAIT'),
        ({'status': 'done', 'hasActiveRun': True}, lifecycle.LifecycleInvariantError, 'TURN_EXIT_WAIT'),
        ({'status': 'done', 'activeRunIds': ['turn-1']}, lifecycle.LifecycleInvariantError, 'TURN_EXIT_WAIT'),
        ({'status': 'done', 'hasActiveRun': None}, lifecycle.LifecycleInvariantError, 'TURN_EXIT_WAIT'),
        ({'status': 'done', 'activeRunIds': None}, lifecycle.LifecycleInvariantError, 'TURN_EXIT_WAIT'),
        ({'status': 'idle', 'activeWriterRunId': 'turn-1'}, lifecycle.LifecycleInvariantError, 'TURN_EXIT_WAIT'),
        ({'agentId': 'other-agent'}, lifecycle.LifecycleConflict, 'IDENTITY_MISMATCH_HELD'),
        ({'key': 'agent:qqmanageragent:replacement'}, lifecycle.LifecycleConflict, 'IDENTITY_MISMATCH_HELD'),
    ]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'lifecycle'
            with (
                patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
                patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
                patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
            ):
                lifecycle.acquire_run('run-1')
                _bind_legacy_identity('run-1', _snapshot())
                lifecycle.mark_turn_submitted('run-1', 'turn-1')
                record = lifecycle.load_record('run-1')
                record['state'] = 'TURN_EXIT_WAIT'
                record['business']['catalog_applied'] = True
                record['business']['logout_verified'] = True
                record['turn']['final_delivery_status'] = 'final_delivered'
                lifecycle._write_json(lifecycle._record_path('run-1'), record)
                try:
                    lifecycle.build_delete_request('run-1', {**_snapshot(), **mutation})
                except expected_error:
                    pass
                else:
                    raise AssertionError('contradictory delete snapshots must fail closed')
                assert lifecycle.load_record('run-1')['state'] == expected_state


def test_final_validation_requires_readable_official_archive() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / 'lifecycle'
        artifacts = root / 'artifacts'
        final_apply = artifacts / 'final_apply.json'
        ledger = artifacts / 'shop_front.json'
        status = artifacts / 'runner_status.json'
        _write(final_apply, {'ok': True})
        _write(ledger, {'products': []})
        _write(status, {'terminal': True})
        with (
            patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
            patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
            patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
            patch.object(lifecycle, 'ACTIVE_RUN_PATH', root / 'active_run.json'),
        ):
            lifecycle.acquire_run('run-1', artifact_root=artifacts)
            _bind_legacy_identity('run-1', _snapshot())
            lifecycle.mark_turn_submitted('run-1', 'turn-1')
            lifecycle.mark_business_durable(
                'run-1', final_apply_path=final_apply, product_ledger_path=ledger,
                notice_path=artifacts / 'missing-notice.json', notice_state='none',
                logout_evidence_path=status,
            )
            lifecycle.mark_model_final_observed('turn-1', model_output_id='output-1')
            rows = [
                {'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID, 'sessionId': 'session-1'},
                {'key': 'agent:other:session', 'agentId': 'other', 'sessionId': 'other-1'},
            ]
            lifecycle.capture_predelete_digest('run-1', rows)
            lifecycle.build_delete_request('run-1', _snapshot(updated_at=456))
            lifecycle.begin_delete('run-1')
            lifecycle.record_delete_success('run-1', {
                'ok': True, 'key': lifecycle.session_key_for_run('run-1'), 'deleted': True,
                'archived': [str(artifacts / 'missing.deleted.zst')],
            })
            held = lifecycle.validate_and_clean(
                'run-1', target_snapshot={'exists': False}, rows=[rows[1]])
        assert held['state'] == 'CLEANUP_FAILED_HELD'
        assert held['verification']['archive_paths_readable'] is False


def test_unsubmitted_failure_releases_but_submitted_failure_does_not() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / 'lifecycle'
        with (
            patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
            patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
            patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
            patch.object(lifecycle, 'ACTIVE_RUN_PATH', root / 'active_run.json'),
        ):
            lifecycle.acquire_run('run-1', artifact_root=root / 'artifacts' / 'run-1')
            lifecycle.release_unsubmitted('run-1', reason='login_failed')
            second = lifecycle.acquire_run('run-2', artifact_root=root / 'artifacts' / 'run-2')
            assert second['lifecycle_epoch'] == 2
            _bind_legacy_identity('run-2', _snapshot(run_id='run-2', session_id='session-2', revision='revision-2'))
            lifecycle.mark_turn_submitted('run-2', 'turn-2')
            try:
                lifecycle.release_unsubmitted('run-2', reason='late_failure')
            except lifecycle.LifecycleInvariantError as exc:
                assert str(exc) == 'cannot_release_submitted_lifecycle'
            else:
                raise AssertionError('submitted turns keep the lease until cleanup')


def _bootstrap_reconciliation_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    active = tmp_path / 'active_run.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': active,
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    record = lifecycle.acquire_run('run-1', artifact_root=artifacts)
    identity = {'pid': 43210, 'start_ticks': '98765', 'boot_id': 'boot-test'}
    _write(active, {'run_id': 'run-1', 'lifecycle_epoch': record['lifecycle_epoch']})
    monkeypatch.setattr(
        lifecycle,
        '_bootstrap_process_alive',
        lambda value: lifecycle._same_bootstrap_process(value, identity),
    )
    lifecycle.register_bootstrap_process('run-1', identity=identity)
    return {'state': state, 'artifacts': artifacts, 'active': active}


def test_live_unbound_bootstrap_is_not_released(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    paths = _bootstrap_reconciliation_fixture(tmp_path, monkeypatch)
    with patch.object(openclaw_cli, 'describe_session_identity') as describe:
        unchanged = lifecycle.reconcile_unbound_bootstrap_once('run-1')
    assert unchanged['state'] == 'LEASED'
    assert lifecycle.load_lease()['released_at'] is None
    assert paths['active'].exists()
    describe.assert_not_called()


def test_dead_unbound_bootstrap_without_session_releases_exact_epoch(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    paths = _bootstrap_reconciliation_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(lifecycle, '_bootstrap_process_alive', lambda _value: False)
    with patch.object(openclaw_cli, 'describe_session_identity', return_value={
        'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID,
    }) as describe:
        released = lifecycle.reconcile_unbound_bootstrap_once('run-1')
        repeated = lifecycle.reconcile_unbound_bootstrap_once('run-1')

    assert released['state'] == 'BUSINESS_FAILED'
    assert released['failure_reason'] == 'service_restart_before_session_bind'
    assert lifecycle.load_lease()['released_at']
    assert not paths['active'].exists()
    status = json.loads((paths['artifacts'] / 'runner_status.json').read_text(encoding='utf-8'))
    assert status['terminal'] is True
    assert status['status'] == 'bootstrap_failed_before_session_bind'
    assert repeated == released
    assert describe.call_count == 1
    assert lifecycle.acquire_run('run-2')['lifecycle_epoch'] == released['lifecycle_epoch'] + 1


@pytest.mark.parametrize('describe_result,error,state', [
    ({'exists': True}, None, 'IDENTITY_MISMATCH_HELD'),
    (None, RuntimeError('gateway unavailable'), 'CLEANUP_FAILED_HELD'),
])
def test_dead_unbound_bootstrap_holds_when_session_absence_is_unproven(
    tmp_path, monkeypatch, describe_result, error, state,
) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    paths = _bootstrap_reconciliation_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(lifecycle, '_bootstrap_process_alive', lambda _value: False)
    effect = error if error is not None else None
    with patch.object(openclaw_cli, 'describe_session_identity', return_value=describe_result, side_effect=effect):
        held = lifecycle.reconcile_unbound_bootstrap_once('run-1')
    assert held['state'] == state
    assert lifecycle.load_lease()['released_at'] is None
    assert paths['active'].exists()


def test_held_unbound_bootstrap_releases_after_operator_proves_session_absent(tmp_path, monkeypatch) -> None:
    paths = _bootstrap_reconciliation_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(lifecycle, '_bootstrap_process_alive', lambda _value: False)
    lifecycle.hold_run(
        'run-1',
        reason='bootstrap_reconciliation_describe_failed:RuntimeError:gateway unavailable',
        state='CLEANUP_FAILED_HELD',
    )

    released = lifecycle.release_unsubmitted(
        'run-1',
        reason='operator recovery after session absence was verified',
    )

    assert released['state'] == 'BUSINESS_FAILED'
    assert released['lease']['released_at']
    assert not paths['active'].exists()
    assert lifecycle.acquire_run('run-2')['lifecycle_epoch'] == released['lifecycle_epoch'] + 1


def test_unbound_bootstrap_reconciliation_rejects_wrong_epoch_and_bound_identity(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    paths = _bootstrap_reconciliation_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(lifecycle, '_bootstrap_process_alive', lambda _value: False)
    marker = json.loads(paths['active'].read_text(encoding='utf-8'))
    marker['lifecycle_epoch'] += 1
    _write(paths['active'], marker)
    with patch.object(openclaw_cli, 'describe_session_identity') as describe:
        wrong_epoch = lifecycle.reconcile_unbound_bootstrap_once('run-1')
    assert wrong_epoch['state'] == 'LEASED'
    describe.assert_not_called()

    marker['lifecycle_epoch'] -= 1
    _write(paths['active'], marker)
    record = lifecycle.load_record('run-1')
    record['expected_session_id'] = 'session-already-bound'
    record['expected_lifecycle_revision'] = 'revision-already-bound'
    lifecycle._write_json(lifecycle._record_path('run-1'), record)
    with patch.object(openclaw_cli, 'describe_session_identity') as describe:
        bound = lifecycle.reconcile_unbound_bootstrap_once('run-1')
    assert bound['state'] == 'LEASED'
    describe.assert_not_called()


def test_delete_timeout_remains_unknown_and_restart_never_blind_retries() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / 'lifecycle'
        with (
            patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
            patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
            patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
        ):
            lifecycle.acquire_run('run-1')
            _bind_legacy_identity('run-1', _snapshot())
            lifecycle.mark_turn_submitted('run-1', 'turn-1')
            record = lifecycle.load_record('run-1')
            record['state'] = 'DELETE_READY'
            record['delete']['request'] = {
                'key': lifecycle.session_key_for_run('run-1'),
                'agentId': lifecycle.AGENT_ID,
                'deleteTranscript': True,
                'expectedSessionId': 'session-1',
                'expectedLifecycleRevision': 'revision-1',
                'expectedSessionUpdatedAt': 123,
            }
            lifecycle._write_json(lifecycle._record_path('run-1'), record)
            lifecycle.begin_delete('run-1')
            unknown = lifecycle.record_delete_error(
                'run-1', RuntimeError('gateway_sessions_delete_outcome_unknown:local_ack_timeout'))
            assert unknown['state'] == 'DELETE_UNKNOWN'
            assert lifecycle.process_all_once()[0]['state'] == 'DELETE_UNKNOWN'
            assert lifecycle.load_record('run-1')['state'] == 'DELETE_UNKNOWN'


def test_unknown_retry_reuses_the_immutable_request_without_rebinding() -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / 'lifecycle'
        with (
            patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
            patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
            patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
        ):
            lifecycle.acquire_run('run-1')
            _bind_legacy_identity('run-1', _snapshot())
            lifecycle.mark_turn_submitted('run-1', 'turn-1')
            record = lifecycle.load_record('run-1')
            immutable_request = {
                'key': lifecycle.session_key_for_run('run-1'),
                'agentId': lifecycle.AGENT_ID,
                'deleteTranscript': True,
                'expectedSessionId': 'session-1',
                'expectedLifecycleRevision': 'revision-1',
                'expectedSessionUpdatedAt': 123,
            }
            record['state'] = 'DELETE_UNKNOWN'
            record['delete'].update({
                'request': immutable_request,
                'attempt': 1,
                'outcome': 'unknown',
                'next_retry_at': time.time() - 1,
            })
            lifecycle._write_json(lifecycle._record_path('run-1'), record)
            with (
                patch.object(openclaw_cli, 'list_session_identities', return_value=[]),
                patch.object(openclaw_cli, 'delete_session', side_effect=RuntimeError('session not found')) as delete,
            ):
                retried = lifecycle.process_run_once('run-1')
            assert retried['state'] == 'DELETE_UNKNOWN'
            assert retried['delete']['attempt'] == 2
            assert retried['delete']['request'] == immutable_request
            delete.assert_called_once_with(
                lifecycle.session_key_for_run('run-1'),
                agent_id=lifecycle.AGENT_ID,
                expected_session_id='session-1',
                expected_lifecycle_revision='revision-1',
                expected_session_updated_at=123,
                delete_transcript=True,
            )


@pytest.mark.parametrize(('prior_attempts', 'expected_delay'), [(0, 30.0), (5, 300.0)])
def test_gateway_unreachable_delete_failure_is_retryable_with_bounded_backoff(
        tmp_path, monkeypatch, prior_attempts, expected_delay) -> None:
    state = tmp_path / 'lifecycle'
    monkeypatch.setattr(lifecycle, 'LIFECYCLE_ROOT', state)
    monkeypatch.setattr(lifecycle, 'LEASE_PATH', state / 'lease.json')
    monkeypatch.setattr(lifecycle, 'LOCK_PATH', state / 'lock')
    monkeypatch.setattr(lifecycle, 'ACTIVE_RUN_PATH', tmp_path / 'active.json')
    monkeypatch.setattr(lifecycle.time, 'time', lambda: 1000.0)
    _prepare_business_durable_turn(tmp_path)
    lifecycle.reconcile_gateway_terminal_receipt('run-1', _gateway_done_snapshot())
    lifecycle.capture_predelete_digest('run-1', [])
    lifecycle.build_delete_request('run-1', _gateway_done_snapshot(updatedAt=789))
    record = lifecycle.load_record('run-1')
    record['delete']['attempt'] = prior_attempts
    lifecycle._write_json(lifecycle._record_path('run-1'), record)
    lifecycle.begin_delete('run-1')

    retryable = lifecycle.record_delete_error(
        'run-1', RuntimeError(
            'gateway_sessions_delete_failed:Gateway not reachable at ws://127.0.0.1:18789 (ETIMEDOUT).'))

    assert retryable['state'] == 'DELETE_RETRYABLE'
    assert retryable['delete']['outcome'] == 'retryable'
    assert retryable['delete']['attempt'] == prior_attempts + 1
    assert retryable['delete']['next_retry_at'] == 1000.0 + expected_delay


def test_coordinator_recovers_legacy_gateway_unreachable_hold_after_gateway_returns(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    state = tmp_path / 'lifecycle'
    active = tmp_path / 'active.json'
    archive = tmp_path / 'official-archive.zst'
    archive.write_bytes(b'official archive')
    monkeypatch.setattr(lifecycle, 'LIFECYCLE_ROOT', state)
    monkeypatch.setattr(lifecycle, 'LEASE_PATH', state / 'lease.json')
    monkeypatch.setattr(lifecycle, 'LOCK_PATH', state / 'lock')
    monkeypatch.setattr(lifecycle, 'ACTIVE_RUN_PATH', active)
    _prepare_business_durable_turn(tmp_path)
    _write(active, {'run_id': 'run-1'})
    lifecycle.reconcile_gateway_terminal_receipt('run-1', _gateway_done_snapshot())
    other = {'key': 'agent:other:main', 'agentId': 'other', 'sessionId': 'other-1'}
    lifecycle.capture_predelete_digest('run-1', [other])
    lifecycle.build_delete_request('run-1', _gateway_done_snapshot(updatedAt=789))
    legacy = lifecycle.load_record('run-1')
    legacy['state'] = 'CLEANUP_FAILED_HELD'
    legacy['delete'].update({
        'attempt': 1,
        'outcome': 'failed',
        'last_error_class': 'RuntimeError',
        'last_error': (
            'gateway_sessions_delete_failed:Gateway not reachable at '
            'ws://127.0.0.1:18789 (ETIMEDOUT).'),
        'next_retry_at': None,
    })
    lifecycle._write_json(lifecycle._record_path('run-1'), legacy)

    with (
        patch.object(openclaw_cli, 'delete_session', return_value={
            'ok': True,
            'key': lifecycle.session_key_for_run('run-1'),
            'deleted': True,
            'archived': [str(archive)],
        }) as delete,
        patch.object(openclaw_cli, 'describe_session_identity', return_value={
            'exists': False,
            'key': lifecycle.session_key_for_run('run-1'),
            'agentId': lifecycle.AGENT_ID,
        }),
        patch.object(openclaw_cli, 'list_session_identities', return_value=[other]),
    ):
        cleaned = lifecycle.process_all_once()[0]

    assert cleaned['state'] == 'CLEANED'
    assert cleaned['verification']['passed'] is True
    assert cleaned['verification']['preservation_baseline_used'] is True
    assert cleaned['verification']['preservation_files_unchanged_after_delete'] is True
    assert cleaned['verification']['preservation_other_sessions_unchanged_after_delete'] is True
    assert cleaned['delete']['attempt'] == 2
    assert cleaned['delete']['recovery_history'][-1]['reason'] == 'legacy_transient_gateway_delete_failure'
    assert not active.exists()
    delete.assert_called_once()


def test_coordinator_recovers_persisted_cas_hold_after_prior_transport_failure(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    state = tmp_path / 'lifecycle'
    active = tmp_path / 'active.json'
    archive = tmp_path / 'official-archive.zst'
    archive.write_bytes(b'official archive')
    monkeypatch.setattr(lifecycle, 'LIFECYCLE_ROOT', state)
    monkeypatch.setattr(lifecycle, 'LEASE_PATH', state / 'lease.json')
    monkeypatch.setattr(lifecycle, 'LOCK_PATH', state / 'lock')
    monkeypatch.setattr(lifecycle, 'ACTIVE_RUN_PATH', active)
    _prepare_business_durable_turn(tmp_path)
    _write(active, {'run_id': 'run-1'})
    lifecycle.reconcile_gateway_terminal_receipt('run-1', _gateway_done_snapshot())
    other = {'key': 'agent:other:main', 'agentId': 'other', 'sessionId': 'other-1'}
    lifecycle.capture_predelete_digest('run-1', [other])
    lifecycle.build_delete_request('run-1', _gateway_done_snapshot(updatedAt=789))
    held = lifecycle.load_record('run-1')
    held['state'] = 'IDENTITY_MISMATCH_HELD'
    held['delete'].update({
        'attempt': 2,
        'outcome': 'identity_mismatch',
        'last_error_class': 'RuntimeError',
        'last_error': (
            'gateway_sessions_delete_failed:Session '
            'agent:qqmanageragent:arsenal-catalog-update-v2 changed before deletion. Retry.'),
        'next_retry_at': None,
    })
    lifecycle._write_json(lifecycle._record_path('run-1'), held)

    with (
        patch.object(openclaw_cli, 'describe_session_identity', side_effect=[
            _gateway_done_snapshot(updatedAt=999),
            {'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID},
        ]),
        patch.object(openclaw_cli, 'delete_session', return_value={
            'ok': True,
            'key': lifecycle.session_key_for_run('run-1'),
            'deleted': True,
            'archived': [str(archive)],
        }) as delete,
        patch.object(openclaw_cli, 'list_session_identities', return_value=[other]),
    ):
        cleaned = lifecycle.process_all_once()[0]

    assert cleaned['state'] == 'CLEANED'
    assert cleaned['verification']['passed'] is True
    assert cleaned['verification']['preservation_baseline_used'] is True
    assert cleaned['delete']['attempt'] == 3
    assert cleaned['delete']['fence_refresh_attempts'] == 1
    assert cleaned['delete']['fence_refresh_history'][-1]['request']['expectedSessionUpdatedAt'] == 789
    assert cleaned['delete']['request']['expectedSessionUpdatedAt'] == 999
    assert not active.exists()
    delete.assert_called_once_with(
        lifecycle.session_key_for_run('run-1'),
        agent_id=lifecycle.AGENT_ID,
        expected_session_id='session-1',
        expected_lifecycle_revision='revision-1',
        expected_session_updated_at=999,
        delete_transcript=True,
    )


def test_changed_timestamp_cas_rebuilds_once_after_exact_terminal_readback(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    state = tmp_path / 'lifecycle'
    archive = tmp_path / 'official-archive.zst'
    archive.write_bytes(b'official archive')
    monkeypatch.setattr(lifecycle, 'LIFECYCLE_ROOT', state)
    monkeypatch.setattr(lifecycle, 'LEASE_PATH', state / 'lease.json')
    monkeypatch.setattr(lifecycle, 'LOCK_PATH', state / 'lock')
    _prepare_business_durable_turn(tmp_path)
    phase = {'deleted': False}
    delete_calls: list[dict] = []

    def describe(*_args, **_kwargs):
        if phase['deleted']:
            return {'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID}
        if delete_calls:
            return _gateway_done_snapshot(updatedAt=456)
        return _gateway_done_snapshot(updatedAt=123)

    def delete(*_args, **kwargs):
        delete_calls.append(kwargs)
        if len(delete_calls) == 1:
            raise RuntimeError('gateway_sessions_delete_failed: session changed before deletion')
        phase['deleted'] = True
        return {'ok': True, 'deleted': True, 'key': lifecycle.session_key_for_run('run-1'), 'archived': [str(archive)]}

    monkeypatch.setattr(openclaw_cli, 'describe_session_identity', describe)
    monkeypatch.setattr(openclaw_cli, 'list_session_identities', lambda **_kwargs: [])
    monkeypatch.setattr(openclaw_cli, 'delete_session', delete)
    result = lifecycle.process_run_once('run-1')

    assert result['state'] == 'CLEANED'
    assert [call['expected_session_updated_at'] for call in delete_calls] == [123, 456]
    history = result['delete']['fence_refresh_history']
    assert len(history) == 1
    assert history[0]['request']['expectedSessionUpdatedAt'] == 123
    assert history[0]['read_back']['updatedAt'] == 456
    assert result['delete']['fence_refresh_attempts'] == 1


@pytest.mark.parametrize('changes', [
    {'sessionId': 'replacement'},
    {'lifecycleRevision': 'replacement-revision'},
    {'lastRunId': 'foreign-turn'},
    {'endedAt': 999},
    {'abortedLastRun': True},
    {'hasActiveRun': True, 'activeRunIds': ['turn-1']},
    {'activeWriterRunId': 'foreign-turn'},
    {'updatedAt': 123},
])
def test_changed_timestamp_cas_readback_rejects_any_non_timestamp_drift(tmp_path, monkeypatch, changes) -> None:
    state = tmp_path / 'lifecycle'
    monkeypatch.setattr(lifecycle, 'LIFECYCLE_ROOT', state)
    monkeypatch.setattr(lifecycle, 'LEASE_PATH', state / 'lease.json')
    monkeypatch.setattr(lifecycle, 'LOCK_PATH', state / 'lock')
    _prepare_business_durable_turn(tmp_path)
    original = _gateway_done_snapshot(updatedAt=123)
    lifecycle.reconcile_gateway_terminal_receipt('run-1', original)
    lifecycle.capture_predelete_digest('run-1', [])
    lifecycle.build_delete_request('run-1', original)
    lifecycle.begin_delete('run-1')
    held = lifecycle.record_delete_error(
        'run-1', RuntimeError('gateway_sessions_delete_failed: session changed before deletion'))
    assert held['state'] == 'IDENTITY_MISMATCH_HELD'
    rejected = lifecycle._refresh_delete_request_after_cas_rejection(
        'run-1', {**_gateway_done_snapshot(updatedAt=456), **changes})
    assert rejected is None
    record = lifecycle.load_record('run-1')
    assert record['state'] == 'IDENTITY_MISMATCH_HELD'
    assert record['delete']['request']['expectedSessionUpdatedAt'] == 123
    assert record['delete']['fence_refresh_attempts'] == 0


def test_changed_timestamp_cas_refresh_is_bounded_and_unknown_results_never_refresh(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    monkeypatch.setattr(lifecycle, 'LIFECYCLE_ROOT', state)
    monkeypatch.setattr(lifecycle, 'LEASE_PATH', state / 'lease.json')
    monkeypatch.setattr(lifecycle, 'LOCK_PATH', state / 'lock')
    _prepare_business_durable_turn(tmp_path)
    original = _gateway_done_snapshot(updatedAt=123)
    lifecycle.reconcile_gateway_terminal_receipt('run-1', original)
    lifecycle.capture_predelete_digest('run-1', [])
    lifecycle.build_delete_request('run-1', original)
    lifecycle.begin_delete('run-1')
    lifecycle.record_delete_error(
        'run-1', RuntimeError('gateway_sessions_delete_failed: session changed before deletion'))
    record = lifecycle.load_record('run-1')
    record['delete']['attempt'] = 2
    lifecycle._write_json(lifecycle._record_path('run-1'), record)
    refreshed = lifecycle._refresh_delete_request_after_cas_rejection(
        'run-1', _gateway_done_snapshot(updatedAt=456))
    assert refreshed is not None
    assert refreshed['state'] == 'DELETE_READY'
    assert refreshed['delete']['fence_refresh_attempts'] == 1
    lifecycle.begin_delete('run-1')
    lifecycle.record_delete_error(
        'run-1', RuntimeError('gateway_sessions_delete_failed: session changed before deletion'))
    assert lifecycle._refresh_delete_request_after_cas_rejection(
        'run-1', _gateway_done_snapshot(updatedAt=789)) is None
    assert lifecycle.load_record('run-1')['state'] == 'IDENTITY_MISMATCH_HELD'

    # A lost or unknown response has no explicit CAS rejection and is never
    # eligible for the fresh read-back path.
    record = lifecycle.load_record('run-1')
    record['state'] = 'DELETE_IN_FLIGHT'
    record['delete']['attempt'] = 1
    lifecycle._write_json(lifecycle._record_path('run-1'), record)
    lifecycle.record_delete_error('run-1', RuntimeError('gateway_sessions_delete_outcome_unknown: timeout'))
    assert lifecycle._refresh_delete_request_after_cas_rejection('run-1', _gateway_done_snapshot(updatedAt=789)) is None
    assert lifecycle.load_record('run-1')['state'] == 'DELETE_UNKNOWN'


def test_changed_timestamp_cas_readback_failure_keeps_the_original_hold(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    state = tmp_path / 'lifecycle'
    monkeypatch.setattr(lifecycle, 'LIFECYCLE_ROOT', state)
    monkeypatch.setattr(lifecycle, 'LEASE_PATH', state / 'lease.json')
    monkeypatch.setattr(lifecycle, 'LOCK_PATH', state / 'lock')
    _prepare_business_durable_turn(tmp_path)
    describes = 0

    def describe(*_args, **_kwargs):
        nonlocal describes
        describes += 1
        if describes == 1:
            return _gateway_done_snapshot(updatedAt=123)
        raise RuntimeError('gateway_sessions_describe_failed: timeout')

    monkeypatch.setattr(openclaw_cli, 'describe_session_identity', describe)
    monkeypatch.setattr(openclaw_cli, 'list_session_identities', lambda **_kwargs: [])
    with patch.object(
        openclaw_cli, 'delete_session',
        side_effect=RuntimeError('gateway_sessions_delete_failed: session changed before deletion'),
    ) as delete:
        held = lifecycle.process_run_once('run-1')
    assert held['state'] == 'IDENTITY_MISMATCH_HELD'
    assert held['delete']['request']['expectedSessionUpdatedAt'] == 123
    assert held['delete']['fence_refresh_attempts'] == 0
    delete.assert_called_once()


def test_operator_can_reverify_only_a_held_explicit_cas_rejection(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    state = tmp_path / 'lifecycle'
    monkeypatch.setattr(lifecycle, 'LIFECYCLE_ROOT', state)
    monkeypatch.setattr(lifecycle, 'LEASE_PATH', state / 'lease.json')
    monkeypatch.setattr(lifecycle, 'LOCK_PATH', state / 'lock')
    _prepare_business_durable_turn(tmp_path)
    original = _gateway_done_snapshot(updatedAt=123)
    lifecycle.reconcile_gateway_terminal_receipt('run-1', original)
    lifecycle.capture_predelete_digest('run-1', [])
    lifecycle.build_delete_request('run-1', original)
    lifecycle.begin_delete('run-1')
    lifecycle.record_delete_error(
        'run-1', RuntimeError('gateway_sessions_delete_failed: session changed before deletion'))
    record = lifecycle.load_record('run-1')
    record['operator_user_id'] = 'master'
    lifecycle._write_json(lifecycle._record_path('run-1'), record)
    monkeypatch.setattr(openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: _gateway_done_snapshot(updatedAt=456))
    monkeypatch.setattr(openclaw_cli, 'list_session_identities', lambda **_kwargs: [])

    refreshed = lifecycle.reverify_changed_cas_rejection(
        'run-1', operator_user_id='master', reason='one-run CAS fence approval')
    assert refreshed['state'] == 'DELETE_READY'
    approval = refreshed['delete']['fence_refresh_history'][0]['operator_approval']
    assert approval['operator_user_id'] == 'master'
    assert approval['reason'] == 'one-run CAS fence approval'


def test_operator_reverify_cleans_failed_air_model_final_cas_hold_and_releases_lease(
        tmp_path, monkeypatch) -> None:
    from plugins.arsenal import arsenal_catalog
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    status = artifacts / 'runner_status.json'
    catalog = tmp_path / 'shop_front.json'
    archive = tmp_path / 'session-1.jsonl.deleted.zst'
    other = {'key': 'agent:other:main', 'agentId': 'other', 'sessionId': 'other-1'}
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': tmp_path / 'active.json',
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    monkeypatch.setattr(arsenal_catalog, 'SHOP_FRONT_PATH', catalog)
    _write(status, {'terminal': True, 'run_id': 'run-1', 'status': 'aborted'})
    _write(catalog, {'products': ['unchanged']})
    archive.write_bytes(b'official archive')
    _write(lifecycle.ACTIVE_RUN_PATH, {'run_id': 'run-1'})
    lifecycle.acquire_run('run-1', artifact_root=artifacts, operator_user_id='master')
    _bind_legacy_identity('run-1', _snapshot())
    lifecycle.mark_turn_submitted('run-1', 'turn-1')
    lifecycle.mark_model_final_observed('turn-1', model_output_id='air-output-1')
    lifecycle.hold_run('run-1', reason='terminal business failure', state='BUSINESS_FAILED')
    original = _gateway_done_snapshot(updatedAt=123, activeWriterRunId='')
    lifecycle.capture_predelete_digest('run-1', [other])
    lifecycle.build_delete_request('run-1', original)
    lifecycle.begin_delete('run-1')
    lifecycle.record_delete_error(
        'run-1', RuntimeError('gateway_sessions_delete_failed: session changed before deletion'))

    current = _gateway_done_snapshot(updatedAt=456, activeWriterRunId='')
    deleted = {'value': False}

    def describe(*_args, **_kwargs):
        if deleted['value']:
            return {'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID}
        return current

    def delete(*_args, **kwargs):
        assert kwargs['expected_session_updated_at'] == 456
        deleted['value'] = True
        return {
            'ok': True, 'deleted': True, 'key': lifecycle.session_key_for_run('run-1'),
            'archived': [str(archive)],
        }

    monkeypatch.setattr(openclaw_cli, 'describe_session_identity', describe)
    monkeypatch.setattr(openclaw_cli, 'list_session_identities', lambda **_kwargs: [other])
    monkeypatch.setattr(openclaw_cli, 'delete_session', delete)

    refreshed = lifecycle.reverify_changed_cas_rejection(
        'run-1', operator_user_id='master', reason='release exact failed AIR model-final run')
    assert refreshed['state'] == 'DELETE_READY'
    assert refreshed['delete']['terminal_fence']['source'] == 'air_model_final_plus_official_snapshot'

    cleaned = lifecycle.process_run_once('run-1')
    assert cleaned['state'] == 'CLEANED'
    assert cleaned['verification']['passed'] is True
    assert lifecycle.load_lease()['released_at'] is not None
    assert not lifecycle.ACTIVE_RUN_PATH.exists()


@pytest.mark.parametrize('tampered', ['final_apply', 'logout'])
def test_operator_cas_reverify_rejects_preexisting_immutable_business_tamper(tmp_path, monkeypatch, tampered) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    state = tmp_path / 'lifecycle'
    monkeypatch.setattr(lifecycle, 'LIFECYCLE_ROOT', state)
    monkeypatch.setattr(lifecycle, 'LEASE_PATH', state / 'lease.json')
    monkeypatch.setattr(lifecycle, 'LOCK_PATH', state / 'lock')
    _prepare_business_durable_turn(tmp_path)
    original = _gateway_done_snapshot(updatedAt=123)
    lifecycle.reconcile_gateway_terminal_receipt('run-1', original)
    lifecycle.capture_predelete_digest('run-1', [])
    lifecycle.build_delete_request('run-1', original)
    lifecycle.begin_delete('run-1')
    lifecycle.record_delete_error(
        'run-1', RuntimeError('gateway_sessions_delete_failed: session changed before deletion'))
    record = lifecycle.load_record('run-1')
    record['operator_user_id'] = 'master'
    lifecycle._write_json(lifecycle._record_path('run-1'), record)
    if tampered == 'final_apply':
        _write(Path(record['business']['final_apply_path']), {'ok': True, 'added_skus': ['tampered']})
    else:
        _write(Path(record['business']['logout_evidence_path']), {'terminal': False, 'run_id': 'run-1'})
    with patch.object(openclaw_cli, 'delete_session', side_effect=AssertionError('reverify must not delete')) as delete:
        with pytest.raises(lifecycle.LifecycleInvariantError, match='cas_refresh_business_evidence_changed'):
            lifecycle.reverify_changed_cas_rejection(
                'run-1', operator_user_id='master', reason='must reject stale evidence')
    delete.assert_not_called()
    assert lifecycle.load_record('run-1')['state'] == 'IDENTITY_MISMATCH_HELD'


def _authorized_cas_preservation_window(tmp_path: Path, monkeypatch):
    from plugins.arsenal import arsenal_catalog, arsenal_catalog_update_recording
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    state = tmp_path / 'lifecycle'
    catalog = tmp_path / 'catalog.json'
    archive = tmp_path / 'official-archive.zst'
    catalog_before = {'products': [{'sku': 'keep'}, {'sku': 'expired'}]}
    catalog_after = {'products': [{'sku': 'keep'}]}
    _write(catalog, catalog_before)
    archive.write_bytes(b'official archive')
    monkeypatch.setattr(lifecycle, 'LIFECYCLE_ROOT', state)
    monkeypatch.setattr(lifecycle, 'LEASE_PATH', state / 'lease.json')
    monkeypatch.setattr(lifecycle, 'LOCK_PATH', state / 'lock')
    monkeypatch.setattr(arsenal_catalog, 'SHOP_FRONT_PATH', catalog)
    monkeypatch.setattr(arsenal_catalog_update_recording, 'RUNS_ROOT', tmp_path / 'recorded-runs')
    _prepare_business_durable_turn(tmp_path)
    record = lifecycle.load_record('run-1')
    record['operator_user_id'] = 'master'
    record['business']['product_ledger_path'] = str(catalog)
    record['business']['product_ledger_sha256_after'] = lifecycle._file_sha256(catalog)
    lifecycle._write_json(lifecycle._record_path('run-1'), record)
    original = _gateway_done_snapshot(updatedAt=123)
    lifecycle.reconcile_gateway_terminal_receipt('run-1', original)
    old_rows = [{'key': 'agent:other:old', 'agentId': 'other', 'sessionId': 'old'}]
    lifecycle.capture_predelete_digest('run-1', old_rows)
    lifecycle.build_delete_request('run-1', original)
    lifecycle.begin_delete('run-1')
    lifecycle.record_delete_error(
        'run-1', RuntimeError('gateway_sessions_delete_failed: session changed before deletion'))
    # This represents a legitimate expiry sweep during the manual hold: the
    # original hash remains historical evidence, but is no longer the current
    # delete-window preservation baseline.
    _write(catalog, catalog_after)
    recorded_products = arsenal_catalog_update_recording.RUNS_ROOT / 'run-1' / 'recorded_products.json'
    _write(recorded_products, {'records': [{'sku': 'recorded'}]})
    current_rows = [{'key': 'agent:other:new', 'agentId': 'other', 'sessionId': 'new'}]
    monkeypatch.setattr(openclaw_cli, 'describe_session_identity', lambda *_args, **_kwargs: _gateway_done_snapshot(updatedAt=456))
    monkeypatch.setattr(openclaw_cli, 'list_session_identities', lambda **_kwargs: current_rows)
    refreshed = lifecycle.reverify_changed_cas_rejection(
        'run-1', operator_user_id='master', reason='authorized after manual hold')
    return {
        'catalog': catalog,
        'archive': archive,
        'rows': current_rows,
        'record': refreshed,
        'recorded_products': recorded_products,
        'original_catalog_hash': lifecycle._file_sha256(catalog) != refreshed['business']['product_ledger_sha256_after'],
    }


def test_authorized_cas_window_preserves_current_state_without_erasing_historical_drift(tmp_path, monkeypatch) -> None:
    fixture = _authorized_cas_preservation_window(tmp_path, monkeypatch)
    assert fixture['original_catalog_hash'] is True
    baseline = fixture['record']['delete']['preservation_baseline']
    assert baseline['historical']['business_facts_at_capture']['ledger_unchanged'] is False
    assert baseline['files']['catalog']['sha256'] == lifecycle._file_sha256(fixture['catalog'])
    assert baseline['historical']['other_session_identity_digest_before'] != baseline['other_session_identity_digest_before']

    lifecycle.begin_delete('run-1')
    lifecycle.record_delete_success('run-1', {
        'ok': True, 'deleted': True, 'key': lifecycle.session_key_for_run('run-1'), 'archived': [str(fixture['archive'])],
    })
    cleaned = lifecycle.validate_and_clean(
        'run-1', target_snapshot={'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID},
        rows=fixture['rows'])
    assert cleaned['state'] == 'CLEANED'
    assert cleaned['verification']['product_ledger_unchanged_after_delete'] is False
    assert cleaned['verification']['preservation_baseline_used'] is True
    assert cleaned['verification']['preservation_files_unchanged_after_delete'] is True
    assert cleaned['verification']['preservation_other_sessions_unchanged_after_delete'] is True


@pytest.mark.parametrize('during_delete', ['catalog', 'recorded_products', 'other_session', 'final_apply', 'logout'])
def test_authorized_cas_window_holds_when_any_preserved_fact_changes(tmp_path, monkeypatch, during_delete) -> None:
    fixture = _authorized_cas_preservation_window(tmp_path, monkeypatch)
    record = lifecycle.load_record('run-1')
    if during_delete == 'catalog':
        _write(fixture['catalog'], {'products': [{'sku': 'changed-during-delete'}]})
    elif during_delete == 'recorded_products':
        _write(fixture['recorded_products'], {'records': [{'sku': 'changed-during-delete'}]})
    elif during_delete == 'final_apply':
        _write(Path(record['business']['final_apply_path']), {'ok': True, 'added_skus': ['tampered']})
    elif during_delete == 'logout':
        _write(Path(record['business']['logout_evidence_path']), {'terminal': False, 'run_id': 'run-1'})
    rows = fixture['rows'] if during_delete != 'other_session' else [
        {'key': 'agent:other:new', 'agentId': 'other', 'sessionId': 'replacement'},
    ]
    lifecycle.begin_delete('run-1')
    lifecycle.record_delete_success('run-1', {
        'ok': True, 'deleted': True, 'key': lifecycle.session_key_for_run('run-1'), 'archived': [str(fixture['archive'])],
    })
    held = lifecycle.validate_and_clean(
        'run-1', target_snapshot={'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID},
        rows=rows)
    assert held['state'] == 'CLEANUP_FAILED_HELD'
    assert held['verification']['preservation_baseline_used'] is True


@pytest.mark.parametrize('terminal_status,writer', [('idle', ''), ('done', ''), ('done', 'turn-1')])
def test_coordinator_happy_path_cleans_only_after_one_final_validation(terminal_status, writer) -> None:
    from plugins.arsenal import arsenal_catalog_update_runner as runner
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    # Check the real module relationship before substituting isolated paths.
    assert runner.ACTIVE_RUN_PATH is lifecycle.ACTIVE_RUN_PATH
    assert runner.ACTIVE_RUN_PATH == lifecycle.get_state_root() / 'merit' / 'arsenal_catalog_update' / 'active_run.json'
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / 'lifecycle'
        artifacts = root / 'artifacts' / 'run-1'
        final_apply = artifacts / 'final_apply.json'
        ledger = artifacts / 'shop_front.json'
        notice = artifacts / 'launch_notice_delivery.json'
        status = artifacts / 'runner_status.json'
        archive = artifacts / 'session-1.jsonl.deleted.zst'
        active = root / 'active_run.json'
        _write(final_apply, {'ok': True, 'added_skus': ['sku-1']})
        _write(ledger, {'products': [{'sku': 'sku-1'}]})
        _write(notice, {'pending_approval': True, 'run_id': 'run-1'})
        _write(status, {'terminal': True, 'verified_logout': True})
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_bytes(b'zstd-archive')
        _write(active, {'run_id': 'run-1'})
        rows = [
            {'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID, 'sessionId': 'session-1'},
            {'key': 'agent:other:session', 'agentId': 'other', 'sessionId': 'other-1'},
        ]
        with (
            patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
            patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
            patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
            patch.object(lifecycle, 'ACTIVE_RUN_PATH', active),
            patch.object(runner, 'ACTIVE_RUN_PATH', active),
        ):
            assert runner.active_run_id() == 'run-1'
            lifecycle.acquire_run('run-1', artifact_root=artifacts)
            _bind_legacy_identity('run-1', _snapshot())
            lifecycle.mark_turn_submitted('run-1', 'turn-1')
            lifecycle.mark_business_durable(
                'run-1', final_apply_path=final_apply, product_ledger_path=ledger,
                notice_path=notice, notice_state='pending', logout_evidence_path=status,
            )
            lifecycle.mark_model_final_observed('turn-1', model_output_id='output-1')
            _write(notice, {'run_id': 'run-1', 'status': 'sent', 'sent': True})
            with (
                patch.object(openclaw_cli, 'describe_session_identity', side_effect=[
                    {**_snapshot(updated_at=456), 'status': terminal_status, 'activeWriterRunId': writer},
                    {'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID},
                ]),
                patch.object(openclaw_cli, 'list_session_identities', side_effect=[rows, [rows[1]]]),
                patch.object(openclaw_cli, 'delete_session', return_value={
                    'ok': True, 'key': lifecycle.session_key_for_run('run-1'), 'deleted': True,
                    'archived': [str(archive)],
                }) as delete,
            ):
                cleaned = lifecycle.process_run_once('run-1')

            assert cleaned['state'] == 'CLEANED'
            assert cleaned['verification']['passed'] is True
            assert cleaned['verification']['notice_state_after_delete'] == 'sent'
            assert not active.exists()
            assert runner.active_run_id() == ''
            assert lifecycle.acquire_run('run-2')['state'] == 'LEASED'
            delete.assert_called_once_with(
                lifecycle.session_key_for_run('run-1'),
                agent_id=lifecycle.AGENT_ID,
                expected_session_id='session-1',
                expected_lifecycle_revision='revision-1',
                expected_session_updated_at=456,
                delete_transcript=True,
            )


@pytest.mark.parametrize('stable_other', [True, False])
def test_coordinator_allows_concurrent_unrelated_session_addition(stable_other) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / 'lifecycle'
        artifacts = root / 'artifacts'
        final_apply = artifacts / 'final_apply.json'
        ledger = artifacts / 'shop_front.json'
        notice = artifacts / 'launch_notice_delivery.json'
        status = artifacts / 'runner_status.json'
        archive = artifacts / 'session.deleted.zst'
        active = root / 'active_run.json'
        _write(final_apply, {'ok': True})
        _write(ledger, {'products': []})
        _write(notice, {'run_id': 'run-1', 'status': 'sent', 'sent': True})
        _write(status, {'terminal': True, 'verified_logout': True})
        _write(active, {'run_id': 'run-1'})
        archive.write_bytes(b'official archive')
        target_row = {'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID, 'sessionId': 'session-1'}
        stable_row = {'key': 'agent:other:stable', 'agentId': 'other', 'sessionId': 'other-1'}
        new_row = {'key': 'agent:other:new', 'agentId': 'other', 'sessionId': 'other-2'}
        before = [target_row, stable_row] if stable_other else [target_row]
        after = [stable_row, new_row] if stable_other else [new_row]
        with (
            patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
            patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
            patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
            patch.object(lifecycle, 'ACTIVE_RUN_PATH', active),
        ):
            lifecycle.acquire_run('run-1', artifact_root=artifacts)
            _bind_legacy_identity('run-1', _snapshot())
            lifecycle.mark_turn_submitted('run-1', 'turn-1')
            lifecycle.mark_business_durable(
                'run-1', final_apply_path=final_apply, product_ledger_path=ledger,
                notice_path=notice, notice_state='sent', logout_evidence_path=status,
            )
            lifecycle.mark_model_final_observed('turn-1', model_output_id='output-1')
            with (
                patch.object(openclaw_cli, 'describe_session_identity', side_effect=[
                    _snapshot(updated_at=456),
                    {'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID},
                ]),
                patch.object(openclaw_cli, 'list_session_identities', side_effect=[before, after]),
                patch.object(openclaw_cli, 'delete_session', return_value={
                    'ok': True, 'key': lifecycle.session_key_for_run('run-1'), 'deleted': True,
                    'archived': [str(archive)],
                }),
            ):
                cleaned = lifecycle.process_run_once('run-1')
        assert cleaned['state'] == 'CLEANED'
        assert cleaned['verification']['other_sessions_preserved_after_delete'] is True
        assert cleaned['verification']['other_session_identity_digest_before'] != cleaned['verification']['other_session_identity_digest_after']
        assert not active.exists()


def test_operator_revalidates_legacy_success_hold_without_second_delete() -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / 'lifecycle'
        artifacts = root / 'artifacts'
        final_apply = artifacts / 'final_apply.json'
        ledger = artifacts / 'shop_front.json'
        notice = artifacts / 'launch_notice_delivery.json'
        status = artifacts / 'runner_status.json'
        archive = artifacts / 'session.deleted.zst'
        active = root / 'active_run.json'
        _write(final_apply, {'ok': True})
        _write(ledger, {'products': []})
        _write(notice, {'run_id': 'run-1', 'status': 'sent', 'sent': True})
        _write(status, {'terminal': True, 'verified_logout': True})
        _write(active, {'run_id': 'run-1'})
        archive.write_bytes(b'official archive')
        before = [{'key': 'agent:other:old', 'agentId': 'other', 'sessionId': 'other-1'}]
        after = [{'key': 'agent:other:new', 'agentId': 'other', 'sessionId': 'other-2'}]
        with (
            patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
            patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
            patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
            patch.object(lifecycle, 'ACTIVE_RUN_PATH', active),
        ):
            lifecycle.acquire_run('run-1', artifact_root=artifacts, operator_user_id='master')
            _bind_legacy_identity('run-1', _snapshot())
            lifecycle.mark_turn_submitted('run-1', 'turn-1')
            lifecycle.mark_business_durable(
                'run-1', final_apply_path=final_apply, product_ledger_path=ledger,
                notice_path=notice, notice_state='sent', logout_evidence_path=status,
            )
            lifecycle.mark_model_final_observed('turn-1', model_output_id='output-1')
            lifecycle.capture_predelete_digest('run-1', before)
            record = lifecycle.load_record('run-1')
            record['verification'].pop('other_session_identity_fingerprints_before', None)
            lifecycle._write_json(lifecycle._record_path('run-1'), record)
            lifecycle.build_delete_request('run-1', _snapshot(updated_at=456))
            lifecycle.begin_delete('run-1')
            lifecycle.record_delete_success('run-1', {
                'ok': True, 'key': lifecycle.session_key_for_run('run-1'), 'deleted': True,
                'archived': [str(archive)],
            })
            held = lifecycle.validate_and_clean(
                'run-1',
                target_snapshot={'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID},
                rows=after,
            )
            assert held['state'] == 'CLEANUP_FAILED_HELD'
            with (
                patch.object(openclaw_cli, 'describe_session_identity', return_value={
                    'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID,
                }),
                patch.object(openclaw_cli, 'list_session_identities', return_value=after),
                patch.object(openclaw_cli, 'delete_session') as delete,
            ):
                cleaned = lifecycle.revalidate_successful_cleanup_hold(
                    'run-1', operator_user_id='master', reason='legacy digest false positive')
        assert cleaned['state'] == 'CLEANED'
        assert cleaned['verification']['legacy_other_session_drift_accepted'] is True
        assert cleaned['cleanup_revalidation']['delete_reissued'] is False
        assert not active.exists()
        delete.assert_not_called()


def test_failed_notice_snapshot_accepts_safe_preview_retry_progress(tmp_path) -> None:
    final_apply = tmp_path / 'final_apply.json'
    ledger = tmp_path / 'shop_front.json'
    notice = tmp_path / 'launch_notice_delivery.json'
    status = tmp_path / 'runner_status.json'
    _write(final_apply, {'ok': True})
    _write(ledger, {'products': []})
    _write(notice, {'run_id': 'run-1', 'status': 'pending', 'pending_approval': True})
    _write(status, {'terminal': True, 'run_id': 'run-1', 'verified_logout': True})
    record = {
        'arsenal_run_id': 'run-1',
        'business': {
            'catalog_applied': True,
            'product_ledger_path': str(ledger),
            'product_ledger_sha256_after': lifecycle._file_sha256(ledger),
            'final_apply_path': str(final_apply),
            'final_apply_sha256': lifecycle._file_sha256(final_apply),
            'logout_verified': True,
            'logout_evidence_path': str(status),
            'notice_persisted': True,
            'notice_path': str(notice),
            'notice_state': 'failed',
        },
    }

    facts = lifecycle._manual_business_facts(record)

    assert facts['notice_state_after'] == 'pending'
    assert facts['notice_resumable'] is True


def test_failed_terminal_auto_cleans_after_final_delivery(tmp_path, monkeypatch) -> None:
    from plugins.arsenal import arsenal_catalog
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    status = artifacts / 'runner_status.json'
    archive = artifacts / 'session-1.jsonl.deleted.zst'
    active = tmp_path / 'active.json'
    catalog = tmp_path / 'catalog.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': active,
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    monkeypatch.setattr(arsenal_catalog, 'SHOP_FRONT_PATH', catalog)
    _write(status, {'terminal': True, 'run_id': 'run-1', 'status': 'aborted'})
    _write(catalog, {'products': ['unchanged']})
    _write(active, {'run_id': 'run-1'})
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(b'official archive')

    lifecycle.acquire_run('run-1', artifact_root=artifacts)
    _bind_legacy_identity('run-1', _snapshot())
    lifecycle.mark_turn_submitted('run-1', 'turn-1')
    lifecycle.hold_run('run-1', reason='model aborted scan', state='BUSINESS_FAILED')
    lifecycle.mark_model_final_observed('turn-1', model_output_id='output-1')

    rows = [
        {'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID, 'sessionId': 'session-1'},
        {'key': 'agent:other:session', 'agentId': 'other', 'sessionId': 'other-1'},
    ]
    with (
        patch.object(openclaw_cli, 'describe_session_identity', side_effect=[
            _snapshot(updated_at=456),
            {'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID},
        ]),
        patch.object(openclaw_cli, 'list_session_identities', side_effect=[rows, [rows[1]]]),
        patch.object(openclaw_cli, 'delete_session', return_value={
            'ok': True,
            'key': lifecycle.session_key_for_run('run-1'),
            'deleted': True,
            'archived': [str(archive)],
        }) as delete,
    ):
        cleaned = lifecycle.process_all_once()[0]

    assert cleaned['state'] == 'CLEANED'
    assert cleaned['business']['catalog_applied'] is False
    assert cleaned['failure_reason'] == 'model aborted scan'
    assert cleaned['verification']['failure_evidence_unchanged'] is True
    assert cleaned['verification']['passed'] is True
    assert not active.exists()
    delete.assert_called_once_with(
        lifecycle.session_key_for_run('run-1'),
        agent_id=lifecycle.AGENT_ID,
        expected_session_id='session-1',
        expected_lifecycle_revision='revision-1',
        expected_session_updated_at=456,
        delete_transcript=True,
    )


def test_failed_terminal_auto_cleans_from_gateway_done_without_final_text(tmp_path, monkeypatch) -> None:
    from plugins.arsenal import arsenal_catalog
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    status = artifacts / 'runner_status.json'
    archive = artifacts / 'session-1.jsonl.deleted.zst'
    active = tmp_path / 'active.json'
    catalog = tmp_path / 'catalog.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': active,
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    monkeypatch.setattr(arsenal_catalog, 'SHOP_FRONT_PATH', catalog)
    _write(status, {'terminal': True, 'run_id': 'run-1', 'status': 'aborted_by_qqma'})
    _write(catalog, {'products': ['unchanged']})
    _write(active, {'run_id': 'run-1'})
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(b'official archive')
    lifecycle.acquire_run('run-1', artifact_root=artifacts)
    _bind_legacy_identity('run-1', _snapshot())
    lifecycle.mark_turn_submitted('run-1', 'turn-1')
    lifecycle.hold_run('run-1', reason='model aborted scan', state='BUSINESS_FAILED')

    rows = [
        {'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID, 'sessionId': 'session-1'},
        {'key': 'agent:other:session', 'agentId': 'other', 'sessionId': 'other-1'},
    ]
    with (
        patch.object(openclaw_cli, 'describe_session_identity', side_effect=[
            _gateway_done_snapshot(updatedAt=456),
            {'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID},
        ]),
        patch.object(openclaw_cli, 'list_session_identities', side_effect=[rows, [rows[1]]]),
        patch.object(openclaw_cli, 'delete_session', return_value={
            'ok': True,
            'key': lifecycle.session_key_for_run('run-1'),
            'deleted': True,
            'archived': [str(archive)],
        }) as delete,
    ):
        cleaned = lifecycle.process_all_once()[0]

    assert cleaned['state'] == 'CLEANED'
    assert cleaned['turn']['completion_receipt']['status'] == 'done'
    assert cleaned['business']['catalog_applied'] is False
    assert cleaned['failure_reason'] == 'model aborted scan'
    assert cleaned['verification']['failure_evidence_unchanged'] is True
    assert cleaned['verification']['passed'] is True
    assert lifecycle.load_lease()['released_at'] is not None
    assert not active.exists()
    delete.assert_called_once_with(
        lifecycle.session_key_for_run('run-1'),
        agent_id=lifecycle.AGENT_ID,
        expected_session_id='session-1',
        expected_lifecycle_revision='revision-1',
        expected_session_updated_at=456,
        delete_transcript=True,
    )


def test_coordinator_detects_outputless_gateway_failure_and_uses_existing_cleanup_path(tmp_path, monkeypatch) -> None:
    from plugins.arsenal import arsenal_catalog
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    status = artifacts / 'runner_status.json'
    archive = artifacts / 'session-1.jsonl.deleted.zst'
    active = tmp_path / 'active.json'
    catalog = tmp_path / 'catalog.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': active,
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    monkeypatch.setattr(arsenal_catalog, 'SHOP_FRONT_PATH', catalog)
    _write(status, {'terminal': False, 'run_id': 'run-1', 'status': 'store_page_action_executed'})
    _write(catalog, {'products': ['unchanged']})
    _write(active, {'run_id': 'run-1'})
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(b'official archive')
    lifecycle.acquire_run('run-1', artifact_root=artifacts)
    _bind_legacy_identity('run-1', _snapshot())
    lifecycle.mark_turn_submitted('run-1', 'turn-1')
    rows = [
        {'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID, 'sessionId': 'session-1'},
        {'key': 'agent:other:session', 'agentId': 'other', 'sessionId': 'other-1'},
    ]
    with (
        patch.object(openclaw_cli, 'describe_session_identity', side_effect=[
            _gateway_failed_snapshot(updatedAt=456),
            {'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID},
        ]),
        patch.object(openclaw_cli, 'list_session_identities', side_effect=[rows, [rows[1]]]),
        patch.object(openclaw_cli, 'delete_session', return_value={
            'ok': True,
            'key': lifecycle.session_key_for_run('run-1'),
            'deleted': True,
            'archived': [str(archive)],
        }) as delete,
    ):
        cleaned = lifecycle.process_all_once()[0]

    assert cleaned['state'] == 'CLEANED'
    assert cleaned['failure_reason'] == 'openclaw_gateway_turn_failed_without_terminal_output'
    assert cleaned['verification']['failure_evidence_unchanged'] is True
    assert json.loads(status.read_text(encoding='utf-8'))['status'] == 'gateway_turn_failed'
    assert not active.exists()
    delete.assert_called_once()


def _write_rotation_archive(
    path: Path,
    *,
    session_key: str = lifecycle.SESSION_KEY,
    session_id: str = 'session-1',
    revision: str = 'revision-1',
    run_id: str = 'turn-1',
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    database = sqlite3.connect(path)
    try:
        database.execute(
            'CREATE TABLE session_nodes ('
            'session_key TEXT PRIMARY KEY, current_session_id TEXT NOT NULL, entry_json TEXT NOT NULL)'
        )
        database.execute(
            'CREATE TABLE session_windows (session_id TEXT PRIMARY KEY, session_key TEXT NOT NULL)'
        )
        database.execute(
            'CREATE TABLE session_input_completions ('
            'session_key TEXT NOT NULL, session_id TEXT NOT NULL, run_id TEXT NOT NULL)'
        )
        database.execute(
            'INSERT INTO session_nodes(session_key, current_session_id, entry_json) VALUES (?, ?, ?)',
            (session_key, session_id, json.dumps({
                'sessionId': session_id,
                'lifecycleRevision': revision,
            })),
        )
        database.execute(
            'INSERT INTO session_windows(session_id, session_key) VALUES (?, ?)',
            (session_id, session_key),
        )
        database.execute(
            'INSERT INTO session_input_completions(session_key, session_id, run_id) VALUES (?, ?, ?)',
            (session_key, session_id, run_id),
        )
        database.commit()
    finally:
        database.close()


def _rotation_fixture(tmp_path: Path, monkeypatch, *, record_owner: str = 'operator') -> dict[str, Path]:
    from alyx_interaction_runtime.app import config_service

    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    active_run = tmp_path / 'active.json'
    config_root = tmp_path / 'openclaw'
    config_path = config_root / 'openclaw.json'
    agent_dir = config_root / 'agents' / lifecycle.AGENT_ID
    active = agent_dir / 'openclaw-agent.sqlite'
    archive = config_root / 'archives' / lifecycle.AGENT_ID / 'rotation.sqlite'
    agent_dir.mkdir(parents=True)
    sqlite3.connect(active).close()
    _write_rotation_archive(archive)
    _write(config_path, {
        'agents': {'entries': {lifecycle.AGENT_ID: {'agentDir': str(agent_dir)}}},
    })
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': active_run,
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    monkeypatch.setattr(config_service, 'OPENCLAW_CONFIG_PATH', config_path)
    _write(artifacts / 'runner_status.json', {'terminal': True, 'run_id': 'run-1', 'status': 'aborted'})
    _write(active_run, {'run_id': 'run-1'})
    lifecycle.acquire_run('run-1', artifact_root=artifacts, operator_user_id=record_owner)
    record = lifecycle.load_record('run-1')
    record['session_key'] = lifecycle.SESSION_KEY
    lifecycle._write_json(lifecycle._record_path('run-1'), record)
    _bind_legacy_identity('run-1', _snapshot(session_key=lifecycle.SESSION_KEY))
    lifecycle.mark_turn_submitted('run-1', 'turn-1')
    lifecycle.hold_run('run-1', reason='failed before database rotation', state='BUSINESS_FAILED')
    return {'archive': archive, 'active': active, 'active_run': active_run}


def _reconcile_rotation(paths: dict[str, Path], *, operator: str = 'operator', archive: Path | None = None, active: Path | None = None):
    selected_archive = archive or paths['archive']
    archive_stat = selected_archive.stat()
    return lifecycle.reconcile_database_rotation(
        'run-1',
        operator_user_id=operator,
        reason='approved whole-database archive and reinitialization',
        archived_database_path=selected_archive,
        active_database_path=active or paths['active'],
        expected_archive_size=archive_stat.st_size,
        expected_archive_inode=archive_stat.st_ino,
    )


def test_operator_database_rotation_reconciles_only_config_bound_archived_identity(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    paths = _rotation_fixture(tmp_path, monkeypatch)
    with patch.object(openclaw_cli, 'describe_session_identity', return_value={
        'exists': False, 'key': lifecycle.SESSION_KEY, 'agentId': lifecycle.AGENT_ID,
    }) as describe:
        reconciled = _reconcile_rotation(paths)

    assert reconciled['state'] == 'CLEANED_BY_DATABASE_ROTATION'
    reconciliation = reconciled['database_rotation_reconciliation']
    assert reconciliation['archive_identity'] == {
        'session_id': 'session-1', 'lifecycle_revision': 'revision-1', 'run_id': 'turn-1',
    }
    assert reconciliation['official_target_absent'] is True
    assert reconciliation['configured_active_database_path'] == str(paths['active'].resolve())
    assert lifecycle.load_lease()['released_at'] is not None
    assert not paths['active_run'].exists()
    describe.assert_called_once_with(lifecycle.SESSION_KEY, agent_id=lifecycle.AGENT_ID)


@pytest.mark.parametrize('case', [
    'fake_active_path', 'wrong_operator', 'archive_outside_root', 'archive_wrong_identity',
    'archive_missing_run_link', 'archive_unsealed_wal', 'archive_symlink',
    'official_target_exists', 'official_replacement', 'official_rpc_failure', 'empty_record_owner',
])
def test_operator_database_rotation_rejects_unfenced_reconciliation(tmp_path, monkeypatch, case) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    paths = _rotation_fixture(tmp_path, monkeypatch, record_owner='' if case == 'empty_record_owner' else 'operator')
    archive = paths['archive']
    active = paths['active']
    operator = 'operator'
    if case == 'fake_active_path':
        active = tmp_path / 'caller-selected-active.sqlite'
        sqlite3.connect(active).close()
    elif case == 'wrong_operator':
        operator = 'different-operator'
    elif case == 'archive_outside_root':
        archive = tmp_path / 'outside.sqlite'
        _write_rotation_archive(archive)
    elif case == 'archive_wrong_identity':
        database = sqlite3.connect(archive)
        try:
            database.execute(
                'UPDATE session_nodes SET entry_json = ?',
                (json.dumps({'sessionId': 'session-1', 'lifecycleRevision': 'other-revision'}),),
            )
            database.commit()
        finally:
            database.close()
    elif case == 'archive_missing_run_link':
        database = sqlite3.connect(archive)
        try:
            database.execute('DELETE FROM session_input_completions')
            database.commit()
        finally:
            database.close()
    elif case == 'archive_unsealed_wal':
        Path(f'{archive}-wal').write_bytes(b'uncheckpointed archive content')
    elif case == 'archive_symlink':
        link = archive.parent / 'archive-link.sqlite'
        try:
            link.symlink_to(archive)
        except OSError as exc:
            if getattr(exc, 'winerror', None) == 1314:
                pytest.skip('Windows symlink privilege unavailable')
            raise
        archive = link

    if case == 'official_target_exists':
        response = _snapshot()
    elif case == 'official_replacement':
        response = _snapshot(session_id='replacement')
    elif case == 'official_rpc_failure':
        response = RuntimeError('gateway_sessions_describe_timeout')
    else:
        response = {'exists': False, 'key': lifecycle.SESSION_KEY, 'agentId': lifecycle.AGENT_ID}
    patch_kwargs = {'side_effect': response} if isinstance(response, Exception) else {'return_value': response}
    with patch.object(openclaw_cli, 'describe_session_identity', **patch_kwargs):
        with pytest.raises((lifecycle.LifecycleInvariantError, lifecycle.LifecycleConflict, RuntimeError)):
            _reconcile_rotation(paths, operator=operator, archive=archive, active=active)

    assert lifecycle.load_lease()['released_at'] is None
    assert lifecycle.load_record('run-1')['state'] == 'BUSINESS_FAILED'
    assert paths['active_run'].exists()


def _manual_archive_fixture(tmp_path: Path, monkeypatch) -> dict[str, Path]:
    from alyx_interaction_runtime.app import config_service

    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    active_run = tmp_path / 'active-run.json'
    config_path = tmp_path / 'openclaw' / 'openclaw.json'
    agent_dir = tmp_path / 'openclaw' / 'agents' / lifecycle.AGENT_ID / 'agent'
    sessions = agent_dir.parent / 'sessions'
    session_id = 'session-1'
    archive = sessions / f'{session_id}.jsonl.deleted.2026-10-04T02-27-38.345Z.cefb74c26dc3445e95b015a81b44dad0.zst'
    agent_dir.mkdir(parents=True)
    sessions.mkdir(parents=True)
    archive.write_bytes(b'official compressed session archive')
    _write(config_path, {'agents': {'entries': {lifecycle.AGENT_ID: {'agentDir': str(agent_dir)}}}})
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': active_run,
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    monkeypatch.setattr(config_service, 'OPENCLAW_CONFIG_PATH', config_path)
    final_apply = artifacts / 'final_apply.json'
    ledger = artifacts / 'shop_front.json'
    status = artifacts / 'runner_status.json'
    notice = artifacts / 'launch_notice_delivery.json'
    _write(final_apply, {'ok': True, 'added_skus': ['sku-1']})
    _write(ledger, {'products': [{'sku': 'sku-1'}]})
    _write(status, {'terminal': True, 'run_id': 'run-1'})
    _write(notice, {'run_id': 'run-1', 'status': 'paused'})
    _write(active_run, {'run_id': 'run-1'})
    lifecycle.acquire_run('run-1', artifact_root=artifacts, operator_user_id='operator')
    _bind_legacy_identity('run-1', _snapshot())
    lifecycle.mark_turn_submitted('run-1', 'turn-1')
    lifecycle.mark_business_durable(
        'run-1', final_apply_path=final_apply, product_ledger_path=ledger,
        notice_path=notice, notice_state='pending', logout_evidence_path=status,
    )
    original_rows = [{'key': 'agent:other:original', 'agentId': 'other', 'sessionId': 'other-1'}]
    lifecycle.capture_predelete_digest('run-1', original_rows)
    lifecycle.hold_run('run-1', reason='lost delete acknowledgement', state='IDENTITY_MISMATCH_HELD')
    return {'archive': archive, 'active_run': active_run, 'ledger': ledger, 'config_path': config_path}


def _manual_archive_release(
    paths: dict[str, Path], *, accept_historical_other_session_drift: bool = False,
    expected_session_id: str = 'session-1', **changes,
):
    options = {
        'operator_user_id': 'operator',
        'reason': 'user approved release after official delete acknowledgement was lost',
        'approval_reference': 'user-approval-2026-10-04',
        'expected_session_id': expected_session_id,
        'expected_lifecycle_revision': 'revision-1',
        'archive_path': paths['archive'],
        'official_success_log_evidence': {
            'source': 'gateway_success_log', 'session_id': expected_session_id,
            'lifecycle_revision': 'revision-1', 'occurred_at': '2026-10-04T02:27:51.173Z',
            'reference': 'official guarded sessions.delete logged deleted=true',
        },
        'archive_header_evidence': {
            'type': 'session', 'id': expected_session_id, 'version': '4',
            'timestamp': '2026-10-04T01:38:32.257Z',
        },
        'accept_historical_other_session_drift': accept_historical_other_session_drift,
    }
    options.update(changes)
    return lifecycle.reconcile_authorized_manual_archive_release('run-1', **options)


def test_authorized_manual_archive_release_records_historical_drift_without_delete(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    paths = _manual_archive_fixture(tmp_path, monkeypatch)
    held = lifecycle.load_record('run-1')
    held['delete']['last_error'] = 'TimeoutError:guarded delete acknowledgement lost'
    held['delete']['response'] = None
    lifecycle._write_json(lifecycle._record_path('run-1'), held)
    current_rows = [{'key': 'agent:other:new', 'agentId': 'other', 'sessionId': 'other-2'}]
    with (
        patch.object(openclaw_cli, 'describe_session_identity', return_value={
            'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID,
        }) as describe,
        patch.object(openclaw_cli, 'list_session_identities', return_value=current_rows) as listed,
        patch.object(openclaw_cli, 'delete_session') as delete,
    ):
        reconciled = _manual_archive_release(paths, accept_historical_other_session_drift=True)

    assert reconciled['state'] == 'CLEANED_BY_MANUAL_RECONCILIATION'
    audit = reconciled['manual_archive_reconciliation']
    assert audit['original_other_sessions_unchanged'] is False
    assert audit['current_other_sessions_unchanged'] is True
    assert audit['historical_other_session_drift_accepted'] is True
    assert audit['archive_header_evidence']['id'] == 'session-1'
    assert reconciled['delete']['response'] is None
    assert reconciled['delete']['last_error'] == 'TimeoutError:guarded delete acknowledgement lost'
    assert lifecycle.load_lease()['released_at'] is not None
    assert not paths['active_run'].exists()
    assert describe.call_count == 2
    assert listed.call_count == 2
    delete.assert_not_called()


@pytest.mark.parametrize('case', [
    'not_approved', 'wrong_identity', 'archive_outside_root', 'archive_missing',
    'business_changed', 'target_exists', 'historical_other_drift_not_accepted',
    'current_other_sessions_changed', 'wrong_operator', 'agent_dir_not_store_directory',
])
def test_authorized_manual_archive_release_rejects_any_missing_fence(tmp_path, monkeypatch, case) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    paths = _manual_archive_fixture(tmp_path, monkeypatch)
    current_rows = [{'key': 'agent:other:original', 'agentId': 'other', 'sessionId': 'other-1'}]
    options: dict = {}
    target = {'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID}
    list_side_effect: object = [current_rows, current_rows]
    if case == 'not_approved':
        options['approval_reference'] = ''
    elif case == 'wrong_identity':
        options['expected_session_id'] = 'wrong-session'
    elif case == 'archive_outside_root':
        outside = tmp_path / 'outside.zst'
        outside.write_bytes(b'wrong place')
        options['archive_path'] = outside
    elif case == 'archive_missing':
        paths['archive'].unlink()
    elif case == 'business_changed':
        _write(paths['ledger'], {'products': [{'sku': 'mutated'}]})
    elif case == 'target_exists':
        target = _snapshot()
    elif case == 'historical_other_drift_not_accepted':
        current_rows = [{'key': 'agent:other:changed', 'agentId': 'other', 'sessionId': 'other-2'}]
        list_side_effect = [current_rows, current_rows]
    elif case == 'current_other_sessions_changed':
        list_side_effect = [current_rows, [{'key': 'agent:other:changed', 'agentId': 'other', 'sessionId': 'other-2'}]]
    elif case == 'wrong_operator':
        options['operator_user_id'] = 'other'
    elif case == 'agent_dir_not_store_directory':
        payload = json.loads(paths['config_path'].read_text(encoding='utf-8'))
        payload['agents']['entries'][lifecycle.AGENT_ID]['agentDir'] = str(paths['archive'].parent.parent)
        _write(paths['config_path'], payload)

    with (
        patch.object(openclaw_cli, 'describe_session_identity', return_value=target),
        patch.object(openclaw_cli, 'list_session_identities', side_effect=list_side_effect),
        patch.object(openclaw_cli, 'delete_session', side_effect=AssertionError('must not delete')),
    ):
        with pytest.raises((lifecycle.LifecycleInvariantError, lifecycle.LifecycleConflict)):
            _manual_archive_release(paths, **options)

    held = lifecycle.load_record('run-1')
    assert held['state'] == 'IDENTITY_MISMATCH_HELD'
    assert held['delete']['response'] is None
    assert lifecycle.load_lease()['released_at'] is None
    assert paths['active_run'].exists()


def test_authorized_manual_archive_release_is_idempotent_only_for_the_same_audit(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.app import alyx_session_cli as openclaw_cli

    paths = _manual_archive_fixture(tmp_path, monkeypatch)
    rows = [{'key': 'agent:other:original', 'agentId': 'other', 'sessionId': 'other-1'}]
    absent = {'exists': False, 'key': lifecycle.session_key_for_run('run-1'), 'agentId': lifecycle.AGENT_ID}
    with (
        patch.object(openclaw_cli, 'describe_session_identity', return_value=absent),
        patch.object(openclaw_cli, 'list_session_identities', return_value=rows),
    ):
        first = _manual_archive_release(paths)
        second = _manual_archive_release(paths)
        with pytest.raises(lifecycle.LifecycleConflict, match='idempotency_mismatch'):
            _manual_archive_release(paths, reason='different operator audit')

    assert first['state'] == 'CLEANED_BY_MANUAL_RECONCILIATION'
    assert second == first


@pytest.mark.skip(reason='retired Gateway polling lifecycle; DSH task sessions are retained')
def test_restart_restores_only_unfinished_lifecycle_watch_without_new_turn() -> None:
    from alyx_interaction_runtime.app import qqma_session_routes

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / 'lifecycle'
        with (
            patch.object(lifecycle, 'LIFECYCLE_ROOT', state),
            patch.object(lifecycle, 'LEASE_PATH', state / 'lease.json'),
            patch.object(lifecycle, 'LOCK_PATH', state / 'lock'),
        ):
            lifecycle.acquire_run('run-1', operator_user_id='operator')
            _bind_legacy_identity('run-1', _snapshot())
            lifecycle.mark_turn_submitted('run-1', 'turn-1')
            with patch.object(qqma_session_routes, 'activate_route_polling') as activate:
                assert lifecycle.restore_lifecycle_watches() == 1
            activate.assert_called_once_with(
                scene='private', group_id=None, user_id='operator',
                session_id=lifecycle.session_key_for_run('run-1'), lane='arsenal_catalog_update', run_id='turn-1',
                timeout_ms=24 * 60 * 60 * 1000, final_delivery_required=True,
            )


def test_native_submission_pending_is_durable_before_owner_adoption(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    for name, path in {'LIFECYCLE_ROOT': state, 'LEASE_PATH': state / 'lease.json', 'LOCK_PATH': state / 'lock', 'ACTIVE_RUN_PATH': tmp_path / 'active.json'}.items():
        monkeypatch.setattr(lifecycle, name, path)
    lifecycle.acquire_run('run-1', artifact_root=tmp_path / 'run', operator_user_id='operator')
    pending = lifecycle.mark_native_submission_pending('run-1', 'arsenal-session-1')
    assert pending['state'] == 'TURN_RUNNING'
    assert pending['turn']['submission_state'] == 'unconfirmed'
    assert pending['expected_session_id'] == 'arsenal-session-1'
    with pytest.raises(lifecycle.LifecycleInvariantError, match='cannot_release_submitted'):
        lifecycle.release_unsubmitted('run-1', reason='lost response')
    started = lifecycle.mark_native_owner_started('run-1', 'run-1')
    assert started['turn']['submission_state'] == 'confirmed'
    assert started['expected_session_id'] == 'arsenal-session-1'
    assert started['turn']['dsh_session_id'] == 'arsenal-session-1'


def test_air_mcp_catalog_session_releases_after_durable_notice_handoff(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    final_apply = artifacts / 'final_apply.json'
    ledger = artifacts / 'shop_front.json'
    status = artifacts / 'runner_status.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': tmp_path / 'active_run.json',
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    _write(final_apply, {'ok': True, 'notification_skus': ['sku-1']})
    _write(ledger, {'products': []})
    _write(status, {'terminal': True})

    record = lifecycle.acquire_run('run-1', artifact_root=artifacts, operator_user_id='operator')
    assert record['session_backend'] == 'air_mcp'
    lifecycle.bind_session_identity('run-1', {'backend': 'air_mcp'})
    lifecycle.mark_turn_submitted('run-1', 'air-task-1')
    assert lifecycle.process_run_once('run-1')['state'] == 'TURN_RUNNING'

    incomplete = lifecycle.mark_business_durable(
        'run-1', final_apply_path=final_apply, product_ledger_path=ledger,
        notice_path=artifacts / 'missing-notice.json', notice_state='none', logout_evidence_path=status,
    )
    assert incomplete['state'] == 'BUSINESS_DURABLE'
    assert lifecycle.load_lease()['released_at'] is None

    notice = artifacts / 'launch_notice_delivery.json'
    _write(notice, {'run_id': 'run-1', 'status': 'pending', 'pending_approval': True})
    complete = lifecycle.mark_business_durable(
        'run-1', final_apply_path=final_apply, product_ledger_path=ledger,
        notice_path=notice, notice_state='pending', logout_evidence_path=status,
    )
    assert complete['state'] == 'COMPLETE'
    assert complete['business']['notice_handoff_durable'] is True
    assert complete['business']['notice_state'] == 'pending'
    assert lifecycle.load_lease()['released_at']
    assert not lifecycle.ACTIVE_RUN_PATH.exists()


def test_air_mcp_catalog_session_releases_after_recoverable_notice_failure(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    final_apply = artifacts / 'final_apply.json'
    ledger = artifacts / 'shop_front.json'
    status = artifacts / 'runner_status.json'
    notice = artifacts / 'launch_notice_delivery.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': tmp_path / 'active_run.json',
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    _write(final_apply, {'ok': True, 'notification_skus': ['sku-1']})
    _write(ledger, {'products': []})
    _write(status, {'terminal': True})
    _write(notice, {'run_id': 'run-1', 'status': 'failed', 'sent': False})

    lifecycle.acquire_run('run-1', artifact_root=artifacts, operator_user_id='operator')
    lifecycle.bind_session_identity('run-1', {'backend': 'air_mcp'})
    lifecycle.mark_turn_submitted('run-1', 'air-task-1')
    complete = lifecycle.mark_business_durable(
        'run-1', final_apply_path=final_apply, product_ledger_path=ledger,
        notice_path=notice, notice_state='failed', logout_evidence_path=status,
    )

    assert complete['state'] == 'COMPLETE'
    assert complete['business']['notice_handoff_durable'] is True
    assert lifecycle.load_lease()['released_at']


def test_air_mcp_catalog_session_releases_after_durable_preview_send_intent(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    final_apply = artifacts / 'final_apply.json'
    ledger = artifacts / 'shop_front.json'
    status = artifacts / 'runner_status.json'
    notice = artifacts / 'launch_notice_delivery.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': tmp_path / 'active_run.json',
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    _write(final_apply, {'ok': True, 'notification_skus': ['sku-1']})
    _write(ledger, {'products': []})
    _write(status, {'terminal': True})
    _write(notice, {
        'run_id': 'run-1', 'status': 'preview_sending',
        'preview_delivery': {'status': 'sending'},
    })

    lifecycle.acquire_run('run-1', artifact_root=artifacts, operator_user_id='operator')
    lifecycle.bind_session_identity('run-1', {'backend': 'air_mcp'})
    lifecycle.mark_turn_submitted('run-1', 'air-task-1')
    complete = lifecycle.mark_business_durable(
        'run-1', final_apply_path=final_apply, product_ledger_path=ledger,
        notice_path=notice, notice_state='preview_sending', logout_evidence_path=status,
    )

    assert complete['state'] == 'COMPLETE'
    assert complete['business']['notice_handoff_durable'] is True
    assert lifecycle.load_lease()['released_at']


def test_air_mcp_catalog_session_without_notification_skus_keeps_legacy_completion(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    final_apply = artifacts / 'final_apply.json'
    ledger = artifacts / 'shop_front.json'
    status = artifacts / 'runner_status.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': tmp_path / 'active_run.json',
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    _write(final_apply, {'ok': True, 'notification_skus': []})
    _write(ledger, {'products': []})
    _write(status, {'terminal': True})

    record = lifecycle.acquire_run('run-1', artifact_root=artifacts, operator_user_id='operator')
    assert record['session_backend'] == 'air_mcp'
    lifecycle.bind_session_identity('run-1', {'backend': 'air_mcp'})
    lifecycle.mark_turn_submitted('run-1', 'air-task-1')
    assert lifecycle.process_run_once('run-1')['state'] == 'TURN_RUNNING'

    complete = lifecycle.mark_business_durable(
        'run-1', final_apply_path=final_apply, product_ledger_path=ledger,
        notice_path=artifacts / 'missing-notice.json', notice_state='none', logout_evidence_path=status,
    )
    assert complete['state'] == 'COMPLETE'
    assert lifecycle.load_lease()['released_at']
    assert not lifecycle.ACTIVE_RUN_PATH.exists()


def test_bootstrap_process_zombie_is_not_alive(tmp_path, monkeypatch) -> None:
    proc = tmp_path / 'proc' / '43210'
    proc.mkdir(parents=True)
    stat = '43210 (python3) Z 1 43210 43210 0 -1 0 0 0 0 0 0 0 0 0 0 20 0 1 0 98765 0 0'
    (proc / 'stat').write_text(stat, encoding='utf-8')
    monkeypatch.setattr(lifecycle, '_linux_boot_id', lambda: 'boot-test')
    monkeypatch.setattr(lifecycle, '_linux_process_start_ticks', lambda pid: '98765' if pid == 43210 else '')
    original_read_text = Path.read_text

    def read_text(path, *args, **kwargs):
        if str(path) == '/proc/43210/stat':
            return original_read_text(proc / 'stat', *args, **kwargs)
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', read_text)
    identity = {'pid': 43210, 'start_ticks': '98765', 'boot_id': 'boot-test'}
    assert lifecycle._bootstrap_process_alive(identity) is False


def test_native_operator_reconciliation_requires_durable_exact_fences(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.native_owner.bridge import NativeBridge
    from alyx_interaction_runtime.native_owner.store import NativeTaskStore
    from alyx_interaction_runtime.native_owner.contracts import NativeTaskSpec

    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    active = tmp_path / 'active_run.json'
    for name, path in {'LIFECYCLE_ROOT': state, 'LEASE_PATH': state / 'lease.json',
                       'LOCK_PATH': state / 'lock', 'ACTIVE_RUN_PATH': active}.items():
        monkeypatch.setattr(lifecycle, name, path)
    db = tmp_path / 'native.sqlite3'
    monkeypatch.setenv('ALYX_NATIVE_OWNER_DB', str(db))
    store = NativeTaskStore.open(str(db))
    store.enqueue(NativeTaskSpec(
        task_id='run-1', task_type='arsenal_catalog_update_dispatch',
        business_id='run-1', dispatch_id='run-1',
        payload={
            'task_type': 'arsenal_catalog_update_dispatch',
            'run_id': 'run-1',
            'content': 'execute commands only',
            'source_facts': [{'path': __file__}],
        },
    ))
    bridge = NativeBridge(store, lease_ms=100_000)
    bridge.open('run-1')
    live = store.status('run-1')
    lifecycle.acquire_run('run-1', artifact_root=artifacts, operator_user_id='operator')
    lifecycle.mark_native_owner_started('run-1', 'run-1')
    kwargs = dict(operator_user_id='operator', expected_lifecycle_epoch=1,
                  expected_claim_epoch=live['claim_epoch'], reason='reviewed')
    with pytest.raises(lifecycle.LifecycleInvariantError, match='receipt_mismatch'):
        lifecycle.reconcile_native_operator_release('run-1', **kwargs)
    bridge.operator_hold(
        'run-1', expected_claim_owner=live['claim_owner'],
        expected_claim_epoch=live['claim_epoch'], operator='operator', reason='reviewed',
        quiescence_evidence='turn ended and exact task process count is zero',
    )
    store.operator_release('run-1', live['claim_epoch'], operator='other', reason='reviewed')
    with pytest.raises(lifecycle.LifecycleInvariantError, match='receipt_mismatch'):
        lifecycle.reconcile_native_operator_release('run-1', **kwargs)
    store.db.execute('DELETE FROM native_operator_releases WHERE task_id=?', ('run-1',))
    store.db.commit()
    store.operator_release('run-1', live['claim_epoch'], operator='operator', reason='different')
    with pytest.raises(lifecycle.LifecycleInvariantError, match='receipt_mismatch'):
        lifecycle.reconcile_native_operator_release('run-1', **kwargs)
    store.db.execute('DELETE FROM native_operator_releases WHERE task_id=?', ('run-1',))
    store.db.commit()
    store.operator_release('run-1', live['claim_epoch'], operator='operator', reason='reviewed')
    for changes, error in [({'operator_user_id': 'other'}, 'operator_mismatch'),
                           ({'expected_lifecycle_epoch': 2}, 'lifecycle_epoch_mismatch'),
                           ({'expected_claim_epoch': 3}, 'receipt_mismatch')]:
        with pytest.raises((lifecycle.LifecycleInvariantError, lifecycle.LifecycleConflict), match=error):
            lifecycle.reconcile_native_operator_release('run-1', **(kwargs | changes))
        assert lifecycle.load_lease()['released_at'] is None
    original_write = lifecycle._write_json
    def interrupted_write(path, value):
        if path == lifecycle.LEASE_PATH and value.get('released_at'):
            original_write(path, value)
            raise RuntimeError('simulated crash after lease write')
        return original_write(path, value)
    monkeypatch.setattr(lifecycle, '_write_json', interrupted_write)
    with pytest.raises(RuntimeError, match='simulated crash'):
        lifecycle.reconcile_native_operator_release('run-1', **kwargs)
    pending = lifecycle._read_json(lifecycle._record_path('run-1'))
    assert pending['native_operator_reconciliation']['native_release_receipt']['claim_epoch'] == live['claim_epoch']
    assert pending['lease']['released_at'] is None
    assert lifecycle.load_lease()['released_at']
    monkeypatch.setattr(lifecycle, '_write_json', original_write)
    with pytest.raises(lifecycle.LifecycleConflict):
        lifecycle.reconcile_native_operator_release('run-1', **(kwargs | {'reason': 'different'}))
    result = lifecycle.reconcile_native_operator_release('run-1', **kwargs)
    assert lifecycle.reconcile_native_operator_release('run-1', **kwargs)['lease']['released_at'] == result['lease']['released_at']
    assert result['state'] == 'BUSINESS_FAILED'
    assert result['native_operator_reconciliation']['native_release_receipt']['prior_task']['claim_owner'] == ''
    assert result['lease']['released_at']
    assert store._get('run-1')['claim_owner'] == ''
    store.db.close()


@pytest.mark.parametrize('terminal_result', [
    {'action': 'abort_scan', 'status': 'model_turn_ended_without_terminal'},
    {'action': 'lifecycle_hold', 'status': 'native_desktop_action_unresolved', 'executed': False},
    {'action': 'lifecycle_hold', 'status': 'catalog_login_not_verified', 'executed': True, 'run_id': 'run-1'},
])
def test_native_operator_reconciliation_accepts_bound_bridge_hold(tmp_path, monkeypatch, terminal_result) -> None:
    from alyx_interaction_runtime.native_owner.store import NativeTaskStore
    from alyx_interaction_runtime.native_owner.contracts import NativeTaskSpec

    state = tmp_path / 'lifecycle'
    for name, path in {'LIFECYCLE_ROOT': state, 'LEASE_PATH': state / 'lease.json',
                       'LOCK_PATH': state / 'lock', 'ACTIVE_RUN_PATH': tmp_path / 'active.json'}.items():
        monkeypatch.setattr(lifecycle, name, path)
    db = tmp_path / 'native.sqlite3'
    monkeypatch.setenv('ALYX_NATIVE_OWNER_DB', str(db))
    store = NativeTaskStore.open(str(db))
    store.enqueue(NativeTaskSpec(task_id='run-1', task_type='arsenal_catalog_update_dispatch',
                                 business_id='run-1', dispatch_id='run-1', payload={'run_id': 'run-1'}))
    claim = store.claim_task('run-1', 'owner', lease_ms=100_000)
    epoch = claim['claim_epoch']
    store.start('run-1', 'owner', epoch, lease_ms=100_000)
    store.begin_tool_invocation('run-1', 'owner', epoch, 'call-1', 'arsenal_catalog_action',
                                {'action': 'coordinate_click'}, invocation_id='inv-1')
    store.terminal('run-1', 'owner', epoch, 'HELD_AMBIGUOUS',
                   {**terminal_result, 'ok': False, 'terminal': True},
                   {'bridge_session_id': 'session-1', 'unresolved_tool_invocations': ['inv-1']})
    lifecycle.acquire_run('run-1', artifact_root=tmp_path / 'artifacts', operator_user_id='operator')
    lifecycle.mark_native_owner_started('run-1', 'run-1')
    kwargs = dict(operator_user_id='operator', expected_lifecycle_epoch=1,
                  expected_claim_epoch=epoch, reason='reviewed')
    with pytest.raises(lifecycle.LifecycleInvariantError, match='receipt_mismatch'):
        lifecycle.reconcile_native_operator_release('run-1', **kwargs)
    store.operator_release('run-1', epoch, operator='operator', reason='reviewed',
                           quiescence_evidence='session and game stopped')
    with pytest.raises((lifecycle.LifecycleInvariantError, lifecycle.LifecycleConflict)):
        lifecycle.reconcile_native_operator_release('run-1', **(kwargs | {'expected_claim_epoch': epoch + 1}))
    result = lifecycle.reconcile_native_operator_release('run-1', **kwargs)
    assert result['state'] == 'BUSINESS_FAILED'
    assert result['lease']['released_at']
    assert store.unresolved_tool_invocations('run-1', epoch)[0]['invocation_id'] == 'inv-1'
    store.db.close()


def test_native_operator_reconciliation_rejects_generic_held_task(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.native_owner.store import NativeTaskStore
    from alyx_interaction_runtime.native_owner.contracts import NativeTaskSpec

    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    for name, path in {'LIFECYCLE_ROOT': state, 'LEASE_PATH': state / 'lease.json',
                       'LOCK_PATH': state / 'lock', 'ACTIVE_RUN_PATH': tmp_path / 'active_run.json'}.items():
        monkeypatch.setattr(lifecycle, name, path)
    db = tmp_path / 'native.sqlite3'
    monkeypatch.setenv('ALYX_NATIVE_OWNER_DB', str(db))
    store = NativeTaskStore.open(str(db))
    store.enqueue(NativeTaskSpec(task_id='native-task-1', task_type='arsenal_catalog_update_dispatch',
                                 business_id='run-1', dispatch_id='run-1', payload={'x': 1}))
    claimed = store.claim_task('native-task-1', 'generic-owner', lease_ms=100_000)
    store.start('native-task-1', 'generic-owner', claimed['claim_epoch'], lease_ms=100_000)
    store.terminal(
        'native-task-1', 'generic-owner', claimed['claim_epoch'], 'HELD_AMBIGUOUS',
        {'action': 'lifecycle_hold', 'terminal': True, 'reason': 'reviewed'},
        {'source': 'generic_failure', 'operator': 'operator', 'reason': 'reviewed'},
    )
    store.operator_release('native-task-1', claimed['claim_epoch'], operator='operator', reason='reviewed')
    lifecycle.acquire_run('run-1', artifact_root=artifacts, operator_user_id='operator')
    lifecycle.mark_native_owner_started('run-1', 'native-task-1')

    with pytest.raises(lifecycle.LifecycleInvariantError, match='receipt_mismatch'):
        lifecycle.reconcile_native_operator_release(
            'run-1', operator_user_id='operator', expected_lifecycle_epoch=1,
            expected_claim_epoch=claimed['claim_epoch'], reason='reviewed',
        )
    assert lifecycle.load_lease()['released_at'] is None
    store.db.close()


def test_failed_air_mcp_run_releases_only_with_exact_terminal_task_receipt(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    active = tmp_path / 'active_run.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': active,
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    _write(artifacts / 'runner_status.json', {'run_id': 'run-1', 'terminal': True, 'status': 'aborted_by_qqma'})
    lifecycle.acquire_run('run-1', artifact_root=artifacts, operator_user_id='operator')
    lifecycle.bind_session_identity('run-1', {'backend': 'air_mcp'})
    lifecycle.mark_turn_submitted('run-1', 'air-task-1')
    lifecycle.hold_run('run-1', reason='wrong account', state='BUSINESS_FAILED')

    released = lifecycle.release_failed_retained_run(
        'run-1', operator_user_id='operator', reason='operator requested restart',
        air_task_status={
            'task_id': 'air-task-1', 'state': 'failed', 'owner': 'dsh:alyx',
            'claim_epoch': 1, 'claim_lease_expires_at_ms': 0,
            'failure_reason': 'dsh_turn_aborted',
        },
    )
    assert released['state'] == 'BUSINESS_FAILED'
    assert released['lease']['released_at']
    assert released['turn']['completion_receipt']['source'] == 'air_task_terminal'
    assert not active.exists()


def test_failed_windows_native_run_releases_only_with_exact_terminal_task_receipt(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    active = tmp_path / 'active_run.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': active,
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    _write(artifacts / 'runner_status.json', {'run_id': 'run-1', 'terminal': True, 'status': 'native_owner_failed'})
    lifecycle.acquire_run('run-1', artifact_root=artifacts, operator_user_id='operator')
    lifecycle.mark_native_owner_started('run-1', 'native-task-1')
    lifecycle.hold_run('run-1', reason='empty model response', state='BUSINESS_FAILED')

    released = lifecycle.release_failed_retained_run(
        'run-1', operator_user_id='operator', reason='native owner terminal failure',
        air_task_status={
            'task_id': 'native-task-1', 'state': 'FAILED', 'owner': 'windows_native_owner',
            'claim_epoch': 1, 'claim_owner': '', 'lease_expires_at_ms': None,
            'error': 'model_stopped_without_terminal_content',
        },
    )
    assert released['lease']['released_at']
    assert released['turn']['completion_receipt']['source'] == 'windows_native_task_terminal'
    assert not active.exists()


def test_failed_held_native_run_requires_exact_operator_release_receipt(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.native_owner.contracts import NativeTaskSpec
    from alyx_interaction_runtime.native_owner.store import NativeTaskStore

    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    active = tmp_path / 'active_run.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': active,
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    db = tmp_path / 'native.sqlite3'
    monkeypatch.setenv('ALYX_NATIVE_OWNER_DB', str(db))
    store = NativeTaskStore.open(str(db))
    store.enqueue(NativeTaskSpec(
        task_id='native-task-1', task_type='arsenal_catalog_update_dispatch',
        business_id='run-1', dispatch_id='run-1', payload={'run_id': 'run-1'},
    ))
    claim = store.claim_task('native-task-1', 'native-owner', now_ms=100, lease_ms=100)
    store.start('native-task-1', 'native-owner', claim['claim_epoch'], now_ms=101, lease_ms=100)
    store.terminal(
        'native-task-1', 'native-owner', claim['claim_epoch'], 'HELD_AMBIGUOUS',
        {'ok': False, 'terminal': True, 'action': 'abort_scan'},
        {'source': 'model_terminal_abort'}, now_ms=102,
    )
    _write(artifacts / 'runner_status.json', {
        'run_id': 'run-1', 'terminal': True, 'status': 'aborted_by_qqma',
    })
    lifecycle.acquire_run('run-1', artifact_root=artifacts, operator_user_id='operator')
    lifecycle.mark_native_owner_started('run-1', 'native-task-1')
    lifecycle.hold_run('run-1', reason='terminal abort retained', state='BUSINESS_FAILED')
    status = store.status('native-task-1') | {'owner': 'windows_native_owner'}
    kwargs = dict(
        operator_user_id='operator', reason='release reviewed terminal hold',
        air_task_status=status,
    )

    with pytest.raises(lifecycle.LifecycleInvariantError, match='requires_native_operator_release'):
        lifecycle.release_failed_retained_run('run-1', **kwargs)
    assert lifecycle.load_lease()['released_at'] is None

    store.operator_release(
        'native-task-1', claim['claim_epoch'], operator='operator',
        reason='terminal abort verified quiescent', now_ms=103,
    )
    released = lifecycle.release_failed_retained_run('run-1', **kwargs)
    assert released['lease']['released_at']
    receipt = released['turn']['completion_receipt']['native_operator_release']
    assert receipt['task_id'] == 'native-task-1'
    assert receipt['claim_epoch'] == claim['claim_epoch']
    store.db.close()


def test_cancelled_air_mcp_run_releases_with_exact_terminal_task_receipt(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    active = tmp_path / 'active_run.json'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': active,
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    _write(artifacts / 'runner_status.json', {'run_id': 'run-1', 'terminal': True, 'status': 'aborted_by_qqma'})
    lifecycle.acquire_run('run-1', artifact_root=artifacts, operator_user_id='operator')
    lifecycle.bind_session_identity('run-1', {'backend': 'air_mcp'})
    lifecycle.mark_turn_submitted('run-1', 'air-task-1')
    lifecycle.hold_run('run-1', reason='operator stopped run', state='BUSINESS_FAILED')

    status = {
        'task_id': 'air-task-1', 'state': 'cancelled', 'owner': '',
        'claim_epoch': 1, 'claim_lease_expires_at_ms': 123456,
        'failure_reason': '',
    }
    reconciled = lifecycle.reconcile_retained_nonterminal_turn_end(
        'run-1', operator_user_id='operator', air_task_status=status,
    )
    released = lifecycle.release_failed_retained_run(
        'run-1', operator_user_id='operator', reason='operator requested stop',
        air_task_status=status,
    )

    assert reconciled['failure_reason'] == 'air_retained_turn_stopped_without_business_terminal'
    assert released['lease']['released_at']
    assert released['turn']['completion_receipt']['task_state'] == 'cancelled'
    assert not active.exists()


def test_failed_air_mcp_run_rejects_nonterminal_or_foreign_task_receipt(tmp_path, monkeypatch) -> None:
    state = tmp_path / 'lifecycle'
    artifacts = tmp_path / 'artifacts' / 'run-1'
    for name, path in {
        'LIFECYCLE_ROOT': state,
        'LEASE_PATH': state / 'lease.json',
        'LOCK_PATH': state / 'lock',
        'ACTIVE_RUN_PATH': tmp_path / 'active_run.json',
    }.items():
        monkeypatch.setattr(lifecycle, name, path)
    _write(artifacts / 'runner_status.json', {'run_id': 'run-1', 'terminal': True})
    lifecycle.acquire_run('run-1', artifact_root=artifacts, operator_user_id='operator')
    lifecycle.bind_session_identity('run-1', {'backend': 'air_mcp'})
    lifecycle.mark_turn_submitted('run-1', 'air-task-1')
    lifecycle.hold_run('run-1', reason='wrong account', state='BUSINESS_FAILED')

    with pytest.raises(lifecycle.LifecycleInvariantError, match='air_task_not_terminal'):
        lifecycle.release_failed_retained_run(
            'run-1', operator_user_id='operator', reason='restart',
            air_task_status={
                'task_id': 'foreign-task', 'state': 'claimed', 'owner': 'dsh:alyx',
                'claim_lease_expires_at_ms': 123,
            },
        )
    assert lifecycle.load_lease()['released_at'] is None
