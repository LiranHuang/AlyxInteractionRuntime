from qq_agent_service.app.reply_normalizer import normalize_model_reply_with_metadata
from qq_agent_service.app import qqma_session_mirror as mirror


class FakeNapCat:
    def __init__(self):
        self.calls = []

    def set_group_ban(self, group_id, user_id, duration_seconds):
        self.calls.append((group_id, user_id, duration_seconds))
        return {'ok': True, 'status_code': 200, 'error': ''}


def test_reply_normalizer_extracts_and_clamps_mute_action():
    raw = '{"user_id":"2402144156","reply":"别刷了","safety":"ok","reason":"","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"moderation_actions":[{"action":"mute","user_id":"1094950020","duration_seconds":9999,"reason":"恶意刷屏"}]}'
    normalized = normalize_model_reply_with_metadata(raw)
    assert normalized['reply'] == '别刷了'
    assert normalized['metadata']['moderation_actions'] == [
        {'action': 'mute', 'user_id': '1094950020', 'duration_seconds': 600, 'reason': '恶意刷屏'}
    ]


def test_mirror_applies_group_mute_only_for_group_routes():
    fake = FakeNapCat()
    old = mirror.get_napcat_client
    try:
        mirror.get_napcat_client = lambda: fake
        metadata = {'moderation_actions': [{'action': 'mute', 'user_id': '1094950020', 'duration_seconds': 300, 'reason': '恶意刷屏'}]}
        route = {'scene': 'group', 'group_id': '111840729', 'route_key': 'group:111840729'}
        result = mirror._apply_moderation_actions(metadata, route, 'out-1')
    finally:
        mirror.get_napcat_client = old
    assert fake.calls == [('111840729', '1094950020', 300)]
    assert result[0]['success'] is True


def test_mirror_does_not_apply_mute_on_private_routes():
    fake = FakeNapCat()
    old = mirror.get_napcat_client
    try:
        mirror.get_napcat_client = lambda: fake
        metadata = {'moderation_actions': [{'action': 'mute', 'user_id': '1094950020', 'duration_seconds': 300, 'reason': '恶意刷屏'}]}
        route = {'scene': 'private', 'user_id': '534612161'}
        result = mirror._apply_moderation_actions(metadata, route, 'out-1')
    finally:
        mirror.get_napcat_client = old
    assert fake.calls == []
    assert result == []
