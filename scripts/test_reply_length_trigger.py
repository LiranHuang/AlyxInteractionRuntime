#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.app import async_reply, manager_core


def test_manager_core_chat_long_triggers_only_above_ten_chars() -> None:
    old_load = manager_core.load_config
    try:
        manager_core.load_config = lambda: {'reply_policy': {'long_answer_trigger_chars': 10}}  # type: ignore[method-assign]
        assert manager_core.classify_task_type('一二三四五六七八九十') == 'chat'
        assert manager_core.classify_task_type('一二三四五六七八九十一') == 'chat_long'
    finally:
        manager_core.load_config = old_load  # type: ignore[method-assign]


def test_async_reply_defer_triggers_only_above_ten_chars() -> None:
    old_load = async_reply.load_config
    try:
        async_reply.load_config = lambda: {'reply_policy': {'long_answer_trigger_chars': 10}}  # type: ignore[method-assign]
        assert async_reply.should_defer_llm('一二三四五六七八九十', 'chat', cache_hit=False, skill_hit=False) == (False, 'short_message')
        assert async_reply.should_defer_llm('一二三四五六七八九十一', 'chat', cache_hit=False, skill_hit=False) == (True, 'long_chat')
    finally:
        async_reply.load_config = old_load  # type: ignore[method-assign]


if __name__ == '__main__':
    test_manager_core_chat_long_triggers_only_above_ten_chars()
    test_async_reply_defer_triggers_only_above_ten_chars()
    print('OK: reply length trigger is >10 chars')
