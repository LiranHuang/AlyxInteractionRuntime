import tempfile
from pathlib import Path

from qq_agent_service.app import qqma_session_mirror as mirror
from qq_agent_service.app import qqma_session_routes as routes


def test_route_activation_observe_and_expiry():
    old_routes_path = routes.ROUTES_PATH
    old_turns_path = routes.TURNS_PATH
    with tempfile.TemporaryDirectory() as td:
        routes.ROUTES_PATH = Path(td) / 'routes.json'
        routes.TURNS_PATH = Path(td) / 'turns.json'
        try:
            routes.upsert_route(scene='private', group_id='', user_id='10001', session_id='sess-private')
            assert routes.active_routes() == []

            active = routes.activate_route_polling(
                scene='private',
                group_id='',
                user_id='10001',
                session_id='sess-private',
                run_id='run-1',
                timeout_ms=60_000,
            )
            assert active['qqma_poll_active'] is True
            assert active['qqma_poll_state'] == 'pending'
            assert active['qqma_typing_until_ms'] > active['qqma_last_submit_ms']
            assert routes.active_routes()[0]['route_key'] == 'private:10001'

            routes.extend_route_observe_window('private:10001', observe_ms=30_000)
            observing = routes.active_routes()[0]
            assert observing['qqma_poll_state'] == 'observing'
            assert observing['qqma_observe_until_ms'] > observing['qqma_last_output_ms']

            data = routes._read_json(routes.ROUTES_PATH)
            data['private:10001']['qqma_observe_until_ms'] = 1
            routes._write_json(routes.ROUTES_PATH, data)
            still_active = routes.active_routes()[0]
            assert still_active['route_key'] == 'private:10001'
            assert still_active['active_run_ids'] == ['run-1']

            data = routes._read_json(routes.ROUTES_PATH)
            data['private:10001']['qqma_poll_until_ms'] = 1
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
            assert completed['qqma_poll_until_ms'] == 0
            assert completed['qqma_typing_until_ms'] == 0
        finally:
            routes.ROUTES_PATH = old_routes_path
            routes.TURNS_PATH = old_turns_path


def test_mirror_polls_multiple_active_routes_with_worker_limit():
    old_active = mirror.active_routes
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
        def fake_post(_url, payload, **_kwargs):
            calls.append(payload['session_key'])
            return {'outputs': [{'id': f"out-{payload['session_key']}", 'timestamp_ms': 10, 'text': 'ok'}]}
        mirror._post_json = fake_post
        mirror.send_private_reply = lambda *a, **k: {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        mirror.extend_route_observe_window = lambda *a, **k: None
        mirror._send_private_typing_status = lambda *a, **k: True
        assert mirror.scan_once(worker_url='http://worker', max_workers=2) == 2
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.extend_route_observe_window = old_extend
        mirror._send_private_typing_status = old_typing
    assert sorted(calls) == ['sess-1', 'sess-2']



def test_mirror_tool_activity_refreshes_without_sending_or_advancing_timestamp():
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    old_extend = mirror.extend_route_observe_window
    old_typing = mirror._send_private_typing_status
    cursor_calls = []
    extend_calls = []
    send_calls = []
    try:
        mirror.active_routes = lambda: [{
            'route_key': 'private:1',
            'session_id': 'sess-1',
            'scene': 'private',
            'user_id': '1',
            'last_seen_timestamp_ms': 100,
            'last_seen_output_ids': [],
            'active_run_ids': ['run-1'],
        }]
        def fake_post(_url, payload, **_k):
            assert payload['active_run_ids'] == ['run-1']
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
        mirror._post_json = old_post
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.extend_route_observe_window = old_extend
        mirror._send_private_typing_status = old_typing
    assert not send_calls
    assert cursor_calls == [(('private:1',), {'output_id': 'tool-1', 'timestamp_ms': 0})]
    assert extend_calls == [(('private:1',), {})]

def test_mirror_does_not_poll_when_no_active_routes():
    old_active = mirror.active_routes
    old_post = mirror._post_json
    try:
        mirror.active_routes = lambda: []
        mirror._post_json = lambda *a, **k: (_ for _ in ()).throw(AssertionError('inactive routes must not be polled'))
        assert mirror.scan_once(worker_url='http://worker') == 0
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post


if __name__ == '__main__':
    test_route_activation_observe_and_expiry()
    test_mirror_polls_multiple_active_routes_with_worker_limit()
    test_mirror_tool_activity_refreshes_without_sending_or_advancing_timestamp()
    test_mirror_does_not_poll_when_no_active_routes()
    print('OK: QQMA active polling windows verified')
