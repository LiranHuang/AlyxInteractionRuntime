#!/usr/bin/env python3
from __future__ import annotations

import json
import re
from pathlib import Path

from qq_agent_service.app import sticker_service

MANIFEST_PATH = Path(__file__).resolve().parents[1] / 'qq_agent_service' / 'assets' / 'stickers' / 'manifest.json'
STICKER_ROOT = MANIFEST_PATH.parent
ALLOWED_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.gif'}


def _manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding='utf-8'))


def _variants(item: dict) -> list[str]:
    variants = item.get('variants')
    if isinstance(variants, list):
        return [str(value) for value in variants if str(value).strip()]
    file_name = str(item.get('file') or '').strip()
    return [file_name] if file_name else []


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
        Path(file_name).name
        for sid in shy_ids
        for file_name in _variants(data['stickers'][sid])
    }


def test_visual_semantics_use_canonical_ids_and_legacy_aliases() -> None:
    data = _manifest()
    stickers = data['stickers']
    assert 'alyx_soft_blush_response' in stickers
    assert 'alyx_kiss_love_affection' not in stickers
    assert 'alyx_flustered_panic' in stickers
    assert 'alyx_bestfriend_flustered_panic' not in stickers
    assert 'alyx_bestfriend_osakaka_shy_bedroom' not in stickers
    assert 'alyx_bestfriend_excited_greeting' not in stickers
    assert 'meme_doubtful' in stickers
    assert 'cat_doubtful_body' not in stickers
    assert 'cat_confident_body' not in stickers

    assert sticker_service.resolve_sticker_path('alyx_kiss_love_affection').name == 'alyx_soft_blush_response_01.jpg'
    assert sticker_service.resolve_sticker_path('alyx_bestfriend_flustered_panic', affinity_level='best_friend').name.startswith('alyx_flustered_panic_')
    assert sticker_service.resolve_sticker_path('cat_confident_body').name == 'meme_doubtful_01.webp'


def test_kiss_and_doubtful_semantics_match_visible_images() -> None:
    data = _manifest()
    soft = data['stickers']['alyx_soft_blush_response']
    soft_text = json.dumps(soft, ensure_ascii=False)
    assert 'kiss' not in {str(tag).lower() for tag in soft.get('tags', [])}
    assert '亲吻' not in soft.get('category', '')
    assert '亲吻' not in soft.get('description', '')
    assert '飞吻' in soft.get('avoid_when', '')
    assert sticker_service.resolve_sticker_path('kiss').name == 'alyx_blow_kiss_love_01.jpg'

    doubtful = data['stickers']['meme_doubtful']
    doubtful_text = json.dumps(doubtful, ensure_ascii=False)
    assert '将信将疑' in doubtful_text
    assert '自信得很' not in doubtful_text
    assert 'confident' not in {str(tag).lower() for tag in doubtful.get('tags', [])}


def test_manifest_paths_categories_and_active_files_are_indexed() -> None:
    data = _manifest()
    stickers = data['stickers']
    categories = data['categories']
    manifest_files: set[str] = set()
    for sid, item in stickers.items():
        assert re.fullmatch(r'[a-z0-9_-]{1,64}', sid), sid
        assert isinstance(item, dict), sid
        variants = _variants(item)
        assert variants, sid
        for file_name in variants:
            assert not Path(file_name).is_absolute(), sid
            assert '..' not in Path(file_name).parts, sid
            assert Path(file_name).parts[0] in {'alyx_self', 'generic_meme'}, sid
            assert Path(file_name).suffix.lower() in ALLOWED_EXTENSIONS, sid
            assert (STICKER_ROOT / file_name).is_file(), f'{sid}: {file_name}'
            manifest_files.add(file_name)
        assert str(item.get('category') or '').strip(), sid
        tags = item.get('tags')
        assert isinstance(tags, list) and any(str(tag).strip() for tag in tags), sid
        assert not item.get('min_affinity_level'), sid
        assert not item.get('affinity_gate'), sid

    for category_id, ids in categories.items():
        assert re.fullmatch(r'[a-z0-9_-]{1,64}', category_id), category_id
        assert isinstance(ids, list) and ids, category_id
        for sid in ids:
            assert sid in stickers, f'{category_id}: {sid}'

    active_files = {
        str(path.relative_to(STICKER_ROOT))
        for path in STICKER_ROOT.rglob('*')
        if path.is_file()
        and path.name not in {'manifest.json', 'README.md'}
        and path.suffix.lower() in ALLOWED_EXTENSIONS
        and 'archive' not in path.relative_to(STICKER_ROOT).parts
        and '_removed_20260514' not in path.relative_to(STICKER_ROOT).parts
    }
    assert active_files == manifest_files
    active_dirs = {
        path.name
        for path in STICKER_ROOT.iterdir()
        if path.is_dir()
    }
    assert active_dirs == {'alyx_self', 'generic_meme'}
    manifest_text = json.dumps(data, ensure_ascii=False)
    assert 'bestfriend_osakaka' not in manifest_text
    assert 'cat_meme_' not in manifest_text
    assert 'group_meme_' not in manifest_text


def test_proud_semantic_uses_smug_sparkle_variant_pool() -> None:
    data = _manifest()
    item = data['stickers']['alyx_smug_sparkle']
    variants = _variants(item)
    assert len(variants) >= 5
    assert 'proud' in {str(tag).lower() for tag in item.get('tags', [])}
    assert data['categories'].get('proud') == ['alyx_smug_sparkle']

    resolved_names = {
        sticker_service.resolve_sticker_path('proud', affinity_level='neutral').name
        for _ in range(4)
    }
    assert resolved_names - {'alyx_smug_sparkle_01.jpg'}, 'proud route must not be pinned to the original single variant'


def test_tearful_pout_is_pitiful_not_shy() -> None:
    data = _manifest()
    item = data['stickers']['alyx_shy_annoyed_pout']
    tags = {str(tag).lower() for tag in item.get('tags', [])}
    assert 'shy' not in tags
    assert {'pitiful', 'tearful', 'comfort'} <= tags
    assert 'alyx_shy_annoyed_pout' not in data['categories'].get('shy', [])
    assert 'alyx_shy_annoyed_pout' in data['categories'].get('pitiful', [])

    shy_names = {
        Path(sticker_service.resolve_sticker_path('shy', affinity_level='neutral')).name
        for _ in range(10)
    }
    assert 'alyx_shy_annoyed_pout_01.jpg' not in shy_names

    pitiful_names = {
        Path(sticker_service.resolve_sticker_path('pitiful', affinity_level='neutral')).name
        for _ in range(10)
    }
    assert 'alyx_shy_annoyed_pout_01.jpg' in pitiful_names


def test_legacy_aliases_resolve_to_current_catalog_paths() -> None:
    expected_names = {
        'cat_shy': None,
        'cat_smug': None,
        'cat_smile': None,
        'cat_peek': None,
        'cat_ready': None,
        'alyx_blush_shy_love': 'alyx_soft_blush_response_01.jpg',
        'alyx_shy_blush': None,
        'alyx_heart_overflow': None,
        'alyx_happy_tail': None,
        '害羞': None,
        '可爱': None,
        '笑哭': 'meme_mocking_happy_01.gif',
    }
    for alias, file_name in expected_names.items():
        path = sticker_service.resolve_sticker_path(alias, affinity_level='soulmate')
        assert path and path.is_file(), alias
        if file_name:
            assert path.name == file_name


if __name__ == '__main__':
    test_shy_semantic_resolves_to_alyx_self_only()
    test_visual_semantics_use_canonical_ids_and_legacy_aliases()
    test_kiss_and_doubtful_semantics_match_visible_images()
    test_manifest_paths_categories_and_active_files_are_indexed()
    test_proud_semantic_uses_smug_sparkle_variant_pool()
    test_tearful_pout_is_pitiful_not_shy()
    test_legacy_aliases_resolve_to_current_catalog_paths()
    print('OK: sticker manifest semantics verified')
