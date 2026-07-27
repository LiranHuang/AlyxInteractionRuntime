from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from qq_agent_service.app.qqma_recharge_runner import DISPATCH_OVERRIDE_ENV, QQAGENT_ROOT, artifact_paths


def _volatile_artifact_paths(paths: dict[str, Path]) -> list[Path]:
    event_path = paths.get('event')
    if not isinstance(event_path, Path):
        return [path for path in (
            paths.get('dispatch_override'),
            paths.get('status'),
            paths.get('command'),
            paths.get('login_agent_review'),
            paths.get('flow_state'),
            paths.get('intervention_report'),
            paths.get('timing'),
        ) if isinstance(path, Path)]
    stem = event_path.stem.replace('_runner_event', '')
    derived_paths = [
        event_path.with_name(f'{stem}_autonomous_runner_state.json'),
        event_path.with_name(f'{stem}_payment_authorization_marker.json'),
        event_path.with_name(f'{stem}_logout_marker.json'),
    ]
    explicit_paths = [
        paths.get('dispatch_override'),
        paths.get('status'),
        paths.get('event'),
        paths.get('command'),
        paths.get('store_action_result'),
        paths.get('login_agent_review'),
        paths.get('page_fact'),
        paths.get('flow_state'),
        paths.get('intervention_report'),
        paths.get('timing'),
        paths.get('autonomous_state'),
    ]
    return [path for path in [*explicit_paths, *derived_paths] if isinstance(path, Path)]


def _reset_runner_artifacts(paths: dict[str, Path]) -> None:
    for path in _volatile_artifact_paths(paths):
        try:
            if path.exists():
                path.unlink()
        except FileNotFoundError:
            continue
    history_dir = paths.get('command_history')
    if isinstance(history_dir, Path) and history_dir.exists():
        shutil.rmtree(history_dir, ignore_errors=True)
    store_scans_dir = paths.get('store_scans')
    if isinstance(store_scans_dir, Path) and store_scans_dir.exists():
        shutil.rmtree(store_scans_dir, ignore_errors=True)


def start_autonomous_login_runner(
    dispatch: dict[str, Any],
    *,
    operator_user_id: str,
    wait_launch_seconds: int = 90,
) -> dict[str, Any]:
    """Start the runner-owned login/bootstrap process for one recharge dispatch."""
    task_id = str(dispatch.get('task_id') or '').strip()
    source_order_id = str(dispatch.get('source_order_id') or '').strip()
    if not task_id or not source_order_id:
        return {'started': False, 'reason': 'missing_task_id_or_order_id'}

    paths = artifact_paths(task_id)
    paths['dispatch'].parent.mkdir(parents=True, exist_ok=True)
    _reset_runner_artifacts(paths)
    paths['dispatch'].write_text(
        json.dumps(dispatch, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
        encoding='utf-8',
    )

    safe_task_id = ''.join(ch if ch.isalnum() or ch in {'-', '_'} else '_' for ch in task_id)
    stdout_path = paths['dispatch'].with_name(f'{safe_task_id}_autonomous_login_runner_stdout.log')
    stderr_path = paths['dispatch'].with_name(f'{safe_task_id}_autonomous_login_runner_stderr.log')

    env = os.environ.copy()
    env['PYTHONPATH'] = str(QQAGENT_ROOT)
    env[DISPATCH_OVERRIDE_ENV] = str(paths['dispatch'])

    cmd = [
        sys.executable,
        'qq_agent_service/app/qqma_recharge_login_worker.py',
        '--order-id',
        source_order_id,
        '--operator-user-id',
        str(operator_user_id or ''),
        '--wait-launch-seconds',
        str(int(wait_launch_seconds)),
    ]
    with stdout_path.open('wb') as stdout_file, stderr_path.open('wb') as stderr_file:
        proc = subprocess.Popen(
            cmd,
            cwd=str(QQAGENT_ROOT),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=stdout_file,
            stderr=stderr_file,
            start_new_session=True,
        )
    return {
        'started': True,
        'pid': proc.pid,
        'mode': 'autonomous_login_bootstrap',
        'dispatch_path': str(paths['dispatch']),
        'stdout_path': str(stdout_path),
        'stderr_path': str(stderr_path),
    }
