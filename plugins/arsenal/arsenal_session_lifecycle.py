from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from alyx_interaction_runtime.app import config_service
from alyx_interaction_runtime.app.config_service import get_artifact_root, get_state_root
from alyx_interaction_runtime.app.config_service import get_state_root
from plugins.arsenal import qqma_desktop_lane, qqma_recharge_session_lifecycle
from plugins.arsenal.qqma_recharge_runner import ALYX_ROOT, safe_task_id


SCHEMA_VERSION = 'qqma_arsenal_session_lifecycle_v1'
AGENT_ID = 'qqmanageragent'
SESSION_KEY = 'agent:qqmanageragent:arsenal-catalog-update-v2'
LEASE_RESOURCE = 'qqma-arsenal-fixed-session-v2'


def session_key_for_run(run_id: str) -> str:
    """Return one bounded, collision-resistant QQMA lane for a catalog run."""
    raw = str(run_id or '').strip()
    if not raw:
        raise LifecycleInvariantError('missing_arsenal_run_id')
    component = re.sub(r'[^A-Za-z0-9._-]+', '-', raw).strip('-') or 'run'
    if component != raw or len(component) > 80:
        digest = hashlib.sha256(raw.encode('utf-8')).hexdigest()[:10]
        component = f'{component[:68]}-{digest}'.strip('-')
    return f'{SESSION_KEY}:{component}'


def _record_session_key(record: dict[str, Any]) -> str:
    """Use the persisted target so legacy stable-key records remain cleanable."""
    key = str(record.get('session_key') or '').strip()
    if not key:
        raise LifecycleInvariantError('session_key_missing')
    return key
LIFECYCLE_ROOT = get_state_root() / 'merit' / 'arsenal_catalog_update' / 'session_lifecycle'
LEASE_PATH = LIFECYCLE_ROOT / 'fixed_session_lease.json'
LOCK_PATH = LIFECYCLE_ROOT / 'coordinator.lock'
# Preserve the runner's existing on-disk binding; lifecycle owns its release.
ACTIVE_RUN_PATH = get_state_root() / 'merit' / 'arsenal_catalog_update' / 'active_run.json'
RUN_ARTIFACT_ROOT = get_artifact_root() / 'arsenal_catalog_update_runs'

NONTERMINAL_STATES = {
    'LEASED', 'TURN_RUNNING', 'BUSINESS_DURABLE', 'TURN_EXIT_WAIT',
    'DELETE_READY', 'DELETE_IN_FLIGHT', 'DELETE_UNKNOWN',
    'DELETE_RETRYABLE', 'DELETE_SUCCEEDED', 'VERIFYING',
    'IDENTITY_MISMATCH_HELD', 'CLEANUP_FAILED_HELD',
    'BUSINESS_FAILED',
}
COORDINATOR_INTERVAL_SECONDS = 2.0
GATEWAY_FAILURE_PROBE_INTERVAL_SECONDS = 15.0
DELETE_RETRY_BASE_SECONDS = 30.0
DELETE_RETRY_MAX_SECONDS = 300.0
COORDINATOR_STOP = threading.Event()
COORDINATOR_WAKE = threading.Event()
COORDINATOR_THREAD: threading.Thread | None = None
COORDINATOR_LAST_RUN_AT: str | None = None
COORDINATOR_LAST_ERROR: str | None = None
GATEWAY_FAILURE_PROBE_LAST_AT: dict[str, float] = {}


class LifecycleConflict(RuntimeError):
    pass


class LifecycleInvariantError(RuntimeError):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _retained_session_backend(record: dict[str, Any]) -> bool:
    """Return whether the execution owner has no transcript-delete phase."""
    # ``dsh`` and ``air_mcp`` are compatibility for admitted legacy records.
    # New business runs are owned end-to-end by the Windows native owner.
    return str(record.get('session_backend') or '') in {'windows_native_owner', 'air_mcp', 'dsh'}


def _record_path(run_id: str) -> Path:
    return LIFECYCLE_ROOT / 'runs' / f'{safe_task_id(run_id)}.json'


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
    finally:
        try:
            Path(temporary_name).unlink()
        except FileNotFoundError:
            pass


def _linux_boot_id() -> str:
    try:
        return Path('/proc/sys/kernel/random/boot_id').read_text(encoding='utf-8').strip()
    except OSError:
        return ''


def _linux_process_start_ticks(pid: int) -> str:
    """Return Linux /proc start ticks so a recycled PID cannot pass the fence."""
    try:
        raw = Path(f'/proc/{int(pid)}/stat').read_text(encoding='utf-8')
    except (OSError, ValueError):
        return ''
    try:
        # comm is parenthesized and may contain spaces. Fields after the final
        # ')' begin at field 3; starttime is field 22, hence offset 19.
        suffix = raw.rsplit(')', 1)[1].strip().split()
        return str(suffix[19]).strip()
    except (IndexError, ValueError):
        return ''


def _windows_process_start_ticks(pid: int) -> str:
    """Return the Windows process creation FILETIME as a PID-reuse fence."""
    if os.name != 'nt':
        return ''
    try:
        import ctypes
        from ctypes import wintypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return ''
        try:
            creation = wintypes.FILETIME()
            exit_time = wintypes.FILETIME()
            kernel = wintypes.FILETIME()
            user = wintypes.FILETIME()
            if not ctypes.windll.kernel32.GetProcessTimes(
                handle, ctypes.byref(creation), ctypes.byref(exit_time),
                ctypes.byref(kernel), ctypes.byref(user),
            ):
                return ''
            return str((int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime))
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    except (OSError, TypeError, ValueError):
        return ''


def bootstrap_process_identity(pid: int | None = None) -> dict[str, Any]:
    process_id = int(pid if pid is not None else os.getpid())
    if os.name == 'nt':
        start_ticks = _windows_process_start_ticks(process_id)
        boot_id = 'windows-process-filetime-v1'
    else:
        start_ticks = _linux_process_start_ticks(process_id)
        boot_id = _linux_boot_id()
    if process_id <= 0 or not start_ticks or not boot_id:
        raise LifecycleInvariantError('bootstrap_process_identity_unavailable')
    return {'pid': process_id, 'start_ticks': start_ticks, 'boot_id': boot_id}


def _bootstrap_process_alive(identity: dict[str, Any]) -> bool:
    if not isinstance(identity, dict):
        return False
    try:
        pid = int(identity.get('pid') or 0)
    except (TypeError, ValueError):
        return False
    expected_ticks = str(identity.get('start_ticks') or '').strip()
    expected_boot = str(identity.get('boot_id') or '').strip()
    if os.name == 'nt':
        return bool(
            pid > 0
            and expected_ticks
            and expected_boot == 'windows-process-filetime-v1'
            and _windows_process_start_ticks(pid) == expected_ticks
        )
    if not (
        pid > 0
        and expected_ticks
        and expected_boot
        and _linux_boot_id() == expected_boot
        and _linux_process_start_ticks(pid) == expected_ticks
    ):
        return False
    try:
        raw = Path(f'/proc/{pid}/stat').read_text(encoding='utf-8')
        suffix = raw.rsplit(')', 1)[1].strip().split()
    except (OSError, IndexError, ValueError):
        return False
    return bool(suffix and suffix[0] != 'Z')


def _same_bootstrap_process(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return all(str(left.get(key) or '') == str(right.get(key) or '') for key in ('pid', 'start_ticks', 'boot_id'))


@contextmanager
def _locked() -> Iterator[None]:
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOCK_PATH.open('a+b') as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _run_execution_lock_path(run_id: str) -> Path:
    """Return the per-run OS lock for one complete coordinator execution."""
    return LIFECYCLE_ROOT / 'runs' / f'.{safe_task_id(run_id)}.execution.lock'


@contextmanager
def _run_execution_lock(run_id: str, *, blocking: bool = False) -> Iterator[bool]:
    """Claim one run without holding the global state lock across Gateway RPCs."""
    path = _run_execution_lock_path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        try:
            fcntl.flock(handle.fileno(), flags)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def notice_state_from_payload(payload: dict[str, Any]) -> str:
    state = str(payload.get('status') or '').strip().lower()
    if state in {
        'preview_sending', 'pending', 'paused', 'approved', 'sent',
        'cancelled', 'failed',
    }:
        return state
    if bool(payload.get('pending_approval')):
        return 'pending'
    if bool(payload.get('sent')):
        return 'sent'
    if payload.get('ok') is False:
        return 'failed'
    return 'none'


_DURABLE_NOTICE_HANDOFF_STATES = frozenset({
    'preview_sending', 'pending', 'paused', 'approved', 'sent',
    'cancelled', 'failed',
})


def _operation_id(run_id: str, session_key: str, session_id: str, revision: str) -> str:
    fields = ('qqma-arsenal-session-delete-v1', run_id, session_key, session_id, revision)
    return hashlib.sha256('\0'.join(fields).encode('utf-8')).hexdigest()


def load_record(run_id: str) -> dict[str, Any]:
    requested = str(run_id or '').strip()
    return _read_json(_record_path(requested)) if requested else {}


def load_lease() -> dict[str, Any]:
    return _read_json(LEASE_PATH)


def acquire_run(
    run_id: str,
    *,
    artifact_root: str | Path | None = None,
    operator_user_id: str = '',
) -> dict[str, Any]:
    requested = str(run_id or '').strip()
    if not requested:
        raise LifecycleInvariantError('missing_arsenal_run_id')
    with qqma_desktop_lane.locked(), _locked():
        lease = _read_json(LEASE_PATH)
        owner = str(lease.get('owner_run_id') or '').strip()
        released_at = lease.get('released_at')
        if owner and not released_at and owner != requested:
            raise LifecycleConflict(f'arsenal_session_lease_held:{owner}')
        existing = _read_json(_record_path(requested))
        if owner == requested and not released_at and existing:
            return existing
        if not qqma_recharge_session_lifecycle.lane_available():
            raise LifecycleConflict('qqma_desktop_lane_held:recharge')
        epoch = int(lease.get('epoch') or 0) + 1
        created_at = now_iso()
        root = Path(artifact_root) if artifact_root else RUN_ARTIFACT_ROOT / safe_task_id(requested)
        record = {
            'schema_version': SCHEMA_VERSION,
            'arsenal_run_id': requested,
            'openclaw_run_id': '',
            'agent_id': AGENT_ID,
            'session_key': session_key_for_run(requested),
            'session_backend': 'air_mcp',
            'expected_session_id': '',
            'expected_lifecycle_revision': '',
            'expected_session_updated_at': None,
            'lifecycle_epoch': epoch,
            'state': 'LEASED',
            'artifact_root': str(root),
            'operator_user_id': str(operator_user_id or '').strip(),
            'lease': {
                'resource': LEASE_RESOURCE,
                'owner_run_id': requested,
                'epoch': epoch,
                'acquired_at': created_at,
                'released_at': None,
            },
            'business': {
                'catalog_applied': False,
                'final_apply_path': str(root / 'final_apply.json'),
                'final_apply_sha256': '',
                'product_ledger_path': '',
                'product_ledger_sha256_after': '',
                'notice_persisted': False,
                'notice_gate_run_id': '',
                'notice_state': 'none',
                'notice_path': str(root / 'launch_notice_delivery.json'),
                'notice_sha256': '',
                'logout_verified': False,
                'logout_evidence_path': str(root / 'runner_status.json'),
            },
            'turn': {
                'submission_state': 'not_started',
                'submission_acknowledged_at': None,
                'final_delivery_status': 'pending',
                'terminal_output_id': '',
                'final_delivered_at': None,
                'completion_receipt': None,
                'gateway_status': None,
                'active_run_ids': [],
                'no_inflight_tools_observed_at': None,
            },
            'bootstrap_process': None,
            'delete': {
                'operation_id': '',
                'idempotency_key': '',
                'attempt': 0,
                'request': None,
                'request_started_at': None,
                'response': None,
                'outcome': 'not_started',
                'last_error_class': None,
                'next_retry_at': None,
                'fence_refresh_attempts': 0,
                'fence_refresh_history': [],
            },
            'verification': {
                'target_absent': False,
                'other_session_identity_digest_before': '',
                'other_session_identity_digest_after': '',
                'other_session_identity_fingerprints_before': [],
                'other_session_identity_fingerprints_after': [],
                'product_ledger_unchanged_after_delete': False,
                'notice_resumable': False,
                'official_archive_paths': [],
                'archive_receipt_recorded': False,
            },
            'created_at': created_at,
            'updated_at': created_at,
        }
        next_lease = {
            'resource': LEASE_RESOURCE,
            'owner_run_id': requested,
            'epoch': epoch,
            'acquired_at': created_at,
            'released_at': None,
        }
        _write_json(_record_path(requested), record)
        _write_json(LEASE_PATH, next_lease)
        return record


def register_bootstrap_process(
    run_id: str,
    *,
    pid: int | None = None,
    identity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist the exact bootstrap child identity before it can do session work."""
    requested = str(run_id or '').strip()
    process_identity = dict(identity) if isinstance(identity, dict) else bootstrap_process_identity(pid)
    if not _bootstrap_process_alive(process_identity):
        raise LifecycleInvariantError('bootstrap_process_not_alive')
    with _locked():
        record = _owned_record(requested)
        existing = record.get('bootstrap_process') if isinstance(record.get('bootstrap_process'), dict) else {}
        if existing and not _same_bootstrap_process(existing, process_identity):
            raise LifecycleConflict('bootstrap_process_identity_changed')
        if record.get('state') != 'LEASED':
            if existing and _same_bootstrap_process(existing, process_identity):
                return record
            raise LifecycleInvariantError(f'bootstrap_process_register_requires_leased:{record.get("state")}')
        if record.get('expected_session_id') or record.get('expected_lifecycle_revision') or record.get('openclaw_run_id'):
            raise LifecycleInvariantError('bootstrap_process_register_after_session_bind')
        process_identity['registered_at'] = str(existing.get('registered_at') or now_iso())
        record['bootstrap_process'] = process_identity
        record['updated_at'] = now_iso()
        marker = _read_json(ACTIVE_RUN_PATH)
        if str(marker.get('run_id') or '').strip() == requested:
            marker_epoch = marker.get('lifecycle_epoch')
            if marker_epoch not in (None, '') and int(marker_epoch) != int(record.get('lifecycle_epoch') or 0):
                raise LifecycleConflict('active_run_epoch_mismatch')
            marker['lifecycle_epoch'] = int(record.get('lifecycle_epoch') or 0)
            marker['runner_process'] = process_identity
            marker['updated_at'] = now_iso()
            _write_json(ACTIVE_RUN_PATH, marker)
        _write_json(_record_path(requested), record)
        return record


def bind_session_identity(run_id: str, snapshot: dict[str, Any]) -> dict[str, Any]:
    requested = str(run_id or '').strip()
    with _locked():
        record = _owned_record(requested)
        if record.get('state') != 'LEASED':
            raise LifecycleInvariantError(f'identity_bind_requires_leased:{record.get("state")}')
        if _retained_session_backend(record):
            backend = str(record.get('session_backend') or '')
            if snapshot.get('backend') != backend:
                raise LifecycleInvariantError('air_mcp_session_identity_missing')
            record['expected_session_id'] = f'{backend}-retained'
            record['expected_lifecycle_revision'] = f'{backend}-native'
            record['updated_at'] = now_iso()
            _write_json(_record_path(requested), record)
            return record
        if not bool(snapshot.get('exists')):
            raise LifecycleInvariantError('session_identity_missing_after_reset')
        if str(snapshot.get('key') or '') != _record_session_key(record) or str(snapshot.get('agentId') or '') != AGENT_ID:
            raise LifecycleInvariantError('session_identity_wrong_target')
        session_id = str(snapshot.get('sessionId') or '').strip()
        revision = str(snapshot.get('lifecycleRevision') or '').strip()
        if not session_id or not revision:
            raise LifecycleInvariantError('session_identity_incomplete')
        record['expected_session_id'] = session_id
        record['expected_lifecycle_revision'] = revision
        record['updated_at'] = now_iso()
        _write_json(_record_path(requested), record)
        return record


def mark_native_submission_pending(run_id: str, session_id: str) -> dict[str, Any]:
    """Fence an outbound DSH submission before the request may leave Windows."""
    requested, session = str(run_id or '').strip(), str(session_id or '').strip()
    if not requested or not session:
        raise LifecycleInvariantError('native_submission_identity_missing')
    with _locked():
        record = _owned_record(requested)
        if record.get('state') != 'LEASED' or record.get('openclaw_run_id'):
            raise LifecycleInvariantError('native_submission_requires_fresh_lease')
        record['session_backend'] = 'windows_native_owner'
        record['openclaw_run_id'] = requested
        record['expected_session_id'] = session
        record['turn'] = {'submission_state': 'unconfirmed', 'owner': 'windows_native_owner', 'dsh_session_id': session}
        record['state'] = 'TURN_RUNNING'
        record['updated_at'] = now_iso()
        _write_json(_record_path(requested), record)
        return record


def _release_terminal_native_submission(
    run_id: str,
    *,
    operator_user_id: str,
    dsh_receipt: dict[str, Any],
    allow_pristine_queued_task: bool,
) -> dict[str, Any]:
    """Release a completed DSH turn with no executed native action.

    The exact DSH receipt proves the model turn is closed.  The canonical
    native-owner database must then prove that the task is absent, pristine
    QUEUED, or an exact pre-start LEASED claim with no bridge session and no
    tool invocation.  QUEUED is cancelled without manufacturing a claim.  A
    pre-start claim is held through NativeBridge and operator-released before
    the desktop lane is freed.  The failed DSH Session remains for audit.
    """
    from alyx_interaction_runtime.native_owner.enqueue import native_owner_db_path
    from alyx_interaction_runtime.native_owner.store import NativeTaskStore

    requested = str(run_id or '').strip()
    operator = str(operator_user_id or '').strip()
    receipt = dict(dsh_receipt or {})
    session_id = str(receipt.get('session_id') or '').strip()
    failure = str(receipt.get('failure') or '').strip()
    output = str(receipt.get('output') or '')
    terminal_state = str(receipt.get('terminal_state') or '').strip()
    occupied_preclaim = terminal_state == 'HELD_AMBIGUOUS' and failure == 'direct_arsenal_non_success_terminal:HELD_AMBIGUOUS'
    if (
        not requested or not operator or not session_id or not failure or not output
        or receipt.get('accepted') is not False or receipt.get('terminal') is not True
        or str(receipt.get('task_id') or '').strip() != requested
        or (terminal_state != 'NONE' and not occupied_preclaim)
    ):
        raise LifecycleInvariantError('native_no_task_release_receipt_invalid')
    with _locked():
        record = _owned_record(requested)
        turn = record.get('turn') if isinstance(record.get('turn'), dict) else {}
        if (
            record.get('session_backend') != 'windows_native_owner'
            or record.get('state') != 'TURN_RUNNING'
            or str(record.get('openclaw_run_id') or '').strip() != requested
            or str(record.get('expected_session_id') or '').strip() != session_id
            or str(turn.get('submission_state') or '').strip() != 'unconfirmed'
        ):
            raise LifecycleInvariantError('native_no_task_release_identity_mismatch')
        if operator != str(record.get('operator_user_id') or '').strip():
            raise LifecycleInvariantError('native_no_task_release_operator_mismatch')
        identity = record.get('bootstrap_process') if isinstance(record.get('bootstrap_process'), dict) else {}
        if identity and _bootstrap_process_alive(identity):
            raise LifecycleInvariantError('native_no_task_release_bootstrap_alive')
        store = (
            NativeTaskStore.open(str(native_owner_db_path()))
            if allow_pristine_queued_task else
            NativeTaskStore.open_readonly(str(native_owner_db_path()))
        )
        try:
            native_status = store.status(requested)
            if occupied_preclaim and (not allow_pristine_queued_task or not native_status or native_status.get('state') != 'QUEUED'):
                raise LifecycleConflict('native_occupied_release_requires_pristine_queued_task')
            native_terminal_receipt = None
            native_operator_release = None
            native_disposition = 'absent'
            if native_status is not None:
                if not allow_pristine_queued_task:
                    raise LifecycleConflict('native_no_task_release_task_exists')
                payload = native_status.get('payload') if isinstance(native_status.get('payload'), dict) else {}
                expected_dispatch_id = f'arsenal-direct:{requested}'
                if (
                    str(native_status.get('task_type') or '') != 'arsenal_catalog_update_dispatch'
                    or str(native_status.get('business_id') or '') != requested
                    or str(native_status.get('dispatch_id') or '') != expected_dispatch_id
                    or str(payload.get('task_id') or '') != requested
                    or str(payload.get('run_id') or '') != requested
                    or str(payload.get('task_type') or '') != 'arsenal_catalog_update_dispatch'
                    or str(payload.get('idempotency_key') or '') != expected_dispatch_id
                ):
                    raise LifecycleConflict('native_terminal_release_task_not_pristine_queued')
                output_bytes = output.encode('utf-8')
                output_sha256 = hashlib.sha256(output_bytes).hexdigest()
                task_state = str(native_status.get('state') or '')
                claim_epoch = int(native_status.get('claim_epoch') or 0)
                any_invocation = store.db.execute(
                    'SELECT 1 FROM native_tool_invocations WHERE task_id=? LIMIT 1',
                    (requested,),
                ).fetchone()
                if (
                    task_state == 'QUEUED'
                    and not str(native_status.get('claim_owner') or '')
                    and claim_epoch == 0
                    and native_status.get('lease_expires_at_ms') is None
                    and native_status.get('terminal_receipt') is None
                    and any_invocation is None
                ):
                    native_terminal_receipt = store.cancel_queued(
                        requested,
                        expected_task_type='arsenal_catalog_update_dispatch',
                        expected_business_id=requested,
                        expected_dispatch_id=expected_dispatch_id,
                        expected_payload_sha256=str(native_status.get('payload_sha256') or ''),
                        result={
                            'ok': False,
                            'status': 'dsh_turn_completed_before_native_claim',
                            'action': 'lifecycle_cancel',
                            'terminal': True,
                            'executed': False,
                            'reason': failure[:240],
                        },
                        evidence={
                            'source': 'dsh_terminal_preclaim',
                            'dsh_terminal_state': terminal_state,
                            'session_id': session_id,
                            'output_sha256': output_sha256,
                            'output_bytes': len(output_bytes),
                        },
                    )
                    native_disposition = 'queued_cancelled'
                elif task_state in {'LEASED', 'HELD_AMBIGUOUS'} and claim_epoch >= 1 and any_invocation is None:
                    from alyx_interaction_runtime.native_owner.bridge import NativeBridge

                    claim_owner = str(native_status.get('claim_owner') or '')
                    operator_actor = f'arsenal_session_lifecycle:{operator}'
                    release_reason = 'dsh_terminal_prestart_claim_closed_without_desktop_action'
                    if task_state == 'LEASED':
                        if (
                            not claim_owner
                            or native_status.get('lease_expires_at_ms') is None
                            or native_status.get('terminal_receipt') is not None
                        ):
                            raise LifecycleConflict('native_terminal_release_task_not_pristine_queued')
                        native_terminal_receipt = NativeBridge(store).operator_hold_prestart(
                            requested,
                            expected_claim_owner=claim_owner,
                            expected_claim_epoch=claim_epoch,
                            operator=operator_actor,
                            reason=f'dsh_terminal_before_native_action:{failure[:160]}',
                            quiescence_evidence=(
                                f'dsh_session={session_id};terminal_state=NONE;'
                                f'output_sha256={output_sha256};native_invocations=0'
                            ),
                        )
                    else:
                        native_terminal_receipt = native_status.get('terminal_receipt')
                        if (
                            claim_owner
                            or native_status.get('lease_expires_at_ms') is not None
                            or not isinstance(native_terminal_receipt, dict)
                            or native_terminal_receipt.get('terminal_state') != 'HELD_AMBIGUOUS'
                            or native_terminal_receipt.get('result', {}).get('status') != 'operator_held_after_token_loss'
                            or native_terminal_receipt.get('evidence', {}).get('operator') != operator_actor
                        ):
                            raise LifecycleConflict('native_terminal_release_task_not_pristine_queued')
                    native_operator_release = store.operator_release(
                        requested,
                        claim_epoch,
                        operator=operator_actor,
                        reason=release_reason,
                    )
                    native_disposition = 'prestart_claim_released'
                else:
                    raise LifecycleConflict('native_terminal_release_task_not_pristine_queued')
        finally:
            store.db.close()
        observed_at = now_iso()
        output_bytes = output.encode('utf-8')
        native_task_absent = native_status is None
        terminal_receipt = {
            'source': (
                'dsh_terminal_without_native_task'
                if native_task_absent else
                'dsh_terminal_with_pristine_queued_task_cancelled'
                if native_disposition == 'queued_cancelled' else
                'dsh_terminal_with_prestart_native_claim_released'
            ),
            'task_id': requested,
            'session_id': session_id,
            'terminal_state': terminal_state,
            'failure': failure[:240],
            'receipt_provenance': str(receipt.get('receipt_provenance') or 'direct_dsh_response')[:240],
            'output_sha256': hashlib.sha256(output_bytes).hexdigest(),
            'output_bytes': len(output_bytes),
            'native_task_absent': native_task_absent,
            'native_task_cancelled_before_claim': native_disposition == 'queued_cancelled',
            'native_task_released_before_action': native_disposition == 'prestart_claim_released',
            'native_terminal_receipt': native_terminal_receipt,
            'native_operator_release': native_operator_release,
            'session_retained_for_audit': True,
            'observed_at': observed_at,
        }
        turn.update({
            'submission_state': (
                'terminal_without_native_task'
                if native_task_absent else
                'terminal_with_pristine_queued_task_cancelled'
                if native_disposition == 'queued_cancelled' else
                'terminal_with_prestart_native_claim_released'
            ),
            'completion_receipt': terminal_receipt,
            'final_delivery_status': (
                'failed_terminal_without_native_task'
                if native_task_absent else
                'failed_terminal_with_queued_task_cancelled'
                if native_disposition == 'queued_cancelled' else
                'failed_terminal_with_prestart_native_claim_released'
            ),
            'active_run_ids': [],
            'no_inflight_tools_observed_at': observed_at,
        })
        record['turn'] = turn
        record['state'] = 'BUSINESS_FAILED'
        record['failure_reason'] = failure[:240]
        record['native_no_task_cleanup'] = {
            'operator_user_id': operator,
            'receipt': terminal_receipt,
            'verified_at': observed_at,
        }
        status_path = Path(str(record.get('artifact_root') or '')) / 'runner_status.json'
        _write_json(status_path, {
            'run_id': requested,
            'task_type': 'arsenal_catalog_update_dispatch',
            'ok': False,
            'submitted': True,
            'terminal': True,
            'status': (
                'dsh_turn_completed_without_native_task'
                if native_task_absent else
                'dsh_turn_completed_with_queued_native_task_cancelled'
                if native_disposition == 'queued_cancelled' else
                'dsh_turn_completed_with_prestart_native_claim_released'
            ),
            'reason': failure[:240],
            'dsh_session_id': session_id,
            'native_task_absent': native_task_absent,
            'native_task_cancelled_before_claim': native_disposition == 'queued_cancelled',
            'native_task_released_before_action': native_disposition == 'prestart_claim_released',
            'updated_at': observed_at,
        })
        _write_json(_record_path(requested), record)
        _release_verified_lease(record)
        return record


def release_terminal_native_submission(
    run_id: str,
    *,
    operator_user_id: str,
    dsh_receipt: dict[str, Any],
) -> dict[str, Any]:
    """Close an exact terminal DSH turn with zero native desktop actions."""
    return _release_terminal_native_submission(
        run_id,
        operator_user_id=operator_user_id,
        dsh_receipt=dsh_receipt,
        allow_pristine_queued_task=True,
    )


def release_terminal_native_submission_without_task(
    run_id: str,
    *,
    operator_user_id: str,
    dsh_receipt: dict[str, Any],
) -> dict[str, Any]:
    """Compatibility entry point that retains the historical absence fence."""
    return _release_terminal_native_submission(
        run_id,
        operator_user_id=operator_user_id,
        dsh_receipt=dsh_receipt,
        allow_pristine_queued_task=False,
    )


def release_refused_native_submission_without_task(
    run_id: str,
    *,
    operator_user_id: str,
    session_id: str,
    transport_error: str,
) -> dict[str, Any]:
    """Release a launch whose TCP connection was refused before acceptance.

    Connection refusal is narrower than a timeout or reset: no listener
    accepted the request.  The canonical native-owner store must additionally
    prove that this exact task was never created.  Every other transport error
    remains ambiguous and retains the lease.
    """
    from alyx_interaction_runtime.native_owner.enqueue import native_owner_db_path
    from alyx_interaction_runtime.native_owner.store import NativeTaskStore

    requested = str(run_id or '').strip()
    operator = str(operator_user_id or '').strip()
    session = str(session_id or '').strip()
    error = str(transport_error or '').strip()
    if not requested or not operator or not session or not error:
        raise LifecycleInvariantError('native_refused_release_identity_required')
    with _locked():
        record = _owned_record(requested)
        turn = record.get('turn') if isinstance(record.get('turn'), dict) else {}
        if (
            record.get('session_backend') != 'windows_native_owner'
            or record.get('state') != 'TURN_RUNNING'
            or str(record.get('openclaw_run_id') or '').strip() != requested
            or str(record.get('expected_session_id') or '').strip() != session
            or str(turn.get('submission_state') or '').strip() != 'unconfirmed'
        ):
            raise LifecycleInvariantError('native_refused_release_identity_mismatch')
        if operator != str(record.get('operator_user_id') or '').strip():
            raise LifecycleInvariantError('native_refused_release_operator_mismatch')
        identity = record.get('bootstrap_process') if isinstance(record.get('bootstrap_process'), dict) else {}
        if identity and _bootstrap_process_alive(identity):
            raise LifecycleInvariantError('native_refused_release_bootstrap_alive')
        store = NativeTaskStore.open_readonly(str(native_owner_db_path()))
        try:
            if store.status(requested) is not None:
                raise LifecycleConflict('native_refused_release_task_exists')
        finally:
            store.db.close()
        observed_at = now_iso()
        receipt = {
            'source': 'tcp_connection_refused_before_acceptance',
            'task_id': requested,
            'session_id': session,
            'transport_error': error[:240],
            'native_task_absent': True,
            'observed_at': observed_at,
        }
        turn.update({
            'submission_state': 'connection_refused_before_acceptance',
            'completion_receipt': receipt,
            'final_delivery_status': 'failed_before_dsh_acceptance',
            'active_run_ids': [],
            'no_inflight_tools_observed_at': observed_at,
        })
        record['turn'] = turn
        record['state'] = 'BUSINESS_FAILED'
        record['failure_reason'] = 'dsh_connection_refused_before_acceptance'
        record['native_no_task_cleanup'] = {
            'operator_user_id': operator,
            'receipt': receipt,
            'verified_at': observed_at,
        }
        status_path = Path(str(record.get('artifact_root') or '')) / 'runner_status.json'
        _write_json(status_path, {
            'run_id': requested,
            'task_type': 'arsenal_catalog_update_dispatch',
            'ok': False,
            'submitted': False,
            'terminal': True,
            'status': 'dsh_connection_refused_before_acceptance',
            'reason': error[:240],
            'dsh_session_id': session,
            'native_task_absent': True,
            'updated_at': observed_at,
        })
        _write_json(_record_path(requested), record)
        _release_verified_lease(record)
        return record


def mark_native_owner_started(run_id: str, task_id: str) -> dict[str, Any]:
    """Bind a leased catalog run directly to its Windows-native task owner."""
    requested = str(run_id or '').strip()
    native_task_id = str(task_id or '').strip()
    if not native_task_id:
        raise LifecycleInvariantError('missing_native_task_id')
    with _locked():
        record = _owned_record(requested)
        existing = str(record.get('openclaw_run_id') or '').strip()
        if (
            record.get('session_backend') == 'windows_native_owner'
            and existing == native_task_id
            and record.get('state') in {'TURN_RUNNING', 'BUSINESS_DURABLE', 'TURN_EXIT_WAIT'}
            and (record.get('turn') or {}).get('submission_state') != 'unconfirmed'
        ):
            return record
        turn = record.get('turn') if isinstance(record.get('turn'), dict) else {}
        pending_native = (record.get('session_backend') == 'windows_native_owner'
                          and record.get('state') == 'TURN_RUNNING'
                          and existing == native_task_id
                          and turn.get('submission_state') == 'unconfirmed')
        if record.get('state') != 'LEASED' and not pending_native:
            raise LifecycleInvariantError('native_owner_start_requires_leased_run')
        if existing and existing != native_task_id:
            raise LifecycleConflict('native_task_id_changed')
        record['session_backend'] = 'windows_native_owner'
        record['session_key'] = ''
        if not pending_native:
            record['expected_session_id'] = ''
        record['expected_lifecycle_revision'] = ''
        record['openclaw_run_id'] = native_task_id
        record['turn'] = {
            **turn,
            'submission_state': 'confirmed',
            'submission_acknowledged_at': now_iso(),
            'owner': 'windows_native_owner',
        }
        record['state'] = 'TURN_RUNNING'
        record['updated_at'] = now_iso()
        _write_json(_record_path(requested), record)
        return record


def mark_turn_submitted(
    run_id: str,
    openclaw_run_id: str,
    *,
    submission_confirmed: bool = True,
) -> dict[str, Any]:
    requested = str(run_id or '').strip()
    turn_id = str(openclaw_run_id or '').strip()
    if not turn_id:
        raise LifecycleInvariantError('missing_openclaw_run_id')
    with _locked():
        record = _owned_record(requested)
        existing = str(record.get('openclaw_run_id') or '').strip()
        if existing == turn_id and record.get('state') in {'TURN_RUNNING', 'BUSINESS_DURABLE', 'TURN_EXIT_WAIT'}:
            if submission_confirmed:
                turn = dict(record.get('turn') or {})
                if turn.get('submission_state') != 'confirmed':
                    turn['submission_state'] = 'confirmed'
                    turn['submission_acknowledged_at'] = now_iso()
                    record['turn'] = turn
                    record['updated_at'] = now_iso()
                    _write_json(_record_path(requested), record)
            return record
        if record.get('state') != 'LEASED':
            raise LifecycleInvariantError('turn_submit_requires_leased_run')
        if not _retained_session_backend(record) and (
            not record.get('expected_session_id') or not record.get('expected_lifecycle_revision')
        ):
            raise LifecycleInvariantError('turn_submit_requires_bound_identity')
        if existing and existing != turn_id:
            raise LifecycleConflict('openclaw_run_id_changed')
        record['openclaw_run_id'] = turn_id
        turn = dict(record.get('turn') or {})
        turn['submission_state'] = 'confirmed' if submission_confirmed else 'unconfirmed'
        turn['submission_acknowledged_at'] = now_iso() if submission_confirmed else None
        record['turn'] = turn
        record['state'] = 'TURN_RUNNING'
        record['updated_at'] = now_iso()
        _write_json(_record_path(requested), record)
        return record


def mark_business_durable(
    run_id: str,
    *,
    final_apply_path: str | Path,
    product_ledger_path: str | Path,
    notice_path: str | Path,
    notice_state: str,
    logout_evidence_path: str | Path,
) -> dict[str, Any]:
    requested = str(run_id or '').strip()
    final_apply = Path(final_apply_path)
    product_ledger = Path(product_ledger_path)
    notice = Path(notice_path)
    logout_evidence = Path(logout_evidence_path)
    try:
        apply_payload = json.loads(final_apply.read_text(encoding='utf-8'))
    except Exception as exc:
        raise LifecycleInvariantError('final_apply_not_durable') from exc
    if not isinstance(apply_payload, dict) or apply_payload.get('ok') is not True:
        raise LifecycleInvariantError('catalog_apply_not_successful')
    if not product_ledger.exists() or not logout_evidence.exists():
        raise LifecycleInvariantError('business_evidence_missing')
    try:
        logout_payload = json.loads(logout_evidence.read_text(encoding='utf-8'))
    except Exception as exc:
        raise LifecycleInvariantError('logout_evidence_not_durable') from exc
    if not isinstance(logout_payload, dict) or logout_payload.get('terminal') is not True:
        raise LifecycleInvariantError('logout_not_verified')
    normalized_notice_state = str(notice_state or '').strip() or 'none'
    raw_notification_skus = apply_payload.get('notification_skus')
    notice_required = isinstance(raw_notification_skus, list) and any(
        str(sku or '').strip() for sku in raw_notification_skus
    )
    notice_persisted = notice.exists()
    if normalized_notice_state != 'none' and not notice_persisted:
        raise LifecycleInvariantError('notice_state_not_durable')
    if notice_persisted:
        try:
            notice_payload = json.loads(notice.read_text(encoding='utf-8'))
        except Exception as exc:
            raise LifecycleInvariantError('notice_evidence_not_durable') from exc
        if not isinstance(notice_payload, dict):
            raise LifecycleInvariantError('notice_evidence_not_durable')
        notice_run_id = str(notice_payload.get('run_id') or '').strip()
        if notice_run_id and notice_run_id != requested:
            raise LifecycleInvariantError('notice_run_id_mismatch')
    with _locked():
        record = _owned_record(requested)
        state = str(record.get('state') or '')
        late_submission_terminal = (
            state == 'CLEANUP_FAILED_HELD'
            and str(record.get('failure_reason') or '').startswith('submission_unconfirmed:')
            and bool(str(record.get('openclaw_run_id') or '').strip())
        )
        if state not in {'TURN_RUNNING', 'BUSINESS_DURABLE', 'TURN_EXIT_WAIT'} and not late_submission_terminal:
            raise LifecycleInvariantError(f'business_durable_requires_running_turn:{record.get("state")}')
        business = dict(record.get('business') or {})
        business.update({
            'catalog_applied': True,
            'final_apply_path': str(final_apply),
            'final_apply_sha256': _file_sha256(final_apply),
            'product_ledger_path': str(product_ledger),
            'product_ledger_sha256_after': _file_sha256(product_ledger),
            'notice_persisted': notice_persisted,
            'notice_gate_run_id': requested if notice_persisted else '',
            'notice_state': normalized_notice_state,
            'notice_path': str(notice),
            'notice_sha256': _file_sha256(notice) if notice_persisted else '',
            'logout_verified': True,
            'logout_evidence_path': str(logout_evidence),
        })
        record['business'] = business
        if late_submission_terminal:
            turn = dict(record.get('turn') or {})
            turn['submission_state'] = 'confirmed_by_business_terminal'
            turn['submission_acknowledged_at'] = now_iso()
            record['turn'] = turn
            record['late_submission_recovered_at'] = now_iso()
            record.pop('failure_reason', None)
        if _retained_session_backend(record):
            # The scan owns catalog durability, verified logout and transfer of
            # any launch notice to the durable notice gate.  The notice gate is
            # the sole owner of approval, retry and 30-minute delivery after
            # that transfer; keeping the desktop/session lease until delivery
            # would couple an already-finished scan to a separate workflow.
            notice_handoff_durable = (
                not notice_required
                or (
                    notice_persisted
                    and normalized_notice_state in _DURABLE_NOTICE_HANDOFF_STATES
                )
            )
            business['notice_handoff_durable'] = notice_handoff_durable
            record['business'] = business
            if notice_handoff_durable:
                record['state'] = 'COMPLETE'
                _release_verified_lease(record)
                return record
            record['state'] = 'BUSINESS_DURABLE'
            record['updated_at'] = now_iso()
            _write_json(_record_path(requested), record)
            return record
        record['state'] = 'TURN_EXIT_WAIT'
        record['updated_at'] = now_iso()
        _write_json(_record_path(requested), record)
        return record


def mark_model_final_observed(openclaw_run_id: str, *, model_output_id: str) -> dict[str, Any]:
    turn_id = str(openclaw_run_id or '').strip()
    output_id = str(model_output_id or '').strip()
    if not turn_id or not output_id:
        raise LifecycleInvariantError('final_delivery_identity_missing')
    with _locked():
        matches = []
        for path in sorted((LIFECYCLE_ROOT / 'runs').glob('*.json')):
            record = _read_json(path)
            if str(record.get('openclaw_run_id') or '').strip() == turn_id and record.get('state') in NONTERMINAL_STATES:
                matches.append((path, record))
        if len(matches) != 1:
            raise LifecycleInvariantError(f'final_delivery_record_count:{len(matches)}')
        path, record = matches[0]
        _assert_owned(record)
        turn = dict(record.get('turn') or {})
        existing_output = str(turn.get('terminal_output_id') or '').strip()
        if existing_output and existing_output != output_id:
            raise LifecycleConflict('terminal_output_id_changed')
        previous_receipt = turn.get('completion_receipt')
        if isinstance(previous_receipt, dict) and previous_receipt.get('source') == 'gateway_terminal':
            turn['gateway_terminal_receipt'] = previous_receipt
        turn.update({
            'final_delivery_status': 'final_delivered',
            'terminal_output_id': output_id,
            'final_delivered_at': now_iso(),
            'completion_receipt': {
                'source': 'air_model_final',
                'terminal_output_id': output_id,
                'observed_at': now_iso(),
            },
        })
        record['turn'] = turn
        record['updated_at'] = now_iso()
        _write_json(path, record)
        return record


def _has_completion_receipt(record: dict[str, Any]) -> bool:
    """Accept an AIR model-final observation or a verified successful backend turn end."""
    turn = record.get('turn') if isinstance(record.get('turn'), dict) else {}
    if turn.get('final_delivery_status') == 'final_delivered':
        return True
    receipt = turn.get('completion_receipt')
    if not isinstance(receipt, dict) or receipt.get('source') != 'gateway_terminal':
        return False
    state = str(record.get('state') or '')
    status = str(receipt.get('status') or '').strip()
    expected_terminal = (
        (state == 'TURN_EXIT_WAIT' and status == 'done' and receipt.get('aborted_last_run') is False)
        or (state == 'BUSINESS_FAILED' and status in {'done', 'failed'}
            and receipt.get('aborted_last_run') is False)
    )
    return (
        expected_terminal
        and str(receipt.get('openclaw_run_id') or '').strip() == str(record.get('openclaw_run_id') or '').strip()
        and str(receipt.get('session_id') or '').strip() == str(record.get('expected_session_id') or '').strip()
        and str(receipt.get('lifecycle_revision') or '').strip() == str(record.get('expected_lifecycle_revision') or '').strip()
        and isinstance(receipt.get('ended_at'), int)
        and not isinstance(receipt.get('ended_at'), bool)
        and receipt.get('ended_at') > 0
    )


def reconcile_gateway_terminal_receipt(run_id: str, snapshot: dict[str, Any]) -> dict[str, Any]:
    """Persist Gateway completion facts when a tool-ending turn has no text."""
    requested = str(run_id or '').strip()
    with _locked():
        record = _owned_record(requested)
        state = str(record.get('state') or '')
        if state not in {'TURN_EXIT_WAIT', 'BUSINESS_FAILED'}:
            raise LifecycleInvariantError('gateway_terminal_receipt_requires_turn_exit_wait')
        business = record.get('business') if isinstance(record.get('business'), dict) else {}
        if state == 'TURN_EXIT_WAIT' and not all((business.get('catalog_applied'), business.get('logout_verified'))):
            raise LifecycleInvariantError('gateway_terminal_receipt_requires_business_durable')
        if state == 'BUSINESS_FAILED':
            status_path = Path(str(record.get('artifact_root') or '')) / 'runner_status.json'
            status_payload = _read_json(status_path)
            if (status_payload.get('terminal') is not True
                    or str(status_payload.get('run_id') or '').strip() != requested):
                raise LifecycleInvariantError('gateway_terminal_receipt_requires_business_terminal')
        turn = record.get('turn') if isinstance(record.get('turn'), dict) else {}
        if turn.get('final_delivery_status') == 'final_delivered':
            return record
        if not bool(snapshot.get('exists')) or str(snapshot.get('key') or '') != _record_session_key(record) or str(snapshot.get('agentId') or '') != AGENT_ID:
            raise LifecycleConflict('gateway_terminal_receipt_identity_mismatch')
        if (str(snapshot.get('sessionId') or '').strip() != str(record.get('expected_session_id') or '').strip()
                or str(snapshot.get('lifecycleRevision') or '').strip() != str(record.get('expected_lifecycle_revision') or '').strip()):
            raise LifecycleConflict('gateway_terminal_receipt_identity_mismatch')
        if (str(snapshot.get('status') or '').strip() != 'done'
                or snapshot.get('hasActiveRun') is not False
                or snapshot.get('activeRunIds') != []):
            return record
        last_run_id = str(snapshot.get('lastRunId') or '').strip()
        if not last_run_id:
            return record
        if last_run_id != str(record.get('openclaw_run_id') or '').strip():
            raise LifecycleInvariantError('gateway_terminal_receipt_run_mismatch')
        ended_at = snapshot.get('endedAt')
        if not isinstance(ended_at, int) or isinstance(ended_at, bool) or ended_at <= 0:
            return record
        if snapshot.get('abortedLastRun') is None:
            return record
        if snapshot.get('abortedLastRun') is not False:
            raise LifecycleInvariantError('gateway_terminal_receipt_aborted')
        blocker = _session_quiescence_blocker(record, snapshot, allow_failed=state == 'BUSINESS_FAILED')
        if blocker:
            raise LifecycleInvariantError(f'gateway_terminal_receipt_{blocker}')
        receipt = {
            'source': 'gateway_terminal',
            'openclaw_run_id': str(record.get('openclaw_run_id') or '').strip(),
            'session_id': str(record.get('expected_session_id') or '').strip(),
            'lifecycle_revision': str(record.get('expected_lifecycle_revision') or '').strip(),
            'status': 'done',
            'ended_at': ended_at,
            'aborted_last_run': False,
        }
        existing = turn.get('completion_receipt')
        if isinstance(existing, dict) and {key: existing.get(key) for key in receipt} == receipt:
            return record
        if existing is not None:
            raise LifecycleConflict('gateway_terminal_receipt_changed')
        receipt['observed_at'] = now_iso()
        turn['completion_receipt'] = receipt
        record['turn'] = turn
        record['updated_at'] = now_iso()
        _write_json(_record_path(requested), record)
        return record


def reconcile_gateway_nonterminal_turn_end(run_id: str, snapshot: dict[str, Any]) -> dict[str, Any]:
    """Turn an exact, quiescent nonterminal Gateway end into business failure.

    A provider/runtime boundary can report either ``done`` or ``failed`` after
    ending a tool-driving turn without reaching the catalog terminal action.
    The mirror then has no valid business terminal to deliver. Gateway's
    identity-fenced terminal session snapshot closes that exact run, but never
    resumes it or fabricates business success.
    """
    requested = str(run_id or '').strip()
    with _locked():
        record = _owned_record(requested)
        if record.get('state') != 'TURN_RUNNING':
            return record
        if (
            not bool(snapshot.get('exists'))
            or str(snapshot.get('key') or '') != _record_session_key(record)
            or str(snapshot.get('agentId') or '') != AGENT_ID
            or str(snapshot.get('sessionId') or '').strip() != str(record.get('expected_session_id') or '').strip()
            or str(snapshot.get('lifecycleRevision') or '').strip() != str(record.get('expected_lifecycle_revision') or '').strip()
        ):
            raise LifecycleConflict('gateway_failed_turn_identity_mismatch')
        gateway_status = str(snapshot.get('status') or '').strip()
        if (
            gateway_status not in {'done', 'failed'}
            or snapshot.get('hasActiveRun') is not False
            or snapshot.get('activeRunIds') != []
            or snapshot.get('abortedLastRun') is not False
        ):
            return record
        openclaw_run_id = str(record.get('openclaw_run_id') or '').strip()
        if not openclaw_run_id or str(snapshot.get('lastRunId') or '').strip() != openclaw_run_id:
            raise LifecycleInvariantError('gateway_failed_turn_run_mismatch')
        ended_at = snapshot.get('endedAt')
        if not isinstance(ended_at, int) or isinstance(ended_at, bool) or ended_at <= 0:
            return record
        if _session_quiescence_blocker(
            record, snapshot, allow_failed=gateway_status == 'failed'):
            return record
        failed = gateway_status == 'failed'
        failure_reason = (
            'openclaw_gateway_turn_failed_without_terminal_output'
            if failed else
            'openclaw_gateway_turn_stopped_without_business_terminal'
        )
        receipt = {
            'source': 'gateway_terminal',
            'openclaw_run_id': openclaw_run_id,
            'session_id': str(record.get('expected_session_id') or '').strip(),
            'lifecycle_revision': str(record.get('expected_lifecycle_revision') or '').strip(),
            'status': gateway_status,
            'ended_at': ended_at,
            'aborted_last_run': snapshot.get('abortedLastRun'),
            'observed_at': now_iso(),
        }
        status_path = Path(str(record.get('artifact_root') or '')) / 'runner_status.json'
        runner_status = _read_json(status_path)
        runner_status.update({
            'run_id': requested,
            'task_type': 'arsenal_catalog_update_dispatch',
            'ok': False,
            'terminal': True,
            'submitted': True,
            'status': 'gateway_turn_failed' if failed else 'gateway_turn_stopped_nonterminal',
            'reason': failure_reason,
            'openclaw_run_id': openclaw_run_id,
            'gateway_terminal': receipt,
            'updated_at': now_iso(),
        })
        _write_json(status_path, runner_status)
        turn = dict(record.get('turn') or {})
        turn.update({
            'gateway_status': gateway_status,
            'active_run_ids': [],
            'no_inflight_tools_observed_at': now_iso(),
            'completion_receipt': receipt,
        })
        record['turn'] = turn
        record['state'] = 'BUSINESS_FAILED'
        record['failure_reason'] = failure_reason
        record['updated_at'] = now_iso()
        _write_json(_record_path(requested), record)
        return record


def release_unsubmitted(run_id: str, *, reason: str) -> dict[str, Any]:
    requested = str(run_id or '').strip()
    with _locked():
        record = _owned_record(requested)
        if record.get('state') == 'BUSINESS_FAILED' and record.get('lease', {}).get('released_at'):
            return record
        turn = record.get('turn') if isinstance(record.get('turn'), dict) else {}
        if (
            record.get('state') not in {'LEASED', 'BUSINESS_FAILED', 'CLEANUP_FAILED_HELD'}
            or (
                record.get('state') == 'CLEANUP_FAILED_HELD'
                and not (
                    str(record.get('failure_reason') or '').startswith('bootstrap_reconciliation_describe_failed:')
                    or _retained_session_backend(record)
                )
            )
            or record.get('openclaw_run_id')
            or (
                not _retained_session_backend(record)
                and (record.get('expected_session_id') or record.get('expected_lifecycle_revision'))
            )
            or str(turn.get('submission_state') or 'not_started') != 'not_started'
        ):
            raise LifecycleInvariantError('cannot_release_submitted_lifecycle')
        lease = _read_json(LEASE_PATH)
        if (
            str(lease.get('owner_run_id') or '') != requested
            or int(lease.get('epoch') or 0) != int(record.get('lifecycle_epoch') or 0)
            or lease.get('released_at')
        ):
            raise LifecycleConflict('unsubmitted_release_lease_mismatch')
        released_at = now_iso()
        record['state'] = 'BUSINESS_FAILED'
        record['failure_reason'] = str(reason or '').strip()[:240]
        record['lease']['released_at'] = released_at
        record['updated_at'] = released_at
        lease['released_at'] = released_at
        status_path = Path(str(record.get('artifact_root') or '')) / 'runner_status.json'
        runner_status = _read_json(status_path)
        if not (
            runner_status.get('terminal') is True
            and str(runner_status.get('status') or '') == 'aborted_by_qqma'
        ):
            runner_status.update({
                'run_id': requested,
                'task_type': 'arsenal_catalog_update_dispatch',
                'ok': False,
                'started': False,
                'submitted': False,
                'terminal': True,
                'status': 'bootstrap_failed_before_session_bind',
                'reason': record['failure_reason'],
                'lifecycle_epoch': int(record.get('lifecycle_epoch') or 0),
                'updated_at': released_at,
            })
        _write_json(status_path, runner_status)
        _write_json(LEASE_PATH, lease)
        _write_json(_record_path(requested), record)
        marker = _read_json(ACTIVE_RUN_PATH)
        marker_epoch = marker.get('lifecycle_epoch')
        if (
            str(marker.get('run_id') or '').strip() == requested
            and (marker_epoch in (None, '') or int(marker_epoch) == int(record.get('lifecycle_epoch') or 0))
        ):
            try:
                ACTIVE_RUN_PATH.unlink()
            except FileNotFoundError:
                pass
        return record


def reconcile_unbound_bootstrap_once(run_id: str) -> dict[str, Any]:
    """Fail closed on a dead pre-bind runner; never resume or resubmit it."""
    requested = str(run_id or '').strip()
    if not requested:
        return {}
    with _run_execution_lock(requested) as acquired:
        if not acquired:
            return load_record(requested)
        record = load_record(requested)
        if record.get('state') != 'LEASED':
            return record
        turn = record.get('turn') if isinstance(record.get('turn'), dict) else {}
        if (
            record.get('expected_session_id')
            or record.get('expected_lifecycle_revision')
            or record.get('openclaw_run_id')
            or str(turn.get('submission_state') or 'not_started') != 'not_started'
        ):
            return record
        marker = _read_json(ACTIVE_RUN_PATH)
        if (
            str(marker.get('run_id') or '').strip() != requested
            or int(marker.get('lifecycle_epoch') or 0) != int(record.get('lifecycle_epoch') or 0)
        ):
            return record
        identity = record.get('bootstrap_process') if isinstance(record.get('bootstrap_process'), dict) else {}
        if not identity or _bootstrap_process_alive(identity):
            return record

        from alyx_interaction_runtime.app.alyx_session_cli import describe_session_identity

        try:
            snapshot = describe_session_identity(_record_session_key(record), agent_id=AGENT_ID)
        except Exception as exc:
            return hold_run(
                requested,
                reason=f'bootstrap_reconciliation_describe_failed:{exc.__class__.__name__}:{str(exc)[:160]}',
                state='CLEANUP_FAILED_HELD',
            )
        if bool(snapshot.get('exists')):
            return hold_run(
                requested,
                reason='orphaned_unbound_bootstrap_session_exists',
                state='IDENTITY_MISMATCH_HELD',
            )
        return release_unsubmitted(requested, reason='service_restart_before_session_bind')


def hold_run(
    run_id: str,
    *,
    reason: str,
    state: str = 'CLEANUP_FAILED_HELD',
    candidate_openclaw_run_id: str = '',
) -> dict[str, Any]:
    requested = str(run_id or '').strip()
    if state not in {'CLEANUP_FAILED_HELD', 'BUSINESS_FAILED', 'IDENTITY_MISMATCH_HELD'}:
        raise LifecycleInvariantError('invalid_held_state')
    with _locked():
        record = _owned_record(requested)
        candidate = str(candidate_openclaw_run_id or '').strip()
        if candidate and not record.get('openclaw_run_id'):
            record['openclaw_run_id'] = candidate
        record['state'] = state
        record['failure_reason'] = str(reason or '').strip()[:240]
        record['updated_at'] = now_iso()
        _write_json(_record_path(requested), record)
        return record


def _session_quiescence_blocker(
    record: dict[str, Any], snapshot: dict[str, Any], *, allow_killed: bool = False,
    allow_failed: bool = False,
) -> str:
    """A retained terminal writer is a fence, not proof of an active run.

    Never clear it locally. Official sessions.delete still owns the final drain,
    admission closure and compare-and-delete checks.
    """
    if snapshot.get('hasActiveRun') is not False or snapshot.get('activeRunIds') != []:
        return 'active_work_present'
    status = str(snapshot.get('status') or '').strip()
    allowed_statuses = {'idle', 'done'}
    if allow_killed:
        allowed_statuses.add('killed')
    if allow_failed:
        allowed_statuses.add('failed')
    if status not in allowed_statuses:
        return 'session_not_quiescent'
    writer = str(snapshot.get('activeWriterRunId') or '').strip()
    if writer and (status == 'idle' or writer != str(record.get('openclaw_run_id') or '').strip()):
        return 'writer_mismatch'
    return ''


def _terminal_receipt_fence(record: dict[str, Any], snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the immutable terminal facts needed for a CAS-only retry."""
    turn = record.get('turn') if isinstance(record.get('turn'), dict) else {}
    receipt = turn.get('completion_receipt')
    if not isinstance(receipt, dict) or receipt.get('source') != 'gateway_terminal':
        receipt = turn.get('gateway_terminal_receipt')
    if not isinstance(receipt, dict) or receipt.get('source') != 'gateway_terminal':
        model_final_receipt = turn.get('completion_receipt')
        run_id = str(record.get('openclaw_run_id') or '').strip()
        output_id = str(turn.get('terminal_output_id') or '').strip()
        if (
            not isinstance(snapshot, dict)
            or not isinstance(model_final_receipt, dict)
            or model_final_receipt.get('source') != 'air_model_final'
            or turn.get('final_delivery_status') != 'final_delivered'
            or str(model_final_receipt.get('terminal_output_id') or '').strip() != output_id
            or not run_id or not output_id
            or str(snapshot.get('sessionId') or '').strip() != str(record.get('expected_session_id') or '').strip()
            or str(snapshot.get('lifecycleRevision') or '').strip() != str(record.get('expected_lifecycle_revision') or '').strip()
            or str(snapshot.get('lastRunId') or '').strip() != run_id
            or str(snapshot.get('status') or '').strip() not in {'done', 'failed'}
            or snapshot.get('abortedLastRun') is not False
            or not isinstance(snapshot.get('endedAt'), int)
            or isinstance(snapshot.get('endedAt'), bool)
            or snapshot.get('endedAt') <= 0
            or _session_quiescence_blocker(
                record, snapshot, allow_failed=str(snapshot.get('status') or '').strip() == 'failed')
        ):
            return {}
        return {
            'source': 'air_model_final_plus_official_snapshot',
            'openclaw_run_id': run_id,
            'ended_at': snapshot['endedAt'],
            'status': str(snapshot.get('status') or '').strip(),
            'aborted_last_run': False,
        }
    ended_at = receipt.get('ended_at')
    run_id = str(receipt.get('openclaw_run_id') or '').strip()
    receipt_status = str(receipt.get('status') or '').strip()
    expected_terminal = (
        (receipt_status == 'done' and receipt.get('aborted_last_run') is False)
        or (receipt_status == 'failed' and receipt.get('aborted_last_run') is False)
    )
    if (
        not run_id
        or run_id != str(record.get('openclaw_run_id') or '').strip()
        or not isinstance(ended_at, int)
        or isinstance(ended_at, bool)
        or ended_at <= 0
        or not expected_terminal
        or str(receipt.get('session_id') or '').strip() != str(record.get('expected_session_id') or '').strip()
        or str(receipt.get('lifecycle_revision') or '').strip() != str(record.get('expected_lifecycle_revision') or '').strip()
    ):
        return {}
    fence = {
        'openclaw_run_id': run_id,
        'ended_at': ended_at,
        'status': receipt_status,
        'aborted_last_run': receipt.get('aborted_last_run'),
    }
    if isinstance(snapshot, dict):
        if (
            str(snapshot.get('lastRunId') or '').strip() == run_id
            and snapshot.get('endedAt') == ended_at
            and str(snapshot.get('status') or '').strip() == receipt_status
            and snapshot.get('abortedLastRun') == receipt.get('aborted_last_run')
        ):
            return fence
        return {}
    return fence


def _is_official_cas_changed_error(error: Exception) -> bool:
    """Limit refresh to the explicit Gateway compare-and-delete rejection."""
    detail = str(error or '').casefold()
    return 'gateway_sessions_delete_failed:' in detail and 'changed before deletion' in detail


def _refresh_delete_request_after_cas_rejection(
    run_id: str,
    snapshot: dict[str, Any],
    *,
    operator_approval: dict[str, str] | None = None,
    preservation_baseline: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Rebuild only updatedAt after one fully verified official CAS rejection."""
    requested = str(run_id or '').strip()
    with _locked():
        record = _owned_record(requested)
        delete = record.get('delete') if isinstance(record.get('delete'), dict) else {}
        old_request = delete.get('request') if isinstance(delete.get('request'), dict) else {}
        old_updated_at = old_request.get('expectedSessionUpdatedAt')
        terminal_fence = _terminal_receipt_fence(record, snapshot)
        if (
            record.get('state') != 'IDENTITY_MISMATCH_HELD'
            or not _is_official_cas_changed_error(RuntimeError(str(delete.get('last_error') or '')))
            or int(delete.get('fence_refresh_attempts') or 0) >= 1
            or not isinstance(old_updated_at, int)
            or isinstance(old_updated_at, bool)
            or old_request.get('key') != _record_session_key(record)
            or old_request.get('agentId') != AGENT_ID
            or old_request.get('expectedSessionId') != record.get('expected_session_id')
            or old_request.get('expectedLifecycleRevision') != record.get('expected_lifecycle_revision')
            or not terminal_fence
        ):
            return None
        current_updated_at = snapshot.get('updatedAt') if isinstance(snapshot, dict) else None
        if (
            not isinstance(current_updated_at, int)
            or isinstance(current_updated_at, bool)
            or current_updated_at < 0
            or current_updated_at <= old_updated_at
            or not bool(snapshot.get('exists'))
            or str(snapshot.get('key') or '') != _record_session_key(record)
            or str(snapshot.get('agentId') or '') != AGENT_ID
            or str(snapshot.get('sessionId') or '') != str(record.get('expected_session_id') or '')
            or str(snapshot.get('lifecycleRevision') or '') != str(record.get('expected_lifecycle_revision') or '')
            or str(snapshot.get('status') or '') != terminal_fence['status']
            or snapshot.get('abortedLastRun') != terminal_fence['aborted_last_run']
            or snapshot.get('hasActiveRun') is not False
            or snapshot.get('activeRunIds') != []
            or str(snapshot.get('lastRunId') or '').strip() != terminal_fence['openclaw_run_id']
            or snapshot.get('endedAt') != terminal_fence['ended_at']
            or _session_quiescence_blocker(
                record,
                snapshot,
                allow_failed=terminal_fence['status'] == 'failed',
            )
        ):
            return None
        history = delete.get('fence_refresh_history') if isinstance(delete.get('fence_refresh_history'), list) else []
        history.append({
            'request': dict(old_request),
            'attempt': int(delete.get('attempt') or 0),
            'error_class': delete.get('last_error_class'),
            'error': str(delete.get('last_error') or ''),
            'rejected_at': record.get('updated_at'),
            'read_back': dict(snapshot),
            'operator_approval': dict(operator_approval) if operator_approval else None,
        })
        fresh_request = dict(old_request)
        fresh_request['expectedSessionUpdatedAt'] = current_updated_at
        delete.update({
            'request': fresh_request,
            'outcome': 'ready',
            'next_retry_at': None,
            'fence_refresh_attempts': int(delete.get('fence_refresh_attempts') or 0) + 1,
            'fence_refresh_history': history,
            'terminal_fence': terminal_fence,
        })
        if preservation_baseline is not None:
            delete['preservation_baseline'] = preservation_baseline
        record['expected_session_updated_at'] = current_updated_at
        record['state'] = 'DELETE_READY'
        record['updated_at'] = now_iso()
        _write_json(_record_path(requested), record)
        return record


def reverify_changed_cas_rejection(
    run_id: str, *, operator_user_id: str, reason: str,
) -> dict[str, Any]:
    """Explicitly authorize one read-back-only CAS fence refresh for a held run."""
    from alyx_interaction_runtime.app.alyx_session_cli import (
        describe_session_identity, list_session_identities,
    )

    requested = str(run_id or '').strip()
    operator = str(operator_user_id or '').strip()
    explanation = str(reason or '').strip()
    if not requested or not operator or not explanation:
        raise LifecycleInvariantError('cas_refresh_operator_and_reason_required')
    with _run_execution_lock(requested) as acquired:
        if not acquired:
            raise LifecycleConflict('cas_refresh_coordinator_busy')
        record = load_record(requested)
        if record.get('state') != 'IDENTITY_MISMATCH_HELD':
            raise LifecycleInvariantError('cas_refresh_requires_identity_mismatch_hold')
        if operator != str(record.get('operator_user_id') or '').strip():
            raise LifecycleInvariantError('cas_refresh_operator_mismatch')
        business_facts = _manual_business_facts(record)
        successful_business_unchanged = all((
            business_facts['catalog_applied'],
            business_facts['final_apply_unchanged'],
            business_facts['logout_evidence_valid'],
            business_facts['notice_resumable'],
        ))
        failure_cleanup = record.get('failure_cleanup') if isinstance(record.get('failure_cleanup'), dict) else {}
        failure_evidence = (
            failure_cleanup.get('evidence_files')
            if isinstance(failure_cleanup.get('evidence_files'), dict) else {}
        )
        failed_business_unchanged = bool(failure_evidence) and all(
            Path(str(path)).is_file() and _file_sha256(Path(str(path))) == digest
            for path, digest in failure_evidence.items()
        )
        if not successful_business_unchanged and not failed_business_unchanged:
            raise LifecycleInvariantError('cas_refresh_business_evidence_changed')
        snapshot = describe_session_identity(_record_session_key(record), agent_id=AGENT_ID)
        preservation_baseline = _capture_cleanup_preservation_baseline(
            record, list_session_identities(limit=5000))
        refreshed = _refresh_delete_request_after_cas_rejection(
            requested, snapshot,
            operator_approval={'operator_user_id': operator, 'reason': explanation, 'authorized_at': now_iso()},
            preservation_baseline=preservation_baseline,
        )
        if not refreshed:
            raise LifecycleConflict('cas_refresh_readback_fence_rejected')
        return refreshed


def build_delete_request(run_id: str, snapshot: dict[str, Any]) -> dict[str, Any]:
    requested = str(run_id or '').strip()
    with _locked():
        record = _owned_record(requested)
        failed_terminal = record.get('state') == 'BUSINESS_FAILED'
        if record.get('state') not in {'TURN_EXIT_WAIT', 'BUSINESS_FAILED'}:
            raise LifecycleInvariantError(f'delete_ready_requires_turn_exit_wait:{record.get("state")}')
        business = record.get('business') if isinstance(record.get('business'), dict) else {}
        turn = record.get('turn') if isinstance(record.get('turn'), dict) else {}
        if failed_terminal:
            status_path = Path(str(record.get('artifact_root') or '')) / 'runner_status.json'
            status_payload = _read_json(status_path)
            if (not record.get('openclaw_run_id') or not _has_completion_receipt(record)
                    or status_payload.get('terminal') is not True
                    or str(status_payload.get('run_id') or '').strip() != requested):
                raise LifecycleInvariantError('failed_delete_ready_barrier_incomplete')
            from plugins.arsenal import arsenal_catalog
            evidence_paths = [
                status_path,
                Path(str(record.get('artifact_root') or '')) / 'final_apply.json',
                Path(str(record.get('artifact_root') or '')) / 'launch_notice_delivery.json',
                arsenal_catalog.SHOP_FRONT_PATH,
            ]
            record['failure_cleanup'] = {
                'evidence_files': {
                    str(path): _file_sha256(path)
                    for path in evidence_paths
                    if path.is_file()
                },
                'prepared_at': now_iso(),
            }
        elif not all((business.get('catalog_applied'), business.get('logout_verified'), _has_completion_receipt(record))):
            raise LifecycleInvariantError('delete_ready_barrier_incomplete')
        if not bool(snapshot.get('exists')):
            raise LifecycleInvariantError('delete_ready_target_missing')
        if str(snapshot.get('key') or '') != _record_session_key(record) or str(snapshot.get('agentId') or '') != AGENT_ID:
            record['state'] = 'IDENTITY_MISMATCH_HELD'
            record['updated_at'] = now_iso()
            _write_json(_record_path(requested), record)
            raise LifecycleConflict('delete_ready_identity_mismatch')
        if str(snapshot.get('sessionId') or '') != str(record.get('expected_session_id') or '') or str(snapshot.get('lifecycleRevision') or '') != str(record.get('expected_lifecycle_revision') or ''):
            record['state'] = 'IDENTITY_MISMATCH_HELD'
            record['updated_at'] = now_iso()
            _write_json(_record_path(requested), record)
            raise LifecycleConflict('delete_ready_identity_mismatch')
        blocker = _session_quiescence_blocker(record, snapshot, allow_failed=failed_terminal)
        if blocker:
            raise LifecycleInvariantError(f'delete_ready_{blocker}')
        updated_at = snapshot.get('updatedAt')
        if not isinstance(updated_at, int) or updated_at < 0:
            raise LifecycleInvariantError('delete_ready_updated_at_missing')
        target_key = _record_session_key(record)
        operation_id = _operation_id(requested, target_key, record['expected_session_id'], record['expected_lifecycle_revision'])
        request = {
            'key': target_key,
            'agentId': AGENT_ID,
            'deleteTranscript': True,
            'expectedSessionId': record['expected_session_id'],
            'expectedLifecycleRevision': record['expected_lifecycle_revision'],
            'expectedSessionUpdatedAt': updated_at,
        }
        record['expected_session_updated_at'] = updated_at
        record['turn'].update({
            'gateway_status': str(snapshot.get('status') or ''),
            'active_run_ids': [],
            'no_inflight_tools_observed_at': now_iso(),
        })
        record['delete'].update({
            'operation_id': operation_id,
            'idempotency_key': operation_id,
            'request': request,
            'outcome': 'ready',
            # A later CAS-only rejection may refresh only updatedAt, and only
            # when this terminal observation remains exactly the same.
            'terminal_fence': _terminal_receipt_fence(record, snapshot),
        })
        record['state'] = 'DELETE_READY'
        record['updated_at'] = now_iso()
        _write_json(_record_path(requested), record)
        return request


def _identity_digest(rows: list[dict[str, Any]], target_session_key: str) -> str:
    stable = sorted(
        (str(row.get('agentId') or ''), str(row.get('key') or ''), str(row.get('sessionId') or ''))
        for row in rows
        if str(row.get('key') or '') != target_session_key
    )
    return hashlib.sha256(json.dumps(stable, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()


def _identity_fingerprints(rows: list[dict[str, Any]], target_session_key: str) -> list[str]:
    """Hash non-target identities so concurrent additions do not look destructive."""
    identities = {
        (str(row.get('agentId') or ''), str(row.get('key') or ''), str(row.get('sessionId') or ''))
        for row in rows
        if str(row.get('key') or '') != target_session_key
    }
    return sorted(
        hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()
        for identity in identities
    )


def capture_predelete_digest(run_id: str, rows: list[dict[str, Any]]) -> str:
    requested = str(run_id or '').strip()
    with _locked():
        record = _owned_record(requested)
        target_key = _record_session_key(record)
        digest = _identity_digest(rows, target_key)
        if record.get('state') not in {'TURN_EXIT_WAIT', 'BUSINESS_FAILED', 'DELETE_READY'}:
            raise LifecycleInvariantError(f'predelete_digest_wrong_state:{record.get("state")}')
        record['verification']['other_session_identity_digest_before'] = digest
        record['verification']['other_session_identity_fingerprints_before'] = _identity_fingerprints(rows, target_key)
        record['updated_at'] = now_iso()
        _write_json(_record_path(requested), record)
    return digest


def begin_delete(run_id: str) -> dict[str, Any]:
    requested = str(run_id or '').strip()
    with _locked():
        record = _owned_record(requested)
        if record.get('state') not in {'DELETE_READY', 'DELETE_RETRYABLE'}:
            raise LifecycleInvariantError(f'delete_begin_wrong_state:{record.get("state")}')
        request = record.get('delete', {}).get('request')
        if not isinstance(request, dict):
            raise LifecycleInvariantError('delete_request_missing')
        record['delete']['attempt'] = int(record['delete'].get('attempt') or 0) + 1
        record['delete']['request_started_at'] = now_iso()
        record['delete']['outcome'] = 'in_flight'
        record['state'] = 'DELETE_IN_FLIGHT'
        record['updated_at'] = now_iso()
        _write_json(_record_path(requested), record)
        return dict(request)


def record_delete_success(run_id: str, response: dict[str, Any]) -> dict[str, Any]:
    requested = str(run_id or '').strip()
    archives = response.get('archived') if isinstance(response.get('archived'), list) else []
    with _locked():
        record = _owned_record(requested)
        if (response.get('ok') is not True or response.get('deleted') is not True
                or str(response.get('key') or '') != _record_session_key(record)):
            raise LifecycleInvariantError('delete_success_receipt_invalid')
        if record.get('state') != 'DELETE_IN_FLIGHT':
            raise LifecycleInvariantError(f'delete_success_wrong_state:{record.get("state")}')
        record['delete'].update({'response': response, 'outcome': 'succeeded', 'last_error_class': None})
        record['verification']['official_archive_paths'] = [str(item) for item in archives]
        record['verification']['archive_receipt_recorded'] = bool(archives)
        record['state'] = 'DELETE_SUCCEEDED'
        record['updated_at'] = now_iso()
        _write_json(_record_path(requested), record)
        return record


def _classify_delete_error(detail: str) -> tuple[str, str]:
    lowered = detail.casefold()
    if any(token in lowered for token in ('outcome_unknown', 'ack_timeout', 'unconfirmed_result', 'not found', 'missing')):
        return 'DELETE_UNKNOWN', 'unknown'
    if 'changed before deletion' in lowered or 'lifecycle' in lowered and 'changed' in lowered:
        return 'IDENTITY_MISMATCH_HELD', 'identity_mismatch'
    if any(token in lowered for token in (
        'gateway not reachable', 'econnrefused', 'etimedout', 'connection refused',
        'connection timed out', 'still active', 'unavailable', 'archive', 'disk',
        'enospc', 'temporar',
    )):
        return 'DELETE_RETRYABLE', 'retryable'
    return 'CLEANUP_FAILED_HELD', 'failed'


def record_delete_error(run_id: str, error: Exception) -> dict[str, Any]:
    requested = str(run_id or '').strip()
    detail = str(error or '')[:500]
    state, outcome = _classify_delete_error(detail)
    with _locked():
        record = _owned_record(requested)
        if record.get('state') != 'DELETE_IN_FLIGHT':
            raise LifecycleInvariantError(f'delete_error_wrong_state:{record.get("state")}')
        attempt = int(record['delete'].get('attempt') or 0)
        next_retry_at = None
        if state == 'DELETE_RETRYABLE':
            delay = min(DELETE_RETRY_MAX_SECONDS, DELETE_RETRY_BASE_SECONDS * (2 ** max(0, min(attempt - 1, 10))))
            next_retry_at = time.time() + delay
        elif state == 'DELETE_UNKNOWN' and attempt < 3:
            next_retry_at = time.time() + DELETE_RETRY_BASE_SECONDS
        record['delete'].update({
            'outcome': outcome,
            'last_error_class': error.__class__.__name__,
            'last_error': detail,
            'next_retry_at': next_retry_at,
        })
        record['state'] = state
        record['updated_at'] = now_iso()
        _write_json(_record_path(requested), record)
        return record


def reconcile_retained_nonterminal_turn_end(
    run_id: str,
    *,
    operator_user_id: str,
    air_task_status: dict[str, Any],
) -> dict[str, Any]:
    """Persist a failed retained AIR turn that ended without business terminal.

    Retained AIR MCP sessions have no Gateway snapshot to reconcile.  The
    durable AIR task row is therefore the authoritative terminal fence, but it
    may only close the exact run owned by this lifecycle record.  This records
    failure evidence; it never applies catalog data or releases the lease.
    """
    requested = str(run_id or '').strip()
    operator = str(operator_user_id or '').strip()
    status = dict(air_task_status or {})
    if not requested or not operator:
        raise LifecycleInvariantError('retained_turn_end_identity_missing')
    with _locked():
        record = _owned_record(requested)
        if not _retained_session_backend(record):
            raise LifecycleInvariantError('retained_turn_end_requires_retained_run')
        if record.get('state') not in {'TURN_RUNNING', 'BUSINESS_FAILED'}:
            raise LifecycleInvariantError('retained_turn_end_invalid_state')
        if operator != str(record.get('operator_user_id') or '').strip():
            raise LifecycleInvariantError('retained_turn_end_operator_mismatch')
        task_id = str(record.get('openclaw_run_id') or '').strip()
        task_state = str(status.get('state') or '').strip()
        native_backend = str(record.get('session_backend') or '').strip() == 'windows_native_owner'
        if native_backend:
            terminal_state_ok = task_state in {'FAILED', 'SUCCEEDED', 'HELD_AMBIGUOUS'}
            owner_ok = str(status.get('owner') or '').strip() == 'windows_native_owner'
            lease_released = not str(status.get('claim_owner') or '').strip() and status.get('lease_expires_at_ms') is None
        else:
            terminal_state_ok = task_state in {'failed', 'completed', 'cancelled'}
            owner_ok = str(status.get('owner') or '').strip() in {'', 'dsh:alyx'}
            lease_released = task_state == 'cancelled' or int(status.get('claim_lease_expires_at_ms') or 0) == 0
        if (
            not task_id
            or str(status.get('task_id') or '').strip() != task_id
            or not terminal_state_ok
            or not owner_ok
            or not lease_released
        ):
            raise LifecycleInvariantError('retained_turn_end_air_task_not_terminal')
        identity = record.get('bootstrap_process') if isinstance(record.get('bootstrap_process'), dict) else {}
        if identity and _bootstrap_process_alive(identity):
            raise LifecycleInvariantError('retained_turn_end_bootstrap_alive')
        failure_reason = str(status.get('failure_reason') or '').strip()
        if not failure_reason:
            failure_reason = 'air_retained_turn_stopped_without_business_terminal'
        receipt = {
            'source': 'windows_native_task_terminal' if native_backend else 'air_task_terminal',
            'task_id': task_id,
            'task_state': task_state,
            'failure_reason': failure_reason,
            'claim_epoch': int(status.get('claim_epoch') or 0),
            'observed_at': now_iso(),
        }
        status_path = Path(str(record.get('artifact_root') or '')) / 'runner_status.json'
        runner_status = _read_json(status_path)
        if not (
            runner_status.get('terminal') is True
            and str(runner_status.get('run_id') or '').strip() == requested
        ):
            runner_status.update({
                'run_id': requested,
                'task_type': 'arsenal_catalog_update_dispatch',
                'ok': False,
                'terminal': True,
                'submitted': True,
                'status': 'air_retained_turn_failed_without_business_terminal',
                'reason': failure_reason,
                'openclaw_run_id': task_id,
                'air_task_terminal': receipt,
                'updated_at': now_iso(),
            })
            _write_json(status_path, runner_status)
        turn = dict(record.get('turn') or {})
        turn.update({
            'active_run_ids': [],
            'no_inflight_tools_observed_at': now_iso(),
            'completion_receipt': receipt,
            'final_delivery_status': 'failed_terminal_observed',
        })
        record['turn'] = turn
        record['state'] = 'BUSINESS_FAILED'
        record['failure_reason'] = failure_reason[:240]
        record['updated_at'] = now_iso()
        _write_json(_record_path(requested), record)
        return record


def reconcile_native_operator_release(
    run_id: str, *, operator_user_id: str, expected_lifecycle_epoch: int,
    expected_claim_epoch: int, reason: str,
) -> dict[str, Any]:
    """Release the lifecycle lease only after a durable native operator release.

    The native receipt is read from the configured owner database, not supplied
    by the caller. Both independent generations are explicit fences. No native
    task, runner artifact, credential, or business success is modified here.
    """
    from alyx_interaction_runtime.native_owner.enqueue import native_owner_db_path
    from alyx_interaction_runtime.native_owner.store import NativeTaskStore

    requested = str(run_id or '').strip()
    operator = str(operator_user_id or '').strip()
    explanation = str(reason or '').strip()
    if (not requested or not operator or not explanation
            or type(expected_lifecycle_epoch) is not int or expected_lifecycle_epoch < 1
            or type(expected_claim_epoch) is not int or expected_claim_epoch < 0):
        raise LifecycleInvariantError('native_operator_reconciliation_identity_required')
    with _locked():
        record = _read_json(_record_path(requested))
        lease = _read_json(LEASE_PATH)
        audit = record.get('native_operator_reconciliation')
        if (isinstance(audit, dict) and audit.get('operator_user_id') == operator
                and audit.get('reason') == explanation
                and audit.get('lifecycle_epoch') == expected_lifecycle_epoch
                and (audit.get('native_release_receipt') or {}).get('claim_epoch') == expected_claim_epoch
                and record.get('arsenal_run_id') == requested
                and record.get('lifecycle_epoch') == expected_lifecycle_epoch
                and lease.get('owner_run_id') == requested
                and lease.get('epoch') == expected_lifecycle_epoch
                and lease.get('released_at') is not None):
            record['lease']['released_at'] = lease['released_at']
            record['updated_at'] = now_iso()
            _write_json(_record_path(requested), record)
            if str(_read_json(ACTIVE_RUN_PATH).get('run_id') or '').strip() == requested:
                ACTIVE_RUN_PATH.unlink(missing_ok=True)
            return record
        if isinstance(audit, dict) and (audit.get('operator_user_id') != operator
                or audit.get('reason') != explanation
                or audit.get('lifecycle_epoch') != expected_lifecycle_epoch
                or (audit.get('native_release_receipt') or {}).get('claim_epoch') != expected_claim_epoch):
            raise LifecycleConflict('native_operator_reconciliation_retry_mismatch')
        record = _owned_record(requested)
        if record.get('session_backend') != 'windows_native_owner' or record.get('state') not in {'TURN_RUNNING', 'BUSINESS_FAILED'}:
            raise LifecycleInvariantError('native_operator_reconciliation_invalid_state')
        if operator != str(record.get('operator_user_id') or '').strip():
            raise LifecycleInvariantError('native_operator_reconciliation_operator_mismatch')
        if record.get('lifecycle_epoch') != expected_lifecycle_epoch:
            raise LifecycleConflict('native_operator_reconciliation_lifecycle_epoch_mismatch')
        task_id = str(record.get('openclaw_run_id') or '').strip()
        if not task_id:
            raise LifecycleInvariantError('native_operator_reconciliation_task_missing')
        identity = record.get('bootstrap_process') if isinstance(record.get('bootstrap_process'), dict) else {}
        if identity and _bootstrap_process_alive(identity):
            raise LifecycleInvariantError('native_operator_reconciliation_bootstrap_alive')
        store = NativeTaskStore.open_readonly(str(native_owner_db_path()))
        try:
            receipt = store.get_operator_release(task_id, expected_claim_epoch)
            current = dict(store._get(task_id))
        finally:
            store.db.close()
        prior = receipt.get('prior_task') if isinstance(receipt, dict) else None
        prior_terminal = None
        if isinstance(prior, dict):
            raw_terminal = prior.get('terminal_receipt_json')
            if isinstance(raw_terminal, str) and raw_terminal.strip():
                try:
                    parsed_terminal = json.loads(raw_terminal)
                except (TypeError, ValueError, json.JSONDecodeError):
                    parsed_terminal = None
                if isinstance(parsed_terminal, dict):
                    prior_terminal = parsed_terminal
        terminal_result = prior_terminal.get('result') if isinstance(prior_terminal, dict) else None
        terminal_evidence = prior_terminal.get('evidence') if isinstance(prior_terminal, dict) else None
        operator_hold = (
            isinstance(terminal_result, dict) and terminal_result.get('action') == 'lifecycle_hold'
            and terminal_result.get('reason') == explanation
            and isinstance(terminal_evidence, dict) and terminal_evidence.get('source') == 'native_operator_hold'
            and terminal_evidence.get('operator') == operator and terminal_evidence.get('reason') == explanation
            and bool(str(terminal_evidence.get('quiescence_evidence') or '').strip())
            and bool(str(terminal_evidence.get('expected_claim_owner') or '').strip())
        )
        bridge_hold = (
            isinstance(terminal_result, dict) and terminal_result.get('ok') is False
            and (
                (terminal_result.get('action'), terminal_result.get('status'))
                == ('abort_scan', 'model_turn_ended_without_terminal')
                or (
                    (terminal_result.get('action'), terminal_result.get('status'))
                    == ('lifecycle_hold', 'native_desktop_action_unresolved')
                    and terminal_result.get('executed') is False
                    and isinstance(terminal_evidence, dict)
                    and bool(terminal_evidence.get('unresolved_tool_invocations'))
                )
                or (
                    (terminal_result.get('action'), terminal_result.get('status'))
                    == ('lifecycle_hold', 'catalog_login_not_verified')
                    and terminal_result.get('executed') is True
                    and terminal_result.get('run_id') == requested
                )
            )
            and isinstance(terminal_evidence, dict)
            and bool(str(terminal_evidence.get('bridge_session_id') or '').strip())
            and isinstance(terminal_evidence.get('unresolved_tool_invocations'), list)
            and isinstance(receipt, dict) and bool(str(receipt.get('quiescence_evidence') or '').strip())
            and isinstance(receipt.get('prior_invocations'), list)
            and set(terminal_evidence['unresolved_tool_invocations']) == {
                item.get('invocation_id') for item in receipt['prior_invocations']
                if isinstance(item, dict) and item.get('state') in {'STARTED', 'UNKNOWN'}
            }
        )
        try:
            quiescence = json.loads(receipt.get('quiescence_evidence') or '{}') if isinstance(receipt, dict) else {}
        except (ValueError, TypeError):
            quiescence = {}
        timeout_recovery = (
            explanation == 'native_idle_timeout' and isinstance(receipt, dict)
            and isinstance(quiescence, dict) and quiescence.get('source') == 'windows_native_timeout_reaper'
            and quiescence.get('quiescent') is True
        )
        if (not isinstance(prior, dict) or receipt.get('task_id') != task_id
                or receipt.get('claim_epoch') != expected_claim_epoch
                or receipt.get('operator') != operator or receipt.get('reason') != explanation
                or prior.get('task_id') != task_id or prior.get('claim_epoch') != expected_claim_epoch
                or prior.get('task_type') != 'arsenal_catalog_update_dispatch'
                or prior.get('business_id') != requested
                or current != prior
                or prior.get('state') != 'HELD_AMBIGUOUS'
                or not isinstance(prior_terminal, dict)
                or prior_terminal.get('task_id') != task_id
                or prior_terminal.get('task_type') != 'arsenal_catalog_update_dispatch'
                or prior_terminal.get('business_id') != requested
                or prior_terminal.get('claim_epoch') != expected_claim_epoch
                or prior_terminal.get('terminal_state') != 'HELD_AMBIGUOUS'
                or not isinstance(terminal_result, dict)
                or terminal_result.get('terminal') is not True
                or not (operator_hold or bridge_hold or timeout_recovery)
                or not isinstance(receipt.get('released_at_ms'), int)
                or not isinstance(receipt.get('prior_invocations'), list)):
            raise LifecycleInvariantError('native_operator_reconciliation_receipt_mismatch')
        record['native_operator_reconciliation'] = {
            'operator_user_id': operator, 'reason': explanation,
            'lifecycle_epoch': expected_lifecycle_epoch,
            'native_release_receipt': receipt, 'reconciled_at': now_iso(),
        }
        record['state'] = 'BUSINESS_FAILED'
        record['failure_reason'] = str(record.get('failure_reason') or 'native_operator_released_ambiguous_task')
        turn = dict(record.get('turn') or {})
        turn['final_delivery_status'] = 'operator_reconciled_ambiguous'
        record['turn'] = turn
        # Persist the full decision before the lease can be released. A retry
        # can complete either side of the subsequent multi-file transition.
        _write_json(_record_path(requested), record)
        _release_verified_lease(record)
        return record


def release_failed_retained_run(
    run_id: str,
    *,
    operator_user_id: str,
    reason: str,
    air_task_status: dict[str, Any],
) -> dict[str, Any]:
    """Release one failed retained task after exact durable terminal proof.

    Retained AIR MCP, DSH, and Windows-native tasks have no Gateway session
    object to delete. Their authoritative cleanup receipt is the durable owner
    task status, fenced to this lifecycle record and a dead bootstrap process.
    This path never marks business success and never accepts a running or
    foreign task.
    """
    requested = str(run_id or '').strip()
    operator = str(operator_user_id or '').strip()
    explanation = str(reason or '').strip()
    status = dict(air_task_status or {})
    if not requested or not operator or not explanation:
        raise LifecycleInvariantError('retained_failure_release_identity_missing')
    with _locked():
        record = _owned_record(requested)
        if record.get('state') != 'BUSINESS_FAILED' or not _retained_session_backend(record):
            raise LifecycleInvariantError('retained_failure_release_requires_failed_retained_run')
        if operator != str(record.get('operator_user_id') or '').strip():
            raise LifecycleInvariantError('retained_failure_release_operator_mismatch')
        artifact_status = _read_json(Path(str(record.get('artifact_root') or '')) / 'runner_status.json')
        if artifact_status.get('terminal') is not True or str(artifact_status.get('run_id') or '').strip() != requested:
            raise LifecycleInvariantError('retained_failure_release_requires_terminal_runner')
        task_id = str(record.get('openclaw_run_id') or '').strip()
        task_state = str(status.get('state') or '').strip()
        status_owner = str(status.get('owner') or '').strip()
        native_backend = str(record.get('session_backend') or '').strip() == 'windows_native_owner'
        if native_backend:
            terminal_state_ok = task_state in {'FAILED', 'SUCCEEDED', 'HELD_AMBIGUOUS'}
            owner_ok = status_owner == 'windows_native_owner'
            lease_released = not str(status.get('claim_owner') or '').strip() and status.get('lease_expires_at_ms') is None
        else:
            terminal_state_ok = task_state in {'failed', 'completed', 'cancelled'}
            owner_ok = status_owner in {'', 'dsh:alyx'}
            lease_released = task_state == 'cancelled' or int(status.get('claim_lease_expires_at_ms') or 0) == 0
        if str(status.get('task_id') or '').strip() != task_id or not terminal_state_ok or not owner_ok or not lease_released:
            raise LifecycleInvariantError('retained_failure_release_air_task_not_terminal')
        native_operator_release = None
        if native_backend and task_state == 'HELD_AMBIGUOUS':
            from alyx_interaction_runtime.native_owner.enqueue import native_owner_db_path
            from alyx_interaction_runtime.native_owner.store import NativeTaskStore
            claim_epoch = int(status.get('claim_epoch') or 0)
            store = NativeTaskStore.open_readonly(str(native_owner_db_path()))
            try:
                native_operator_release = store.get_operator_release(task_id, claim_epoch)
            finally:
                store.db.close()
            if (
                not isinstance(native_operator_release, dict)
                or str(native_operator_release.get('task_id') or '').strip() != task_id
                or int(native_operator_release.get('claim_epoch') or -1) != claim_epoch
            ):
                raise LifecycleInvariantError('retained_failure_release_requires_native_operator_release')
        identity = record.get('bootstrap_process') if isinstance(record.get('bootstrap_process'), dict) else {}
        if identity and _bootstrap_process_alive(identity):
            raise LifecycleInvariantError('retained_failure_release_bootstrap_alive')
        receipt = {
            'source': 'windows_native_task_terminal' if native_backend else 'air_task_terminal',
            'task_id': task_id,
            'task_state': task_state,
            'failure_reason': str(status.get('failure_reason') or status.get('error') or '').strip(),
            'claim_epoch': int(status.get('claim_epoch') or 0),
            'observed_at': now_iso(),
        }
        if native_operator_release is not None:
            receipt['native_operator_release'] = native_operator_release
        record['retained_failure_cleanup'] = {
            'operator_user_id': operator,
            'reason': explanation[:500],
            'air_task_receipt': receipt,
            'verified_at': now_iso(),
        }
        turn = dict(record.get('turn') or {})
        turn['completion_receipt'] = receipt
        turn['final_delivery_status'] = 'failed_terminal_observed'
        turn['active_run_ids'] = []
        turn['no_inflight_tools_observed_at'] = now_iso()
        record['turn'] = turn
        _release_verified_lease(record)
        return record


def _release_verified_lease(record: dict[str, Any]) -> None:
    """Caller holds the lifecycle lock and has verified official cleanup."""
    _assert_owned(record)
    requested = record['arsenal_run_id']
    released_at = now_iso()
    record['lease']['released_at'] = released_at
    record['updated_at'] = released_at
    lease = _read_json(LEASE_PATH)
    lease['released_at'] = released_at
    _write_json(LEASE_PATH, lease)
    if str(_read_json(ACTIVE_RUN_PATH).get('run_id') or '').strip() == requested:
        ACTIVE_RUN_PATH.unlink(missing_ok=True)
    _write_json(_record_path(requested), record)


def _verify_failed_cleanup_receipt(
    record: dict[str, Any], cleanup: dict[str, Any], paths: list[Path],
    *, accept_other_session_drift: bool = False,
) -> dict[str, Any]:
    """Recheck a persisted receipt; this path can never issue another delete."""
    from alyx_interaction_runtime.app.alyx_session_cli import describe_session_identity, list_session_identities

    requested = str(record['arsenal_run_id'])
    response = cleanup.get('response') or {}
    request = cleanup.get('request') or {}
    before_snapshot = cleanup.get('snapshot_before') or {}
    expected_request = {
        'key': _record_session_key(record), 'agentId': AGENT_ID, 'deleteTranscript': True,
        'expectedSessionId': record.get('expected_session_id'),
        'expectedLifecycleRevision': record.get('expected_lifecycle_revision'),
        'expectedSessionUpdatedAt': before_snapshot.get('updatedAt'),
    }
    if (request != expected_request or not isinstance(request.get('expectedSessionUpdatedAt'), int)
            or response.get('ok') is not True or response.get('deleted') is not True
            or response.get('key') != _record_session_key(record)):
        raise LifecycleInvariantError('manual_cleanup_confirmed_receipt_required')
    cleanup['verification_attempts'] = int(cleanup.get('verification_attempts') or 0) + 1
    try:
        target = describe_session_identity(_record_session_key(record), agent_id=AGENT_ID)
        archives = response.get('archived') or []
        archive_readable = bool(archives)
        for archive in archives:
            with Path(str(archive)).open('rb') as handle:
                archive_readable = bool(handle.read(1)) and archive_readable
        after = {str(path): _file_sha256(path) if path.is_file() else None for path in paths}
        other_digest_after = _identity_digest(list_session_identities(limit=5000), _record_session_key(record))
        cleanup['other_session_identity_digest_after'] = other_digest_after
        checks = {
            'official_delete_confirmed': True,
            'target_absent': target.get('exists') is False and target.get('key') == _record_session_key(record) and target.get('agentId') == AGENT_ID,
            'archive_readable': archive_readable,
            'business_files_unchanged': cleanup.get('business_files_before') == after,
            'other_sessions_unchanged': cleanup.get('other_session_identity_digest_before') == other_digest_after,
        }
        cleanup['verification'] = checks
        only_other_session_drift = (
            checks['other_sessions_unchanged'] is False
            and all(value for key, value in checks.items() if key != 'other_sessions_unchanged')
        )
        if accept_other_session_drift and only_other_session_drift:
            approval = cleanup['reconciliation']
            # Explicit operator acceptance for this run, not a passed invariant
            # and not permission carried forward to any later run.
            cleanup['accepted_other_session_drift'] = {
                'run_id': requested,
                'session_id': record['expected_session_id'],
                'operator_user_id': approval['operator_user_id'],
                'reason': approval['reason'],
                'accepted_at': now_iso(),
                'digest_before': cleanup['other_session_identity_digest_before'],
                'digest_after': other_digest_after,
                'unchanged_proven': False,
            }
        elif not all(checks.values()):
            raise LifecycleInvariantError('manual_cleanup_verification_failed')
    except Exception as exc:
        cleanup['outcome'] = 'held_for_manual_reconciliation'
        cleanup['error'] = f'{type(exc).__name__}:{str(exc)[:500]}'
        record['updated_at'] = now_iso()
        _write_json(_record_path(requested), record)
        raise
    cleanup.update(outcome='cleaned', verified_at=now_iso())
    cleanup.pop('error', None)
    _release_verified_lease(record)
    return record


def cleanup_failed_session(
    run_id: str, *, operator_user_id: str, reason: str, retry_after_repair: bool = False,
    verify_existing_receipt: bool = False,
    accept_other_session_drift: bool = False,
) -> dict[str, Any]:
    """Explicit operator cleanup, never called by the coordinator or model.

    Keep BUSINESS_FAILED and all business evidence. A lost delete receipt is
    held for manual reconciliation, never inferred from an absent session.
    """
    from plugins.arsenal import arsenal_catalog, arsenal_catalog_update_recording
    from alyx_interaction_runtime.app.alyx_session_cli import (
        delete_session, describe_session_identity, list_session_identities,
    )

    requested = str(run_id or '').strip()
    if not str(operator_user_id or '').strip() or not str(reason or '').strip():
        raise LifecycleInvariantError('manual_cleanup_operator_and_reason_required')
    if retry_after_repair and verify_existing_receipt:
        raise LifecycleInvariantError('manual_cleanup_conflicting_modes')
    if accept_other_session_drift and not verify_existing_receipt:
        raise LifecycleInvariantError('manual_cleanup_drift_acceptance_requires_existing_receipt')
    # Serialize explicit operator calls with normal lifecycle work. The stopped
    # run remains terminal, so the background coordinator cannot claim it.
    with _locked():
        record = _owned_record(requested)
        if record.get('state') != 'BUSINESS_FAILED':
            raise LifecycleInvariantError('manual_cleanup_requires_business_failed')
        if operator_user_id != record.get('operator_user_id'):
            raise LifecycleInvariantError('manual_cleanup_operator_mismatch')
        root = Path(record['artifact_root'])
        status = _read_json(root / 'runner_status.json')
        if status.get('terminal') is not True or status.get('run_id') != requested:
            raise LifecycleInvariantError('manual_cleanup_requires_terminal_runner')
        paths = [
            arsenal_catalog.SHOP_FRONT_PATH,
            arsenal_catalog_update_recording.RUNS_ROOT / safe_task_id(requested) / 'recorded_products.json',
            root / 'runner_status.json', root / 'final_apply.json', root / 'launch_notice_delivery.json',
        ]
        previous = record.get('manual_cleanup') or {}
        if verify_existing_receipt:
            if previous.get('outcome') not in {'receipt_received', 'held_for_manual_reconciliation'}:
                raise LifecycleInvariantError('manual_cleanup_confirmed_receipt_required')
            previous['reconciliation'] = {
                'operator_user_id': operator_user_id, 'reason': reason.strip(),
                'requested_at': now_iso(), 'previous_error': previous.get('error'),
            }
            return _verify_failed_cleanup_receipt(
                record, previous, paths, accept_other_session_drift=accept_other_session_drift,
            )
        if previous:
            # This opt-in is only for an explicitly rejected official delete,
            # never a lost acknowledgement, interrupted call, or verification
            # failure after a successful delete. Fresh identity/CAS checks below
            # must also prove that the rejected request has not changed target.
            confirmed_rejection = (
                previous.get('outcome') == 'held_for_manual_reconciliation'
                and not previous.get('response')
                and str(previous.get('error') or '').startswith('RuntimeError:gateway_sessions_delete_failed:')
            )
            if not retry_after_repair or not confirmed_rejection:
                raise LifecycleInvariantError('manual_cleanup_already_attempted_requires_reconciliation')
        snapshot = describe_session_identity(_record_session_key(record), agent_id=AGENT_ID)
        if (not snapshot.get('exists') or snapshot.get('key') != _record_session_key(record)
                or snapshot.get('agentId') != AGENT_ID
                or snapshot.get('sessionId') != record.get('expected_session_id')
                or snapshot.get('lifecycleRevision') != record.get('expected_lifecycle_revision')):
            raise LifecycleConflict('manual_cleanup_identity_mismatch')
        blocker = _session_quiescence_blocker(record, snapshot, allow_killed=True, allow_failed=True)
        if blocker == 'writer_mismatch':
            raise LifecycleConflict(f'manual_cleanup_{blocker}')
        if blocker:
            raise LifecycleInvariantError(f'manual_cleanup_{blocker}')
        def fingerprints() -> dict[str, str | None]:
            return {str(path): _file_sha256(path) if path.is_file() else None for path in paths}

        before = fingerprints()
        others = _identity_digest(list_session_identities(limit=5000), _record_session_key(record))
        request = {
            'key': _record_session_key(record), 'agentId': AGENT_ID, 'deleteTranscript': True,
            'expectedSessionId': snapshot['sessionId'],
            'expectedLifecycleRevision': snapshot['lifecycleRevision'],
            'expectedSessionUpdatedAt': snapshot['updatedAt'],
        }
        cas_updated_at_refresh = False
        if previous:
            old_request = previous.get('request') if isinstance(previous.get('request'), dict) else {}
            immutable_request_fields = (
                'key', 'agentId', 'deleteTranscript',
                'expectedSessionId', 'expectedLifecycleRevision',
            )
            old_updated_at = old_request.get('expectedSessionUpdatedAt')
            new_updated_at = request.get('expectedSessionUpdatedAt')
            explicit_cas_change = 'changed before deletion' in str(previous.get('error') or '').casefold()
            same_target = all(old_request.get(key) == request.get(key) for key in immutable_request_fields)
            stable_terminal_writer = (
                str(snapshot.get('lastRunId') or '').strip()
                == str(record.get('openclaw_run_id') or '').strip()
                and str(snapshot.get('status') or '').strip() in {'done', 'failed', 'killed'}
                and snapshot.get('hasActiveRun') is False
                and snapshot.get('activeRunIds') == []
            )
            preservation_unchanged = (
                previous.get('business_files_before') == before
                and previous.get('other_session_identity_digest_before') == others
            )
            cas_updated_at_refresh = bool(
                explicit_cas_change
                and same_target
                and not previous.get('retry_after_repair')
                and isinstance(old_updated_at, int) and not isinstance(old_updated_at, bool)
                and isinstance(new_updated_at, int) and not isinstance(new_updated_at, bool)
                and new_updated_at > old_updated_at
                and stable_terminal_writer
                and preservation_unchanged
            )
            if old_request != request and not cas_updated_at_refresh:
                raise LifecycleConflict('manual_cleanup_retry_identity_changed')
            if not preservation_unchanged:
                raise LifecycleConflict('manual_cleanup_retry_preservation_changed')
        cleanup = {
            'operator_user_id': operator_user_id, 'reason': reason.strip(),
            'requested_at': now_iso(), 'outcome': 'in_flight', 'request': request,
            'snapshot_before': snapshot, 'business_files_before': before,
            'other_session_identity_digest_before': others,
        }
        if previous:
            record.setdefault('manual_cleanup_history', []).append(previous)
            cleanup['retry_after_repair'] = True
            if cas_updated_at_refresh:
                cleanup['cas_updated_at_refresh'] = {
                    'previous': previous['request']['expectedSessionUpdatedAt'],
                    'current': request['expectedSessionUpdatedAt'],
                }
        record['manual_cleanup'] = cleanup
        _write_json(_record_path(requested), record)
        try:
            response = delete_session(
                _record_session_key(record), agent_id=AGENT_ID,
                expected_session_id=request['expectedSessionId'],
                expected_lifecycle_revision=request['expectedLifecycleRevision'],
                expected_session_updated_at=request['expectedSessionUpdatedAt'],
                delete_transcript=True,
            )
            cleanup['response'] = response
            cleanup['outcome'] = 'receipt_received'
            _write_json(_record_path(requested), record)
        except Exception as exc:
            cleanup['outcome'] = 'held_for_manual_reconciliation'
            cleanup['error'] = f'{type(exc).__name__}:{str(exc)[:500]}'
            record['updated_at'] = now_iso()
            _write_json(_record_path(requested), record)
            raise
        return _verify_failed_cleanup_receipt(record, cleanup, paths)


def _stat_identity(path: Path) -> tuple[int, int, int, int]:
    """Return the immutable file identity used to fence one reconciliation."""
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)


def _configured_session_archive_root() -> Path:
    """Return the one configured agent sessions directory for archive proof."""
    try:
        config_path = Path(config_service.OPENCLAW_CONFIG_PATH).resolve(strict=True)
        config = json.loads(config_path.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LifecycleInvariantError('manual_archive_reconciliation_config_unavailable') from exc
    agents = config.get('agents') if isinstance(config, dict) else None
    entries = agents.get('entries') if isinstance(agents, dict) else None
    entry = entries.get(AGENT_ID) if isinstance(entries, dict) else None
    agent_dir_value = entry.get('agentDir') if isinstance(entry, dict) else None
    if not isinstance(agent_dir_value, str) or not agent_dir_value.strip():
        raise LifecycleInvariantError('manual_archive_reconciliation_agent_dir_missing')
    try:
        agent_dir = Path(agent_dir_value).expanduser().resolve(strict=True)
        # OpenClaw's canonical resolveSessionArtifactDirectory(storePath)
        # maps a store under ``.../agent`` to its sibling ``.../sessions``.
        # ``agentDir`` is that ``.../agent`` directory, not the agent root.
        if agent_dir.name != 'agent':
            raise LifecycleConflict('manual_archive_reconciliation_agent_dir_layout_invalid')
        sessions_input = agent_dir.parent / 'sessions'
        if sessions_input.is_symlink():
            raise LifecycleConflict('manual_archive_reconciliation_sessions_root_symlink')
        sessions_root = sessions_input.resolve(strict=True)
        if sessions_root.parent != agent_dir.parent:
            raise LifecycleConflict('manual_archive_reconciliation_sessions_root_escape')
    except OSError as exc:
        raise LifecycleInvariantError('manual_archive_reconciliation_sessions_root_missing') from exc
    except ValueError as exc:
        raise LifecycleConflict('manual_archive_reconciliation_sessions_root_escape') from exc
    if not sessions_root.is_dir():
        raise LifecycleInvariantError('manual_archive_reconciliation_sessions_root_missing')
    return sessions_root


def _verified_manual_session_archive(
    archive_path: str | Path, *, expected_session_id: str,
) -> tuple[Path, tuple[int, int, int, int], str]:
    """Fence a non-empty official deleted-session archive without decoding it."""
    sessions_root = _configured_session_archive_root()
    supplied = Path(archive_path)
    if supplied.is_symlink():
        raise LifecycleConflict('manual_archive_reconciliation_archive_symlink')
    try:
        archive = supplied.resolve(strict=True)
        archive.relative_to(sessions_root)
    except OSError as exc:
        raise LifecycleInvariantError('manual_archive_reconciliation_archive_missing') from exc
    except ValueError as exc:
        raise LifecycleConflict('manual_archive_reconciliation_archive_outside_sessions_root') from exc
    if archive.parent != sessions_root or not archive.is_file():
        raise LifecycleConflict('manual_archive_reconciliation_archive_scope_invalid')
    expected_name = re.compile(
        rf'^{re.escape(expected_session_id)}\.jsonl\.deleted\.'
        r'\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}\.\d{3}Z\.[0-9a-f]{32}\.zst$',
        re.IGNORECASE,
    )
    if not expected_name.fullmatch(archive.name):
        raise LifecycleConflict('manual_archive_reconciliation_archive_name_mismatch')
    before = _stat_identity(archive)
    if before[2] <= 0:
        raise LifecycleInvariantError('manual_archive_reconciliation_archive_empty')
    digest = _file_sha256(archive)
    if _stat_identity(archive) != before:
        raise LifecycleConflict('manual_archive_reconciliation_archive_changed')
    return archive, before, digest


def _manual_business_facts(record: dict[str, Any]) -> dict[str, Any]:
    """Read the durable business gate shared by automatic and manual cleanup."""
    requested = str(record.get('arsenal_run_id') or '').strip()
    business = record.get('business') if isinstance(record.get('business'), dict) else {}
    ledger_path = Path(str(business.get('product_ledger_path') or ''))
    final_apply_path = Path(str(business.get('final_apply_path') or ''))
    notice_path = Path(str(business.get('notice_path') or ''))
    logout_path = Path(str(business.get('logout_evidence_path') or ''))
    ledger_unchanged = ledger_path.is_file() and _file_sha256(ledger_path) == business.get('product_ledger_sha256_after')
    final_apply_unchanged = final_apply_path.is_file() and _file_sha256(final_apply_path) == business.get('final_apply_sha256')
    logout_payload = _read_json(logout_path)
    logout_evidence_valid = (
        business.get('logout_verified') is True
        and logout_payload.get('terminal') is True
        and (not str(logout_payload.get('run_id') or '').strip()
             or str(logout_payload.get('run_id') or '').strip() == requested)
    )
    notice_expected = bool(business.get('notice_persisted'))
    expected_notice_state = str(business.get('notice_state') or 'none')
    current_notice_state = 'none'
    current_notice_sha256 = ''
    notice_resumable = not notice_expected and expected_notice_state == 'none'
    if notice_expected and notice_path.is_file():
        try:
            notice_payload = json.loads(notice_path.read_text(encoding='utf-8'))
        except Exception:
            notice_payload = {}
        if isinstance(notice_payload, dict) and str(notice_payload.get('run_id') or requested).strip() == requested:
            current_notice_state = notice_state_from_payload(notice_payload)
            current_notice_sha256 = _file_sha256(notice_path)
            allowed = {
                'none': {'none'},
                'pending': {'pending', 'paused', 'approved', 'sent', 'cancelled', 'failed'},
                'paused': {'paused', 'approved', 'sent', 'cancelled', 'failed'},
                'approved': {'approved', 'sent', 'failed'},
                'sent': {'sent'},
                'cancelled': {'cancelled'},
                # A definite preview failure can be retried safely by the
                # launch-notice gate.  Once that retry is accepted, the same
                # run legitimately advances through the normal approval
                # states; it must not be held merely because the historical
                # durable snapshot recorded the earlier failure.
                'failed': {'failed', 'pending', 'paused', 'approved', 'sent', 'cancelled'},
            }
            notice_resumable = current_notice_state in allowed.get(expected_notice_state, set())
    return {
        'catalog_applied': business.get('catalog_applied') is True,
        'logout_verified': business.get('logout_verified') is True,
        'logout_evidence_valid': logout_evidence_valid,
        'ledger_unchanged': ledger_unchanged,
        'final_apply_unchanged': final_apply_unchanged,
        'notice_resumable': notice_resumable,
        'notice_state_after': current_notice_state,
        'notice_sha256_after': current_notice_sha256,
    }


def _preservation_file_fingerprint(path: Path) -> dict[str, Any]:
    """Record file presence and content without treating metadata as identity."""
    exists = path.is_file()
    return {
        'path': str(path),
        'exists': exists,
        'sha256': _file_sha256(path) if exists else '',
    }


def _capture_cleanup_preservation_baseline(record: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Capture the one operator-authorized delete window without rewriting history."""
    from plugins.arsenal import arsenal_catalog, arsenal_catalog_update_recording

    business = record.get('business') if isinstance(record.get('business'), dict) else {}
    requested = str(record.get('arsenal_run_id') or '').strip()
    notice_path = Path(str(business.get('notice_path') or ''))
    recorded_products_path = (
        arsenal_catalog_update_recording.RUNS_ROOT / safe_task_id(requested) / 'recorded_products.json')
    notice_payload = _read_json(notice_path) if notice_path.is_file() else {}
    return {
        'captured_at': now_iso(),
        'other_session_identity_digest_before': _identity_digest(rows, _record_session_key(record)),
        'other_session_identity_fingerprints_before': _identity_fingerprints(rows, _record_session_key(record)),
        'files': {
            'catalog': _preservation_file_fingerprint(arsenal_catalog.SHOP_FRONT_PATH),
            'final_apply': _preservation_file_fingerprint(Path(str(business.get('final_apply_path') or ''))),
            'runner_status': _preservation_file_fingerprint(Path(str(business.get('logout_evidence_path') or ''))),
            'recorded_products': _preservation_file_fingerprint(recorded_products_path),
            'notice': _preservation_file_fingerprint(notice_path),
        },
        # Retain, rather than replace, the historical fact that motivated this
        # explicit window. A changed catalog metadata timestamp cannot become
        # evidence that it was unchanged before the operator authorization.
        'historical': {
            'other_session_identity_digest_before': str(
                record.get('verification', {}).get('other_session_identity_digest_before') or ''),
            'business_facts_at_capture': _manual_business_facts(record),
            'notice_state_at_capture': (
                notice_state_from_payload(notice_payload)
                if notice_payload and str(notice_payload.get('run_id') or requested).strip() == requested
                else 'none'
            ),
        },
    }


def _preservation_baseline_unchanged(record: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[bool, bool, dict[str, Any]]:
    """Compare a manual delete window; notice transitions retain their owner rules."""
    baseline = record.get('delete', {}).get('preservation_baseline')
    if not isinstance(baseline, dict):
        return False, False, {}
    expected_files = baseline.get('files') if isinstance(baseline.get('files'), dict) else {}
    current = _capture_cleanup_preservation_baseline(record, rows)
    current_files = current['files']
    required = ('catalog', 'final_apply', 'runner_status', 'recorded_products')
    files_unchanged = all(
        isinstance(expected_files.get(name), dict)
        and expected_files[name] == current_files.get(name)
        for name in required
    )
    captured_other_identities = baseline.get('other_session_identity_fingerprints_before')
    other_before = set(captured_other_identities or [])
    other_after = set(current.get('other_session_identity_fingerprints_before') or [])
    others_unchanged = isinstance(captured_other_identities, list) and other_before.issubset(other_after)
    # Notice may legitimately advance under arsenal_launch_notice_gate; its
    # resumability remains checked by _manual_business_facts against the
    # durable original notice contract, while presence/state stay audited.
    return files_unchanged, others_unchanged, current


def _assert_sealed_archive(archive: Path) -> None:
    """Reject SQLite archives whose sidecar WAL could change read-only results."""
    wal_path = Path(f'{archive}-wal')
    try:
        if wal_path.exists() and wal_path.stat().st_size > 0:
            raise LifecycleConflict('rotation_reconciliation_archive_wal_present')
    except OSError as exc:
        raise LifecycleInvariantError('rotation_reconciliation_archive_wal_unreadable') from exc


def _rotation_config_binding(
    *,
    archived_database_path: str | Path,
    active_database_path: str | Path,
) -> tuple[Path, Path, dict[str, Any]]:
    """Bind reconciliation inputs to the one configured QQMA storage layout.

    The configured active path is an authority assertion only. The active
    session is checked through Gateway's official describe RPC, never by
    opening this database directly.
    """
    config_input = config_service.OPENCLAW_CONFIG_PATH
    try:
        config_path = config_input.resolve(strict=True)
        config_before = _stat_identity(config_path)
        config_bytes = config_path.read_bytes()
        config = json.loads(config_bytes.decode('utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LifecycleInvariantError('rotation_reconciliation_config_unavailable') from exc
    if not isinstance(config, dict):
        raise LifecycleInvariantError('rotation_reconciliation_config_invalid')
    agents = config.get('agents')
    entries = agents.get('entries') if isinstance(agents, dict) else None
    entry = entries.get(AGENT_ID) if isinstance(entries, dict) else None
    agent_dir_value = entry.get('agentDir') if isinstance(entry, dict) else None
    if not isinstance(agent_dir_value, str) or not agent_dir_value.strip():
        raise LifecycleInvariantError('rotation_reconciliation_agent_dir_missing')
    try:
        agent_dir = Path(agent_dir_value).expanduser().resolve(strict=True)
        configured_active = (agent_dir / 'openclaw-agent.sqlite').resolve(strict=True)
    except OSError as exc:
        raise LifecycleInvariantError('rotation_reconciliation_configured_active_missing') from exc
    if not configured_active.is_file():
        raise LifecycleInvariantError('rotation_reconciliation_configured_active_missing')

    try:
        config_root = config_path.parent.resolve(strict=True)
        archive_root = (config_root / 'archives' / AGENT_ID).resolve(strict=True)
    except OSError as exc:
        raise LifecycleInvariantError('rotation_reconciliation_archive_root_missing') from exc
    try:
        archive_root.relative_to(config_root)
    except ValueError as exc:
        raise LifecycleInvariantError('rotation_reconciliation_archive_root_escape') from exc
    if not archive_root.is_dir():
        raise LifecycleInvariantError('rotation_reconciliation_archive_root_missing')

    supplied_archive = Path(archived_database_path)
    supplied_active = Path(active_database_path)
    if supplied_archive.is_symlink():
        raise LifecycleConflict('rotation_reconciliation_archive_symlink')
    try:
        archive = supplied_archive.resolve(strict=True)
        active_assertion = supplied_active.resolve(strict=True)
    except OSError as exc:
        raise LifecycleInvariantError('rotation_reconciliation_database_missing') from exc
    try:
        archive.relative_to(archive_root)
    except ValueError as exc:
        raise LifecycleConflict('rotation_reconciliation_archive_outside_config_root') from exc
    if not archive.is_file() or active_assertion != configured_active:
        raise LifecycleConflict('rotation_reconciliation_active_binding_mismatch')
    if archive == configured_active or _stat_identity(archive)[:2] == _stat_identity(configured_active)[:2]:
        raise LifecycleConflict('rotation_reconciliation_active_archive_same_inode')
    _assert_sealed_archive(archive)
    config_after = _stat_identity(config_path)
    config_sha256 = hashlib.sha256(config_bytes).hexdigest()
    if config_before != config_after:
        raise LifecycleConflict('rotation_reconciliation_config_changed')
    return archive, configured_active, {
        'config_path': str(config_path),
        'config_identity': config_before,
        'config_sha256': config_sha256,
        'configured_active_path': str(configured_active),
        'configured_active_identity': _stat_identity(configured_active),
        'archive_root': str(archive_root),
    }


def _read_archived_rotation_identity(
    archive: Path,
    *,
    expected_session_key: str,
    expected_session_id: str,
    expected_lifecycle_revision: str,
    expected_run_id: str,
) -> dict[str, str]:
    """Read only the canonical archive rows that bind one historical turn."""
    try:
        database = sqlite3.connect(f'{archive.as_uri()}?mode=ro', uri=True)
        try:
            database.execute('PRAGMA query_only = ON')
            node = database.execute(
                'SELECT current_session_id, entry_json FROM session_nodes WHERE session_key = ? LIMIT 1',
                (expected_session_key,),
            ).fetchone()
            window = database.execute(
                'SELECT session_key FROM session_windows WHERE session_id = ? LIMIT 1',
                (expected_session_id,),
            ).fetchone()
            completion = database.execute(
                'SELECT 1 FROM session_input_completions '
                'WHERE session_key = ? AND session_id = ? AND run_id = ? LIMIT 1',
                (expected_session_key, expected_session_id, expected_run_id),
            ).fetchone()
        finally:
            database.close()
    except sqlite3.Error as exc:
        raise LifecycleInvariantError('rotation_reconciliation_archive_schema_invalid') from exc
    if node is None or window is None or completion is None:
        raise LifecycleConflict('rotation_reconciliation_archive_identity_missing')
    try:
        entry = json.loads(str(node[1]))
    except (TypeError, json.JSONDecodeError) as exc:
        raise LifecycleConflict('rotation_reconciliation_archive_entry_invalid') from exc
    if not isinstance(entry, dict):
        raise LifecycleConflict('rotation_reconciliation_archive_entry_invalid')
    archived_session_id = str(node[0] or '').strip()
    entry_session_id = str(entry.get('sessionId') or '').strip()
    entry_revision = str(entry.get('lifecycleRevision') or '').strip()
    if (
        archived_session_id != expected_session_id
        or str(window[0] or '').strip() != expected_session_key
        or entry_session_id != expected_session_id
        or entry_revision != expected_lifecycle_revision
    ):
        raise LifecycleConflict('rotation_reconciliation_archive_identity_mismatch')
    return {
        'session_id': archived_session_id,
        'lifecycle_revision': entry_revision,
        'run_id': expected_run_id,
    }


def reconcile_database_rotation(
    run_id: str,
    *,
    operator_user_id: str,
    reason: str,
    archived_database_path: str | Path,
    active_database_path: str | Path,
    expected_archive_size: int,
    expected_archive_inode: int,
) -> dict[str, Any]:
    """Release a failed run only after canonical archive and Gateway proof.

    Normal cleanup remains the official ``sessions.delete`` lifecycle. This
    explicit reconciliation trusts the configured archive root and official
    Gateway absence, never a caller-selected or locally queried active DB.
    """
    from alyx_interaction_runtime.app.alyx_session_cli import describe_session_identity

    requested = str(run_id or '').strip()
    operator = str(operator_user_id or '').strip()
    explanation = str(reason or '').strip()
    if not requested or not operator or not explanation:
        raise LifecycleInvariantError('rotation_reconciliation_identity_required')
    archive, configured_active, config_binding = _rotation_config_binding(
        archived_database_path=archived_database_path,
        active_database_path=active_database_path,
    )
    archive_before = _stat_identity(archive)
    active_before = _stat_identity(configured_active)
    if archive_before[2] != int(expected_archive_size) or archive_before[1] != int(expected_archive_inode):
        raise LifecycleConflict('rotation_reconciliation_archive_identity_mismatch')

    with _locked():
        record = _owned_record(requested)
        if record.get('state') not in {'BUSINESS_FAILED', 'CLEANUP_FAILED_HELD'}:
            raise LifecycleInvariantError('rotation_reconciliation_requires_failed_terminal')
        record_owner = str(record.get('operator_user_id') or '').strip()
        if not record_owner:
            raise LifecycleInvariantError('rotation_reconciliation_owner_missing')
        if operator != record_owner:
            raise LifecycleInvariantError('rotation_reconciliation_operator_mismatch')
        session_id = str(record.get('expected_session_id') or '').strip()
        revision = str(record.get('expected_lifecycle_revision') or '').strip()
        openclaw_run_id = str(record.get('openclaw_run_id') or '').strip()
        if not session_id or not revision or not openclaw_run_id:
            raise LifecycleInvariantError('rotation_reconciliation_session_identity_missing')
        status_path = Path(str(record.get('artifact_root') or '')) / 'runner_status.json'
        status = _read_json(status_path)
        if status.get('terminal') is not True or str(status.get('run_id') or '').strip() != requested:
            raise LifecycleInvariantError('rotation_reconciliation_terminal_evidence_missing')
        archive_identity = _read_archived_rotation_identity(
            archive,
            expected_session_key=_record_session_key(record),
            expected_session_id=session_id,
            expected_lifecycle_revision=revision,
            expected_run_id=openclaw_run_id,
        )
        target = describe_session_identity(_record_session_key(record), agent_id=AGENT_ID)
        if (
            not isinstance(target, dict)
            or target.get('exists') is not False
            or str(target.get('key') or '').strip() != _record_session_key(record)
            or str(target.get('agentId') or '').strip() != AGENT_ID
        ):
            raise LifecycleConflict('rotation_reconciliation_official_target_not_absent')
        archive_after = _stat_identity(archive)
        active_after = _stat_identity(configured_active)
        try:
            config_path = Path(str(config_binding['config_path']))
            config_after = _stat_identity(config_path)
            config_after_sha256 = hashlib.sha256(config_path.read_bytes()).hexdigest()
        except OSError as exc:
            raise LifecycleConflict('rotation_reconciliation_config_changed') from exc
        _assert_sealed_archive(archive)
        if (
            archive_after != archive_before
            or active_after != active_before
            or config_after != config_binding['config_identity']
            or config_after_sha256 != config_binding['config_sha256']
        ):
            raise LifecycleConflict('rotation_reconciliation_storage_changed')
        reconciled_at = now_iso()
        record['database_rotation_reconciliation'] = {
            'operator_user_id': operator,
            'reason': explanation[:500],
            'archived_database_path': str(archive),
            'archived_database_size': archive_before[2],
            'archived_database_inode': archive_before[1],
            'configured_active_database_path': str(configured_active),
            'configured_active_database_inode': active_before[1],
            'config_path': config_binding['config_path'],
            'config_sha256': config_binding['config_sha256'],
            'expected_session_id': session_id,
            'expected_lifecycle_revision': revision,
            'expected_openclaw_run_id': openclaw_run_id,
            'archive_identity': archive_identity,
            'official_target_absent': True,
            'runner_status_path': str(status_path),
            'runner_status_sha256': _file_sha256(status_path),
            'reconciled_at': reconciled_at,
        }
        record['verification']['target_absent'] = True
        record['verification']['database_rotation_reconciled'] = True
        record['state'] = 'CLEANED_BY_DATABASE_ROTATION'
        record['updated_at'] = reconciled_at
        _release_verified_lease(record)
        return record


def validate_and_clean(
    run_id: str, *, target_snapshot: dict[str, Any], rows: list[dict[str, Any]],
    accept_legacy_other_session_drift: bool = False,
) -> dict[str, Any]:
    requested = str(run_id or '').strip()
    with _locked():
        record = _owned_record(requested)
        if record.get('state') not in {'DELETE_SUCCEEDED', 'VERIFYING', 'CLEANUP_FAILED_HELD'}:
            raise LifecycleInvariantError(f'verification_wrong_state:{record.get("state")}')
        if record.get('state') == 'CLEANUP_FAILED_HELD' and not accept_legacy_other_session_drift:
            raise LifecycleInvariantError('verification_hold_requires_explicit_revalidation')
        record['state'] = 'VERIFYING'
        target_absent = not bool(target_snapshot.get('exists'))
        other_after = _identity_digest(rows, _record_session_key(record))
        other_before = str(record.get('verification', {}).get('other_session_identity_digest_before') or '')
        historical_other_before = other_before
        verification = record.get('verification', {}) if isinstance(record.get('verification'), dict) else {}
        captured_identity_fingerprints = verification.get('other_session_identity_fingerprints_before')
        fingerprint_capture_available = isinstance(captured_identity_fingerprints, list)
        identity_fingerprints_before = set(captured_identity_fingerprints or [])
        identity_fingerprints_after = set(_identity_fingerprints(rows, _record_session_key(record)))
        legacy_identity_capture = not fingerprint_capture_available
        other_sessions_preserved = (
            identity_fingerprints_before.issubset(identity_fingerprints_after)
            if fingerprint_capture_available
            else bool(other_before) and other_before == other_after
        )
        if accept_legacy_other_session_drift and legacy_identity_capture:
            other_sessions_preserved = True
        business_facts = _manual_business_facts(record)
        preservation_files_unchanged, preservation_others_unchanged, preservation_current = (
            _preservation_baseline_unchanged(record, rows))
        preservation_baseline = record.get('delete', {}).get('preservation_baseline')
        uses_preservation_window = isinstance(preservation_baseline, dict)
        if uses_preservation_window:
            other_before = str(preservation_baseline.get('other_session_identity_digest_before') or '')
        ledger_unchanged = business_facts['ledger_unchanged']
        final_apply_unchanged = business_facts['final_apply_unchanged']
        logout_evidence_valid = business_facts['logout_evidence_valid']
        notice_resumable = business_facts['notice_resumable']
        current_notice_state = business_facts['notice_state_after']
        current_notice_sha256 = business_facts['notice_sha256_after']
        archive_paths = [
            Path(str(item))
            for item in record.get('verification', {}).get('official_archive_paths') or []
            if str(item).strip()
        ]
        archive_paths_readable = bool(archive_paths)
        for archive_path in archive_paths:
            try:
                with archive_path.open('rb') as handle:
                    archive_paths_readable = archive_paths_readable and bool(handle.read(1))
            except OSError:
                archive_paths_readable = False
        archive_receipt = (
            bool(record.get('verification', {}).get('archive_receipt_recorded'))
            and archive_paths_readable
        )
        failure_cleanup = record.get('failure_cleanup') if isinstance(record.get('failure_cleanup'), dict) else {}
        failure_evidence = failure_cleanup.get('evidence_files') if isinstance(failure_cleanup.get('evidence_files'), dict) else {}
        failure_evidence_unchanged = bool(failure_evidence) and all(
            Path(path).is_file() and _file_sha256(Path(path)) == expected_hash
            for path, expected_hash in failure_evidence.items()
        )
        if uses_preservation_window and failure_cleanup:
            passed = all((
                target_absent,
                preservation_others_unchanged,
                preservation_files_unchanged,
                failure_evidence_unchanged,
                archive_receipt,
            ))
        elif uses_preservation_window:
            # The original business hashes/digests remain immutable audit facts.
            # This explicit operator retry instead verifies preservation solely
            # across the new delete window, so a legitimate expiry sweep during
            # hours of manual hold is not attributed to sessions.delete.
            passed = all((
                target_absent,
                preservation_others_unchanged,
                preservation_files_unchanged,
                business_facts['catalog_applied'],
                final_apply_unchanged,
                logout_evidence_valid,
                notice_resumable,
                archive_receipt,
            ))
        elif failure_cleanup:
            passed = all((
                target_absent,
                other_sessions_preserved,
                failure_evidence_unchanged,
                archive_receipt,
            ))
        else:
            passed = all((
                target_absent,
                other_sessions_preserved,
                ledger_unchanged,
                final_apply_unchanged,
                notice_resumable,
                archive_receipt,
            ))
        record['verification'].update({
            'target_absent': target_absent,
            'other_session_identity_digest_after': other_after,
            'other_session_identity_fingerprints_after': sorted(identity_fingerprints_after),
            'other_sessions_preserved_after_delete': other_sessions_preserved,
            'legacy_other_session_drift_accepted': bool(
                accept_legacy_other_session_drift
                and legacy_identity_capture
                and historical_other_before != other_after),
            'product_ledger_unchanged_after_delete': ledger_unchanged,
            'final_apply_unchanged_after_delete': final_apply_unchanged,
            'logout_evidence_valid_after_delete': logout_evidence_valid,
            'notice_resumable': notice_resumable,
            'notice_state_after_delete': current_notice_state,
            'notice_sha256_after_delete': current_notice_sha256,
            'archive_paths_readable': archive_paths_readable,
            'failure_evidence_unchanged': failure_evidence_unchanged if failure_cleanup else None,
            'preservation_baseline_used': uses_preservation_window,
            'preservation_files_unchanged_after_delete': preservation_files_unchanged if uses_preservation_window else None,
            'preservation_other_sessions_unchanged_after_delete': preservation_others_unchanged if uses_preservation_window else None,
            'preservation_window_current': preservation_current if uses_preservation_window else None,
            'passed': passed,
            'verified_at': now_iso(),
        })
        if not passed:
            record['state'] = 'CLEANUP_FAILED_HELD'
            record['failure_reason'] = 'final_validation_failed'
            record['updated_at'] = now_iso()
            _write_json(_record_path(requested), record)
            return record
        record['state'] = 'CLEANED'
        _release_verified_lease(record)
        return record


def revalidate_successful_cleanup_hold(
    run_id: str, *, operator_user_id: str, reason: str,
) -> dict[str, Any]:
    """Reverify one held successful receipt without issuing another delete."""
    from alyx_interaction_runtime.app.alyx_session_cli import (
        describe_session_identity, list_session_identities,
    )

    requested = str(run_id or '').strip()
    operator = str(operator_user_id or '').strip()
    explanation = str(reason or '').strip()
    if not all((requested, operator, explanation)):
        raise LifecycleInvariantError('cleanup_revalidation_operator_and_reason_required')
    with _run_execution_lock(requested) as acquired:
        if not acquired:
            raise LifecycleConflict('cleanup_revalidation_run_busy')
        with _locked():
            record = _owned_record(requested)
            response = record.get('delete', {}).get('response') or {}
            if record.get('state') != 'CLEANUP_FAILED_HELD':
                raise LifecycleInvariantError('cleanup_revalidation_requires_cleanup_hold')
            if operator != str(record.get('operator_user_id') or '').strip():
                raise LifecycleInvariantError('cleanup_revalidation_operator_mismatch')
            if (
                record.get('failure_reason') != 'final_validation_failed'
                or record.get('delete', {}).get('outcome') != 'succeeded'
                or response.get('ok') is not True
                or response.get('deleted') is not True
                or response.get('key') != _record_session_key(record)
            ):
                raise LifecycleInvariantError('cleanup_revalidation_success_receipt_required')
            record['cleanup_revalidation'] = {
                'operator_user_id': operator,
                'reason': explanation[:500],
                'requested_at': now_iso(),
                'delete_reissued': False,
            }
            _write_json(_record_path(requested), record)
        target_before = describe_session_identity(_record_session_key(record), agent_id=AGENT_ID)
        rows_before = list_session_identities(limit=5000)
        if not _official_target_absent(target_before, _record_session_key(record)):
            raise LifecycleConflict('cleanup_revalidation_target_not_absent')
        with _locked():
            record = _owned_record(requested)
            preservation_baseline = _capture_cleanup_preservation_baseline(record, rows_before)
            record['delete']['preservation_baseline'] = preservation_baseline
            record['cleanup_revalidation']['preservation_baseline_captured_at'] = (
                preservation_baseline['captured_at'])
            _write_json(_record_path(requested), record)
        target = describe_session_identity(_record_session_key(record), agent_id=AGENT_ID)
        rows = list_session_identities(limit=5000)
        result = validate_and_clean(
            requested,
            target_snapshot=target,
            rows=rows,
            accept_legacy_other_session_drift=True,
        )
        with _locked():
            result = _read_json(_record_path(requested))
            if str(result.get('arsenal_run_id') or '').strip() != requested:
                raise LifecycleInvariantError('cleanup_revalidation_record_changed')
            result['cleanup_revalidation']['completed_at'] = now_iso()
            result['cleanup_revalidation']['result_state'] = str(result.get('state') or '')
            _write_json(_record_path(requested), result)
        return result


def _manual_official_log_evidence(
    evidence: dict[str, Any], *, expected_session_id: str, expected_lifecycle_revision: str,
) -> dict[str, str]:
    """Validate caller-supplied human evidence without treating it as a receipt."""
    if not isinstance(evidence, dict):
        raise LifecycleInvariantError('manual_archive_reconciliation_log_evidence_required')
    source = str(evidence.get('source') or '').strip()
    session_id = str(evidence.get('session_id') or '').strip()
    revision = str(evidence.get('lifecycle_revision') or '').strip()
    occurred_at = str(evidence.get('occurred_at') or '').strip()
    reference = str(evidence.get('reference') or '').strip()
    if (
        source != 'gateway_success_log'
        or session_id != expected_session_id
        or revision != expected_lifecycle_revision
        or not occurred_at
        or not reference
    ):
        raise LifecycleInvariantError('manual_archive_reconciliation_log_evidence_invalid')
    return {
        'source': source,
        'session_id': session_id,
        'lifecycle_revision': revision,
        'occurred_at': occurred_at[:128],
        'reference': reference[:1000],
    }


def _official_target_absent(snapshot: dict[str, Any], expected_session_key: str) -> bool:
    return (
        isinstance(snapshot, dict)
        and snapshot.get('exists') is False
        and str(snapshot.get('key') or '').strip() == expected_session_key
        and str(snapshot.get('agentId') or '').strip() == AGENT_ID
    )


def reconcile_authorized_manual_archive_release(
    run_id: str,
    *,
    operator_user_id: str,
    reason: str,
    approval_reference: str,
    expected_session_id: str,
    expected_lifecycle_revision: str,
    archive_path: str | Path,
    official_success_log_evidence: dict[str, Any],
    archive_header_evidence: dict[str, Any] | None = None,
    accept_historical_other_session_drift: bool = False,
) -> dict[str, Any]:
    """One explicit, non-destructive reconciliation for a lost Delete receipt.

    This is intentionally not called by the coordinator.  It may release one
    held run after an operator binds a stable official archive and two official
    absence/list observations.  It neither invokes ``sessions.delete`` nor
    manufactures the lost structured delete response.
    """
    from alyx_interaction_runtime.app.alyx_session_cli import (
        describe_session_identity, list_session_identities,
    )

    requested = str(run_id or '').strip()
    operator = str(operator_user_id or '').strip()
    explanation = str(reason or '').strip()
    approval = str(approval_reference or '').strip()
    session_id = str(expected_session_id or '').strip()
    revision = str(expected_lifecycle_revision or '').strip()
    if not all((requested, operator, explanation, approval, session_id, revision)):
        raise LifecycleInvariantError('manual_archive_reconciliation_identity_required')
    if len(explanation) > 500 or len(approval) > 500:
        raise LifecycleInvariantError('manual_archive_reconciliation_evidence_too_large')
    log_evidence = _manual_official_log_evidence(
        official_success_log_evidence,
        expected_session_id=session_id,
        expected_lifecycle_revision=revision,
    )
    header_evidence: dict[str, str] | None = None
    if archive_header_evidence is not None:
        if not isinstance(archive_header_evidence, dict):
            raise LifecycleInvariantError('manual_archive_reconciliation_header_evidence_invalid')
        header_type = str(archive_header_evidence.get('type') or '').strip()
        header_session_id = str(archive_header_evidence.get('id') or '').strip()
        header_version = str(archive_header_evidence.get('version') or '').strip()
        header_timestamp = str(archive_header_evidence.get('timestamp') or '').strip()
        if header_type != 'session' or header_session_id != session_id or not header_version or not header_timestamp:
            raise LifecycleInvariantError('manual_archive_reconciliation_header_evidence_invalid')
        header_evidence = {
            'type': header_type,
            'id': header_session_id,
            'version': header_version[:32],
            'timestamp': header_timestamp[:128],
        }

    # The per-run lock serializes this one-time operator action with a live
    # coordinator without holding the global JSON lock over Gateway reads.
    with _run_execution_lock(requested) as acquired:
        if not acquired:
            raise LifecycleConflict('manual_archive_reconciliation_run_busy')
        archive, archive_stat, archive_sha256 = _verified_manual_session_archive(
            archive_path, expected_session_id=session_id,
        )
        with _locked():
            existing = _read_json(_record_path(requested))
            if not existing or str(existing.get('arsenal_run_id') or '').strip() != requested:
                raise LifecycleInvariantError('arsenal_lifecycle_record_missing')
            if existing.get('state') == 'CLEANED_BY_MANUAL_RECONCILIATION':
                audit = existing.get('manual_archive_reconciliation')
                if not isinstance(audit, dict) or not (
                    audit.get('operator_user_id') == operator
                    and audit.get('reason') == explanation
                    and audit.get('approval_reference') == approval
                    and audit.get('expected_session_id') == session_id
                    and audit.get('expected_lifecycle_revision') == revision
                    and audit.get('archive_sha256') == archive_sha256
                    and audit.get('archive_path') == str(archive)
                ):
                    raise LifecycleConflict('manual_archive_reconciliation_idempotency_mismatch')
                return existing
            record = _owned_record(requested)
            if record.get('state') != 'IDENTITY_MISMATCH_HELD':
                raise LifecycleInvariantError('manual_archive_reconciliation_requires_identity_mismatch_hold')
            if str(record.get('operator_user_id') or '').strip() != operator:
                raise LifecycleInvariantError('manual_archive_reconciliation_operator_mismatch')
            if (
                str(record.get('expected_session_id') or '').strip() != session_id
                or str(record.get('expected_lifecycle_revision') or '').strip() != revision
            ):
                raise LifecycleConflict('manual_archive_reconciliation_identity_mismatch')
            original_other_digest = str(record.get('verification', {}).get('other_session_identity_digest_before') or '')
            if not original_other_digest:
                raise LifecycleInvariantError('manual_archive_reconciliation_original_other_digest_missing')

        target_before = describe_session_identity(_record_session_key(record), agent_id=AGENT_ID)
        rows_before = list_session_identities(limit=5000)
        target_after = describe_session_identity(_record_session_key(record), agent_id=AGENT_ID)
        rows_after = list_session_identities(limit=5000)
        current_other_before = _identity_digest(rows_before, _record_session_key(record))
        current_other_after = _identity_digest(rows_after, _record_session_key(record))
        historical_other_unchanged = original_other_digest == current_other_before
        current_other_unchanged = current_other_before == current_other_after
        if not _official_target_absent(target_before, _record_session_key(record)) or not _official_target_absent(target_after, _record_session_key(record)):
            raise LifecycleConflict('manual_archive_reconciliation_official_target_not_absent')
        if not current_other_unchanged:
            raise LifecycleConflict('manual_archive_reconciliation_current_other_sessions_changed')
        if not historical_other_unchanged and not accept_historical_other_session_drift:
            raise LifecycleConflict('manual_archive_reconciliation_historical_other_session_drift')

        # Rehash immediately before the durable release; caller-selected paths
        # cannot race a changed archive into the audit record.
        verified_archive, verified_stat, verified_sha256 = _verified_manual_session_archive(
            archive, expected_session_id=session_id,
        )
        if verified_archive != archive or verified_stat != archive_stat or verified_sha256 != archive_sha256:
            raise LifecycleConflict('manual_archive_reconciliation_archive_changed')
        with _locked():
            record = _owned_record(requested)
            if record.get('state') != 'IDENTITY_MISMATCH_HELD':
                raise LifecycleConflict('manual_archive_reconciliation_state_changed')
            facts = _manual_business_facts(record)
            if not all((
                facts['catalog_applied'], facts['logout_verified'], facts['ledger_unchanged'],
                facts['final_apply_unchanged'], facts['notice_resumable'],
            )):
                raise LifecycleInvariantError('manual_archive_reconciliation_business_evidence_changed')
            reconciled_at = now_iso()
            record['manual_archive_reconciliation'] = {
                'operator_user_id': operator,
                'reason': explanation,
                'approval_reference': approval,
                'expected_session_id': session_id,
                'expected_lifecycle_revision': revision,
                'official_success_log_evidence': log_evidence,
                'archive_header_evidence': header_evidence,
                'archive_path': str(archive),
                'archive_sha256': archive_sha256,
                'archive_stat': {
                    'device': archive_stat[0], 'inode': archive_stat[1],
                    'size_bytes': archive_stat[2], 'mtime_ns': archive_stat[3],
                },
                'official_target_absent_before': True,
                'official_target_absent_after': True,
                'original_other_session_identity_digest': original_other_digest,
                'current_other_session_identity_digest_before': current_other_before,
                'current_other_session_identity_digest_after': current_other_after,
                'original_other_sessions_unchanged': historical_other_unchanged,
                'current_other_sessions_unchanged': current_other_unchanged,
                'historical_other_session_drift_accepted': bool(
                    accept_historical_other_session_drift and not historical_other_unchanged
                ),
                'business_facts': facts,
                'reconciled_at': reconciled_at,
            }
            record['verification'].update({
                'target_absent': True,
                'other_session_identity_digest_after': current_other_after,
                'product_ledger_unchanged_after_delete': facts['ledger_unchanged'],
                'final_apply_unchanged_after_delete': facts['final_apply_unchanged'],
                'notice_resumable': facts['notice_resumable'],
                'notice_state_after_delete': facts['notice_state_after'],
                'notice_sha256_after_delete': facts['notice_sha256_after'],
                'manual_archive_reconciled': True,
            })
            record['state'] = 'CLEANED_BY_MANUAL_RECONCILIATION'
            record['updated_at'] = reconciled_at
            _release_verified_lease(record)
            return record


def _process_run_once_owned(run_id: str) -> dict[str, Any]:
    from alyx_interaction_runtime.app.alyx_session_cli import (
        delete_session,
        describe_session_identity,
        list_session_identities,
    )

    requested = str(run_id or '').strip()
    record = load_record(requested)
    if _retained_session_backend(record):
        return record
    state = str(record.get('state') or '')
    snapshot: dict[str, Any] | None = None
    if state == 'IDENTITY_MISMATCH_HELD':
        delete = record.get('delete') if isinstance(record.get('delete'), dict) else {}
        if (not _is_official_cas_changed_error(RuntimeError(str(delete.get('last_error') or '')))
                or int(delete.get('fence_refresh_attempts') or 0) >= 1
                or delete.get('cas_recheck_completed_at')):
            return record
        preservation_baseline = (
            delete.get('preservation_baseline')
            if isinstance(delete.get('preservation_baseline'), dict)
            else _capture_cleanup_preservation_baseline(
                record, list_session_identities(limit=5000)))
        snapshot = describe_session_identity(_record_session_key(record), agent_id=AGENT_ID)
        refreshed = _refresh_delete_request_after_cas_rejection(
            requested, snapshot, preservation_baseline=preservation_baseline)
        if refreshed is None:
            with _locked():
                current = _owned_record(requested)
                current_delete = current.get('delete') if isinstance(current.get('delete'), dict) else {}
                if (current.get('state') == 'IDENTITY_MISMATCH_HELD'
                        and not current_delete.get('cas_recheck_completed_at')):
                    current_delete['cas_recheck_completed_at'] = now_iso()
                    current_delete['cas_recheck_result'] = 'identity_or_terminal_fence_mismatch'
                    current['updated_at'] = now_iso()
                    _write_json(_record_path(requested), current)
                return current
        record = refreshed
        state = 'DELETE_READY'
        snapshot = None
    if state == 'CLEANUP_FAILED_HELD':
        delete = record.get('delete') if isinstance(record.get('delete'), dict) else {}
        classified_state, _ = _classify_delete_error(str(delete.get('last_error') or ''))
        if (classified_state != 'DELETE_RETRYABLE'
                or not isinstance(delete.get('request'), dict)
                or int(delete.get('attempt') or 0) < 1):
            return record
        with _locked():
            current = _owned_record(requested)
            current_delete = current.get('delete') if isinstance(current.get('delete'), dict) else {}
            current_classified_state, _ = _classify_delete_error(str(current_delete.get('last_error') or ''))
            if (current.get('state') != 'CLEANUP_FAILED_HELD'
                    or current_classified_state != 'DELETE_RETRYABLE'
                    or not isinstance(current_delete.get('request'), dict)
                    or int(current_delete.get('attempt') or 0) < 1):
                return current
            current_delete.setdefault('recovery_history', []).append({
                'recovered_at': now_iso(),
                'from_state': 'CLEANUP_FAILED_HELD',
                'reason': 'legacy_transient_gateway_delete_failure',
                'error': str(current_delete.get('last_error') or ''),
            })
            current_delete['outcome'] = 'retryable'
            current_delete['next_retry_at'] = time.time()
            current['state'] = 'DELETE_RETRYABLE'
            current['updated_at'] = now_iso()
            _write_json(_record_path(requested), current)
        record = load_record(requested)
        state = 'DELETE_RETRYABLE'
    if state == 'TURN_RUNNING':
        snapshot = describe_session_identity(_record_session_key(record), agent_id=AGENT_ID)
        record = reconcile_gateway_nonterminal_turn_end(requested, snapshot)
        state = str(record.get('state') or '')
        if state == 'TURN_RUNNING':
            return record
    if state in {'TURN_EXIT_WAIT', 'BUSINESS_FAILED'}:
        business = record.get('business') if isinstance(record.get('business'), dict) else {}
        turn = record.get('turn') if isinstance(record.get('turn'), dict) else {}
        if state == 'BUSINESS_FAILED':
            lease = record.get('lease') if isinstance(record.get('lease'), dict) else {}
            status = _read_json(Path(str(record.get('artifact_root') or '')) / 'runner_status.json')
            if (lease.get('released_at') or not record.get('openclaw_run_id')
                    or status.get('terminal') is not True
                    or str(status.get('run_id') or '').strip() != requested):
                return record
        elif not all((business.get('catalog_applied'), business.get('logout_verified'))):
            return record
        if snapshot is None:
            snapshot = describe_session_identity(_record_session_key(record), agent_id=AGENT_ID)
        if not _has_completion_receipt(record):
            record = reconcile_gateway_terminal_receipt(requested, snapshot)
        if not _has_completion_receipt(record):
            return record
        if _session_quiescence_blocker(record, snapshot, allow_failed=state == 'BUSINESS_FAILED'):
            return record
        capture_predelete_digest(requested, list_session_identities(limit=5000))
        build_delete_request(requested, snapshot)
        record = load_record(requested)
        state = str(record.get('state') or '')
    if state == 'DELETE_UNKNOWN':
        retry_at = record.get('delete', {}).get('next_retry_at')
        if retry_at is None or float(retry_at) > time.time() or int(record.get('delete', {}).get('attempt') or 0) >= 3:
            return record
        with _locked():
            current = _owned_record(requested)
            if current.get('state') != 'DELETE_UNKNOWN' or not isinstance(current.get('delete', {}).get('request'), dict):
                return current
            current['state'] = 'DELETE_RETRYABLE'
            current['delete']['outcome'] = 'retryable'
            current['delete']['next_retry_at'] = None
            current['updated_at'] = now_iso()
            _write_json(_record_path(requested), current)
        record = load_record(requested)
        state = 'DELETE_RETRYABLE'
    if state == 'DELETE_RETRYABLE':
        retry_at = float(record.get('delete', {}).get('next_retry_at') or 0)
        if retry_at > time.time():
            return record
        if not isinstance(record.get('delete', {}).get('preservation_baseline'), dict):
            preservation_baseline = _capture_cleanup_preservation_baseline(
                record, list_session_identities(limit=5000))
            with _locked():
                current = _owned_record(requested)
                if (current.get('state') != 'DELETE_RETRYABLE'
                        or not isinstance(current.get('delete', {}).get('request'), dict)):
                    return current
                if not isinstance(current['delete'].get('preservation_baseline'), dict):
                    current['delete']['preservation_baseline'] = preservation_baseline
                    current['updated_at'] = now_iso()
                    _write_json(_record_path(requested), current)
            record = load_record(requested)
    if state in {'DELETE_READY', 'DELETE_RETRYABLE'}:
        request = begin_delete(requested)
        try:
            response = delete_session(
                request['key'],
                agent_id=request['agentId'],
                expected_session_id=request['expectedSessionId'],
                expected_lifecycle_revision=request['expectedLifecycleRevision'],
                expected_session_updated_at=request['expectedSessionUpdatedAt'],
                delete_transcript=bool(request.get('deleteTranscript', True)),
            )
        except Exception as exc:
            failed = record_delete_error(requested, exc)
            if not _is_official_cas_changed_error(exc):
                return failed
            try:
                read_back = describe_session_identity(_record_session_key(record), agent_id=AGENT_ID)
            except Exception:
                # The explicit rejection is audited and remains held. A failed
                # read-back is never grounds to rebuild its CAS fence.
                return failed
            if _refresh_delete_request_after_cas_rejection(requested, read_back):
                # Re-enter the sole DELETE_READY path. The persisted refresh
                # counter permits one total CAS-only retry (two RPCs maximum).
                return _process_run_once_owned(requested)
            return failed
        record_delete_success(requested, response)
        state = 'DELETE_SUCCEEDED'
    if state in {'DELETE_SUCCEEDED', 'VERIFYING'}:
        target = describe_session_identity(_record_session_key(record), agent_id=AGENT_ID)
        rows = list_session_identities(limit=5000)
        return validate_and_clean(requested, target_snapshot=target, rows=rows)
    return load_record(requested)


def process_run_once(run_id: str) -> dict[str, Any]:
    """Advance one run only while its cross-process execution lease is held."""
    requested = str(run_id or '').strip()
    if not requested:
        return load_record(requested)
    with _run_execution_lock(requested) as acquired:
        if not acquired:
            # Another coordinator owns the in-flight request/response channel.
            # Do not reinterpret that durable state as a process restart.
            return load_record(requested)
        return _process_run_once_owned(requested)


def _mark_orphaned_delete_in_flight(run_id: str) -> dict[str, Any] | None:
    """Mark an in-flight delete unknown only after claiming its run lease."""
    requested = str(run_id or '').strip()
    if not requested:
        return None
    with _run_execution_lock(requested) as acquired:
        if not acquired:
            return None
        with _locked():
            current = _owned_record(requested)
            if current.get('state') != 'DELETE_IN_FLIGHT':
                return current
            current['state'] = 'DELETE_UNKNOWN'
            current['delete']['outcome'] = 'unknown'
            current['delete']['last_error_class'] = 'CoordinatorRestart'
            # No coordinator owns the lost response channel, and no official
            # receipt is available. Keep the immutable request for evidence,
            # but never blind-retry it merely because the old process died.
            current['delete']['next_retry_at'] = None
            current['updated_at'] = now_iso()
            _write_json(_record_path(requested), current)
            return current


def process_all_once() -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for path in sorted((LIFECYCLE_ROOT / 'runs').glob('*.json')):
        record = _read_json(path)
        state = str(record.get('state') or '')
        if _retained_session_backend(record):
            continue
        if state == 'LEASED':
            before_updated_at = str(record.get('updated_at') or '')
            try:
                reconciled = reconcile_unbound_bootstrap_once(str(record.get('arsenal_run_id') or ''))
            except Exception:
                continue
            if (
                str(reconciled.get('state') or '') != 'LEASED'
                or str(reconciled.get('updated_at') or '') != before_updated_at
            ):
                results.append(reconciled)
            continue
        if state == 'DELETE_IN_FLIGHT':
            # A process restart lost the only response channel. Without an
            # official receipt lookup this remains unknown and never blind-retries.
            # A nonblocking per-run lease distinguishes a truly abandoned
            # request from another live coordinator waiting on Gateway RPC.
            orphaned = _mark_orphaned_delete_in_flight(str(record.get('arsenal_run_id') or ''))
            if orphaned is not None:
                results.append(orphaned)
            continue
        if state not in {'TURN_RUNNING', 'TURN_EXIT_WAIT', 'BUSINESS_FAILED', 'DELETE_READY', 'DELETE_RETRYABLE', 'DELETE_UNKNOWN', 'DELETE_SUCCEEDED', 'VERIFYING', 'IDENTITY_MISMATCH_HELD', 'CLEANUP_FAILED_HELD'}:
            continue
        if state == 'TURN_RUNNING':
            now = time.monotonic()
            last_probe = float(GATEWAY_FAILURE_PROBE_LAST_AT.get(str(record.get('arsenal_run_id') or ''), 0.0))
            if last_probe and now - last_probe < GATEWAY_FAILURE_PROBE_INTERVAL_SECONDS:
                continue
            GATEWAY_FAILURE_PROBE_LAST_AT[str(record.get('arsenal_run_id') or '')] = now
        try:
            requested = str(record.get('arsenal_run_id') or '')
            result = process_run_once(requested)
            if (state == 'BUSINESS_FAILED'
                    and not _has_completion_receipt(result)
                    and result == record):
                # The read-only Gateway probe found no terminal receipt yet.
                # Keep the durable failure unchanged and avoid presenting an
                # unchanged poll as lifecycle progress.
                continue
            results.append(result)
            if str(result.get('state') or '') != 'TURN_RUNNING':
                GATEWAY_FAILURE_PROBE_LAST_AT.pop(requested, None)
        except Exception as exc:
            if state == 'BUSINESS_FAILED' and not _has_completion_receipt(record):
                # This path is only an identity-fenced read-side probe for an
                # exact Gateway terminal.  If it cannot prove that terminal,
                # preserve the original durable business failure unchanged;
                # do not replace its evidence with a coordinator hold.
                continue
            if isinstance(exc, (LifecycleConflict, LifecycleInvariantError)):
                try:
                    results.append(hold_run(str(record.get('arsenal_run_id') or ''), reason=f'coordinator:{exc.__class__.__name__}:{str(exc)[:180]}'))
                except Exception:
                    pass
            else:
                # Read-side Gateway outages are retried from the unchanged
                # durable state; they do not mutate or release the lease.
                results.append(load_record(str(record.get('arsenal_run_id') or '')))
    return results


def restore_lifecycle_watches() -> int:
    from alyx_interaction_runtime.app.qqma_session_routes import activate_route_polling

    restored = 0
    for path in sorted((LIFECYCLE_ROOT / 'runs').glob('*.json')):
        record = _read_json(path)
        if _retained_session_backend(record):
            continue
        if record.get('state') not in {'TURN_RUNNING', 'BUSINESS_DURABLE', 'TURN_EXIT_WAIT'}:
            continue
        turn = record.get('turn') if isinstance(record.get('turn'), dict) else {}
        if _has_completion_receipt(record):
            continue
        run_id = str(record.get('openclaw_run_id') or '').strip()
        user_id = str(record.get('operator_user_id') or '').strip()
        if not run_id or not user_id:
            continue
        activate_route_polling(
            scene='private',
            group_id=None,
            user_id=user_id,
            session_id=_record_session_key(record),
            lane='arsenal_catalog_update',
            run_id=run_id,
            timeout_ms=24 * 60 * 60 * 1000,
            final_delivery_required=True,
        )
        restored += 1
    return restored


def notify_coordinator() -> None:
    COORDINATOR_WAKE.set()


def _coordinator_loop(interval_seconds: float) -> None:
    global COORDINATOR_LAST_RUN_AT, COORDINATOR_LAST_ERROR
    while not COORDINATOR_STOP.is_set():
        COORDINATOR_WAKE.clear()
        try:
            process_all_once()
            COORDINATOR_LAST_ERROR = None
        except Exception as exc:
            COORDINATOR_LAST_ERROR = f'{exc.__class__.__name__}:{str(exc)[:240]}'
        COORDINATOR_LAST_RUN_AT = now_iso()
        COORDINATOR_WAKE.wait(max(0.2, float(interval_seconds)))


def start_coordinator(*, interval_seconds: float = COORDINATOR_INTERVAL_SECONDS) -> None:
    global COORDINATOR_THREAD
    if COORDINATOR_THREAD and COORDINATOR_THREAD.is_alive():
        return
    COORDINATOR_STOP.clear()
    COORDINATOR_WAKE.clear()
    restore_lifecycle_watches()
    COORDINATOR_THREAD = threading.Thread(
        target=_coordinator_loop,
        args=(interval_seconds,),
        name='arsenal-session-lifecycle',
        daemon=True,
    )
    COORDINATOR_THREAD.start()


def stop_coordinator() -> None:
    COORDINATOR_STOP.set()
    COORDINATOR_WAKE.set()


def coordinator_status() -> dict[str, Any]:
    alive = bool(COORDINATOR_THREAD and COORDINATOR_THREAD.is_alive())
    return {
        'alive': alive,
        'stop_set': bool(COORDINATOR_STOP.is_set()),
        'thread_name': COORDINATOR_THREAD.name if COORDINATOR_THREAD else '',
        'last_run_at': COORDINATOR_LAST_RUN_AT,
        'last_error': COORDINATOR_LAST_ERROR,
    }


def ensure_coordinator(*, interval_seconds: float = COORDINATOR_INTERVAL_SECONDS) -> dict[str, Any]:
    before = coordinator_status()
    if not before['alive']:
        start_coordinator(interval_seconds=interval_seconds)
    after = coordinator_status()
    return {'before': before, 'after': after, 'recovered': bool((not before['alive']) and after['alive'])}


def _owned_record(run_id: str) -> dict[str, Any]:
    record = _read_json(_record_path(run_id))
    if not record:
        raise LifecycleInvariantError('arsenal_lifecycle_record_missing')
    _assert_owned(record)
    if str(record.get('arsenal_run_id') or '') != run_id:
        raise LifecycleInvariantError('arsenal_lifecycle_run_id_mismatch')
    return record


def _assert_owned(record: dict[str, Any]) -> None:
    lease = _read_json(LEASE_PATH)
    if (
        str(lease.get('owner_run_id') or '') != str(record.get('arsenal_run_id') or '')
        or int(lease.get('epoch') or 0) != int(record.get('lifecycle_epoch') or 0)
        or lease.get('released_at') is not None
    ):
        raise LifecycleConflict('arsenal_session_lease_fence_mismatch')
