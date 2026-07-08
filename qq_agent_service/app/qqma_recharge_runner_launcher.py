from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from qq_agent_service.app.qqma_recharge_runner import DISPATCH_OVERRIDE_ENV, QQAGENT_ROOT, artifact_paths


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
    with stdout_path.open('ab') as stdout_file, stderr_path.open('ab') as stderr_file:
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
