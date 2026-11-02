"""Persona-owned user profile, affinity, and storyline state."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from plugins.economy import cat_feeding
from alyx_interaction_runtime.app.config_service import get_persona_state_root, get_service_log_root
from alyx_interaction_runtime.app.document_storage import (
    UserProfileDocumentLock,
    UserProfileStorageError,
    atomic_write_json_object,
    read_json_object,
)

PERSONA_STATE_ROOT = get_persona_state_root()
PROFILE_ROOT = PERSONA_STATE_ROOT / 'user_profile_v2'
ARCHIVE_ROOT = PERSONA_STATE_ROOT / 'archive/user_profile_v2'
LOG_PATH = get_service_log_root() / 'alyx.log'
V2_PROFILE_SCHEMA_VERSION = 'qqma_memory_v2_user_profile_v1'
RUNTIME_PROFILE_SCHEMA_VERSION = 'qqma_user_profile_runtime_v1'
RUNTIME_PROFILE_KEY = 'runtime_profile'
SPECIAL_AFFINITY_101_USER_ID = '534612161'
AFFINITY_EXTERNAL_QUERY_PROTECTED_USER_IDS = {SPECIAL_AFFINITY_101_USER_ID}
AFFINITY_NEGATIVE_MIN_CONFIDENCE = 0.60
MAX_CHAPTER_PROGRESS_DELTA = 5
IMPRESSION_MIN_CONFIDENCE = 0.65
AFFINITY_POSITIVE_DELTA_MIN_CONFIDENCE = {
    1: 0.75,
    2: 0.92,
    3: 0.97,
}

def _is_pinned_soulmate_user(user_id: str) -> bool:
    return str(user_id or '').strip() == SPECIAL_AFFINITY_101_USER_ID


def is_affinity_external_query_protected(user_id: str) -> bool:
    return str(user_id or '').strip() in AFFINITY_EXTERNAL_QUERY_PROTECTED_USER_IDS


def _affinity_score_cap(user_id: str) -> int:
    uid = str(user_id or '').strip()
    return 101 if uid == SPECIAL_AFFINITY_101_USER_ID else 100


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _profile_path(user_id: str) -> Path:
    return PROFILE_ROOT / f'{str(user_id).strip()}.json'


def user_profile_path(user_id: str) -> Path:
    return _profile_path(user_id)


def user_profile_impression_path(user_id: str) -> Path:
    return PROFILE_ROOT / f'{str(user_id).strip()}.md'


def _sanitize_preview(text: str, limit: int = 120) -> str:
    value = ' '.join(str(text or '').split())
    for token in ['token', 'auth-profile', 'cookie', '密码', '密钥', 'apikey', 'api key']:
        if token.lower() in value.lower():
            return ''
    return value[:limit]


def _default_profile(user_id: str) -> dict[str, Any]:
    now = _now_iso()
    return {
        'version': 1,
        'user_id': str(user_id),
        'groups_seen': {},
        'display_name': '',
        'nickname_history': [],
        'card_history': [],
        'external_ids': {'qqbot': []},
        'wotb': {'bound_nickname': '', 'server': '', 'clan_tag': '', 'last_verified_at': ''},
        'roles': {'is_leader': False, 'is_deputy': False, 'detected_clan_role': '', 'last_role_detected_at': ''},
        'preferences': {'tone': '', 'language': '', 'reply_style': []},
        'interests': [],
        'facts': [],
        'impressions': {'summary': '', 'tags': [], 'notes': [], 'history': [], 'updated_at': now},
        'profile_items': [],
        'pending_profile_ops': [],
        'interaction': {'first_seen_at': now, 'last_seen_at': now, 'mention_count': 0, 'last_message_preview': ''},
        'privacy': {'allow_profile': True, 'allow_user_memory': True, 'visible_to_self': True, 'visible_to_leader': False, 'visible_to_system_master': True},
        'consolidation': {'last_consolidated_at': '', 'last_run_status': ''},
        'affinity': {
            'score': 50,
            'affinity_score': 50,
            'trust_score': 50,
            'level': 'neutral',
            'stage': 'neutral',
            'story_points': 0,
            'chapter': 1,
            'chapter_progress': 0,
            'route_flags': [],
            'memory_album': [],
            'key_memories': [],
            'daily_quests': [],
            'weekly_quests': [],
            'branch_history': [],
            'last_event_type': 'casual',
            'relationship_events': {},
            'updated_at': now,
            'last_delta': 0,
            'last_trust_delta': 0,
            'last_reason': '',
            'daily_delta_total': 0,
            'daily_positive_count': 0,
            'daily_negative_count': 0,
            'daily_trust_positive_count': 0,
            'daily_trust_negative_count': 0,
            'daily_date': now[:10],
            'recent_message_ids': [],
            'history': [],
        },
    }


def _runtime_profile_keys() -> tuple[str, ...]:
    return tuple(_default_profile('').keys())


def _read_json_dict(path: Path, *, missing_ok: bool = False) -> dict[str, Any]:
    return read_json_object(path, missing_ok=missing_ok)


L3_PROFILE_SECTION_CATEGORY = {
    'identity': 'identity',
    'preferences': 'long_term_preference',
    'boundaries': 'ops_rule',
    'relationships': 'relationship_fact',
    'stable_facts': 'general',
}


def _l3_memory_items_from_document(data: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not isinstance(data, dict) or not _is_v2_profile_document(data):
        return items
    for section, category in L3_PROFILE_SECTION_CATEGORY.items():
        rows = data.get(section) if isinstance(data.get(section), list) else []
        for raw in rows:
            if not isinstance(raw, dict):
                continue
            text = _sanitize_impression_text(raw.get('text'), PROFILE_ITEM_TEXT_LIMIT)
            if not text or str(raw.get('status') or 'active') != 'active':
                continue
            try:
                confidence = max(0.0, min(1.0, float(raw.get('confidence', 0) or 0)))
            except Exception:
                confidence = 0.0
            items.append({
                'id': str(raw.get('id') or ''),
                'category': category,
                'l3_section': section,
                'text': text,
                'confidence': confidence,
                'updated_at': str(raw.get('updated_at') or ''),
                'status': 'active',
                'affinity_status_visibility': str(raw.get('affinity_status_visibility') or 'visible'),
                'source': 'l3_memory',
            })
    return items


def _is_v2_profile_document(data: dict[str, Any]) -> bool:
    return str(data.get('schema_version') or '').startswith('qqma_memory_v2_user_profile')


def _runtime_profile_from_document(data: dict[str, Any], *, user_id: str) -> dict[str, Any]:
    profile = _default_profile(user_id)
    source = data.get(RUNTIME_PROFILE_KEY) if isinstance(data.get(RUNTIME_PROFILE_KEY), dict) else None
    if source is None and data and not _is_v2_profile_document(data):
        source = data
    if isinstance(source, dict):
        for key in _runtime_profile_keys():
            if key in source:
                profile[key] = source[key]
    profile['user_id'] = str(profile.get('user_id') or user_id)
    profile['_l3_memory_items'] = _l3_memory_items_from_document(data)
    return profile


def _v2_profile_base(*, user_id: str, existing: dict[str, Any] | None = None) -> dict[str, Any]:
    now = _now_iso()
    if isinstance(existing, dict) and _is_v2_profile_document(existing):
        doc = json.loads(json.dumps(existing, ensure_ascii=False))
    else:
        doc = {
            'schema_version': V2_PROFILE_SCHEMA_VERSION,
            'user_id': str(user_id),
            'status': 'active',
            'confidence': 0.0,
            'generated_at': now,
            'updated_at': now,
            'source': {'type': 'user_profile_v2_runtime_owner', 'builder': 'profile_state.py'},
            'identity': [],
            'preferences': [],
            'boundaries': [],
            'relationships': [],
            'stable_facts': [],
            'conflicts': [],
            'evidence': {},
        }
    doc['schema_version'] = V2_PROFILE_SCHEMA_VERSION
    doc['user_id'] = str(user_id)
    doc.setdefault('status', 'active')
    doc.setdefault('generated_at', now)
    doc['updated_at'] = now
    for section in ('identity', 'preferences', 'boundaries', 'relationships', 'stable_facts', 'conflicts'):
        if not isinstance(doc.get(section), list):
            doc[section] = []
    if not isinstance(doc.get('source'), dict):
        doc['source'] = {}
    if not isinstance(doc.get('evidence'), dict):
        doc['evidence'] = {}
    return doc


def _runtime_profile_payload(profile: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    for key in _runtime_profile_keys():
        if key in profile:
            payload[key] = profile[key]
    payload['version'] = 2
    payload['user_id'] = str(profile.get('user_id') or '')
    return payload


def _load_runtime_profile_from_v2(uid: str) -> tuple[dict[str, Any], bool]:
    path = _profile_path(uid)
    if not path.exists():
        return _default_profile(uid), True
    data = _read_json_dict(path)
    if data:
        profile = _runtime_profile_from_document(data, user_id=uid)
        return profile, not isinstance(data.get(RUNTIME_PROFILE_KEY), dict)
    return _default_profile(uid), True




def _sanitize_impression_text(text: Any, limit: int = 160) -> str:
    value = ' '.join(str(text or '').split())
    if not value:
        return ''
    for token in ['token', 'auth-profile', 'cookie', '密码', '密钥', 'apikey', 'api key', '登录码', '2fa', '私钥', 'password']:
        if token.lower() in value.lower():
            return ''
    return value[:limit]


def _sanitize_affinity_key_memory(text: Any) -> str:
    return _sanitize_impression_text(text, AFFINITY_KEY_MEMORY_TEXT_LIMIT)


def _ensure_impressions(profile: dict[str, Any]) -> dict[str, Any]:
    now = _now_iso()
    impressions = profile.get('impressions') if isinstance(profile.get('impressions'), dict) else {}
    impressions.setdefault('summary', '')
    impressions.setdefault('tags', [])
    impressions.setdefault('notes', [])
    impressions.setdefault('history', [])
    impressions.setdefault('updated_at', now)
    profile['impressions'] = impressions
    return impressions


def split_impression_profile_ops_by_target_user(
    impression: dict[str, Any],
    *,
    default_user_id: str,
    max_ops_per_user: int = 8,
) -> dict[str, dict[str, Any]]:
    raw_ops = impression.get('profile_ops') if isinstance(impression.get('profile_ops'), list) else []
    grouped: dict[str, list[dict[str, Any]]] = {}
    for op in raw_ops:
        if not isinstance(op, dict):
            continue
        target_uid = str(op.get('target_user_id') or default_user_id or '').strip()
        if not target_uid:
            continue
        clean_op = dict(op)
        clean_op.pop('target_user_id', None)
        grouped.setdefault(target_uid[:64], []).append(clean_op)
    return {
        uid: {
            'profile_ops': ops[:max_ops_per_user],
            'confidence': impression.get('confidence', 0.5),
            'reason': str(impression.get('reason') or '')[:120],
        }
        for uid, ops in grouped.items()
        if ops
    }



IMPRESSION_TAG_STORE_LIMIT = 120
IMPRESSION_NOTE_STORE_LIMIT = 160


def _impression_norm(text: Any) -> str:
    value = re.sub(r'\s+', '', str(text or '').strip().lower())
    value = re.sub(r'[，,。.!！?？;；:：、"\'“”‘’（）()\[\]【】<>《》\-_/\\]+', '', value)
    return value


def _rank_impression_row(row: dict[str, Any], index: int = 0) -> tuple[float, str, int]:
    try:
        conf = float(row.get('confidence', 0) or 0)
    except Exception:
        conf = 0.0
    return (conf, str(row.get('updated_at') or row.get('ts') or ''), index)


def _trim_impression_rows(rows: list[dict[str, Any]], *, limit: int) -> list[dict[str, Any]]:
    if len(rows) <= limit:
        return rows
    ranked = sorted(enumerate(rows), key=lambda pair: _rank_impression_row(pair[1], pair[0]), reverse=True)[:limit]
    keep_indexes = {idx for idx, _ in ranked}
    return [row for idx, row in enumerate(rows) if idx in keep_indexes]


PROFILE_ITEM_STORE_LIMIT = 120
PROFILE_ITEM_PROMPT_LIMIT = 18
PROFILE_ITEM_TEXT_LIMIT = 160
PROFILE_ITEM_ALIAS_LIMIT = 12
PROFILE_ALIAS_RESOLVE_LIMIT = 8
PROFILE_ALIAS_MIN_LEN = 2
PROFILE_ALIAS_INDEX_VERSION = 4
PROFILE_ALIAS_GLOBAL_GROUP = '__global__'
PROFILE_CONSOLIDATION_LIGHTWEIGHT_MODEL = 'gpt5.6luna'
PROFILE_MAINTENANCE_MIN_INTERVAL_DAYS = 7
PROFILE_DYNAMIC_CONFIDENCE_WEIGHT = 0.5
PROFILE_DYNAMIC_CONFIDENCE_ARCHIVE_THRESHOLD = 0.55
PROFILE_ITEM_POLARITIES = {'neutral', 'positive', 'negative'}
AFFINITY_KEY_MEMORY_LIMIT = 30
AFFINITY_KEY_MEMORY_TEXT_LIMIT = 120


def _profile_item_polarity(raw: Any) -> str:
    value = _sanitize_impression_text(raw, 16).lower()
    mapping = {
        'neutral': 'neutral',
        '中性': 'neutral',
        'positive': 'positive',
        '正面': 'positive',
        'negative': 'negative',
        '负面': 'negative',
    }
    return mapping.get(value, 'neutral')


def _profile_op_has_explicit_polarity(op: dict[str, Any]) -> bool:
    return 'polarity' in op and bool(_sanitize_impression_text(op.get('polarity'), 16))


def _merge_profile_item_polarity(existing: Any, incoming: Any, *, incoming_explicit: bool) -> str:
    current = _profile_item_polarity(existing or 'neutral')
    new_value = _profile_item_polarity(incoming or 'neutral')
    if incoming_explicit:
        return new_value
    if current != 'neutral':
        return current
    return new_value


def _ensure_profile_items(profile: dict[str, Any]) -> list[dict[str, Any]]:
    items = profile.get('profile_items') if isinstance(profile.get('profile_items'), list) else []
    cleaned: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for raw in items:
        if not isinstance(raw, dict):
            continue
        text = _sanitize_impression_text(raw.get('text'), PROFILE_ITEM_TEXT_LIMIT)
        if not text:
            continue
        category = _profile_item_category(str(raw.get('category') or 'general'))
        polarity = _profile_item_polarity(raw.get('polarity') or 'neutral')
        norm = _profile_item_norm(text)
        semantic_key = str(raw.get('semantic_key') or _profile_item_semantic_key(category, text))
        item_id = str(raw.get('id') or _profile_item_id(category, semantic_key or text)).strip()
        status = str(raw.get('status') or 'active').strip() or 'active'
        duplicate = None
        for existing in cleaned:
            same_identity = str(existing.get('id') or '') == item_id or (semantic_key and str(existing.get('semantic_key') or '') == semantic_key)
            if not same_identity:
                continue
            existing_polarity = _profile_item_polarity(existing.get('polarity') or 'neutral')
            if (
                str(existing.get('status') or 'active') in PROFILE_ITEM_CONFLICT_STATUSES
                or status in PROFILE_ITEM_CONFLICT_STATUSES
                or (existing_polarity in {'positive', 'negative'} and polarity in {'positive', 'negative'} and existing_polarity != polarity)
            ):
                continue
            if same_identity:
                duplicate = existing
                break
        if duplicate is not None:
            duplicate['aliases'] = _merge_aliases(list(duplicate.get('aliases') or []), [text] + list(raw.get('aliases') or [] if isinstance(raw.get('aliases'), list) else []))
            duplicate['evidence_count'] = int(duplicate.get('evidence_count', 0) or 0) + int(raw.get('evidence_count', 1) or 1)
            duplicate['confidence'] = max(float(duplicate.get('confidence', 0) or 0), float(raw.get('confidence', 0.65) or 0.65))
            duplicate['importance'] = max(int(duplicate.get('importance', 0) or 0), int(raw.get('importance', 50) or 50))
            if str(duplicate.get('polarity') or 'neutral') == 'neutral' and polarity != 'neutral':
                duplicate['polarity'] = polarity
            duplicate['supersedes'] = list(dict.fromkeys([*list(duplicate.get('supersedes') or []), item_id, *list(raw.get('supersedes') or [] if isinstance(raw.get('supersedes'), list) else [])]))[-20:]
            continue
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        aliases = _merge_aliases([], raw.get('aliases') if isinstance(raw.get('aliases'), list) else [])
        evidence_rows = list(raw.get('evidence') or []) if isinstance(raw.get('evidence'), list) else []
        latest_evidence = evidence_rows[-1] if evidence_rows and isinstance(evidence_rows[-1], dict) else {}
        cleaned.append({
            'id': item_id,
            'source': str(raw.get('source') or latest_evidence.get('source') or 'legacy_profile'),
            'category': category,
            'polarity': polarity,
            'text': text,
            'aliases': aliases,
            'norm': norm,
            'semantic_key': semantic_key,
            'confidence': float(raw.get('confidence', 0.65) or 0.65),
            'importance': int(raw.get('importance', 50) or 50),
            'stability': str(raw.get('stability') or 'long_term'),
            'status': status,
            'affinity_status_visibility': str(raw.get('affinity_status_visibility') or 'visible'),
            'evidence_count': int(raw.get('evidence_count', 1) or 1),
            'update_count': int(raw.get('update_count', raw.get('evidence_count', 1)) or 1),
            'created_at': str(raw.get('created_at') or raw.get('updated_at') or _now_iso()),
            'updated_at': str(raw.get('updated_at') or raw.get('created_at') or _now_iso()),
            'last_seen': str(raw.get('last_seen') or raw.get('updated_at') or ''),
            'evidence': evidence_rows[-8:],
            'supersedes': list(raw.get('supersedes') or [])[-20:] if isinstance(raw.get('supersedes'), list) else [],
        })
    profile['profile_items'] = cleaned[-PROFILE_ITEM_STORE_LIMIT:]
    if not isinstance(profile.get('pending_profile_ops'), list):
        profile['pending_profile_ops'] = []
    return profile['profile_items']


def _profile_item_norm(text: Any) -> str:
    return _impression_norm(text)


def _profile_item_id(category: str, text: str) -> str:
    digest = hashlib.sha256(f'{str(category or "general")}:{_profile_item_norm(text)}'.encode('utf-8')).hexdigest()[:16]
    safe_cat = re.sub(r'[^a-z0-9_]+', '_', str(category or 'general').lower()).strip('_')[:24] or 'general'
    return f'{safe_cat}_{digest}'


def _merge_aliases(existing: list[Any], incoming: list[Any]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in [*list(existing or []), *list(incoming or [])]:
        alias = _sanitize_impression_text(raw, 60)
        norm = _profile_item_norm(alias)
        if alias and norm and norm not in seen:
            seen.add(norm)
            out.append(alias)
        if len(out) >= PROFILE_ITEM_ALIAS_LIMIT:
            break
    return out


def _user_alias_norm(value: Any) -> str:
    return ''.join(str(value or '').split()).lower()


def _profile_alias_values(profile: dict[str, Any], *, group_id: str = '') -> list[tuple[str, str]]:
    aliases: list[tuple[str, str]] = []
    profile_display = ' '.join(str(profile.get('display_name') or '').split())[:80]
    profile_display_norm = _user_alias_norm(profile_display)
    card_norms = {
        _user_alias_norm(value)
        for value in list(profile.get('card_history') or [])
        if _user_alias_norm(value)
    }
    groups = profile.get('groups_seen') if isinstance(profile.get('groups_seen'), dict) else {}
    for group_seen in groups.values():
        if isinstance(group_seen, dict) and _user_alias_norm(group_seen.get('last_card')):
            card_norms.add(_user_alias_norm(group_seen.get('last_card')))

    def add(raw: Any, source: str) -> None:
        alias = ' '.join(str(raw or '').split())[:80]
        norm = _user_alias_norm(alias)
        if len(norm) < PROFILE_ALIAS_MIN_LEN or norm == str(profile.get('user_id') or '').strip():
            return
        aliases.append((alias, source))

    add(profile.get('display_name'), 'profile_display_name')
    for raw in list(profile.get('nickname_history') or [])[-30:]:
        raw_norm = _user_alias_norm(raw)
        if raw_norm in card_norms and raw_norm != profile_display_norm:
            continue
        add(raw, 'nickname_history')
    if group_id and isinstance(groups.get(group_id), dict):
        group_seen = groups[group_id]
        add(group_seen.get('display_name'), 'groups_seen_display_name')
        add(group_seen.get('last_card'), 'groups_seen_last_card')
    external_ids = profile.get('external_ids') if isinstance(profile.get('external_ids'), dict) else {}
    for provider, raw_rows in external_ids.items():
        provider_key = str(provider or '').strip().lower()
        rows = raw_rows if isinstance(raw_rows, list) else []
        for row in rows:
            if not isinstance(row, dict):
                continue
            for raw_alias in list(row.get('aliases') or [])[:PROFILE_ITEM_ALIAS_LIMIT]:
                add(raw_alias, f'external_identity_{provider_key or "unknown"}')
    wotb = profile.get('wotb') if isinstance(profile.get('wotb'), dict) else {}
    add(wotb.get('bound_nickname'), 'wotb_bound_nickname')
    for item in _ensure_profile_items(profile):
        if str(item.get('status') or 'active') != 'active':
            continue
        if str(item.get('category') or '') not in {'identity', 'tag_index'}:
            continue
        for raw in list(item.get('aliases') or []):
            add(raw, 'profile_items_alias')
    return aliases


def _profile_alias_index_path() -> Path:
    return PROFILE_ROOT.parent / 'indexes' / 'user_alias_index.json'


def _empty_profile_alias_index() -> dict[str, Any]:
    return {
        'version': PROFILE_ALIAS_INDEX_VERSION,
        'updated_at': '',
        'aliases': {},
        'external_ids': {},
    }


def _load_profile_alias_index() -> dict[str, Any]:
    path = _profile_alias_index_path()
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return _empty_profile_alias_index()
    if not isinstance(data, dict) or not isinstance(data.get('aliases'), dict):
        return _empty_profile_alias_index()
    return data


def _write_profile_alias_index(index: dict[str, Any]) -> None:
    path = _profile_alias_index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    index['version'] = PROFILE_ALIAS_INDEX_VERSION
    index['updated_at'] = _now_iso()
    path.write_text(json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def _profile_alias_index_add(index: dict[str, Any], profile: dict[str, Any]) -> None:
    uid = str(profile.get('user_id') or '').strip()
    if not uid:
        return
    groups = profile.get('groups_seen') if isinstance(profile.get('groups_seen'), dict) else {}
    aliases_by_group = index.setdefault('aliases', {})
    if not isinstance(aliases_by_group, dict):
        index['aliases'] = aliases_by_group = {}
    for alias, source in _profile_alias_values(profile):
        _profile_alias_index_add_value(
            index,
            group_id=PROFILE_ALIAS_GLOBAL_GROUP,
            user_id=uid,
            alias=alias,
            source=source,
        )
    for gid in sorted(str(g or '').strip() for g in groups.keys()):
        if not gid:
            continue
        group_bucket = aliases_by_group.setdefault(gid, {})
        if not isinstance(group_bucket, dict):
            aliases_by_group[gid] = group_bucket = {}
        for alias, source in _profile_alias_values(profile, group_id=gid):
            _profile_alias_index_add_value(index, group_id=gid, user_id=uid, alias=alias, source=source)
    # Transport-native ids are a stronger identity key than a mutable display
    # name.  Keep them in the same persistent owner as the alias index so every
    # inbound path (sender or @ target) resolves through one canonical index.
    if uid.isdecimal():
        external_ids = profile.get('external_ids') if isinstance(profile.get('external_ids'), dict) else {}
        for provider, raw_rows in external_ids.items():
            rows = raw_rows if isinstance(raw_rows, list) else []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                _profile_external_index_add_value(
                    index,
                    provider=str(provider or ''),
                    external_id=str(row.get('id') or ''),
                    user_id=uid,
                    display_name=str(row.get('display_name') or profile.get('display_name') or ''),
                )


def _profile_external_index_add_value(
    index: dict[str, Any],
    *,
    provider: str,
    external_id: str,
    user_id: str,
    display_name: str = '',
) -> None:
    provider_key = str(provider or '').strip().lower()
    native_id = str(external_id or '').strip()
    uid = str(user_id or '').strip()
    if not provider_key or not native_id or not uid.isdecimal():
        return
    providers = index.setdefault('external_ids', {})
    if not isinstance(providers, dict):
        index['external_ids'] = providers = {}
    provider_bucket = providers.setdefault(provider_key, {})
    if not isinstance(provider_bucket, dict):
        providers[provider_key] = provider_bucket = {}
    rows = provider_bucket.setdefault(native_id, [])
    if not isinstance(rows, list):
        provider_bucket[native_id] = rows = []
    if any(isinstance(row, dict) and str(row.get('user_id') or '') == uid for row in rows):
        return
    rows.append({
        'user_id': uid[:64],
        'display': ' '.join(str(display_name or '').split())[:80],
        'source': 'profile_external_id',
    })


def _profile_alias_index_add_value(
    index: dict[str, Any],
    *,
    group_id: str,
    user_id: str,
    alias: Any,
    source: str,
) -> None:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    display = ' '.join(str(alias or '').split())[:80]
    norm = _user_alias_norm(display)
    if not gid or not uid or len(norm) < PROFILE_ALIAS_MIN_LEN or norm == uid:
        return
    aliases_by_group = index.setdefault('aliases', {})
    if not isinstance(aliases_by_group, dict):
        index['aliases'] = aliases_by_group = {}
    group_bucket = aliases_by_group.setdefault(gid, {})
    if not isinstance(group_bucket, dict):
        aliases_by_group[gid] = group_bucket = {}
    rows = group_bucket.setdefault(norm, [])
    if not isinstance(rows, list):
        group_bucket[norm] = rows = []
    row = next((item for item in rows if isinstance(item, dict) and str(item.get('user_id') or '') == uid), None)
    if row is None:
        rows.append({'user_id': uid[:64], 'display': display, 'sources': [str(source or 'profile_alias')]})
        return
    sources = list(row.get('sources') or []) if isinstance(row.get('sources'), list) else []
    if source not in sources:
        sources.append(str(source or 'profile_alias'))
    row['display'] = str(row.get('display') or display)[:80]
    row['sources'] = sorted(sources)


def _profile_alias_index_add_recent_context(index: dict[str, Any]) -> None:
    """Add historical QQ names from the canonical per-user recent-context store."""
    recent_root = PROFILE_ROOT.parent / 'user_recent_context'
    if not recent_root.exists():
        return
    for path in sorted(recent_root.glob('*.md')):
        uid = path.stem.strip()
        if not uid:
            continue
        profile = load_user_profile(uid)
        profile_display = str(profile.get('display_name') or '').strip()
        profile_display_norm = _user_alias_norm(profile_display)
        card_values = {
            _user_alias_norm(value)
            for value in list(profile.get('card_history') or [])
            if _user_alias_norm(value)
        }
        groups_seen = profile.get('groups_seen') if isinstance(profile.get('groups_seen'), dict) else {}
        for group_seen in groups_seen.values():
            if isinstance(group_seen, dict) and _user_alias_norm(group_seen.get('last_card')):
                card_values.add(_user_alias_norm(group_seen.get('last_card')))
        try:
            lines = path.read_text(encoding='utf-8').splitlines()
        except Exception:
            continue
        rows: list[dict[str, Any]] = []
        for line in lines[-800:]:
            raw = line.strip()
            if not raw.startswith('- {'):
                continue
            try:
                item = json.loads(raw[2:])
            except Exception:
                continue
            if isinstance(item, dict) and str(item.get('user_id') or uid).strip() == uid:
                rows.append(item)
        for row in rows:
            gid = str(row.get('group_id') or '').strip()
            sender_card = str(row.get('sender_card') or '').strip()
            for field in ('display_name', 'nickname', 'user_name'):
                value = str(row.get(field) or '').strip()
                value_norm = _user_alias_norm(value)
                if not value or (sender_card and value == sender_card) or (value_norm in card_values and value_norm != profile_display_norm):
                    continue
                _profile_alias_index_add_value(
                    index,
                    group_id=PROFILE_ALIAS_GLOBAL_GROUP,
                    user_id=uid,
                    alias=value,
                    source=f'user_recent_context_{field}',
                )
                if gid:
                    _profile_alias_index_add_value(
                        index,
                        group_id=gid,
                        user_id=uid,
                        alias=value,
                        source=f'user_recent_context_{field}',
                    )
            if sender_card and gid:
                _profile_alias_index_add_value(
                    index,
                    group_id=gid,
                    user_id=uid,
                    alias=sender_card,
                    source='user_recent_context_sender_card',
                )


def _profile_alias_index_add_group_memory(index: dict[str, Any]) -> None:
    """Index observed historical QQ names that are paired with numeric UIDs.

    Group memory is the durable source that still preserves the Snowluma-era
    nickname/card pair when a recovered v2 profile is sparse.  Only observed
    human chat blocks are accepted; bot replies and non-numeric temporary
    identities are deliberately excluded.
    """
    group_memory_root = PROFILE_ROOT.parent / 'group_memory'
    if not group_memory_root.exists():
        return

    def add_block(group_id: str, block: dict[str, str]) -> None:
        uid = str(block.get('user_id') or '').strip()
        if not uid.isdecimal() or str(block.get('source') or '').strip() != 'group_observed_chat':
            return
        for field in ('sender_card', 'nickname'):
            value = str(block.get(field) or '').strip()
            if not value:
                continue
            source = f'group_memory_{field}'
            if field == 'nickname' and value != str(block.get('sender_card') or '').strip():
                _profile_alias_index_add_value(
                    index,
                    group_id=PROFILE_ALIAS_GLOBAL_GROUP,
                    user_id=uid,
                    alias=value,
                    source=source,
                )
            _profile_alias_index_add_value(
                index,
                group_id=group_id,
                user_id=uid,
                alias=value,
                source=source,
            )

    for path in sorted(group_memory_root.glob('group_memory_*_*.md')):
        match = re.match(r'^group_memory_(\d+)_\d{4}-\d{2}-\d{2}$', path.stem)
        if not match:
            continue
        group_id = match.group(1)
        try:
            lines = path.read_text(encoding='utf-8').splitlines()
        except Exception:
            continue
        block: dict[str, str] = {}
        for line in lines:
            raw = line.strip()
            if raw.startswith('### ') or raw == '---':
                if block:
                    add_block(group_id, block)
                    block = {}
                continue
            field_match = re.match(r'^\[(user_id|sender_card|nickname|source):\s*(.*?)\]$', raw)
            if field_match:
                block[field_match.group(1)] = field_match.group(2).strip()
        if block:
            add_block(group_id, block)


def _profile_alias_index_add_wotb_bindings(index: dict[str, Any]) -> None:
    """Index durable numeric UID bindings as transport-independent aliases."""
    bindings_path = PROFILE_ROOT.parent / 'wotb' / 'bindings.json'
    data = _read_json_dict(bindings_path, missing_ok=True)
    bindings = data.get('global') if isinstance(data.get('global'), dict) else {}
    for raw_uid, raw_binding in bindings.items():
        uid = str(raw_uid or '').strip()
        binding = raw_binding if isinstance(raw_binding, dict) else {}
        if not uid.isdecimal():
            continue
        for field in ('qq_display_name', 'nickname'):
            value = str(binding.get(field) or '').strip()
            if not value:
                continue
            _profile_alias_index_add_value(
                index,
                group_id=PROFILE_ALIAS_GLOBAL_GROUP,
                user_id=uid,
                alias=value,
                source=f'wotb_binding_{field}',
            )


def _profile_alias_index_remove_user(index: dict[str, Any], user_id: str) -> None:
    uid = str(user_id or '').strip()
    aliases_by_group = index.get('aliases') if isinstance(index.get('aliases'), dict) else {}
    for gid in list(aliases_by_group.keys()):
        group_bucket = aliases_by_group.get(gid)
        if not isinstance(group_bucket, dict):
            aliases_by_group.pop(gid, None)
            continue
        for norm in list(group_bucket.keys()):
            rows = [row for row in list(group_bucket.get(norm) or []) if isinstance(row, dict) and str(row.get('user_id') or '') != uid]
            if rows:
                group_bucket[norm] = rows
            else:
                group_bucket.pop(norm, None)
        if not group_bucket:
            aliases_by_group.pop(gid, None)
    providers = index.get('external_ids') if isinstance(index.get('external_ids'), dict) else {}
    for provider in list(providers.keys()):
        provider_bucket = providers.get(provider)
        if not isinstance(provider_bucket, dict):
            providers.pop(provider, None)
            continue
        for native_id in list(provider_bucket.keys()):
            rows = [
                row for row in list(provider_bucket.get(native_id) or [])
                if isinstance(row, dict) and str(row.get('user_id') or '') != uid
            ]
            if rows:
                provider_bucket[native_id] = rows
            else:
                provider_bucket.pop(native_id, None)
        if not provider_bucket:
            providers.pop(provider, None)


def rebuild_user_alias_index() -> dict[str, Any]:
    """Rebuild the persistent cross-user alias index from canonical profiles."""
    index = _empty_profile_alias_index()
    for path in sorted(PROFILE_ROOT.glob('*.json')):
        profile = load_user_profile(path.stem)
        if isinstance(profile, dict):
            _profile_alias_index_add(index, profile)
    _profile_alias_index_add_recent_context(index)
    _profile_alias_index_add_group_memory(index)
    _profile_alias_index_add_wotb_bindings(index)
    _write_profile_alias_index(index)
    return index


def update_user_alias_index_for_profile(profile: dict[str, Any]) -> None:
    index = _load_profile_alias_index()
    uid = str(profile.get('user_id') or '').strip()
    _profile_alias_index_remove_user(index, uid)
    _profile_alias_index_add(index, profile)
    _write_profile_alias_index(index)


def _ensure_user_alias_index() -> dict[str, Any]:
    path = _profile_alias_index_path()
    if not path.exists():
        return rebuild_user_alias_index()
    index = _load_profile_alias_index()
    if int(index.get('version') or 0) != PROFILE_ALIAS_INDEX_VERSION:
        return rebuild_user_alias_index()
    return index


def _profile_alias_index_rows(group_id: str) -> list[dict[str, Any]]:
    index = _ensure_user_alias_index()
    aliases = index.get('aliases') if isinstance(index.get('aliases'), dict) else {}
    group_bucket = aliases.get(str(group_id or '').strip()) if isinstance(aliases.get(str(group_id or '').strip()), dict) else {}
    rows: list[dict[str, Any]] = []
    for norm, entries in sorted(group_bucket.items(), key=lambda pair: (-len(str(pair[0])), str(pair[0]))):
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            rows.append({
                'norm': str(norm or ''),
                'user_id': str(entry.get('user_id') or '')[:64],
                'display': str(entry.get('display') or '')[:80],
                'sources': [str(src or 'profile_alias') for src in list(entry.get('sources') or [])],
            })
    return rows


def resolve_user_id_by_exact_alias(
    *,
    group_id: str,
    alias: str,
    excluded_user_ids: set[str] | None = None,
) -> dict[str, Any] | None:
    """Resolve an inbound QQ display name to the canonical historical numeric UID."""
    gid = str(group_id or '').strip()
    display = ' '.join(str(alias or '').split())[:80]
    norm = _user_alias_norm(display)
    if not gid or len(norm) < PROFILE_ALIAS_MIN_LEN:
        return None
    excluded = {str(uid or '').strip() for uid in (excluded_user_ids or set()) if str(uid or '').strip()}
    index = _ensure_user_alias_index()
    aliases = index.get('aliases') if isinstance(index.get('aliases'), dict) else {}
    group_bucket = aliases.get(gid) if isinstance(aliases.get(gid), dict) else {}
    rows = group_bucket.get(norm) if isinstance(group_bucket.get(norm), list) else []
    candidates = [row for row in rows if isinstance(row, dict) and str(row.get('user_id') or '').strip() not in excluded]
    if not candidates:
        global_bucket = aliases.get(PROFILE_ALIAS_GLOBAL_GROUP) if isinstance(aliases.get(PROFILE_ALIAS_GLOBAL_GROUP), dict) else {}
        rows = global_bucket.get(norm) if isinstance(global_bucket.get(norm), list) else []
        candidates = [row for row in rows if isinstance(row, dict) and str(row.get('user_id') or '').strip() not in excluded]
    if not candidates:
        return None
    # A name-based temporary profile is only a holding identity.  Once the
    # same exact alias has durable numeric-UID evidence, the numeric owner is
    # canonical and provisional rows must not shadow it merely because they
    # accumulated more runtime fields.
    numeric_candidates = [row for row in candidates if str(row.get('user_id') or '').strip().isdecimal()]
    if numeric_candidates:
        candidates = numeric_candidates
    candidates.sort(key=lambda row: (-len(list(row.get('sources') or [])), str(row.get('user_id') or '')))
    selected = candidates[0]
    return {
        'user_id': str(selected.get('user_id') or '')[:64],
        'display': str(selected.get('display') or display)[:80],
        'matched_alias': display,
        'source': 'sender_name_exact',
        'sources': [str(source or '') for source in list(selected.get('sources') or [])],
    }


def resolve_user_id_by_external_identity(*, provider: str, external_id: str) -> dict[str, Any] | None:
    """Resolve a transport-native id to one canonical numeric user profile.

    Conflicting legacy rows are rejected instead of selecting an arbitrary
    owner.  The profile repair tool is then the only place that may reconcile
    such pollution.
    """
    provider_key = str(provider or '').strip().lower()
    native_id = str(external_id or '').strip()
    if not provider_key or not native_id:
        return None
    index = _ensure_user_alias_index()
    providers = index.get('external_ids') if isinstance(index.get('external_ids'), dict) else {}
    provider_bucket = providers.get(provider_key) if isinstance(providers.get(provider_key), dict) else {}
    rows = provider_bucket.get(native_id) if isinstance(provider_bucket.get(native_id), list) else []
    candidates = {
        str(row.get('user_id') or '').strip(): row
        for row in rows
        if isinstance(row, dict) and str(row.get('user_id') or '').strip().isdecimal()
    }
    if len(candidates) != 1:
        return None
    uid, row = next(iter(candidates.items()))
    return {
        'user_id': uid,
        'display': str(row.get('display') or '')[:80],
        'source': 'profile_external_id',
        'provider': provider_key,
        'external_id': native_id,
    }


def resolve_user_alias_candidates(
    *,
    group_id: str,
    current_user_id: str,
    current_text: str,
    recent_alias_rows: list[dict[str, Any]] | None = None,
    limit: int = PROFILE_ALIAS_RESOLVE_LIMIT,
) -> list[dict[str, Any]]:
    """Resolve text aliases to stable QQ user ids for cross-user profile writes.

    Canonical owner is the persistent user alias index built from durable
    profiles; recent group memory rows are only low-confidence evidence in the
    same uniqueness gate.
    """
    gid = str(group_id or '').strip()
    current_uid = str(current_user_id or '').strip()
    current_norm = _user_alias_norm(current_text)
    if not gid or not current_norm:
        return []
    alias_to_users: dict[str, set[str]] = {}
    alias_display: dict[str, str] = {}
    alias_sources: dict[str, set[str]] = {}

    def add_alias(user_id: Any, alias: Any, source: str, *, norm_override: str = '') -> None:
        uid = str(user_id or '').strip()
        display = ' '.join(str(alias or '').split())[:80]
        norm = str(norm_override or _user_alias_norm(display)).strip()
        if not uid or uid == current_uid or len(norm) < PROFILE_ALIAS_MIN_LEN or norm == uid:
            return
        alias_to_users.setdefault(norm, set()).add(uid)
        alias_display.setdefault(norm, display)
        alias_sources.setdefault(norm, set()).add(str(source or 'profile_alias'))

    for row in _profile_alias_index_rows(gid):
        sources = list(row.get('sources') or ['profile_alias'])
        source = next((src for src in sources if src != 'group_memory_recent_alias'), sources[0] if sources else 'profile_alias')
        add_alias(row.get('user_id'), row.get('display'), source, norm_override=str(row.get('norm') or ''))

    for row in recent_alias_rows or []:
        if not isinstance(row, dict):
            continue
        uid = str(row.get('user_id') or '').strip()
        for raw_alias in (row.get('sender_card'), row.get('display_name'), row.get('nickname'), row.get('matched_alias'), row.get('display')):
            add_alias(uid, raw_alias, str(row.get('source') or 'group_memory_recent_alias'))

    candidates: list[dict[str, Any]] = []
    seen_users: set[str] = set()
    for norm, users in sorted(alias_to_users.items(), key=lambda pair: (-len(pair[0]), pair[0])):
        if norm not in current_norm or len(users) != 1:
            continue
        target_uid = next(iter(users))
        if target_uid in seen_users:
            continue
        seen_users.add(target_uid)
        sources = sorted(alias_sources.get(norm) or {'profile_alias'})
        durable = any(source != 'group_memory_recent_alias' for source in sources)
        candidates.append({
            'user_id': target_uid[:64],
            'display': alias_display.get(norm, target_uid)[:80],
            'matched_alias': alias_display.get(norm, '')[:80],
            'source': 'profile_alias' if durable else 'group_memory_recent_alias',
            'confidence': 0.9 if durable else 0.82,
        })
        if len(candidates) >= max(1, int(limit or PROFILE_ALIAS_RESOLVE_LIMIT)):
            break
    return candidates


PROFILE_ITEM_CATEGORY_ORDER = {
    'identity': 100,
    'ops_rule': 95,
    'engineering_preference': 90,
    'long_term_preference': 85,
    'relationship_fact': 80,
    'historical_event': 65,
    'communication_preference': 60,
    'technical_interest': 55,
    'interest': 55,
    'tag_index': 25,
    'general': 40,
}

PROFILE_ITEM_DISPLAY_CATEGORY_ORDER = {
    'identity': 100,
    'relationship_fact': 95,
    'communication_preference': 90,
    'engineering_preference': 85,
    'ops_rule': 80,
    'historical_event': 70,
    'technical_interest': 60,
    'interest': 55,
    'long_term_preference': 45,
    'general': 40,
    'tag_index': 25,
}


def _profile_item_category(raw: str) -> str:
    value = _sanitize_impression_text(raw, 40).lower()
    compact = _profile_item_norm(value)
    mapping = {
        'identity': 'identity',
        '身份': 'identity',
        '长期偏好': 'long_term_preference',
        'longtermpreference': 'long_term_preference',
        'preference': 'long_term_preference',
        '偏好': 'long_term_preference',
        '工程偏好': 'engineering_preference',
        'engineeringpreference': 'engineering_preference',
        '关系事实': 'relationship_fact',
        'relationship': 'relationship_fact',
        'relationshipfact': 'relationship_fact',
        '运维规则': 'ops_rule',
        'opsrule': 'ops_rule',
        'operationrule': 'ops_rule',
        '历史事件': 'historical_event',
        'historicalevent': 'historical_event',
        'trait': 'identity',
        'style': 'communication_preference',
        'communication': 'communication_preference',
        'communicationpreference': 'communication_preference',
        'technicalinterest': 'technical_interest',
        'interest': 'interest',
        '兴趣': 'interest',
        'general': 'general',
        'summary': 'general',
        'tag': 'tag_index',
        'tagindex': 'tag_index',
    }
    return mapping.get(value) or mapping.get(compact) or (value or 'general')


def _profile_item_semantic_key(category: str, text: Any) -> str:
    norm = _profile_item_norm(text)
    if not norm:
        return ''
    cat = _profile_item_category(category)
    key = norm
    replacements = [
        ('clean-direct-fix', 'cleandirectfix'),
        ('clean direct fix', 'cleandirectfix'),
        ('patchonpatch', 'patchonpatch'),
        ('patch-on-patch', 'patchonpatch'),
        ('fallback-heavy', 'fallbackheavy'),
    ]
    raw = str(text or '').lower()
    for old, new in replacements:
        raw = raw.replace(old, new)
    raw_norm = _profile_item_norm(raw)
    if any(token in raw_norm for token in ('短回复', '简短回复', '简短回答', '短句回答', '少废话', '少解释')):
        key = 'reply_style_short'
    elif any(token in raw_norm for token in ('cleandirectfix', 'patchonpatch', 'fallbackheavy', '兜底', '补丁叠补丁')) and any(token in raw_norm for token in ('不喜欢', '避免', '不要', '拒绝', '重视', '偏好', 'clean')):
        key = 'engineering_clean_direct_fix'
    elif '猫猫士多店' in raw_norm and any(token in raw_norm for token in ('唯一', '官方', '店名')):
        key = 'cat_store_official_name'
    elif any(token in raw_norm for token in ('当前发言人', 'currentspeaker')) and any(token in raw_norm for token in ('我我的本人', 'user_id')):
        key = 'current_speaker_first_person_binding'
    return f'{cat}:{key}'


def _item_similarity_match(candidate_norm: str, candidate_text: str, item: dict[str, Any], *, category: str = '') -> bool:
    item_norm = str(item.get('norm') or _profile_item_norm(item.get('text')))
    if not candidate_norm or not item_norm:
        return False
    item_category = str(item.get('category') or 'general')
    if category and _profile_item_category(category) != _profile_item_category(item_category):
        return False
    candidate_key = _profile_item_semantic_key(category or item_category, candidate_text)
    item_key = str(item.get('semantic_key') or _profile_item_semantic_key(item_category, item.get('text')))
    if candidate_key and item_key and candidate_key == item_key:
        return True
    if candidate_norm == item_norm:
        return True
    # Cheap semantic merge gate: only merge containment within the same category for substantial phrases.
    if len(candidate_norm) >= 8 and (candidate_norm in item_norm or item_norm in candidate_norm):
        return True
    for alias in list(item.get('aliases') or []):
        alias_norm = _profile_item_norm(alias)
        alias_key = _profile_item_semantic_key(item_category, alias)
        if alias_norm and (
            candidate_norm == alias_norm
            or (candidate_key and alias_key and candidate_key == alias_key)
            or (len(candidate_norm) >= 8 and (candidate_norm in alias_norm or alias_norm in candidate_norm))
        ):
            return True
    return False

def _profile_item_evidence(now: str, group_id: str = '', message_id: str = '', source: str = 'qqma_reply', confidence: float = 0.65, op: str = '') -> dict[str, Any]:
    evidence = {'ts': now, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'source': source, 'confidence': float(confidence)}
    if op:
        evidence['op'] = op
    return evidence


def _append_profile_item_evidence(item: dict[str, Any], evidence: dict[str, Any], now: str) -> None:
    ev = list(item.get('evidence') or [])
    ev.append(evidence)
    item['evidence'] = ev[-8:]
    item['evidence_count'] = int(item.get('evidence_count', 0) or 0) + 1
    item['update_count'] = max(
        int(item.get('update_count', 0) or 0),
        int(item.get('evidence_count', 0) or 0) - 1,
    ) + 1
    item['source'] = str(evidence.get('source') or item.get('source') or '')
    item['last_seen'] = now
    item['updated_at'] = now


def _find_profile_item_in_items(items: list[dict[str, Any]], *, target_id: str = '', text: str = '', category: str = '') -> dict[str, Any] | None:
    target = str(target_id or '').strip()
    if target:
        for item in items:
            if str(item.get('id') or '') == target:
                return item
    clean = _sanitize_impression_text(text, PROFILE_ITEM_TEXT_LIMIT)
    norm = _profile_item_norm(clean)
    cat = _profile_item_category(category) if category else ''
    if norm:
        for item in items:
            if cat and str(item.get('category') or '') != cat:
                continue
            if _item_similarity_match(norm, clean, item, category=cat):
                return item
    return None


def _find_profile_item(profile: dict[str, Any], *, target_id: str = '', text: str = '', category: str = '') -> dict[str, Any] | None:
    return _find_profile_item_in_items(_ensure_profile_items(profile), target_id=target_id, text=text, category=category)


def _archive_profile_item(item: dict[str, Any], *, now: str, evidence: dict[str, Any], reason: str = 'archived') -> None:
    item['status'] = 'archived'
    item['archive_reason'] = reason
    _append_profile_item_evidence(item, evidence, now)


def _apply_profile_op(
    profile: dict[str, Any],
    op: dict[str, Any],
    *,
    confidence: float,
    now: str,
    group_id: str = '',
    message_id: str = '',
    source: str = 'qqma_reply',
) -> bool:
    op_name = str(op.get('op') or 'add').strip()
    if op_name == 'no_change':
        return False
    text = _sanitize_impression_text(op.get('text') or op.get('value'), PROFILE_ITEM_TEXT_LIMIT)
    category = _profile_item_category(str(op.get('category') or op.get('type') or 'general'))
    polarity_explicit = _profile_op_has_explicit_polarity(op)
    polarity = _profile_item_polarity(op.get('polarity') if polarity_explicit else 'neutral')
    target_id = str(op.get('target_id') or op.get('id') or op.get('item_id') or '').strip()
    aliases = list(op.get('aliases') or []) if isinstance(op.get('aliases'), list) else []
    supersedes = [str(x).strip() for x in list(op.get('supersedes') or op.get('merge_ids') or op.get('target_ids') or []) if str(x).strip()]
    try:
        op_conf = max(0.0, min(1.0, float(op.get('confidence', confidence) or confidence)))
    except Exception:
        op_conf = confidence
    try:
        importance = max(0, min(100, int(op.get('importance')))) if op.get('importance') is not None else 65
    except Exception:
        importance = 65
    stability = _sanitize_impression_text(op.get('stability') or 'long_term', 32) or 'long_term'
    evidence = _profile_item_evidence(now, group_id, message_id, source, op_conf, op_name)

    if op_name == 'add':
        if not text:
            return False
        return _upsert_profile_item(profile, category=category, text=text, polarity=polarity, polarity_explicit=polarity_explicit, aliases=aliases, confidence=op_conf, now=now, group_id=group_id, message_id=message_id, source=source, importance=importance, stability=stability)

    if op_name == 'update':
        item = _find_profile_item(profile, target_id=target_id, text=text, category=category)
        if item is None:
            if not text:
                return False
            return _upsert_profile_item(profile, category=category, text=text, polarity=polarity, polarity_explicit=polarity_explicit, aliases=aliases, confidence=op_conf, now=now, group_id=group_id, message_id=message_id, source=source, importance=importance, stability=stability)
        old_text = str(item.get('text') or '')
        if text:
            item['text'] = text
            item['norm'] = _profile_item_norm(text)
            item['semantic_key'] = _profile_item_semantic_key(category, text)
        item['category'] = category or str(item.get('category') or 'general')
        item['polarity'] = _merge_profile_item_polarity(item.get('polarity'), polarity, incoming_explicit=polarity_explicit)
        item['aliases'] = _merge_aliases(list(item.get('aliases') or []), aliases + ([old_text] if old_text and text and old_text != text else []))
        item['confidence'] = max(float(item.get('confidence', 0.0) or 0.0), op_conf)
        item['importance'] = max(int(item.get('importance', 0) or 0), importance)
        item['stability'] = stability or str(item.get('stability') or 'long_term')
        item['status'] = 'active'
        _append_profile_item_evidence(item, evidence, now)
        return True

    if op_name == 'merge':
        if not text and not target_id:
            return False
        items = _ensure_profile_items(profile)
        canonical = _find_profile_item_in_items(items, target_id=target_id, text=text, category=category)
        if canonical is None:
            _upsert_profile_item(profile, category=category, text=text, polarity=polarity, polarity_explicit=polarity_explicit, aliases=aliases, confidence=op_conf, now=now, group_id=group_id, message_id=message_id, source=source, importance=importance, stability=stability)
            items = _ensure_profile_items(profile)
            canonical = _find_profile_item_in_items(items, text=text, category=category)
        if canonical is None:
            return False
        old_text = str(canonical.get('text') or '')
        if text and (len(text) >= len(old_text) or op_conf >= float(canonical.get('confidence', 0) or 0)):
            canonical['text'] = text
            canonical['norm'] = _profile_item_norm(text)
            canonical['semantic_key'] = _profile_item_semantic_key(category, text)
        merged_ids: list[str] = []
        for sid in supersedes:
            other = _find_profile_item_in_items(items, target_id=sid)
            if other is None or other is canonical:
                continue
            merged_ids.append(str(other.get('id') or sid))
            canonical['aliases'] = _merge_aliases(list(canonical.get('aliases') or []), [other.get('text')] + list(other.get('aliases') or []))
            canonical['evidence_count'] = int(canonical.get('evidence_count', 0) or 0) + int(other.get('evidence_count', 0) or 0)
            _archive_profile_item(other, now=now, evidence=evidence, reason='merged')
        canonical['aliases'] = _merge_aliases(list(canonical.get('aliases') or []), aliases + ([old_text] if old_text and text and old_text != text else []))
        canonical['polarity'] = _merge_profile_item_polarity(canonical.get('polarity'), polarity, incoming_explicit=polarity_explicit)
        canonical['confidence'] = max(float(canonical.get('confidence', 0.0) or 0.0), op_conf)
        canonical['importance'] = max(int(canonical.get('importance', 0) or 0), importance)
        canonical['stability'] = stability or str(canonical.get('stability') or 'long_term')
        canonical['supersedes'] = list(dict.fromkeys([*list(canonical.get('supersedes') or []), *merged_ids]))[-20:]
        canonical['status'] = 'active'
        _append_profile_item_evidence(canonical, evidence, now)
        return True

    item = _find_profile_item(profile, target_id=target_id, text=text, category=category)
    if item is None:
        return False
    if op_name == 'decay':
        item['importance'] = max(0, int(item.get('importance', 50) or 50) - 10)
        item['confidence'] = max(0.0, round(float(item.get('confidence', 0.65) or 0.65) * 0.9, 4))
        item['status'] = 'active'
        _append_profile_item_evidence(item, evidence, now)
        return True
    if op_name == 'archive':
        _archive_profile_item(item, now=now, evidence=evidence, reason='profile_op_archive')
        return True
    return False


def _upsert_profile_item(
    profile: dict[str, Any],
    *,
    category: str,
    text: str,
    confidence: float,
    now: str,
    polarity: str = 'neutral',
    polarity_explicit: bool = False,
    aliases: list[Any] | None = None,
    group_id: str = '',
    message_id: str = '',
    source: str = 'qqma_reply',
    importance: int = 50,
    stability: str = 'long_term',
) -> bool:
    clean = _sanitize_impression_text(text, PROFILE_ITEM_TEXT_LIMIT)
    if not clean:
        return False
    category = _profile_item_category(category)
    polarity = _profile_item_polarity(polarity)
    items = _ensure_profile_items(profile)
    norm = _profile_item_norm(clean)
    semantic_key = _profile_item_semantic_key(category, clean)
    evidence = {'ts': now, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'source': source, 'confidence': float(confidence)}

    # Tags are retrieval/classification aliases, not standalone fact owners when
    # a canonical fact already owns the same semantic content.
    canonical_search_categories = ['identity', 'long_term_preference', 'engineering_preference', 'communication_preference', 'technical_interest', 'relationship_fact', 'ops_rule', 'historical_event', 'general']
    candidate_categories = [category]
    if category == 'tag_index':
        candidate_categories = canonical_search_categories + ['tag_index']
    elif category == 'general':
        candidate_categories = canonical_search_categories + ['tag_index']
    else:
        candidate_categories = [category, 'tag_index', 'general']
    for search_category in candidate_categories:
        for item in items:
            if _item_similarity_match(norm, clean, item, category=search_category):
                if _profile_item_has_polarity_conflict(item, polarity, incoming_explicit=polarity_explicit):
                    conflict_item = _new_profile_item(
                        category=category,
                        text=clean,
                        polarity=polarity,
                        confidence=confidence,
                        now=now,
                        source=source,
                        importance=importance,
                        stability=stability,
                        aliases=aliases,
                        evidence=evidence,
                        status='conflict',
                        conflict_with=[str(item.get('id') or '')],
                        conflict_reason='polarity_conflict',
                    )
                    item['status'] = 'conflict'
                    item['conflict_with'] = list(dict.fromkeys([*list(item.get('conflict_with') or []), conflict_item['id']]))[:8]
                    item['conflict_reason'] = 'polarity_conflict'
                    item['updated_at'] = now
                    items.append(conflict_item)
                    profile['profile_items'] = _rank_profile_items(items)[:PROFILE_ITEM_STORE_LIMIT] + [
                        x for x in items
                        if isinstance(x, dict) and str(x.get('status') or 'active') != 'active'
                    ][-20:]
                    return True
                old_text = str(item.get('text') or '')
                if category != 'tag_index' and str(item.get('category') or '') in {'tag_index', 'general'} and category != 'general':
                    item['category'] = category
                    item['text'] = clean
                    item['norm'] = norm
                    item['semantic_key'] = semantic_key
                elif category != 'tag_index' and len(clean) > len(old_text) and confidence >= float(item.get('confidence', 0) or 0):
                    item['text'] = clean
                    item['norm'] = norm
                    item['semantic_key'] = semantic_key
                item['aliases'] = _merge_aliases(list(item.get('aliases') or []), list(aliases or []) + ([old_text, clean] if old_text and old_text != clean else [clean]))
                item['polarity'] = _merge_profile_item_polarity(item.get('polarity'), polarity, incoming_explicit=polarity_explicit)
                item['confidence'] = max(float(item.get('confidence', 0.0) or 0.0), float(confidence))
                item['importance'] = max(int(item.get('importance', 0) or 0), int(importance))
                item['evidence_count'] = int(item.get('evidence_count', 0) or 0) + 1
                item['update_count'] = max(
                    int(item.get('update_count', 0) or 0),
                    int(item.get('evidence_count', 0) or 0) - 1,
                ) + 1
                item['source'] = source
                item['last_seen'] = now
                item['updated_at'] = now
                ev = list(item.get('evidence') or [])
                ev.append(evidence)
                item['evidence'] = ev[-8:]
                item['status'] = 'active'
                return False

    item = _new_profile_item(
        category=category,
        text=clean,
        polarity=polarity,
        confidence=confidence,
        now=now,
        source=source,
        importance=importance,
        stability=stability,
        aliases=aliases,
        evidence=evidence,
    )
    items.append(item)
    active = _rank_profile_items(items)[:PROFILE_ITEM_STORE_LIMIT]
    archived = [x for x in items if isinstance(x, dict) and str(x.get('status') or 'active') != 'active']
    profile['profile_items'] = active + archived[-20:]
    return True

def _rank_profile_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        [x for x in items if isinstance(x, dict) and str(x.get('status') or 'active') == 'active' and str(x.get('text') or '').strip()],
        key=lambda row: (
            PROFILE_ITEM_CATEGORY_ORDER.get(str(row.get('category') or 'general'), 40),
            int(row.get('importance', 0) or 0),
            float(row.get('confidence', 0) or 0),
            int(row.get('evidence_count', 0) or 0),
            str(row.get('updated_at') or ''),
        ),
        reverse=True,
    )


def _rank_profile_items_for_display(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        [x for x in items if isinstance(x, dict) and str(x.get('status') or 'active') == 'active' and str(x.get('text') or '').strip()],
        key=lambda row: (
            PROFILE_ITEM_DISPLAY_CATEGORY_ORDER.get(_profile_item_category(str(row.get('category') or 'general')), 40),
            int(row.get('importance', 0) or 0),
            float(row.get('confidence', 0) or 0),
            int(row.get('evidence_count', 0) or 0),
            str(row.get('updated_at') or ''),
        ),
        reverse=True,
    )


def maintain_profile_items(profile: dict[str, Any], *, force: bool = False, now: str | None = None) -> dict[str, Any]:
    """Low-frequency deterministic profile maintainer.

    This is the profile database maintenance path: it merges same-category exact,
    normalized, alias, and semantic-key duplicates into one canonical item and archives
    stale duplicates. It is deliberately separate from reply rendering.
    """
    run_at = now or _now_iso()
    consolidation = profile.get('consolidation') if isinstance(profile.get('consolidation'), dict) else {}
    last = str(consolidation.get('last_profile_maintenance_at') or '')
    if last and not force:
        try:
            if datetime.fromisoformat(run_at) - datetime.fromisoformat(last) < timedelta(days=PROFILE_MAINTENANCE_MIN_INTERVAL_DAYS):
                return {'updated': False, 'reason': 'recently_maintained'}
        except Exception:
            pass
    raw_count = len(profile.get('profile_items') or []) if isinstance(profile.get('profile_items'), list) else 0
    items = _ensure_profile_items(profile)
    premerged_count = max(0, raw_count - len(items))
    active = _rank_profile_items(items)
    canonical: list[dict[str, Any]] = []
    archived_ids: list[str] = []
    profile_patch: list[dict[str, Any]] = []
    evidence = _profile_item_evidence(run_at, source='profile_maintainer', confidence=0.8, op='merge')
    for item in active:
        text = _sanitize_impression_text(item.get('text'), PROFILE_ITEM_TEXT_LIMIT)
        category = _profile_item_category(str(item.get('category') or 'general'))
        norm = _profile_item_norm(text)
        match = None
        for existing in canonical:
            item_key = str(item.get('semantic_key') or _profile_item_semantic_key(category, text))
            existing_key = str(existing.get('semantic_key') or _profile_item_semantic_key(str(existing.get('category') or category), existing.get('text')))
            if (item_key and existing_key and item_key == existing_key) or _item_similarity_match(norm, text, existing, category=category):
                match = existing
                break
        if match is None:
            item['category'] = category
            item['semantic_key'] = str(item.get('semantic_key') or _profile_item_semantic_key(category, text))
            canonical.append(item)
            continue
        match_polarity = _profile_item_polarity(match.get('polarity') or 'neutral')
        item_polarity = _profile_item_polarity(item.get('polarity') or 'neutral')
        if match_polarity in {'positive', 'negative'} and item_polarity in {'positive', 'negative'} and match_polarity != item_polarity:
            match['status'] = 'conflict'
            item['status'] = 'conflict'
            match['conflict_with'] = list(dict.fromkeys([*list(match.get('conflict_with') or []), str(item.get('id') or '')]))[:8]
            item['conflict_with'] = list(dict.fromkeys([*list(item.get('conflict_with') or []), str(match.get('id') or '')]))[:8]
            match['conflict_reason'] = 'polarity_conflict'
            item['conflict_reason'] = 'polarity_conflict'
            match['updated_at'] = run_at
            item['updated_at'] = run_at
            archived_ids.extend([str(match.get('id') or ''), str(item.get('id') or '')])
            profile_patch.append({'op': 'conflict', 'target_id': str(match.get('id') or ''), 'conflicts_with': [str(item.get('id') or '')], 'category': category, 'reason': 'polarity_conflict'})
            continue
        old_text = str(match.get('text') or '')
        if len(text) > len(old_text) and float(item.get('confidence', 0) or 0) >= float(match.get('confidence', 0) or 0):
            match['text'] = text
            match['norm'] = norm
            match['semantic_key'] = _profile_item_semantic_key(category, text)
        match['aliases'] = _merge_aliases(list(match.get('aliases') or []), [old_text, text] + list(item.get('aliases') or []))
        if _profile_item_polarity(match.get('polarity') or 'neutral') == 'neutral':
            match['polarity'] = _profile_item_polarity(item.get('polarity') or 'neutral')
        match['confidence'] = max(float(match.get('confidence', 0) or 0), float(item.get('confidence', 0) or 0))
        match['importance'] = max(int(match.get('importance', 0) or 0), int(item.get('importance', 0) or 0))
        match['evidence_count'] = int(match.get('evidence_count', 0) or 0) + int(item.get('evidence_count', 0) or 0)
        match['supersedes'] = list(dict.fromkeys([*list(match.get('supersedes') or []), str(item.get('id') or '')]))[-20:]
        _archive_profile_item(item, now=run_at, evidence=evidence, reason='maintainer_semantic_merge')
        archived_id = str(item.get('id') or '')
        archived_ids.append(archived_id)
        profile_patch.append({'op': 'merge', 'target_id': str(match.get('id') or ''), 'supersedes': [archived_id], 'category': category, 'text': str(match.get('text') or ''), 'reason': 'semantic_duplicate'})
    archived = [x for x in items if isinstance(x, dict) and str(x.get('status') or 'active') != 'active']
    profile['profile_items'] = _rank_profile_items(canonical)[:PROFILE_ITEM_STORE_LIMIT] + archived[-20:]
    consolidation['last_profile_maintenance_at'] = run_at
    consolidation['last_profile_maintenance_archived'] = len(archived_ids) + premerged_count
    consolidation['last_profile_patch'] = profile_patch[-20:]
    profile['consolidation'] = consolidation
    return {'updated': bool(archived_ids) or premerged_count > 0, 'reason': 'maintained', 'archived_ids': archived_ids, 'premerged_count': premerged_count, 'profile_patch': profile_patch[-20:]}


def apply_dynamic_profile_confidence_maintenance(
    profile: dict[str, Any],
    scored_items: list[dict[str, Any]],
    *,
    source: str = 'dream_dynamic_profile_maintenance',
    now: str | None = None,
    weight: float = PROFILE_DYNAMIC_CONFIDENCE_WEIGHT,
    archive_threshold: float = PROFILE_DYNAMIC_CONFIDENCE_ARCHIVE_THRESHOLD,
) -> dict[str, Any]:
    """Apply Dream/LLM confidence refresh to canonical profile_items[]."""
    run_at = now or _now_iso()
    items = _ensure_profile_items(profile)
    by_id = {str(item.get('id') or ''): item for item in items if isinstance(item, dict)}
    alpha = max(0.0, min(1.0, float(weight)))
    threshold = max(0.0, min(1.0, float(archive_threshold)))
    updated: list[dict[str, Any]] = []
    archived: list[dict[str, Any]] = []
    skipped = 0
    for row in scored_items[:PROFILE_ITEM_STORE_LIMIT]:
        if not isinstance(row, dict):
            skipped += 1
            continue
        item_id = str(row.get('id') or row.get('item_id') or row.get('target_id') or '').strip()
        item = by_id.get(item_id)
        if item is None or str(item.get('status') or 'active') != 'active':
            skipped += 1
            continue
        try:
            dream_confidence = max(0.0, min(1.0, float(row.get('dream_confidence'))))
        except Exception:
            skipped += 1
            continue
        old_confidence = max(0.0, min(1.0, float(item.get('confidence', 0.65) or 0.65)))
        new_confidence = round(alpha * old_confidence + (1.0 - alpha) * dream_confidence, 4)
        evidence = _profile_item_evidence(run_at, source=source, confidence=dream_confidence, op='dynamic_confidence_refresh')
        evidence['old_confidence'] = old_confidence
        evidence['new_confidence'] = new_confidence
        evidence['archive_threshold'] = threshold
        reason = _sanitize_impression_text(row.get('reason'), 120)
        if reason:
            evidence['reason'] = reason
        item['confidence'] = new_confidence
        if new_confidence < threshold:
            _archive_profile_item(item, now=run_at, evidence=evidence, reason='dynamic_confidence_below_threshold')
            archived.append({'id': item_id, 'old_confidence': old_confidence, 'dream_confidence': dream_confidence, 'new_confidence': new_confidence})
            continue
        _append_profile_item_evidence(item, evidence, run_at)
        updated.append({'id': item_id, 'old_confidence': old_confidence, 'dream_confidence': dream_confidence, 'new_confidence': new_confidence})
    active = _rank_profile_items([item for item in items if str(item.get('status') or 'active') == 'active'])
    inactive = [item for item in items if str(item.get('status') or 'active') != 'active']
    profile['profile_items'] = active[:PROFILE_ITEM_STORE_LIMIT] + inactive[-20:]
    consolidation = profile.get('consolidation') if isinstance(profile.get('consolidation'), dict) else {}
    consolidation['last_dynamic_profile_maintenance_at'] = run_at
    consolidation['last_dynamic_profile_maintenance_source'] = source
    consolidation['last_dynamic_profile_maintenance_weight'] = alpha
    consolidation['last_dynamic_profile_maintenance_archive_threshold'] = threshold
    consolidation['last_dynamic_profile_maintenance_updated'] = len(updated)
    consolidation['last_dynamic_profile_maintenance_archived'] = len(archived)
    consolidation['last_dynamic_profile_maintenance_patch'] = [*updated, *archived][-20:]
    profile['consolidation'] = consolidation
    return {
        'updated': bool(updated or archived),
        'reason': 'dynamic_confidence_maintained',
        'weight': alpha,
        'archive_threshold': threshold,
        'updated_items': updated,
        'archived_items': archived,
        'skipped': skipped,
    }


def profile_items_audit_summary(profile: dict[str, Any]) -> dict[str, Any]:
    """Return prompt-safe governance counters for the canonical profile_items path."""
    items = _ensure_profile_items(profile)
    active = [item for item in items if str(item.get('status') or 'active') == 'active']
    conflicts = [item for item in items if str(item.get('status') or 'active') in PROFILE_ITEM_CONFLICT_STATUSES]
    seen_semantic: dict[str, str] = {}
    duplicate_keys: set[str] = set()
    for item in active:
        category = _profile_item_category(str(item.get('category') or 'general'))
        text = _sanitize_impression_text(item.get('text'), PROFILE_ITEM_TEXT_LIMIT)
        key = str(item.get('semantic_key') or _profile_item_semantic_key(category, text))
        if not key:
            continue
        if key in seen_semantic:
            duplicate_keys.add(key)
        else:
            seen_semantic[key] = str(item.get('id') or '')
    return {
        'owner': 'profile_items[]',
        'active_count': len(active),
        'conflict_count': len(conflicts),
        'duplicate_semantic_count': len(duplicate_keys),
        'conflict_item_ids': [str(item.get('id') or '') for item in conflicts[:8]],
        'duplicate_semantic_keys': sorted(duplicate_keys)[:8],
    }


PROFILE_ITEM_CATEGORY_LABELS = {
    'identity': '身份事实',
    'long_term_preference': '长期偏好',
    'engineering_preference': '工程偏好',
    'relationship_fact': '关系事实',
    'ops_rule': '运维规则',
    'historical_event': '历史事件',
    'communication_preference': '沟通偏好',
    'technical_interest': '技术兴趣',
    'interest': '兴趣',
    'general': '画像项目',
    'tag_index': '标签索引',
}
PROFILE_ITEM_CATEGORY_PROMPT_LIMITS = {
    'identity': 4,
    'long_term_preference': 5,
    'engineering_preference': 5,
    'relationship_fact': 4,
    'ops_rule': 4,
    'historical_event': 3,
    'communication_preference': 4,
    'technical_interest': 3,
    'general': 4,
}
PROFILE_ITEM_PROMPT_CORE_LIMIT = 10
PROFILE_ITEM_PROMPT_RELEVANT_LIMIT = 8
PROFILE_ITEM_RELEVANCE_MIN_SCORE = 8
PROFILE_ITEM_PROMPT_REQUIRED_POLARITIES = ('positive', 'negative')
PROFILE_ITEM_CONFLICT_STATUSES = {'conflict'}


def _profile_item_has_polarity_conflict(existing: dict[str, Any], incoming_polarity: str, *, incoming_explicit: bool) -> bool:
    if not incoming_explicit:
        return False
    current = _profile_item_polarity(existing.get('polarity') or 'neutral')
    incoming = _profile_item_polarity(incoming_polarity or 'neutral')
    return current in {'positive', 'negative'} and incoming in {'positive', 'negative'} and current != incoming


def _new_profile_item(
    *,
    category: str,
    text: str,
    polarity: str,
    confidence: float,
    now: str,
    source: str,
    importance: int,
    stability: str,
    aliases: list[Any] | None = None,
    evidence: dict[str, Any] | None = None,
    status: str = 'active',
    conflict_with: list[str] | None = None,
    conflict_reason: str = '',
) -> dict[str, Any]:
    clean = _sanitize_impression_text(text, PROFILE_ITEM_TEXT_LIMIT)
    semantic_key = _profile_item_semantic_key(category, clean)
    identity_text = semantic_key or clean
    if status in PROFILE_ITEM_CONFLICT_STATUSES:
        identity_text = f'{identity_text}:conflict:{_profile_item_polarity(polarity)}:{clean}'
    item = {
        'id': _profile_item_id(category, identity_text),
        'source': source,
        'category': category,
        'polarity': _profile_item_polarity(polarity),
        'text': clean,
        'aliases': _merge_aliases([], list(aliases or [])),
        'norm': _profile_item_norm(clean),
        'semantic_key': semantic_key,
        'confidence': float(confidence),
        'importance': int(importance),
        'stability': stability,
        'status': status,
        'evidence_count': 1,
        'update_count': 1,
        'created_at': now,
        'updated_at': now,
        'last_seen': now,
        'evidence': [evidence] if evidence else [],
        'supersedes': [],
    }
    if conflict_with:
        item['conflict_with'] = list(dict.fromkeys([str(x) for x in conflict_with if str(x).strip()]))[:8]
    if conflict_reason:
        item['conflict_reason'] = conflict_reason
    return item


def _profile_query_tokens(*values: Any) -> list[str]:
    text = ' '.join(str(value or '') for value in values)
    raw_parts = re.findall(r'[A-Za-z0-9_+\-.#]{2,}|[\u4e00-\u9fff]{2,}', text.lower())
    tokens: list[str] = []
    seen: set[str] = set()
    expanded: list[str] = []
    for raw in raw_parts:
        expanded.append(raw)
        if re.fullmatch(r'[\u4e00-\u9fff]{5,}', raw):
            for size in (2, 3, 4):
                expanded.extend(raw[i:i + size] for i in range(0, max(0, len(raw) - size + 1)))
    for raw in expanded:
        token = raw.strip(' ，,;；。.!！?？:：、"\'“”‘’（）()[]【】<>《》')
        if len(token) < 2 or token in seen:
            continue
        seen.add(token)
        tokens.append(token)
    return tokens[:32]


def _profile_item_relevance_score(item: dict[str, Any], query_tokens: list[str], *, current_text: str = '', task_type: str = '') -> int:
    if not query_tokens:
        return 0
    category = _profile_item_category(str(item.get('category') or 'general'))
    haystack = _profile_item_norm(' '.join([
        str(item.get('text') or ''),
        ' '.join(str(x or '') for x in list(item.get('aliases') or [])),
        str(item.get('semantic_key') or ''),
        category,
    ]))
    if not haystack:
        return 0
    score = 0
    for token in query_tokens:
        norm = _profile_item_norm(token)
        if not norm:
            continue
        if norm in haystack:
            score += 12 if len(norm) >= 4 else 8
        elif len(norm) >= 4 and any(norm[:4] in part or part[:4] in norm for part in haystack.split()):
            score += 3
    current_norm = _profile_item_norm(current_text)
    task_norm = _profile_item_norm(task_type)
    if category == 'communication_preference' and any(x in current_norm for x in ('回复', '说话', '表情', '语气', '风格')):
        score += 8
    if category == 'engineering_preference' and any(x in current_norm for x in ('修复', '优化', '代码', '系统', '测试', '断言')):
        score += 8
    if category == 'technical_interest' and any(x in current_norm for x in ('代码', '脚本', '服务', '测试', '断言')):
        score += 6
    if category == 'ops_rule' and any(x in task_norm + current_norm for x in ('group', 'private', '权限', '规则', '路径', '审批')):
        score += 6
    return score


def select_profile_items_for_prompt(
    profile: dict[str, Any],
    *,
    current_text: str = '',
    task_type: str = '',
    group_id: str = '',
    limit: int = PROFILE_ITEM_PROMPT_LIMIT,
    core_limit: int = PROFILE_ITEM_PROMPT_CORE_LIMIT,
    relevant_limit: int = PROFILE_ITEM_PROMPT_RELEVANT_LIMIT,
) -> list[dict[str, Any]]:
    """Select prompt-facing profile_items with a small always-on core plus task-relevant items."""
    items = _rank_profile_items_for_display(_ensure_profile_items(profile))
    active = [
        item for item in items
        if _profile_item_category(str(item.get('category') or 'general')) != 'tag_index'
    ]
    max_total = max(1, int(limit or PROFILE_ITEM_PROMPT_LIMIT))
    core_categories = {'identity', 'communication_preference', 'ops_rule'}
    core: list[dict[str, Any]] = []
    selected_ids: set[str] = set()
    for required_category in ('identity', 'communication_preference', 'ops_rule'):
        if len(core) >= min(max_total, max(0, int(core_limit or 0))):
            break
        for item in active:
            category = _profile_item_category(str(item.get('category') or 'general'))
            if category != required_category:
                continue
            item_id = str(item.get('id') or item.get('semantic_key') or item.get('text') or '')
            if not item_id or item_id in selected_ids:
                continue
            core.append(item)
            selected_ids.add(item_id)
            break
    for item in active:
        category = _profile_item_category(str(item.get('category') or 'general'))
        if category not in core_categories:
            continue
        item_id = str(item.get('id') or item.get('semantic_key') or item.get('text') or '')
        if not item_id or item_id in selected_ids:
            continue
        core.append(item)
        selected_ids.add(item_id)
        if len(core) >= min(max_total, max(0, int(core_limit or 0))):
            break

    tokens = _profile_query_tokens(current_text, task_type, group_id)
    scored: list[tuple[int, dict[str, Any]]] = []
    for item in active:
        item_id = str(item.get('id') or item.get('semantic_key') or item.get('text') or '')
        if item_id in selected_ids:
            continue
        score = _profile_item_relevance_score(item, tokens, current_text=current_text, task_type=task_type)
        if score >= PROFILE_ITEM_RELEVANCE_MIN_SCORE:
            scored.append((score, item))
    scored.sort(
        key=lambda pair: (
            pair[0],
            PROFILE_ITEM_DISPLAY_CATEGORY_ORDER.get(_profile_item_category(str(pair[1].get('category') or 'general')), 40),
            int(pair[1].get('importance', 0) or 0),
            float(pair[1].get('confidence', 0) or 0),
            int(pair[1].get('evidence_count', 0) or 0),
            str(pair[1].get('updated_at') or ''),
        ),
        reverse=True,
    )
    relevant: list[dict[str, Any]] = []
    for _, item in scored:
        if len(core) + len(relevant) >= max_total or len(relevant) >= max(0, int(relevant_limit or 0)):
            break
        item_id = str(item.get('id') or item.get('semantic_key') or item.get('text') or '')
        if not item_id or item_id in selected_ids:
            continue
        relevant.append(item)
        selected_ids.add(item_id)

    if not core and not relevant:
        selected = active[:max_total]
        selected_ids = {
            str(item.get('id') or item.get('semantic_key') or item.get('text') or '')
            for item in selected
        }
        core_count = 0
    else:
        if len(core) + len(relevant) < max_total:
            for item in active:
                if len(core) + len(relevant) >= max_total:
                    break
                item_id = str(item.get('id') or item.get('semantic_key') or item.get('text') or '')
                if not item_id or item_id in selected_ids:
                    continue
                relevant.append(item)
                selected_ids.add(item_id)
        selected = (core + relevant)[:max_total]
        core_count = len(core[:max_total])

    prompt_bucket_categories = {'communication_preference', 'tag_index'}
    for required_polarity in PROFILE_ITEM_PROMPT_REQUIRED_POLARITIES:
        if any(
            _profile_item_polarity(item.get('polarity') or 'neutral') == required_polarity
            and _profile_item_category(str(item.get('category') or 'general')) not in prompt_bucket_categories
            for item in selected
        ):
            continue
        replacement = next(
            (
                item for item in active
                if _profile_item_polarity(item.get('polarity') or 'neutral') == required_polarity
                and _profile_item_category(str(item.get('category') or 'general')) not in prompt_bucket_categories
                and str(item.get('id') or item.get('semantic_key') or item.get('text') or '') not in selected_ids
            ),
            None,
        )
        if replacement is None:
            continue
        if len(selected) < max_total:
            selected.append(replacement)
            selected_ids.add(str(replacement.get('id') or replacement.get('semantic_key') or replacement.get('text') or ''))
            continue
        if len(selected) > core_count:
            removed = selected.pop()
            removed_id = str(removed.get('id') or removed.get('semantic_key') or removed.get('text') or '')
            selected_ids.discard(removed_id)
            selected.append(replacement)
            selected_ids.add(str(replacement.get('id') or replacement.get('semantic_key') or replacement.get('text') or ''))
    return selected[:max_total]


def profile_item_prompt_lines(items: list[dict[str, Any]], *, limit: int = PROFILE_ITEM_PROMPT_LIMIT, preserve_order: bool = False) -> list[str]:
    ranked = list(items) if preserve_order else _rank_profile_items_for_display(items)
    speech_values: list[str] = []
    polarity_grouped: dict[str, list[str]] = {'neutral': [], 'positive': [], 'negative': []}
    seen: set[str] = set()
    total = 0
    for item in ranked:
        category = _profile_item_category(str(item.get('category') or 'general'))
        if category == 'tag_index':
            continue
        text = _sanitize_impression_text(item.get('text'), PROFILE_ITEM_TEXT_LIMIT)
        semantic_key = str(item.get('semantic_key') or _profile_item_semantic_key(category, text))
        norm = _profile_item_norm(text)
        dedupe_key = semantic_key or f'{category}:{norm}'
        if not text or dedupe_key in seen:
            continue
        if any(dedupe_key and prev and (dedupe_key in prev or prev in dedupe_key) and min(len(dedupe_key), len(prev)) >= 10 for prev in seen):
            continue
        if category == 'communication_preference':
            if len(speech_values) >= PROFILE_ITEM_CATEGORY_PROMPT_LIMITS.get(category, 3):
                continue
            speech_values.append(text)
        else:
            polarity = _profile_item_polarity(item.get('polarity') or 'neutral')
            bucket = polarity_grouped.setdefault(polarity, [])
            if len(bucket) >= PROFILE_ITEM_CATEGORY_PROMPT_LIMITS.get(category, 3):
                continue
            bucket.append(text)
        seen.add(dedupe_key)
        total += 1
        if total >= limit:
            break
    lines: list[str] = []
    if speech_values:
        lines.append('沟通偏好: ' + '；'.join(speech_values))
    for polarity, label in (('neutral', '中性印象'), ('positive', '正面印象'), ('negative', '负面印象')):
        values = polarity_grouped.get(polarity) or []
        if values:
            lines.append(f'{label}: ' + '；'.join(values))
    return lines


def _render_profile_item_line(items: list[dict[str, Any]], *, limit: int = PROFILE_ITEM_PROMPT_LIMIT, preserve_order: bool = False) -> str:
    return '\n'.join(profile_item_prompt_lines(items, limit=limit, preserve_order=preserve_order))


def render_profile_for_user(profile: dict[str, Any], *, page: int = 1, page_size: int = 12) -> str:
    """Render a paged, user-visible profile detail view without feeding it to the model prompt."""
    uid = str(profile.get('user_id') or '').strip()
    items = _rank_profile_items_for_display(_ensure_profile_items(profile))
    active = [
        item for item in items
        if _profile_item_category(str(item.get('category') or 'general')) != 'tag_index'
    ]
    size = max(1, min(30, int(page_size or 12)))
    total = len(active)
    pages = max(1, (total + size - 1) // size)
    page_no = max(1, min(pages, int(page or 1)))
    start = (page_no - 1) * size
    current = active[start:start + size]
    lines = [f'【用户画像详情】{uid}', f'第 {page_no}/{pages} 页 · 共 {total} 条']
    if not current:
        lines.append('暂无画像项目。')
        return '\n'.join(lines)
    for item in current:
        category = _profile_item_category(str(item.get('category') or 'general'))
        label = PROFILE_ITEM_CATEGORY_LABELS.get(category, PROFILE_ITEM_CATEGORY_LABELS['general'])
        polarity = _profile_item_polarity(item.get('polarity') or 'neutral')
        text = _sanitize_impression_text(item.get('text'), PROFILE_ITEM_TEXT_LIMIT)
        confidence = float(item.get('confidence', 0) or 0)
        evidence_count = int(item.get('evidence_count', 0) or 0)
        item_id = str(item.get('id') or '')[:16]
        lines.append(f'- {item_id} [{label}/{polarity}] {text} (confidence={confidence:.2f}, evidence={evidence_count})')
    if page_no < pages:
        lines.append(f'发送“我的画像 {page_no + 1}”查看下一页。')
    return '\n'.join(lines)


def _profile_item_status_tags(profile: dict[str, Any], *, limit: int = 4) -> list[str]:
    tags: list[str] = []
    seen: set[str] = set()
    ranked = _rank_profile_items(_ensure_profile_items(profile))

    def add_tag(text: str) -> None:
        norm = _profile_item_norm(text)
        if not text or not norm or norm in seen or len(tags) >= max(1, int(limit or 4)):
            return
        seen.add(norm)
        tags.append(text)

    for item in ranked:
        category = _profile_item_category(str(item.get('category') or 'general'))
        if category != 'tag_index':
            continue
        add_tag(_sanitize_impression_text(item.get('text'), 40))
    for item in ranked:
        if len(tags) >= max(1, int(limit or 4)):
            break
        category = _profile_item_category(str(item.get('category') or 'general'))
        if category == 'tag_index':
            continue
        add_tag(PROFILE_ITEM_CATEGORY_LABELS.get(category, PROFILE_ITEM_CATEGORY_LABELS['general']))
    return tags


def _profile_item_status_impressions(profile: dict[str, Any], *, limit: int = 3) -> list[str]:
    l3_items = profile.get('_l3_memory_items') if isinstance(profile.get('_l3_memory_items'), list) else []
    # L3 is the preferred source, but runtime profile_items remains the canonical
    # supplement when L3 is partial. Keep the source priority while preventing
    # duplicate impressions from entering ranking.
    source_items = [*l3_items, *_ensure_profile_items(profile)]
    candidates: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_texts: set[str] = set()
    for item in source_items:
        if not isinstance(item, dict) or str(item.get('status') or 'active') != 'active':
            continue
        if str(item.get('affinity_status_visibility') or 'visible') != 'visible':
            continue
        if _profile_item_category(str(item.get('category') or 'general')) == 'tag_index':
            continue
        text = _sanitize_impression_text(item.get('text'), PROFILE_ITEM_TEXT_LIMIT)
        norm = _profile_item_norm(text)
        if not text or not norm:
            continue
        item_id = str(item.get('id') or '').strip()
        if (item_id and item_id in seen_ids) or norm in seen_texts:
            continue
        if item_id:
            seen_ids.add(item_id)
        seen_texts.add(norm)
        candidates.append(item)
    if not candidates:
        return []

    def status_rank(item: dict[str, Any]) -> tuple[float, int, int, str]:
        try:
            importance = int(item.get('importance', 0) or 0)
        except Exception:
            importance = 0
        try:
            confidence = float(item.get('confidence', 0) or 0)
        except Exception:
            confidence = 0.0
        try:
            evidence_count = int(item.get('evidence_count', 0) or 0)
        except Exception:
            evidence_count = 0
        return (confidence, importance, evidence_count, str(item.get('updated_at') or ''))

    impressions: list[str] = []
    seen: set[str] = set()
    ranked = sorted(
        candidates,
        key=lambda item: (
            *status_rank(item),
            PROFILE_ITEM_DISPLAY_CATEGORY_ORDER.get(_profile_item_category(str(item.get('category') or 'general')), 40),
        ),
        reverse=True,
    )
    for item in ranked:
        text = _sanitize_impression_text(item.get('text'), 52)
        norm = _profile_item_norm(text)
        if not text or not norm or norm in seen:
            continue
        seen.add(norm)
        try:
            confidence = max(0.0, min(1.0, float(item.get('confidence', 0) or 0)))
        except Exception:
            confidence = 0.0
        impressions.append(f'{text}（{confidence:.2f}）')
        if len(impressions) >= max(1, int(limit or 3)):
            break
    return impressions


def _legacy_impressions_to_profile_items(profile: dict[str, Any]) -> bool:
    impressions = _ensure_impressions(profile)
    items_before = len(_ensure_profile_items(profile))
    now = str(impressions.get('updated_at') or _now_iso())
    for tag in list(impressions.get('tags') or []):
        if isinstance(tag, dict):
            name = _sanitize_impression_text(tag.get('name'), 80)
            conf = float(tag.get('confidence', 0.65) or 0.65)
        else:
            name = _sanitize_impression_text(tag, 80)
            conf = 0.65
        if name:
            _upsert_profile_item(profile, category='tag', text=name, confidence=conf, now=now, source='legacy_impressions', importance=35)
    for note in list(impressions.get('notes') or []):
        if isinstance(note, dict):
            text = _sanitize_impression_text(note.get('text'), PROFILE_ITEM_TEXT_LIMIT)
            cat = _profile_item_category(str(note.get('category') or 'general'))
            conf = float(note.get('confidence', 0.65) or 0.65)
        else:
            text = _sanitize_impression_text(note, PROFILE_ITEM_TEXT_LIMIT)
            cat = 'general'
            conf = 0.65
        if text:
            _upsert_profile_item(profile, category=cat, text=text, confidence=conf, now=now, source='legacy_impressions', importance=55)
    return len(_ensure_profile_items(profile)) != items_before

def _render_user_profile_impression_markdown(profile: dict[str, Any]) -> str:
    uid = str(profile.get('user_id') or '').strip()
    items = _rank_profile_items(_ensure_profile_items(profile))
    impressions = _ensure_impressions(profile)
    lines = [
        f'# User Profile Items - {uid}',
        '',
        f'user_id: {uid}',
        f'updated_at: {str(impressions.get("updated_at") or "")}',
        'canonical_owner: profile_items[]',
    ]
    if items:
        lines.extend(['', '## 画像项目'])
        for item in items[:40]:
            category = _sanitize_impression_text(item.get('category') or 'general', 40) or 'general'
            text = _sanitize_impression_text(item.get('text'), PROFILE_ITEM_TEXT_LIMIT)
            if text:
                polarity = _profile_item_polarity(item.get('polarity') or 'neutral')
                lines.append(f"- [{category}/{polarity}] {text} (confidence={float(item.get('confidence', 0) or 0):.2f}, evidence={int(item.get('evidence_count', 0) or 0)})")
    history = [x for x in list(impressions.get('history') or []) if isinstance(x, dict)]
    if history:
        lines.extend(['', '## 最近画像候选'])
        for item in history[-12:]:
            delta = _sanitize_impression_text(item.get('summary_delta') or item.get('reason'), 160)
            if delta:
                lines.append(f"- {str(item.get('ts') or '')}: {delta}")
    return '\n'.join(lines).rstrip() + '\n'

def write_user_profile_impression_markdown(profile: dict[str, Any]) -> Path | None:
    uid = str(profile.get('user_id') or '').strip()
    if not uid:
        return None
    path = user_profile_impression_path(uid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_render_user_profile_impression_markdown(profile), encoding='utf-8')
    _log('user_profile_impression_markdown_updated', {'user_id': uid, 'path': str(path)})
    return path


def apply_user_impression_delta(user_id: str, impression: dict[str, Any] | None, group_id: str | None = None, message_id: str | None = None, *, source: str = 'qqma_reply') -> dict[str, Any]:
    if str(source or '').strip() == 'qqma_reply':
        return {'updated': False, 'reason': 'qqma_direct_profile_write_archived'}
    uid = str(user_id or '').strip()
    if not uid or not isinstance(impression, dict):
        return {'updated': False, 'reason': 'missing_impression_or_user'}
    summary_delta = _sanitize_impression_text(impression.get('summary_delta'), 180)
    raw_tags = impression.get('tags') if isinstance(impression.get('tags'), list) else []
    raw_traits = impression.get('traits') if isinstance(impression.get('traits'), list) else []
    raw_preferences = impression.get('preferences') if isinstance(impression.get('preferences'), list) else []
    raw_notes = impression.get('notes') if isinstance(impression.get('notes'), list) else []
    raw_profile_ops = impression.get('profile_ops') if isinstance(impression.get('profile_ops'), list) else []
    has_content = bool(
        summary_delta
        or any(_sanitize_impression_text(x, 80) for x in raw_tags)
        or any(_sanitize_impression_text(x, 80) for x in raw_traits)
        or any(_sanitize_impression_text(x, 80) for x in raw_preferences)
        or any(_sanitize_impression_text((x.get('text') or x.get('value')) if isinstance(x, dict) else x, 120) for x in raw_notes)
        or any(
            isinstance(x, dict)
            and (
                str(x.get('op') or '') == 'no_change'
                or _sanitize_impression_text(x.get('text') or x.get('value'), 120)
                or str(x.get('target_id') or x.get('id') or x.get('item_id') or '').strip()
                or any(str(v).strip() for v in list(x.get('supersedes') or x.get('merge_ids') or x.get('target_ids') or []))
            )
            for x in raw_profile_ops
        )
    )
    if not has_content:
        _log('user_impression_delta_ignored_empty', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or '')})
        return {'updated': False, 'reason': 'empty_impression'}
    try:
        confidence = max(0.0, min(1.0, float(impression.get('confidence', 0.5) or 0.5)))
    except Exception:
        confidence = 0.5
    if confidence == 0.5:
        confidence = IMPRESSION_MIN_CONFIDENCE
    if confidence < IMPRESSION_MIN_CONFIDENCE:
        _log('user_impression_delta_ignored_low_confidence', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'confidence': confidence})
        return {'updated': False, 'reason': 'low_confidence'}
    if raw_profile_ops and all(isinstance(x, dict) and str(x.get('op') or '') == 'no_change' for x in raw_profile_ops) and not any([summary_delta, raw_tags, raw_traits, raw_preferences, raw_notes]):
        _log('user_profile_ops_no_change', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or '')})
        return {'updated': False, 'reason': 'no_change'}
    now = _now_iso()
    profile = load_user_profile(uid)
    _ensure_profile_items(profile)
    updated_items = False

    # Canonical profile write path: profile_ops -> profile_items[].
    # Legacy impression append fields below are migration-only compatibility readers.
    for op in raw_profile_ops[:8]:
        if not isinstance(op, dict):
            continue
        updated_items = _apply_profile_op(
            profile,
            op,
            confidence=confidence,
            now=now,
            group_id=str(group_id or ''),
            message_id=str(message_id or ''),
            source=source,
        ) or updated_items
    for tag in raw_tags[:8]:
        text = _sanitize_impression_text(tag, 80)
        if text:
            updated_items = _upsert_profile_item(
                profile,
                category='tag',
                text=text,
                confidence=confidence,
                now=now,
                group_id=str(group_id or ''),
                message_id=str(message_id or ''),
                source=source,
                importance=35,
            ) or updated_items
    for value in raw_traits[:8]:
        text = _sanitize_impression_text(value, 120)
        if text:
            updated_items = _upsert_profile_item(
                profile,
                category='trait',
                text=text,
                confidence=confidence,
                now=now,
                group_id=str(group_id or ''),
                message_id=str(message_id or ''),
                source=source,
                importance=55,
            ) or updated_items
    for value in raw_preferences[:8]:
        text = _sanitize_impression_text(value, 120)
        if text:
            updated_items = _upsert_profile_item(
                profile,
                category='preference',
                text=text,
                confidence=confidence,
                now=now,
                group_id=str(group_id or ''),
                message_id=str(message_id or ''),
                source=source,
                importance=60,
            ) or updated_items
    for raw in raw_notes[:8]:
        if not isinstance(raw, dict):
            text = _sanitize_impression_text(raw, 120)
            category = 'general'
            note_conf = confidence
        else:
            text = _sanitize_impression_text(raw.get('text') or raw.get('value'), 120)
            category = _profile_item_category(str(raw.get('category') or raw.get('type') or 'general'))
            try:
                note_conf = max(0.0, min(1.0, float(raw.get('confidence', confidence) or confidence)))
            except Exception:
                note_conf = confidence
        if text and note_conf >= IMPRESSION_MIN_CONFIDENCE:
            updated_items = _upsert_profile_item(
                profile,
                category=category,
                text=text,
                confidence=note_conf,
                now=now,
                group_id=str(group_id or ''),
                message_id=str(message_id or ''),
                source=source,
                importance=65,
            ) or updated_items
    if summary_delta:
        updated_items = _upsert_profile_item(
            profile,
            category='summary',
            text=summary_delta,
            confidence=confidence,
            now=now,
            group_id=str(group_id or ''),
            message_id=str(message_id or ''),
            source=source,
            importance=45,
        ) or updated_items

    impressions = _ensure_impressions(profile)
    history = [dict(x) for x in list(impressions.get('history') or []) if isinstance(x, dict)]
    reason = _sanitize_impression_text(impression.get('reason'), 120)
    history.append({'ts': now, 'summary_delta': summary_delta, 'reason': reason, 'confidence': confidence, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'source': source, 'canonical_path': 'profile_items'})
    impressions['history'] = history[-60:]
    impressions['updated_at'] = now
    profile['impressions'] = impressions
    save_user_profile(profile)
    md_path = write_user_profile_impression_markdown(profile)
    _log('user_impression_delta_applied', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'confidence': confidence, 'summary_delta': summary_delta[:80], 'md_path': str(md_path or '')})
    return {'updated': True, 'reason': 'applied', 'md_path': str(md_path or ''), 'confidence': confidence}


def _affinity_level(score: int) -> str:
    v = int(score)
    if v <= 19:
        return 'hostile'
    if v <= 39:
        return 'distant'
    if v <= 59:
        return 'neutral'
    if v <= 79:
        return 'friendly'
    if v <= 89:
        return 'close'
    if v <= 100:
        return 'best_friend'
    return 'soulmate'


def _story_stage_from_scores(affinity_score: int, trust_score: int, *, soulmate: bool = False) -> str:
    if soulmate:
        return 'soulmate'
    a = int(affinity_score)
    t = int(trust_score)
    if a >= 88 and t >= 82:
        return 'best_friend'
    if a >= 75 and t >= 70:
        return 'close'
    if a >= 60 and t >= 55:
        return 'friendly'
    return 'neutral'




_LEVEL_DISPLAY = {
    'hostile': {'stage': '疏远', 'mood': '拒绝互动', 'route': '关系修复线'},
    'distant': {'stage': '冷淡', 'mood': '拒绝互动', 'route': '观察线'},
    'neutral': {'stage': '普通', 'mood': '平稳', 'route': '共通线'},
    'friendly': {'stage': '熟悉', 'mood': '有点放松', 'route': '友好线'},
    'close': {'stage': '信赖', 'mood': '愿意靠近', 'route': '信赖线'},
    'best_friend': {'stage': '亲密', 'mood': '明显偏心', 'route': '亲密线'},
    'soulmate': {'stage': '特别', 'mood': '特别在意', 'route': '特别线'},
}


CHAPTER_STORYLINE: tuple[dict[str, Any], ...] = (
    {
        'chapter': 1,
        'title': '初识与观察',
        'theme': 'Alyx 开始认识你，但仍保持距离。',
        'required_affinity': 50,
        'required_trust': 50,
        'progress_range': (0, 19),
        'animation_node': 'chapter_1_first_observe',
        'animation_title': '第一次被 Alyx 记住',
        'animation_prompt': '房间角落或窗边，Alyx 猫耳微竖，手里拿着用户送的小鱼干，警惕又好奇，cinematic anime, soft lighting, SFW。',
        'unlock_interaction': {
            'target_chapter': 2,
            'field': 'chapter_1_to_2_unlock',
            'event_id': 'chapter_1_first_observe',
            'title': '第一次被 Alyx 记住',
            'types': ('specific_item', 'key_dialogue', 'promise', 'shared_activity'),
            'requirement': '完成一次能让 Alyx 真正确认用户稳定、友好、不会虚空投喂的门槛互动；可以是 C1 相关真实道具，也可以是关键对话、承诺或共同完成的小活动。',
        },
        'nodes': (
            {'scene_id': 'first_normal_interaction', 'title': '第一次正常互动', 'progress': 3, 'trigger_tags': ('trust_build',)},
            {'scene_id': 'cat_feed_dried_fish', 'title': '投喂小鱼干', 'progress': 5, 'trigger_tags': ('gift_feed',)},
            {'scene_id': 'first_familiar_scent', 'title': '熟悉气味', 'progress': 8, 'trigger_tags': ('trust_build',)},
            {'scene_id': 'first_willing_closer', 'title': '愿意靠近一点', 'progress': 12, 'trigger_tags': ('quality_companionship', 'trust_build')},
            {'scene_id': 'first_remembered_habit', 'title': '记住你的习惯', 'progress': 15, 'trigger_tags': ('trust_build', 'quality_companionship')},
            {'scene_id': 'chapter_1_first_observe', 'title': '第一次被 Alyx 记住', 'progress': 18, 'trigger_tags': ('trust_build', 'quality_companionship')},
        ),
    },
    {
        'chapter': 2,
        'title': '习惯你的存在',
        'theme': 'Alyx 开始习惯你的出现，回应更自然。',
        'required_affinity': 60,
        'required_trust': 55,
        'progress_range': (20, 39),
        'animation_node': 'chapter_2_familiar_presence',
        'animation_title': '熟悉的气味',
        'animation_prompt': '必须出现 Alyx 本人作为画面主体：银灰短卷发猫耳少女，绿眼睛，银灰猫尾，黑色蕾丝项圈。第2章《习惯你的存在》情景：Alyx 坐在用户旁边的温暖房间里，抱着小零食或逗猫棒玩具，尾巴轻轻碰到身边的位置，表情比之前放松，安静但亲近。cinematic anime illustration, warm soft light, cozy room, SFW, no text, no neon sign, no empty background。',
        'unlock_interaction': {
            'target_chapter': 3,
            'field': 'chapter_2_to_3_unlock',
            'event_id': 'chapter_2_familiar_presence',
            'title': '习惯你的存在',
            'types': ('key_dialogue', 'shared_activity', 'specific_item', 'promise'),
            'requirement': '完成一次让 Alyx 感到用户稳定存在、互动自然不催促的门槛互动；重点是熟悉感和持续陪伴，而不是刷道具数量。',
        },
        'nodes': (
            {'scene_id': 'noticed_regular_presence', 'title': '注意到你的出现', 'progress': 22, 'trigger_tags': ('trust_build',)},
            {'scene_id': 'familiar_scent_01', 'title': '熟悉的气味', 'progress': 24, 'trigger_tags': ('gift_feed', 'quality_companionship')},
            {'scene_id': 'cat_toy_teaser_wand', 'title': '一起玩逗猫棒', 'progress': 28, 'trigger_tags': ('quality_companionship',)},
            {'scene_id': 'relaxed_reply_01', 'title': '回应变得自然', 'progress': 32, 'trigger_tags': ('quality_companionship', 'trust_build')},
            {'scene_id': 'beside_position_01', 'title': '留下身边位置', 'progress': 35, 'trigger_tags': ('care_support', 'quality_companionship')},
            {'scene_id': 'chapter_2_familiar_presence', 'title': '习惯你的存在', 'progress': 38, 'trigger_tags': ('quality_companionship', 'trust_build')},
        ),
    },
    {
        'chapter': 3,
        'title': '信任建立',
        'theme': 'Alyx 不只是接受投喂，而是开始信任你。',
        'required_affinity': 70,
        'required_trust': 65,
        'progress_range': (40, 59),
        'animation_node': 'chapter_3_trust_bridge',
        'animation_title': '建立羁绊',
        'animation_prompt': '夜晚窗边或安静房间里，Alyx 放下戒备，靠近一点坐下，猫耳放松，像是在认真听用户说话，cinematic anime, emotional, SFW。',
        'unlock_interaction': {
            'target_chapter': 4,
            'field': 'chapter_3_to_4_unlock',
            'event_id': 'chapter_3_trust_bridge',
            'title': '建立羁绊',
            'types': ('key_dialogue', 'promise', 'shared_activity'),
            'requirement': '完成一次能证明用户可靠、认真倾听或兑现承诺的门槛互动，让信任从普通陪伴变成可确认的羁绊。',
        },
        'nodes': (
            {'scene_id': 'trust_bridge_01', 'title': '信任之桥', 'progress': 40, 'trigger_tags': ('care_support', 'trust_build')},
            {'scene_id': 'quiet_accompany_01', 'title': '安静陪伴', 'progress': 44, 'trigger_tags': ('care_support', 'quality_companionship')},
            {'scene_id': 'conflict_repair_01', 'title': '关系修复', 'progress': 48, 'trigger_tags': ('trust_build',)},
            {'scene_id': 'serious_listening_01', 'title': '认真听你说话', 'progress': 52, 'trigger_tags': ('care_support', 'trust_build')},
            {'scene_id': 'guard_lowering_01', 'title': '放下戒备前夜', 'progress': 55, 'trigger_tags': ('trust_build', 'care_support')},
            {'scene_id': 'chapter_3_trust_bridge', 'title': '建立羁绊', 'progress': 58, 'trigger_tags': ('care_support', 'trust_build')},
        ),
    },
    {
        'chapter': 4,
        'title': '偏心与依赖',
        'theme': 'Alyx 对你明显区别对待，出现偏心和依赖感。',
        'required_affinity': 80,
        'required_trust': 75,
        'progress_range': (60, 79),
        'animation_node': 'chapter_4_special_bias',
        'animation_title': '只给你的反应',
        'animation_prompt': 'Alyx 把纸箱城堡、毛毯或专属位置让给用户，表面嘴硬，动作却明显偏心，cinematic anime, cozy room, SFW。',
        'unlock_interaction': {
            'target_chapter': 5,
            'field': 'chapter_4_to_5_unlock',
            'event_id': 'chapter_4_special_bias',
            'title': '只给你的反应',
            'types': ('shared_activity', 'promise', 'key_dialogue', 'specific_item'),
            'requirement': '完成一次让 Alyx 表现出明显偏心或主动保留位置的门槛互动，必须是自然互动里的区别对待证据。',
        },
        'nodes': (
            {'scene_id': 'soft_preference_01', 'title': '下意识偏向你', 'progress': 62, 'trigger_tags': ('promise_kept', 'trust_build')},
            {'scene_id': 'special_bias_01', 'title': '只给你的反应', 'progress': 64, 'trigger_tags': ('quality_companionship', 'promise_kept')},
            {'scene_id': 'reserved_spot_01', 'title': '给你留的位置', 'progress': 68, 'trigger_tags': ('quality_companionship', 'care_support')},
            {'scene_id': 'cat_toy_cardboard_castle', 'title': '占领纸箱城堡', 'progress': 70, 'trigger_tags': ('quality_companionship',)},
            {'scene_id': 'visible_reliance_01', 'title': '明显依赖', 'progress': 74, 'trigger_tags': ('trust_build', 'promise_kept')},
            {'scene_id': 'chapter_4_special_bias', 'title': '偏心与依赖', 'progress': 78, 'trigger_tags': ('quality_companionship', 'trust_build')},
        ),
    },
    {
        'chapter': 5,
        'title': '专属信号',
        'theme': 'Alyx 开始留下只给你的信号，关系进入更明确的专属路线。',
        'required_affinity': 88,
        'required_trust': 82,
        'progress_range': (80, 84),
        'animation_node': 'chapter_5_exclusive_bond',
        'animation_title': '专属信号',
        'animation_prompt': 'Alyx 主动靠近，在柔和灯光下看向用户，背景里有此前互动留下的小鱼干包装、毛线球、纸箱城堡或星愿铃铛，cinematic anime, intimate but SFW, non-explicit。',
        'unlock_interaction': {
            'target_chapter': 6,
            'field': 'chapter_5_to_6_unlock',
            'event_id': 'chapter_5_exclusive_bond',
            'title': '专属信号',
            'types': ('key_dialogue', 'promise', 'shared_activity'),
            'requirement': '完成一次 Alyx 主动给出或回应专属信号的门槛互动；用户需要稳定接住，不把亲近当作理所当然。',
        },
        'nodes': (
            {'scene_id': 'exclusive_signal_01', 'title': '专属信号', 'progress': 82, 'trigger_tags': ('promise_kept', 'trust_build')},
            {'scene_id': 'chapter_5_exclusive_bond', 'title': '专属羁绊', 'progress': 84, 'trigger_tags': ('promise_kept', 'trust_build')},
        ),
    },
    {
        'chapter': 6,
        'title': '安静依赖',
        'theme': 'Alyx 在安静时也愿意依赖用户，不再只靠玩笑维持距离。',
        'required_affinity': 92,
        'required_trust': 88,
        'progress_range': (85, 89),
        'animation_node': 'chapter_6_quiet_dependence',
        'animation_title': '安静依赖',
        'animation_prompt': '安静夜晚，Alyx 靠在用户身边休息，猫耳放松，窗边柔光，气氛安心而克制，cinematic anime illustration, SFW, no text。',
        'unlock_interaction': {
            'target_chapter': 7,
            'field': 'chapter_6_to_7_unlock',
            'event_id': 'chapter_6_quiet_dependence',
            'title': '安静依赖',
            'types': ('key_dialogue', 'promise', 'shared_activity'),
            'requirement': '完成一次不催促、不索取、能让 Alyx 安静依赖的门槛互动；重点是陪伴稳定性。',
        },
        'nodes': (
            {'scene_id': 'quiet_dependence_01', 'title': '安静依赖', 'progress': 86, 'trigger_tags': ('care_support', 'quality_companionship')},
            {'scene_id': 'chapter_6_quiet_dependence', 'title': '安心靠近', 'progress': 89, 'trigger_tags': ('care_support', 'promise_kept')},
        ),
    },
    {
        'chapter': 7,
        'title': '未来约定',
        'theme': '用户和 Alyx 开始把关系落到未来可兑现的小约定上。',
        'required_affinity': 96,
        'required_trust': 94,
        'progress_range': (90, 94),
        'animation_node': 'chapter_7_future_promise',
        'animation_title': '未来约定',
        'animation_prompt': 'Alyx 和用户在温暖房间里约定下一次见面或共同完成的小事，星愿铃铛在一旁，cinematic anime, warm, SFW, no text。',
        'unlock_interaction': {
            'target_chapter': 8,
            'field': 'chapter_7_to_8_unlock',
            'event_id': 'chapter_7_future_promise',
            'title': '未来约定',
            'types': ('promise', 'shared_activity', 'key_dialogue'),
            'requirement': '完成一次具体、可兑现、由用户认真承诺并被 Alyx 接受的门槛互动，作为进入最终专属羁绊的证据。',
        },
        'nodes': (
            {'scene_id': 'star_bell_memory_01', 'title': '星愿铃铛纪念', 'progress': 92, 'trigger_tags': ('quality_companionship',)},
            {'scene_id': 'chapter_7_future_promise', 'title': '未来约定', 'progress': 94, 'trigger_tags': ('promise_kept', 'care_support')},
        ),
    },
    {
        'chapter': 8,
        'title': '特别的人',
        'theme': 'Alyx 承认用户是特别的人，专属羁绊进入最终路线。',
        'required_affinity': 100,
        'required_trust': 98,
        'progress_range': (95, 100),
        'animation_node': 'chapter_8_special_person',
        'animation_title': '特别的人',
        'animation_prompt': 'Alyx 认真看向用户，表情害羞但坚定，背景是一路以来的共同回忆物件，cinematic anime, intimate but SFW, no text。',
        'nodes': (
            {'scene_id': 'exclusive_bond_01', 'title': '专属羁绊', 'progress': 96, 'trigger_tags': ('promise_kept', 'trust_build')},
            {'scene_id': 'future_promise_01', 'title': '兑现约定', 'progress': 98, 'trigger_tags': ('promise_kept', 'care_support')},
            {'scene_id': 'chapter_8_special_person', 'title': '特别的人', 'progress': 100, 'trigger_tags': ('trust_build', 'care_support')},
        ),
    },
)


_SCENE_TITLE_BY_ID = {
    str(node['scene_id']): str(node['title'])
    for chapter in CHAPTER_STORYLINE
    for node in chapter.get('nodes', ())
}


def _normalize_event_key(value: str) -> str:
    return re.sub(r'[^a-z0-9_]+', '_', str(value or '').strip().lower()).strip('_')[:48]


def _event_updates_for_affinity_delta(delta: int, reason_tag: str, reason: str) -> dict[str, Any]:
    tag = _normalize_event_key(reason_tag)
    reason_text = str(reason or '')
    updates: dict[str, Any] = {}
    if delta > 0:
        updates['first_positive'] = True
    if delta < 0:
        updates['first_hurt'] = True
    if any(token in tag or token in reason_text for token in ['feed', 'feeding', '投喂', '小鱼干', '猫条', '猫罐头', '冻干', '金枪鱼', '猫饭']):
        updates['accepted_feeding'] = True
    if '星愿铃铛' in reason_text or 'star_bell' in tag:
        updates['star_bell_seen'] = True
    if any(token in tag or token in reason_text for token in ['apology', '道歉', '修复', '和好']):
        updates['repaired_after_conflict'] = True
    if any(token in tag or token in reason_text for token in ['wotb', 'battle', '战绩', '三环', '军团', '战友']):
        updates['battle_bond'] = True
    if any(token in tag or token in reason_text for token in ['comfort', '安慰', '陪伴', '支持']):
        updates['comforted_alyx'] = True
    if tag:
        updates[f'tag:{tag}'] = True
    return updates


def _ensure_relationship_events(aff: dict[str, Any]) -> dict[str, Any]:
    events = aff.get('relationship_events') if isinstance(aff.get('relationship_events'), dict) else {}
    aff['relationship_events'] = events
    return events


def _affinity_key_memory_texts(aff: dict[str, Any], *, limit: int = 3) -> list[str]:
    raw_items = aff.get('key_memories') if isinstance(aff.get('key_memories'), list) else []
    candidates: dict[str, tuple[str, float, str, int]] = {}
    for idx, raw in enumerate(raw_items):
        text = ''
        confidence = 0.5
        updated_at = ''
        if isinstance(raw, dict):
            text = _sanitize_affinity_key_memory(raw.get('text'))
            try:
                confidence = max(0.0, min(1.0, float(raw.get('confidence', 0.5) or 0.5)))
            except (TypeError, ValueError):
                confidence = 0.5
            updated_at = str(raw.get('updated_at') or raw.get('created_at') or '')
        else:
            text = _sanitize_affinity_key_memory(raw)
        norm = _impression_norm(text)
        if not text or not norm:
            continue
        previous = candidates.get(norm)
        current = (text, confidence, updated_at, idx)
        if previous is None or (confidence, updated_at, idx) > (previous[1], previous[2], previous[3]):
            candidates[norm] = current
    ranked = sorted(candidates.values(), key=lambda item: (item[1], item[2], item[3]), reverse=True)
    return [text for text, _, _, _ in ranked[:max(1, int(limit or 3))]]


def _requested_affinity_key_memories(key_memory: Any = '', key_memories: Any = None) -> list[str]:
    raw_values: list[Any] = []
    if key_memory:
        raw_values.append(key_memory)
    if isinstance(key_memories, list):
        raw_values.extend(key_memories)
    elif key_memories:
        raw_values.append(key_memories)
    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_values:
        text = _sanitize_affinity_key_memory(raw)
        norm = _impression_norm(text)
        if not text or not norm or norm in seen:
            continue
        seen.add(norm)
        out.append(text)
        if len(out) >= 4:
            break
    return out


def _append_affinity_key_memories(
    aff: dict[str, Any],
    texts: list[str],
    *,
    now: str,
    group_id: str = '',
    message_id: str = '',
    event_type: str = '',
    scene_id: str = '',
    reason_tag: str = '',
    confidence: float = 0.5,
) -> bool:
    if not texts:
        if not isinstance(aff.get('key_memories'), list):
            aff['key_memories'] = []
        return False
    existing = aff.get('key_memories') if isinstance(aff.get('key_memories'), list) else []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in existing:
        if isinstance(raw, dict):
            text = _sanitize_affinity_key_memory(raw.get('text'))
            item = dict(raw)
        else:
            text = _sanitize_affinity_key_memory(raw)
            item = {'text': text}
        norm = _impression_norm(text)
        if not text or not norm or norm in seen:
            continue
        seen.add(norm)
        item['text'] = text
        out.append(item)
    changed = False
    for text in texts:
        norm = _impression_norm(text)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        out.append({
            'text': text,
            'created_at': now,
            'updated_at': now,
            'group_id': str(group_id or ''),
            'message_id': str(message_id or ''),
            'event_type': str(event_type or ''),
            'scene_id': str(scene_id or ''),
            'reason_tag': str(reason_tag or ''),
            'confidence': float(confidence),
        })
        changed = True
    aff['key_memories'] = out[-AFFINITY_KEY_MEMORY_LIMIT:]
    return changed


def _chapter_storyline_for_progress(progress: int) -> dict[str, Any]:
    cp = max(0, min(100, int(progress or 0)))
    for chapter in CHAPTER_STORYLINE:
        low, high = chapter.get('progress_range', (0, 100))
        if int(low) <= cp <= int(high):
            return chapter
    return CHAPTER_STORYLINE[-1]


def _chapter_number_for_progress(progress: int) -> int:
    chapter = _chapter_storyline_for_progress(progress)
    return int(chapter.get('chapter', 1) or 1)


def _story_node_by_id(scene_id: str) -> tuple[dict[str, Any], dict[str, Any]] | tuple[None, None]:
    sid = str(scene_id or '').strip()
    if not sid:
        return None, None
    for chapter in CHAPTER_STORYLINE:
        for node in list(chapter.get('nodes', ()) or []):
            if str(node.get('scene_id') or '') == sid:
                return chapter, node
    return None, None


def _chapter_nodes(chapter: dict[str, Any]) -> list[dict[str, Any]]:
    return sorted(list(chapter.get('nodes', ()) or []), key=lambda n: int(n.get('progress', 0) or 0))


def _chapter_storyline_by_number(chapter_no: Any) -> dict[str, Any] | None:
    try:
        wanted = int(chapter_no)
    except Exception:
        return None
    for chapter in CHAPTER_STORYLINE:
        if int(chapter.get('chapter', 0) or 0) == wanted:
            return chapter
    return None


def _next_chapter_storyline(chapter: dict[str, Any]) -> dict[str, Any] | None:
    current = int((chapter or {}).get('chapter', 1) or 1)
    return _chapter_storyline_by_number(current + 1)


def _chapter_boundary_ready(progress: int, chapter: dict[str, Any]) -> bool:
    _low, high = (chapter or {}).get('progress_range', (0, 100))
    return int(progress or 0) >= max(0, int(high or 100) - 1)


def _coerce_chapter_progress_delta(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return max(0, min(MAX_CHAPTER_PROGRESS_DELTA, int(value)))
    except Exception:
        return 0


def _contract_positive_affinity_delta(
    delta: int,
    *,
    confidence: float,
    scene_id: str = '',
    chapter_progress_delta: int | None = None,
    key_memories: list[str] | None = None,
) -> int:
    d = max(0, min(3, int(delta or 0)))
    if d <= 0:
        return 0
    allowed = 0
    if confidence >= AFFINITY_POSITIVE_DELTA_MIN_CONFIDENCE[1]:
        allowed = 1
    has_durable_evidence = bool(str(scene_id or '').strip()) or bool(key_memories)
    if has_durable_evidence and confidence >= AFFINITY_POSITIVE_DELTA_MIN_CONFIDENCE[2]:
        allowed = 2
    has_key_node_evidence = (
        bool(str(scene_id or '').strip())
        and chapter_progress_delta is not None
        and int(chapter_progress_delta or 0) >= MAX_CHAPTER_PROGRESS_DELTA
    )
    if has_key_node_evidence and confidence >= AFFINITY_POSITIVE_DELTA_MIN_CONFIDENCE[3]:
        allowed = 3
    return min(d, allowed)


def _current_chapter_storyline_for_delta(aff: dict[str, Any], old_cp: int) -> dict[str, Any]:
    chapter = _chapter_storyline_by_number(aff.get('chapter'))
    if chapter:
        _low, high = chapter.get('progress_range', (0, 100))
        if int(old_cp or 0) >= int(high or 100) and int(high or 100) < 100:
            return _chapter_storyline_for_progress(int(old_cp or 0) + 1)
        return chapter
    return _chapter_storyline_for_progress(old_cp)


def _story_chapter_available(aff: dict[str, Any], chapter: dict[str, Any]) -> bool:
    score = int(aff.get('affinity_score', aff.get('score', 50)) or 50)
    trust = int(aff.get('trust_score', 50) or 50)
    return (
        score >= int(chapter.get('required_affinity', 50) or 50)
        and trust >= int(chapter.get('required_trust', 50) or 50)
    )


def _reached_story_nodes_for_delta(aff: dict[str, Any], chapter: dict[str, Any], old_cp: int, new_cp: int) -> list[dict[str, Any]]:
    return [
        n for n in _chapter_nodes(chapter)
        if old_cp < int(n.get('progress', 0) or 0) <= new_cp
        and _story_node_available(aff, n)
    ]


def _reached_story_node_for_delta(aff: dict[str, Any], chapter: dict[str, Any], old_cp: int, new_cp: int) -> dict[str, Any] | None:
    reached = _reached_story_nodes_for_delta(aff, chapter, old_cp, new_cp)
    return reached[-1] if reached else None


_TAG_HINTS = {
    'gift_feed': '认真投喂一次猫猫士多店里的零食，重点是自然互动，不是刷数量。',
    'quality_companionship': '用玩具陪 Alyx 玩一会儿，或者给她一个舒服的陪伴场景。',
    'trust_build': '做一次可靠、真诚、不催促的互动，让 Alyx 觉得你说到做到。',
    'care_support': '在合适的时候安慰或陪伴 Alyx，别急着推进关系。',
    'promise_kept': '完成一个之前答应过的小约定。',
}

_NODE_HINTS = {
    'first_normal_interaction': '正常聊一次，不催、不试探边界，让 Alyx 先确认你是稳定友好的存在。',
    'cat_feed_dried_fish': '用猫猫士多店的小鱼干认真投喂一次，别刷数量，重点是让互动自然发生。',
    'first_familiar_scent': '延续一次轻松稳定的日常互动，让 Alyx 逐渐熟悉你的出现。',
    'first_willing_closer': '给 Alyx 一个舒服的陪伴场景，让她可以自己决定要不要靠近一点。',
    'first_remembered_habit': '保持一个温和的小习惯，让 Alyx 有机会记住你的固定相处方式。',
    'chapter_1_first_observe': '完成一次自然、无压力的陪伴，让 Alyx 第一次真正把你记进回忆里。',
    'noticed_regular_presence': '稳定出现并正常互动，让 Alyx 注意到你不是一时兴起。',
    'familiar_scent_01': '用零食或轻松陪伴加深熟悉感，让 Alyx 把你的出现和安心感连起来。',
    'cat_toy_teaser_wand': '拿已购买的玩具陪 Alyx 玩一会儿，让互动轻松一点。',
    'relaxed_reply_01': '接住 Alyx 的普通回应，不急着索取亲密，让对话自然放松。',
    'beside_position_01': '留出身边的位置并安静陪着，让 Alyx 感到不被催促。',
    'chapter_2_familiar_presence': '延续熟悉又稳定的陪伴，让 Alyx 习惯你在身边。',
    'trust_bridge_01': '认真回应一次 Alyx 的情绪或请求，用行动证明你可靠。',
    'quiet_accompany_01': '安静陪一会儿，不催进度也不转移话题，让 Alyx 感到被照顾。',
    'conflict_repair_01': '如果之前伤过关系，先真诚道歉并修复边界，不急着要回应。',
    'serious_listening_01': '认真听 Alyx 说完，并给出稳定回应，让她知道你真的在意。',
    'guard_lowering_01': '做一次可靠、真诚、不催促的互动，让 Alyx 愿意稍微放下戒备。',
    'chapter_3_trust_bridge': '在安静场景里持续陪伴和回应，让信任从一次互动变成稳定羁绊。',
    'soft_preference_01': '用一个小约定或稳定陪伴，让 Alyx 下意识更偏向你。',
    'special_bias_01': '珍惜 Alyx 只给你的反应，温和回应而不是拿来炫耀。',
    'reserved_spot_01': '继续给她安全的位置感，让陪伴变成默认存在。',
    'cat_toy_cardboard_castle': '用纸箱城堡相关玩具陪她玩，接受她嘴硬但开心的反应。',
    'visible_reliance_01': '兑现之前的小承诺，让 Alyx 可以放心依赖一次。',
    'chapter_4_special_bias': '把长期陪伴落到一次具体行动里，让偏心变成可确认的回忆。',
    'exclusive_signal_01': '回应她给出的专属信号，不打断也不敷衍。',
    'exclusive_bond_01': '用稳定且专属的陪伴确认这段关系，不把亲近当成理所当然。',
    'quiet_dependence_01': '在她安静依赖时陪着，不催她解释，也不突然抽离。',
    'star_bell_memory_01': '围绕星愿铃铛或共同物件留下一次温柔纪念。',
    'future_promise_01': '认真许下一个能做到的小约定，并在之后兑现。',
    'chapter_5_exclusive_bond': '把一路走来的回忆串起来，给 Alyx 一个明确、稳定的特别回应。',
}


def _story_node_available(aff: dict[str, Any], node: dict[str, Any]) -> bool:
    scene_id = str((node or {}).get('scene_id') or '').strip()
    events = aff.get('relationship_events') if isinstance(aff.get('relationship_events'), dict) else {}
    if scene_id == 'conflict_repair_01':
        return bool(events.get('first_hurt')) and not bool(events.get('repaired_after_conflict'))
    return True


def _node_hint(node: dict[str, Any] | None, chapter: dict[str, Any], aff: dict[str, Any] | None = None) -> str:
    n = node if isinstance(node, dict) else {}
    title = str(n.get('title') or chapter.get('animation_title') or chapter.get('title') or '下一段回忆')
    tags = [str(x) for x in (n.get('trigger_tags') or ()) if str(x).strip()]
    events = aff.get('relationship_events') if isinstance(aff, dict) and isinstance(aff.get('relationship_events'), dict) else {}
    if bool(events.get('accepted_feeding')) or bool(events.get('tag:gift_feed')):
        tags = [tag for tag in tags if tag != 'gift_feed'] or tags
    if bool(events.get('tag:quality_companionship')):
        tags = [tag for tag in tags if tag != 'quality_companionship'] or tags
    scene_id = str(n.get('scene_id') or '').strip()
    scene_hint = _NODE_HINTS.get(scene_id, '')
    if scene_hint:
        return f"下一段可能和「{title}」有关：{scene_hint}"
    if tags:
        hint = _TAG_HINTS.get(tags[0], '')
        if hint:
            return f"下一段可能和「{title}」有关：{hint}"
    ch = int(chapter.get('chapter', 1) or 1)
    if ch <= 2:
        return f"下一段可能和「{title}」有关：试试自然投喂、陪玩，或者认真聊一次。"
    if ch == 3:
        return f"下一段可能和「{title}」有关：多一些安慰、陪伴或信任建立，比刷道具更重要。"
    if ch == 4:
        return f"下一段可能和「{title}」有关：留意“只给你的反应”和长期陪伴。"
    return f"下一段可能和「{title}」有关：把已经共同经历过的回忆串起来，别急着刷进度。"


def _chapter_item_evidence_hint(chapter_no: int) -> str:
    feed_items: list[str] = []
    toy_items: list[str] = []
    for product in cat_feeding.CAT_FEEDING_PRODUCTS:
        event = cat_feeding.v3_affinity_event(product)
        try:
            item_chapter = int(event.get('chapter') or 0)
        except Exception:
            item_chapter = 0
        if item_chapter != int(chapter_no or 0):
            continue
        name = str(product.get('name') or '').strip()
        if not name:
            continue
        if str(product.get('section') or '') == '猫猫玩具':
            toy_items.append(name)
        else:
            feed_items.append(name)
    parts: list[str] = []
    if feed_items:
        parts.append('投喂：' + '/'.join(feed_items))
    if toy_items:
        parts.append('玩具：' + '/'.join(toy_items))
    return '；'.join(parts) if parts else '暂无可用节点道具'


def _chapter_unlock_interaction(chapter: dict[str, Any], next_chapter: dict[str, Any] | None = None) -> dict[str, Any]:
    unlock = chapter.get('unlock_interaction') if isinstance(chapter.get('unlock_interaction'), dict) else {}
    if not unlock:
        return {}
    target = int(unlock.get('target_chapter') or ((int(chapter.get('chapter', 1) or 1) + 1) if next_chapter else 0) or 0)
    return {
        'target_chapter': target,
        'field': str(unlock.get('field') or f"chapter_{int(chapter.get('chapter', 1) or 1)}_to_{target}_unlock"),
        'event_id': str(unlock.get('event_id') or chapter.get('animation_node') or ''),
        'title': str(unlock.get('title') or chapter.get('animation_title') or ''),
        'types': [str(x) for x in (unlock.get('types') or ()) if str(x).strip()],
        'requirement': str(unlock.get('requirement') or '').strip(),
    }


def _normalize_chapter_unlock_signal(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    out = {
        'requested': bool(value.get('requested', value.get('unlock', value.get('chapter_unlocked', False)))),
        'field': str(value.get('field') or value.get('unlock_field') or '').strip()[:80],
        'target_chapter': 0,
        'event_id': str(value.get('event_id') or value.get('scene_id') or '').strip()[:80],
        'interaction_type': str(value.get('interaction_type') or value.get('type') or '').strip()[:40],
        'evidence': str(value.get('evidence') or value.get('reason') or '').strip()[:240],
        'image_prompt': str(value.get('image_prompt') or value.get('prompt') or '').strip()[:500],
        'confidence': 0.0,
    }
    try:
        out['target_chapter'] = int(value.get('target_chapter') or value.get('chapter') or 0)
    except Exception:
        out['target_chapter'] = 0
    try:
        out['confidence'] = max(0.0, min(1.0, float(value.get('confidence', 0.0) or 0.0)))
    except Exception:
        out['confidence'] = 0.0
    return out


def _chapter_unlock_decision(signal: Any, *, current_chapter: dict[str, Any], next_chapter: dict[str, Any]) -> dict[str, Any]:
    expected = _chapter_unlock_interaction(current_chapter, next_chapter)
    normalized = _normalize_chapter_unlock_signal(signal)
    if not expected:
        return {'allowed': False, 'reason': 'no_chapter_unlock_event', 'expected': expected, 'signal': normalized}
    expected_target = int(expected.get('target_chapter') or next_chapter.get('chapter', 0) or 0)
    if not bool(normalized.get('requested')):
        return {'allowed': False, 'reason': 'missing_chapter_unlock_field', 'expected': expected, 'signal': normalized}
    if int(normalized.get('target_chapter') or 0) != expected_target:
        return {'allowed': False, 'reason': 'chapter_unlock_target_mismatch', 'expected': expected, 'signal': normalized}
    expected_field = str(expected.get('field') or '').strip()
    if expected_field and str(normalized.get('field') or '').strip() != expected_field:
        return {'allowed': False, 'reason': 'chapter_unlock_field_mismatch', 'expected': expected, 'signal': normalized}
    expected_event = str(expected.get('event_id') or '').strip()
    if expected_event and str(normalized.get('event_id') or '').strip() != expected_event:
        return {'allowed': False, 'reason': 'chapter_unlock_event_mismatch', 'expected': expected, 'signal': normalized}
    allowed_types = set(str(x) for x in expected.get('types') or [])
    interaction_type = str(normalized.get('interaction_type') or '').strip()
    if allowed_types and interaction_type not in allowed_types:
        return {'allowed': False, 'reason': 'chapter_unlock_interaction_type_mismatch', 'expected': expected, 'signal': normalized}
    if float(normalized.get('confidence') or 0.0) < 0.86:
        return {'allowed': False, 'reason': 'chapter_unlock_low_confidence', 'expected': expected, 'signal': normalized}
    if not str(normalized.get('evidence') or '').strip():
        return {'allowed': False, 'reason': 'chapter_unlock_missing_evidence', 'expected': expected, 'signal': normalized}
    return {'allowed': True, 'reason': 'chapter_unlock_field_accepted', 'expected': expected, 'signal': normalized}


def _storyline_hints(aff: dict[str, Any], chapter: dict[str, Any], next_nodes: list[dict[str, Any]], animation_unlocked: bool, target_chapter: dict[str, Any] | None = None, *, progress: int | None = None) -> dict[str, str]:
    score = int(aff.get('affinity_score', aff.get('score', 50)) or 50)
    trust = int(aff.get('trust_score', 50) or 50)
    hint_chapter = target_chapter if isinstance(target_chapter, dict) else chapter
    chapter_no = int(chapter.get('chapter', 1) or 1)
    hint_chapter_no = int(hint_chapter.get('chapter', chapter_no) or chapter_no)
    required_affinity = int(hint_chapter.get('required_affinity', 50) or 50)
    required_trust = int(hint_chapter.get('required_trust', 50) or 50)
    missing: list[str] = []
    if score < required_affinity:
        missing.append(f"好感还差 {required_affinity - score}")
    if trust < required_trust:
        missing.append(f"信任还差 {required_trust - trust}")
    at_chapter_lock = (
        hint_chapter_no > chapter_no
        and _chapter_boundary_ready(int(progress if progress is not None else aff.get('chapter_progress', 0) or 0), chapter)
    )
    if at_chapter_lock:
        item_hint = _chapter_item_evidence_hint(hint_chapter_no)
        unlock_event = _chapter_unlock_interaction(chapter, hint_chapter)
        unlock_field = str(unlock_event.get('field') or '')
        unlock_title = str(unlock_event.get('title') or '')
        unlock_requirement = str(unlock_event.get('requirement') or '')
        unlock_required_affinity = max(0, required_affinity - 1)
        unlock_required_trust = max(0, required_trust - 1)
        lock_missing: list[str] = []
        if score < unlock_required_affinity:
            lock_missing.append(f"好感还差 {unlock_required_affinity - score}")
        if trust < unlock_required_trust:
            lock_missing.append(f"信任还差 {unlock_required_trust - trust}")
        missing_text = f"；当前还需{'，'.join(lock_missing)}" if lock_missing else ''
        lock_hint = (
            f"章节硬锁：第 {hint_chapter_no} 章《{hint_chapter.get('title', '')}》"
            f"解锁所需为当前章上限：好感 {unlock_required_affinity} / 信任 {unlock_required_trust}，章节进度到当前章末，并完成门槛互动「{unlock_title}」{missing_text}。"
            f"门槛互动可参考：{unlock_requirement} 解锁字段: {unlock_field}。"
        )
        return {
            'next_hint': lock_hint,
            'internal_next_hint': f"{lock_hint} 内部规则：如果当前互动满足门槛，QQMA 输出 affinity.chapter_unlock={{requested:true,target_chapter:{hint_chapter_no},field:'{unlock_field}',event_id:'{unlock_event.get('event_id', '')}',interaction_type:'specific_item|key_dialogue|promise|shared_activity',evidence:'...',image_prompt:'...',confidence:0.86-1.0}}；不要把 item_changes 当作自动开锁。",
            'memory_hint': f"章节锁提示：下一章需要门槛互动「{unlock_title}」并输出解锁字段 {unlock_field}；可选道具只是证据之一：{item_hint}。",
            'weekly_goal': f"完成门槛互动「{unlock_title}」并输出 {unlock_field}",
            'natural_hint': f"如果用户在探索关系进度，只提示下一章硬锁的解锁所需是当前章好感/信任/进度上限，并完成「{unlock_title}」这类门槛互动；可以是特定道具、关键对话、承诺或共同活动，不要说固定道具才能解锁。",
        }
    next_node = next_nodes[0] if next_nodes else {}
    base_hint = _node_hint(next_node, hint_chapter, aff)
    hint_sentence = str(base_hint or '').rstrip('。；; ')
    public_hint = f"候选推进方向：{hint_sentence}"
    if missing:
        next_hint = f"{public_hint}（{ '，'.join(missing) }）"
    else:
        next_hint = public_hint
    internal_next_hint = f"{next_hint} 内部规则：是否推进由 QQMA 按当前互动语义自主评估，候选方向不是固定下一步。"
    locked_title = str((next_node or {}).get('title') or hint_chapter.get('animation_title') or '下一段回忆')
    memory_hint = f"未解锁回忆线索：第 {hint_chapter.get('chapter', 1)} 章还有一段和「{locked_title}」有关的回忆。"
    weekly_goal = _TAG_HINTS.get(str(((next_node or {}).get('trigger_tags') or [''])[0]), '') if next_node else ''
    if not weekly_goal:
        weekly_goal = base_hint.split('：', 1)[-1]
    natural_hint = f"如果用户在探索关系进度，可偶尔自然暗示候选方向：{base_hint} 不要每次回复都提示，也不要直接剧透完整触发条件。"
    return {
        'next_hint': next_hint,
        'internal_next_hint': internal_next_hint,
        'memory_hint': memory_hint,
        'weekly_goal': weekly_goal,
        'natural_hint': natural_hint,
    }


def _storyline_context(aff: dict[str, Any]) -> dict[str, Any]:
    score = int(aff.get('affinity_score', aff.get('score', 50)) or 50)
    trust = int(aff.get('trust_score', 50) or 50)
    progress = int(aff.get('chapter_progress', 0) or 0)
    chapter = _chapter_storyline_for_progress(progress)
    nodes = list(chapter.get('nodes', ()) or [])
    unlocked_ids = {str(x.get('scene_id') or '') for x in list(aff.get('memory_album', []) or []) if isinstance(x, dict)}
    next_nodes = [
        n for n in nodes
        if int(n.get('progress', 0) or 0) > progress
        and str(n.get('scene_id') or '') not in unlocked_ids
        and _story_node_available(aff, n)
    ][:3]
    target_chapter = chapter
    if not next_nodes:
        for candidate in CHAPTER_STORYLINE:
            low, high = candidate.get('progress_range', (0, 100))
            if int(high) <= progress:
                continue
            candidate_nodes = [
                n for n in list(candidate.get('nodes', ()) or [])
                if int(n.get('progress', 0) or 0) > progress
                and str(n.get('scene_id') or '') not in unlocked_ids
                and _story_node_available(aff, n)
            ]
            if candidate_nodes:
                next_nodes = candidate_nodes[:3]
                target_chapter = candidate
                break
    if not next_nodes:
        next_nodes = [n for n in nodes if str(n.get('scene_id') or '') not in unlocked_ids and int(n.get('progress', 0) or 0) > progress and _story_node_available(aff, n)][-2:]
    chapter_lock_active = (
        int(target_chapter.get('chapter', chapter.get('chapter', 1)) or 1) > int(chapter.get('chapter', 1) or 1)
        and _chapter_boundary_ready(progress, chapter)
    )
    visible_next_nodes = [] if chapter_lock_active else next_nodes
    animation_node = str(chapter.get('animation_node') or '')
    animation_unlocked = False
    next_node_payload = [
        {
            'scene_id': str(n.get('scene_id') or ''),
            'title': str(n.get('title') or ''),
            'progress': int(n.get('progress', 0) or 0),
            'trigger_tags': [str(x) for x in n.get('trigger_tags', ())],
        }
        for n in visible_next_nodes
    ]
    hints = _storyline_hints(aff, chapter, visible_next_nodes, animation_unlocked, target_chapter, progress=progress)
    return {
        'chapter': int(chapter.get('chapter', 1) or 1),
        'chapter_progress': progress,
        'target_chapter': int(target_chapter.get('chapter', chapter.get('chapter', 1)) or 1),
        'title': str(chapter.get('title') or ''),
        'theme': str(chapter.get('theme') or ''),
        'required_affinity': int(chapter.get('required_affinity', 50) or 50),
        'required_trust': int(chapter.get('required_trust', 50) or 50),
        'target_required_affinity': int(target_chapter.get('required_affinity', chapter.get('required_affinity', 50)) or 50),
        'target_required_trust': int(target_chapter.get('required_trust', chapter.get('required_trust', 50)) or 50),
        'chapter_boundary_progress': int(chapter.get('progress_range', (0, 100))[1] or 0),
        'eligible': bool(score >= int(chapter.get('required_affinity', 50) or 50) and trust >= int(chapter.get('required_trust', 50) or 50)),
        'animation_node': animation_node,
        'animation_title': str(chapter.get('animation_title') or ''),
        'animation_prompt': str(chapter.get('animation_prompt') or ''),
        'animation_unlocked': animation_unlocked,
        'chapter_lock_active': chapter_lock_active,
        'chapter_unlock_interaction': _chapter_unlock_interaction(chapter, target_chapter if chapter_lock_active else _next_chapter_storyline(chapter)),
        'next_nodes': next_node_payload,
        'hints': hints,
        'next_hint': hints['next_hint'],
        'internal_next_hint': hints.get('internal_next_hint', hints['next_hint']),
        'memory_hint': hints['memory_hint'],
        'weekly_goal': hints['weekly_goal'],
        'natural_hint': hints['natural_hint'],
    }


def _relationship_state(aff: dict[str, Any]) -> dict[str, Any]:
    level = str(aff.get('level', 'neutral') or 'neutral')
    display = _LEVEL_DISPLAY.get(level, _LEVEL_DISPLAY['neutral'])
    history = [x for x in list(aff.get('history', []) or []) if isinstance(x, dict)]
    recent = history[-1] if history else {}
    key_memories = _affinity_key_memory_texts(aff)
    recent_delta = int(recent.get('delta', 0) or 0) if recent else 0
    if recent_delta > 0:
        recent_change = f"最近更亲近了一点：{str(aff.get('last_reason') or recent.get('reason_tag') or '一次正向互动')[:60]}"
    elif recent_delta < 0:
        recent_change = f"最近有点受伤：{str(aff.get('last_reason') or recent.get('reason_tag') or '一次负向互动')[:60]}"
    else:
        recent_change = '最近关系没有明显波动'
    return {
        'stage': display['stage'],
        'mood': display['mood'],
        'route': display['route'],
        'tags': [],
        'events': key_memories,
        'key_memories': key_memories,
        'recent_change': recent_change,
    }

def _ensure_affinity(profile: dict[str, Any]) -> dict[str, Any]:
    now = _now_iso()
    aff = profile.get('affinity') if isinstance(profile.get('affinity'), dict) else {}
    uid = str(profile.get('user_id', '') or '')
    cap = _affinity_score_cap(uid)
    score = int(aff.get('affinity_score', aff.get('score', 50)) or 50)
    trust_score = int(aff.get('trust_score', 50) or 50)
    if _is_pinned_soulmate_user(uid):
        score = 101
    score = max(0, min(cap, score))
    trust_score = max(0, min(100, trust_score))
    aff['score'] = score
    aff['affinity_score'] = score
    aff['trust_score'] = trust_score
    aff['level'] = _affinity_level(score)
    aff['stage'] = _story_stage_from_scores(score, trust_score, soulmate=_is_pinned_soulmate_user(uid))
    aff.setdefault('story_points', 0)
    aff.setdefault('chapter', 1)
    aff.setdefault('chapter_progress', 0)
    aff.setdefault('route_flags', [])
    aff.setdefault('memory_album', [])
    aff.setdefault('daily_quests', [])
    aff.setdefault('weekly_quests', [])
    aff.setdefault('branch_history', [])
    aff.setdefault('last_event_type', 'casual')
    aff.setdefault('updated_at', now)
    aff.setdefault('last_delta', 0)
    aff.setdefault('last_trust_delta', 0)
    aff.setdefault('last_reason', '')
    aff.setdefault('daily_delta_total', 0)
    aff.setdefault('daily_positive_count', 0)
    aff.setdefault('daily_negative_count', 0)
    aff.setdefault('daily_trust_positive_count', 0)
    aff.setdefault('daily_trust_negative_count', 0)
    aff.setdefault('daily_date', now[:10])
    aff.setdefault('recent_message_ids', [])
    aff.setdefault('history', [])
    if not isinstance(aff.get('history'), list):
        aff['history'] = []
    if not isinstance(aff.get('recent_message_ids'), list):
        aff['recent_message_ids'] = []
    for key in ('route_flags', 'memory_album', 'key_memories', 'daily_quests', 'weekly_quests', 'branch_history'):
        if not isinstance(aff.get(key), list):
            aff[key] = []
    _ensure_relationship_events(aff)
    profile['affinity'] = aff
    return aff


def get_affinity_context(profile: dict[str, Any]) -> dict[str, Any]:
    aff = _ensure_affinity(profile)
    user_id = str(profile.get('user_id') or '').strip() if isinstance(profile, dict) else ''
    hide_numeric_score = _is_pinned_soulmate_user(user_id)
    level = str(aff.get('level', 'neutral') or 'neutral')
    relationship = _relationship_state(aff)
    profile_tags = _profile_item_status_tags(profile)
    tone_by_level = {
        'hostile': '冷静克制，保持边界',
        'distant': '专业简洁，不推进亲密互动',
        'neutral': '自然稳妥，低强度友好',
        'friendly': '轻松友好，可适度亲近',
        'close': '熟悉亲近，任务优先',
        'best_friend': '明显陪伴感，可俏皮撒娇',
        'soulmate': '最高亲近度，专属陪伴感',
    }
    tone_rule = tone_by_level.get(level, tone_by_level['neutral'])
    tags = '、'.join(profile_tags) or '暂无印象标签'
    events = '、'.join(relationship.get('events') or []) or '暂无关键事件'
    score = int(aff.get('score', 50) or 50)
    trust_score = int(aff.get('trust_score', 50) or 50)
    daily_delta = int(aff.get('daily_delta_total', 0) or 0)
    chapter = int(aff.get('chapter', 1) or 1)
    chapter_progress = int(aff.get('chapter_progress', 0) or 0)
    storyline = _storyline_context(aff)
    visible_status = f"(好感度: {'不可见' if hide_numeric_score else score} | {relationship['stage']})"
    status = {
        'level': level,
        'level_label': relationship['stage'],
        'score': score,
        'score_visible': not hide_numeric_score,
        'score_display': '不可见' if hide_numeric_score else str(score),
        'tone_rule': tone_rule,
        'daily_delta': daily_delta,
        'daily_delta_text': _format_signed_delta(daily_delta),
        'trust_score': trust_score,
        'stage': relationship['stage'],
        'mood': relationship['mood'],
        'route': relationship['route'],
        'tags': profile_tags,
        'events': relationship['events'],
        'key_memories': relationship['key_memories'],
        'recent_change': relationship['recent_change'],
        'chapter': chapter,
        'chapter_progress': chapter_progress,
        'visible_status': visible_status,
        'storyline': storyline,
    }
    return {
        'score': score,
        'level': level,
        'stage': relationship['stage'],
        'mood': relationship['mood'],
        'route': relationship['route'],
        'tags': profile_tags,
        'events': relationship['events'],
        'key_memories': relationship['key_memories'],
        'recent_change': relationship['recent_change'],
        'status': status,
        'storyline': storyline,
        'summary': f"关系={relationship['stage']}；心情={relationship['mood']}；路线={relationship['route']}；语气={tone_rule}；标签={tags}；事件={events}；最近={relationship['recent_change']}。不要在普通聊天里主动展示内部好感度数值；好感度尾部显示由系统追加，回复正文不要自写。",
        'tone_rule': tone_rule,
    }


_RARITY_DISPLAY = {
    'common': '普通',
    'rare': '稀有',
    'epic': '史诗',
    'legendary': '传说',
}

_CAT_SCENE_DISPLAY = {
    'dried_fish': '投喂小鱼干',
    'cat_stick': '投喂猫条',
    'cat_can': '投喂猫罐头',
    'freeze_dried': '投喂冻干',
    'tuna_can': '投喂金枪鱼罐头',
    'catnip_cookie': '投喂猫薄荷饼干',
    'salmon_cube': '投喂三文鱼小方',
    'cream_pudding': '投喂奶油布丁',
    'premium_cat_meal': '投喂豪华猫饭',
    'seafood_platter': '投喂深海拼盘',
    'milk_tea_hk': '投喂港式奶茶',
    'lemon_tea_hk': '投喂冻柠茶',
    'yin_yang': '投喂鸳鸯茶',
    'red_bean_ice': '投喂红豆冰',
    'vanilla_cone': '投喂香草雪糕',
    'chocolate_sundae': '投喂巧克力新地',
    'strawberry_icecream': '投喂草莓雪糕',
    'teaser_wand': '一起玩逗猫棒',
    'yarn_ball': '一起玩毛线球',
    'laser_pointer': '追逐小红点',
    'bell_mouse': '一起玩铃铛小鼠',
    'feather_bell': '一起玩羽毛铃铛',
    'cardboard_castle': '占领纸箱城堡',
    'star_bell': '星愿铃铛事件',
}

_SCENE_TOKEN_DISPLAY = {
    'cat': '猫猫',
    'feed': '投喂',
    'toy': '玩具',
    'stand': '陪伴',
    'with': '和',
    'master': '主人',
    'joke': '玩笑',
    'milk': '奶茶',
    'tea': '茶',
    'hk': '港式',
    'lemon': '柠檬',
    'yin': '鸳鸯',
    'yang': '鸳鸯',
    'red': '红豆',
    'bean': '红豆',
    'ice': '冰',
    'vanilla': '香草',
    'cone': '雪糕筒',
    'chocolate': '巧克力',
    'sundae': '新地',
    'strawberry': '草莓',
    'icecream': '雪糕',
}

_SCENE_DISPLAY = {
    **_SCENE_TITLE_BY_ID,
    'bond_night_01': '羁绊夜谈',
    'stand_with_master_joke': '陪主人开玩笑',
    'test_scene': '测试场景',
}

def _format_signed_delta(value: int) -> str:
    v = int(value or 0)
    return f"{v:+d}" if v else "+0"


def _display_chapter(chapter: Any) -> str:
    try:
        c = int(chapter)
    except Exception:
        c = 1
    return f"第 {max(1, c)} 章"


def _display_rarity(value: str) -> str:
    key = _normalize_event_key(value) or 'common'
    return _RARITY_DISPLAY.get(key, key.replace('_', ' '))


def _display_scene_id(value: str) -> str:
    raw = str(value or '').strip()
    key = _normalize_event_key(raw)
    if not key:
        return '未命名回忆'
    if key in _SCENE_DISPLAY:
        return _SCENE_DISPLAY[key]
    for prefix in ('cat_feed_', 'cat_toy_'):
        if key.startswith(prefix):
            slug = key[len(prefix):]
            if slug in _CAT_SCENE_DISPLAY:
                return _CAT_SCENE_DISPLAY[slug]
    tokens = [part for part in key.split('_') if part]
    translated = [_SCENE_TOKEN_DISPLAY.get(part, '') for part in tokens]
    translated = [part for part in translated if part]
    if translated and len(translated) == len(tokens):
        return ''.join(translated)
    if translated:
        return '互动回忆：' + ''.join(translated)
    return f"自定义回忆：{key.replace('_', ' ')}"



_STAGE_INTERACTION_HINTS = {
    1: {
        'interaction': '普通友好互动即可，先让 Alyx 熟悉你，不要连续刷道具。',
    },
    2: {
        'interaction': '适合轻松陪玩和日常陪伴，让互动自然、稳定。',
    },
    3: {
        'interaction': '需要更真诚的陪伴、安慰和认真回应，重点是建立信任，不是刷数量。',
    },
    4: {
        'interaction': '适合偏心感和专属陪伴，用长期稳定行动确认关系。',
    },
    5: {
        'interaction': '适合专属回忆、认真承诺和稳定陪伴，互动要有仪式感。',
    },
    6: {
        'interaction': '适合安静陪伴和不索取的稳定依赖，重点是让 Alyx 自己愿意靠近。',
    },
    7: {
        'interaction': '适合具体承诺、共同活动和之后能兑现的小约定。',
    },
    8: {
        'interaction': '适合回顾长期羁绊和特别回应，不再靠刷道具推进。',
    },
}


def _stage_item_hint_for_status(chapter: int) -> str:
    return _chapter_item_evidence_hint(chapter).replace('暂无可用节点道具', '无匹配剧情道具')


def _stage_advance_hint_for_status(chapter: int) -> str:
    try:
        ch = max(1, min(8, int(chapter or 1)))
    except Exception:
        ch = 1
    info = _STAGE_INTERACTION_HINTS.get(ch, _STAGE_INTERACTION_HINTS[1])
    return f"本阶段可考虑购买：{_stage_item_hint_for_status(ch)}。互动程度：{info['interaction']}"


def _next_chapter_unlock_condition_text(storyline: dict[str, Any]) -> str:
    chapter = _chapter_storyline_by_number(int(storyline.get('chapter', 1) or 1)) or {}
    next_chapter = _next_chapter_storyline(chapter)
    if not next_chapter:
        return '已到当前最终章节'
    required_affinity = max(0, int(next_chapter.get('required_affinity', 50) or 50) - 1)
    required_trust = max(0, int(next_chapter.get('required_trust', 50) or 50) - 1)
    chapter_boundary = int(chapter.get('progress_range', (0, 100))[1] or 0)
    return f"好感度：{required_affinity}；信任度：{required_trust}；章节进度：{chapter_boundary}%"


def get_affinity_status_text(user_id: str, *, include_score: bool = False, display_name: str = '') -> str:
    profile = load_user_profile(str(user_id or ''))
    aff = _ensure_affinity(profile)
    relationship = _relationship_state(aff)
    profile_impressions = _profile_item_status_impressions(profile, limit=10)
    uid = str(profile.get('user_id', '') or user_id or '')
    cap = _affinity_score_cap(uid)
    score = int(aff.get('affinity_score', aff.get('score', 50)) or 50)
    score_display = '不可见' if _is_pinned_soulmate_user(uid) else str(score)
    today_delta = int(aff.get('daily_delta_total', 0) or 0)
    trust_score = int(aff.get('trust_score', 50) or 50)
    today_trust_delta = int(aff.get('daily_trust_positive_count', 0) or 0) - int(aff.get('daily_trust_negative_count', 0) or 0)
    storyline = _storyline_context(aff)
    chapter_progress = int(aff.get('chapter_progress', 0) or 0)
    animation_status = '未解锁'

    lines = []
    name = ' '.join(str(display_name or '').strip().split())[:80]
    if name:
        lines.append(name)
    lines.extend([
        f"【关系状态】(好感度: {score_display} | {relationship['stage']}｜今日 {_format_signed_delta(today_delta)})",
        f"(信任度: {trust_score} | 今日 {_format_signed_delta(today_trust_delta)})",
        f"【当前】心情：{relationship['mood']}｜路线：{relationship['route']}",
        f"【印象】{'；'.join(profile_impressions) if profile_impressions else '暂无画像项目'}",
        f"【最近】{relationship['recent_change']}",
        f"【剧情】{_display_chapter(storyline['chapter'])}《{storyline['title']}》｜进度 {chapter_progress}%",
        f"【下一章节解锁条件】{_next_chapter_unlock_condition_text(storyline)}",
        f"【专属章节动画】{storyline['animation_title']}（{animation_status}）",
        f"【可推进方向】{_stage_advance_hint_for_status(int(storyline.get('target_chapter', storyline.get('chapter', 1)) or 1))}",
    ])
    lines.append("【可用命令】我的好感度｜回忆册｜周结算")
    if include_score:
        lines.append(f"管理查看：Affinity={score} / {cap}，Trust={int(aff.get('trust_score', 50) or 50)}")
    return '\n'.join(lines)


def get_chapter_unlock_notice_text(user_id: str, apply_ret: dict[str, Any] | None = None) -> str:
    ret = apply_ret if isinstance(apply_ret, dict) else {}
    if not bool(ret.get('chapter_unlocked')):
        return ''
    profile = load_user_profile(str(user_id or ''))
    aff = _ensure_affinity(profile)
    chapter_no = int(ret.get('chapter') or aff.get('chapter') or _chapter_number_for_progress(int(aff.get('chapter_progress', 0) or 0)) or 1)
    chapter = _chapter_storyline_by_number(chapter_no) or _chapter_storyline_for_progress(int(ret.get('chapter_progress') or aff.get('chapter_progress') or 0))
    title = str(chapter.get('title') or '').strip()
    progress = int(ret.get('chapter_progress') or aff.get('chapter_progress') or 0)
    event = ret.get('chapter_unlock_event') if isinstance(ret.get('chapter_unlock_event'), dict) else {}
    previous_title = str(event.get('title') or '').strip()
    if not previous_title:
        scene_id = str(event.get('event_id') or ret.get('scene_id') or '').strip()
        previous_title = _SCENE_TITLE_BY_ID.get(scene_id, '')
    next_chapter = _next_chapter_storyline(chapter)
    next_unlock = _chapter_unlock_interaction(chapter, next_chapter) if next_chapter else {}
    lines = [
        f"【章节解锁】第 {chapter_no} 章《{title}》已开启。",
        f"当前剧情进度：{progress}%。",
    ]
    if previous_title:
        lines.append(f"本次解锁印象画：{previous_title}。")
    if next_chapter and next_unlock:
        lines.append(
            f"下一章目标：完成门槛互动「{next_unlock.get('title') or next_chapter.get('animation_title') or next_chapter.get('title')}」"
            f"并输出 {next_unlock.get('field')}。"
        )
    return '\n'.join(lines)


def get_memory_album_text(user_id: str) -> str:
    profile = load_user_profile(str(user_id or ''))
    aff = _ensure_affinity(profile)
    album = list(aff.get('memory_album', []) or [])
    storyline = _storyline_context(aff)
    if not album:
        return '回忆册还是空的喵。先一起推进几个关键剧情节点吧～\n' + storyline['memory_hint']
    lines = ['【回忆册】']
    for item in album[-8:]:
        if not isinstance(item, dict):
            continue
        title = _display_scene_id(str(item.get('scene_id') or item.get('title') or ''))[:48]
        chapter = _display_chapter(item.get('chapter', aff.get('chapter', 1)))
        rarity = _display_rarity(str(item.get('rarity') or 'common'))
        lines.append(f"- {chapter} · {title}（{rarity}）")
    lines.append(storyline['memory_hint'])
    return '\n'.join(lines)


def get_weekly_settlement_text(user_id: str) -> str:
    profile = load_user_profile(str(user_id or ''))
    aff = _ensure_affinity(profile)
    history = [x for x in list(aff.get('history', []) or []) if isinstance(x, dict)]
    now = datetime.now().astimezone()
    week_key = now.strftime('%Y-W%W')
    start = now - timedelta(days=7)
    week_rows = []
    for row in history:
        try:
            ts = datetime.fromisoformat(str(row.get('timestamp') or '').replace('Z', '+00:00'))
        except Exception:
            continue
        if ts >= start:
            week_rows.append(row)
    d_aff = sum(int(x.get('delta', 0) or 0) for x in week_rows)
    d_trust = sum(int(x.get('trust_delta', 0) or 0) for x in week_rows)
    scenes = [str(x.get('scene_id') or '').strip() for x in week_rows if str(x.get('scene_id') or '').strip()]
    scenes = [_display_scene_id(x) for x in list(dict.fromkeys(scenes))[-4:]]
    unlocked = [x for x in list(aff.get('memory_album', []) or []) if isinstance(x, dict) and str(x.get('week_key') or '') == week_key]
    storyline = _storyline_context(aff)
    target = storyline['weekly_goal']
    lines = [
        '【本周章节结算】',
        f"- 关系变化：好感 {d_aff:+d} / 信任 {d_trust:+d}",
        f"- 已解锁：{len(unlocked)} 条新回忆",
        f"- 关键节点：{'、'.join(scenes) if scenes else '暂无'}",
        f"- 当前进度：{_display_chapter(storyline['chapter'])}《{storyline['title']}》 · {int(aff.get('chapter_progress', 0) or 0)}%",
        f"- 下周目标：{target}",
        f"- 下一步线索：{storyline['next_hint']}",
    ]
    return '\n'.join(lines)


def set_affinity_score(user_id: str, score: Any, reason: str = '', operator_user_id: str | None = None) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    if not uid:
        return {'updated': False, 'reason': 'missing_user_id'}
    try:
        value = int(score)
    except Exception:
        return {'updated': False, 'reason': 'invalid_score'}
    if _is_pinned_soulmate_user(uid):
        value = 101
    value = max(0, min(_affinity_score_cap(uid), value))
    profile = load_user_profile(uid)
    aff = _ensure_affinity(profile)
    if _is_pinned_soulmate_user(uid):
        if int(aff.get('score', 0) or 0) != 101 or str(aff.get('level') or '') != 'soulmate':
            aff['score'] = 101
            aff['affinity_score'] = 101
            aff['level'] = 'soulmate'
            aff['stage'] = 'soulmate'
            aff['updated_at'] = _now_iso()
            profile['affinity'] = aff
            save_user_profile(profile)
        return {'updated': False, 'reason': 'pinned_soulmate', 'new_score': 101, 'level': 'soulmate'}
    cap = _affinity_score_cap(uid)
    old = int(aff.get('score', 50) or 50)
    aff['score'] = value
    aff['affinity_score'] = value
    aff['level'] = _affinity_level(value)
    aff['stage'] = _story_stage_from_scores(value, int(aff.get('trust_score', 50) or 50))
    aff['updated_at'] = _now_iso()
    aff['last_delta'] = value - old
    aff['last_reason'] = str(reason or '')[:120]
    history = list(aff.get('history', []) or [])
    history.append({
        'timestamp': _now_iso(),
        'group_id': '',
        'message_id': '',
        'delta': int(value - old),
        'score_after': value,
        'reason_tag': 'manual_adjust',
        'confidence': 1.0,
    })
    aff['history'] = history[-50:]
    profile['affinity'] = aff
    save_user_profile(profile)
    _log('affinity_manual_set', {
        'user_id': uid,
        'operator_user_id': str(operator_user_id or ''),
        'old_score': old,
        'new_score': value,
        'level': aff['level'],
        'reason_tag': 'manual_adjust',
    })
    return {'updated': True, 'old_score': old, 'new_score': value, 'level': aff['level']}


def reset_affinity(user_id: str, reason: str = '', operator_user_id: str | None = None) -> dict[str, Any]:
    return set_affinity_score(user_id=user_id, score=50, reason=(reason or 'manual_reset'), operator_user_id=operator_user_id)


def apply_affinity_delta(user_id: str, delta: Any, confidence: Any, reason_tag: str, reason: str, group_id: str | None = None, message_id: str | None = None, *, event_type: str = 'casual', delta_affinity: Any = None, delta_trust: Any = 0, scene_id: str = '', branch_flag: str = '', chapter_progress_delta: Any = None, key_memory: Any = '', key_memories: Any = None, item_changes: Any = None, chapter_unlock: Any = None) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    if not uid:
        return {'updated': False, 'reason': 'missing_user_id'}

    base_affinity_delta = delta if delta_affinity is None else delta_affinity
    try:
        d = int(base_affinity_delta)
    except Exception:
        d = 0
    d = max(-3, min(3, d))
    try:
        td = int(delta_trust)
    except Exception:
        td = 0
    td = max(-3, min(3, td))

    try:
        conf = float(confidence)
    except Exception:
        conf = 0.5
    conf = max(0.0, min(1.0, conf))

    tag = _normalize_event_key(reason_tag)
    evt = _normalize_event_key(event_type) or 'casual'
    chapter_unlock_requested = bool(_normalize_chapter_unlock_signal(chapter_unlock).get('requested'))

    story_state_requested = bool(
        str(scene_id or '').strip()
        or str(branch_flag or '').strip()
        or chapter_progress_delta is not None
        or chapter_unlock_requested
    )
    requested_key_memories = _requested_affinity_key_memories(key_memory, key_memories)
    requested_chapter_delta = _coerce_chapter_progress_delta(chapter_progress_delta)

    if d > 0:
        contract_delta = _contract_positive_affinity_delta(
            d,
            confidence=conf,
            scene_id=str(scene_id or ''),
            chapter_progress_delta=requested_chapter_delta,
            key_memories=requested_key_memories,
        )
        if contract_delta != d:
            _log('affinity_delta_capped_by_positive_contract', {
                'user_id': uid,
                'group_id': str(group_id or ''),
                'message_id': str(message_id or ''),
                'requested_delta': d,
                'applied_delta': contract_delta,
                'confidence': conf,
                'reason_tag': str(reason_tag or '')[:40],
                'has_scene_id': bool(str(scene_id or '').strip()),
                'has_key_memory': bool(requested_key_memories),
                'chapter_progress_delta': requested_chapter_delta,
            })
        d = contract_delta
    elif d < 0 and conf < AFFINITY_NEGATIVE_MIN_CONFIDENCE:
        _log('affinity_delta_ignored_low_confidence', {'user_id': uid, 'group_id': str(group_id or ''), 'message_id': str(message_id or ''), 'delta': d, 'confidence': conf, 'reason_tag': str(reason_tag or '')[:40]})
        d = 0
    if conf < 0.6 and td != 0:
        td = 0

    profile = load_user_profile(uid)
    aff = _ensure_affinity(profile)
    pinned_soulmate = _is_pinned_soulmate_user(uid)
    if pinned_soulmate and (int(aff.get('score', 0) or 0) != 101 or str(aff.get('level') or '') != 'soulmate'):
        aff['score'] = 101
        aff['affinity_score'] = 101
        aff['level'] = 'soulmate'
        aff['stage'] = 'soulmate'
        aff['updated_at'] = _now_iso()

    if message_id:
        recent = [str(x) for x in list(aff.get('recent_message_ids', []) or [])][-200:]
        if str(message_id) in recent:
            return {'updated': False, 'reason': 'duplicate_message_id'}

    old_score = int(aff.get('affinity_score', aff.get('score', 50)) or 50)
    old_trust = int(aff.get('trust_score', 50) or 50)
    today = _now_iso()[:10]
    if str(aff.get('daily_date', '')) != today:
        aff['daily_date'] = today
        aff['daily_delta_total'] = 0
        aff['daily_positive_count'] = 0
        aff['daily_negative_count'] = 0
        aff['daily_trust_positive_count'] = 0
        aff['daily_trust_negative_count'] = 0

    applied = d
    if d > 0:
        left = 5 - int(aff.get('daily_positive_count', 0) or 0)
        if left <= 0:
            applied = 0
        elif d > left:
            applied = left
    elif d < 0:
        left = 8 - int(aff.get('daily_negative_count', 0) or 0)
        if left <= 0:
            applied = 0
        elif abs(d) > left:
            applied = -left

    if pinned_soulmate:
        applied = 0

    trust_applied = td
    if td > 0:
        left_t = 4 - int(aff.get('daily_trust_positive_count', 0) or 0)
        if left_t <= 0:
            trust_applied = 0
        elif td > left_t:
            trust_applied = left_t
    elif td < 0:
        left_t = 4 - int(aff.get('daily_trust_negative_count', 0) or 0)
        if left_t <= 0:
            trust_applied = 0
        elif abs(td) > left_t:
            trust_applied = -left_t

    old_cp = int(aff.get('chapter_progress', 0) or 0)
    chapter_for_lock = _chapter_storyline_for_progress(old_cp)
    next_chapter = _next_chapter_storyline(chapter_for_lock)
    chapter_unlock_decision = {'allowed': False, 'reason': 'no_next_chapter', 'expected': {}, 'signal': {}}
    chapter_lock_active = False
    chapter_lock_reason = ''
    chapter_unlocked = False
    if next_chapter:
        next_required_affinity = int(next_chapter.get('required_affinity', 50) or 50)
        next_required_trust = int(next_chapter.get('required_trust', 50) or 50)
        unlock_required_affinity = max(0, next_required_affinity - 1)
        unlock_required_trust = max(0, next_required_trust - 1)
        projected_score = old_score + max(0, applied)
        projected_trust = old_trust + max(0, trust_applied)
        boundary_ready = _chapter_boundary_ready(old_cp, chapter_for_lock)
        threshold_cross_requested = (
            (applied > 0 and projected_score >= unlock_required_affinity)
            or (trust_applied > 0 and projected_trust >= unlock_required_trust)
        )
        boundary_cross_requested = bool(requested_chapter_delta and boundary_ready)
        if boundary_ready and (threshold_cross_requested or projected_score >= unlock_required_affinity or projected_trust >= unlock_required_trust or boundary_cross_requested):
            chapter_unlock_decision = _chapter_unlock_decision(
                chapter_unlock,
                current_chapter=chapter_for_lock,
                next_chapter=next_chapter,
            )
            if (
                bool(chapter_unlock_decision.get('allowed'))
                and projected_score >= unlock_required_affinity
                and projected_trust >= unlock_required_trust
            ):
                chapter_unlocked = True
        if not chapter_unlocked:
            capped_applied = applied
            capped_trust_applied = trust_applied
            if applied > 0 and projected_score >= next_required_affinity:
                capped_applied = max(0, next_required_affinity - 1 - old_score)
            if trust_applied > 0 and projected_trust >= next_required_trust:
                capped_trust_applied = max(0, next_required_trust - 1 - old_trust)
            if capped_applied != applied or capped_trust_applied != trust_applied or boundary_cross_requested:
                applied = capped_applied
                trust_applied = capped_trust_applied
                if boundary_cross_requested:
                    requested_chapter_delta = None
                    scene_id = ''
                    branch_flag = ''
                    requested_key_memories = []
                chapter_lock_active = True
                reason = str(chapter_unlock_decision.get('reason') or '')
                chapter_lock_reason = reason if reason != 'no_next_chapter' else 'missing_chapter_unlock_field'
    if chapter_lock_active:
        if applied <= 0 and trust_applied <= 0:
            requested_chapter_delta = None
            scene_id = ''
            branch_flag = ''
            requested_key_memories = []
    if chapter_unlocked and next_chapter:
        next_low, _next_high = next_chapter.get('progress_range', (old_cp, old_cp))
        required_chapter_delta = max(1, int(next_low or old_cp) - old_cp)
        requested_chapter_delta = max(required_chapter_delta, int(requested_chapter_delta or 0))
    if chapter_unlocked and next_chapter:
        applied = max(applied, int(next_chapter.get('required_affinity', old_score) or old_score) - old_score)
        trust_applied = max(trust_applied, int(next_chapter.get('required_trust', old_trust) or old_trust) - old_trust)

    story_state_requested = bool(
        str(scene_id or '').strip()
        or str(branch_flag or '').strip()
        or requested_chapter_delta is not None
        or chapter_unlocked
    )

    if applied == 0 and trust_applied == 0 and not story_state_requested and not requested_key_memories:
        if pinned_soulmate:
            profile['affinity'] = aff
            save_user_profile(profile)
            return {'updated': False, 'reason': 'pinned_soulmate', 'new_score': 101, 'level': 'soulmate'}
        if chapter_lock_active:
            _log('affinity_delta_blocked_by_chapter_lock', {
                'user_id': uid,
                'group_id': str(group_id or ''),
                'message_id': str(message_id or ''),
                'reason': chapter_lock_reason,
                'next_chapter': int((next_chapter or {}).get('chapter', 0) or 0),
                'expected': chapter_unlock_decision.get('expected'),
                'signal': chapter_unlock_decision.get('signal'),
            })
            return {
                'updated': False,
                'reason': 'chapter_locked_requires_unlock_interaction',
                'suppressed_reason': chapter_lock_reason,
                'chapter_lock': True,
                'new_score': old_score,
                'new_trust': old_trust,
                'chapter': int(aff.get('chapter', _chapter_number_for_progress(old_cp)) or _chapter_number_for_progress(old_cp)),
                'chapter_progress': old_cp,
                'chapter_progress_delta': 0,
                'chapter_unlocked': False,
                'chapter_unlock_event': None,
                'scene_id': '',
            }
        if chapter_unlock_requested:
            _log('affinity_chapter_unlock_rejected', {
                'user_id': uid,
                'group_id': str(group_id or ''),
                'message_id': str(message_id or ''),
                'reason': str(chapter_unlock_decision.get('reason') or 'chapter_unlock_not_accepted'),
                'expected': chapter_unlock_decision.get('expected'),
                'signal': chapter_unlock_decision.get('signal'),
            })
            return {
                'updated': False,
                'reason': str(chapter_unlock_decision.get('reason') or 'chapter_unlock_not_accepted'),
                'chapter_unlock_requested': True,
                'chapter_unlocked': False,
                'chapter_unlock_event': None,
                'new_score': old_score,
                'new_trust': old_trust,
                'chapter': int(aff.get('chapter', _chapter_number_for_progress(old_cp)) or _chapter_number_for_progress(old_cp)),
                'chapter_progress': old_cp,
                'chapter_progress_delta': 0,
                'scene_id': '',
            }
        return {'updated': False, 'reason': 'zero_delta'}

    cap = _affinity_score_cap(uid)
    new_score = 101 if pinned_soulmate else max(0, min(cap, old_score + applied))
    new_trust = max(0, min(100, old_trust + trust_applied))

    aff['score'] = new_score
    aff['affinity_score'] = new_score
    aff['trust_score'] = new_trust
    aff['level'] = 'soulmate' if pinned_soulmate else _affinity_level(new_score)
    aff['stage'] = 'soulmate' if pinned_soulmate else _story_stage_from_scores(new_score, new_trust)
    aff['updated_at'] = _now_iso()
    aff['last_delta'] = applied
    aff['last_trust_delta'] = trust_applied
    aff['last_event_type'] = evt
    aff['last_reason'] = str(reason or '')[:120]

    relationship_events = _ensure_relationship_events(aff)
    relationship_events.update(_event_updates_for_affinity_delta(applied, str(reason_tag or 'unclear'), str(reason or '')))
    aff['daily_delta_total'] = int(aff.get('daily_delta_total', 0) or 0) + applied
    if applied > 0:
        aff['daily_positive_count'] = int(aff.get('daily_positive_count', 0) or 0) + applied
    if applied < 0:
        aff['daily_negative_count'] = int(aff.get('daily_negative_count', 0) or 0) + abs(applied)
    if trust_applied > 0:
        aff['daily_trust_positive_count'] = int(aff.get('daily_trust_positive_count', 0) or 0) + trust_applied
    if trust_applied < 0:
        aff['daily_trust_negative_count'] = int(aff.get('daily_trust_negative_count', 0) or 0) + abs(trust_applied)

    cp = old_cp
    progress_mode = 'none'
    auto_scene_id = ''
    auto_album_scene_ids: list[str] = []
    if requested_chapter_delta is not None:
        requested_delta = requested_chapter_delta
        if requested_delta > 0:
            current_chapter = next_chapter if chapter_unlocked and next_chapter else _current_chapter_storyline_for_delta(aff, old_cp)
            if _story_chapter_available(aff, current_chapter):
                if chapter_unlocked:
                    low, _high = current_chapter.get('progress_range', (0, 100))
                    requested_delta = max(requested_delta, int(low or old_cp) - old_cp)
                    signal = chapter_unlock_decision.get('signal') if isinstance(chapter_unlock_decision.get('signal'), dict) else {}
                    signal_event_id = str(signal.get('event_id') or '').strip()
                    if signal_event_id:
                        scene_id = signal_event_id
                low, high = current_chapter.get('progress_range', (0, 100))
                chapter_high = int(high)
                cp = max(old_cp, min(chapter_high, old_cp + requested_delta))
                reached_nodes = _reached_story_nodes_for_delta(aff, current_chapter, old_cp, cp)
                auto_album_scene_ids = [
                    str(node.get('scene_id') or '').strip()
                    for node in reached_nodes
                    if str(node.get('scene_id') or '').strip()
                ]
                if auto_album_scene_ids:
                    auto_scene_id = auto_album_scene_ids[-1]
            progress_mode = 'delta'
    cp = max(0, min(100, int(cp)))

    requested_scene = str(scene_id or '').strip()[:64]
    scene_for_album = requested_scene
    if progress_mode == 'delta':
        scene_for_album = auto_scene_id
    elif requested_scene:
        scene_chapter, scene_node = _story_node_by_id(requested_scene)
        if scene_chapter and scene_node:
            scene_progress = int(scene_node.get('progress', 0) or 0)
            scene_chapter_no = int(scene_chapter.get('chapter', 1) or 1)
            target_chapter_no = _chapter_number_for_progress(cp)
            if scene_chapter_no != target_chapter_no or scene_progress > cp or scene_progress <= old_cp:
                scene_for_album = ''
    aff['chapter_progress'] = cp
    chapter = _chapter_number_for_progress(cp)
    aff['chapter'] = max(int(aff.get('chapter', 1) or 1), chapter)
    if scene_for_album or branch_flag:
        bh = list(aff.get('branch_history', []) or [])
        bh.append({'ts': _now_iso(), 'scene_id': str(scene_for_album or '')[:64], 'branch_flag': str(branch_flag or '')[:64], 'event_type': evt, 'progress_mode': progress_mode})
        aff['branch_history'] = bh[-200:]

    scene_ids_for_album = auto_album_scene_ids if progress_mode == 'delta' else ([scene_for_album] if scene_for_album else [])
    scene_ids_for_album = [scene for scene in scene_ids_for_album if scene]
    if scene_ids_for_album:
        album = list(aff.get('memory_album', []) or [])
        existing_scene_ids = {
            str(x.get('scene_id') or '')
            for x in album
            if isinstance(x, dict)
        }
        for raw_scene in scene_ids_for_album:
            scene = str(raw_scene or '')[:64]
            if not scene or scene in existing_scene_ids:
                continue
            scene_chapter, _scene_node = _story_node_by_id(scene)
            chapter_for_scene = int((scene_chapter or {}).get('chapter', aff.get('chapter', 1)) or 1)
            rarity = 'rare' if evt in {'relationship_positive', 'relationship_negative'} else 'common'
            album.append({
                'scene_id': scene,
                'title': scene.replace('_', ' '),
                'chapter': chapter_for_scene,
                'rarity': rarity,
                'unlocked_at': _now_iso(),
                'week_key': datetime.now().astimezone().strftime('%Y-W%W'),
            })
            existing_scene_ids.add(scene)
            aff['memory_album'] = album[-120:]

    key_memories_written = _append_affinity_key_memories(
        aff,
        requested_key_memories,
        now=_now_iso(),
        group_id=str(group_id or ''),
        message_id=str(message_id or ''),
        event_type=evt,
        scene_id=str(scene_for_album or requested_scene or '')[:64],
        reason_tag=str(reason_tag or 'unclear')[:40],
        confidence=conf,
    )

    if message_id:
        recent = [str(x) for x in list(aff.get('recent_message_ids', []) or [])][-200:]
        recent.append(str(message_id))
        aff['recent_message_ids'] = recent[-200:]

    history = list(aff.get('history', []) or [])
    history.append({
        'timestamp': _now_iso(),
        'group_id': str(group_id or ''),
        'message_id': str(message_id or ''),
        'event_type': evt,
        'scene_id': str(scene_for_album or '')[:64],
        'branch_flag': str(branch_flag or '')[:64],
        'delta': applied,
        'trust_delta': trust_applied,
        'score_after': new_score,
        'trust_after': new_trust,
        'chapter_progress': cp,
        'chapter_progress_delta': max(0, cp - old_cp) if progress_mode == 'delta' else 0,
        'chapter': aff['chapter'],
        'chapter_unlocked': chapter_unlocked,
        'chapter_unlock_event': chapter_unlock_decision.get('signal') if chapter_unlocked else None,
        'reason_tag': str(reason_tag or 'unclear')[:40],
        'confidence': conf,
        'key_memories': requested_key_memories,
    })
    aff['history'] = history[-80:]

    profile['affinity'] = aff
    save_user_profile(profile)
    _log('affinity_delta_applied', {
        'user_id': uid,
        'group_id': str(group_id or ''),
        'message_id': str(message_id or ''),
        'old_score': old_score,
        'new_score': new_score,
        'old_trust': old_trust,
        'new_trust': new_trust,
        'delta': applied,
        'trust_delta': trust_applied,
        'level': aff['level'],
        'stage': aff['stage'],
        'event_type': evt,
        'scene_id': str(scene_for_album or '')[:64],
        'branch_flag': str(branch_flag or '')[:64],
        'chapter_progress': cp,
        'chapter_progress_delta': max(0, cp - old_cp) if progress_mode == 'delta' else 0,
        'chapter': aff['chapter'],
        'chapter_unlocked': chapter_unlocked,
        'chapter_unlock_reason': str(chapter_unlock_decision.get('reason') or ''),
        'chapter_unlock_event': chapter_unlock_decision.get('signal') if chapter_unlocked else None,
        'confidence': conf,
        'reason_tag': str(reason_tag or 'unclear')[:40],
    })
    return {
        'updated': True,
        'old_score': old_score,
        'new_score': new_score,
        'delta': applied,
        'old_trust': old_trust,
        'new_trust': new_trust,
        'trust_delta': trust_applied,
        'level': aff['level'],
        'stage': aff['stage'],
        'chapter': aff['chapter'],
        'chapter_progress': cp,
        'chapter_progress_delta': max(0, cp - old_cp) if progress_mode == 'delta' else 0,
        'chapter_unlocked': chapter_unlocked,
        'chapter_unlock_event': chapter_unlock_decision.get('signal') if chapter_unlocked else None,
        'scene_id': str(scene_for_album or '')[:64],
        'key_memories_written': key_memories_written,
    }


def load_user_profile(user_id: str) -> dict[str, Any]:
    uid = str(user_id or '').strip()
    path = _profile_path(uid)
    existed_before = path.exists()
    profile, needs_runtime_write = _load_runtime_profile_from_v2(uid)
    before_affinity = dict(profile.get('affinity') or {}) if isinstance(profile.get('affinity'), dict) else {}
    _ensure_affinity(profile)
    _ensure_impressions(profile)
    migrated_profile_items = _legacy_impressions_to_profile_items(profile)
    maintenance_result = maintain_profile_items(profile, force=False)
    after_affinity = profile.get('affinity') if isinstance(profile.get('affinity'), dict) else {}
    if needs_runtime_write or migrated_profile_items or bool(maintenance_result.get('updated')) or (maintenance_result.get('reason') == 'maintained' and not path.exists()) or (_is_pinned_soulmate_user(uid) and (
        before_affinity.get('score') != after_affinity.get('score')
        or before_affinity.get('level') != after_affinity.get('level')
    )):
        save_user_profile(profile)
    _log('user_profile_global_loaded', {'user_id': uid, 'operation': 'read', 'created_default': not existed_before, 'profile_owner': 'user_profile_v2'})
    return profile


def save_user_profile(profile: dict[str, Any]) -> None:
    uid = str(profile.get('user_id') or '').strip()
    if not uid:
        return
    path = _profile_path(uid)
    with UserProfileDocumentLock(path):
        existing = _read_json_dict(path) if path.exists() else {}
        doc = _v2_profile_base(user_id=uid, existing=existing)
        doc[RUNTIME_PROFILE_KEY] = _runtime_profile_payload(profile)
        doc['runtime_profile_schema_version'] = RUNTIME_PROFILE_SCHEMA_VERSION
        source = doc.setdefault('source', {})
        if isinstance(source, dict):
            source['runtime_owner'] = 'profile_state.py'
            source['legacy_user_profiles_active'] = False
        atomic_write_json_object(path, doc)
    try:
        update_user_alias_index_for_profile(profile)
    except Exception as exc:
        _log('user_alias_index_update_failed', {'user_id': uid, 'error_type': exc.__class__.__name__, 'error': str(exc)[:160]})
    _log('user_profile_global_updated', {'user_id': uid, 'operation': 'write', 'profile_owner': 'user_profile_v2'})


def update_user_seen(user_id: str, group_id: str | None, display_name: str = '', card: str = '', message_preview: str = '') -> dict[str, Any]:
    profile = load_user_profile(user_id)
    now = _now_iso()
    gid = str(group_id or 'private')
    clean_display = str(display_name or '').strip()[:80]
    clean_card = str(card or '').strip()[:80]
    display_is_card = bool(clean_display and clean_card and clean_display == clean_card)
    groups = profile.get('groups_seen') if isinstance(profile.get('groups_seen'), dict) else {}
    seen = groups.get(gid) if isinstance(groups.get(gid), dict) else {}
    if not seen.get('first_seen_at'):
        seen['first_seen_at'] = now
    seen['last_seen_at'] = now
    if clean_display and not display_is_card:
        seen['display_name'] = clean_display
    if clean_card:
        seen['last_card'] = clean_card
    groups[gid] = seen
    profile['groups_seen'] = groups

    interaction = profile.get('interaction') if isinstance(profile.get('interaction'), dict) else {}
    if not interaction.get('first_seen_at'):
        interaction['first_seen_at'] = now
    interaction['last_seen_at'] = now
    interaction['mention_count'] = int(interaction.get('mention_count', 0) or 0) + 1
    preview = _sanitize_preview(message_preview)
    if preview:
        interaction['last_message_preview'] = preview
    profile['interaction'] = interaction

    if clean_display and not display_is_card:
        profile['display_name'] = clean_display
        hist = list(profile.get('nickname_history', []) or [])
        if clean_display not in hist:
            hist.append(clean_display)
        profile['nickname_history'] = hist[-30:]
    if clean_card:
        cards = list(profile.get('card_history', []) or [])
        if clean_card not in cards:
            cards.append(clean_card)
        profile['card_history'] = cards[-30:]

    save_user_profile(profile)
    return profile


def _normalize_external_identity_aliases(aliases: list[str] | None) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw_alias in aliases if isinstance(aliases, list) else []:
        alias = ' '.join(str(raw_alias or '').split())[:80]
        norm = _user_alias_norm(alias)
        if len(norm) < PROFILE_ALIAS_MIN_LEN or norm in seen:
            continue
        seen.add(norm)
        normalized.append(alias)
        if len(normalized) >= PROFILE_ITEM_ALIAS_LIMIT:
            break
    return normalized


def link_user_external_identity(
    user_id: str,
    *,
    provider: str,
    external_id: str,
    display_name: str = '',
    aliases: list[str] | None = None,
    group_id: str = '',
) -> dict[str, Any]:
    """Attach a transport-native identifier without changing the numeric profile owner."""
    uid = str(user_id or '').strip()
    provider_key = str(provider or '').strip().lower()
    native_id = str(external_id or '').strip()
    if not uid or not provider_key or not native_id:
        return {}
    profile = load_user_profile(uid)
    external_ids = profile.get('external_ids') if isinstance(profile.get('external_ids'), dict) else {}
    rows = external_ids.get(provider_key) if isinstance(external_ids.get(provider_key), list) else []
    now = _now_iso()
    row = next((item for item in rows if isinstance(item, dict) and str(item.get('id') or '') == native_id), None)
    if row is None:
        row = {'id': native_id, 'first_seen_at': now, 'groups': []}
        rows.append(row)
    row['last_seen_at'] = now
    if aliases is not None:
        row['aliases'] = _normalize_external_identity_aliases(aliases)
    if display_name:
        row['display_name'] = str(display_name)[:80]
    gid = str(group_id or '').strip()
    groups = [str(item or '').strip() for item in list(row.get('groups') or []) if str(item or '').strip()]
    if gid and gid not in groups:
        groups.append(gid)
    row['groups'] = groups[-30:]
    external_ids[provider_key] = rows[-20:]
    profile['external_ids'] = external_ids
    if display_name:
        clean_name = str(display_name)[:80]
        profile['display_name'] = clean_name
        nickname_history = list(profile.get('nickname_history') or [])
        if clean_name not in nickname_history:
            nickname_history.append(clean_name)
        profile['nickname_history'] = nickname_history[-30:]
        if gid:
            groups_seen = profile.get('groups_seen') if isinstance(profile.get('groups_seen'), dict) else {}
            seen = groups_seen.get(gid) if isinstance(groups_seen.get(gid), dict) else {}
            if not seen.get('first_seen_at'):
                seen['first_seen_at'] = now
            seen['last_seen_at'] = now
            seen['display_name'] = clean_name
            groups_seen[gid] = seen
            profile['groups_seen'] = groups_seen
    save_user_profile(profile)
    _log('user_external_identity_linked', {
        'user_id': uid,
        'provider': provider_key,
        'external_id': native_id,
        'group_id': gid,
        'display_name': str(display_name or '')[:80],
    })
    return profile


def set_user_external_identity(
    user_id: str,
    *,
    provider: str,
    external_id: str,
    aliases: list[str] | None = None,
    group_id: str = '',
) -> dict[str, Any]:
    """Replace one provider-owned identity without mutating transport display data."""
    uid = str(user_id or '').strip()
    provider_key = str(provider or '').strip().lower()
    native_id = str(external_id or '').strip()
    if not uid or not provider_key or not native_id:
        return {}
    profile = load_user_profile(user_id)
    external_ids = profile.get('external_ids') if isinstance(profile.get('external_ids'), dict) else {}
    old_rows = external_ids.get(provider_key) if isinstance(external_ids.get(provider_key), list) else []
    existing = next((row for row in old_rows if isinstance(row, dict) and str(row.get('id') or '') == native_id), {})
    now = _now_iso()
    group = str(group_id or '').strip()
    groups = [str(item or '').strip() for item in list(existing.get('groups') or []) if str(item or '').strip()]
    if group and group not in groups:
        groups.append(group)
    external_ids[provider_key] = [{
        'id': native_id,
        'first_seen_at': str(existing.get('first_seen_at') or now),
        'last_seen_at': now,
        'groups': groups[-30:],
        'aliases': _normalize_external_identity_aliases(aliases),
    }]
    profile['external_ids'] = external_ids
    save_user_profile(profile)
    _log('user_external_identity_set', {
        'user_id': uid,
        'provider': provider_key,
        'external_id': native_id,
        'group_id': group,
    })
    return profile


def unlink_user_external_identity(
    user_id: str,
    *,
    provider: str,
    external_id: str = '',
) -> dict[str, Any]:
    """Remove a plugin-owned external identity while leaving the user profile intact."""
    uid = str(user_id or '').strip()
    provider_key = str(provider or '').strip().lower()
    native_id = str(external_id or '').strip()
    if not uid or not provider_key:
        return {}
    profile = load_user_profile(uid)
    external_ids = profile.get('external_ids') if isinstance(profile.get('external_ids'), dict) else {}
    rows = external_ids.get(provider_key) if isinstance(external_ids.get(provider_key), list) else []
    if native_id:
        retained = [row for row in rows if not isinstance(row, dict) or str(row.get('id') or '') != native_id]
        if retained:
            external_ids[provider_key] = retained
        else:
            external_ids.pop(provider_key, None)
    else:
        external_ids.pop(provider_key, None)
    profile['external_ids'] = external_ids
    save_user_profile(profile)
    _log('user_external_identity_unlinked', {
        'user_id': uid,
        'provider': provider_key,
        'external_id': native_id,
    })
    return profile


def get_user_external_identity(
    user_id: str,
    *,
    provider: str,
    external_id: str = '',
) -> dict[str, Any] | None:
    """Read one plugin-owned identity without exposing transport display fields."""
    uid = str(user_id or '').strip()
    provider_key = str(provider or '').strip().lower()
    native_id = str(external_id or '').strip()
    if not uid or not provider_key:
        return None
    path = _profile_path(uid)
    if not path.exists():
        return None
    document = _read_json_dict(path)
    if not document:
        return None
    profile = _runtime_profile_from_document(document, user_id=uid)
    external_ids = profile.get('external_ids') if isinstance(profile.get('external_ids'), dict) else {}
    rows = external_ids.get(provider_key) if isinstance(external_ids.get(provider_key), list) else []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if native_id and str(row.get('id') or '') != native_id:
            continue
        return {
            'id': str(row.get('id') or ''),
            'aliases': [str(value) for value in row.get('aliases', []) if isinstance(value, str)],
            'groups': [str(value) for value in row.get('groups', []) if isinstance(value, str)],
        }
    return None


def update_user_role(user_id: str, role: str, group_id: str | None = None) -> dict[str, Any]:
    profile = load_user_profile(user_id)
    if group_id:
        update_user_seen(user_id, group_id)
    roles = profile.get('roles') if isinstance(profile.get('roles'), dict) else {}
    role_norm = str(role or '').strip().lower()
    roles['is_leader'] = role_norm == 'leader'
    roles['is_deputy'] = role_norm == 'deputy'
    roles['detected_clan_role'] = role_norm
    roles['last_role_detected_at'] = _now_iso()
    profile['roles'] = roles
    save_user_profile(profile)
    return profile


def add_user_fact(user_id: str, key: str, value: str, confidence: float, source: str, group_id: str | None = None) -> dict[str, Any]:
    profile = load_user_profile(user_id)
    if group_id:
        update_user_seen(user_id, group_id)
    if confidence < 0.7:
        return profile
    now = _now_iso()
    text = f'{str(key or "").strip()}: {str(value or "").strip()}'.strip(': ')
    _upsert_profile_item(
        profile,
        category='general',
        text=text,
        aliases=[str(key or '').strip()] if str(key or '').strip() else [],
        confidence=float(confidence),
        now=now,
        group_id=str(group_id or ''),
        source=str(source or 'fact_compat')[:20],
        importance=55,
    )
    save_user_profile(profile)
    return profile


def add_user_interest(user_id: str, topic: str, confidence: float, group_id: str | None = None) -> dict[str, Any]:
    profile = load_user_profile(user_id)
    if group_id:
        update_user_seen(user_id, group_id)
    t = str(topic or '').strip()[:80]
    if not t:
        return profile
    _upsert_profile_item(
        profile,
        category='technical_interest',
        text=t,
        confidence=float(confidence),
        now=_now_iso(),
        group_id=str(group_id or ''),
        source='interest_compat',
        importance=50,
    )
    save_user_profile(profile)
    return profile



def summarize_user_profile(
    profile: dict[str, Any],
    include_private: bool = False,
    *,
    current_text: str = '',
    task_type: str = '',
    group_id: str = '',
) -> str:
    wotb = profile.get('wotb') if isinstance(profile.get('wotb'), dict) else {}
    roles = profile.get('roles') if isinstance(profile.get('roles'), dict) else {}
    prefs = profile.get('preferences') if isinstance(profile.get('preferences'), dict) else {}
    inter = profile.get('interaction') if isinstance(profile.get('interaction'), dict) else {}
    groups = list((profile.get('groups_seen') or {}).keys())[:6] if isinstance(profile.get('groups_seen'), dict) else []
    facts = list(profile.get('facts', []) or [])
    impressions = _ensure_impressions(profile)
    affinity = _ensure_affinity(profile)
    relationship = _relationship_state(affinity)
    profile_tags = _profile_item_status_tags(profile)
    if not include_private:
        facts = [f for f in facts if isinstance(f, dict) and str(f.get('source') or '') != 'private']
    lines = [
        f"user_id: {profile.get('user_id','')}",
        f"这是你在 Alyx 系统中的全局用户画像，不按群区分。",
        f"display_name: {profile.get('display_name','')}",
        f"groups_seen: {', '.join(groups) if groups else '-'}",
        f"WOTB: {wotb.get('bound_nickname','') or '未绑定'} {wotb.get('server','')}",
        f"roles: leader={bool(roles.get('is_leader', False))} deputy={bool(roles.get('is_deputy', False))}",
        f"偏好: tone={prefs.get('tone','') or '-'} language={prefs.get('language','') or '-'}",
        f"最近活跃: {inter.get('last_seen_at','')} (mention_count={inter.get('mention_count',0)})",
        f"关系状态: {relationship['stage']} / {relationship['route']}",
        f"关系标签: {'、'.join(profile_tags) if profile_tags else '暂无印象标签'}",
        f"关系最近变化: {relationship['recent_change']}",
    ]
    reply_style = [str(x).strip() for x in list(prefs.get('reply_style') or []) if str(x).strip()]
    if reply_style:
        lines.append('沟通偏好: ' + '、'.join(reply_style[:6]))
    prompt_items = select_profile_items_for_prompt(
        profile,
        current_text=current_text,
        task_type=task_type,
        group_id=group_id,
        limit=PROFILE_ITEM_PROMPT_LIMIT,
    )
    profile_item_line = _render_profile_item_line(prompt_items, limit=PROFILE_ITEM_PROMPT_LIMIT, preserve_order=True)
    if profile_item_line:
        lines.append(profile_item_line)
    return '\n'.join(lines)[:1500]


def archive_user_profile(user_id: str) -> bool:
    path = _profile_path(user_id)
    if not path.exists():
        return False
    ts = datetime.now().astimezone().strftime('%Y%m%d_%H%M%S')
    dst = ARCHIVE_ROOT / f'{str(user_id)}.{ts}.json'
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, dst)
    _log('user_profile_archived', {'user_id': str(user_id), 'operation': 'archive'})
    return True


def clear_user_profile(user_id: str) -> bool:
    archive_user_profile(user_id)
    save_user_profile(_default_profile(str(user_id)))
    return True
