#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.interaction_trigger.plugin import classify_conversation_trigger, extract_textual_bot_mention


def test_textual_at_alyx_with_parenthetical_suffix() -> None:
    sample = '@Alyx(稳定性测试中) 我曾经守卫过泸定桥'
    hit, source, prefix, clean = extract_textual_bot_mention(sample)
    assert hit is True
    assert source == 'textual_at'
    assert prefix == '@Alyx(稳定性测试中)'
    assert clean == sample
    assert classify_conversation_trigger({'scene': 'group', 'content': sample})['triggered'] is True


def test_textual_at_alyx_without_suffix() -> None:
    sample = '@Alyx 你好'
    hit, source, prefix, clean = extract_textual_bot_mention(sample)
    assert hit is True
    assert source == 'textual_at'
    assert prefix == '@Alyx'
    assert clean == sample
    assert classify_conversation_trigger({'scene': 'group', 'content': sample})['triggered'] is True


def test_textual_at_other_user_is_not_alyx() -> None:
    sample = '@Bob(稳定性测试中) 你好'
    hit, source, prefix, clean = extract_textual_bot_mention(sample)
    assert hit is False
    assert source == 'none'
    assert clean == '@Bob(稳定性测试中) 你好'
    assert classify_conversation_trigger({'scene': 'group', 'content': sample})['triggered'] is False


if __name__ == '__main__':
    test_textual_at_alyx_with_parenthetical_suffix()
    test_textual_at_alyx_without_suffix()
    test_textual_at_other_user_is_not_alyx()
    print('OK')
