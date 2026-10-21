#!/usr/bin/env python3
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.envelope import normalize_snowluma_event
from plugins.all_members_counter import runtime as counter


def _reset_state(tmp: Path) -> None:
    counter.STATE_DIR = tmp
    counter.COUNTS_PATH = tmp / 'counts.json'
    counter.SEEN_PATH = tmp / 'seen_messages.json'
    counter.ARCHIVE_PATH = tmp / 'archive.jsonl'
    counter.LOG_PATH = tmp / 'qqagent.log'
    counter._cfg = lambda: {'enabled': True, 'warning_thresholds': [3, 6], 'severe_threshold': 6, 'timezone': 'Asia/Shanghai'}  # type: ignore[method-assign]
    counter._group_allowed = lambda group_id: True  # type: ignore[method-assign]


def _ctx(*, role: str = 'admin', segments: list[dict] | None = None, message_id: str = 'm1') -> dict:
    return {
        'scene': 'group',
        'group_id': '10001',
        'user_id': '20001',
        'sender_role': role,
        'message_segments': segments if segments is not None else [{'type': 'at', 'data': {'qq': 'all', 'name': '全体成员'}}],
        'message_id': message_id,
        'raw_text': '@全体成员 开会',
    }


def test_plain_text_all_members_does_not_count() -> None:
    with tempfile.TemporaryDirectory() as d:
        _reset_state(Path(d))
        result = counter.try_handle('@全体成员 开会', _ctx(segments=[], message_id='plain'))
        assert result is None
        assert not counter.COUNTS_PATH.exists()


def test_non_admin_real_all_members_does_not_count() -> None:
    with tempfile.TemporaryDirectory() as d:
        _reset_state(Path(d))
        result = counter.try_handle('@全体成员 开会', _ctx(role='member', message_id='member-real'))
        assert result is None
        assert not counter.COUNTS_PATH.exists()


def test_admin_real_all_members_counts() -> None:
    with tempfile.TemporaryDirectory() as d:
        _reset_state(Path(d))
        result = counter.try_handle('@全体成员 开会', _ctx(role='admin', message_id='admin-real'))
        assert isinstance(result, dict)
        assert result.get('handled') is True
        assert '本周你已使用 @全体 1 次。' in str(result.get('reply') or '')
        stats = counter._load_json(counter.COUNTS_PATH, {})
        week = counter._week_id()
        assert stats[week]['10001']['20001']['count'] == 1


def test_snowluma_envelope_preserves_sender_role() -> None:
    envelope = normalize_snowluma_event({
        'post_type': 'message',
        'message_type': 'group',
        'group_id': 10001,
        'user_id': 20001,
        'self_id': 30001,
        'sender': {'nickname': 'Alice', 'card': '干部Alice', 'role': 'admin'},
        'message': [{'type': 'at', 'data': {'qq': 'all', 'name': '全体成员'}}, {'type': 'text', 'data': {'text': ' 开会'}}],
    }, 'group')
    assert envelope['metadata']['sender_role'] == 'admin'


if __name__ == '__main__':
    test_plain_text_all_members_does_not_count()
    test_non_admin_real_all_members_does_not_count()
    test_admin_real_all_members_counts()
    test_snowluma_envelope_preserves_sender_role()
    print('OK')
