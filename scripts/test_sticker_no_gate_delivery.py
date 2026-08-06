#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from qq_agent_service.app import outbound_service as outbound
from qq_agent_service.app import sticker_service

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


def test_private_sticker_resolves_to_image_segment() -> None:
    def run():
        segments = outbound.build_reply_segments(
            f'给主人看喵 {TOKEN}',
            source='test_sticker_no_gate',
            target_id='534612161',
            is_group=False,
        )
        images = [seg for seg in segments if seg.get('type') == 'image']
        assert len(images) == 1
        path = Path(str(images[0].get('data', {}).get('file') or ''))
        assert path.name == 'alyx_bestfriend_osakaka_shy_bedroom.jpg'
        assert path.exists()
    _with_affinity('best_friend', run)


def test_neutral_private_sticker_resolves_to_image_segment() -> None:
    def run():
        segments = outbound.build_reply_segments(
            f'给主人看喵 {TOKEN}',
            source='test_sticker_no_gate',
            target_id='3151028639',
            is_group=False,
        )
        images = [seg for seg in segments if seg.get('type') == 'image']
        assert len(images) == 1
        path = Path(str(images[0].get('data', {}).get('file') or ''))
        assert path.name == 'alyx_bestfriend_osakaka_shy_bedroom.jpg'
        assert path.exists()
    _with_affinity('neutral', run)


def test_legacy_chinese_sticker_alias_resolves_to_image_segment() -> None:
    assert sticker_service.has_sticker_token('收到喵 [sticker:认真点头]')
    parts = sticker_service.split_text_and_stickers('收到喵 [sticker:认真点头]', affinity_level='neutral')
    stickers = [part for part in parts if part.get('type') == 'sticker']
    assert len(stickers) == 1
    assert Path(stickers[0]['path']).name == 'cat_meme_thanks.jpg'


if __name__ == '__main__':
    test_private_sticker_resolves_to_image_segment()
    test_neutral_private_sticker_resolves_to_image_segment()
    test_legacy_chinese_sticker_alias_resolves_to_image_segment()
    print('OK: sticker no-gate delivery verified')
