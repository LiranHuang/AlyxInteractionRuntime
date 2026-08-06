#!/usr/bin/env python3
from __future__ import annotations

import json
from pathlib import Path

from qq_agent_service.app import sticker_service

MANIFEST_PATH = Path(__file__).resolve().parents[1] / 'qq_agent_service' / 'assets' / 'stickers' / 'manifest.json'


def _manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding='utf-8'))


def test_shy_semantic_resolves_to_alyx_self_only() -> None:
    data = _manifest()
    shy_ids = data['categories'].get('shy')
    assert shy_ids, 'shy category should override broad tag fallback'
    assert 'cat_meme_blue_catgirl_shy_thinking' not in shy_ids
    for sid in shy_ids:
        item = data['stickers'][sid]
        assert item.get('identity') == 'alyx_self'
        assert 'shy' in {str(tag).lower() for tag in item.get('tags', [])}

    part = sticker_service.split_text_and_stickers('[sticker:shy]', affinity_level='neutral')[0]
    assert part['type'] == 'sticker'
    assert Path(part['path']).name in {
        data['stickers'][sid]['file']
        for sid in shy_ids
        if not data['stickers'][sid].get('min_affinity_level')
    }


def test_visual_semantics_use_canonical_ids_and_legacy_aliases() -> None:
    data = _manifest()
    stickers = data['stickers']
    assert 'alyx_soft_blush_response' in stickers
    assert 'alyx_kiss_love_affection' not in stickers
    assert 'alyx_bestfriend_flustered_panic' in stickers
    assert 'alyx_bestfriend_excited_greeting' not in stickers
    assert 'cat_doubtful_body' in stickers
    assert 'cat_confident_body' not in stickers

    assert sticker_service.resolve_sticker_path('alyx_kiss_love_affection').name == 'alyx_kiss_love_affection.jpg'
    assert sticker_service.resolve_sticker_path('alyx_bestfriend_excited_greeting', affinity_level='best_friend').name == 'alyx_bestfriend_flustered_panic.jpg'
    assert sticker_service.resolve_sticker_path('cat_confident_body').name == 'cat_doubtful_body.webp'


def test_kiss_and_doubtful_semantics_match_visible_images() -> None:
    data = _manifest()
    soft = data['stickers']['alyx_soft_blush_response']
    soft_text = json.dumps(soft, ensure_ascii=False)
    assert 'kiss' not in {str(tag).lower() for tag in soft.get('tags', [])}
    assert '亲吻' not in soft.get('category', '')
    assert '亲吻' not in soft.get('description', '')
    assert '飞吻' in soft.get('avoid_when', '')
    assert sticker_service.resolve_sticker_path('kiss').name == 'alyx_bestfriend_osakaka_blow_kiss_love.jpg'

    doubtful = data['stickers']['cat_doubtful_body']
    doubtful_text = json.dumps(doubtful, ensure_ascii=False)
    assert '将信将疑' in doubtful_text
    assert '自信得很' not in doubtful_text
    assert 'confident' not in {str(tag).lower() for tag in doubtful.get('tags', [])}


if __name__ == '__main__':
    test_shy_semantic_resolves_to_alyx_self_only()
    test_visual_semantics_use_canonical_ids_and_legacy_aliases()
    test_kiss_and_doubtful_semantics_match_visible_images()
    print('OK: sticker manifest semantics verified')
