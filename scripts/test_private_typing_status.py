from qq_agent_service.app import qqma_session_mirror as mirror


class FakeNapCat:
    def __init__(self):
        self.calls = []

    def set_input_status(self, user_id, event_type=1):
        self.calls.append((user_id, event_type))
        return {'ok': True, 'status_code': 200, 'error': ''}


def test_private_typing_status_sends_event_type_one_from_mirror_poll():
    fake = FakeNapCat()
    old = mirror.get_napcat_client
    try:
        mirror.get_napcat_client = lambda: fake
        assert mirror._send_private_typing_status('534612161', route_key='private:534612161', session_id='sess') is True
    finally:
        mirror.get_napcat_client = old
    assert fake.calls == [('534612161', 1)]


def test_private_typing_status_skips_bad_user_id():
    fake = FakeNapCat()
    old = mirror.get_napcat_client
    try:
        mirror.get_napcat_client = lambda: fake
        assert mirror._send_private_typing_status('', route_key='private:unknown', session_id='sess') is False
    finally:
        mirror.get_napcat_client = old
    assert fake.calls == []


def test_private_typing_status_dry_run_does_not_call_napcat():
    fake = FakeNapCat()
    old = mirror.get_napcat_client
    try:
        mirror.get_napcat_client = lambda: fake
        assert mirror._send_private_typing_status('534612161', route_key='private:534612161', session_id='sess', dry_run=True) is True
    finally:
        mirror.get_napcat_client = old
    assert fake.calls == []


def test_private_mirror_poll_refreshes_typing_before_querying_outputs():
    fake = FakeNapCat()
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_get = mirror.get_napcat_client
    try:
        mirror.active_routes = lambda: [{
            'route_key': 'private:534612161',
            'session_id': 'sess-private',
            'scene': 'private',
            'user_id': '534612161',
            'last_seen_timestamp_ms': 100,
            'last_seen_output_ids': [],
            'active_run_ids': ['run-1'],
        }]
        mirror.get_napcat_client = lambda: fake
        mirror._post_json = lambda *_a, **_k: {'outputs': []}
        assert mirror.scan_once(worker_url='http://worker') == 0
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.get_napcat_client = old_get
    assert fake.calls == [('534612161', 1)]


def test_group_mirror_poll_does_not_send_private_typing():
    fake = FakeNapCat()
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_get = mirror.get_napcat_client
    try:
        mirror.active_routes = lambda: [{
            'route_key': 'group:111840729',
            'session_id': 'sess-group',
            'scene': 'group',
            'group_id': '111840729',
            'last_seen_timestamp_ms': 100,
            'last_seen_output_ids': [],
            'active_run_ids': ['run-1'],
        }]
        mirror.get_napcat_client = lambda: fake
        mirror._post_json = lambda *_a, **_k: {'outputs': []}
        assert mirror.scan_once(worker_url='http://worker') == 0
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.get_napcat_client = old_get
    assert fake.calls == []


if __name__ == '__main__':
    test_private_typing_status_sends_event_type_one_from_mirror_poll()
    test_private_typing_status_skips_bad_user_id()
    test_private_typing_status_dry_run_does_not_call_napcat()
    test_private_mirror_poll_refreshes_typing_before_querying_outputs()
    test_group_mirror_poll_does_not_send_private_typing()
    print('OK: private typing status is driven by QQMA mirror polling')
