#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient
from app.adapters.snowluma_inbound import SNOWLUMA_STALE_REPLAY_MAX_AGE_SECONDS

ROOT = Path(__file__).resolve().parents[1]
SERVICE_ROOT = ROOT / 'alyx_interaction_runtime'
for path in (str(ROOT), str(SERVICE_ROOT)):
    while path in sys.path:
        sys.path.remove(path)
sys.path.insert(0, str(SERVICE_ROOT))
sys.path.insert(0, str(ROOT))


def _load_main():
    module_name = 'alyx_app_main_for_snowluma_stale_replay_test'
    spec = importlib.util.spec_from_file_location(module_name, ROOT / 'app' / 'main.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def test_snowluma_stale_replay_message_is_ignored_before_routing() -> None:
    main = _load_main()
    logs: list[tuple[str, dict]] = []
    old_audit = main.audit
    old_auth_enabled = main.QQ_ADAPTER_RUNTIME.auth.enabled
    old_validate = main.QQ_ADAPTER_RUNTIME.validate_inbound_account
    old_load = main.load_runtime_config
    try:
        main.audit = lambda event_type, payload=None, **kwargs: logs.append((str(event_type), dict(payload or kwargs or {})))
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False)
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(lambda self_id: (True, '', {'generation': 7}))
        main.load_runtime_config = lambda: {
            'acl': {'allowed_groups': ['469117293']},
            'groups': {'registry': {'469117293': {'enabled': True, 'features': {'chat': True}}}},
        }
        response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json={
            'post_type': 'message',
            'message_type': 'group',
            'self_id': '2267236706',
            'group_id': '469117293',
            'user_id': '534612161',
            'message_id': 'stale-replay-mid',
            'time': int(time.time()) - SNOWLUMA_STALE_REPLAY_MAX_AGE_SECONDS - 30,
            'raw_message': '@Alyx A团进度',
            'message': [
                {'type': 'at', 'data': {'qq': '2267236706'}},
                {'type': 'text', 'data': {'text': ' A团进度'}},
            ],
        })
        assert response.status_code == 200, response.text
        assert response.json() == {'accepted': True, 'ignored': True, 'reason': 'snowluma_stale_replay'}
        event_types = [event_type for event_type, _payload in logs]
        assert 'inbound_snowluma_stale_replay_ignored' in event_types, event_types
        assert 'inbound_snowluma_raw' not in event_types, event_types
        assert 'inbound_snowluma_envelope' not in event_types, event_types
    finally:
        main.audit = old_audit
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(old_auth_enabled)
        main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_inbound_account_validator(old_validate)
        main.load_runtime_config = old_load


def test_snowluma_fresh_message_is_not_stale_replay() -> None:
    main = _load_main()
    from app.snowluma_replay_guard import is_stale_replay_message

    assert is_stale_replay_message({
        'post_type': 'message',
        'time': 1000,
    }, now=1000 + SNOWLUMA_STALE_REPLAY_MAX_AGE_SECONDS - 1,
       max_age_seconds=SNOWLUMA_STALE_REPLAY_MAX_AGE_SECONDS) is False


def test_snowluma_replay_guard_boundaries_and_invalid_times() -> None:
    from app.snowluma_replay_guard import event_time_seconds, is_stale_replay_message, stale_replay_age_seconds

    message = {'post_type': 'message', 'time': 1000}
    assert stale_replay_age_seconds(message, now=1300) == 300
    assert is_stale_replay_message(message, now=1299, max_age_seconds=300) is False
    assert is_stale_replay_message(message, now=1300, max_age_seconds=300) is False
    assert is_stale_replay_message(message, now=1301, max_age_seconds=300) is True
    for value in (None, '', 'not-a-timestamp', 0, -1):
        body = {'post_type': 'message', 'time': value}
        assert event_time_seconds(body) is None
        assert is_stale_replay_message(body, now=1301, max_age_seconds=300) is False
    assert is_stale_replay_message({'post_type': 'notice', 'time': 1000}, now=1301, max_age_seconds=300) is False


def test_provider_admission_keeps_input_immutable_and_owns_rejection() -> None:
    from app.adapters.snowluma_inbound import admit_snowluma_inbound

    source = {'post_type': 'message', 'self_id': '2267236706', 'message_id': 'immutable-mid'}
    admitted = admit_snowluma_inbound(
        source,
        requested_transport='snowluma',
        effective_runtime='snowluma',
        validate_inbound_account=lambda _self_id: (True, '', {'generation': 8}),
    )
    assert admitted.outcome == 'accepted'
    assert admitted.account_generation == 8
    assert source == {'post_type': 'message', 'self_id': '2267236706', 'message_id': 'immutable-mid'}
    assert admitted.event and admitted.event['_alyx_snowluma_account_generation'] == 8

    rejected = admit_snowluma_inbound(
        source,
        requested_transport='unsupported',
        effective_runtime='snowluma',
        validate_inbound_account=lambda _self_id: (_ for _ in ()).throw(AssertionError('must not validate')),
    )
    assert rejected.outcome == 'rejected'
    assert rejected.reason == 'invalid_transport'


def test_main_delegates_to_pure_replay_guard() -> None:
    main_source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    guard_source = (ROOT / 'app' / 'snowluma_replay_guard.py').read_text(encoding='utf-8')
    inbound_source = (ROOT / 'app' / 'adapters' / 'snowluma_inbound.py').read_text(encoding='utf-8')
    for legacy_definition in (
        'def _snowluma_event_time_seconds',
        'def _snowluma_stale_replay_age_seconds',
        'def _is_snowluma_stale_replay_message',
    ):
        assert legacy_definition not in main_source
    assert 'snowluma_replay_guard' not in main_source
    assert 'from app.snowluma_replay_guard import is_stale_replay_message, stale_replay_age_seconds' in inbound_source
    assert 'app.main' not in guard_source
    assert 'router' not in guard_source
    assert 'plugin' not in guard_source


def test_snowluma_envelope_preserves_original_event_time() -> None:
    from app.adapters.snowluma_inbound import normalize_snowluma_event

    envelope = normalize_snowluma_event({
        'post_type': 'message',
        'message_type': 'private',
        'self_id': '2267236706',
        'user_id': '534612161',
        'message_id': 'event-time-mid',
        'time': 1788195000,
        'message': 'ping',
    }, 'qq_private_default')
    assert envelope['metadata']['snowluma_event_time'] == 1788195000


if __name__ == '__main__':
    test_snowluma_stale_replay_message_is_ignored_before_routing()
    test_snowluma_fresh_message_is_not_stale_replay()
    test_snowluma_replay_guard_boundaries_and_invalid_times()
    test_provider_admission_keeps_input_immutable_and_owns_rejection()
    test_main_delegates_to_pure_replay_guard()
    test_snowluma_envelope_preserves_original_event_time()
    print('OK: snowluma stale replay guard verified')
