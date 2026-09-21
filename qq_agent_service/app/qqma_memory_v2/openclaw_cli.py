from __future__ import annotations

import os
import json
import subprocess
from pathlib import Path

from qq_agent_service.app.config_service import get_openclaw_cli_path


OPENCLAW_BIN = str(get_openclaw_cli_path())
OPENCLAW_NODE_BIN_DIR = str(Path(os.environ.get('OPENCLAW_NODE_BIN_DIR') or '/home/leon/.nvm/versions/node/v24.18.0/bin').expanduser())


def openclaw_cli_env() -> dict[str, str]:
    env = dict(os.environ)
    path_parts = [
        OPENCLAW_NODE_BIN_DIR,
        str(Path(OPENCLAW_BIN).expanduser().parent),
        str(env.get('PATH') or ''),
    ]
    env['PATH'] = ':'.join(part for part in path_parts if part)
    return env


def reset_session(session_key: str, *, agent_id: str, timeout_seconds: int = 15) -> None:
    key = str(session_key or '').strip()
    owner = str(agent_id or '').strip()
    if not key or not owner:
        raise RuntimeError('gateway_session_reset_invalid_arguments')
    proc = subprocess.run(
        [
            OPENCLAW_BIN,
            'gateway', 'call', 'sessions.reset',
            '--params', json.dumps({'key': key, 'agentId': owner}, separators=(',', ':')),
            '--json',
        ],
        env=openclaw_cli_env(), capture_output=True, text=True,
        timeout=max(1, int(timeout_seconds)), check=False,
    )
    try:
        response = json.loads(proc.stdout or '{}')
    except json.JSONDecodeError:
        response = {}
    if proc.returncode != 0 or response.get('ok') is not True:
        detail = str((response.get('error') or {}).get('message') or proc.stderr or proc.stdout or 'gateway_sessions_reset_failed')
        raise RuntimeError(f'gateway_sessions_reset_failed:{detail[:300]}')
    returned_key = response.get('key')
    if returned_key is None and isinstance(response.get('result'), dict):
        returned_key = response['result'].get('key')
    if returned_key is not None and str(returned_key) != key:
        raise RuntimeError('gateway_sessions_reset_key_mismatch')
    return response


def pin_memory_session_model(session_key: str, model_id: str, *, timeout_seconds: int = 15) -> None:
    """Lock a QQMA L2/L3 session in Gateway before it can execute a turn.

    QQAgent's local pin file is only a status mirror. Gateway's session store
    is the model-selection authority used by both the runner and Dashboard, so
    a memory task must patch that store first. Failure is deliberate: L2/L3
    must stop rather than inherit QQMA's primary (5.5) model.
    """
    key = str(session_key or '').strip()
    model = str(model_id or '').strip()
    if not key or not model:
        raise RuntimeError('qqma_memory_model_pin_invalid_arguments')
    if not model.startswith('openai/'):
        raise RuntimeError(f'qqma_memory_model_pin_invalid_model:{model}')
    proc = subprocess.run(
        [
            OPENCLAW_BIN,
            'gateway',
            'call',
            'sessions.patch',
            '--params',
            json.dumps({'key': key, 'model': model}, separators=(',', ':')),
            '--json',
        ],
        env=openclaw_cli_env(),
        capture_output=True,
        text=True,
        timeout=max(1, int(timeout_seconds)),
        check=False,
    )
    try:
        response = json.loads(proc.stdout or '{}')
    except json.JSONDecodeError:
        response = {}
    if proc.returncode != 0 or response.get('ok') is not True:
        detail = str((response.get('error') or {}).get('message') or proc.stderr or proc.stdout or 'gateway_sessions_patch_failed')
        raise RuntimeError(f'qqma_memory_model_pin_failed:{detail[:300]}')

    # Keep QQAgent's local status/slash-command mirror aligned, but do not use
    # it as a second selection path.
    from qq_agent_service.app.config_service import set_session_model_override
    if not set_session_model_override(key, model, source='system'):
        raise RuntimeError('qqma_memory_model_pin_local_mirror_failed')
    assert_memory_session_model(key, model)


def assert_memory_session_model(session_key: str, model_id: str, *, timeout_seconds: int = 15) -> None:
    """Reject a memory turn if Gateway no longer holds its required model."""
    key = str(session_key or '').strip()
    provider, _, model = str(model_id or '').strip().partition('/')
    proc = subprocess.run(
        [
            OPENCLAW_BIN,
            'gateway',
            'call',
            'sessions.list',
            '--params',
            json.dumps({'agentId': 'qqmanageragent', 'limit': 200}, separators=(',', ':')),
            '--json',
        ],
        env=openclaw_cli_env(),
        capture_output=True,
        text=True,
        timeout=max(1, int(timeout_seconds)),
        check=False,
    )
    try:
        response = json.loads(proc.stdout or '{}')
    except json.JSONDecodeError:
        response = {}
    entry = next((item for item in response.get('sessions', []) if isinstance(item, dict) and item.get('key') == key), None)
    if proc.returncode != 0 or not isinstance(entry, dict):
        detail = proc.stderr or proc.stdout or 'gateway_session_lookup_failed'
        raise RuntimeError(f'qqma_memory_model_verify_failed:{str(detail)[:300]}')
    if entry.get('modelProvider') != provider or entry.get('model') != model:
        actual = f"{entry.get('modelProvider') or '?'}:{entry.get('model') or '?'}"
        raise RuntimeError(f'qqma_memory_model_mismatch:required={model_id},actual={actual}')
