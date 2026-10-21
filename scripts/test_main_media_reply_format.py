#!/usr/bin/env python3
from __future__ import annotations

from app import main


def test_group_media_reply_is_not_prefixed_before_outbound_parser() -> None:
    reply = 'MEDIA:/tmp/assets.jpg'
    formatted = main._format_group_reply(reply, '534612161', 'group', 'LeonYellow')
    assert formatted == reply
    assert not formatted.startswith('@LeonYellow MEDIA:')


def test_group_audio_reply_is_not_prefixed_before_outbound_parser() -> None:
    reply = 'AUDIO:/tmp/voice.wav'
    formatted = main._format_group_reply(reply, '534612161', 'group', 'LeonYellow')
    assert formatted == reply
    assert not formatted.startswith('@LeonYellow AUDIO:')


def test_group_text_reply_still_gets_plain_mention_prefix() -> None:
    formatted = main._format_group_reply('收到喵', '534612161', 'group', 'LeonYellow')
    assert formatted == '@534612161 收到喵'


def test_group_text_reply_keeps_explicit_qq_at_prefix() -> None:
    formatted = main._format_group_reply('@1677023143 收到喵', '534612161', 'group', 'LeonYellow')
    assert formatted == '@1677023143 收到喵'


def test_group_captioned_media_keeps_standalone_media_line() -> None:
    formatted = main._format_group_reply('资产图来了\nMEDIA:/tmp/assets.jpg', '534612161', 'group', 'LeonYellow')
    assert formatted == '@534612161 资产图来了\nMEDIA:/tmp/assets.jpg'


def test_observed_quote_context_uses_snowluma_raw_message_id() -> None:
    ctx = main._observed_quote_reply_context(
        {
            'message_id': 'snowluma-in-internal-id',
            'metadata': {'raw_message_id': 1481369826},
        },
        user_id='389465980',
    )
    assert ctx['inbound_message_id'] == 'snowluma-in-internal-id'
    assert ctx['quote_message_id'] == '1481369826'


def test_skill_reply_delivery_payload_reads_suppress_quote() -> None:
    payload = main._skill_reply_delivery_payload([
        {'event_type': 'skill_reply_delivery', 'payload': {'suppress_quote': True}},
    ])
    assert payload == {'suppress_quote': True}


if __name__ == '__main__':
    test_group_media_reply_is_not_prefixed_before_outbound_parser()
    test_group_audio_reply_is_not_prefixed_before_outbound_parser()
    test_group_text_reply_still_gets_plain_mention_prefix()
    test_group_captioned_media_keeps_standalone_media_line()
    test_observed_quote_context_uses_snowluma_raw_message_id()
    test_skill_reply_delivery_payload_reads_suppress_quote()
    print('OK: main media reply formatting verified')
