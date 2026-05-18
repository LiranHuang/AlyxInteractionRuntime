#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.skills import deer_checkin


def test_signin_alias_parses_as_self_sign():
    parsed = deer_checkin._parse('签到', {'message_segments': []})
    assert parsed == {'kind': 'sign', 'mentions': []}


def test_signin_alias_with_mention_parses_as_help_sign():
    parsed = deer_checkin._parse('签到 @Alice', {'message_segments': [{'type': 'at', 'data': {'qq': '10001', 'name': 'Alice'}}]})
    assert parsed == {'kind': 'help_sign', 'mentions': [{'user_id': '10001', 'name': 'Alice'}]}


def test_help_text_lists_signin_alias():
    text = deer_checkin._help_text()
    assert '签到 / 鹿 / 🦌 / 鹿管' in text


if __name__ == '__main__':
    test_signin_alias_parses_as_self_sign()
    test_signin_alias_with_mention_parses_as_help_sign()
    test_help_text_lists_signin_alias()
    print('ok')
