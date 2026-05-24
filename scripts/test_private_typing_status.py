import time

from qq_agent_service.app import router


class FakeNapCat:
    def __init__(self):
        self.calls = []

    def set_input_status(self, user_id, event_type=1):
        self.calls.append((user_id, event_type))
        return {'ok': True, 'status_code': 200, 'error': ''}


def test_private_typing_status_sends_event_type_one():
    fake = FakeNapCat()
    old = router.get_napcat_client
    try:
        router.get_napcat_client = lambda: fake
        events = []
        router._send_private_typing_status('534612161', events)
    finally:
        router.get_napcat_client = old
    assert fake.calls == [('534612161', 1)]
    assert events[-1]['event_type'] == 'private_typing_status_sent'
    assert events[-1]['payload']['success'] is True


def test_private_typing_status_skips_group_or_bad_user_id():
    events = []
    router._send_private_typing_status('', events)
    assert events[-1]['event_type'] == 'private_typing_status_skipped'
    assert events[-1]['payload']['reason'] == 'invalid_user_id'


def test_private_typing_status_dry_run_does_not_call_napcat():
    fake = FakeNapCat()
    old = router.get_napcat_client
    try:
        router.get_napcat_client = lambda: fake
        events = []
        router._send_private_typing_status('534612161', events, dry_run=True)
    finally:
        router.get_napcat_client = old
    assert fake.calls == []
    assert events[-1]['event_type'] == 'private_typing_status_dry_run'


def test_private_typing_keepalive_refreshes_until_stopped():
    fake = FakeNapCat()
    old = router.get_napcat_client
    try:
        router.get_napcat_client = lambda: fake
        events = []
        keepalive = router._PrivateTypingStatusKeepalive('534612161', events, interval_seconds=1.0)
        keepalive.start()
        deadline = time.time() + 2.5
        while len(fake.calls) < 2 and time.time() < deadline:
            time.sleep(0.05)
        keepalive.stop()
    finally:
        router.get_napcat_client = old
    assert len(fake.calls) >= 2
    assert all(call == ('534612161', 1) for call in fake.calls)
    assert any(event['event_type'] == 'private_typing_status_keepalive_started' for event in events)
    assert events[-1]['event_type'] == 'private_typing_status_keepalive_stopped'
