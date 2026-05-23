#!/usr/bin/env python3
from __future__ import annotations

from app.mention_parse import extract_textual_bot_mention


def test_textual_at_alyx_with_parenthetical_suffix() -> None:
    hit, source, prefix, clean = extract_textual_bot_mention('@Alyx(稳定性测试中) 我曾经守卫过泸定桥')
    assert hit is True
    assert source == 'textual_at'
    assert prefix == '@Alyx(稳定性测试中)'
    assert clean == '我曾经守卫过泸定桥'


def test_textual_at_alyx_without_suffix() -> None:
    hit, source, prefix, clean = extract_textual_bot_mention('@Alyx 你好')
    assert hit is True
    assert source == 'textual_at'
    assert prefix == '@Alyx'
    assert clean == '你好'


def test_textual_at_other_user_is_not_alyx() -> None:
    hit, source, prefix, clean = extract_textual_bot_mention('@Bob(稳定性测试中) 你好')
    assert hit is False
    assert source == 'none'
    assert clean == '@Bob(稳定性测试中) 你好'


if __name__ == '__main__':
    test_textual_at_alyx_with_parenthetical_suffix()
    test_textual_at_alyx_without_suffix()
    test_textual_at_other_user_is_not_alyx()
    print('OK')
