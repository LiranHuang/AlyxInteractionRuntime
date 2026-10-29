from __future__ import annotations

import pytest

from qq_agent_service.app import model_backend
from qq_agent_service.app import openclaw_persistent_backend as persistent
from plugins.weekly_legion_report import runtime as weekly


def test_dsh_submission_uses_bound_session_without_openclaw_fallback(monkeypatch):
    from bridge.adapters.dsh_client import DshClient
    calls = []
    class Client:
        def submit_worker_request(self, account, request, *, prepare_images):
            calls.append((account, request, prepare_images))
            return {'ok': True, 'reply_suppressed': True, 'run_id': request['trace_id'], 'backend_used': 'dsh'}
    cfg = _cfg()
    cfg['worker_mode'] = 'dsh'
    monkeypatch.setattr(persistent, '_cfg', lambda: cfg)
    monkeypatch.setattr(persistent, '_log', lambda *a, **k: None)
    monkeypatch.setattr(persistent, '_pin_configured_group_session_model', lambda *a, **k: pytest.fail('OpenClaw model pin called'))
    monkeypatch.setattr(persistent, '_run_subprocess_worker', lambda *a, **k: pytest.fail('OpenClaw fallback called'))
    monkeypatch.setattr(persistent, 'record_turn', lambda **k: None)
    monkeypatch.setattr(DshClient, 'from_config', lambda cfg: (Client(), 'alyx'))
    payload = {**_payload(), '_trace_id': 'air-message-1', 'persistent_session_key': 'bound-session'}
    result = persistent.generate_reply_via_persistent_session(payload, 1)
    assert result['backend_used'] == 'dsh'
    assert result['run_id'] == 'air-message-1'
    assert calls[0][0] == 'alyx'
    assert calls[0][1]['session_key'] == 'bound-session'
    assert calls[0][2] is persistent._attachments_for_model_direct
    class FailingClient:
        def submit_worker_request(self, *a, **k):
            raise RuntimeError('DSH unavailable')
    monkeypatch.setattr(DshClient, 'from_config', lambda cfg: (FailingClient(), 'alyx'))
    with pytest.raises(RuntimeError, match='DSH unavailable'):
        persistent.generate_reply_via_persistent_session(payload, 1)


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
            'check_on_failure': True,
            'failure_threshold': 2,
        },
        'fallback_to_default_session': True,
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


def test_direct_worker_preserves_safety_verdict_for_meme_plugin(monkeypatch, tmp_path):
    from plugins.meme_learning import runtime as meme

    raw = {
        'reply': '收到', 'canonical_safety_verdict': 'hate',
        'meme_learning': {'proposals': [{
            'kind': 'hot_meme', 'decision': 'LEARN', 'expression_rule': '轻量反转语气',
            'usage_context': '抽象语气', 'safety_classification': 'safe',
        }]},
    }
    _patch_backend(monkeypatch, lambda *_args: {'ok': True, 'reply': raw})
    monkeypatch.setattr(persistent, '_enqueue_memory_build_from_metadata', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(persistent, '_log', lambda *_args, **_kwargs: None)
    result = persistent.generate_reply_via_persistent_session(_payload(), 1)
    metadata = result['metadata']
    assert metadata['canonical_safety_verdict'] == 'hate'
    observed = meme.observe_qqma_metadata(metadata, group_id='10002', user_id='10001', message_id='123456',
                                         text='普通消息', state_dir=tmp_path, config={'scope': {'default': 'enabled'}})
    assert observed == {'written': False, 'reason': 'safety_verdict_rejected'}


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

    def cfg_with_custom_session():
        cfg = _cfg()
        cfg['per_conversation_session'] = True
        return cfg

    monkeypatch.setattr(persistent, '_cfg', cfg_with_custom_session)
    monkeypatch.setattr(persistent, '_session_key_for_conversation', lambda *args, **kwargs: 'custom-session-for-retry-test')
    monkeypatch.setattr(persistent, '_is_unavailable_bound_session_error', lambda *args, **kwargs: (True, 'missing'))
    rebind_calls = []
    monkeypatch.setattr(
        persistent,
        '_replace_unavailable_conversation_session',
        lambda *args, **kwargs: (rebind_calls.append(args) or ('rebound-session', True)),
    )
    result = model_backend.generate_reply(_payload(), 1)

    assert len(calls) == 2
    assert rebind_calls == []
    assert all(request['system_presence_enabled'] is False for request in calls)
    assert all(request['session_key'] == 'custom-session-for-retry-test' for request in calls)
    assert result['reply_suppressed'] is True
    assert result['error_type'] == 'transport_error'
    assert 'ECONNREFUSED' in result['error_message']


def test_weekly_analyzer_payload_disables_configured_subprocess_fallback(monkeypatch):
    server_calls = []
    subprocess_calls = []

    def worker(request_payload, worker_url):
        server_calls.append(request_payload)
        raise ConnectionRefusedError(111, 'connect ECONNREFUSED 127.0.0.1:18789')

    _patch_backend(monkeypatch, worker)
    cfg = _cfg()
    cfg['fallback_to_subprocess_worker'] = True
    monkeypatch.setattr(persistent, '_cfg', lambda: cfg)
    monkeypatch.setattr(
        persistent,
        '_run_subprocess_worker',
        lambda request_payload: subprocess_calls.append(request_payload) or {
            'ok': True,
            'reply_suppressed': True,
            'run_id': 'unexpected-subprocess-fallback',
        },
    )
    payload = weekly._weekly_analyzer_payload(
        section='topics',
        content='weekly analyzer test',
        group_id='1072756612',
        structured={'week_id': '2026-W39'},
        memory_window={},
        session_key='weekly-analyzer-test-session',
    )

    result = model_backend.generate_reply(payload, 1)

    assert payload['disable_subprocess_worker_fallback'] is True
    assert len(server_calls) == 2
    assert subprocess_calls == []
    assert result['reply_suppressed'] is True
    assert result['error_type'] == 'transport_error'


def test_non_weekly_request_keeps_configured_subprocess_fallback(monkeypatch):
    server_calls = []
    subprocess_calls = []

    def worker(request_payload, worker_url):
        server_calls.append(request_payload)
        raise ConnectionRefusedError(111, 'connect ECONNREFUSED 127.0.0.1:18789')

    _patch_backend(monkeypatch, worker)
    cfg = _cfg()
    cfg['fallback_to_subprocess_worker'] = True
    monkeypatch.setattr(persistent, '_cfg', lambda: cfg)
    monkeypatch.setattr(
        persistent,
        '_run_subprocess_worker',
        lambda request_payload: subprocess_calls.append(request_payload) or {
            'ok': True,
            'reply_suppressed': True,
            'run_id': 'ordinary-subprocess-fallback',
        },
    )

    result = persistent.generate_reply_via_persistent_session(_payload(), 1)

    assert len(server_calls) == 1
    assert len(subprocess_calls) == 1
    assert result['run_id'] == 'ordinary-subprocess-fallback'


@pytest.mark.parametrize('error_type', ['contract_error', 'business_error'])
def test_typed_non_transport_error_with_refused_text_is_not_retried(monkeypatch, error_type):
    calls = []

    def worker(request_payload, worker_url):
        calls.append(request_payload)
        error = RuntimeError(f'{error_type} rejected request: ECONNREFUSED is not a retryable transport failure')
        error.error_type = error_type
        raise error

    _patch_backend(monkeypatch, worker)
    result = model_backend.generate_reply(_payload(), 1)

    assert len(calls) == 1
    assert calls[0]['system_presence_enabled'] is False
    assert result['reply_suppressed'] is True
    assert result['error_type'] == error_type
    assert 'ECONNREFUSED' in result['error_message']


@pytest.mark.parametrize('error_type', ['contract_error', 'business_error'])
def test_typed_non_transport_error_with_fallback_enabled_is_not_subprocessed(monkeypatch, error_type):
    server_calls = []
    subprocess_calls = []

    def worker(request_payload, worker_url):
        server_calls.append(request_payload)
        error = RuntimeError(f'{error_type} rejected request: ECONNREFUSED is not a retryable transport failure')
        error.error_type = error_type
        raise error

    _patch_backend(monkeypatch, worker)
    cfg = _cfg()
    cfg['fallback_to_subprocess_worker'] = True
    cfg['per_conversation_session'] = True
    monkeypatch.setattr(persistent, '_cfg', lambda: cfg)
    monkeypatch.setattr(persistent, '_session_key_for_conversation', lambda *args, **kwargs: 'custom-session-for-contract-test')
    monkeypatch.setattr(persistent, '_is_unavailable_bound_session_error', lambda *args, **kwargs: (True, 'missing'))
    rebind_calls = []
    monkeypatch.setattr(
        persistent,
        '_replace_unavailable_conversation_session',
        lambda *args, **kwargs: (rebind_calls.append(args) or ('rebound-session', True)),
    )
    monkeypatch.setattr(
        persistent,
        '_run_subprocess_worker',
        lambda request_payload: subprocess_calls.append(request_payload) or {
            'ok': True,
            'reply_suppressed': True,
            'run_id': 'unexpected-subprocess-fallback',
        },
    )

    result = model_backend.generate_reply(_payload(), 1)

    assert len(server_calls) == 1
    assert subprocess_calls == []
    assert rebind_calls == []
    assert result['reply_suppressed'] is True
    assert result['error_type'] == error_type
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
    typed_contract = RuntimeError('contract validation failed: ECONNREFUSED appears in business text')
    typed_contract.error_type = 'contract_error'
    assert persistent._is_transient_connection_error(typed_contract) == (False, '')
