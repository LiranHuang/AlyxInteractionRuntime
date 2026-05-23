#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
mention_spec = importlib.util.spec_from_file_location('mention_parse', ROOT / 'app' / 'mention_parse.py')
mention_module = importlib.util.module_from_spec(mention_spec)
assert mention_spec and mention_spec.loader
mention_spec.loader.exec_module(mention_module)
extract_textual_bot_mention = mention_module.extract_textual_bot_mention

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / 'qq_agent_service') not in sys.path:
    sys.path.insert(1, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app.router import _extract_textual_bot_mention as router_extract_textual_bot_mention


def test_textual_at_alyx_with_parenthetical_suffix() -> None:
    sample = '@Alyx(稳定性测试中) 我曾经守卫过泸定桥'
    hit, source, prefix, clean = extract_textual_bot_mention(sample)
    router_hit, router_source, router_prefix, router_clean = router_extract_textual_bot_mention(sample)
    assert hit is True
    assert source == 'textual_at'
    assert prefix == '@Alyx(稳定性测试中)'
    assert clean == '我曾经守卫过泸定桥'
    assert router_hit is True
    assert router_source == 'textual_at'
    assert router_prefix == '@Alyx(稳定性测试中)'
    assert router_clean == '我曾经守卫过泸定桥'


def test_textual_at_alyx_without_suffix() -> None:
    sample = '@Alyx 你好'
    hit, source, prefix, clean = extract_textual_bot_mention(sample)
    router_hit, router_source, router_prefix, router_clean = router_extract_textual_bot_mention(sample)
    assert hit is True
    assert source == 'textual_at'
    assert prefix == '@Alyx'
    assert clean == '你好'
    assert router_hit is True
    assert router_source == 'textual_at'
    assert router_prefix == '@Alyx'
    assert router_clean == '你好'


def test_textual_at_other_user_is_not_alyx() -> None:
    sample = '@Bob(稳定性测试中) 你好'
    hit, source, prefix, clean = extract_textual_bot_mention(sample)
    router_hit, router_source, router_prefix, router_clean = router_extract_textual_bot_mention(sample)
    assert hit is False
    assert source == 'none'
    assert clean == '@Bob(稳定性测试中) 你好'
    assert router_hit is False
    assert router_source == 'none'
    assert router_clean == '@Bob(稳定性测试中) 你好'


if __name__ == '__main__':
    test_textual_at_alyx_with_parenthetical_suffix()
    test_textual_at_alyx_without_suffix()
    test_textual_at_other_user_is_not_alyx()
    print('OK')
