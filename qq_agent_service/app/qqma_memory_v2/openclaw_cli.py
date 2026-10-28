from __future__ import annotations

import os
import json
import subprocess
from pathlib import Path

from qq_agent_service.app.config_service import get_openclaw_cli_path


OPENCLAW_BIN = str(get_openclaw_cli_path())
OPENCLAW_NODE_BIN_DIR = str(Path(os.environ.get('OPENCLAW_NODE_BIN_DIR') or '/home/leon/.nvm/versions/node/v24.22.1/bin').expanduser())
# The delete can archive a large persistent session. Keep the CLI RPC deadline
# explicit and let the Python watchdog outlive it so Gateway can return its own
# structured timeout/error rather than being killed locally first.
SESSION_DELETE_RPC_TIMEOUT_MS = 300_000
SESSION_DELETE_SUBPROCESS_TIMEOUT_SECONDS = 330
# Reset is also a persistent session mutation, not a lightweight read. Keep
# its acknowledgement budget aligned with delete. A lost acknowledgement is
# ambiguous: public read RPCs cannot prove which reset generation committed.
SESSION_RESET_RPC_TIMEOUT_MS = SESSION_DELETE_RPC_TIMEOUT_MS
SESSION_RESET_SUBPROCESS_TIMEOUT_SECONDS = SESSION_DELETE_SUBPROCESS_TIMEOUT_SECONDS
SESSION_DESCRIBE_RPC_TIMEOUT_MS = 120_000
SESSION_DESCRIBE_SUBPROCESS_TIMEOUT_SECONDS = 135
# Model pinning is a Gateway database mutation and can queue behind session
# compaction. The CLI's implicit 10-second RPC limit made healthy memory runs
# fail under ordinary load, so keep the RPC and local watchdog explicit.
SESSION_PATCH_RPC_TIMEOUT_MS = 120_000
SESSION_PATCH_SUBPROCESS_TIMEOUT_SECONDS = 135


def _gateway_ok(response: dict) -> bool:
    nested = response.get('result')
    return response.get('ok') is True or (isinstance(nested, dict) and nested.get('ok') is True)


def _gateway_result(response: dict) -> dict:
    nested = response.get('result')
    return nested if isinstance(nested, dict) else response


def openclaw_cli_env() -> dict[str, str]:
    env = dict(os.environ)
    path_parts = [
        OPENCLAW_NODE_BIN_DIR,
        str(Path(OPENCLAW_BIN).expanduser().parent),
        str(env.get('PATH') or ''),
    ]
    env['PATH'] = ':'.join(part for part in path_parts if part)
    return env


def reset_session(session_key: str, *, agent_id: str, timeout_seconds: int = SESSION_RESET_SUBPROCESS_TIMEOUT_SECONDS) -> dict:
    key = str(session_key or '').strip()
    owner = str(agent_id or '').strip()
    if not key or not owner:
        raise RuntimeError('gateway_session_reset_invalid_arguments')
    try:
        proc = subprocess.run(
            [OPENCLAW_BIN, 'gateway', 'call', 'sessions.reset',
             '--params', json.dumps({'key': key, 'agentId': owner}, separators=(',', ':')),
             '--timeout', str(SESSION_RESET_RPC_TIMEOUT_MS), '--json'],
            env=openclaw_cli_env(), capture_output=True, text=True,
            timeout=max(1, int(timeout_seconds)), check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('gateway_sessions_reset_ambiguous_commit:local_ack_timeout; do not retry reset') from exc
    try:
        response = json.loads(proc.stdout or '{}')
    except json.JSONDecodeError:
        response = {}
    result = _gateway_result(response)
    if proc.returncode != 0 or not _gateway_ok(response):
        error = response.get('error') if isinstance(response.get('error'), dict) else result.get('error') if isinstance(result.get('error'), dict) else {}
        detail = str(error.get('message') or proc.stderr or proc.stdout or 'gateway_sessions_reset_failed')
        if 'timeout' in detail.lower() or 'timed out' in detail.lower():
            raise RuntimeError('gateway_sessions_reset_ambiguous_commit:gateway_ack_timeout; do not retry reset')
        raise RuntimeError(f'gateway_sessions_reset_failed:{detail[:300]}')
    returned_key = result.get('key')
    if returned_key is not None and str(returned_key) != key:
        raise RuntimeError('gateway_sessions_reset_key_mismatch')
    return result


def describe_session_identity(
    session_key: str,
    *,
    agent_id: str,
    timeout_seconds: int = SESSION_DESCRIBE_SUBPROCESS_TIMEOUT_SECONDS,
) -> dict:
    """Read one authorized Gateway lifecycle snapshot without touching storage."""
    key = str(session_key or '').strip()
    owner = str(agent_id or '').strip()
    if not key or not owner:
        raise RuntimeError('gateway_session_describe_invalid_arguments')
    try:
        proc = subprocess.run(
            [OPENCLAW_BIN, 'gateway', 'call', 'sessions.describe',
             '--params', json.dumps({'key': key, 'agentId': owner}, separators=(',', ':')),
             '--timeout', str(SESSION_DESCRIBE_RPC_TIMEOUT_MS), '--json'],
            env=openclaw_cli_env(), capture_output=True, text=True,
            timeout=max(1, int(timeout_seconds)), check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('gateway_sessions_describe_timeout') from exc
    try:
        response = json.loads(proc.stdout or '{}')
    except json.JSONDecodeError:
        response = {}
    result = _gateway_result(response)
    if proc.returncode != 0 or 'session' not in result:
        error = response.get('error') if isinstance(response.get('error'), dict) else result.get('error') if isinstance(result.get('error'), dict) else {}
        detail = str(error.get('message') or proc.stderr or proc.stdout or 'gateway_sessions_describe_failed')
        raise RuntimeError(f'gateway_sessions_describe_failed:{detail[:300]}')
    session = result.get('session')
    if session is None:
        return {'exists': False, 'key': key, 'agentId': owner}
    if not isinstance(session, dict):
        raise RuntimeError('gateway_sessions_describe_invalid_result')
    returned_key = str(session.get('key') or '').strip()
    returned_agent_id = str(session.get('agentId') or '').strip()
    if returned_key != key or returned_agent_id != owner:
        raise RuntimeError('gateway_sessions_describe_identity_mismatch')
    session_id = str(session.get('sessionId') or '').strip()
    lifecycle_revision = str(session.get('lifecycleRevision') or '').strip()
    updated_at = session.get('updatedAt')
    if not session_id or not lifecycle_revision or not isinstance(updated_at, int) or updated_at < 0:
        raise RuntimeError('gateway_sessions_describe_lifecycle_identity_unavailable')
    active_run_ids = session.get('activeRunIds')
    if not isinstance(active_run_ids, list) or not isinstance(session.get('hasActiveRun'), bool):
        raise RuntimeError('gateway_sessions_describe_active_work_unavailable')
    ended_at = session.get('endedAt')
    snapshot = {
        'exists': True,
        'key': key,
        'agentId': owner,
        'sessionId': session_id,
        'lifecycleRevision': lifecycle_revision,
        'updatedAt': updated_at,
        'status': str(session.get('status') or '').strip(),
        'hasActiveRun': bool(session.get('hasActiveRun')),
        'activeRunIds': [str(item).strip() for item in active_run_ids if str(item).strip()],
        'activeWriterRunId': str(session.get('activeWriterRunId') or '').strip(),
        'lastRunId': str(session.get('lastRunId') or '').strip(),
        'endedAt': ended_at if isinstance(ended_at, int) and not isinstance(ended_at, bool) else None,
        'abortedLastRun': session.get('abortedLastRun') if isinstance(session.get('abortedLastRun'), bool) else None,
        'snapshotAt': int(session.get('snapshotAt') or 0),
    }
    total_tokens = session.get('totalTokens')
    if isinstance(total_tokens, int) and not isinstance(total_tokens, bool):
        snapshot['totalTokens'] = int(total_tokens)
    budget = session.get('contextBudgetStatus')
    message_count = budget.get('messageCount') if isinstance(budget, dict) else None
    if isinstance(message_count, int) and not isinstance(message_count, bool):
        snapshot['messageCount'] = int(message_count)
    context_window = session.get('contextWindow')
    if isinstance(context_window, int) and not isinstance(context_window, bool):
        snapshot['contextWindow'] = int(context_window)
    return snapshot


def list_session_identities(
    *,
    agent_id: str | None = None,
    limit: int = 1000,
    timeout_seconds: int = SESSION_DESCRIBE_SUBPROCESS_TIMEOUT_SECONDS,
) -> list[dict]:
    params: dict[str, object] = {'limit': max(1, min(5000, int(limit)))}
    owner = str(agent_id or '').strip()
    if owner:
        params['agentId'] = owner
    try:
        proc = subprocess.run(
            [OPENCLAW_BIN, 'gateway', 'call', 'sessions.list',
             '--params', json.dumps(params, separators=(',', ':')),
             '--timeout', str(SESSION_DESCRIBE_RPC_TIMEOUT_MS), '--json'],
            env=openclaw_cli_env(), capture_output=True, text=True,
            timeout=max(1, int(timeout_seconds)), check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('gateway_sessions_list_timeout') from exc
    try:
        response = json.loads(proc.stdout or '{}')
    except json.JSONDecodeError:
        response = {}
    result = _gateway_result(response)
    if proc.returncode != 0 or not isinstance(result.get('sessions'), list):
        error = response.get('error') if isinstance(response.get('error'), dict) else result.get('error') if isinstance(result.get('error'), dict) else {}
        detail = str(error.get('message') or proc.stderr or proc.stdout or 'gateway_sessions_list_failed')
        raise RuntimeError(f'gateway_sessions_list_failed:{detail[:300]}')
    sessions = result.get('sessions')
    if not isinstance(sessions, list):
        raise RuntimeError('gateway_sessions_list_invalid_result')
    identities: list[dict] = []
    for row in sessions:
        if not isinstance(row, dict):
            continue
        key = str(row.get('key') or '').strip()
        row_agent = str(row.get('agentId') or '').strip()
        session_id = str(row.get('sessionId') or '').strip()
        if key and row_agent and session_id:
            identities.append({'key': key, 'agentId': row_agent, 'sessionId': session_id})
    return identities


def delete_session(
    session_key: str,
    *,
    agent_id: str,
    expected_session_id: str,
    expected_lifecycle_revision: str,
    expected_session_updated_at: int,
    delete_transcript: bool = True,
    timeout_seconds: int = SESSION_DELETE_SUBPROCESS_TIMEOUT_SECONDS,
) -> dict:
    """Conditionally delete exactly one Gateway session incarnation."""
    key = str(session_key or '').strip()
    owner = str(agent_id or '').strip()
    session_id = str(expected_session_id or '').strip()
    lifecycle_revision = str(expected_lifecycle_revision or '').strip()
    updated_at = expected_session_updated_at
    if not key or not owner or not session_id or not lifecycle_revision or not isinstance(updated_at, int) or updated_at < 0:
        raise RuntimeError('gateway_session_delete_invalid_arguments')
    params = {
        'key': key,
        'agentId': owner,
        'deleteTranscript': bool(delete_transcript),
        'expectedSessionId': session_id,
        'expectedLifecycleRevision': lifecycle_revision,
        'expectedSessionUpdatedAt': updated_at,
    }
    try:
        proc = subprocess.run(
            [OPENCLAW_BIN, 'gateway', 'call', 'sessions.delete',
             '--params', json.dumps(params, separators=(',', ':')),
             '--timeout', str(SESSION_DELETE_RPC_TIMEOUT_MS), '--json'],
            env=openclaw_cli_env(), capture_output=True, text=True,
            timeout=max(1, int(timeout_seconds)), check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('gateway_sessions_delete_outcome_unknown:local_ack_timeout') from exc
    try:
        response = json.loads(proc.stdout or '{}')
    except json.JSONDecodeError:
        response = {}
    result = _gateway_result(response)
    if proc.returncode == 0 and _gateway_ok(response):
        if result.get('deleted') is not True or str(result.get('key') or '') != key:
            raise RuntimeError('gateway_sessions_delete_unconfirmed_result')
        return result
    error = response.get('error') if isinstance(response.get('error'), dict) else result.get('error') if isinstance(result.get('error'), dict) else {}
    detail = str(error.get('message') or proc.stderr or proc.stdout or 'gateway_sessions_delete_failed')
    if 'timeout' in detail.lower() or 'timed out' in detail.lower():
        raise RuntimeError('gateway_sessions_delete_outcome_unknown:gateway_ack_timeout')
    raise RuntimeError(f'gateway_sessions_delete_failed:{detail[:300]}')


def pin_memory_session_model(
    session_key: str,
    model_id: str,
    *,
    agent_id: str = 'qqmanageragent',
    thinking_level: str | None = None,
    timeout_seconds: int = SESSION_PATCH_SUBPROCESS_TIMEOUT_SECONDS,
) -> None:
    """Lock a QQMA L2/L3 session in Gateway before it can execute a turn.

    QQAgent's local pin file is only a status mirror. Gateway's session store
    is the model-selection authority used by both the runner and Dashboard, so
    a memory task must patch that store first. Failure is deliberate: L2/L3
    must stop rather than inherit QQMA's primary (5.5) model.
    """
    key = str(session_key or '').strip()
    model = str(model_id or '').strip()
    owner = str(agent_id or '').strip()
    if not key or not model or not owner:
        raise RuntimeError('qqma_memory_model_pin_invalid_arguments')
    if not model.startswith('openai/'):
        raise RuntimeError(f'qqma_memory_model_pin_invalid_model:{model}')
    thinking = str(thinking_level or '').strip() or None
    params: dict[str, object] = {'key': key, 'agentId': owner, 'model': model}
    if thinking is not None:
        params['thinkingLevel'] = thinking
    proc = subprocess.run(
        [
            OPENCLAW_BIN,
            'gateway',
            'call',
            'sessions.patch',
            '--params',
            json.dumps(params, separators=(',', ':')),
            '--timeout',
            str(SESSION_PATCH_RPC_TIMEOUT_MS),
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
    assert_memory_session_model(
        key,
        model,
        agent_id=owner,
        thinking_level=thinking,
    )


def assert_memory_session_model(
    session_key: str,
    model_id: str,
    *,
    agent_id: str = 'qqmanageragent',
    thinking_level: str | None = None,
    timeout_seconds: int = 15,
) -> None:
    """Reject a memory turn if Gateway no longer holds its required model."""
    key = str(session_key or '').strip()
    owner = str(agent_id or '').strip()
    provider, _, model = str(model_id or '').strip().partition('/')
    proc = subprocess.run(
        [
            OPENCLAW_BIN,
            'gateway',
            'call',
            'sessions.list',
            '--params',
            json.dumps({'agentId': owner, 'limit': 5000}, separators=(',', ':')),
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
    thinking = str(thinking_level or '').strip() or None
    model_mismatch = entry.get('modelProvider') != provider or entry.get('model') != model
    thinking_mismatch = thinking is not None and entry.get('thinkingLevel') != thinking
    if model_mismatch or thinking_mismatch:
        actual = f"{entry.get('modelProvider') or '?'}:{entry.get('model') or '?'}"
        if thinking is not None:
            actual += f"/thinking={entry.get('thinkingLevel') or '?'}"
        required = f'{model_id}/thinking={thinking}' if thinking is not None else model_id
        raise RuntimeError(f'qqma_memory_model_mismatch:required={required},actual={actual}')
