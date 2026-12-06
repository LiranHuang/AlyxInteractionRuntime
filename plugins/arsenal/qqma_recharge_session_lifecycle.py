"""Durable cleanup coordinator for the one QQMA recharge session lane.

This module owns only the fixed recharge session.  It never starts a model turn,
replays a dispatch, or mutates recharge-order artifacts.  A record is created
before submission, bound to the returned Gateway run/incarnation, and is the
sole authority permitted to request a conditional ``sessions.delete`` after
safe terminal evidence exists.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from alyx_interaction_runtime.app.audit_logger import audit
from alyx_interaction_runtime.app.config_service import get_state_root
from alyx_interaction_runtime.app import alyx_session_cli as session_cli
from plugins.arsenal import qqma_desktop_lane


ALYX_ROOT = Path(__file__).resolve().parents[2]
STATE_DIR = get_state_root() / 'qqma_recharge_session_lifecycle'
STATE_PATH = STATE_DIR / 'fixed_lane.json'
RUNS_DIR = STATE_DIR / 'runs'
LOCK_PATH = STATE_DIR / 'fixed_lane.lock'
EXECUTION_LOCK_PATH = STATE_DIR / 'fixed_lane.execution.lock'
RECHARGE_SESSION_KEY = 'agent:qqmanageragent:qqma-recharge'
RECHARGE_AGENT_ID = 'qqmanageragent'
SWEEP_INTERVAL_SECONDS = 30.0
# Windows and the AIR container do not share the same advisory-lock primitive.
# An in-flight submit must be allowed to bind before restart recovery holds it.
SUBMISSION_RECOVERY_GRACE_SECONDS = 180.0

_THREAD_LOCK = threading.RLock()
_EXECUTION_THREAD_LOCK = threading.Lock()
_COORDINATOR_STOP = threading.Event()
_COORDINATOR_WAKE = threading.Event()
_COORDINATOR_THREAD: threading.Thread | None = None
_SAFE_TERMINAL_STATUSES = frozenset({
    'purchase_completed',
    'order_completed_by_operator',
    'authorization_click_skipped_no_purchase',
    'authorization_test_completed_no_purchase',
    'aborted_by_qqma',
    'product_out_of_stock',
    'order_cancelled_by_operator',
})

_ORDER_TERMINAL_STATUS_MAP = {
    'completed': 'order_completed_by_operator',
    'cancelled': 'order_cancelled_by_operator',
}
_QQ_MASTER_LOGOUT_EVIDENCE_SOURCE = 'qq_master_complete_order_command'
_OPERATOR_CONFIRMED_LOGOUT_SOURCE = 'operator_confirmed_account_logout'
SESSION_BACKEND = 'air_mcp'
_REUSABLE_STATES = frozenset({'CLEANED', 'COMPLETE', 'ABANDONED'})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _retained_session_backend(record: dict[str, Any]) -> bool:
    """Return whether AIR's MCP client retains the backend session history."""
    # ``dsh`` remains read-only compatibility for records admitted before the
    # backend-neutral AIR MCP cutover.
    return str(record.get('session_backend') or '') in {'air_mcp', 'dsh'}


@contextlib.contextmanager
def _lock() -> Iterator[None]:
    """Serialize the durable lane across coordinator processes when possible."""
    with _THREAD_LOCK:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with LOCK_PATH.open('a+', encoding='utf-8') as fh:
            import fcntl  # Project shim provides the same advisory lock on Windows.
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def _execution_lock(*, blocking: bool) -> Iterator[bool]:
    """Own an external Gateway mutation without making health reads wait."""
    acquired = _EXECUTION_THREAD_LOCK.acquire(blocking=blocking)
    if not acquired:
        yield False
        return
    fh = None
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        fh = EXECUTION_LOCK_PATH.open('a+', encoding='utf-8')
        try:
            import fcntl
            flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
            fcntl.flock(fh.fileno(), flags)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        if fh is not None:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            fh.close()
        _EXECUTION_THREAD_LOCK.release()


def _read() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {}
    try:
        value = json.loads(STATE_PATH.read_text(encoding='utf-8'))
    except Exception as exc:
        raise RuntimeError(f'qqma_recharge_lifecycle_state_unreadable:{exc.__class__.__name__}') from exc
    if not isinstance(value, dict) or value.get('schema_version') != 1:
        raise RuntimeError('qqma_recharge_lifecycle_state_invalid')
    return value


def _write(value: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    payload = dict(value)
    payload['schema_version'] = 1
    payload['updated_at'] = _now()
    # Archive the immutable terminal receipt before flipping the active pointer
    # to a reusable state. If archival cannot persist, the current lease stays
    # non-reusable rather than being overwritten by a later order.
    if str(payload.get('state') or '') in _REUSABLE_STATES:
        task_id = ''.join(char if char.isalnum() or char in {'-', '_'} else '_' for char in str(payload.get('task_id') or ''))
        if task_id:
            RUNS_DIR.mkdir(parents=True, exist_ok=True)
            history = RUNS_DIR / f'{task_id}.json'
            history_tmp = history.with_suffix('.tmp')
            history_tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
            os.replace(history_tmp, history)
    temporary = STATE_PATH.with_suffix('.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    os.replace(temporary, STATE_PATH)


def _identity(snapshot: dict[str, Any]) -> dict[str, Any]:
    return {key: snapshot.get(key) for key in (
        'sessionId', 'lifecycleRevision', 'updatedAt', 'lastRunId', 'endedAt',
        'status', 'hasActiveRun', 'activeRunIds', 'activeWriterRunId', 'abortedLastRun',
    )}


def _dispatch_identity(dispatch: dict[str, Any], operator_user_id: str) -> dict[str, Any]:
    task_id = str(dispatch.get('task_id') or '').strip()
    order_id = str(dispatch.get('source_order_id') or '').strip()
    if not task_id or not order_id or not str(operator_user_id or '').strip():
        raise ValueError('qqma_recharge_lifecycle_missing_dispatch_identity')
    return {
        'task_id': task_id,
        'order_id': order_id,
        'operator_user_id': str(operator_user_id).strip(),
        'session_key': RECHARGE_SESSION_KEY,
        'agent_id': RECHARGE_AGENT_ID,
    }


def _terminal_report_path(dispatch: dict[str, Any]) -> str:
    # Reuse the runner's canonical artifact layout; this is a path derivation,
    # not a task restart or an artifact mutation.
    from plugins.arsenal.qqma_recharge_login_worker import _artifact_paths
    return str(_artifact_paths(str(dispatch.get('task_id') or ''))['intervention_report'])


def _submitted_run_classification(snapshot: dict[str, Any], record: dict[str, Any]) -> str:
    """Classify a submitted run without mistaking delayed metadata for drift."""
    reserved = record.get('session_identity') if isinstance(record.get('session_identity'), dict) else {}
    run_id = str(record.get('submission_run_id') or '')
    if (
        not snapshot.get('exists')
        or not run_id
        or any(snapshot.get(key) != reserved.get(key) for key in ('sessionId', 'lifecycleRevision'))
    ):
        return 'conflict'
    if snapshot.get('hasActiveRun'):
        active_writer = str(snapshot.get('activeWriterRunId') or '')
        if active_writer == run_id:
            return 'matched'
        # Gateway may publish the active flag before its writer identity. A
        # historical lastRunId does not identify this still-running turn.
        return 'conflict' if active_writer else 'pending'
    last_run = str(snapshot.get('lastRunId') or '')
    if last_run == run_id:
        return 'matched'
    if last_run:
        return 'conflict'
    # Same incarnation with no active/terminal run identity yet published.
    return 'pending'


def state() -> dict[str, Any]:
    with _lock():
        return dict(_read())


def lane_available() -> bool:
    with _lock():
        record = _read()
        return not record or str(record.get('state') or '') in _REUSABLE_STATES


def abandon_interrupted_validation(*, task_id: str, operator_user_id: str) -> dict[str, Any]:
    """Release one stopped synthetic validation, without asserting account logout."""
    if os.name != 'nt':
        return {'ok': False, 'reason': 'native_windows_process_check_required'}
    task_id = str(task_id or '').strip()
    operator = str(operator_user_id or '').strip()
    if not task_id or not operator:
        return {'ok': False, 'reason': 'missing_task_or_operator'}
    with qqma_desktop_lane.locked(), _execution_lock(blocking=False) as owner:
        if not owner:
            return {'ok': False, 'reason': 'fixed_recharge_session_lane_busy'}
        with _lock():
            record = _read()
        order_id = str(record.get('order_id') or '')
        if (str(record.get('state') or '') not in {'RUNNING', 'HOLD_TERMINAL_EVIDENCE'}
                or str(record.get('task_id') or '') != task_id
                or task_id != f'qqma-recharge-{order_id}'
                or not order_id.startswith('ARMVAL') or not _retained_session_backend(record)):
            return {'ok': False, 'reason': 'not_matching_interrupted_validation'}
        from plugins.arsenal import arsenal_orders
        from plugins.arsenal.qqma_recharge_runner import artifact_paths
        from plugins.arsenal.qqma_recharge_login_worker import _payment_authorization_marker_path
        from alyx_interaction_runtime.app import air_mcp_client
        if arsenal_orders.get_order(order_id):
            return {'ok': False, 'reason': 'validation_order_exists_in_production_store'}
        paths = artifact_paths(task_id)
        try:
            dispatch = json.loads(paths['dispatch'].read_text(encoding='utf-8'))
            marker = json.loads(_payment_authorization_marker_path(paths).read_text(encoding='utf-8'))
            execution = dispatch.get('final_purchase_execution') or {}
            credential = dispatch.get('credential_resolution') or {}
            if (dispatch.get('task_id') != task_id or dispatch.get('source_order_id') != order_id
                    or credential.get('owner') != 'validation_runtime_encrypted'
                    or execution.get('authorized_by') != 'validation_skip_final_authorize'
                    or execution.get('skip_click_execution') is not True
                    or marker.get('source_order_id') != order_id
                    or marker.get('skip_click_execution') is not True or marker.get('executed') is not False):
                return {'ok': False, 'reason': 'validation_no_purchase_evidence_missing'}
            status = air_mcp_client.call_tool('air.runtime_status', {})
            run_id = str(record.get('submission_run_id') or '')
            response = air_mcp_client.call_tool('air.task.status', {'account_id': status['account_id'], 'task_id': run_id})
            task = response.get('task') or {}
            if not run_id or task.get('task_id') != run_id or task.get('state') not in {'failed', 'cancelled'}:
                return {'ok': False, 'reason': 'validation_air_task_not_stopped'}
            command = ("Get-CimInstance Win32_Process | Where-Object { "
                       "$_.Name -match '^(wotblitz|worldoftanksblitz)\\.exe$' -or "
                       "($_.Name -match '^(python|pythonw)\\.exe$' -and "
                       "$_.CommandLine -match 'qqma_recharge|native_owner[.]bridge') } | "
                       "Select-Object ProcessId,Name | ConvertTo-Json -Compress")
            check = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                                   capture_output=True, text=True, timeout=20, check=True)
            found = json.loads(check.stdout) if check.stdout.strip() else []
            if isinstance(found, dict):
                found = [found]
            if any(int(item.get('ProcessId') or 0) != os.getpid() for item in found):
                return {'ok': False, 'reason': 'validation_desktop_or_runner_still_active'}
            # The native owner has an independent desktop fence.  Reconcile
            # only this exact interrupted task through its own public API.
            from alyx_interaction_runtime.native_owner.bridge import NativeBridge
            from alyx_interaction_runtime.native_owner.enqueue import native_owner_db_path
            from alyx_interaction_runtime.native_owner.store import NativeTaskStore
            native_db = native_owner_db_path()
            if not native_db.is_file():
                return {'ok': False, 'reason': 'validation_native_owner_unavailable'}
            store = NativeTaskStore.open(str(native_db))
            try:
                native = store.status(task_id)
                if native:
                    if (native.get('task_type') != 'qqma_recharge_dispatch'
                            or native.get('business_id') != order_id):
                        return {'ok': False, 'reason': 'validation_native_identity_mismatch'}
                    epoch = int(native.get('claim_epoch') or 0)
                    if native.get('state') in {'HELD_AMBIGUOUS', 'CANCELLED'}:
                        if not store.get_operator_release(task_id, epoch):
                            NativeBridge(store).operator_release(
                                task_id, expected_claim_epoch=epoch, operator=operator,
                                reason='interrupted no-purchase validation recovery',
                                quiescence_evidence='AIR task stopped; native desktop and bridge processes absent; authorization skipped',
                            )
                    elif native.get('state') not in {'SUCCEEDED', 'FAILED'}:
                        return {'ok': False, 'reason': 'validation_native_task_not_terminal'}
            finally:
                store.db.close()
        except Exception as exc:
            return {'ok': False, 'reason': f'validation_recovery_evidence_unavailable:{exc.__class__.__name__}'}
        with _lock():
            current = _read()
            if any(current.get(k) != record.get(k) for k in ('state', 'task_id', 'order_id', 'submission_run_id')):
                return {'ok': False, 'reason': 'validation_lease_changed'}
            current.update(state='ABANDONED', last_error='', cleanup={
                'confirmed_by': 'stopped_validation_no_purchase_and_desktop_exited',
                'operator_user_id': operator, 'air_task_state': task['state'], 'at': _now(),
                'account_logout_verified': False,
            })
            _write(current)
        audit('qqma_recharge_validation_abandoned', task_id=task_id, order_id=order_id, operator_user_id=operator)
        return {'ok': True, 'state': 'ABANDONED', 'account_logout_verified': False}


def abandon_unclaimed_validation(*, task_id: str, air_task_id: str, operator_user_id: str) -> dict[str, Any]:
    """Reconcile a cancelled validation with a failed AIR turn and zero native actions."""
    if os.name != 'nt':
        return {'ok': False, 'reason': 'native_windows_process_check_required'}
    task_id, air_task_id, operator = (str(v or '').strip() for v in (task_id, air_task_id, operator_user_id))
    if not task_id or not air_task_id or not operator:
        return {'ok': False, 'reason': 'missing_task_or_operator'}
    with qqma_desktop_lane.locked(), _execution_lock(blocking=False) as owner:
        if not owner:
            return {'ok': False, 'reason': 'fixed_recharge_session_lane_busy'}
        with _lock():
            record = _read()
        order_id = str(record.get('order_id') or '')
        bound = (record.get('state') in {'RUNNING', 'HOLD_TERMINAL_EVIDENCE'}
                 and record.get('submission_run_id') == air_task_id)
        unconfirmed = (record.get('state') == 'HOLD_SUBMISSION_UNCONFIRMED'
                       and not record.get('submission_run_id') and not record.get('candidate_run_id'))
        if (not (bound or unconfirmed) or record.get('task_id') != task_id
                or task_id != f'qqma-recharge-{order_id}' or not order_id.startswith('ARMVAL')):
            return {'ok': False, 'reason': 'not_matching_unconfirmed_validation'}
        try:
            from alyx_interaction_runtime.app import air_mcp_client
            from alyx_interaction_runtime.native_owner.enqueue import native_owner_db_path
            from alyx_interaction_runtime.native_owner.store import NativeTaskStore
            from plugins.arsenal import arsenal_orders, qqma_recharge_dispatcher, qqma_recharge_runner
            order = arsenal_orders.get_order(order_id) or {}
            if order.get('status') != 'cancelled' or not arsenal_orders._is_validation_recharge_order(order):
                return {'ok': False, 'reason': 'validation_order_not_cancelled'}
            paths = qqma_recharge_runner.artifact_paths(task_id)
            dispatch = (json.loads(paths['dispatch'].read_text(encoding='utf-8'))
                        if paths['dispatch'].is_file() else arsenal_orders._existing_qqma_recharge_dispatch(order_id) or {})
            if (dispatch.get('task_id') != task_id or dispatch.get('source_order_id') != order_id
                    or (dispatch.get('final_purchase_execution') or {}).get('skip_click_execution') is not True):
                return {'ok': False, 'reason': 'validation_no_purchase_evidence_missing'}
            status = air_mcp_client.call_tool('air.runtime_status', {})
            task = (air_mcp_client.call_tool('air.task.status', {'account_id': status['account_id'], 'task_id': air_task_id}).get('task') or {})
            if (task.get('task_id') != air_task_id or task.get('state') != 'failed'
                    or task.get('session_id') != qqma_recharge_dispatcher._recharge_session_key_for_order(order_id)):
                return {'ok': False, 'reason': 'validation_air_task_identity_or_state_mismatch'}
            command = ("Get-CimInstance Win32_Process | Where-Object { "
                       "$_.Name -match '^(wotblitz|worldoftanksblitz)\\.exe$' -or "
                       "($_.Name -match '^(python|pythonw)\\.exe$' -and "
                       "$_.CommandLine -match 'qqma_recharge|native_owner[.]bridge') } | "
                       "Select-Object ProcessId,Name | ConvertTo-Json -Compress")
            check = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                                   capture_output=True, text=True, timeout=20, check=True)
            found = json.loads(check.stdout) if check.stdout.strip() else []
            if isinstance(found, dict):
                found = [found]
            if any(int(item.get('ProcessId') or 0) != os.getpid() for item in found):
                return {'ok': False, 'reason': 'validation_desktop_or_runner_still_active'}
            db = native_owner_db_path()
            if not db.is_file():
                return {'ok': False, 'reason': 'validation_native_owner_unavailable'}
            store = NativeTaskStore.open(str(db))
            try:
                native = store.status(task_id)
                if native and (native.get('task_type') != 'qqma_recharge_dispatch' or native.get('business_id') != order_id
                        or native.get('state') not in {'QUEUED', 'CANCELLED'} or int(native.get('claim_epoch') or 0) != 0
                        or store.tool_invocations(task_id, 0)):
                    return {'ok': False, 'reason': 'validation_native_task_not_pristine'}
                if native and native['state'] == 'QUEUED':
                    store.cancel_queued(task_id, expected_task_type=native['task_type'], expected_business_id=order_id,
                                        expected_dispatch_id=native['dispatch_id'], expected_payload_sha256=native['payload_sha256'],
                                        result={'reason': 'cancelled failed no-purchase validation'},
                                        evidence={'air_task_id': air_task_id, 'native_actions': 0})
            finally:
                store.db.close()
        except Exception as exc:
            return {'ok': False, 'reason': f'validation_recovery_evidence_unavailable:{exc.__class__.__name__}'}
        with _lock():
            current = _read()
            if any(current.get(k) != record.get(k) for k in ('state', 'task_id', 'order_id', 'submission_run_id', 'candidate_run_id')):
                return {'ok': False, 'reason': 'validation_lease_changed'}
            current.update(state='ABANDONED', last_error='', cleanup={
                'confirmed_by': 'cancelled_validation_air_failed_native_unclaimed_desktop_exited',
                'operator_user_id': operator, 'air_task_id': air_task_id, 'at': _now(),
                'account_logout_verified': False,
            })
            _write(current)
        audit('qqma_recharge_validation_abandoned', task_id=task_id, order_id=order_id, operator_user_id=operator)
        return {'ok': True, 'state': 'ABANDONED', 'account_logout_verified': False}


def _catalog_lane_available() -> bool:
    # Imported lazily to avoid coupling module initialization of both lifecycle owners.
    from plugins.arsenal import arsenal_session_lifecycle

    lease = arsenal_session_lifecycle.load_lease()
    return not str(lease.get('owner_run_id') or '').strip() or bool(lease.get('released_at'))


def acquire_submission(dispatch: dict[str, Any], *, operator_user_id: str) -> dict[str, Any]:
    """Reserve the fixed lane before a submit; never infer ownership from history."""
    identity = _dispatch_identity(dispatch, operator_user_id)
    with qqma_desktop_lane.locked(), _execution_lock(blocking=False) as owner:
        if not owner:
            return {'acquired': False, 'reason': 'fixed_recharge_session_lane_busy'}
        with _lock():
            record = _read()
            if record and str(record.get('state') or '') not in _REUSABLE_STATES:
                same = all(record.get(key) == identity.get(key) for key in ('task_id', 'order_id', 'operator_user_id'))
                if same and str(record.get('state') or '') == 'RESERVED':
                    return {'acquired': True, 'idempotent': True, 'record': dict(record)}
                return {'acquired': False, 'reason': 'fixed_recharge_session_lane_busy', 'record': dict(record)}
        if not _catalog_lane_available():
            return {'acquired': False, 'reason': 'qqma_desktop_lane_held:catalog'}
        backend = SESSION_BACKEND
        record = {
            **identity,
            'state': 'RESERVED',
            'session_backend': backend,
            'created_at': _now(),
            'submission_run_id': '',
            'session_identity': {'backend': backend, 'session_key': RECHARGE_SESSION_KEY},
            'terminal_evidence': {},
            'terminal_report_path': _terminal_report_path(dispatch),
            'delete_attempts': 0,
            'last_error': '',
        }
        if backend == 'air_mcp':
            with _lock():
                _write(record)
            audit('qqma_recharge_session_lease_reserved', task_id=identity['task_id'], order_id=identity['order_id'])
            return {'acquired': True, 'idempotent': False, 'record': record}
        try:
            existing = session_cli.describe_session_identity(RECHARGE_SESSION_KEY, agent_id=RECHARGE_AGENT_ID)
        except Exception as exc:
            return {'acquired': False, 'reason': f'fixed_recharge_session_preflight_unavailable:{exc.__class__.__name__}'}
        if existing.get('exists'):
            # A fixed session with no durable lease is legacy/foreign. Never
            # adopt, reset, or delete it merely to make a new order proceed.
            return {'acquired': False, 'reason': 'fixed_recharge_session_existing_unowned', 'observed_identity': _identity(existing)}
        # Persist before reset: an acknowledgement timeout cannot safely be
        # retried, and a subsequent submission must never adopt its unknown
        # incarnation.  The fixed lane begins only after reset + describe
        # supply a real official lifecycle revision.
        with _lock():
            _write(record)
        try:
            session_cli.reset_session(RECHARGE_SESSION_KEY, agent_id=RECHARGE_AGENT_ID)
            created = session_cli.describe_session_identity(RECHARGE_SESSION_KEY, agent_id=RECHARGE_AGENT_ID)
        except Exception as exc:
            record.update(state='HOLD_RESET_UNCONFIRMED', last_error=f'reset_or_describe:{exc.__class__.__name__}')
            with _lock():
                _write(record)
            return {'acquired': False, 'reason': 'fixed_recharge_session_reset_unconfirmed', 'record': dict(record)}
        if (
            not created.get('exists')
            or not str(created.get('sessionId') or '').strip()
            or not str(created.get('lifecycleRevision') or '').strip()
            or not isinstance(created.get('updatedAt'), int)
        ):
            record.update(state='HOLD_RESET_UNCONFIRMED', last_error='reset_did_not_create_session')
            with _lock():
                _write(record)
            return {'acquired': False, 'reason': 'fixed_recharge_session_reset_unconfirmed', 'record': dict(record)}
        record.update(state='RESERVED', session_identity=_identity(created))
        with _lock():
            _write(record)
    audit('qqma_recharge_session_lease_reserved', task_id=identity['task_id'], order_id=identity['order_id'])
    return {'acquired': True, 'idempotent': False, 'record': record}


def _owned_reserved(record: dict[str, Any], dispatch: dict[str, Any]) -> bool:
    return (
        str(record.get('state') or '') == 'RESERVED'
        and str(record.get('task_id') or '') == str(dispatch.get('task_id') or '')
        and str(record.get('order_id') or '') == str(dispatch.get('source_order_id') or '')
    )


def _claim_submission(dispatch: dict[str, Any]) -> dict[str, Any]:
    """Claim the one model submit for an already-reserved fixed lane."""
    with _lock():
        record = _read()
        if not _owned_reserved(record, dispatch):
            return {'ok': False, 'reason': 'recharge_session_submit_not_reserved', 'record': dict(record)}
        record.update(state='SUBMIT_IN_FLIGHT', submit_claimed_at=_now())
        _write(record)
        return {'ok': True, 'record': record}


@contextlib.contextmanager
def submission_execution(dispatch: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Own one submit from durable claim through its binding result."""
    with _execution_lock(blocking=False) as owner:
        if not owner:
            yield {'ok': False, 'reason': 'recharge_session_submit_in_flight'}
            return
        yield _claim_submission(dispatch)


def bind_submission(
    dispatch: dict[str, Any], submission: dict[str, Any], *, execution_owned: bool = False,
) -> dict[str, Any]:
    """Bind a confirmed submit to one Gateway incarnation, else fail closed."""
    submitted = bool(submission.get('submitted'))
    run_id = str(submission.get('run_id') or '').strip()
    @contextlib.contextmanager
    def owned_or_new_execution() -> Iterator[bool]:
        if execution_owned:
            yield True
            return
        with _execution_lock(blocking=True) as owner:
            yield owner

    with owned_or_new_execution() as owner:
        if not owner:
            return {'ok': False, 'reason': 'recharge_session_lane_busy'}
        with _lock():
            record = _read()
            if (
                str(record.get('state') or '') != 'SUBMIT_IN_FLIGHT'
                or str(record.get('task_id') or '') != str(dispatch.get('task_id') or '')
                or str(record.get('order_id') or '') != str(dispatch.get('source_order_id') or '')
            ):
                return {'ok': False, 'reason': 'recharge_session_lease_not_reserved', 'record': dict(record)}
            if not submitted:
                # Persistent transport reports cannot prove the Gateway did not
                # accept the request. Retain the reserve for read-only recovery.
                record.update(state='HOLD_SUBMISSION_UNCONFIRMED', candidate_run_id=str(submission.get('candidate_run_id') or ''), last_error=f"submit_not_confirmed:{str(submission.get('reason') or '')[:180]}")
                _write(record)
                return {'ok': False, 'reason': 'submission_not_confirmed', 'record': record}
            if not run_id:
                record.update(state='HOLD_SUBMISSION_UNCONFIRMED', last_error='submitted_without_run_id')
                _write(record)
                return {'ok': False, 'reason': 'submitted_without_run_id', 'record': record}
            # Persist the returned run before the first read RPC. A timeout here
            # is recoverable observation work, never grounds for erasing it.
            record.update(state='SUBMITTED_UNVERIFIED', submission_run_id=run_id)
            _write(record)
        if _retained_session_backend(record):
            record.update(state='RUNNING', submission_run_id=run_id)
            with _lock():
                _write(record)
            audit('qqma_recharge_session_submission_bound', task_id=record['task_id'], order_id=record['order_id'], run_id=run_id)
            return {'ok': True, 'record': record}
        try:
            snapshot = session_cli.describe_session_identity(RECHARGE_SESSION_KEY, agent_id=RECHARGE_AGENT_ID)
        except Exception as exc:
            record.update(last_error=f'describe_after_submit:{exc.__class__.__name__}')
            with _lock():
                _write(record)
            return {'ok': True, 'pending_reconciliation': True, 'reason': 'session_identity_unavailable', 'record': record}
        classification = _submitted_run_classification(snapshot, record)
        if classification == 'conflict':
            record.update(state='HOLD_SUBMISSION_UNCONFIRMED', last_error='submitted_run_identity_mismatch', observed_identity=_identity(snapshot))
            with _lock():
                _write(record)
            return {'ok': False, 'reason': 'submitted_run_identity_mismatch', 'record': record}
        if classification == 'pending':
            record.update(last_error='submitted_run_metadata_pending', observed_identity=_identity(snapshot))
            with _lock():
                _write(record)
            return {'ok': True, 'pending_reconciliation': True, 'reason': 'submitted_run_metadata_pending', 'record': record}
        record.update(state='RUNNING', submission_run_id=run_id, session_identity=_identity(snapshot))
        with _lock():
            _write(record)
    audit('qqma_recharge_session_submission_bound', task_id=record['task_id'], order_id=record['order_id'], run_id=run_id)
    return {'ok': True, 'record': record}


def mark_submission_unknown(dispatch: dict[str, Any], *, error: Exception | str) -> None:
    with _lock():
        record = _read()
        if (
            str(record.get('state') or '') == 'SUBMIT_IN_FLIGHT'
            and str(record.get('task_id') or '') == str(dispatch.get('task_id') or '')
            and str(record.get('order_id') or '') == str(dispatch.get('source_order_id') or '')
        ):
            record.update(state='HOLD_SUBMISSION_UNCONFIRMED', last_error=f'submit_exception:{str(error)[:240]}')
            _write(record)


def mark_submission_rejected(dispatch: dict[str, Any], *, error: Exception | str) -> None:
    """Retain the desktop lane after a definitive pre-task AIR rejection.

    Unlike a timeout or reset, a structured MCP tool error proves that AIR
    returned before ``air.task.submit`` created a task. The lane still remains
    held until the exact order supplies verified logout terminal evidence.
    """
    with _lock():
        record = _read()
        if (
            str(record.get('state') or '') == 'SUBMIT_IN_FLIGHT'
            and str(record.get('task_id') or '') == str(dispatch.get('task_id') or '')
            and str(record.get('order_id') or '') == str(dispatch.get('source_order_id') or '')
            and not str(record.get('submission_run_id') or '')
        ):
            record.update(
                state='HOLD_SUBMISSION_REJECTED',
                last_error=f'submit_rejected_before_task:{str(error)[:240]}',
            )
            _write(record)


def record_definitive_submission_rejection(
    dispatch: dict[str, Any], *, operator_evidence: str,
) -> dict[str, Any]:
    """Upgrade one legacy unknown hold after operator-verified server rejection.

    This never releases the lane by itself. Exact safe terminal evidence is
    still required by :func:`mark_terminal` before the lane becomes reusable.
    """
    evidence = str(operator_evidence or '').strip()
    if not evidence:
        return {'ok': False, 'reason': 'submission_rejection_evidence_missing'}
    with _lock():
        record = _read()
        if (
            str(record.get('state') or '') != 'HOLD_SUBMISSION_UNCONFIRMED'
            or str(record.get('task_id') or '') != str(dispatch.get('task_id') or '')
            or str(record.get('order_id') or '') != str(dispatch.get('source_order_id') or '')
            or str(record.get('submission_run_id') or '')
        ):
            return {'ok': False, 'reason': 'submission_rejection_identity_mismatch'}
        record.update(
            state='HOLD_SUBMISSION_REJECTED',
            submission_rejection_evidence={
                'source': 'operator_verified_air_mcp_tool_rejection',
                'detail': evidence[:500],
                'recorded_at': _now(),
            },
            last_error='submission_rejection_confirmed_before_task',
        )
        _write(record)
    return {'ok': True, 'record': record}


def _terminal_evidence(paths: dict[str, Path], result: dict[str, Any]) -> dict[str, Any]:
    result = result.get('auto_terminal_result') if isinstance(result.get('auto_terminal_result'), dict) else result
    status = str(result.get('status') or '').strip()
    report_path = paths.get('intervention_report')
    if isinstance(report_path, Path) and report_path.exists():
        try:
            report = json.loads(report_path.read_text(encoding='utf-8'))
        except Exception:
            report = {}
        if isinstance(report, dict):
            status = str(report.get('status') or status).strip()
    return {
        'status': status,
        'report_path': str(report_path or ''),
        'recorded_at': _now(),
        'result_terminal': bool(result.get('terminal', True)),
        'notification_owner': str(result.get('notification_owner') or ''),
    }


def mark_terminal(dispatch: dict[str, Any], paths: dict[str, Path], result: dict[str, Any]) -> dict[str, Any]:
    """Persist terminal business evidence; the AIR adapter retains its session."""
    evidence = _terminal_evidence(paths, result)
    with _lock():
        record = _read()
        state = str(record.get('state') or '')
        if (
            not record
            or state not in {
                'RUNNING', 'HOLD_SUBMISSION_REJECTED',
                'HOLD_TERMINAL_EVIDENCE', 'TERMINAL_PENDING_DELETE',
            }
            or str(record.get('task_id') or '') != str(dispatch.get('task_id') or '')
            or str(record.get('order_id') or '') != str(dispatch.get('source_order_id') or '')
            or (state == 'HOLD_SUBMISSION_REJECTED' and str(record.get('submission_run_id') or ''))
        ):
            return {'ok': False, 'reason': 'no_bound_recharge_session_lease'}
        status = str(evidence.get('status') or '')
        report = _terminal_report_from_path(str(evidence.get('report_path') or ''))
        if (
            status not in _SAFE_TERMINAL_STATUSES
            or 'unknown' in status or 'unverified' in status
            or str(report.get('task_id') or '') != str(record.get('task_id') or '')
            or str(report.get('source_order_id') or '') != str(record.get('order_id') or '')
            or not _verified_logout_and_payment(paths, status)
        ):
            record.update(state='HOLD_TERMINAL_EVIDENCE', terminal_evidence=evidence, last_error=f'unsafe_terminal_status:{status}')
            _write(record)
            return {'ok': False, 'reason': 'terminal_evidence_not_safe', 'record': record}
        if _retained_session_backend(record) and record.get('operator_completion_request'):
            record.update(state='HOLD_TERMINAL_EVIDENCE', terminal_evidence=evidence,
                          last_error='waiting_for_model_stop')
        elif _retained_session_backend(record):
            record.update(state='COMPLETE', terminal_evidence=evidence, cleanup={
                'confirmed_by': 'business_terminal_air_mcp_session_retained', 'at': _now(),
            })
        else:
            record.update(state='TERMINAL_PENDING_DELETE', terminal_evidence=evidence)
        _write(record)
    return {'ok': True, 'record': record}


def _terminal_report_from_path(raw_path: str) -> dict[str, Any]:
    path = Path(str(raw_path or ''))
    if not path.exists() or not path.is_file():
        return {}
    try:
        report = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}
    return report if isinstance(report, dict) else {}


def _terminal_report_from_record(record: dict[str, Any]) -> dict[str, Any]:
    evidence = record.get('terminal_evidence') if isinstance(record.get('terminal_evidence'), dict) else {}
    report = _terminal_report_from_path(str(evidence.get('report_path') or record.get('terminal_report_path') or ''))
    if report:
        return report
    # A Windows worker may persist its absolute path in a lease later read by
    # the Linux AIR container.  Derive the same task's artifact from this
    # process's configured artifact root; report identity is checked below.
    task_id = str(record.get('task_id') or '')
    if not task_id:
        return {}
    try:
        return _terminal_report_from_path(_terminal_report_path({'task_id': task_id}))
    except Exception:
        return {}


def _verified_logout_and_payment(paths: dict[str, Path], status: str) -> bool:
    from plugins.arsenal.qqma_recharge_login_worker import _logout_completed, _payment_authorization_completed, _payment_authorization_click_skipped
    if not _logout_completed(paths):
        return False
    if status in {
        'aborted_by_qqma', 'product_out_of_stock', 'order_cancelled_by_operator',
        'order_completed_by_operator',
    }:
        return True
    return bool(_payment_authorization_completed(paths) or _payment_authorization_click_skipped(paths))


def _qq_master_logout_evidence(record: dict[str, Any]) -> dict[str, Any]:
    evidence = record.get('operator_logout_evidence')
    if not isinstance(evidence, dict):
        return {}
    if (
        evidence.get('verified') is not True
        or str(evidence.get('source') or '') not in {_QQ_MASTER_LOGOUT_EVIDENCE_SOURCE, _OPERATOR_CONFIRMED_LOGOUT_SOURCE}
        or str(evidence.get('order_id') or '') != str(record.get('order_id') or '')
        or not str(evidence.get('operator_user_id') or '').strip()
        or not str(evidence.get('recorded_at') or '').strip()
    ):
        return {}
    return dict(evidence)


def record_operator_logout_evidence(order_id: str, operator_user_id: str, *, confirmed_logout: bool = False) -> dict[str, Any]:
    """Record the QQ master ``完成订单`` command as explicit logout evidence.

    The evidence only applies to the already-bound fixed lane for the same
    order. Session deletion remains fenced by Gateway identity and quiescence
    in ``sweep_once``.
    """
    normalized_order_id = str(order_id or '').strip()
    normalized_operator = str(operator_user_id or '').strip()
    if not normalized_order_id or not normalized_operator:
        return {'ok': False, 'recorded': False, 'reason': 'missing_order_or_operator'}
    try:
        from plugins.arsenal import arsenal_orders

        order = arsenal_orders.get_order(normalized_order_id) or {}
    except Exception as exc:
        return {
            'ok': False,
            'recorded': False,
            'reason': f'completed_order_unavailable:{exc.__class__.__name__}',
        }
    order_status = str(order.get('status') or '')
    if order_status != 'completed' and not (order_status == 'cancelled' and confirmed_logout is True):
        return {'ok': False, 'recorded': False, 'reason': 'order_not_completed'}
    if str(order.get('order_type') or '') == 'merit_recharge':
        return {'ok': True, 'recorded': False, 'reason': 'non_qqma_order'}

    evidence = {
        'verified': True,
        'source': _OPERATOR_CONFIRMED_LOGOUT_SOURCE if confirmed_logout else _QQ_MASTER_LOGOUT_EVIDENCE_SOURCE,
        'order_id': normalized_order_id,
        'operator_user_id': normalized_operator,
        'recorded_at': _now(),
    }
    with _lock():
        record = _read()
        if not record:
            return {'ok': True, 'recorded': False, 'reason': 'no_recharge_session_lease'}
        if str(record.get('order_id') or '') != normalized_order_id:
            return {'ok': True, 'recorded': False, 'reason': 'different_recharge_session_order'}
        if str(record.get('state') or '') in _REUSABLE_STATES:
            return {'ok': True, 'recorded': False, 'reason': 'recharge_session_already_cleaned'}
        if not confirmed_logout and _retained_session_backend(record):
            # The master completed the order; request the exact model turn to
            # stop. Its native lease must be released before the lane is reused.
            record['operator_completion_request'] = {
                'order_id': normalized_order_id, 'operator_user_id': normalized_operator,
                'recorded_at': _now(),
            }
            if record.get('state') == 'RESERVED' and not record.get('submission_run_id'):
                record.update(state='COMPLETE', last_error='')
            elif record.get('submission_run_id'):
                record.update(state='HOLD_TERMINAL_EVIDENCE', last_error='waiting_for_model_stop')
            _write(record)
            _COORDINATOR_WAKE.set()
            return {'ok': True, 'recorded': True, 'state': record.get('state'), 'requires_sweep': True}
        record['operator_logout_evidence'] = evidence
        if confirmed_logout and order_status == 'cancelled':
            _write(record)
            return {'ok': True, 'recorded': True, 'state': str(record.get('state') or ''), 'requires_sweep': True}
        if str(record.get('state') or '') in {
            'RESERVED', 'RUNNING', 'HOLD_TERMINAL_EVIDENCE', 'TERMINAL_PENDING_DELETE',
        }:
            terminal_evidence = {
                'status': 'order_completed_by_operator',
                'source': _QQ_MASTER_LOGOUT_EVIDENCE_SOURCE,
                'order_status': 'completed',
                'report_path': '',
                'recorded_at': evidence['recorded_at'],
                'logout_evidence': evidence,
            }
            if _retained_session_backend(record):
                record.update(
                    state='COMPLETE',
                    last_error='',
                    terminal_evidence=terminal_evidence,
                    cleanup={
                        'confirmed_by': 'qq_master_logout_evidence_air_mcp_session_retained',
                        'at': _now(),
                    },
                )
            else:
                record.update(
                    state='TERMINAL_PENDING_DELETE',
                    last_error='',
                    terminal_evidence=terminal_evidence,
                )
        _write(record)
    audit(
        'qqma_recharge_operator_logout_evidence_recorded',
        task_id=str(record.get('task_id') or ''),
        order_id=normalized_order_id,
        operator_user_id=normalized_operator,
    )
    cleanup = sweep_once()
    return {
        'ok': True,
        'recorded': True,
        'cleanup': cleanup,
        'state': str(cleanup.get('state') or state().get('state') or ''),
    }


def _refresh_terminal_from_artifact(record: dict[str, Any]) -> dict[str, Any]:
    if str(record.get('state') or '') not in {'RUNNING', 'HOLD_TERMINAL_EVIDENCE', 'TERMINAL_PENDING_DELETE'}:
        return record
    report = _terminal_report_from_record(record)
    if not report:
        return record
    status = str(report.get('status') or '')
    # The report is only a durable terminal claim.  It must still belong to
    # this order and be backed by the runner's logout/payment markers before
    # it may enable a cleanup request after a restart.
    task_id = str(record.get('task_id') or '')
    order_id = str(record.get('order_id') or '')
    try:
        from plugins.arsenal.qqma_recharge_login_worker import _artifact_paths
        paths = _artifact_paths(task_id)
    except Exception:
        return record
    if (
        status in _SAFE_TERMINAL_STATUSES
        and str(report.get('task_id') or '') == task_id
        and str(report.get('source_order_id') or '') == order_id
        and _verified_logout_and_payment(paths, status)
    ):
        existing = record.get('terminal_evidence') if isinstance(record.get('terminal_evidence'), dict) else {}
        if (
            str(record.get('state') or '') == 'TERMINAL_PENDING_DELETE'
            and str(existing.get('status') or '') == status
            and str(existing.get('report_path') or '') == str(record.get('terminal_report_path') or '')
        ):
            return record
        record.update(state='TERMINAL_PENDING_DELETE', terminal_evidence={
            'status': status,
            'report_path': str(record.get('terminal_report_path') or ''),
            'recorded_at': _now(),
            'notification_owner': _terminal_evidence(paths, report.get('last_command_result') or {})['notification_owner'],
        })
    return record


def _refresh_terminal_from_order(record: dict[str, Any]) -> dict[str, Any]:
    """Reconcile a manually closed order without manufacturing a runner report.

    The order store is authoritative for an operator completion/cancellation,
    while the verified logout marker proves the shared game desktop is safe to
    hand to another order.  Gateway identity and quiescence remain mandatory in
    ``sweep_once`` before the fixed session can be deleted or the lane reused.
    """
    current_state = str(record.get('state') or '')
    unsubmitted_reservation = current_state == 'RESERVED' and not str(record.get('submission_run_id') or '')
    if current_state not in {'RESERVED', 'RUNNING', 'HOLD_TERMINAL_EVIDENCE'}:
        return record
    try:
        from plugins.arsenal import arsenal_orders
        order = arsenal_orders.get_order(str(record.get('order_id') or '')) or {}
    except Exception:
        return record
    order_status = str(order.get('status') or '').strip()
    terminal_status = _ORDER_TERMINAL_STATUS_MAP.get(order_status, '')
    if not terminal_status:
        return record
    try:
        from plugins.arsenal.qqma_recharge_login_worker import _artifact_paths
        paths = _artifact_paths(str(record.get('task_id') or ''))
    except Exception:
        return record
    operator_logout_evidence = _qq_master_logout_evidence(record)
    if (
        not unsubmitted_reservation
        and not operator_logout_evidence
        and not _verified_logout_and_payment(paths, terminal_status)
    ):
        error = f'terminal_order_without_verified_logout:{order_status}'
        if record.get('last_error') != error:
            record.update(state='HOLD_TERMINAL_EVIDENCE', last_error=error)
        return record
    record.update(
        state='TERMINAL_PENDING_DELETE',
        last_error='',
        terminal_evidence={
            'status': terminal_status,
            'source': (
                str(operator_logout_evidence.get('source') or '')
                if operator_logout_evidence else 'order_state'
            ),
            'order_status': order_status,
            'report_path': '',
            'recorded_at': _now(),
            **({'logout_evidence': operator_logout_evidence} if operator_logout_evidence else {}),
        },
    )
    return record


def _identity_matches(record: dict[str, Any], snapshot: dict[str, Any]) -> bool:
    identity = record.get('session_identity') if isinstance(record.get('session_identity'), dict) else {}
    if any(snapshot.get(key) != identity.get(key) for key in ('sessionId', 'lifecycleRevision')):
        return False
    submission_run_id = str(record.get('submission_run_id') or '')
    if not submission_run_id:
        return not str(snapshot.get('lastRunId') or '')
    # While a turn is running Gateway identifies its owner through
    # activeWriterRunId; lastRunId is only published after the turn reaches a
    # terminal state.  Reuse the submission classifier so the same run cannot
    # be mistaken for identity drift during that handoff window.
    return _submitted_run_classification(snapshot, record) == 'matched'


def _quiescent_for_delete(snapshot: dict[str, Any], record: dict[str, Any]) -> bool:
    if not str(record.get('submission_run_id') or ''):
        return (
            _identity_matches(record, snapshot)
            and not snapshot.get('hasActiveRun')
            and not snapshot.get('activeRunIds')
            and not str(snapshot.get('lastRunId') or '')
            and snapshot.get('endedAt') is None
            and str(snapshot.get('status') or '') == 'idle'
            and not str(snapshot.get('activeWriterRunId') or '')
        )
    return (
        _identity_matches(record, snapshot)
        and not snapshot.get('hasActiveRun')
        and not snapshot.get('activeRunIds')
        and bool(snapshot.get('endedAt') is not None)
        and str(snapshot.get('status') or '') in {'done', 'failed', 'aborted', 'cancelled'}
        and str(snapshot.get('activeWriterRunId') or '') in {'', str(record.get('submission_run_id') or '')}
    )


def _archive_receipt(result: dict[str, Any], record: dict[str, Any] | None = None) -> dict[str, Any]:
    if result.get('deleted') is not True:
        return {}
    archived = result.get('archived')
    if isinstance(archived, list):
        paths = [str(item).strip() for item in archived if str(item).strip()]
        if paths:
            return {'archived': paths}
        if record is not None and not str(record.get('submission_run_id') or ''):
            return {'archived': [], 'empty_unsubmitted_session': True}
    return {}


def reconcile_native_timeout_release(task_id: str, claim_epoch: int) -> dict[str, Any]:
    """Free resources after a failed or expired native turn was proved quiescent."""
    from alyx_interaction_runtime.native_owner.enqueue import native_owner_db_path
    from alyx_interaction_runtime.native_owner.store import NativeTaskStore
    store = NativeTaskStore.open_readonly(str(native_owner_db_path()))
    try:
        receipt = store.get_operator_release(task_id, claim_epoch)
        task = store.status(task_id)
    finally:
        store.db.close()
    reason = (receipt or {}).get('reason')
    if (reason not in {'native_idle_timeout', 'native_recharge_turn_failed'} or not task
            or task['task_type'] != 'qqma_recharge_dispatch' or task['claim_epoch'] != claim_epoch
            or task['state'] != 'HELD_AMBIGUOUS'):
        raise RuntimeError('native_timeout_release_receipt_mismatch')
    evidence = json.loads(receipt['quiescence_evidence'])
    if evidence.get('source') != 'windows_native_timeout_reaper' or evidence.get('quiescent') is not True:
        raise RuntimeError('native_timeout_quiescence_missing')
    with qqma_desktop_lane.locked(), _execution_lock(blocking=False) as owner:
        if not owner:
            return {'matching_lease': False, 'reconciliation_pending': True}
        with _lock():
            record = _read()
            if not record or record.get('task_id') != task_id:
                return {'matching_lease': False}
            if task['business_id'] != record.get('order_id'):
                raise RuntimeError('native_timeout_order_mismatch')
            if record.get('state') not in _REUSABLE_STATES:
                from plugins.arsenal import arsenal_orders
                arsenal_orders.mark_recharge_for_manual_review(task['business_id'], reason)
                record.update(state='ABANDONED', last_error=reason, cleanup={
                    'confirmed_by': reason, 'claim_epoch': claim_epoch,
                    'native_release_receipt': receipt, 'at': _now(),
                })
                _write(record)
            return {'matching_lease': True, 'state': record['state']}


def sweep_once() -> dict[str, Any]:
    """Reconcile only an already-bound record; never discover legacy sessions."""
    with _execution_lock(blocking=False) as owner:
        if not owner:
            return {'state': state().get('state') or 'IDLE', 'deleted': False, 'busy': True}
        with _lock():
            record = _read()
        if not record:
            return {'state': 'IDLE'}

        if _retained_session_backend(record):
            if (
                str(record.get('state') or '') == 'HOLD_SUBMISSION_UNCONFIRMED'
                and not str(record.get('submission_run_id') or '')
                and not str(record.get('candidate_run_id') or '')
                and str(record.get('last_error') or '') in {
                    'submit_exception:arsenal framework bridge is not configured',
                    'submit_exception:runtime_root_required',
                }
            ):
                record.update(
                    state='COMPLETE',
                    cleanup={
                        'confirmed_by': 'pre_submit_runtime_precondition',
                        'at': _now(),
                    },
                )
                with _lock():
                    _write(record)
                return {'state': 'COMPLETE', 'deleted': False, 'session_retained': True}
            if str(record.get('state') or '') == 'SUBMIT_IN_FLIGHT':
                try:
                    claimed_at = datetime.fromisoformat(str(record.get('submit_claimed_at') or '')).timestamp()
                except (TypeError, ValueError, OverflowError):
                    claimed_at = 0.0
                if claimed_at > 0 and time.time() - claimed_at < SUBMISSION_RECOVERY_GRACE_SECONDS:
                    return {'state': 'SUBMIT_IN_FLIGHT', 'deleted': False, 'session_retained': True}
                record.update(state='HOLD_SUBMISSION_UNCONFIRMED', last_error='submit_outcome_unconfirmed_after_restart')
                with _lock():
                    _write(record)
            # The retained AIR session still owns a fixed desktop lease.  A
            # coordinator restart must reconcile durable business evidence,
            # rather than leave a safely finished lease RUNNING indefinitely.
            if str(record.get('state') or '') in {'RUNNING', 'HOLD_TERMINAL_EVIDENCE'}:
                before = json.dumps(record, ensure_ascii=False, sort_keys=True)
                if record.get('operator_completion_request'):
                    request = record['operator_completion_request']
                    task_id = str(record.get('task_id') or '')
                    valid_task_id = (task_id == f"qqma-recharge-{record.get('order_id')}"
                                     and all(c.isascii() and (c.isalnum() or c in '-_') for c in task_id))
                    receipt_path = RUNS_DIR / f'{task_id}.operator-release.json' if valid_task_id else None
                    try:
                        receipt = json.loads(receipt_path.read_text(encoding='utf-8')) if receipt_path else {}
                    except (OSError, ValueError):
                        receipt = {}
                    if (valid_task_id and isinstance(receipt, dict)
                            and receipt.get('task_id') == task_id
                            and receipt.get('order_id') == record.get('order_id')
                            and receipt.get('submission_run_id') == record.get('submission_run_id')
                            and receipt.get('request_recorded_at') == request.get('recorded_at')
                            and isinstance(receipt.get('claim_epoch'), int)
                            and not isinstance(receipt.get('claim_epoch'), bool)
                            and (receipt['claim_epoch'] > 0 or
                                 (receipt['claim_epoch'] == 0 and receipt.get('preclaim') is True))
                            and receipt.get('released') is True):
                        record.update(state='COMPLETE', last_error='', cleanup={
                            'confirmed_by': 'interrupted_model_native_release',
                            'claim_epoch': receipt['claim_epoch'], 'at': _now(),
                        })
                        with _lock():
                            _write(record)
                        return {'state': 'COMPLETE', 'deleted': False, 'session_retained': True}
                    try:
                        from alyx_interaction_runtime.app import air_mcp_client
                        account = air_mcp_client.call_tool('air.runtime_status', {})
                        task_id = str(record.get('submission_run_id') or '')
                        response = air_mcp_client.call_tool('air.task.status', {
                            'account_id': str(account.get('account_id') or ''), 'task_id': task_id,
                        })
                        task = response.get('task') if isinstance(response.get('task'), dict) else {}
                        released = (task.get('state') == 'completed' or
                                    (task.get('state') == 'failed' and
                                     task.get('failure_reason') == 'operator_completed_native_released'))
                        if task_id and task.get('task_id') == task_id and released:
                            record.update(state='COMPLETE', last_error='', cleanup={
                                'confirmed_by': 'model_terminal_and_native_release', 'at': _now(),
                            })
                            with _lock():
                                _write(record)
                    except Exception:
                        pass
                    return {'state': str(record.get('state') or 'IDLE'), 'deleted': False, 'session_retained': True}
                record = _refresh_terminal_from_artifact(record)
                record = _refresh_terminal_from_order(record)
                if str(record.get('state') or '') == 'TERMINAL_PENDING_DELETE':
                    try:
                        from alyx_interaction_runtime.app import air_mcp_client
                        account = air_mcp_client.call_tool('air.runtime_status', {})
                        task_id = str(record.get('submission_run_id') or '')
                        response = air_mcp_client.call_tool('air.task.status', {
                            'account_id': str(account.get('account_id') or ''),
                            'task_id': task_id,
                        })
                        task = response.get('task') if isinstance(response.get('task'), dict) else {}
                        terminal = str(task.get('state') or '') in {'completed', 'failed', 'cancelled'}
                        if task_id and str(task.get('task_id') or '') == task_id and terminal:
                            record.update(state='COMPLETE', last_error='', cleanup={
                                'confirmed_by': 'business_terminal_and_air_task_terminal_session_retained',
                                'at': _now(),
                            })
                        else:
                            record.update(state='HOLD_TERMINAL_EVIDENCE', last_error='air_task_not_terminal')
                    except Exception:
                        record.update(state='HOLD_TERMINAL_EVIDENCE', last_error='air_task_status_unavailable')
                if json.dumps(record, ensure_ascii=False, sort_keys=True) != before:
                    with _lock():
                        _write(record)
            return {'state': str(record.get('state') or 'IDLE'), 'deleted': False, 'session_retained': True}

        def persist() -> None:
            with _lock():
                _write(record)

        prior_state = str(record.get('state') or '')
        if prior_state == 'RESET_IN_FLIGHT':
            # A process died between persisting reset intent and its official
            # receipt. Do not infer whether Gateway created an incarnation.
            record.update(state='HOLD_RESET_UNCONFIRMED', last_error='reset_outcome_unconfirmed_after_restart')
            persist()
            return {'state': record['state'], 'deleted': False}
        if prior_state == 'SUBMIT_IN_FLIGHT':
            record.update(state='HOLD_SUBMISSION_UNCONFIRMED', last_error='submit_outcome_unconfirmed_after_restart')
            persist()
            return {'state': record['state'], 'deleted': False}
        if prior_state == 'SUBMITTED_UNVERIFIED':
            try:
                submitted_snapshot = session_cli.describe_session_identity(RECHARGE_SESSION_KEY, agent_id=RECHARGE_AGENT_ID)
            except Exception:
                return {'state': prior_state, 'deleted': False}
            classification = _submitted_run_classification(submitted_snapshot, record)
            if classification == 'matched':
                record.update(state='RUNNING', session_identity=_identity(submitted_snapshot))
                persist()
            elif classification == 'conflict':
                record.update(state='HOLD_SUBMISSION_UNCONFIRMED', last_error='submitted_run_identity_mismatch', observed_identity=_identity(submitted_snapshot))
                persist()
                return {'state': record['state'], 'deleted': False}
            else:
                if record.get('last_error') != 'submitted_run_metadata_pending':
                    record.update(last_error='submitted_run_metadata_pending', observed_identity=_identity(submitted_snapshot))
                    persist()
                return {'state': 'SUBMITTED_UNVERIFIED', 'deleted': False}
        if prior_state == 'HOLD_IDENTITY_DRIFT':
            try:
                held_snapshot = session_cli.describe_session_identity(
                    RECHARGE_SESSION_KEY, agent_id=RECHARGE_AGENT_ID,
                )
            except Exception:
                return {'state': prior_state, 'deleted': False}
            if _submitted_run_classification(held_snapshot, record) != 'matched':
                held_identity = _identity(held_snapshot)
                if record.get('observed_identity') != held_identity:
                    record.update(observed_identity=held_identity)
                    persist()
                return {'state': prior_state, 'deleted': False}
            # Only the exact reserved incarnation and submitted run may leave
            # the hold.  Terminal evidence, quiescence and the official
            # conditional delete are still rechecked below.
            held_from_state = str(record.get('identity_hold_from_state') or '')
            delete_attempts = int(record.get('delete_attempts') or 0)
            if held_from_state == 'DELETE_IN_FLIGHT' or delete_attempts:
                record.update(
                    state='HOLD_DELETE_OUTCOME_UNKNOWN',
                    last_error='identity_recovered_after_delete_attempt_outcome_unknown',
                    observed_identity=_identity(held_snapshot),
                )
                persist()
                return {'state': record['state'], 'deleted': False}
            recovered_state = (
                'TERMINAL_PENDING_DELETE'
                if isinstance(record.get('terminal_evidence'), dict) and record.get('terminal_evidence')
                else 'RUNNING'
            )
            record.update(
                state=recovered_state,
                last_error='',
                observed_identity=_identity(held_snapshot),
            )
            persist()
            prior_state = recovered_state
        if prior_state == 'HOLD_DELETE_OUTCOME_UNKNOWN':
            delete_response = record.get('delete_response') if isinstance(record.get('delete_response'), dict) else {}
            receipt = _archive_receipt(delete_response, record)
            if receipt.get('empty_unsubmitted_session') is True:
                try:
                    deleted_snapshot = session_cli.describe_session_identity(
                        RECHARGE_SESSION_KEY, agent_id=RECHARGE_AGENT_ID,
                    )
                except Exception:
                    return {'state': prior_state, 'deleted': False}
                if not deleted_snapshot.get('exists'):
                    record.update(
                        state='CLEANED',
                        last_error='',
                        archive_receipt=receipt,
                        cleanup={
                            'confirmed_by': 'sessions.delete_absent_empty_unsubmitted_session',
                            'at': _now(),
                            'response': dict(delete_response),
                            'archive_receipt': receipt,
                        },
                    )
                    persist()
                    audit('qqma_recharge_session_deleted', task_id=record['task_id'], order_id=record['order_id'])
                    return {'state': 'CLEANED', 'deleted': True, 'reconciled': True}
        before_refresh = json.dumps(record, ensure_ascii=False, sort_keys=True)
        record = _refresh_terminal_from_artifact(record)
        record = _refresh_terminal_from_order(record)
        current_state = str(record.get('state') or '')
        if current_state not in {'TERMINAL_PENDING_DELETE', 'DELETE_IN_FLIGHT'}:
            if json.dumps(record, ensure_ascii=False, sort_keys=True) != before_refresh:
                persist()
            return {'state': current_state, 'deleted': False}
        try:
            snapshot = session_cli.describe_session_identity(RECHARGE_SESSION_KEY, agent_id=RECHARGE_AGENT_ID)
        except Exception as exc:
            # A read outage is an observation gap, not proof of a changed
            # session. Keep the existing state so the bounded coordinator can
            # retry later without changing desktop or order state.
            error = f'describe_before_delete:{exc.__class__.__name__}'
            if record.get('last_error') != error:
                record.update(last_error=error)
                persist()
            return {'state': current_state, 'deleted': False}
        if not snapshot.get('exists'):
            receipt = record.get('archive_receipt') if isinstance(record.get('archive_receipt'), dict) else {}
            if receipt:
                record.update(state='CLEANED', cleanup={'confirmed_by': 'describe_absent_after_delete', 'at': _now(), 'archive_receipt': receipt})
                persist()
                return {'state': 'CLEANED', 'deleted': True, 'reconciled': True}
            record.update(state='HOLD_DELETE_OUTCOME_UNKNOWN', last_error='session_absent_without_archive_receipt')
            persist()
            return {'state': record['state'], 'deleted': False}
        if not _identity_matches(record, snapshot):
            record.update(
                state='HOLD_IDENTITY_DRIFT',
                identity_hold_from_state=current_state,
                last_error='session_or_run_identity_drift',
                observed_identity=_identity(snapshot),
            )
            persist()
            return {'state': record['state'], 'deleted': False}
        if not _quiescent_for_delete(snapshot, record):
            if current_state != 'DELETE_IN_FLIGHT':
                record.update(state='RUNNING', observed_identity=_identity(snapshot))
                persist()
            return {'state': 'RUNNING', 'deleted': False}
        if current_state == 'DELETE_IN_FLIGHT':
            previous = record.get('delete_request') if isinstance(record.get('delete_request'), dict) else {}
            if any(snapshot.get(key) != previous.get(key) for key in ('sessionId', 'lifecycleRevision', 'updatedAt')):
                record.update(state='HOLD_DELETE_OUTCOME_UNKNOWN', last_error='inflight_delete_snapshot_changed', observed_identity=_identity(snapshot))
                persist()
                return {'state': record['state'], 'deleted': False}
            # The prior RPC outcome is unknown.  A surviving identical target
            # is not proof that it did not mutate server-side state; do not
            # issue another delete or manufacture a receipt.
            record.update(state='HOLD_DELETE_OUTCOME_UNKNOWN', last_error='inflight_delete_outcome_unconfirmed', observed_identity=_identity(snapshot))
            persist()
            return {'state': record['state'], 'deleted': False}
        try:
            request = {
                'sessionId': str(snapshot['sessionId']),
                'lifecycleRevision': str(snapshot['lifecycleRevision']),
                'updatedAt': int(snapshot['updatedAt']),
            }
            record.update(state='DELETE_IN_FLIGHT', delete_request=request, delete_attempts=int(record.get('delete_attempts') or 0) + 1)
            persist()
            deleted = session_cli.delete_session(
                RECHARGE_SESSION_KEY, agent_id=RECHARGE_AGENT_ID,
                expected_session_id=str(snapshot['sessionId']),
                expected_lifecycle_revision=str(snapshot['lifecycleRevision']),
                expected_session_updated_at=int(snapshot['updatedAt']),
            )
        except Exception as exc:
            text = str(exc)
            record.update(state='DELETE_IN_FLIGHT' if 'outcome_unknown' in text else 'HOLD_DELETE_FAILED', last_error=text)
            persist()
            return {'state': record['state'], 'deleted': False}
        receipt = _archive_receipt(dict(deleted), record)
        record.update(archive_receipt=receipt, delete_response=dict(deleted))
        persist()
        try:
            after_delete = session_cli.describe_session_identity(RECHARGE_SESSION_KEY, agent_id=RECHARGE_AGENT_ID)
        except Exception as exc:
            error = f'describe_after_delete:{exc.__class__.__name__}'
            if record.get('last_error') != error:
                record.update(state='DELETE_IN_FLIGHT', last_error=error)
                persist()
            return {'state': record['state'], 'deleted': False}
        if after_delete.get('exists') or not receipt:
            record.update(state='HOLD_DELETE_OUTCOME_UNKNOWN', last_error='delete_ack_without_absent_archive_receipt', observed_identity=_identity(after_delete))
            persist()
            return {'state': record['state'], 'deleted': False}
        record.update(state='CLEANED', cleanup={'confirmed_by': 'sessions.delete_absent_archive', 'at': _now(), 'response': dict(deleted), 'archive_receipt': receipt})
        persist()
    audit('qqma_recharge_session_deleted', task_id=record['task_id'], order_id=record['order_id'])
    return {'state': 'CLEANED', 'deleted': True}


def coordinator_status() -> dict[str, Any]:
    thread = _COORDINATOR_THREAD
    return {'alive': bool(thread and thread.is_alive()), 'state': state().get('state') or 'IDLE'}


def _deliver_terminal_notices() -> None:
    """Deliver archived terminal notices from AIR, fencing each recipient."""
    from plugins.arsenal import arsenal_orders, qqma_recharge_login_worker as worker
    from alyx_interaction_runtime.app.outbound_service import send_private_reply
    from app.adapter_runtime import active_qq_adapter_runtime

    try:
        active_qq_adapter_runtime()
    except RuntimeError:
        # Native Windows processes must never claim AIR delivery receipts.
        return

    if not RUNS_DIR.exists():
        return
    for archive in RUNS_DIR.glob('*.json'):
        try:
            record = json.loads(archive.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        evidence = record.get('terminal_evidence') if isinstance(record, dict) else None
        if not isinstance(evidence, dict):
            continue
        task_id = str(record.get('task_id') or '')
        order_id = str(record.get('order_id') or '')
        report = _terminal_report_from_record(record)
        result = report.get('last_command_result') if isinstance(report.get('last_command_result'), dict) else {}
        if isinstance(result.get('auto_terminal_result'), dict):
            result = result['auto_terminal_result']
        completed = result.get('status') == 'purchase_completed'
        if (not task_id or not order_id or str(report.get('task_id') or '') != task_id
                or str(report.get('source_order_id') or '') != order_id
                or evidence.get('notification_owner') != 'air_lifecycle'
                or result.get('notification_owner') != 'air_lifecycle'
                or str(result.get('status') or '') not in {'purchase_completed', 'aborted_by_qqma', 'product_out_of_stock'}):
            continue
        order = arsenal_orders.get_order(order_id)
        if not isinstance(order, dict) or arsenal_orders._is_validation_recharge_order(order):
            continue
        status = str(order.get('status') or 'unknown')
        if completed and (status != 'completed' or record.get('state') not in _REUSABLE_STATES):
            continue
        diagnostic = result.get('report') if isinstance(result.get('report'), dict) else {}
        details = [str(value).strip() for value in (result.get('reason'), diagnostic.get('observed'), diagnostic.get('summary'), diagnostic.get('reason')) if str(value or '').strip()]
        description = '；'.join(dict.fromkeys(details))[:700] or '任务中止，等待人工核查'
        product = str(report.get('target_product_name') or '').strip()[:160]
        text = (f'【铁血军火库代充中止】\n订单：{order_id}\n商品：{product}\n'
                f'诊断：{description}\n订单状态：{status}\n'
                + ('账号已登出，订单等待人工处理。' if status == arsenal_orders.QQMA_RECHARGE_ACTIVE_STATUS else '账号已登出，请以当前订单状态为准。'))
        if completed:
            text = (f'QQMA 代充购买完成，订单已标记完成：{order_id}\n商品：{product}\n'
                    '订单状态：completed\n已安全登出。')
        recipients = set(worker._master_user_ids())
        if str(order.get('user_id') or '').strip():
            recipients.add(str(order['user_id']).strip())
        notice_dir = RUNS_DIR / 'terminal_notice_receipts'
        notice_dir.mkdir(parents=True, exist_ok=True)
        for uid in sorted(recipients):
            key = hashlib.sha256((task_id + '\0' + uid).encode('utf-8')).hexdigest()
            receipt = notice_dir / (key + '.json')
            try:
                with receipt.open('x', encoding='utf-8') as fh:
                    json.dump({'task_id': task_id, 'order_id': order_id, 'state': 'delivery_unknown', 'claimed_at': _now()}, fh)
            except FileExistsError:
                try:
                    prior = json.loads(receipt.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    continue
                if prior.get('state') != 'failed_retryable':
                    continue
                tmp = receipt.with_suffix('.tmp')
                tmp.write_text(json.dumps({'task_id': task_id, 'order_id': order_id, 'state': 'delivery_unknown', 'claimed_at': _now()}), encoding='utf-8')
                os.replace(tmp, receipt)
            try:
                notice = text
                if completed and uid == str(order.get('user_id') or '').strip():
                    notice = (f'你的铁血军火库订单已完成：{order_id}\n'
                              '已安全登出，邮箱凭据也清除干净啦。\n\n'
                              '感谢车长的光临喵～Alyx 很开心，期待下次继续为你服务！\n'
                              '[[sticker:thanks]]')
                sent = send_private_reply(uid, notice, source='qqma_recharge_terminal_notice', context={'order_id': order_id})
                outcome = dict(sent) if isinstance(sent, dict) else {'success': False, 'delivery_status': 'unknown'}
            except Exception as exc:
                outcome = {'success': False, 'delivery_status': 'unknown', 'reason': exc.__class__.__name__}
            # The initial exclusive receipt survives a crash or an ambiguous send.
            # Such attempts are deliberately never replayed automatically.
            tmp = receipt.with_suffix('.tmp')
            delivery_state = ('deduplicated' if outcome.get('skipped') and outcome.get('success') is True
                              else 'delivered' if outcome.get('success') is True
                              else 'failed_retryable' if outcome.get('delivery_status') == 'failed' and not outcome.get('delivery_status_unknown')
                              else 'failed_or_unknown')
            receipt_result = {key: outcome.get(key) for key in ('success', 'delivery_status', 'delivery_status_unknown', 'reason', 'message_id') if key in outcome}
            tmp.write_text(json.dumps({'task_id': task_id, 'order_id': order_id, 'state': delivery_state, 'result': receipt_result, 'finished_at': _now()}, ensure_ascii=False), encoding='utf-8')
            os.replace(tmp, receipt)


def _dispatch_waiting_order() -> None:
    # Queue ownership remains in the existing queue dispatcher.  Recheck on
    # each coordinator pass so a crash after lease release cannot strand it.
    from plugins.arsenal import arsenal_orders, qqma_recharge_queue, runtime
    if not lane_available() or not arsenal_orders.queued_qqma_recharge_orders():
        return
    result = qqma_recharge_queue.dispatch_next_queued_order(
        operator_user_id='auto_payment_window',
        flow_mode=runtime._frontend_recharge_flow_mode(),
    )
    audit('qqma_recharge_coordinator_queue_dispatch',
          started=bool(result.get('started')), queued=bool(result.get('queued')),
          reason=str(result.get('reason') or ''))


def _loop() -> None:
    while True:
        interval = SWEEP_INTERVAL_SECONDS
        try:
            sweep_once()
            _deliver_terminal_notices()
            _dispatch_waiting_order()
            pending_completion = state()
            if (pending_completion.get('operator_completion_request')
                    and str(pending_completion.get('state') or '') not in _REUSABLE_STATES):
                interval = 3.0
        except Exception as exc:
            audit('qqma_recharge_session_lifecycle_sweep_failed', error=f'{exc.__class__.__name__}:{str(exc)[:240]}')
        _COORDINATOR_WAKE.wait(interval)
        _COORDINATOR_WAKE.clear()
        if _COORDINATOR_STOP.is_set():
            return


def start_coordinator() -> None:
    global _COORDINATOR_THREAD
    if _COORDINATOR_THREAD and _COORDINATOR_THREAD.is_alive():
        return
    _COORDINATOR_STOP.clear()
    _COORDINATOR_WAKE.clear()
    _COORDINATOR_THREAD = threading.Thread(target=_loop, name='qqma-recharge-session-lifecycle', daemon=True)
    _COORDINATOR_THREAD.start()


def stop_coordinator() -> None:
    global _COORDINATOR_THREAD
    _COORDINATOR_STOP.set()
    _COORDINATOR_WAKE.set()
    thread = _COORDINATOR_THREAD
    _COORDINATOR_THREAD = None
    if thread and thread.is_alive():
        thread.join(timeout=2.0)
