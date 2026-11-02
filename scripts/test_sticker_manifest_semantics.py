#!/usr/bin/env python3
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from plugins.persona_progression import sticker_presentation

MANIFEST_PATH = Path(__file__).resolve().parents[1] / 'alyx_interaction_runtime' / 'assets' / 'stickers' / 'manifest.json'
STICKER_ROOT = MANIFEST_PATH.parent
ALYX_ROOT = STICKER_ROOT / 'alyx_self'
ALLOWED_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.gif'}


def _manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding='utf-8'))


def _variants(item: dict) -> list[str]:
    return [str(value) for value in item.get('variants', []) if str(value).strip()]


def test_all_alyx_files_are_reachable_once_with_no_stale_physical_names() -> None:
    data = _manifest()
    indexed = [
        variant for item in data['stickers'].values()
        if item.get('layer') == 'alyx_self'
        for variant in _variants(item)
    ]
    physical = sorted(f'alyx_self/{path.name}' for path in ALYX_ROOT.iterdir() if path.is_file())
    assert len(physical) == 40
    assert Counter(indexed) == Counter(physical)
    assert all(count == 1 for count in Counter(indexed).values())
    stale = {
        'alyx_flustered_panic', 'alyx_liked_confession_blush_heartbeat',
        'alyx_pitiful_cajole', 'alyx_shy_attention', 'alyx_shy_averted',
        'alyx_shy_bedroom', 'alyx_shy_nervous', 'alyx_smug_sparkle',
    }
    assert not any(any(token in Path(name).stem for token in stale) for name in physical)


def test_categories_are_valid_and_nonexclusive() -> None:
    data = _manifest()
    stickers, categories = data['stickers'], data['categories']
    required = {
        'happy', 'cute', 'playful', 'shy', 'love', 'angry', 'pout', 'surprised',
        'confused', 'curious', 'nervous', 'flustered', 'proud', 'smug', 'affection',
        'heart', 'comfort', 'sleepy', 'speechless', 'annoyed', 'warning', 'thanks',
        'greeting', 'excited', 'tease',
    }
    assert required <= set(categories)
    memberships = Counter()
    for category, ids in categories.items():
        assert re.fullmatch(r'[a-z0-9_-]{1,64}', category)
        assert isinstance(ids, list) and ids
        assert len(ids) == len(set(ids)), category
        for sid in ids:
            assert sid in stickers, f'{category}: {sid}'
            memberships[sid] += 1
    assert any(memberships[sid] > 1 for sid, item in stickers.items() if item.get('layer') == 'alyx_self')
    emotion_families = set(categories) - {'alyx_self', 'generic_meme'}
    for sid, item in stickers.items():
        if item.get('layer') != 'alyx_self':
            continue
        for tag in item.get('tags', []):
            if tag in emotion_families:
                assert sid in categories[tag], f'{sid} tag {tag} must route through its family'


def test_visual_consolidations_and_splits_are_canonical() -> None:
    stickers = _manifest()['stickers']
    finger = stickers['alyx_shy_finger_bite_blush']
    assert len(_variants(finger)) == 5
    assert all('finger_bite_blush' in path for path in _variants(finger))
    assert {'alyx_liked_confession_blush_heartbeat', 'alyx_shy_attention', 'alyx_shy_averted', 'alyx_shy_nervous'} & set(sticker_presentation.LEGACY_STICKER_ALIASES)

    assert len(_variants(stickers['alyx_shocked_clutch_blush'])) == 1
    assert len(_variants(stickers['alyx_uneasy_clutch_blush'])) == 3
    assert len(_variants(stickers['alyx_smug_confident_sparkle'])) == 4
    assert len(_variants(stickers['alyx_delighted_starry_eyes'])) == 1
    assert 'alyx_flustered_panic' not in stickers
    assert 'alyx_smug_sparkle' not in stickers


def test_happy_routes_to_every_intended_alyx_expression() -> None:
    data = _manifest()
    expected = {
        'alyx_cute_happy_enjoy', 'alyx_cute_playful_greeting', 'alyx_cheerful_wave',
        'alyx_excited_surprised', 'alyx_happy_heart_clasp', 'alyx_happy_sparkle_smile',
        'alyx_smug_confident_sparkle', 'alyx_delighted_starry_eyes',
    }
    assert expected <= set(data['categories']['happy'])
    resolved = {
        sticker_presentation.resolve_sticker_path('happy', affinity_level='neutral').name
        for _ in range(120)
    }
    expected_files = {
        Path(variant).name for sid in expected
        for variant in _variants(data['stickers'][sid])
    }
    assert expected_files <= resolved


def test_thanks_is_a_random_multi_child_alyx_family() -> None:
    data = _manifest()
    expected = {
        'alyx_cute_happy_enjoy',
        'alyx_cheerful_wave',
        'alyx_happy_heart_clasp',
        'alyx_happy_sparkle_smile',
    }
    assert set(data['categories']['thanks']) == expected
    assert all(data['stickers'][sid]['identity'] == 'alyx_self' for sid in expected)
    assert all('thanks' in data['stickers'][sid]['tags'] for sid in expected)

    sticker_presentation._RECENT_STICKERS.clear()
    try:
        with patch.object(sticker_presentation.random, 'choice', side_effect=lambda pool: pool[-1]) as choose:
            resolved = sticker_presentation.resolve_sticker_path('thanks', affinity_level='neutral')
        candidates = choose.call_args.args[0]
        assert len({sid for sid, _file in candidates}) == len(expected)
        assert resolved and resolved.is_file()
    finally:
        sticker_presentation._RECENT_STICKERS.clear()


def test_manifest_items_and_legacy_tokens_resolve() -> None:
    data = _manifest()
    for sid, item in data['stickers'].items():
        assert item['category'] and item['description'] and item['mood'] and item['fit_when'] and item['avoid_when'], sid
        assert item['tags'] and all(str(tag).strip() for tag in item['tags']), sid
        for variant in _variants(item):
            assert not Path(variant).is_absolute() and '..' not in Path(variant).parts
            assert Path(variant).suffix.lower() in ALLOWED_EXTENSIONS
            assert (STICKER_ROOT / variant).is_file(), (sid, variant)
    for legacy in (
        'alyx_flustered_panic', 'alyx_liked_confession_blush_heartbeat', 'alyx_pitiful_cajole',
        'alyx_shy_attention', 'alyx_shy_averted', 'alyx_shy_bedroom', 'alyx_shy_nervous',
        'alyx_smug_sparkle', 'alyx_bestfriend_osakaka_smug_sparkle',
    ):
        path = sticker_presentation.resolve_sticker_path(legacy)
        assert path and path.is_file(), legacy


def test_resolved_asset_is_manifest_relative() -> None:
    relative = sticker_presentation.resolve_sticker_asset('cat_shy', affinity_level='neutral')
    assert relative and not Path(relative).is_absolute() and '..' not in Path(relative).parts
    assert (STICKER_ROOT / relative).is_file()


if __name__ == '__main__':
    test_all_alyx_files_are_reachable_once_with_no_stale_physical_names()
    test_categories_are_valid_and_nonexclusive()
    test_visual_consolidations_and_splits_are_canonical()
    test_happy_routes_to_every_intended_alyx_expression()
    test_thanks_is_a_random_multi_child_alyx_family()
    test_manifest_items_and_legacy_tokens_resolve()
    test_resolved_asset_is_manifest_relative()
    print('OK: Alyx multifamily sticker manifest verified')
