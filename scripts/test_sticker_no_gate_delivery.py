#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from qq_agent_service.app import outbound_service as outbound
from plugins.persona_progression import sticker_presentation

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
        assert path.name in {
            'alyx_uneasy_clutch_blush_01.jpg',
            'alyx_uneasy_clutch_blush_02.jpg',
            'alyx_uneasy_clutch_blush_03.jpg',
        }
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
        assert path.name in {
            'alyx_uneasy_clutch_blush_01.jpg',
            'alyx_uneasy_clutch_blush_02.jpg',
            'alyx_uneasy_clutch_blush_03.jpg',
        }
        assert path.exists()
    _with_affinity('neutral', run)


def test_live_cat_shy_alias_resolves_to_image_segment() -> None:
    assert sticker_presentation.has_sticker_token('害羞喵 [sticker:cat_shy]')
    segments = outbound.build_reply_segments(
        '害羞喵 [sticker:cat_shy]',
        source='test_sticker_no_gate',
        target_id='3234387608',
        is_group=True,
    )
    images = [seg for seg in segments if seg.get('type') == 'image']
    assert len(images) == 1
    assert Path(str(images[0].get('data', {}).get('file') or '')).exists()


def test_observed_legacy_sticker_tokens_resolve_to_image_segments() -> None:
    observed = [
        'cat_smug',
        'cat_smile',
        'cat_peek',
        'cat_ready',
        'alyx_blush_shy_love',
        'alyx_shy_blush',
        'alyx_heart_overflow',
        'alyx_happy_tail',
        '害羞',
        '可爱',
        '笑哭',
    ]
    for sticker_id in observed:
        segments = outbound.build_reply_segments(
            f'收到 [sticker:{sticker_id}]',
            source='test_sticker_no_gate',
            target_id='3234387608',
            is_group=True,
        )
        images = [seg for seg in segments if seg.get('type') == 'image']
        assert len(images) == 1, sticker_id
        assert Path(str(images[0].get('data', {}).get('file') or '')).exists(), sticker_id


if __name__ == '__main__':
    test_private_sticker_resolves_to_image_segment()
    test_neutral_private_sticker_resolves_to_image_segment()
    test_live_cat_shy_alias_resolves_to_image_segment()
    test_observed_legacy_sticker_tokens_resolve_to_image_segments()
    print('OK: sticker no-gate delivery verified')
