import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

from qq_agent_service.app import qqma_session_mirror as mirror
from qq_agent_service.app import qqma_session_routes as routes
from qq_agent_service.app import openclaw_persistent_backend as backend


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
            'worker_url': 'http://127.0.0.1:18916',
            'fallback_to_subprocess_worker': False,
        }
        backend._pin_configured_group_session_model = lambda session_key, group_id, lane, cfg: None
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
            backend._pin_configured_group_session_model = lambda session_key, group_id, lane, cfg: None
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
            stored = routes._read_json(routes.ROUTES_PATH)['group:123']
            assert stored['qqma_poll_active'] is False
            assert stored['qqma_poll_state'] == 'idle'
            assert stored['active_run_ids'] == []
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


def test_mirror_polls_multiple_routes_with_worker_limit():
    old_active = mirror.active_routes
    old_expire = mirror.expire_pending_routes_without_final
    old_post = mirror._post_json
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    old_extend = mirror.extend_route_observe_window
    old_typing = mirror._send_private_typing_status
    calls = []
    routes_in = [
        {'route_key': 'private:1', 'session_id': 'sess-1', 'scene': 'private', 'user_id': '1'},
        {'route_key': 'private:2', 'session_id': 'sess-2', 'scene': 'private', 'user_id': '2'},
    ]
    try:
        mirror.active_routes = lambda: routes_in
        mirror.expire_pending_routes_without_final = lambda: []
        def fake_post(_url, payload, **_kwargs):
            calls.append(payload['session_key'])
            assert payload['active_run_ids'] == []
            assert payload['active_run_contexts'] == []
            return {'outputs': [{'id': f"out-{payload['session_key']}", 'timestamp_ms': 10, 'text': 'ok'}]}
        mirror._post_json = fake_post
        mirror.send_private_reply = lambda *a, **k: {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        mirror.extend_route_observe_window = lambda *a, **k: None
        mirror._send_private_typing_status = lambda *a, **k: True
        assert mirror.scan_once(worker_url='http://worker', max_workers=2) == 2
    finally:
        mirror.active_routes = old_active
        mirror.expire_pending_routes_without_final = old_expire
        mirror._post_json = old_post
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.extend_route_observe_window = old_extend
        mirror._send_private_typing_status = old_typing
    assert sorted(calls) == ['sess-1', 'sess-2']


def test_mirror_default_scan_uses_single_worker():
    old_scan_route = mirror._scan_route
    old_executor = mirror.concurrent.futures.ThreadPoolExecutor
    calls = []
    routes_in = [
        {'route_key': 'private:1', 'session_id': 'sess-1', 'scene': 'private', 'user_id': '1'},
        {'route_key': 'private:2', 'session_id': 'sess-2', 'scene': 'private', 'user_id': '2'},
        {'route_key': 'private:3', 'session_id': 'sess-3', 'scene': 'private', 'user_id': '3'},
    ]

    class FailingExecutor:
        def __init__(self, *_args, **_kwargs):
            raise AssertionError('default mirror scan must not create parallel route workers')

    try:
        mirror.concurrent.futures.ThreadPoolExecutor = FailingExecutor

        def fake_scan_route(route, **_kwargs):
            calls.append(route['session_id'])
            return 1

        mirror._scan_route = fake_scan_route
        assert mirror.scan_once(worker_url='http://worker', routes=routes_in, poll_states=frozenset({'pending'})) == 3
    finally:
        mirror._scan_route = old_scan_route
        mirror.concurrent.futures.ThreadPoolExecutor = old_executor
    assert calls == ['sess-1', 'sess-2', 'sess-3']


def test_mirror_mentions_json_user_id_when_reply_has_no_qq_at():
    mention_ids = mirror._mention_user_ids(
        {'text': '你好呀喵'},
        {'scene': 'group', 'group_id': '1138387946', 'user_id': '534612161'},
        {'user_id': '534612161', 'mention_user_ids': ['1677023143']},
        {'task_type': 'chat'},
    )
    assert mention_ids == ['534612161']


def test_mirror_reply_text_qq_at_takes_priority_over_json_user_id():
    mention_ids = mirror._mention_user_ids(
        {'text': '{"user_id":"534612161","reply":"@1677023143 你好呀喵","safety":"ok","reason":""}'},
        {'scene': 'group', 'group_id': '1138387946', 'user_id': '534612161'},
        {'user_id': '534612161'},
        {'task_type': 'chat'},
    )
    assert mention_ids == []


def test_mirror_ignores_structured_mentions_for_proactive_tick():
    mention_ids = mirror._mention_user_ids(
        {'text': 'POKE'},
        {'scene': 'group', 'group_id': '1072756612', 'user_id': '534612161'},
        {'user_id': '534612161', 'mention_user_ids': ['1677023143']},
        {'task_type': 'group_proactive_topic'},
    )
    assert mention_ids == ['534612161']


def test_mirror_advances_cursor_for_unknown_delivery_status():
    old_post = mirror._post_json
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    old_extend = mirror.extend_route_observe_window
    cursor_calls = []
    extend_calls = []
    route = {
        'route_key': 'private:1',
        'session_id': 'sess-1',
        'scene': 'private',
        'user_id': '1',
        'qqma_poll_until_ms': 9_999_999_999_999,
        'last_seen_timestamp_ms': 100,
        'last_seen_output_ids': [],
        'active_run_ids': [],
    }
    try:
        mirror._post_json = lambda *_a, **_k: {'outputs': [{'id': 'out-unknown', 'timestamp_ms': 200, 'text': '图来了'}]}
        mirror.send_private_reply = lambda *a, **k: {'success': False, 'delivery_status': 'unknown', 'delivery_status_unknown': True}
        mirror.update_route_cursor = lambda *a, **k: cursor_calls.append((a, k))
        mirror.extend_route_observe_window = lambda *a, **k: extend_calls.append((a, k))
        assert mirror._scan_route(route, worker_url='http://worker') == 1
    finally:
        mirror._post_json = old_post
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.extend_route_observe_window = old_extend
    assert cursor_calls == [(('private:1',), {'output_id': 'out-unknown', 'timestamp_ms': 200})]
    assert extend_calls == [(('private:1',), {})]


def test_mirror_commits_gateway_history_cursor_after_consumed_batch():
    old_post = mirror._post_json
    old_cursor = mirror.update_route_cursor
    cursor_calls = []
    request_payloads = []
    route = {
        'route_key': 'private:1',
        'session_id': 'sess-1',
        'scene': 'private',
        'user_id': '1',
        'qqma_poll_until_ms': 0,
        'last_seen_timestamp_ms': 100,
        'last_seen_output_ids': [],
        'history_delta_cursor': 'cursor-before',
        'active_run_ids': [],
    }
    try:
        def fake_post(_url, payload, **_kwargs):
            request_payloads.append(payload)
            return {
                'outputs': [],
                'history_kind': 'delta',
                'history_delta_cursor': 'cursor-after',
            }
        mirror._post_json = fake_post
        mirror.update_route_cursor = lambda *a, **k: cursor_calls.append((a, k))
        with patch.object(mirror, 'route_session_binding_matches', return_value=True):
            assert mirror._scan_route(route, worker_url='http://worker') == 0
    finally:
        mirror._post_json = old_post
        mirror.update_route_cursor = old_cursor
    assert request_payloads[0]['history_delta_cursor'] == 'cursor-before'
    assert cursor_calls == [(('private:1',), {
        'history_delta_cursor': 'cursor-after',
        'expected_session_id': 'sess-1',
    })]


def test_mirror_does_not_rewrite_unchanged_gateway_history_cursor():
    old_post = mirror._post_json
    old_cursor = mirror.update_route_cursor
    cursor_calls = []
    route = {
        'route_key': 'private:1',
        'session_id': 'sess-1',
        'scene': 'private',
        'user_id': '1',
        'qqma_poll_until_ms': 0,
        'last_seen_timestamp_ms': 100,
        'last_seen_output_ids': [],
        'history_delta_cursor': 'cursor-current',
        'active_run_ids': [],
    }
    try:
        mirror._post_json = lambda *_a, **_k: {
            'outputs': [],
            'history_kind': 'delta',
            'history_delta_cursor': 'cursor-current',
        }
        mirror.update_route_cursor = lambda *a, **k: cursor_calls.append((a, k))
        with patch.object(mirror, 'route_session_binding_matches', return_value=True):
            assert mirror._scan_route(route, worker_url='http://worker') == 0
    finally:
        mirror._post_json = old_post
        mirror.update_route_cursor = old_cursor
    assert cursor_calls == []


def test_mirror_does_not_commit_gateway_history_cursor_after_send_failure():
    old_post = mirror._post_json
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    cursor_calls = []
    route = {
        'route_key': 'private:1',
        'session_id': 'sess-1',
        'scene': 'private',
        'user_id': '1',
        'qqma_poll_until_ms': 0,
        'last_seen_timestamp_ms': 100,
        'last_seen_output_ids': [],
        'history_delta_cursor': 'cursor-before',
        'active_run_ids': [],
    }
    try:
        mirror._post_json = lambda *_a, **_k: {
            'outputs': [{'id': 'out-failed', 'timestamp_ms': 200, 'text': 'retry me'}],
            'history_kind': 'delta',
            'history_delta_cursor': 'cursor-after',
        }
        mirror.send_private_reply = lambda *a, **k: {'success': False, 'delivery_status': 'failed'}
        mirror.update_route_cursor = lambda *a, **k: cursor_calls.append((a, k))
        with patch.object(mirror, 'route_session_binding_matches', return_value=True):
            assert mirror._scan_route(route, worker_url='http://worker') == 0
    finally:
        mirror._post_json = old_post
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert cursor_calls == []


def test_mirror_clears_stale_gateway_history_cursor_on_reset():
    route = {
        'route_key': 'private:1',
        'session_id': 'sess-1',
        'scene': 'private',
        'user_id': '1',
        'qqma_poll_until_ms': 0,
        'last_seen_timestamp_ms': 100,
        'last_seen_output_ids': [],
        'history_delta_cursor': 'cursor-stale',
        'active_run_ids': [],
    }
    cursor_calls = []
    with (
        patch.object(mirror, '_post_json', return_value={
            'outputs': [],
            'history_kind': 'reset',
            'history_delta_cursor': '',
        }),
        patch.object(mirror, 'route_session_binding_matches', return_value=True),
        patch.object(mirror, 'update_route_cursor', side_effect=lambda *a, **k: cursor_calls.append((a, k))),
    ):
        assert mirror._scan_route(route, worker_url='http://worker') == 0
    assert cursor_calls == [(('private:1',), {
        'history_delta_cursor': '',
        'expected_session_id': 'sess-1',
    })]


def test_mirror_resyncs_after_reset_and_delivers_late_output_once():
    route = {
        'route_key': 'private:1',
        'session_id': 'sess-1',
        'scene': 'private',
        'user_id': '1',
        'qqma_poll_until_ms': 0,
        'last_seen_timestamp_ms': 100,
        'last_seen_output_ids': [],
        'history_delta_cursor': 'cursor-stale',
        'active_run_ids': [],
    }
    responses = iter([
        {'outputs': [], 'history_kind': 'reset', 'history_delta_cursor': ''},
        {
            'outputs': [{'id': 'out-late', 'timestamp_ms': 200, 'text': 'late final'}],
            'history_kind': 'snapshot',
            'history_delta_cursor': 'cursor-fresh',
        },
        {'outputs': [], 'history_kind': 'delta', 'history_delta_cursor': 'cursor-fresh'},
    ])
    sent = []

    def fake_cursor(_route_key, *, output_id='', timestamp_ms=0, history_delta_cursor=None, expected_session_id=''):
        assert expected_session_id in {'', 'sess-1'}
        if output_id and output_id not in route['last_seen_output_ids']:
            route['last_seen_output_ids'].append(output_id)
        if timestamp_ms:
            route['last_seen_timestamp_ms'] = max(route['last_seen_timestamp_ms'], timestamp_ms)
        if history_delta_cursor is not None:
            route['history_delta_cursor'] = history_delta_cursor
        return True

    with (
        patch.object(mirror, '_post_json', side_effect=lambda *_a, **_k: next(responses)),
        patch.object(mirror, 'route_session_binding_matches', return_value=True),
        patch.object(mirror, 'update_route_cursor', side_effect=fake_cursor),
        patch.object(mirror, 'send_private_reply', side_effect=lambda *a, **k: sent.append((a, k)) or {'success': True}),
        patch.object(mirror, 'extend_route_observe_window', return_value=None),
    ):
        assert mirror._scan_route(route, worker_url='http://worker') == 0
        assert route['history_delta_cursor'] == ''
        assert mirror._scan_route(route, worker_url='http://worker') == 1
        assert route['history_delta_cursor'] == 'cursor-fresh'
        assert mirror._scan_route(route, worker_url='http://worker') == 0
    assert len(sent) == 1
    assert sent[0][0][:2] == ('1', 'late final')


def test_mirror_does_not_advance_resynced_cursor_when_delivery_fails():
    route = {
        'route_key': 'private:1',
        'session_id': 'sess-1',
        'scene': 'private',
        'user_id': '1',
        'qqma_poll_until_ms': 0,
        'last_seen_timestamp_ms': 100,
        'last_seen_output_ids': [],
        'history_delta_cursor': '',
        'active_run_ids': [],
    }
    cursor_calls = []
    with (
        patch.object(mirror, '_post_json', return_value={
            'outputs': [{'id': 'out-failed', 'timestamp_ms': 200, 'text': 'retry me'}],
            'history_kind': 'snapshot',
            'history_delta_cursor': 'cursor-fresh',
        }),
        patch.object(mirror, 'route_session_binding_matches', return_value=True),
        patch.object(mirror, 'send_private_reply', return_value={'success': False, 'delivery_status': 'failed'}),
        patch.object(mirror, 'update_route_cursor', side_effect=lambda *a, **k: cursor_calls.append((a, k))),
    ):
        assert mirror._scan_route(route, worker_url='http://worker') == 0
    assert cursor_calls == []


def test_mirror_discards_history_response_after_session_replacement():
    route = {
        'route_key': 'private:1',
        'session_id': 'sess-old',
        'scene': 'private',
        'user_id': '1',
        'qqma_poll_until_ms': 0,
        'last_seen_timestamp_ms': 100,
        'last_seen_output_ids': [],
        'history_delta_cursor': 'cursor-old',
        'active_run_ids': [],
    }
    with (
        patch.object(mirror, '_post_json', return_value={
            'outputs': [{'id': 'out-old', 'timestamp_ms': 200, 'text': 'must not deliver'}],
            'history_kind': 'delta',
            'history_delta_cursor': 'cursor-next',
        }),
        patch.object(mirror, 'route_session_binding_matches', return_value=False),
        patch.object(mirror, 'send_private_reply') as send_reply,
        patch.object(mirror, 'update_route_cursor') as update_cursor,
    ):
        assert mirror._scan_route(route, worker_url='http://worker') == 0
    send_reply.assert_not_called()
    update_cursor.assert_not_called()


def test_mirror_advances_cursor_through_seen_backlog_outputs():
    old_post = mirror._post_json
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    old_extend = mirror.extend_route_observe_window
    cursor_calls = []
    send_calls = []
    route = {
        'route_key': 'private:1',
        'session_id': 'sess-1',
        'scene': 'private',
        'user_id': '1',
        'qqma_poll_until_ms': 9_999_999_999_999,
        'last_seen_timestamp_ms': 100,
        'last_seen_output_ids': ['old-seen-1', 'old-seen-2'],
        'active_run_ids': ['run-1'],
    }
    try:
        mirror._post_json = lambda *_a, **_k: {
            'outputs': [
                {'id': 'old-seen-1', 'timestamp_ms': 200, 'run_id': 'run-old', 'text': 'already handled'},
                {'id': 'old-seen-2', 'timestamp_ms': 300, 'run_id': 'run-old', 'text': 'already handled too'},
            ]
        }
        mirror.send_private_reply = lambda *a, **k: send_calls.append((a, k)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: cursor_calls.append((a, k))
        mirror.extend_route_observe_window = lambda *a, **k: None
        assert mirror._scan_route(route, worker_url='http://worker') == 0
    finally:
        mirror._post_json = old_post
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.extend_route_observe_window = old_extend
    assert send_calls == []
    assert cursor_calls == [
        (('private:1',), {'output_id': 'old-seen-1', 'timestamp_ms': 200}),
        (('private:1',), {'output_id': 'old-seen-2', 'timestamp_ms': 300}),
    ]


def test_mirror_suppresses_nonactive_run_backlog_final_output():
    old_post = mirror._post_json
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_extend = mirror.extend_route_observe_window
    cursor_calls = []
    send_calls = []
    route = {
        'route_key': 'group:123',
        'session_id': 'sess-group',
        'scene': 'group',
        'group_id': '123',
        'qqma_poll_until_ms': 9_999_999_999_999,
        'last_seen_timestamp_ms': 100,
        'last_seen_output_ids': [],
        'active_run_ids': ['run-new'],
        'qqma_final_delivery_by_run': {
            'run-new': {'required': True, 'status': 'pending', 'deadline_ms': 9_999_999_999_999},
        },
    }
    try:
        mirror._post_json = lambda *_a, **_k: {'outputs': [{
            'id': 'out-old',
            'timestamp_ms': 200,
            'run_id': 'run-old',
            'text': '{"user_id":"456","reply":"旧回复不该被发送","safety":"ok"}',
        }]}
        mirror.send_group_reply = lambda *a, **k: send_calls.append((a, k)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: cursor_calls.append((a, k))
        mirror.extend_route_observe_window = lambda *a, **k: None
        assert mirror._scan_route(route, worker_url='http://worker') == 0
    finally:
        mirror._post_json = old_post
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.extend_route_observe_window = old_extend
    assert send_calls == []
    assert cursor_calls == [(('group:123',), {'output_id': 'out-old', 'timestamp_ms': 200})]


def test_mirror_suppresses_expired_active_run_final_output():
    old_post = mirror._post_json
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    old_extend = mirror.extend_route_observe_window
    old_complete = mirror.complete_route_runs
    old_mark = mirror.mark_route_run_terminal
    cursor_calls = []
    send_calls = []
    complete_calls = []
    mark_calls = []
    route = {
        'route_key': 'private:1',
        'session_id': 'sess-private',
        'scene': 'private',
        'user_id': '1',
        'qqma_poll_until_ms': 9_999_999_999_999,
        'last_seen_timestamp_ms': 100,
        'last_seen_output_ids': [],
        'active_run_ids': ['run-old'],
        'qqma_final_delivery_by_run': {
            'run-old': {'required': True, 'status': 'pending', 'deadline_ms': 1},
        },
    }
    try:
        mirror._post_json = lambda *_a, **_k: {'outputs': [{
            'id': 'out-expired',
            'timestamp_ms': 200,
            'run_id': 'run-old',
            'text': '{"user_id":"1","reply":"过期回复不该被发送","safety":"ok"}',
        }]}
        mirror.send_private_reply = lambda *a, **k: send_calls.append((a, k)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: cursor_calls.append((a, k))
        mirror.extend_route_observe_window = lambda *a, **k: None
        mirror.complete_route_runs = lambda *a, **k: complete_calls.append((a, k))
        mirror.mark_route_run_terminal = lambda *a, **k: mark_calls.append((a, k))
        assert mirror._scan_route(route, worker_url='http://worker') == 0
    finally:
        mirror._post_json = old_post
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.extend_route_observe_window = old_extend
        mirror.complete_route_runs = old_complete
        mirror.mark_route_run_terminal = old_mark
    assert send_calls == []
    assert cursor_calls == [(('private:1',), {'output_id': 'out-expired', 'timestamp_ms': 200})]
    assert mark_calls == [(('private:1', ['run-old']), {'status': 'stale_suppressed', 'output_id': 'out-expired'})]
    assert complete_calls == [(('private:1', ['run-old']), {})]


def test_mirror_rejects_late_output_without_an_active_run_listener():
    route = {
        'route_key': 'group:123',
        'session_id': 'sess-group',
        'scene': 'group',
        'group_id': '123',
        'qqma_poll_active': True,
        'qqma_poll_state': 'observing',
        'qqma_poll_until_ms': 0,
        'last_seen_timestamp_ms': 100,
        'last_seen_output_ids': [],
        # The run deadline already elapsed and was retired.  No runless
        # observer may claim a later event from the shared session.
        'active_run_ids': [],
        'qqma_final_delivery_by_run': {
            'run-delayed': {'required': True, 'status': 'expired_without_final', 'deadline_ms': 1},
        },
    }
    event = {
        'session_key': 'sess-group',
        'run_id': 'run-delayed',
        'kind': 'output',
        'event_id': 'out-late',
    }
    with patch.object(mirror, 'route_session_binding_matches', return_value=True):
        assert mirror._route_for_listener_event([route], event) is None


def test_two_consecutive_group_final_outputs_deliver_once_when_profile_metadata_fails():
    old_post = mirror._post_json
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_postprocess = mirror._postprocess_final_output
    old_enqueue_memory = mirror._enqueue_memory_build_from_output
    old_moderation = mirror._moderation_event_results
    old_plugin_decision = mirror.request_plugin_decision
    old_extend = mirror.extend_route_observe_window
    send_calls = []
    route = {
        'route_key': 'group:123',
        'session_id': 'sess-group',
        'scene': 'group',
        'group_id': '123',
        'qqma_poll_until_ms': 9_999_999_999_999,
        'last_seen_timestamp_ms': 100,
        'last_seen_output_ids': [],
        'active_run_ids': ['run-1', 'run-2'],
        'qqma_final_delivery_by_run': {
            'run-1': {'required': True, 'status': 'pending', 'deadline_ms': 9_999_999_999_999},
            'run-2': {'required': True, 'status': 'pending', 'deadline_ms': 9_999_999_999_999},
        },
    }
    outputs = [
        {'id': 'out-1', 'timestamp_ms': 200, 'run_id': 'run-1', 'text': '{"user_id":"456","reply":"第一条","affinity":{"delta":1}}'},
        {'id': 'out-2', 'timestamp_ms': 300, 'run_id': 'run-2', 'text': '{"user_id":"456","reply":"第二条","affinity":{"delta":1}}'},
    ]
    try:
        mirror._post_json = lambda *_a, **_k: {'outputs': [item for item in outputs if item['id'] not in route['last_seen_output_ids']]}
        mirror.send_group_reply = lambda *a, **k: send_calls.append((a, k)) or {'success': True, 'output_id': k['context']['output_id'], 'session_id': k['context']['session_id']}
        def fake_cursor(_route_key, *, output_id='', timestamp_ms=0):
            if output_id and output_id not in route['last_seen_output_ids']:
                route['last_seen_output_ids'].append(output_id)
            route['last_seen_timestamp_ms'] = max(route['last_seen_timestamp_ms'], timestamp_ms)
        mirror.update_route_cursor = fake_cursor
        mirror._postprocess_final_output = lambda output, *_a, **_k: (
            '第一条' if output['id'] == 'out-1' else '第二条',
            {'user_id': '456'},
            [],
            [],
        )
        mirror._enqueue_memory_build_from_output = lambda *_a, **_k: None
        mirror._moderation_event_results = lambda *_a, **_k: []
        mirror.request_plugin_decision = lambda *_a, **_k: {'outcome': 'processed', 'result': {}}
        mirror.extend_route_observe_window = lambda *_a, **_k: None
        assert mirror._scan_route(route, worker_url='http://worker') == 2
        assert mirror._scan_route(route, worker_url='http://worker') == 0
    finally:
        mirror._post_json = old_post
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror._postprocess_final_output = old_postprocess
        mirror._enqueue_memory_build_from_output = old_enqueue_memory
        mirror._moderation_event_results = old_moderation
        mirror.request_plugin_decision = old_plugin_decision
        mirror.extend_route_observe_window = old_extend
    assert [call[0][1] for call in send_calls] == ['第一条', '第二条']
    assert [call[1]['context']['output_id'] for call in send_calls] == ['out-1', 'out-2']


def test_private_duplicate_signature_suppresses_before_send():
    old_post = mirror._post_json
    old_claim = mirror.claim_route_delivery_signature
    old_postprocess = mirror._postprocess_final_output
    old_enqueue_memory = mirror._enqueue_memory_build_from_output
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    old_extend = mirror.extend_route_observe_window
    send_calls = []
    cursor_calls = []
    extend_calls = []
    route = {
        'route_key': 'private:1',
        'session_id': 'sess-1',
        'scene': 'private',
        'user_id': '1',
        'qqma_poll_until_ms': 9_999_999_999_999,
        'last_seen_timestamp_ms': 100,
        'last_seen_output_ids': [],
        'active_run_ids': [],
    }
    try:
        mirror._post_json = lambda *_a, **_k: {'outputs': [{
            'id': 'out-dup',
            'timestamp_ms': 200,
            'text': '{"user_id":"1","reply":"图来了","safety":"ok","affinity":{"delta_affinity":1}}',
        }]}
        mirror.claim_route_delivery_signature = lambda *a, **k: False
        mirror._postprocess_final_output = lambda *_a, **_k: ('图来了', {'user_id': '1'}, [], [])
        mirror._enqueue_memory_build_from_output = lambda *_a, **_k: None
        mirror.send_private_reply = lambda *a, **k: send_calls.append((a, k)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: cursor_calls.append((a, k))
        mirror.extend_route_observe_window = lambda *a, **k: extend_calls.append((a, k))
        assert mirror._scan_route(route, worker_url='http://worker') == 1
    finally:
        mirror._post_json = old_post
        mirror.claim_route_delivery_signature = old_claim
        mirror._postprocess_final_output = old_postprocess
        mirror._enqueue_memory_build_from_output = old_enqueue_memory
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.extend_route_observe_window = old_extend
    assert send_calls == []
    assert cursor_calls == [(('private:1',), {'output_id': 'out-dup', 'timestamp_ms': 200})]
    assert extend_calls == [(('private:1',), {})]



def test_mirror_tool_activity_refreshes_without_sending_or_advancing_timestamp():
    old_active = mirror.active_routes
    old_expire = mirror.expire_pending_routes_without_final
    old_post = mirror._post_json
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    old_extend = mirror.extend_route_observe_window
    old_typing = mirror._send_private_typing_status
    cursor_calls = []
    extend_calls = []
    send_calls = []
    try:
        mirror.expire_pending_routes_without_final = lambda: []
        mirror.active_routes = lambda: [{
            'route_key': 'private:1',
            'session_id': 'sess-1',
            'scene': 'private',
            'user_id': '1',
            'qqma_poll_until_ms': 9_999_999_999_999,
            'last_seen_timestamp_ms': 100,
            'last_seen_output_ids': [],
            'active_run_ids': ['run-1'],
        }]
        def fake_post(_url, payload, **_k):
            assert payload['active_run_ids'] == ['run-1']
            assert isinstance(payload['active_run_contexts'], list)
            return {'outputs': [{
                'id': 'tool-1',
                'timestamp_ms': 200,
                'text': 'NO_REPLY',
                'output_type': 'tool_activity',
                'run_id': 'run-1',
            }]}
        mirror._post_json = fake_post
        mirror.send_private_reply = lambda *a, **k: send_calls.append((a, k)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: cursor_calls.append((a, k))
        mirror.extend_route_observe_window = lambda *a, **k: extend_calls.append((a, k))
        mirror._send_private_typing_status = lambda *a, **k: True
        assert mirror.scan_once(worker_url='http://worker') == 0
    finally:
        mirror.active_routes = old_active
        mirror.expire_pending_routes_without_final = old_expire
        mirror._post_json = old_post
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.extend_route_observe_window = old_extend
        mirror._send_private_typing_status = old_typing
    assert not send_calls
    assert cursor_calls == [(('private:1',), {'output_id': 'tool-1', 'timestamp_ms': 0})]
    assert extend_calls == [(('private:1',), {})]


def test_mirror_passes_active_run_contexts_to_worker():
    old_active = mirror.active_routes
    old_expire = mirror.expire_pending_routes_without_final
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_postprocess = mirror._postprocess_final_output
    old_enqueue_memory = mirror._enqueue_memory_build_from_output
    old_moderation = mirror._moderation_event_results
    old_plugin_decision = mirror.request_plugin_decision
    old_extend = mirror.extend_route_observe_window
    captured = []
    try:
        mirror.expire_pending_routes_without_final = lambda: []
        mirror.active_routes = lambda: [{
            'route_key': 'group:111840729',
            'session_id': 'sess-overlap',
            'scene': 'group',
            'group_id': '111840729',
            'qqma_poll_until_ms': 9_999_999_999_999,
            'last_seen_timestamp_ms': 100,
            'last_seen_output_ids': [],
            'active_run_ids': ['run-a', 'run-b'],
        }]
        turns = {
            'run-a': {'session_id': 'sess-overlap', 'speaker_user_id': '2316835012', 'group_id': '111840729', 'submitted_at': '2026-06-05T15:32:55Z'},
            'run-b': {'session_id': 'sess-overlap', 'speaker_user_id': '534612161', 'group_id': '111840729', 'submitted_at': '2026-06-05T15:33:20Z'},
        }
        mirror.turn_for_run = lambda run_id: turns.get(run_id, {})
        def fake_post(_url, payload, **_k):
            captured.append(payload)
            return {'outputs': [{
                'id': 'out-a',
                'timestamp_ms': 200,
                'text': '{"user_id":"2316835012","reply":"不算色情","safety":"ok"}',
                'run_id': 'run-a',
            }]}
        mirror._post_json = fake_post
        mirror._postprocess_final_output = lambda *_a, **_k: ('不算色情', {'user_id': '2316835012'}, [], [])
        mirror._enqueue_memory_build_from_output = lambda *_a, **_k: None
        mirror._moderation_event_results = lambda *_a, **_k: []
        mirror.request_plugin_decision = lambda *_a, **_k: {'outcome': 'processed', 'result': {}}
        mirror.send_group_reply = lambda *a, **k: {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        mirror.extend_route_observe_window = lambda *a, **k: None
        assert mirror.scan_once(worker_url='http://worker') == 1
    finally:
        mirror.active_routes = old_active
        mirror.expire_pending_routes_without_final = old_expire
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror._postprocess_final_output = old_postprocess
        mirror._enqueue_memory_build_from_output = old_enqueue_memory
        mirror._moderation_event_results = old_moderation
        mirror.request_plugin_decision = old_plugin_decision
        mirror.extend_route_observe_window = old_extend
    assert captured[0]['active_run_ids'] == ['run-a', 'run-b']
    assert [ctx['run_id'] for ctx in captured[0]['active_run_contexts']] == ['run-a', 'run-b']


def test_mirror_does_not_poll_inactive_main_routes():
    old_routes_path = routes.ROUTES_PATH
    old_post = mirror._post_json
    calls = []
    with tempfile.TemporaryDirectory() as td:
        try:
            routes.ROUTES_PATH = Path(td) / 'routes.json'
            routes.upsert_route(scene='private', group_id='', user_id='10001', session_id='sess-inactive')
            mirror._post_json = lambda *a, **k: calls.append((a, k)) or {'outputs': []}
            assert mirror.scan_once(worker_url='http://worker') == 0
        finally:
            routes.ROUTES_PATH = old_routes_path
            mirror._post_json = old_post
    assert calls == []


def test_mirror_does_not_poll_when_no_routes():
    old_active = mirror.active_routes
    old_post = mirror._post_json
    try:
        mirror.active_routes = lambda: []
        mirror._post_json = lambda *a, **k: (_ for _ in ()).throw(AssertionError('empty route list must not be polled'))
        assert mirror.scan_once(worker_url='http://worker') == 0
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post


def test_mirror_empty_scan_is_silent_and_does_not_audit_no_active_routes():
    old_active = mirror.active_routes
    old_audit = mirror.audit
    events = []
    try:
        mirror.active_routes = lambda: []
        mirror.audit = lambda event_type, **payload: events.append((event_type, payload))
        assert mirror.scan_once(worker_url='http://worker') == 0
    finally:
        mirror.active_routes = old_active
        mirror.audit = old_audit
    assert not any(event == 'qqma_mirror_no_active_routes' for event, _payload in events)


def test_mirror_listener_wakes_immediately_on_route_activation():
    old_active = mirror.active_routes
    old_wait = mirror._wait_for_listener_events
    old_expiry = mirror._notify_expired_pending_routes
    active = {'value': False}
    calls = []
    mirror.STOP.clear()
    mirror.POLL_WAKE.clear()
    try:
        route = {
            'route_key': 'private:1',
            'session_id': 'sess-1',
            'scene': 'private',
            'user_id': '1',
            'qqma_poll_state': 'pending',
            'qqma_poll_active': True,
            'qqma_poll_until_ms': 9_999_999_999_999,
            'active_run_ids': ['run-1'],
        }
        mirror.active_routes = lambda: [route] if active['value'] else []
        mirror._notify_expired_pending_routes = lambda **_kwargs: 0

        def fake_wait(**kwargs):
            calls.append((time.time(), kwargs['route_list']))
            if kwargs['route_list']:
                mirror.STOP.set()
            return {'events': [], 'stream_id': 'stream-test', 'connection_generation': 1}

        mirror._wait_for_listener_events = fake_wait
        thread = threading.Thread(target=mirror._loop, args=('http://worker', 60.0, True, 1), daemon=True)
        thread.start()
        deadline = time.time() + 1.0
        while len(calls) < 1 and time.time() < deadline:
            time.sleep(0.01)
        assert len(calls) == 1
        assert calls[0][1] == []
        activated_at = time.time()
        active['value'] = True
        mirror.notify_route_polling_activated()
        thread.join(timeout=1.0)
        assert len(calls) >= 2
        assert calls[1][1][0]['active_run_ids'] == ['run-1']
        assert calls[1][0] - activated_at < 1.0
    finally:
        mirror.STOP.set()
        mirror.POLL_WAKE.set()
        mirror._wait_for_listener_events = old_wait
        mirror._notify_expired_pending_routes = old_expiry
        mirror.active_routes = old_active


def test_mirror_listener_uses_one_blocking_wait_for_exact_pending_run():
    old_active = mirror.active_routes
    old_wait = mirror._wait_for_listener_events
    old_expiry = mirror._notify_expired_pending_routes
    calls = []
    try:
        mirror.STOP.clear()
        mirror.active_routes = lambda: [
            {
                'route_key': 'private:pending',
                'session_id': 'sess-pending',
                'scene': 'private',
                'user_id': '1',
                'qqma_poll_state': 'pending',
                'qqma_poll_active': True,
                'active_run_ids': ['run-1'],
                'qqma_poll_until_ms': 9_999_999_999_999,
            },
        ]
        mirror._notify_expired_pending_routes = lambda **_kwargs: 0

        def fake_wait(**kwargs):
            calls.append(kwargs)
            mirror.STOP.set()
            return {'events': [], 'stream_id': 'stream-test', 'connection_generation': 1}

        mirror._wait_for_listener_events = fake_wait
        mirror._loop('http://worker', 2.0, True, 1)
    finally:
        mirror.STOP.set()
        mirror._wait_for_listener_events = old_wait
        mirror._notify_expired_pending_routes = old_expiry
        mirror.active_routes = old_active
    assert len(calls) == 1
    assert calls[0]['route_list'][0]['active_run_ids'] == ['run-1']
    assert calls[0]['timeout_ms'] > 0


def test_mirror_pending_state_scan_runs_expiry_before_excluding_observing_route():
    old_active = mirror.active_routes
    old_expiry = mirror._notify_expired_pending_routes
    old_scan_route = mirror._scan_route
    calls = []
    expiry_calls = []
    try:
        mirror._notify_expired_pending_routes = lambda **kwargs: expiry_calls.append(kwargs) or 0
        mirror.active_routes = lambda: [
            {'route_key': 'private:pending', 'qqma_poll_state': 'pending', 'session_id': 'pending'},
            {'route_key': 'group:observing', 'qqma_poll_state': 'observing', 'session_id': 'observing'},
        ]
        mirror._scan_route = lambda route, **_kwargs: calls.append(route['route_key']) or 0
        assert mirror.scan_once(worker_url='http://worker', poll_states=frozenset({'pending'})) == 0
    finally:
        mirror.active_routes = old_active
        mirror._notify_expired_pending_routes = old_expiry
        mirror._scan_route = old_scan_route
    assert expiry_calls == [{'dry_run': False}]
    assert calls == ['private:pending']


def test_mirror_worker_disconnect_keeps_pending_route_and_scans_healthy_route():
    from http.client import RemoteDisconnected

    old_post = mirror._post_json
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    old_extend = mirror.extend_route_observe_window
    old_claim_interim = mirror.claim_route_interim_delivery
    old_typing = mirror._send_private_typing_status
    old_audit = mirror.audit
    events = []
    send_calls = []
    failing_route = {
        'route_key': 'private:failing',
        'session_id': 'sess-failing',
        'scene': 'private',
        'user_id': '1',
        'qqma_poll_state': 'pending',
        'qqma_poll_until_ms': 9_999_999_999_999,
        'last_seen_timestamp_ms': 100,
        'last_seen_output_ids': [],
        'active_run_ids': ['run-failing'],
    }
    healthy_route = {
        'route_key': 'private:healthy',
        'session_id': 'sess-healthy',
        'scene': 'private',
        'user_id': '2',
        'qqma_poll_state': 'pending',
        'qqma_poll_until_ms': 9_999_999_999_999,
        'last_seen_timestamp_ms': 100,
        'last_seen_output_ids': [],
        'active_run_ids': ['run-healthy'],
    }
    try:
        def fake_post(_url, payload, **_kwargs):
            if payload['session_key'] == 'sess-failing':
                raise RemoteDisconnected('worker closed connection')
            return {'outputs': [{
                'id': 'out-healthy',
                'timestamp_ms': 200,
                'run_id': 'run-healthy',
                'output_type': 'assistant_interim',
                'text': '仍可投递',
            }]}

        mirror._post_json = fake_post
        mirror.send_private_reply = lambda *args, **kwargs: send_calls.append((args, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *_args, **_kwargs: None
        mirror.extend_route_observe_window = lambda *_args, **_kwargs: None
        mirror.claim_route_interim_delivery = lambda *_args, **_kwargs: True
        mirror._send_private_typing_status = lambda *_args, **_kwargs: True
        mirror.audit = lambda event_type, **payload: events.append((event_type, payload))
        delivered = mirror.scan_once(worker_url='http://worker', routes=[failing_route, healthy_route])
    finally:
        mirror._post_json = old_post
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.extend_route_observe_window = old_extend
        mirror.claim_route_interim_delivery = old_claim_interim
        mirror._send_private_typing_status = old_typing
        mirror.audit = old_audit
    assert delivered == 1, (events, send_calls)
    assert failing_route['active_run_ids'] == ['run-failing']
    assert failing_route['last_seen_timestamp_ms'] == 100
    assert send_calls and send_calls[0][0][:2] == ('2', '仍可投递')
    assert any(event == 'qqma_mirror_scan_failed' for event, _payload in events)


def test_mirror_listener_runs_expiry_before_live_route_selection():
    old_expiry = mirror._notify_expired_pending_routes
    old_active = mirror.active_routes
    calls = []
    mirror.STOP.clear()
    mirror.POLL_WAKE.clear()
    try:
        def fake_expiry(**kwargs):
            calls.append(kwargs)
            mirror.STOP.set()
            mirror.POLL_WAKE.set()
            return 0

        mirror._notify_expired_pending_routes = fake_expiry
        mirror.active_routes = lambda: []
        thread = threading.Thread(target=mirror._loop, args=('http://worker', 60.0, True, 1), daemon=True)
        thread.start()
        thread.join(timeout=1.0)
        assert not thread.is_alive()
        assert calls == [{'dry_run': True}]
    finally:
        mirror.STOP.set()
        mirror.POLL_WAKE.set()
        mirror._notify_expired_pending_routes = old_expiry
        mirror.active_routes = old_active


def test_mirror_sends_private_pending_run_expiry_notice():
    old_expire = mirror.expire_pending_routes_without_final
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_send = mirror.send_private_reply
    old_mark_terminal = mirror.mark_route_run_terminal
    old_audit = mirror.audit
    events = []
    sends = []
    terminal_marks = []
    try:
        mirror.expire_pending_routes_without_final = lambda: [{
            'route_key': 'private:10001',
            'session_id': 'sess-private',
            'scene': 'private',
            'user_id': '10001',
            'active_run_ids': ['run-expired'],
        }]
        mirror.active_routes = lambda: []
        mirror._post_json = lambda *a, **k: (_ for _ in ()).throw(AssertionError('expired-only scan must not poll worker outputs'))
        mirror.send_private_reply = lambda user_id, text, **kwargs: sends.append((user_id, text, kwargs)) or {'success': True}
        mirror.mark_route_run_terminal = lambda route_key, run_ids, **kwargs: terminal_marks.append((route_key, tuple(run_ids), kwargs))
        mirror.audit = lambda event_type, **payload: events.append((event_type, payload))
        assert mirror.scan_once(worker_url='http://worker') == 1
    finally:
        mirror.expire_pending_routes_without_final = old_expire
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.send_private_reply = old_send
        mirror.mark_route_run_terminal = old_mark_terminal
        mirror.audit = old_audit
    assert any(event == 'qqma_mirror_pending_run_expired_without_reply' for event, _payload in events)
    assert any(event == 'qqma_mirror_pending_run_expiry_notice_sent' for event, _payload in events)
    assert sends and sends[0][0] == '10001'
    assert terminal_marks and terminal_marks[0][2]['status'] == 'error_delivered'


def test_polling_audit_cleanup_removes_only_expired_polling_events():
    from qq_agent_service.app import audit_logger
    import json
    import tempfile
    import time
    from pathlib import Path

    old_path = audit_logger.AUDIT_PATH
    now_ms = int(time.time() * 1000)
    with tempfile.TemporaryDirectory() as td:
        audit_logger.AUDIT_PATH = Path(td) / 'audit.jsonl'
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
    assert result['removed'] == 2
    assert [e['event_type'] for e in remaining].count('qqma_mirror_no_active_routes') == 1
    assert any(e['event_type'] == 'inbound_snowluma_raw' for e in remaining)


if __name__ == '__main__':
    test_route_activation_observe_and_expiry()
    test_record_turn_persists_own_run_id_for_runless_output_correlation()
    test_submit_only_tool_request_survives_turn_correlation_write_failure()
    test_expired_private_pending_route_is_claimed_for_failure_notice()
    test_per_run_deadline_expiry_keeps_newer_pending_run_active()
    test_bound_group_route_keeps_observing_after_its_last_run_deadline()
    test_group_submit_failure_arms_bound_session_for_late_output_recovery()
    test_main_route_requires_bound_session_and_group_window()
    test_observed_route_keeps_existing_active_window_semantics()
    test_mirror_polls_multiple_routes_with_worker_limit()
    test_mirror_default_scan_uses_single_worker()
    test_mirror_mentions_json_user_id_when_reply_has_no_qq_at()
    test_mirror_reply_text_qq_at_takes_priority_over_json_user_id()
    test_mirror_ignores_structured_mentions_for_proactive_tick()
    test_mirror_advances_cursor_for_unknown_delivery_status()
    test_mirror_advances_cursor_through_seen_backlog_outputs()
    test_mirror_suppresses_nonactive_run_backlog_final_output()
    test_mirror_suppresses_expired_active_run_final_output()
    test_mirror_delivers_late_output_from_observing_bound_group_session()
    test_private_duplicate_signature_suppresses_before_affinity_and_send()
    test_mirror_tool_activity_refreshes_without_sending_or_advancing_timestamp()
    test_mirror_passes_active_run_contexts_to_worker()
    test_mirror_does_not_poll_inactive_main_routes()
    test_mirror_does_not_poll_when_no_routes()
    test_mirror_empty_scan_is_silent_and_does_not_audit_no_active_routes()
    test_mirror_listener_wakes_immediately_on_route_activation()
    test_mirror_pending_fast_cycles_exclude_observing_routes_until_full_scan()
    test_mirror_pending_state_scan_runs_expiry_before_excluding_observing_route()
    test_mirror_worker_disconnect_keeps_pending_route_and_scans_healthy_route()
    test_mirror_listener_runs_expiry_before_live_route_selection()
    test_mirror_sends_private_pending_run_expiry_notice()
    test_polling_audit_cleanup_removes_only_expired_polling_events()
    print('OK: QQMA active polling windows verified')
