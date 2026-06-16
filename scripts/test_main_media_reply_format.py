#!/usr/bin/env python3
from __future__ import annotations

from app import main


def test_group_media_reply_is_not_prefixed_before_outbound_parser() -> None:
    reply = 'MEDIA:/tmp/assets.jpg'
    formatted = main._format_group_reply(reply, '534612161', 'group', 'LeonYellow')
    assert formatted == reply
    assert not formatted.startswith('@LeonYellow MEDIA:')


def test_group_text_reply_still_gets_plain_mention_prefix() -> None:
    formatted = main._format_group_reply('收到喵', '534612161', 'group', 'LeonYellow')
    assert formatted == '@LeonYellow 收到喵'


def test_group_captioned_media_keeps_standalone_media_line() -> None:
    formatted = main._format_group_reply('资产图来了\nMEDIA:/tmp/assets.jpg', '534612161', 'group', 'LeonYellow')
    assert formatted == '@LeonYellow 资产图来了\nMEDIA:/tmp/assets.jpg'


def test_observed_quote_context_uses_napcat_raw_message_id() -> None:
    ctx = main._observed_quote_reply_context(
        {
            'message_id': 'napcat-in-internal-id',
            'metadata': {'raw_message_id': 1481369826},
        },
        user_id='389465980',
    )
    assert ctx['inbound_message_id'] == 'napcat-in-internal-id'
    assert ctx['quote_message_id'] == '1481369826'


if __name__ == '__main__':
    test_group_media_reply_is_not_prefixed_before_outbound_parser()
    test_group_text_reply_still_gets_plain_mention_prefix()
    test_group_captioned_media_keeps_standalone_media_line()
    test_observed_quote_context_uses_napcat_raw_message_id()
    print('OK: main media reply formatting verified')
