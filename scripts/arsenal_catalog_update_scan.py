#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plugins.arsenal import arsenal_catalog_update_runner as runner
from plugins.arsenal import arsenal_session_lifecycle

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
            ['powershell.exe', '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', command],
            check=False, capture_output=True, text=True, timeout=10,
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
DEFAULT_TOKEN_FILE = Path(r'D:\AIRInstances\alyx\secrets.env')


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


def _post(url: str, token: str, body: dict, timeout: int) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(body, ensure_ascii=False).encode('utf-8'), method='POST',
        headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8'))


def main() -> int:
    parser = argparse.ArgumentParser(description='Start one Windows-owned arsenal scan in a fresh DSH Session; AIR is not involved.')
    parser.add_argument('--run-id', default='')
    parser.add_argument('--operator-user-id', default=runner.DEFAULT_OPERATOR_USER_ID)
    parser.add_argument('--server', default=runner.DEFAULT_SERVER)
    parser.add_argument('--dsh-url', default=_discover_dsh_url())
    parser.add_argument('--token-file', type=Path, default=DEFAULT_TOKEN_FILE)
    parser.add_argument('--timeout-seconds', type=int, default=3600)
    args = parser.parse_args()
    # This launcher is itself the Windows runtime. Bind every child path to the
    # exact adopted checkout instead of an AIR container mount or copied broker
    # snapshot.
    os.environ.setdefault('ALYX_WINDOWS_RUNTIME_ROOT', str(Path(__file__).resolve().parents[1]))
    run_id = args.run_id or f'{runner.utc_run_id()}-{uuid.uuid4().hex}'
    session_id = f'arsenal-{uuid.uuid4()}'
    email, password = runner.resolve_catalog_update_credentials()
    if not email or not password:
        raise RuntimeError('missing_arsenal_catalog_update_credentials')
    if runner.active_run_id():
        raise RuntimeError('active_catalog_update_exists')
    dispatch = runner.build_dispatch(run_id=run_id, email=email, password=password, operator_user_id=args.operator_user_id, server=args.server)
    paths = runner.artifact_paths(run_id)
    # An explicit or concurrent run ID must never erase earlier evidence.
    # Atomic exclusive creation is the admission fence for this artifact root.
    paths['task_root'].mkdir(parents=True, exist_ok=False)
    runner._write_json(paths['dispatch'], dispatch)
    arsenal_session_lifecycle.acquire_run(run_id, artifact_root=paths['task_root'], operator_user_id=args.operator_user_id)
    post_started = False
    try:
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
        result = _post(args.dsh_url, token, {'contract': 'arsenal-direct-launch.v1', 'task_id': run_id, 'session_id': session_id, 'content': content, 'payload': payload}, args.timeout_seconds)
        # Escaped JSON remains valid and printable even under Windows GBK consoles.
        print(json.dumps(result, ensure_ascii=True, indent=2, sort_keys=True))
        return 0 if result.get('accepted') else 1
    except Exception as exc:
        # Only failure before POST begins proves this launcher did not submit.
        # After that point a timeout or error can hide a still-running DSH turn.
        try:
            record = arsenal_session_lifecycle.load_record(run_id)
            if not post_started and record.get('state') == 'LEASED':
                arsenal_session_lifecycle.release_unsubmitted(run_id, reason=f'dsh_direct_launch_failed:{exc.__class__.__name__}')
                runner._clear_runtime_credentials(run_id)
        except Exception:
            pass
        raise


if __name__ == '__main__':
    raise SystemExit(main())
