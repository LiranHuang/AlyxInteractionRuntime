import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

from alyx_interaction_runtime.app import qqma_session_routes as routes
from alyx_interaction_runtime.app import openclaw_persistent_backend as backend


def test_route_activation_listener_and_expiry():
    old_routes_path = routes.ROUTES_PATH
    old_turns_path = routes.TURNS_PATH
    with tempfile.TemporaryDirectory() as td:
        routes.ROUTES_PATH = Path(td) / 'routes.json'
        routes.TURNS_PATH = Path(td) / 'turns.json'
        try:
            private_session = routes.session_key_for_route('private:10001')
            default_session = routes.session_key_for_route('private:10002')
            routes.upsert_route(scene='private', group_id='', user_id='10001', session_id=private_session)
            assert routes.active_routes() == []

            active = routes.activate_route_polling(
                scene='private',
                group_id='',
                user_id='10001',
                session_id=private_session,
                run_id='run-1',
                timeout_ms=60_000,
            )
            assert active['qqma_poll_active'] is True
            assert active['qqma_poll_state'] == 'pending'
            assert active['qqma_typing_until_ms'] > active['qqma_last_submit_ms']
            assert active['qqma_final_delivery_by_run']['run-1']['status'] == 'pending'
            assert routes.active_routes()[0]['route_key'] == 'private:10001'

            default_active = routes.activate_route_polling(
                scene='private',
                group_id='',
                user_id='10002',
                session_id=default_session,
                run_id='run-default',
            )
            default_pending_delta = default_active['qqma_poll_until_ms'] - default_active['qqma_last_submit_ms']
            assert 3_599_000 <= default_pending_delta <= 3_601_000
            assert default_active['qqma_response_session_id'] == default_session
            assert default_active['qqma_response_group_id'] == ''
            assert default_active['qqma_response_user_id'] == '10002'

            routes.extend_route_observe_window('private:10001', observe_ms=30_000)
            pending = next(r for r in routes.active_routes() if r['route_key'] == 'private:10001')
            assert pending['qqma_poll_state'] == 'pending'
            assert pending['active_run_ids'] == ['run-1']

            data = routes._read_json(routes.ROUTES_PATH)
            data['private:10001']['qqma_observe_until_ms'] = 1
            routes._write_json(routes.ROUTES_PATH, data)
            still_active = next(r for r in routes.active_routes() if r['route_key'] == 'private:10001')
            assert still_active['route_key'] == 'private:10001'
            assert still_active['active_run_ids'] == ['run-1']

            data = routes._read_json(routes.ROUTES_PATH)
            data['private:10001']['qqma_poll_until_ms'] = 1
            data['private:10002']['qqma_poll_until_ms'] = 1
            routes._write_json(routes.ROUTES_PATH, data)
            assert routes.active_routes() == []
            cleaned = routes._read_json(routes.ROUTES_PATH)['private:10001']
            assert cleaned['qqma_poll_active'] is False
            assert cleaned['qqma_poll_state'] == 'idle'

            active = routes.activate_route_polling(
                scene='private',
                group_id='',
                user_id='10001',
                session_id='sess-private',
                run_id='run-2',
                timeout_ms=60_000,
            )
            assert active['active_run_ids'] == ['run-2']
            routes.complete_route_runs('private:10001', ['run-2'])
            completed = routes._read_json(routes.ROUTES_PATH)['private:10001']
            assert completed['active_run_ids'] == []
            assert completed['qqma_final_delivery_by_run']['run-2']['status'] == 'final_delivered'
            assert completed['qqma_poll_until_ms'] == 0
            assert completed['qqma_typing_until_ms'] == 0
            assert completed['qqma_poll_active'] is False
            assert completed['qqma_poll_state'] == 'idle'

            routes.extend_route_observe_window('private:10001')
            still_idle = routes._read_json(routes.ROUTES_PATH)['private:10001']
            assert still_idle['qqma_poll_active'] is False
            assert still_idle['qqma_poll_state'] == 'idle'
            assert routes.active_routes() == []
        finally:
            routes.ROUTES_PATH = old_routes_path
            routes.TURNS_PATH = old_turns_path


def test_record_turn_persists_own_run_id_for_runless_output_correlation():
    old_turns_path = routes.TURNS_PATH
    with tempfile.TemporaryDirectory() as td:
        routes.TURNS_PATH = Path(td) / 'turns.json'
        try:
            routes.record_turn(
                run_id='run-1',
                session_id='sess-private',
                scene='private',
                group_id='',
                user_id='534612161',
                lane='recharge',
            )
            turn = routes.turn_for_run('run-1')
            assert turn['run_id'] == 'run-1'
            assert turn['session_id'] == 'sess-private'
            assert turn['speaker_user_id'] == '534612161'
            assert turn['lane'] == 'recharge'
        finally:
            routes.TURNS_PATH = old_turns_path


def test_submit_only_tool_request_survives_turn_correlation_write_failure():
    old_cfg = backend._cfg
    old_run_server_worker = backend._run_server_worker
    old_record_turn = backend.record_turn
    old_pin = backend._pin_configured_group_session_model
    try:
        backend._cfg = lambda: {
            'worker_mode': 'server',
            'worker_url': f'http://127.0.0.1:{18_000 + 916}',
            'fallback_to_subprocess_worker': False,
        }
        backend._pin_configured_group_session_model = lambda session_key, group_id, lane, cfg, **kwargs: None
        backend._run_server_worker = lambda request_payload, worker_url: {
            'reply': '',
            'reply_suppressed': True,
            'run_id': 'run-weekly-topics',
            'backend_used': 'persistent_node_worker',
        }
        backend.record_turn = lambda **kwargs: (_ for _ in ()).throw(PermissionError('[WinError 5] access denied'))

        result = backend.generate_reply_via_persistent_session({
            'task_type': 'weekly_report_topics_analyzer',
            'persistent_session_key': 'agent:qqmanageragent:weekly-report:analyzer:v3:2026-w35:topics:test',
            'persistent_submit_only': True,
            'disable_route_polling': True,
            'group': {'group_id': '469117293'},
            'user': {'user_id': '534612161'},
            'content': 'analyze topics',
        }, 300)

        assert result['reply_suppressed'] is True
        assert result['reason'] == 'submitted_to_qqma_session'
        assert result['session_key'].endswith(':topics:test')
        assert result['run_id'] == 'run-weekly-topics'

        try:
            backend.generate_reply_via_persistent_session({
                'task_type': 'chat',
                'persistent_session_key': 'agent:qqmanageragent:test',
                'persistent_submit_only': True,
                'disable_route_polling': False,
                'group': {'group_id': '469117293'},
                'user': {'user_id': '534612161'},
                'content': 'hello',
            }, 30)
            raised = False
        except PermissionError:
            raised = True
        assert raised is True
    finally:
        backend._cfg = old_cfg
        backend._run_server_worker = old_run_server_worker
        backend.record_turn = old_record_turn
        backend._pin_configured_group_session_model = old_pin


def test_expired_private_pending_route_is_claimed_for_failure_notice():
    old_routes_path = routes.ROUTES_PATH
    with tempfile.TemporaryDirectory() as td:
        routes.ROUTES_PATH = Path(td) / 'routes.json'
        try:
            routes.activate_route_polling(
                scene='private',
                group_id='',
                user_id='10001',
                session_id='sess-private',
                run_id='run-expired',
                timeout_ms=60_000,
            )
            data = routes._read_json(routes.ROUTES_PATH)
            data['private:10001']['qqma_poll_until_ms'] = 1
            routes._write_json(routes.ROUTES_PATH, data)

            expired = routes.expire_pending_routes_without_final(now_ms=2)
            assert len(expired) == 1
            assert expired[0]['route_key'] == 'private:10001'
            assert expired[0]['active_run_ids'] == ['run-expired']
            cleaned = routes._read_json(routes.ROUTES_PATH)['private:10001']
            assert cleaned['qqma_poll_active'] is False
            assert cleaned['qqma_poll_state'] == 'idle'
            assert cleaned['active_run_ids'] == []
            assert cleaned['qqma_final_delivery_by_run']['run-expired']['status'] == 'expired_without_final'
            assert routes.expire_pending_routes_without_final(now_ms=2) == []
        finally:
            routes.ROUTES_PATH = old_routes_path


def test_per_run_deadline_expiry_keeps_newer_pending_run_active():
    old_routes_path = routes.ROUTES_PATH
    with tempfile.TemporaryDirectory() as td:
        routes.ROUTES_PATH = Path(td) / 'routes.json'
        try:
            routes.activate_route_polling(
                scene='group',
                group_id='123',
                user_id='456',
                session_id='sess-group',
                run_id='run-old',
                timeout_ms=60_000,
            )
            routes.activate_route_polling(
                scene='group',
                group_id='123',
                user_id='789',
                session_id='sess-group',
                run_id='run-new',
                timeout_ms=60_000,
            )
            data = routes._read_json(routes.ROUTES_PATH)
            route = data['group:123']
            route['qqma_poll_until_ms'] = 10_000
            route['qqma_final_delivery_by_run']['run-old']['deadline_ms'] = 2
            route['qqma_final_delivery_by_run']['run-new']['deadline_ms'] = 9_000
            routes._write_json(routes.ROUTES_PATH, data)

            assert routes.expire_pending_routes_without_final(now_ms=3) == []
            cleaned = routes._read_json(routes.ROUTES_PATH)['group:123']
            assert cleaned['qqma_poll_active'] is True
            assert cleaned['qqma_poll_state'] == 'pending'
            assert cleaned['active_run_ids'] == ['run-new']
            assert cleaned['qqma_final_delivery_by_run']['run-old']['status'] == 'expired_without_final'
            assert cleaned['qqma_final_delivery_by_run']['run-new']['status'] == 'pending'
        finally:
            routes.ROUTES_PATH = old_routes_path


def test_bound_group_route_stops_listening_after_its_last_run_deadline():
    old_routes_path = routes.ROUTES_PATH
    with tempfile.TemporaryDirectory() as td:
        routes.ROUTES_PATH = Path(td) / 'routes.json'
        try:
            group_session = routes.session_key_for_route('group:123')
            routes.activate_route_polling(
                scene='group',
                group_id='123',
                user_id='456',
                session_id=group_session,
                run_id='run-delayed',
                timeout_ms=60_000,
            )
            data = routes._read_json(routes.ROUTES_PATH)
            data['group:123']['qqma_poll_until_ms'] = 1
            data['group:123']['qqma_final_delivery_by_run']['run-delayed']['deadline_ms'] = 1
            routes._write_json(routes.ROUTES_PATH, data)

            expired = routes.expire_pending_routes_without_final(now_ms=2)
            assert [item['route_key'] for item in expired] == ['group:123']
            retained = routes._read_json(routes.ROUTES_PATH)['group:123']
            assert retained['active_run_ids'] == []
            assert retained['qqma_poll_active'] is False
            assert retained['qqma_poll_state'] == 'idle'
            assert retained['qqma_final_delivery_by_run']['run-delayed']['status'] == 'expired_without_final'
            assert routes.active_routes() == []
        finally:
            routes.ROUTES_PATH = old_routes_path


def test_group_submit_failure_does_not_create_runless_listener():
    old_routes_path = routes.ROUTES_PATH
    old_cfg = backend._cfg
    old_run_worker = backend._run_subprocess_worker
    old_pin = backend._pin_configured_group_session_model
    with tempfile.TemporaryDirectory() as td:
        routes.ROUTES_PATH = Path(td) / 'routes.json'
        try:
            group_session = routes.session_key_for_route('group:123')
            backend._cfg = lambda: {'worker_mode': 'subprocess', 'retry_on_transient_error': False}
            backend._pin_configured_group_session_model = lambda session_key, group_id, lane, cfg, **kwargs: None
            backend._run_subprocess_worker = lambda request_payload: (_ for _ in ()).throw(RuntimeError('gateway request timeout for agent'))
            try:
                backend.generate_reply_via_persistent_session({
                    'persistent_session_key': group_session,
                    'persistent_submit_only': True,
                    'group': {'group_id': '123'},
                    'user': {'user_id': '456'},
                    'content': 'delivery recovery probe',
                }, 75)
            except RuntimeError:
                pass
            else:
                raise AssertionError('the simulated Gateway submit failure must propagate')

            assert routes.active_routes() == []
            assert 'group:123' not in routes._read_json(routes.ROUTES_PATH)
        finally:
            routes.ROUTES_PATH = old_routes_path
            backend._cfg = old_cfg
            backend._run_subprocess_worker = old_run_worker
            backend._pin_configured_group_session_model = old_pin


def test_short_overlapping_run_does_not_shorten_existing_long_delivery_window():
    old_routes_path = routes.ROUTES_PATH
    with tempfile.TemporaryDirectory() as td:
        routes.ROUTES_PATH = Path(td) / 'routes.json'
        try:
            with patch.object(routes.time, 'time', return_value=1_000.0):
                long_route = routes.activate_route_polling(
                    scene='group',
                    group_id='123',
                    user_id='456',
                    session_id='sess-group',
                    run_id='run-long',
                    timeout_ms=3_600_000,
                )
            long_deadline = long_route['qqma_final_delivery_by_run']['run-long']['deadline_ms']

            with patch.object(routes.time, 'time', return_value=1_100.0):
                overlapping = routes.activate_route_polling(
                    scene='group',
                    group_id='123',
                    user_id='',
                    session_id='sess-group',
                    run_id='run-short',
                    timeout_ms=75_000,
                )

            short_deadline = overlapping['qqma_final_delivery_by_run']['run-short']['deadline_ms']
            assert short_deadline < long_deadline
            assert overlapping['qqma_poll_until_ms'] == long_deadline
            assert overlapping['active_run_ids'] == ['run-long', 'run-short']

            assert routes.expire_pending_routes_without_final(now_ms=short_deadline + 1) == []
            preserved = routes._read_json(routes.ROUTES_PATH)['group:123']
            assert preserved['qqma_poll_active'] is True
            assert preserved['qqma_poll_state'] == 'pending'
            assert preserved['active_run_ids'] == ['run-long']
            assert preserved['qqma_final_delivery_by_run']['run-short']['status'] == 'expired_without_final'
            assert preserved['qqma_final_delivery_by_run']['run-long']['status'] == 'pending'
        finally:
            routes.ROUTES_PATH = old_routes_path


def test_interim_delivery_does_not_complete_required_final_state():
    old_routes_path = routes.ROUTES_PATH
    with tempfile.TemporaryDirectory() as td:
        routes.ROUTES_PATH = Path(td) / 'routes.json'
        try:
            group_session = routes.session_key_for_route('group:123')
            routes.activate_route_polling(
                scene='group',
                group_id='123',
                user_id='456',
                session_id=group_session,
                run_id='run-long',
                timeout_ms=60_000,
            )
            assert routes.claim_route_interim_delivery('group:123', 'run-long', 'out-interim')
            interim = routes._read_json(routes.ROUTES_PATH)['group:123']
            assert interim['active_run_ids'] == ['run-long']
            assert interim['qqma_final_delivery_by_run']['run-long']['status'] == 'interim_delivered'
            assert routes.active_routes()[0]['active_run_ids'] == ['run-long']

            routes.mark_route_run_terminal('group:123', ['run-long'], status='final_delivered', output_id='out-final')
            routes.complete_route_runs('group:123', ['run-long'])
            terminal = routes._read_json(routes.ROUTES_PATH)['group:123']
            assert terminal['active_run_ids'] == []
            assert terminal['qqma_final_delivery_by_run']['run-long']['status'] == 'final_delivered'
            assert terminal['qqma_final_delivery_by_run']['run-long']['terminal_output_id'] == 'out-final'
        finally:
            routes.ROUTES_PATH = old_routes_path


def test_main_route_requires_bound_session_and_group_window():
    old_routes_path = routes.ROUTES_PATH
    with tempfile.TemporaryDirectory() as td:
        routes.ROUTES_PATH = Path(td) / 'routes.json'
        try:
            group_session = routes.session_key_for_route('group:123')
            active = routes.activate_route_polling(
                scene='group',
                group_id='123',
                user_id='456',
                session_id=group_session,
                run_id='run-1',
                timeout_ms=60_000,
            )
            assert active['qqma_response_session_id'] == group_session
            assert active['qqma_response_group_id'] == '123'
            assert active['qqma_response_user_id'] == ''
            assert routes.active_routes()[0]['route_key'] == 'group:123'

            data = routes._read_json(routes.ROUTES_PATH)
            data['group:123']['session_id'] = 'other-session'
            routes._write_json(routes.ROUTES_PATH, data)
            assert routes.active_routes() == []

            active = routes.activate_route_polling(
                scene='group',
                group_id='123',
                user_id='456',
                session_id=group_session,
                run_id='run-2',
                timeout_ms=60_000,
            )
            assert active['route_key'] == 'group:123'
            data = routes._read_json(routes.ROUTES_PATH)
            data['group:123']['group_id'] = '999'
            routes._write_json(routes.ROUTES_PATH, data)
            assert routes.active_routes() == []
        finally:
            routes.ROUTES_PATH = old_routes_path


def test_legacy_observed_route_is_not_a_live_listener():
    old_routes_path = routes.ROUTES_PATH
    with tempfile.TemporaryDirectory() as td:
        routes.ROUTES_PATH = Path(td) / 'routes.json'
        try:
            group_session = routes.session_key_for_route('group:123')
            route = routes.upsert_route(
                scene='group',
                group_id='123',
                user_id='456',
                session_id=group_session,
                lane='observed_456',
            )
            data = routes._read_json(routes.ROUTES_PATH)
            data[route['route_key']].update({
                'qqma_poll_active': True,
                'qqma_poll_state': 'observing',
                'qqma_poll_until_ms': 1,
                'qqma_observe_until_ms': 9_999_999_999_999,
            })
            routes._write_json(routes.ROUTES_PATH, data)
            assert routes.active_routes() == []
        finally:
            routes.ROUTES_PATH = old_routes_path































































def test_polling_audit_cleanup_removes_only_expired_polling_events():
    from alyx_interaction_runtime.app import audit_logger
    import json
    import tempfile
    import time
    from pathlib import Path

    old_path = audit_logger.AUDIT_PATH
    old_lock_path = audit_logger._AUDIT_PROCESS_LOCK_PATH
    now_ms = int(time.time() * 1000)
    with tempfile.TemporaryDirectory() as td:
        audit_logger.AUDIT_PATH = Path(td) / 'audit.jsonl'
        audit_logger._AUDIT_PROCESS_LOCK_PATH = Path(td) / 'audit.jsonl.lock'
        entries = [
            {'event_type': 'qqma_mirror_no_active_routes', 'timestamp_ms': now_ms - 90_000_000, 'payload': {}},
            {'event_type': 'qqma_mirror_no_active_routes', 'timestamp_ms': now_ms, 'payload': {}},
            {'event_type': 'inbound_snowluma_raw', 'timestamp_ms': now_ms - 90_000_000, 'payload': {'keep': True}},
            {'event_type': 'qqma_mirror_no_active_routes', 'payload': {'legacy': True}},
        ]
        audit_logger.AUDIT_PATH.write_text('\n'.join(json.dumps(e) for e in entries) + '\n', encoding='utf-8')
        try:
            result = audit_logger.cleanup_audit_events({'qqma_mirror_no_active_routes'}, retention_seconds=86_400, drop_legacy_without_timestamp=True)
            remaining = [json.loads(line) for line in audit_logger.AUDIT_PATH.read_text(encoding='utf-8').splitlines()]
        finally:
            audit_logger.AUDIT_PATH = old_path
            audit_logger._AUDIT_PROCESS_LOCK_PATH = old_lock_path
    assert result['removed'] == 2
    assert [e['event_type'] for e in remaining].count('qqma_mirror_no_active_routes') == 1
    assert any(e['event_type'] == 'inbound_snowluma_raw' for e in remaining)
