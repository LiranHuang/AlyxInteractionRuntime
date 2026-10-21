from qq_agent_service.app import qqma_session_mirror as mirror


# Keep this legacy regression deterministic even when the host identity map
# routes the fixture user through QQBot. QQBot behavior has its own transport
# action regression suite.
mirror.message_transport = lambda *_args, **_kwargs: ('snowluma', mirror.get_snowluma_client())


def reset_typing_throttle() -> None:
    with mirror._TYPING_STATUS_LOCK:
        mirror._TYPING_STATUS_LAST_SENT_MS.clear()


class FakeSnowluma:
    def __init__(self):
        self.calls = []

    def set_input_status(self, user_id, event_type=1):
        self.calls.append((user_id, event_type))
        return {'ok': True, 'status_code': 200, 'error': ''}


def test_private_typing_status_sends_event_type_one_from_mirror_poll():
    reset_typing_throttle()
    fake = FakeSnowluma()
    old = mirror.get_snowluma_client
    try:
        mirror.get_snowluma_client = lambda: fake
        assert mirror._send_private_typing_status('534612161', route_key='private:534612161', session_id='sess') is True
    finally:
        mirror.get_snowluma_client = old
    assert fake.calls == [('534612161', 1)]


def test_private_typing_status_skips_bad_user_id():
    reset_typing_throttle()
    fake = FakeSnowluma()
    old = mirror.get_snowluma_client
    try:
        mirror.get_snowluma_client = lambda: fake
        assert mirror._send_private_typing_status('', route_key='private:unknown', session_id='sess') is False
    finally:
        mirror.get_snowluma_client = old
    assert fake.calls == []


def test_private_typing_status_dry_run_does_not_call_snowluma():
    reset_typing_throttle()
    fake = FakeSnowluma()
    old = mirror.get_snowluma_client
    try:
        mirror.get_snowluma_client = lambda: fake
        assert mirror._send_private_typing_status('534612161', route_key='private:534612161', session_id='sess', dry_run=True) is True
    finally:
        mirror.get_snowluma_client = old
    assert fake.calls == []


def test_private_typing_status_throttles_repeated_route_refresh():
    reset_typing_throttle()
    fake = FakeSnowluma()
    old = mirror.get_snowluma_client
    try:
        mirror.get_snowluma_client = lambda: fake
        assert mirror._send_private_typing_status('534612161', route_key='private:534612161', session_id='sess') is True
        assert mirror._send_private_typing_status('534612161', route_key='private:534612161', session_id='sess') is True
    finally:
        mirror.get_snowluma_client = old
    assert fake.calls == [('534612161', 1)]


def test_private_mirror_poll_refreshes_typing_before_querying_outputs():
    reset_typing_throttle()
    fake = FakeSnowluma()
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_get = mirror.get_snowluma_client
    try:
        mirror.active_routes = lambda: [{
            'route_key': 'private:534612161',
            'session_id': 'sess-private',
            'scene': 'private',
            'user_id': '534612161',
            'qqma_poll_state': 'pending',
            'qqma_poll_until_ms': 9_999_999_999_999,
            'last_seen_timestamp_ms': 100,
            'last_seen_output_ids': [],
            'active_run_ids': ['run-1'],
        }]
        mirror.get_snowluma_client = lambda: fake
        mirror._post_json = lambda *_a, **_k: {'outputs': []}
        assert mirror.scan_once(worker_url='http://worker') == 0
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.get_snowluma_client = old_get
    assert fake.calls == [('534612161', 1)]


def test_private_mirror_final_output_stops_typing_and_completes_run():
    reset_typing_throttle()
    fake = FakeSnowluma()
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_get = mirror.get_snowluma_client
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    old_extend = mirror.extend_route_observe_window
    old_complete = mirror.complete_route_runs
    complete_calls = []
    try:
        mirror.active_routes = lambda: [{
            'route_key': 'private:534612161',
            'session_id': 'sess-private',
            'scene': 'private',
            'user_id': '534612161',
            'qqma_poll_until_ms': 9_999_999_999_999,
            'last_seen_timestamp_ms': 100,
            'last_seen_output_ids': [],
            'active_run_ids': ['run-1'],
        }]
        mirror.get_snowluma_client = lambda: fake
        mirror._post_json = lambda *_a, **_k: {'outputs': [{
            'id': 'final-1',
            'timestamp_ms': 200,
            'run_id': 'run-1',
            'text': '{"user_id":"534612161","reply":"好了喵","safety":"ok","reason":"","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""}}',
        }]}
        mirror.send_private_reply = lambda *a, **k: {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        mirror.extend_route_observe_window = lambda *a, **k: None
        mirror.complete_route_runs = lambda *a, **k: complete_calls.append((a, k))
        assert mirror.scan_once(worker_url='http://worker') == 1
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.get_snowluma_client = old_get
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.extend_route_observe_window = old_extend
        mirror.complete_route_runs = old_complete
    assert fake.calls == []
    assert complete_calls == [(('private:534612161', ['run-1']), {})]


def test_private_mirror_runless_final_output_completes_correlated_run():
    reset_typing_throttle()
    fake = FakeSnowluma()
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_get = mirror.get_snowluma_client
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    old_extend = mirror.extend_route_observe_window
    old_complete = mirror.complete_route_runs
    old_latest = mirror.latest_turn_for_session_before
    complete_calls = []
    try:
        mirror.active_routes = lambda: [{
            'route_key': 'private:534612161',
            'session_id': 'sess-private',
            'scene': 'private',
            'user_id': '534612161',
            'qqma_poll_until_ms': 9_999_999_999_999,
            'last_seen_timestamp_ms': 100,
            'last_seen_output_ids': [],
            'active_run_ids': ['run-1'],
        }]
        mirror.get_snowluma_client = lambda: fake
        mirror.latest_turn_for_session_before = lambda session_id, _ts: {
            'run_id': 'run-1',
            'session_id': session_id,
            'scene': 'private',
            'speaker_user_id': '534612161',
        }
        mirror._post_json = lambda *_a, **_k: {'outputs': [{
            'id': 'final-1',
            'timestamp_ms': 200,
            'text': '{"user_id":"534612161","reply":"好了喵","safety":"ok","reason":"","affinity":{"event_type":"casual","delta_affinity":0,"delta_trust":0,"scene_id":"","branch_flag":"","chapter_progress_delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"impression":{"profile_ops":[],"confidence":0.5,"reason":""},"item_changes":[]}',
        }]}
        mirror.send_private_reply = lambda *a, **k: {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        mirror.extend_route_observe_window = lambda *a, **k: None
        mirror.complete_route_runs = lambda *a, **k: complete_calls.append((a, k))
        assert mirror.scan_once(worker_url='http://worker') == 1
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.get_snowluma_client = old_get
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.extend_route_observe_window = old_extend
        mirror.complete_route_runs = old_complete
        mirror.latest_turn_for_session_before = old_latest
    assert fake.calls == []
    assert complete_calls == [(('private:534612161', ['run-1']), {})]


def test_private_observing_route_without_typing_window_does_not_send_typing():
    reset_typing_throttle()
    fake = FakeSnowluma()
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_get = mirror.get_snowluma_client
    try:
        mirror.active_routes = lambda: [{
            'route_key': 'private:534612161',
            'session_id': 'sess-private',
            'scene': 'private',
            'user_id': '534612161',
            'qqma_poll_state': 'observing',
            'qqma_typing_until_ms': 0,
            'qqma_poll_until_ms': 1,
            'last_seen_timestamp_ms': 100,
            'last_seen_output_ids': [],
            'active_run_ids': ['stale-run'],
        }]
        mirror.get_snowluma_client = lambda: fake
        mirror._post_json = lambda *_a, **_k: {'outputs': []}
        assert mirror.scan_once(worker_url='http://worker') == 0
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.get_snowluma_client = old_get
    assert fake.calls == []


def test_group_mirror_poll_does_not_send_private_typing():
    reset_typing_throttle()
    fake = FakeSnowluma()
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_get = mirror.get_snowluma_client
    try:
        mirror.active_routes = lambda: [{
            'route_key': 'group:111840729',
            'session_id': 'sess-group',
            'scene': 'group',
            'group_id': '111840729',
            'qqma_poll_until_ms': 9_999_999_999_999,
            'last_seen_timestamp_ms': 100,
            'last_seen_output_ids': [],
            'active_run_ids': ['run-1'],
        }]
        mirror.get_snowluma_client = lambda: fake
        mirror._post_json = lambda *_a, **_k: {'outputs': []}
        assert mirror.scan_once(worker_url='http://worker') == 0
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.get_snowluma_client = old_get
    assert fake.calls == []


if __name__ == '__main__':
    test_private_typing_status_sends_event_type_one_from_mirror_poll()
    test_private_typing_status_skips_bad_user_id()
    test_private_typing_status_dry_run_does_not_call_snowluma()
    test_private_typing_status_throttles_repeated_route_refresh()
    test_private_mirror_poll_refreshes_typing_before_querying_outputs()
    test_private_mirror_final_output_stops_typing_and_completes_run()
    test_private_mirror_runless_final_output_completes_correlated_run()
    test_private_observing_route_without_typing_window_does_not_send_typing()
    test_group_mirror_poll_does_not_send_private_typing()
    print('OK: private typing status is driven by QQMA mirror polling')


def test_private_mirror_suppresses_repeated_same_reply_text():
    fake = FakeSnowluma()
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_get = mirror.get_snowluma_client
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    old_extend = mirror.extend_route_observe_window
    old_complete = mirror.complete_route_runs
    old_claim = mirror.claim_route_delivery_signature
    old_release = mirror.release_route_delivery_signature
    send_calls = []
    cursor_calls = []
    complete_calls = []
    claimed = set()
    try:
        mirror.active_routes = lambda: [{
            'route_key': 'private:534612161',
            'session_id': 'sess-private',
            'scene': 'private',
            'user_id': '534612161',
            'qqma_poll_until_ms': 9_999_999_999_999,
            'last_seen_timestamp_ms': 100,
            'last_seen_output_ids': [],
            'active_run_ids': ['run-1', 'run-2'],
        }]
        mirror.get_snowluma_client = lambda: fake
        mirror._post_json = lambda *_a, **_k: {'outputs': [
            {
                'id': 'final-1',
                'timestamp_ms': 200,
                'run_id': 'run-1',
                'text': '{"user_id":"534612161","reply":"同一句喵","safety":"ok","affinity":{"delta":0}}',
            },
            {
                'id': 'final-2',
                'timestamp_ms': 201,
                'run_id': 'run-2',
                'text': '{"user_id":"534612161","reply":"同一句喵","safety":"ok","affinity":{"delta":0}}',
            },
        ]}
        mirror.send_private_reply = lambda *a, **k: send_calls.append((a, k)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: cursor_calls.append((a, k))
        mirror.extend_route_observe_window = lambda *a, **k: None
        mirror.complete_route_runs = lambda *a, **k: complete_calls.append((a, k))
        def claim(_route_key, sig, **_k):
            if sig in claimed:
                return False
            claimed.add(sig)
            return True
        mirror.claim_route_delivery_signature = claim
        mirror.release_route_delivery_signature = lambda *a, **k: None
        assert mirror.scan_once(worker_url='http://worker') == 2
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.get_snowluma_client = old_get
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.extend_route_observe_window = old_extend
        mirror.complete_route_runs = old_complete
        mirror.claim_route_delivery_signature = old_claim
        mirror.release_route_delivery_signature = old_release
    assert len(send_calls) == 1
    assert send_calls[0][0][1] == '同一句喵'
    assert [call[1].get('output_id') for call in cursor_calls] == ['final-1', 'final-2']
    assert len(complete_calls) == 2
