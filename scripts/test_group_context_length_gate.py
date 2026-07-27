#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from qq_agent_service.app import group_memory_service
from qq_agent_service.app import group_recent_context_service


def test_group_memory_skips_messages_over_300_chars() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        old_root = group_memory_service.GROUP_MEMORY_ROOT
        old_log = group_memory_service.LOG_PATH
        try:
            group_memory_service.GROUP_MEMORY_ROOT = root / 'group_memory'
            group_memory_service.LOG_PATH = root / 'qqagent.log'
            wrote_long = group_memory_service.append_group_memory(
                '100',
                '200',
                '长' * 301,
                message_id='long-msg',
                timestamp='2026-06-30 18:00',
            )
            wrote_exact = group_memory_service.append_group_memory(
                '100',
                '200',
                '短' * 300,
                message_id='exact-msg',
                timestamp='2026-06-30 18:01',
            )
        finally:
            group_memory_service.GROUP_MEMORY_ROOT = old_root
            group_memory_service.LOG_PATH = old_log

        memory_file = root / 'group_memory' / 'group_memory_100_2026-06-30.md'
        content = memory_file.read_text(encoding='utf-8')
        assert wrote_long is False
        assert wrote_exact is True
        assert 'long-msg' not in content
        assert 'exact-msg' in content
        assert '短' * 300 in content


def test_group_recent_context_skips_messages_over_300_chars() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        old_memory_root = group_recent_context_service.get_qqmanager_memory_root
        try:
            group_recent_context_service.get_qqmanager_memory_root = lambda: root
            group_recent_context_service.record_group_recent_context('100', '200', role='user', text='长' * 301, message_id='long-msg')
            group_recent_context_service.record_group_recent_context('100', '200', role='user', text='短' * 300, message_id='exact-msg')
        finally:
            group_recent_context_service.get_qqmanager_memory_root = old_memory_root

        context_file = root / 'group_recent_context' / '100.md'
        content = context_file.read_text(encoding='utf-8')
        assert 'long-msg' not in content
        assert 'exact-msg' in content
        assert '短' * 300 in content


def test_group_recent_context_trims_long_assistant_replies_for_next_tick_context() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        old_memory_root = group_recent_context_service.get_qqmanager_memory_root
        try:
            group_recent_context_service.get_qqmanager_memory_root = lambda: root
            group_recent_context_service.record_group_recent_context('100', '2267236706', role='assistant', text='回' * 364, message_id='bot-long-msg')
            ctx = group_recent_context_service.get_group_recent_context('100', limit=5)
        finally:
            group_recent_context_service.get_qqmanager_memory_root = old_memory_root

        assert len(ctx['entries']) == 1
        item = ctx['entries'][0]
        assert item['role'] == 'assistant'
        assert item['message_id'] == 'bot-long-msg'
        assert len(item['text']) == 300
        assert item['text'].endswith('…')


if __name__ == '__main__':
    test_group_memory_skips_messages_over_300_chars()
    test_group_recent_context_skips_messages_over_300_chars()
    test_group_recent_context_trims_long_assistant_replies_for_next_tick_context()
    print('OK: group context length gate verified')
