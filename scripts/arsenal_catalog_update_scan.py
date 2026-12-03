#!/usr/bin/env python3
from __future__ import annotations

import argparse
import errno
import json
import os
import re
import subprocess
import sys
import traceback
import urllib.error
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TOKEN_FILE = Path(r'D:\AIRInstances\alyx\secrets.env')
_LAUNCH_STAGE = 'module_import'


def _record_launch_failure(exc: Exception, stage: str) -> None:
    """Persist bounded diagnostics without recording exception text or secrets."""
    safe_codes = {'missing_arsenal_catalog_update_credentials', 'active_catalog_update_exists'}
    message = str(exc)
    frames = traceback.extract_tb(exc.__traceback__)[-8:]
    record = {
        'stage': stage,
        'exception_class': type(exc).__name__,
        'error_code': message if message in safe_codes else '',
        'errno': getattr(exc, 'errno', None),
        'winerror': getattr(exc, 'winerror', None),
        'frames': [{'file': Path(frame.filename).name, 'line': frame.lineno, 'function': frame.name} for frame in frames],
    }
    try:
        root = PROJECT_ROOT / 'artifacts' / 'arsenal_catalog_launcher_failures'
        root.mkdir(parents=True, exist_ok=True)
        with (root / f'{uuid.uuid4().hex}.json').open('x', encoding='utf-8') as fh:
            json.dump(record, fh, ensure_ascii=True, sort_keys=True)
    except OSError:
        pass


def _native_root_defaults(token_file: Path = DEFAULT_TOKEN_FILE) -> dict[str, str]:
    """Return the one filesystem identity shared by launcher and DSH bridge."""
    instance_root = Path(token_file).expanduser().resolve().parent
    return {
        'ALYX_WINDOWS_RUNTIME_ROOT': str(PROJECT_ROOT),
        'ALYX_RUNTIME_ROOT': str(instance_root / 'runtime'),
        'ALYX_STATE_ROOT': str(instance_root / 'state'),
        'ALYX_ARTIFACT_ROOT': str(instance_root / 'artifacts'),
    }


# These roots are read into module constants while the runner/lifecycle modules
# import. Bind them before those imports so launcher and DSH cannot create two
# lifecycle authorities for one run.
try:
    for _root_name, _root_value in _native_root_defaults().items():
        os.environ.setdefault(_root_name, _root_value)
    from plugins.arsenal import arsenal_catalog_update_runner as runner
    from plugins.arsenal import arsenal_session_lifecycle
except Exception as exc:
    _record_launch_failure(exc, _LAUNCH_STAGE)
    raise

DEFAULT_DSH_URL = 'http://127.0.0.1:60294/internal/arsenal-catalog-launch'


def _discover_dsh_url() -> str:
    configured = str(os.environ.get('ALYX_DSH_ARSENAL_URL') or '').strip()
    if configured:
        return configured
    # Desktop Harness chooses a fresh loopback port after restart. The parent
    # process receives the authoritative Web origin and passes it to tools.
    origin = str(os.environ.get('DSH_WEB_URL') or os.environ.get('DSH_WEB_ORIGIN') or '').strip().rstrip('/')
    if origin:
        return f'{origin}/internal/arsenal-catalog-launch'
    if os.name == 'nt':
        command = (
            "$p=@(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "
            "'*dsh-desktop-host*' } | Select-Object -ExpandProperty ProcessId); "
            "if($p){Get-NetTCPConnection -State Listen | Where-Object { "
            "$p -contains $_.OwningProcess -and $_.LocalAddress -in @('127.0.0.1','::1') } | "
            "Sort-Object LocalPort -Descending | Select-Object -ExpandProperty LocalPort -Unique}"
        )
        discovered = subprocess.run(
            ['powershell.exe', '-WindowStyle', 'Hidden', '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', command],
            check=False, capture_output=True, text=True, timeout=30,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        ).stdout.splitlines()
        for candidate in discovered:
            if not re.fullmatch(r'\d{2,5}', candidate.strip()):
                continue
            url = f'http://127.0.0.1:{candidate.strip()}/internal/arsenal-catalog-launch'
            try:
                urllib.request.urlopen(url, timeout=1)
            except urllib.error.HTTPError as exc:
                if exc.code == 405:
                    return url
            except (OSError, urllib.error.URLError):
                continue
    return DEFAULT_DSH_URL
def _env_value(path: Path, key: str) -> str:
    for raw in path.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        name, value = line.split('=', 1)
        if name.strip() == key:
            return value.strip().strip('"').strip("'")
    raise RuntimeError(f'instance_env_missing:{key}')


def _token(path: Path, key: str = 'ALYX_MCP_TOKEN') -> str:
    return _env_value(path, key)


def _post(url: str, token: str, body: dict, timeout: int | None) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(body, ensure_ascii=False).encode('utf-8'), method='POST',
        headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        # DSH returns a bounded JSON error describing the completed model turn.
        # Surface that fact while the caller still retains the submission lease;
        # an HTTP response is not proof that no native action ran.
        raw = exc.read(16 * 1024).decode('utf-8', errors='replace')
        try:
            payload = json.loads(raw)
            detail = str(payload.get('error') or payload.get('detail') or '').strip()
        except (TypeError, ValueError):
            detail = raw.strip()
        detail = re.sub(r'\s+', ' ', detail)[:240] or exc.reason or 'unknown'
        raise RuntimeError(f'dsh_direct_launch_http_{exc.code}:{detail}') from exc


def _is_terminal_without_native_task(result: dict, *, submission_confirmed: bool) -> bool:
    return (
        isinstance(result, dict)
        and not submission_confirmed and result.get('accepted') is not True
        and result.get('terminal') is True
        and (str(result.get('terminal_state') or '').strip() == 'NONE'
             or (result.get('terminal_state') == 'HELD_AMBIGUOUS'
                 and result.get('failure') == 'direct_arsenal_non_success_terminal:HELD_AMBIGUOUS'))
    )


def _is_connection_refused_before_acceptance(exc: BaseException) -> bool:
    """Recognize only a TCP refusal, never timeout/reset/unknown transport loss."""
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    return isinstance(reason, ConnectionRefusedError) or (
        isinstance(reason, OSError)
        and (getattr(reason, 'errno', None) == errno.ECONNREFUSED
             or getattr(reason, 'winerror', None) == 10061)
    )


def _review_scan(run_id: str, dsh_url: str, token: str, timeout: int) -> int:
    global _LAUNCH_STAGE
    from plugins.arsenal.arsenal_catalog_review import review_completed_run

    _LAUNCH_STAGE = 'catalog_review'
    try:
        receipt = review_completed_run(run_id, lambda request: _post(dsh_url, token, request, timeout))
    except Exception as exc:
        print(json.dumps({'run_id': run_id, 'catalog_review': 'failed', 'error': type(exc).__name__}))
        paths = runner.artifact_paths(run_id)
        detail = str(exc)
        code = detail if re.fullmatch(r'catalog_review_[a-z_]+', detail) else ''
        if paths['final_apply'].is_file():
            runner._write_json(paths['task_root'] / 'catalog_review_error.json', {
                'run_id': run_id, 'stage': _LAUNCH_STAGE, 'error': type(exc).__name__, 'code': code,
            })
        return 3
    (runner.artifact_paths(run_id)['task_root'] / 'catalog_review_error.json').unlink(missing_ok=True)
    print(json.dumps({'catalog_review': 'completed', **receipt}, ensure_ascii=True))
    return 0


def main() -> int:
    global _LAUNCH_STAGE
    _LAUNCH_STAGE = 'argument_defaults_and_dsh_discovery'
    parser = argparse.ArgumentParser(description='Start one Windows-owned arsenal scan in a fresh DSH Session; AIR is not involved.')
    parser.add_argument('--run-id', default='')
    parser.add_argument('--operator-user-id', default=runner.DEFAULT_OPERATOR_USER_ID)
    parser.add_argument('--server', default=runner.DEFAULT_SERVER)
    parser.add_argument('--dsh-url', default=None)
    parser.add_argument('--token-file', type=Path, default=DEFAULT_TOKEN_FILE)
    parser.add_argument('--review-timeout-seconds', '--timeout-seconds', type=int, default=3600,
                        help='Timeout for the independent catalog review.')
    parser.add_argument('--suppress-notifications', action='store_true')
    parser.add_argument('--maintenance-only', action='store_true')
    parser.add_argument('--review-run-id', default='', help='Retry only the catalog review for a completed scan.')
    args = parser.parse_args()
    if args.review_run_id:
        dsh_url = args.dsh_url or _discover_dsh_url()
        return _review_scan(args.review_run_id, dsh_url, _token(args.token_file), args.review_timeout_seconds)
    _LAUNCH_STAGE = 'native_timeout_recovery'
    from alyx_interaction_runtime.native_owner.bridge import NativeBridge
    from alyx_interaction_runtime.native_owner.enqueue import native_owner_db_path
    from alyx_interaction_runtime.native_owner.store import NativeTaskStore
    store = NativeTaskStore.open(str(native_owner_db_path()))
    try:
        recovery = NativeBridge(store).recover_idle()
    finally:
        store.db.close()
    if args.maintenance_only:
        from datetime import datetime, timezone
        receipt = {'checked_at': datetime.now(timezone.utc).isoformat(), **recovery}
        receipt_path = Path(os.environ['ALYX_ARTIFACT_ROOT']) / 'native_owner_maintenance.json'
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = receipt_path.with_suffix('.tmp')
        temporary.write_text(json.dumps(receipt, ensure_ascii=True), encoding='utf-8')
        temporary.replace(receipt_path)
        print(json.dumps(recovery, ensure_ascii=True))
        return 2 if recovery['errors'] else 0
    if args.dsh_url is None:
        args.dsh_url = _discover_dsh_url()
    if recovery['errors']:
        raise RuntimeError('native_timeout_recovery_incomplete')
    _LAUNCH_STAGE = 'credentials'
    run_id = args.run_id or f'{runner.utc_run_id()}-{uuid.uuid4().hex}'
    session_id = f'arsenal-{uuid.uuid4()}'
    email, password = runner.resolve_catalog_update_credentials()
    if not email or not password:
        raise RuntimeError('missing_arsenal_catalog_update_credentials')
    _LAUNCH_STAGE = 'active_run_check'
    if runner.active_run_id():
        raise RuntimeError('active_catalog_update_exists')
    _LAUNCH_STAGE = 'build_dispatch'
    dispatch = runner.build_dispatch(run_id=run_id, email=email, password=password, operator_user_id=args.operator_user_id, server=args.server)
    if args.suppress_notifications:
        dispatch['notification_delivery'] = 'held_for_operator'
    paths = runner.artifact_paths(run_id)
    _LAUNCH_STAGE = 'create_artifact_root'
    # An explicit or concurrent run ID must never erase earlier evidence.
    # Atomic exclusive creation is the admission fence for this artifact root.
    paths['task_root'].mkdir(parents=True, exist_ok=False)
    _LAUNCH_STAGE = 'write_dispatch'
    runner._write_json(paths['dispatch'], dispatch)
    post_started = False
    stage = 'acquire_run'
    _LAUNCH_STAGE = stage
    try:
        arsenal_session_lifecycle.acquire_run(run_id, artifact_root=paths['task_root'], operator_user_id=args.operator_user_id)
        stage = 'prepare_submission'
        _LAUNCH_STAGE = stage
        runner._write_runtime_credentials(run_id, email=email, password=password, server=args.server)
        runner.set_active_run(run_id, paths)
        content, _ = runner.dispatch_message(dispatch, {})
        # Intake requires a readable provenance fact even though the first UI
        # evidence is intentionally created only by initialize.
        facts = [{'path': str(paths['dispatch']), 'role': 'dispatch'}]
        payload = {**dispatch, 'content': content, 'source_facts': facts, 'task_type': runner.TASK_TYPE, 'task_id': run_id, 'run_id': run_id, 'operator_user_id': args.operator_user_id, 'idempotency_key': f'arsenal-direct:{run_id}'}
        token = _token(args.token_file)
        # Persist the exact request identity before the network boundary so a
        # launcher crash cannot masquerade as an unsubmitted lease.
        arsenal_session_lifecycle.mark_native_submission_pending(run_id, session_id)
        post_started = True
        stage = 'dsh_submission'
        _LAUNCH_STAGE = stage
        result = _post(args.dsh_url, token, {
            'contract': 'arsenal-direct-launch.v1', 'task_id': run_id,
            'session_id': session_id, 'content': content, 'payload': payload,
        }, None)
        lifecycle_turn = arsenal_session_lifecycle.load_record(run_id).get('turn') or {}
        if _is_terminal_without_native_task(
            result, submission_confirmed=lifecycle_turn.get('submission_state') == 'confirmed',
        ):
            arsenal_session_lifecycle.release_terminal_native_submission(
                run_id,
                operator_user_id=args.operator_user_id,
                dsh_receipt=result,
            )
            runner._clear_runtime_credentials(run_id)
        # Escaped JSON remains valid and printable even under Windows GBK consoles.
        print(json.dumps(result, ensure_ascii=True, indent=2, sort_keys=True))
        if not result.get('accepted'):
            runner._write_json(paths['task_root'] / 'launcher_error.json', {
                'run_id': run_id, 'session_id': session_id, 'stage': 'dsh_terminal',
                'terminal': result.get('terminal') is True,
                'terminal_state': str(result.get('terminal_state') or '')[:80],
            })
    except Exception as exc:
        # Only bounded, non-secret fields are persisted. The task scheduler
        # does not retain stderr, and a failed POST is not a terminal receipt.
        http_error = re.match(r'^dsh_direct_launch_http_(\d{3}):([a-zA-Z0-9_-]{1,100})$', str(exc))
        try:
            runner._write_json(paths['task_root'] / 'launcher_error.json', {
                'run_id': run_id, 'session_id': session_id, 'stage': stage,
                'exception_class': exc.__class__.__name__,
                'http_status': int(http_error.group(1)) if http_error else None,
                'error_code': http_error.group(2) if http_error else '',
                'submission_started': post_started,
            })
        except OSError:
            pass
        # Only failure before POST begins proves this launcher did not submit.
        # After that point a timeout or error can hide a still-running DSH turn.
        try:
            record = arsenal_session_lifecycle.load_record(run_id)
            if not post_started and record.get('state') == 'LEASED':
                arsenal_session_lifecycle.release_unsubmitted(run_id, reason=f'dsh_direct_launch_failed:{exc.__class__.__name__}')
                runner._clear_runtime_credentials(run_id)
            elif post_started and _is_connection_refused_before_acceptance(exc):
                arsenal_session_lifecycle.release_refused_native_submission_without_task(
                    run_id,
                    operator_user_id=args.operator_user_id,
                    session_id=session_id,
                    transport_error=f'{exc.__class__.__name__}: {exc}',
                )
                runner._clear_runtime_credentials(run_id)
        except Exception:
            pass
        raise
    if not result.get('accepted'):
        return 1
    return _review_scan(run_id, args.dsh_url, token, args.review_timeout_seconds)


def _entrypoint() -> int:
    try:
        return main()
    except Exception as exc:
        _record_launch_failure(exc, _LAUNCH_STAGE)
        raise


if __name__ == '__main__':
    raise SystemExit(_entrypoint())
