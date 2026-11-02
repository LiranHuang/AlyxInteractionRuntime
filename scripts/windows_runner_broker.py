#!/usr/bin/env python3
"""Windows owner for starting QQMA UI processes requested by Docker AIR.

The broker watches a host-only request directory. Request payloads must reference
only the instance-owned host-runtime and artifact roots. It intentionally owns
process creation on Windows while task request/response files remain on the
instance-owned bind-mounted artifact tree.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

POLL_SECONDS = 0.10
STEAM_LAUNCH_READY_TIMEOUT_SECONDS = 60.0


def _wait_for_wotb_process(timeout_seconds: float = STEAM_LAUNCH_READY_TIMEOUT_SECONDS) -> bool:
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    while time.monotonic() < deadline:
        observed = subprocess.run(
            ['tasklist.exe', '/FI', 'IMAGENAME eq wotblitz.exe', '/V', '/NH'],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=10,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        process_line = observed.stdout.lower()
        if (
            observed.returncode == 0
            and 'wotblitz.exe' in process_line
            and 'n/a' not in process_line
            and 'unknown' not in process_line
        ):
            return True
        time.sleep(1)
    return False


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    try:
        for attempt in range(20):
            try:
                temporary.replace(path)
                return
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.05)
    finally:
        temporary.unlink(missing_ok=True)


def resolve_instance_token(value: str, *, runtime_root: Path, artifact_root: Path) -> Path:
    """Resolve a closed AIR wire token without accepting host absolute paths."""
    text = str(value or '').strip()
    for prefix, root in (('@runtime:', runtime_root), ('@artifact:', artifact_root)):
        if text.startswith(prefix):
            relative = Path(text.removeprefix(prefix))
            if relative.is_absolute() or '..' in relative.parts:
                raise ValueError('path token escapes instance root')
            candidate = (root / relative).resolve()
            if candidate != root and root not in candidate.parents:
                raise ValueError('path token escapes instance root')
            return candidate
    raise ValueError('instance-scoped path token required')


def handle(request: dict[str, Any], *, runtime_root: Path, artifact_root: Path) -> dict[str, Any]:
    request_id = str(request.get('request_id') or '').strip()
    kind = str(request.get('kind') or '').strip()
    executable = str(request.get('executable') or '').strip()
    arguments = request.get('arguments') if isinstance(request.get('arguments'), list) else []
    cwd = resolve_instance_token(str(request.get('working_directory') or ''), runtime_root=runtime_root, artifact_root=artifact_root)
    stdout_path = resolve_instance_token(str(request.get('stdout_path') or ''), runtime_root=runtime_root, artifact_root=artifact_root)
    stderr_path = resolve_instance_token(str(request.get('stderr_path') or ''), runtime_root=runtime_root, artifact_root=artifact_root)
    stdout_path.parent.mkdir(parents=True, exist_ok=True)
    stderr_path.parent.mkdir(parents=True, exist_ok=True)
    if kind == 'steam_launch':
        uri = str(arguments[0] if arguments else '')
        if uri != 'steam://rungameid/444200':
            raise ValueError('unsupported Steam launch URI')
        stopped = subprocess.run(
            ['taskkill.exe', '/IM', 'wotblitz.exe', '/T', '/F'],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=15,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        if stopped.returncode not in {0, 128}:
            raise RuntimeError(f'failed to stop existing WOTB process: {stopped.stderr[-240:]}')
        time.sleep(2)
        os.startfile(uri)  # type: ignore[attr-defined]
        if not _wait_for_wotb_process():
            raise RuntimeError('Steam accepted launch URI but wotblitz.exe did not start within timeout')
        return {
            'ok': True, 'request_id': request_id, 'kind': kind, 'returncode': 0,
            'stdout': '', 'stderr': '', 'completed_at': utc_now(),
            'prelaunch_wotb_stop_returncode': int(stopped.returncode),
            'wotb_process_observed': True,
        }
    if executable != 'py' or not arguments or str(arguments[0]) != '-3.13':
        raise ValueError('only the pinned Windows Python launcher is allowed')
    script = resolve_instance_token(str(arguments[1] if len(arguments) > 1 else ''), runtime_root=runtime_root, artifact_root=artifact_root)
    command = [
        executable,
        str(arguments[0]),
        str(script),
        *[
            str(resolve_instance_token(item, runtime_root=runtime_root, artifact_root=artifact_root))
            if isinstance(item, str) and item.startswith(('@runtime:', '@artifact:')) else str(item)
            for item in arguments[2:]
        ],
    ]
    if kind == 'runner_host':
        with stdout_path.open('a', encoding='utf-8') as stdout_fh, stderr_path.open('a', encoding='utf-8') as stderr_fh:
            proc = subprocess.Popen(command, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=stdout_fh, stderr=stderr_fh,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return {'ok': True, 'request_id': request_id, 'kind': kind, 'pid': proc.pid, 'returncode': 0, 'stdout': '', 'stderr': '', 'completed_at': utc_now()}
    if kind != 'login':
        raise ValueError(f'unsupported broker request kind: {kind}')
    completed = subprocess.run(command, cwd=str(cwd), input=str(request.get('stdin_text') or ''), text=True,
                               encoding='utf-8', errors='replace', stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=180, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    stdout_path.write_text(completed.stdout, encoding='utf-8')
    stderr_path.write_text(completed.stderr, encoding='utf-8')
    return {'ok': True, 'request_id': request_id, 'kind': kind, 'returncode': int(completed.returncode),
            'stdout': completed.stdout, 'stderr': completed.stderr, 'completed_at': utc_now()}


def main() -> int:
    parser = argparse.ArgumentParser(description='Host-side QQMA Windows runner process broker')
    parser.add_argument('--request-root', required=True)
    parser.add_argument('--runtime-root', required=True)
    parser.add_argument('--artifact-root', required=True)
    args = parser.parse_args()
    request_root = Path(args.request_root).resolve()
    runtime_root = Path(args.runtime_root).resolve()
    artifact_root = Path(args.artifact_root).resolve()
    request_root.mkdir(parents=True, exist_ok=True)
    write_json(request_root / 'broker.status.json', {'state': 'ready', 'pid': os.getpid(), 'started_at': utc_now()})
    while True:
        for request_path in sorted(request_root.glob('*.request.json')):
            request_id = request_path.name.removesuffix('.request.json')
            response_path = request_root / f'{request_id}.response.json'
            if response_path.exists():
                continue
            try:
                request = json.loads(request_path.read_text(encoding='utf-8'))
                response = handle(request, runtime_root=runtime_root, artifact_root=artifact_root)
            except Exception as exc:
                response = {'ok': False, 'request_id': request_id, 'error': f'{exc.__class__.__name__}: {exc}', 'completed_at': utc_now()}
            write_json(response_path, response)
        write_json(request_root / 'broker.status.json', {'state': 'ready', 'pid': os.getpid(), 'heartbeat_at': utc_now()})
        time.sleep(POLL_SECONDS)


if __name__ == '__main__':
    raise SystemExit(main())
