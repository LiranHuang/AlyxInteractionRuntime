from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'alyx_interaction_runtime'))
sys.path.insert(0, str(ROOT))

from app.adapters.snowluma_inbound import normalize_snowluma_event
from app.inbound_turn import build_inbound_turn
from alyx_interaction_runtime.app import router
from alyx_interaction_runtime.app.mention_rendering import render_text_preserving_context_mentions


def main() -> None:
    bot_id = '2267236706'
    segments = [
        {'type': 'at', 'data': {'qq': bot_id}},
        {'type': 'text', 'data': {'text': ' 帮我问问 '}},
        {'type': 'at', 'data': {'qq': '123456789', 'name': '目标用户'}},
        {'type': 'text', 'data': {'text': ' 今天来不来'}},
    ]

    original_text = '@2267236706 帮我问问 @目标用户 今天来不来'
    rendered = render_text_preserving_context_mentions(original_text, segments, bot_id)
    assert rendered == original_text, rendered
    assert '@Alyx' not in rendered, rendered
    assert '@2267236706' in rendered, rendered
    assert '@目标用户' in rendered, rendered
    assert '帮我问问' in rendered and '今天来不来' in rendered, rendered

    router_text = router._text_with_non_bot_at_mentions(original_text, segments, bot_id)
    assert router_text == rendered, router_text

    envelope = normalize_snowluma_event(
        {
            'post_type': 'message',
            'message_type': 'group',
            'group_id': 1072756612,
            'user_id': 534612161,
            'self_id': int(bot_id),
            'message_id': 123456789,
            'message': segments,
            'sender': {'nickname': 'Leon', 'card': 'Leon'},
        },
        'group',
    )
    turn = build_inbound_turn(envelope, {'message': segments}, {'trigger': {'self_id': bot_id}})
    assert turn['mentioned'] is True
    assert turn['clean_content'] == '@2267236706 帮我问问 @123456789 今天来不来', turn['clean_content']

    textual_turn = build_inbound_turn(
        {
            **envelope,
            'content': {'text': '@Alyx 我喜欢你'},
            'message_segments': [{'type': 'text', 'data': {'text': '@Alyx 我喜欢你'}}],
        },
        {'message': [{'type': 'text', 'data': {'text': '@Alyx 我喜欢你'}}]},
        {'trigger': {'self_id': bot_id}},
    )
    assert textual_turn['mentioned'] is True
    assert textual_turn['clean_content'] == '@Alyx 我喜欢你', textual_turn['clean_content']

    at_only = [{'type': 'at', 'data': {'qq': bot_id}}]
    at_only_rendered = render_text_preserving_context_mentions('@2267236706', at_only, bot_id)
    assert at_only_rendered == '@2267236706', at_only_rendered

    leon_id = '534612161'
    leon_segments = [
        {'type': 'at', 'data': {'qq': leon_id, 'name': 'LeonYellow'}},
        {'type': 'text', 'data': {'text': ' JSON验收-L'}},
    ]
    leon_envelope = normalize_snowluma_event(
        {
            'post_type': 'message',
            'message_type': 'group',
            'group_id': 1072756612,
            'user_id': 2728549930,
            'self_id': int(leon_id),
            'message_id': 987654321,
            'message': leon_segments,
            'sender': {'nickname': 'LeonFreeman', 'card': 'LeonFreeman'},
        },
        'group',
    )
    leon_turn = build_inbound_turn(leon_envelope, {'message': leon_segments}, {'trigger': {'self_id': leon_id}})
    assert leon_turn['mentioned'] is True
    assert leon_turn['raw_text'] == '@534612161 JSON验收-L', leon_turn['raw_text']
    assert leon_turn['clean_content'] == leon_turn['raw_text'], leon_turn['clean_content']
    assert leon_turn['message_segments'] == leon_segments, leon_turn['message_segments']
    assert '@Alyx' not in leon_turn['clean_content'], leon_turn['clean_content']


def test_mentions_keep_real_ids_in_active_message_and_unread_text():
    from app.adapters.snowluma_adapter import snowluma_message_to_text
    from alyx_interaction_runtime.app.air_model_request import message_text_for_payload
    from alyx_interaction_runtime.app.mention_rendering import render_group_observation_text

    segments = [
        {'type': 'at', 'data': {'qq': '2267236706', 'name': '机器人'}},
        {'type': 'text', 'data': {'text': ' 帮我问问 '}},
        {'type': 'at', 'data': {'qq': '123456789', 'display': '目标用户'}},
        {'type': 'text', 'data': {'text': ' 今天来不来'}},
    ]
    expected = '@2267236706 帮我问问 @123456789 今天来不来'
    for message in [
        segments,
        '[CQ:at,qq=2267236706,name=机器人] 帮我问问 [CQ:at,name=目标用户,qq=123456789] 今天来不来',
        expected,
    ]:
        envelope = normalize_snowluma_event({
            'post_type': 'message', 'message_type': 'group', 'group_id': 1072756612,
            'user_id': 534612161, 'self_id': 2267236706, 'message_id': 42,
            'message': message, 'sender': {'nickname': 'Leon'},
        }, 'group')
        turn = build_inbound_turn(envelope, {'message': message}, {'trigger': {'self_id': '2267236706'}})
        assert turn['raw_text'] == turn['clean_content'] == expected
        prompt = message_text_for_payload({
            'current_user_message': turn['clean_content'],
            'current_speaker': {'user_id': '534612161', 'group_id': '1072756612', 'message_id': '42'},
        })
        assert prompt.split('【主动对话消息】')[1].endswith(expected)
        assert render_group_observation_text(turn['raw_text'], turn['message_segments'],
                                             '2267236706', [], include_stickers=False, message_id='42') == expected
    assert snowluma_message_to_text('[CQ:at,qq=all] 来看看') == '@all 来看看'
    assert snowluma_message_to_text('[CQ:at,name=未知号码] 来看看') == '@未知号码 来看看'


if __name__ == '__main__':
    main()
