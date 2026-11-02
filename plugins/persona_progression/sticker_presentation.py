from __future__ import annotations

import json
import random
import re
import time
from collections import deque
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STICKER_ROOT = (PROJECT_ROOT / 'alyx_interaction_runtime' / 'assets' / 'stickers').resolve()
MANIFEST_PATH = STICKER_ROOT / 'manifest.json'


def _noop_audit(_event_type: str, **_payload: Any) -> None:
    return None


audit = _noop_audit


def configure_audit(callback) -> None:
    """Bind persona-owned telemetry without importing a framework module."""
    global audit
    audit = callback if callable(callback) else _noop_audit


def preview_text(value: object, limit: int = 120) -> str:
    return str(value or '').replace('\n', ' ').replace('\r', ' ')[:max(1, int(limit or 1))]
STICKER_TOKEN_ID_PATTERN = r'[A-Za-z0-9_\-\u4e00-\u9fff]{1,64}'
TOKEN_RE = re.compile(rf'(\[\[\s*sticker\s*:\s*({STICKER_TOKEN_ID_PATTERN})\s*\]\]|\[\s*STICKER\s*:\s*({STICKER_TOKEN_ID_PATTERN})\s*\])', re.I)
ALLOWED_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.gif'}
RECENT_STICKER_TTL_SECONDS = 20 * 60
RECENT_STICKER_MAX = 8
_RECENT_STICKERS: deque[tuple[float, str, str]] = deque(maxlen=RECENT_STICKER_MAX * 2)
LEGACY_STICKER_ALIASES = {
    # Old prompt/session tokens kept only as compatibility shims. Formal
    # sticker ids and physical files live in manifest variants under two layers.
    'alyx_bestfriend_excited_greeting': 'alyx_shocked_clutch_blush',
    'alyx_bestfriend_flustered_panic': 'alyx_shocked_clutch_blush',
    'alyx_flustered_panic': 'alyx_shocked_clutch_blush',
    'alyx_bestfriend_osakaka': 'alyx_self',
    'alyx_bestfriend_osakaka_angry_pout': 'alyx_angry_pout',
    'alyx_bestfriend_osakaka_bashful_tremble': 'alyx_bashful_tremble',
    'alyx_bestfriend_osakaka_blow_kiss_love': 'alyx_blow_kiss_love',
    'alyx_bestfriend_osakaka_calm_deadpan': 'alyx_calm_deadpan',
    'alyx_bestfriend_osakaka_cheerful_wave_sparkle': 'alyx_cheerful_wave',
    'alyx_bestfriend_osakaka_confused': 'curious',
    'alyx_bestfriend_osakaka_curious_question': 'alyx_curious_confused',
    'alyx_bestfriend_osakaka_excited_surprised': 'alyx_excited_surprised',
    'alyx_bestfriend_osakaka_happy': 'happy',
    'alyx_bestfriend_osakaka_happy_heart_clasp': 'alyx_happy_heart_clasp',
    'alyx_bestfriend_osakaka_happy_sparkle_smile': 'alyx_happy_sparkle_smile',
    'alyx_bestfriend_osakaka_love': 'heart',
    'alyx_bestfriend_osakaka_pout': 'pout',
    'alyx_bestfriend_osakaka_pout_hug_fish': 'alyx_pout_hug_fish',
    'alyx_bestfriend_osakaka_shy': 'shy',
    'alyx_bestfriend_osakaka_shy_annoyed_pout': 'alyx_shy_annoyed_pout',
    'alyx_bestfriend_osakaka_shy_attention': 'alyx_shy_finger_bite_blush',
    'alyx_bestfriend_osakaka_shy_bedroom': 'alyx_uneasy_clutch_blush',
    'alyx_bestfriend_osakaka_shy_clutch': 'alyx_shy_clutch',
    'alyx_bestfriend_osakaka_shy_flustered': 'alyx_shocked_clutch_blush',
    'alyx_bestfriend_osakaka_shy_nervous': 'alyx_shy_finger_bite_blush',
    'alyx_bestfriend_osakaka_sleepy_rub_eye': 'alyx_sleepy_rub_eye',
    'alyx_bestfriend_osakaka_smug_sparkle': 'alyx_smug_confident_sparkle',
    'alyx_bestfriend_osakaka_startled_question': 'alyx_startled_question',
    'alyx_bestfriend_pitiful_cajole': 'alyx_uneasy_clutch_blush',
    'alyx_bestfriend_shy_attention': 'alyx_shy_finger_bite_blush',
    'alyx_bestfriend_shy_averted': 'alyx_shy_finger_bite_blush',
    'alyx_liked_confession_blush_heartbeat': 'alyx_shy_finger_bite_blush',
    'alyx_pitiful_cajole': 'alyx_uneasy_clutch_blush',
    'alyx_shy_attention': 'alyx_shy_finger_bite_blush',
    'alyx_shy_averted': 'alyx_shy_finger_bite_blush',
    'alyx_shy_bedroom': 'alyx_uneasy_clutch_blush',
    'alyx_shy_nervous': 'alyx_shy_finger_bite_blush',
    'alyx_smug_sparkle': 'alyx_smug_confident_sparkle',
    'alyx_blush_shy_love': 'alyx_soft_blush_response',
    'alyx_happy_tail': 'happy',
    'alyx_heart_overflow': 'heart',
    'alyx_kiss_love_affection': 'alyx_soft_blush_response',
    'alyx_pout': 'alyx_pout_tsundere_speechless',
    'alyx_shy_blush': 'shy',
    'alyx_tsundere_pout': 'alyx_pout_tsundere_speechless',
    'cat_confident_body': 'meme_doubtful',
    'cat_confused_question': 'meme_confused_question',
    'cat_cute_cuddle': 'meme_cute_cuddle',
    'cat_cute_dance': 'meme_cute_dance',
    'cat_despair_panic': 'meme_despair_panic',
    'cat_doubtful_body': 'meme_doubtful',
    'cat_meme': 'generic_meme',
    'cat_meme_alert': 'meme_shocked',
    'cat_meme_angry': 'meme_angry',
    'cat_meme_blame': 'meme_blame',
    'cat_meme_blue_catgirl_shy_thinking': 'meme_shy_thinking',
    'cat_meme_catgirl_pink_punch': 'meme_playful_punch',
    'cat_meme_cute_punch': 'meme_playful_punch',
    'cat_meme_cute_shy_thinking': 'meme_shy_thinking',
    'cat_meme_doubt': 'meme_question_doubt',
    'cat_meme_mocking': 'meme_mocking_happy',
    'cat_meme_mocking_happy_schadenfreude': 'meme_mocking_happy',
    'cat_meme_question_doubt': 'meme_question_doubt',
    'cat_meme_shocked': 'meme_shocked',
    'cat_meme_shocked_1': 'meme_shocked',
    'cat_meme_shocked_alert': 'meme_shocked',
    'cat_meme_shy': 'meme_shy_thinking',
    'cat_meme_speechless_helpless_angry': 'meme_angry',
    'cat_meme_surprised': 'meme_surprised',
    'cat_meme_surprised_1': 'meme_surprised',
    'cat_meme_surprised_thinking': 'meme_surprised',
    'cat_meme_tease': 'meme_tease',
    'cat_meme_tease_1': 'meme_tease',
    'cat_meme_tease_2': 'meme_tease',
    'cat_meme_thinking': 'meme_thinking_speechless',
    'cat_meme_thinking_helpless_speechless': 'meme_thinking_speechless',
    'cat_meme_thinking_speechless': 'meme_thinking_speechless',
    'cat_peek': 'curious',
    'cat_playful_cute': 'meme_playful_cute',
    'cat_playful_vsign': 'meme_playful_cute',
    'cat_pleased_blush': 'meme_pleased_blush',
    'cat_poor_sad': 'meme_poor_sad',
    'cat_ready': 'alyx_cute_playful_greeting',
    'cat_shy': 'shy',
    'cat_smile': 'happy',
    'cat_smug': 'alyx_smug_confident_sparkle',
    'cat_speechless_blank': 'meme_speechless_blank',
    'cat_tsundere_pout': 'meme_pleased_blush',
    'cat_turn_transform_ominous': 'meme_turn_transform_ominous',
    'cat_turn_warning': 'meme_turn_transform_ominous',
    'cat_welcome_hug': 'meme_welcome_hug',
    'group_meme_blue_catgirl_shy_thinking': 'meme_shy_thinking',
    'group_meme_catgirl_pink_punch': 'meme_playful_punch',
    'tsundere_pout': 'alyx_pout_tsundere_speechless',
    '可爱': 'cute',
    '害羞': 'shy',
    '笑哭': 'meme_mocking_happy',
}
AFFINITY_LEVEL_ORDER = {
    'hostile': 0,
    'distant': 1,
    'neutral': 2,
    'friendly': 3,
    'close': 4,
    'best_friend': 5,
    'soulmate': 6,
}


def _affinity_rank(level: str | None) -> int:
    return AFFINITY_LEVEL_ORDER.get(str(level or 'neutral').strip().lower(), AFFINITY_LEVEL_ORDER['neutral'])


def _min_affinity_level(item: dict[str, Any]) -> str:
    value = str(item.get('min_affinity_level') or '').strip().lower()
    return value if value in AFFINITY_LEVEL_ORDER else ''


def _affinity_allowed(item: dict[str, Any], affinity_level: str | None) -> bool:
    required = _min_affinity_level(item)
    if not required:
        return True
    return _affinity_rank(affinity_level) >= _affinity_rank(required)


def _prune_recent_stickers(now: float | None = None) -> None:
    current = float(now if now is not None else time.time())
    while _RECENT_STICKERS and current - float(_RECENT_STICKERS[0][0]) > RECENT_STICKER_TTL_SECONDS:
        _RECENT_STICKERS.popleft()


def _remember_sticker(sticker_id: str, file_name: str) -> None:
    _prune_recent_stickers()
    sid = str(sticker_id or '').strip().lower()
    file_value = str(file_name or '').strip()
    if sid and file_value:
        _RECENT_STICKERS.append((time.time(), sid, file_value))


def _recent_files() -> set[str]:
    _prune_recent_stickers()
    return {str(file_name or '') for _ts, _sid, file_name in _RECENT_STICKERS if str(file_name or '')}


def _recent_tokens() -> set[str]:
    _prune_recent_stickers()
    return {str(sid or '') for _ts, sid, _file_name in _RECENT_STICKERS if str(sid or '')}


def _load_manifest() -> dict[str, Any]:
    try:
        data = json.loads(MANIFEST_PATH.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _manifest_stickers() -> dict[str, Any]:
    data = _load_manifest()
    stickers = data.get('stickers') if isinstance(data.get('stickers'), dict) else {}
    return stickers


def _manifest_categories() -> dict[str, Any]:
    data = _load_manifest()
    categories = data.get('categories') if isinstance(data.get('categories'), dict) else {}
    return categories


def sticker_ids() -> list[str]:
    return sorted(_manifest_stickers().keys())


def _safe_sticker_file_path(file_name: str, *, sticker_id: str, source: str) -> Path | None:
    value = str(file_name or '').strip()
    if not value or Path(value).is_absolute() or '..' in Path(value).parts:
        audit('sticker_id_rejected', sticker_id=sticker_id, reason='unsafe_manifest_path', source=source, file=preview_text(value, 120))
        return None
    candidate = (STICKER_ROOT / value).resolve()
    try:
        candidate.relative_to(STICKER_ROOT)
    except Exception:
        audit('sticker_id_rejected', sticker_id=sticker_id, reason='outside_root', source=source, file=preview_text(str(candidate), 160))
        return None
    if candidate.suffix.lower() not in ALLOWED_EXTENSIONS:
        audit('sticker_id_rejected', sticker_id=sticker_id, reason='bad_extension', source=source, file=preview_text(str(candidate), 160))
        return None
    if not candidate.exists() or not candidate.is_file():
        audit('sticker_id_rejected', sticker_id=sticker_id, reason='missing_file', source=source, file=preview_text(str(candidate), 160))
        return None
    return candidate


def _item_files(item: Any) -> list[str]:
    if isinstance(item, str):
        value = str(item or '').strip()
        return [value] if value else []
    if not isinstance(item, dict):
        return []
    values: list[str] = []
    file_name = str(item.get('file') or '').strip()
    if file_name:
        values.append(file_name)
    variants = item.get('variants')
    if isinstance(variants, list):
        for variant in variants:
            value = str(variant or '').strip()
            if value and value not in values:
                values.append(value)
    return values


def _category_candidates(category_id: str, *, affinity_level: str | None = None) -> list[tuple[str, str]]:
    category = str(category_id or '').strip().lower()
    if not re.fullmatch(r'[a-z0-9_-]{1,64}', category):
        return []
    sticker_ids_for_category = _manifest_categories().get(category)
    if not isinstance(sticker_ids_for_category, list):
        return []
    stickers = _manifest_stickers()
    out: list[tuple[str, str]] = []
    for raw_sid in sticker_ids_for_category:
        sid = str(raw_sid or '').strip()
        if not re.fullmatch(r'[a-z0-9_-]{1,64}', sid):
            continue
        item = stickers.get(sid)
        if isinstance(item, dict) and not _affinity_allowed(item, affinity_level):
            continue
        for file_name in _item_files(item):
            out.append((sid, file_name))
    return out


def _tag_candidates(tag_id: str, *, affinity_level: str | None = None) -> list[tuple[str, str]]:
    tag = str(tag_id or '').strip().lower()
    if not re.fullmatch(r'[a-z0-9_-]{1,64}', tag):
        return []
    out: list[tuple[str, str]] = []
    for sid, item in _manifest_stickers().items():
        if not re.fullmatch(r'[a-z0-9_-]{1,64}', str(sid or '')):
            continue
        if not isinstance(item, dict):
            continue
        if not _affinity_allowed(item, affinity_level):
            continue
        tags = item.get('tags') if isinstance(item.get('tags'), list) else []
        normalized_tags = {str(x or '').strip().lower() for x in tags if str(x or '').strip()}
        if tag in normalized_tags:
            for file_name in _item_files(item):
                out.append((str(sid), file_name))
    return out


def _semantic_candidates(semantic_id: str, *, affinity_level: str | None = None) -> list[tuple[str, str]]:
    return _category_candidates(semantic_id, affinity_level=affinity_level) or _tag_candidates(semantic_id, affinity_level=affinity_level)


def _identity_label_for_item(item: dict[str, Any]) -> str:
    identity = str(item.get('identity') or '').strip().lower()
    if identity == 'alyx_self':
        return 'Alyx本体'
    if identity == 'nonself':
        return '非本体泛用'
    tags = {str(x or '').strip().lower() for x in (item.get('tags') if isinstance(item.get('tags'), list) else [])}
    if 'alyx_self' in tags:
        return 'Alyx本体'
    if 'nonself' in tags:
        return '非本体泛用'
    return ''


def _identity_label_for_ids(sticker_ids_for_group: list[str]) -> str:
    labels: set[str] = set()
    stickers = _manifest_stickers()
    for sid in sticker_ids_for_group:
        item = stickers.get(str(sid or '').strip())
        if isinstance(item, dict):
            label = _identity_label_for_item(item)
            if label:
                labels.add(label)
    if labels == {'Alyx本体'}:
        return 'Alyx本体'
    if labels == {'非本体泛用'}:
        return '非本体泛用'
    return '混合' if labels else ''


def _related_fresh_candidate(item: dict[str, Any], original_id: str, original_file: str, *, affinity_level: str | None = None) -> tuple[str, str] | None:
    recent_files = _recent_files()
    tags = [str(x or '').strip().lower() for x in (item.get('tags') if isinstance(item.get('tags'), list) else []) if str(x or '').strip()]
    seen: set[tuple[str, str]] = set()
    candidates: list[tuple[str, str]] = []
    for tag in tags[:6]:
        for candidate in _semantic_candidates(tag, affinity_level=affinity_level):
            if candidate in seen:
                continue
            seen.add(candidate)
            candidate_id, candidate_file = candidate
            if candidate_id == original_id or candidate_file == original_file or candidate_file in recent_files:
                continue
            candidates.append(candidate)
    return random.choice(candidates) if candidates else None


def sticker_catalog(max_items: int = 20, *, affinity_level: str | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    limit = max(1, int(max_items or 20))
    stickers = _manifest_stickers()
    for category_id, raw_ids in sorted(_manifest_categories().items()):
        if len(out) >= limit:
            break
        cid = str(category_id or '').strip().lower()
        if not re.fullmatch(r'[a-z0-9_-]{1,64}', cid) or not isinstance(raw_ids, list):
            continue
        ids = [str(x or '').strip() for x in raw_ids if str(x or '').strip() in stickers]
        if not ids:
            continue
        allowed_ids: list[str] = []
        descriptions: list[str] = []
        tags_seen: list[str] = []
        for sid in ids[:6]:
            item = stickers.get(sid)
            if not isinstance(item, dict):
                continue
            if not _affinity_allowed(item, affinity_level):
                continue
            allowed_ids.append(sid)
            desc_parts = [str(item.get('description') or '').strip()]
            fit_when = str(item.get('fit_when') or '').strip()
            avoid_when = str(item.get('avoid_when') or '').strip()
            if fit_when:
                desc_parts.append(f'适用：{fit_when}')
            if avoid_when:
                desc_parts.append(f'避免：{avoid_when}')
            desc = '；'.join(part for part in desc_parts if part)
            if desc and len(descriptions) < 2:
                descriptions.append(desc)
            for tag in (item.get('tags') if isinstance(item.get('tags'), list) else [])[:10]:
                tag_text = str(tag or '').strip().lower()
                if tag_text and tag_text not in tags_seen and len(tags_seen) < 10:
                    tags_seen.append(tag_text)
        if not allowed_ids:
            continue
        identity_label = _identity_label_for_ids(allowed_ids)
        out.append({
            'id': cid,
            'description': ' / '.join(descriptions),
            'tags': tags_seen,
            'candidate_count': sum(len(_item_files(stickers.get(sid))) for sid in allowed_ids),
            'examples': allowed_ids[:4],
            'identity_label': identity_label,
            'semantic_type': 'category',
        })
    tag_groups: dict[str, dict[str, Any]] = {}
    for sid, item in sorted(stickers.items()):
        if not re.fullmatch(r'[a-z0-9_-]{1,64}', str(sid or '')):
            continue
        if not isinstance(item, dict):
            continue
        if not _affinity_allowed(item, affinity_level):
            continue
        tags = [str(x).strip().lower() for x in (item.get('tags') if isinstance(item.get('tags'), list) else []) if str(x or '').strip()]
        desc_parts = [str(item.get('description') or '').strip()]
        fit_when = str(item.get('fit_when') or '').strip()
        avoid_when = str(item.get('avoid_when') or '').strip()
        if fit_when:
            desc_parts.append(f'适用：{fit_when}')
        if avoid_when:
            desc_parts.append(f'避免：{avoid_when}')
        desc = '；'.join(part for part in desc_parts if part)
        for tag in tags[:8]:
            if not re.fullmatch(r'[a-z0-9_-]{1,64}', tag):
                continue
            group = tag_groups.setdefault(tag, {'id': tag, 'description': '', 'tags': [], 'candidate_count': 0, 'examples': [], 'identity_labels': []})
            group['candidate_count'] = int(group.get('candidate_count', 0) or 0) + max(1, len(_item_files(item)))
            if desc and not group.get('description'):
                group['description'] = desc
            if sid not in group['examples'] and len(group['examples']) < 4:
                group['examples'].append(sid)
            identity_label = _identity_label_for_item(item)
            if identity_label and identity_label not in group['identity_labels']:
                group['identity_labels'].append(identity_label)
    for _tag, group in sorted(tag_groups.items(), key=lambda kv: (-int(kv[1].get('candidate_count', 0) or 0), kv[0])):
        if len(out) >= limit:
            break
        if int(group.get('candidate_count', 0) or 0) < 2:
            continue
        labels = group.pop('identity_labels', []) if isinstance(group.get('identity_labels'), list) else []
        if labels == ['Alyx本体']:
            group['identity_label'] = 'Alyx本体'
        elif labels == ['非本体泛用']:
            group['identity_label'] = '非本体泛用'
        elif labels:
            group['identity_label'] = '混合'
        out.append(group)
    if out:
        return out
    for sid, item in sorted(_manifest_stickers().items()):
        if len(out) >= limit:
            break
        if not re.fullmatch(r'[a-z0-9_-]{1,64}', str(sid or '')):
            continue
        if isinstance(item, str):
            out.append({'id': sid, 'file': item, 'description': '', 'tags': [], 'candidate_count': 1})
        elif isinstance(item, dict):
            if not _affinity_allowed(item, affinity_level):
                continue
            tags = item.get('tags') if isinstance(item.get('tags'), list) else []
            files = _item_files(item)
            out.append({
                'id': sid,
                'file': files[0] if files else '',
                'description': '；'.join(part for part in [str(item.get('description') or '').strip(), f"适用：{str(item.get('fit_when') or '').strip()}" if str(item.get('fit_when') or '').strip() else '', f"避免：{str(item.get('avoid_when') or '').strip()}" if str(item.get('avoid_when') or '').strip() else ''] if part),
                'tags': [str(x) for x in tags[:8] if str(x or '').strip()],
                'candidate_count': max(1, len(files)),
            })
    return out


def sticker_prompt_catalog(max_items: int = 20, *, affinity_level: str | None = None) -> str:
    lines: list[str] = []
    recent_tokens = _recent_tokens()
    for item in sticker_catalog(max_items=max_items, affinity_level=affinity_level):
        sid = str(item.get('id') or '')
        if sid in recent_tokens:
            continue
        desc = str(item.get('description') or '').strip()
        tags = '、'.join(str(x) for x in (item.get('tags') or []) if str(x).strip())
        hint = desc or tags or '无说明'
        if desc and tags:
            hint = f'{desc}；标签：{tags}'
        identity_label = str(item.get('identity_label') or '').strip()
        if identity_label:
            hint = f'{hint}；身份：{identity_label}'
        candidate_count = int(item.get('candidate_count') or 0)
        if candidate_count > 1:
            hint = f'{hint}；随机候选：{candidate_count}张'
        lines.append(f'- [sticker:{sid}]：{hint}')
    return '\n'.join(lines)


def _normalize_sticker_id(sticker_id: str) -> tuple[str, str]:
    raw = str(sticker_id or '').strip().lower()
    mapped = str(LEGACY_STICKER_ALIASES.get(raw, raw) or '').strip().lower()
    return raw, mapped


def resolve_sticker_path(sticker_id: str, *, affinity_level: str | None = None) -> Path | None:
    raw_sid, sid = _normalize_sticker_id(sticker_id)
    if raw_sid != sid:
        audit('sticker_legacy_alias_resolved', sticker_id=raw_sid, mapped_id=sid)
    if not re.fullmatch(r'[a-z0-9_-]{1,64}', sid):
        audit('sticker_id_rejected', sticker_id=preview_text(sticker_id, 80), reason='invalid_id')
        return None
    item = _manifest_stickers().get(sid)
    if isinstance(item, str):
        path = _safe_sticker_file_path(item, sticker_id=sid, source='manifest_id')
        if path:
            _remember_sticker(sid, item)
        return path
    if isinstance(item, dict):
        if not _affinity_allowed(item, affinity_level):
            audit('sticker_id_rejected', sticker_id=sid, reason='affinity_gate', required_affinity=_min_affinity_level(item), current_affinity=str(affinity_level or 'neutral'))
            return None
        files = _item_files(item)
        if not files:
            audit('sticker_id_rejected', sticker_id=sid, reason='no_manifest_file_or_variants')
            return None
        recent_files = _recent_files()
        fresh_files = [file_name for file_name in files if file_name not in recent_files]
        file_name = random.choice(fresh_files or files)
        path = _safe_sticker_file_path(file_name, sticker_id=sid, source='manifest_id')
        if path:
            _remember_sticker(sid, file_name)
        return path

    candidates = _semantic_candidates(sid, affinity_level=affinity_level)
    if not candidates:
        audit('sticker_id_rejected', sticker_id=sid, reason='not_in_manifest_category_or_tag')
        return None
    recent_files = _recent_files()
    fresh_candidates = [(cid, cfile) for cid, cfile in candidates if str(cfile or '') not in recent_files]
    pool = fresh_candidates or candidates
    picked_id, picked_file = random.choice(pool)
    path = _safe_sticker_file_path(picked_file, sticker_id=sid, source='tag_alias')
    if path:
        _remember_sticker(sid, picked_file)
        audit('sticker_tag_alias_resolved', sticker_id=sid, picked_id=picked_id, candidate_count=len(candidates), fresh_candidate_count=len(fresh_candidates), recent_avoidance_used=bool(fresh_candidates), file=preview_text(str(path), 160))
    return path


def resolve_sticker_asset(sticker_id: str, *, affinity_level: str | None = None) -> str | None:
    """Resolve one semantic sticker to a manifest-relative declared asset."""
    path = resolve_sticker_path(sticker_id, affinity_level=affinity_level)
    if path is None:
        return None
    try:
        return path.relative_to(STICKER_ROOT).as_posix()
    except ValueError:
        audit('sticker_id_rejected', sticker_id=preview_text(sticker_id, 80), reason='resolved_outside_root')
        return None


def has_sticker_token(text: str) -> bool:
    return bool(TOKEN_RE.search(str(text or '')))


def split_text_and_stickers(text: str, *, affinity_level: str | None = None) -> list[dict[str, str]]:
    src = str(text or '')
    out: list[dict[str, str]] = []
    pos = 0
    for match in TOKEN_RE.finditer(src):
        if match.start() > pos:
            out.append({'type': 'text', 'text': src[pos:match.start()]})
        sid = str(match.group(2) or match.group(3) or '').strip().lower()
        path = resolve_sticker_path(sid, affinity_level=affinity_level)
        if path:
            out.append({'type': 'sticker', 'id': sid, 'path': str(path)})
        else:
            audit('sticker_token_dropped', sticker_id=sid, token=preview_text(match.group(0), 120))
        pos = match.end()
    if pos < len(src):
        out.append({'type': 'text', 'text': src[pos:]})
    # Avoid sending whitespace-only text around standalone stickers.
    cleaned: list[dict[str, str]] = []
    for part in out:
        if part.get('type') == 'text' and not str(part.get('text') or '').strip():
            continue
        cleaned.append(part)
    return cleaned
