from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'qq_agent_service'))
sys.path.insert(0, str(ROOT))

from app.adapters.snowluma_inbound import normalize_snowluma_event
from app.inbound_turn import build_inbound_turn
from qq_agent_service.app import router
from qq_agent_service.app.mention_rendering import render_text_preserving_context_mentions


def main() -> None:
    bot_id = '2267236706'
    segments = [
        {'type': 'at', 'data': {'qq': bot_id}},
        {'type': 'text', 'data': {'text': ' 帮我问问 '}},
        {'type': 'at', 'data': {'qq': '123456789', 'name': '目标用户'}},
        {'type': 'text', 'data': {'text': ' 今天来不来'}},
    ]

    rendered = render_text_preserving_context_mentions('@2267236706 帮我问问 @目标用户 今天来不来', segments, bot_id)
    assert '@Alyx' in rendered, rendered
    assert '@2267236706' not in rendered, rendered
    assert '@目标用户' in rendered, rendered
    assert '帮我问问' in rendered and '今天来不来' in rendered, rendered

    router_text = router._text_with_non_bot_at_mentions('@2267236706 帮我问问 @目标用户 今天来不来', segments, bot_id)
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
    assert turn['clean_content'] == rendered, turn['clean_content']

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
    assert at_only_rendered == '@Alyx', at_only_rendered


if __name__ == '__main__':
    main()
