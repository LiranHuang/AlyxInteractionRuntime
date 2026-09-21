from __future__ import annotations

from qq_agent_service.app import model_backend
from qq_agent_service.app import openclaw_persistent_backend as persistent


def _cfg() -> dict:
    return {
        'worker_mode': 'server',
        'worker_url': 'http://127.0.0.1:18916',
        'fallback_to_subprocess_worker': False,
        'per_conversation_session': False,
        'retry_on_transient_error': True,
        'transient_retry_count': 1,
        'retry_delay_ms': 0,
        'timeout_seconds': 1,
        'system_presence': {
            'enabled': False,
            'check_on_failure': False,
            'failure_threshold': 2,
        },
    }


def _payload() -> dict:
    return {
        'content': 'hello',
        'current_user_message': 'hello',
        'task_type': 'chat',
        'group': {'group_id': '1072756612'},
        'user': {'user_id': '534612161'},
        'persistent_submit_only': True,
        'disable_route_polling': True,
    }


def _patch_backend(monkeypatch, worker):
    monkeypatch.setattr(persistent, '_cfg', _cfg)
    monkeypatch.setattr(
        persistent,
        '_probe_worker_health',
        lambda *args, **kwargs: {
            'reachable': True,
            'gateway_client_ready': True,
            'status': 'ready',
            'last_error': '',
        },
    )
    monkeypatch.setattr(persistent, '_run_server_worker', worker)
    monkeypatch.setattr(persistent, '_pin_configured_group_session_model', lambda *args, **kwargs: None)
    monkeypatch.setattr(persistent, 'record_turn', lambda **kwargs: None)
    monkeypatch.setattr(persistent, '_CONSECUTIVE_WORKER_FAILURES', 0)


def test_persistent_server_retries_real_econnrefused_once_then_succeeds(monkeypatch):
    calls = []

    def worker(request_payload, worker_url):
        calls.append(request_payload)
        if len(calls) == 1:
            raise RuntimeError('connect ECONNREFUSED 127.0.0.1:18789')
        return {
            'ok': True,
            'reply_suppressed': True,
            'run_id': 'run-after-retry',
            'backend_used': 'persistent_worker_server',
        }

    _patch_backend(monkeypatch, worker)
    result = persistent.generate_reply_via_persistent_session(_payload(), 1)

    assert len(calls) == 2
    assert result['reply_suppressed'] is True
    assert result['run_id'] == 'run-after-retry'


def test_persistent_retry_failure_returns_structured_transport_error(monkeypatch):
    calls = []

    def worker(request_payload, worker_url):
        calls.append(request_payload)
        raise ConnectionRefusedError(111, 'connect ECONNREFUSED 127.0.0.1:18789')

    _patch_backend(monkeypatch, worker)
    result = model_backend.generate_reply(_payload(), 1)

    assert len(calls) == 2
    assert result['reply_suppressed'] is True
    assert result['error_type'] == 'transport_error'
    assert 'ECONNREFUSED' in result['error_message']


def test_transient_classifier_does_not_promote_business_contract_text():
    assert persistent._is_transient_connection_error(
        RuntimeError('weekly contract validation failed: connection refused by policy')
    ) == (False, '')
    assert persistent._is_transient_connection_error(
        RuntimeError('business rule rejected errno 111')
    ) == (False, '')
    assert persistent._is_transient_connection_error(
        RuntimeError('connect ECONNREFUSED 127.0.0.1:18789')
    )[0] is True
    assert persistent._is_transient_connection_error(
        ConnectionRefusedError(111, 'connection refused')
    )[0] is True
