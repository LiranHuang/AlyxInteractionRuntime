from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from qq_agent_service.app.qqma_memory_v2 import openclaw_cli


KEY = 'agent:qqmanageragent:arsenal-catalog-update-v2'
AGENT = 'qqmanageragent'


def test_deployment_preserves_official_archive_owner() -> None:
    root = Path(__file__).resolve().parents[1]
    deployment = (root / 'scripts' / 'sync_qqma_recharge_plugin_runtime.sh').read_text(encoding='utf-8')
    retired = 'ensure_openclaw_streaming_session_archive.py'
    assert retired not in deployment
    assert not (root / 'scripts' / retired).exists()


def _proc(payload: dict, *, returncode: int = 0) -> SimpleNamespace:
    return SimpleNamespace(
        returncode=returncode,
        stdout=json.dumps(payload),
        stderr='',
    )


def test_describe_requires_complete_authoritative_snapshot() -> None:
    response = {'ok': True, 'result': {'session': {
        'key': KEY,
        'agentId': AGENT,
        'sessionId': 'session-1',
        'lifecycleRevision': 'revision-1',
        'updatedAt': 123,
        'status': 'idle',
        'hasActiveRun': False,
        'activeRunIds': [],
        'activeWriterRunId': None,
        'lastRunId': 'turn-1',
        'endedAt': 789,
        'abortedLastRun': False,
        'snapshotAt': 456,
    }}}
    with patch.object(openclaw_cli.subprocess, 'run', return_value=_proc(response)):
        snapshot = openclaw_cli.describe_session_identity(KEY, agent_id=AGENT)
    assert snapshot == {
        'exists': True,
        'key': KEY,
        'agentId': AGENT,
        'sessionId': 'session-1',
        'lifecycleRevision': 'revision-1',
        'updatedAt': 123,
        'status': 'idle',
        'hasActiveRun': False,
        'activeRunIds': [],
        'activeWriterRunId': '',
        'lastRunId': 'turn-1',
        'endedAt': 789,
        'abortedLastRun': False,
        'snapshotAt': 456,
    }


def test_describe_preserves_missing_or_invalid_terminal_facts_without_inventing_them() -> None:
    base = {
        'key': KEY, 'agentId': AGENT, 'sessionId': 'session-1',
        'lifecycleRevision': 'revision-1', 'updatedAt': 123, 'status': 'done',
        'hasActiveRun': False, 'activeRunIds': [], 'activeWriterRunId': 'turn-1',
    }
    for mutation in [
        {},
        {'endedAt': '789', 'abortedLastRun': 'false'},
        {'lastRunId': None, 'endedAt': False, 'abortedLastRun': None},
    ]:
        response = {'ok': True, 'result': {'session': {**base, **mutation}}}
        with patch.object(openclaw_cli.subprocess, 'run', return_value=_proc(response)):
            snapshot = openclaw_cli.describe_session_identity(KEY, agent_id=AGENT)
        assert snapshot['lastRunId'] == str(mutation.get('lastRunId') or '').strip()
        assert snapshot['endedAt'] is None
        assert snapshot['abortedLastRun'] is None


def test_describe_fails_closed_without_revision_or_active_work_fact() -> None:
    base = {
        'key': KEY, 'agentId': AGENT, 'sessionId': 'session-1', 'updatedAt': 123,
        'hasActiveRun': False, 'activeRunIds': [],
    }
    for mutation, expected in [
        ({}, 'gateway_sessions_describe_lifecycle_identity_unavailable'),
        ({'lifecycleRevision': 'revision-1', 'activeRunIds': None}, 'gateway_sessions_describe_active_work_unavailable'),
    ]:
        response = {'ok': True, 'result': {'session': {**base, **mutation}}}
        with patch.object(openclaw_cli.subprocess, 'run', return_value=_proc(response)):
            try:
                openclaw_cli.describe_session_identity(KEY, agent_id=AGENT)
            except RuntimeError as exc:
                assert str(exc) == expected
            else:
                raise AssertionError('incomplete lifecycle snapshots must fail closed')


def test_delete_sends_exact_compare_and_delete_tuple() -> None:
    response = {'ok': True, 'result': {'ok': True, 'key': KEY, 'deleted': True, 'archived': ['/archive.zst']}}
    with patch.object(openclaw_cli.subprocess, 'run', return_value=_proc(response)) as run:
        result = openclaw_cli.delete_session(
            KEY,
            agent_id=AGENT,
            expected_session_id='session-1',
            expected_lifecycle_revision='revision-1',
            expected_session_updated_at=123,
        )
    params = json.loads(run.call_args.args[0][5])
    assert params == {
        'key': KEY,
        'agentId': AGENT,
        'deleteTranscript': True,
        'expectedSessionId': 'session-1',
        'expectedLifecycleRevision': 'revision-1',
        'expectedSessionUpdatedAt': 123,
    }
    assert result['deleted'] is True and result['archived'] == ['/archive.zst']


def test_list_session_identities_projects_only_stable_identity_fields() -> None:
    response = {'ok': True, 'result': {'sessions': [
        {'key': KEY, 'agentId': AGENT, 'sessionId': 'session-1', 'updatedAt': 999},
        {'key': 'missing-identity'},
    ]}}
    with patch.object(openclaw_cli.subprocess, 'run', return_value=_proc(response)):
        assert openclaw_cli.list_session_identities(agent_id=AGENT) == [
            {'key': KEY, 'agentId': AGENT, 'sessionId': 'session-1'},
        ]


def test_model_pin_uses_explicit_gateway_mutation_timeout() -> None:
    response = {'ok': True, 'result': {'ok': True}}
    with patch.object(openclaw_cli.subprocess, 'run', return_value=_proc(response)) as run, \
         patch('qq_agent_service.app.config_service.set_session_model_override', return_value=True), \
         patch.object(openclaw_cli, 'assert_memory_session_model'):
        openclaw_cli.pin_memory_session_model(KEY, 'openai/gpt-5.6-luna')
    argv = run.call_args.args[0]
    timeout_index = argv.index('--timeout')
    assert argv[timeout_index + 1] == str(openclaw_cli.SESSION_PATCH_RPC_TIMEOUT_MS)
    assert run.call_args.kwargs['timeout'] == openclaw_cli.SESSION_PATCH_SUBPROCESS_TIMEOUT_SECONDS


def test_delete_timeout_is_unknown_and_missing_is_not_success() -> None:
    with patch.object(openclaw_cli.subprocess, 'run', side_effect=subprocess.TimeoutExpired('openclaw', 1)):
        try:
            openclaw_cli.delete_session(
                KEY, agent_id=AGENT, expected_session_id='session-1',
                expected_lifecycle_revision='revision-1', expected_session_updated_at=123,
            )
        except RuntimeError as exc:
            assert str(exc) == 'gateway_sessions_delete_outcome_unknown:local_ack_timeout'
        else:
            raise AssertionError('delete timeout must remain unknown')

    missing = {'ok': False, 'error': {'code': 'not_found', 'message': 'session not found'}}
    with patch.object(openclaw_cli.subprocess, 'run', return_value=_proc(missing, returncode=1)):
        try:
            openclaw_cli.delete_session(
                KEY, agent_id=AGENT, expected_session_id='session-1',
                expected_lifecycle_revision='revision-1', expected_session_updated_at=123,
            )
        except RuntimeError as exc:
            assert str(exc).startswith('gateway_sessions_delete_failed:')
        else:
            raise AssertionError('absence without the official receipt is not success')
