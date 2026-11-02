from __future__ import annotations

from app.main import _mentioned_empty_message_prompt
from app.inbound_turn import build_inbound_turn
from alyx_interaction_runtime.app import router


def test_empty_mentioned_image_message_gets_image_prompt() -> None:
    segments = [{'type': 'image', 'data': {'url': 'https://example.invalid/cat.png'}}]
    media = {'images': [{'url': 'https://example.invalid/cat.png'}], 'audio': [], 'files': []}
    assert _mentioned_empty_message_prompt(segments, media) == '请看这张图片'


def test_empty_mentioned_textless_message_stays_silent() -> None:
    assert _mentioned_empty_message_prompt([], {'images': [], 'audio': [], 'files': []}) == ''


def test_inbound_turn_empty_text_does_not_create_help_request() -> None:
    turn = build_inbound_turn(
        {
            'channel': {'scene': 'private'},
            'content': {'text': ''},
            'account_ref': {'self_id': '2267236706'},
            'user_ref': {'id': '10001'},
            'conversation_ref': {'id': '10001'},
            'media': {'images': [], 'audio': [], 'files': []},
            'message_segments': [],
            'message_id': 'empty-private',
        },
        {},
        {'trigger': {'self_id': '2267236706'}},
    )
    assert turn['clean_content'] == ''
    assert turn['clean_content'] != 'help'


def test_private_rate_limit_uses_composition_interval() -> None:
    original_check = router.check_rate_limit
    calls: list[dict] = []

    def fake_check(user_id, group_id, *, skip=False, min_interval_seconds=0.9):
        calls.append({
            'user_id': user_id,
            'group_id': group_id,
            'skip': skip,
            'min_interval_seconds': min_interval_seconds,
        })
        return False

    try:
        router.check_rate_limit = fake_check
        reply, events = router.handle_message('private', '534612161', '', '宝宝好好回忆一下哦', message_id='test-private-rate-limit')
    finally:
        router.check_rate_limit = original_check

    assert reply == '现在消息有点多，稍后再试。'
    assert calls and calls[0]['min_interval_seconds'] == 0.1
    assert any(e.get('event_type') == 'rate_limit_rejected' and e.get('payload', {}).get('min_interval_seconds') == 0.1 for e in events)


if __name__ == '__main__':
    test_empty_mentioned_image_message_gets_image_prompt()
    test_empty_mentioned_textless_message_stays_silent()
    test_inbound_turn_empty_text_does_not_create_help_request()
    test_private_rate_limit_uses_composition_interval()
    print('OK: multi-message image normalization verified')
