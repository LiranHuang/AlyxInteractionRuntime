#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from qq_agent_service.app import outbound_service as outbound

TOKEN = '[[sticker:alyx_bestfriend_osakaka_shy_bedroom]]'


def _with_affinity(level: str, fn):
    old_load = outbound.load_user_profile
    old_get = outbound.get_affinity_context
    try:
        outbound.load_user_profile = lambda uid: {'user_id': str(uid), 'affinity': {'score': 95}}
        outbound.get_affinity_context = lambda profile: {'score': 95, 'level': level}
        return fn()
    finally:
        outbound.load_user_profile = old_load
        outbound.get_affinity_context = old_get


def test_best_friend_private_sticker_resolves_to_image_segment() -> None:
    def run():
        segments = outbound.build_reply_segments(
            f'给主人看喵 {TOKEN}',
            source='test_sticker_gate',
            target_id='534612161',
            is_group=False,
        )
        images = [seg for seg in segments if seg.get('type') == 'image']
        assert len(images) == 1
        path = Path(str(images[0].get('data', {}).get('file') or ''))
        assert path.name == 'alyx_bestfriend_osakaka_shy_bedroom.jpg'
        assert path.exists()
    _with_affinity('best_friend', run)


def test_neutral_private_sticker_gate_drops_image() -> None:
    def run():
        segments = outbound.build_reply_segments(
            f'给主人看喵 {TOKEN}',
            source='test_sticker_gate',
            target_id='3151028639',
            is_group=False,
        )
        assert not [seg for seg in segments if seg.get('type') == 'image']
    _with_affinity('neutral', run)


if __name__ == '__main__':
    test_best_friend_private_sticker_resolves_to_image_segment()
    test_neutral_private_sticker_gate_drops_image()
    print('OK: sticker affinity gate delivery verified')
