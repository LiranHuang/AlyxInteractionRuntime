#!/usr/bin/env python3
"""Private QQ events carry no sender block, so the nickname must be resolved."""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / 'alyx_interaction_runtime'))

from app.adapters import snowluma_inbound  # noqa: E402
from app.adapters.snowluma_inbound import normalize_snowluma_event  # noqa: E402


def _private_event(user_id: str = '982999787') -> dict:
    return {
        'post_type': 'message',
        'message_type': 'private',
        'user_id': user_id,
        'self_id': '2267236706',
        'message_id': '1171197760',
        'raw_message': '请看这张图片',
        'message': [{'type': 'text', 'data': {'text': '请看这张图片'}}],
    }


class _Client:
    def __init__(self, identity: dict) -> None:
        self.identity = identity
        self.calls: list[str] = []

    def get_stranger_identity(self, user_id: str, no_cache: bool = False) -> dict:
        self.calls.append(str(user_id))
        return dict(self.identity)


def test_private_event_without_sender_resolves_the_speaker_nickname() -> None:
    snowluma_inbound._PRIVATE_NICKNAME_CACHE.clear()
    client = _Client({'ok': True, 'nickname': 'finalending'})
    with patch('alyx_interaction_runtime.app.snowluma_client.get_snowluma_client', lambda: client):
        envelope = normalize_snowluma_event(_private_event(), 'qq_private_default')

    assert client.calls == ['982999787']
    assert envelope['user_ref']['display_name'] == 'finalending'
    assert envelope['metadata']['sender_nickname'] == 'finalending'
    assert envelope['metadata']['nickname'] == 'finalending'


def test_resolved_nickname_is_cached_per_peer() -> None:
    snowluma_inbound._PRIVATE_NICKNAME_CACHE.clear()
    client = _Client({'ok': True, 'nickname': 'finalending'})
    with patch('alyx_interaction_runtime.app.snowluma_client.get_snowluma_client', lambda: client):
        normalize_snowluma_event(_private_event(), 'qq_private_default')
        normalize_snowluma_event(_private_event(), 'qq_private_default')

    assert client.calls == ['982999787']


def test_failed_lookup_keeps_the_uid_and_caches_the_miss() -> None:
    snowluma_inbound._PRIVATE_NICKNAME_CACHE.clear()
    client = _Client({'ok': False, 'nickname': '', 'error': 'snowluma_api_failed'})
    with patch('alyx_interaction_runtime.app.snowluma_client.get_snowluma_client', lambda: client):
        first = normalize_snowluma_event(_private_event(), 'qq_private_default')
        second = normalize_snowluma_event(_private_event(), 'qq_private_default')

    assert first['metadata']['sender_nickname'] == ''
    assert first['user_ref']['display_name'] == '982999787'
    assert second['user_ref']['display_name'] == '982999787'
    assert client.calls == ['982999787']


def test_group_event_keeps_the_sender_block_without_a_stranger_lookup() -> None:
    snowluma_inbound._PRIVATE_NICKNAME_CACHE.clear()
    client = _Client({'ok': True, 'nickname': 'should-not-be-used'})
    event = {
        'post_type': 'message',
        'message_type': 'group',
        'group_id': '111840729',
        'user_id': '534612161',
        'self_id': '2267236706',
        'message_id': '-952037918',
        'raw_message': 'hi',
        'sender': {'nickname': 'LeonYellow', 'card': 'Leon', 'role': 'owner'},
        'message': [{'type': 'text', 'data': {'text': 'hi'}}],
    }
    with patch('alyx_interaction_runtime.app.snowluma_client.get_snowluma_client', lambda: client):
        envelope = normalize_snowluma_event(event, 'qq_group_default')

    assert client.calls == []
    assert envelope['metadata']['sender_nickname'] == 'LeonYellow'
    assert envelope['user_ref']['display_name'] == 'LeonYellow'
