from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app.config_service import get_qqmanager_memory_root
from qq_agent_service.app.qqma_memory_v2.group_recent_context import get_group_recent_context
from qq_agent_service.app.qqma_memory_v2.group_today_nomic import recall_today_group_memory
from qq_agent_service.app.qqma_memory_v2.message_ids import prompt_message_id
from qq_agent_service.app.qqma_memory_v2.user_recent_context import get_user_recent_context

DEFAULT_USER_RECENT_LIMIT = 8
DEFAULT_GROUP_RECENT_LIMIT = 16
DEFAULT_L1_SEGMENT_1_LENGTH = 4
DEFAULT_L1_SEGMENT_3_LENGTH = 4
DEFAULT_L1_INJECT_QUEUE_LENGTH = 20
DEFAULT_L1_USER_PROMPT_LIMIT = 4
DEFAULT_L1_GROUP_PROMPT_LIMIT = 10
USER_RECENT_TTL_SECONDS = 15 * 60
GROUP_RECENT_TTL_SECONDS = 15 * 60
ASSISTANT_RECENT_TTL_SECONDS = 5 * 60
MAX_ENTRY_TEXT_CHARS = 220
RECENT_CONTEXT_IMAGE_REF_RE = re.compile(r'图片:\[media_ref=([^\]]+)\]')
RECENT_CONTEXT_IMAGE_DISPLAY_RE = re.compile(r'\[图片 media_ref=[^\]]+\]')
POSSIBLE_SCENE_LIMIT = 3
POSSIBLE_SCENE_MIN_CONFIDENCE = 0.75
POSSIBLE_SCENE_TTL_SECONDS = 12 * 60 * 60
MAX_POSSIBLE_SCENE_TEXT_CHARS = 160
FOLLOWUP_TERMS = {'刚才', '上条', '上一条', '刚刚', '你刚', '你说', '穿越', '发癫', '哪天', '哪一天'}
WEAK_QUERY_TERMS = {
    'alyx', '一下', '什么', '怎么', '如何', '是否', '有没有', '这个', '那个',
    '你在', '的是', '什么', '哪一', '一天', '了吗', '了没', '喵',
}
RESERVED_PROMPT_MARKERS = {
    '【记忆包】': '记忆包(历史发言)',
    '【单用户先前对话记录】': '单用户先前对话记录(历史发言)',
    '【临时记忆】': '临时记忆(历史发言)',
    '【稳定记忆】': '稳定记忆(历史发言)',
    '【长期记忆】': '长期记忆(历史发言)',
    'memory_packet': 'memory packet',
    'memory_injection_summary': 'memory injection summary',
    'short_term': 'short term',
    'mid_term': 'mid term',
    'long_term': 'long term',
}

def build_l1_packet(
    *,
    user_id: str | None,
    group_id: str | None,
    current_text: str = '',
    user_recent_limit: int = DEFAULT_USER_RECENT_LIMIT,
    group_recent_limit: int = DEFAULT_GROUP_RECENT_LIMIT,
) -> dict[str, Any]:
    uid = _safe_id(user_id)
    gid = _safe_id(group_id)
    user_ctx = get_user_recent_context(uid, limit=user_recent_limit)
    group_ctx = get_group_recent_context(gid, limit=group_recent_limit) if gid else {'enabled': False, 'group_id': '', 'path': '', 'entries': []}
    return build_l1_packet_from_contexts(
        user_id=uid,
        group_id=gid,
        current_text=current_text,
        user_recent_context=user_ctx,
        group_recent_context=group_ctx,
        possible_scene=get_possible_scenes(user_id=uid, group_id=gid),
    )


def build_l1_packet_from_contexts(
    *,
    user_id: str | None,
    group_id: str | None,
    current_text: str = '',
    user_recent_context: dict[str, Any] | None = None,
    group_recent_context: dict[str, Any] | None = None,
    possible_scene: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    uid = _safe_id(user_id)
    gid = _safe_id(group_id)
    current_norm = _norm(current_text)
    user_ctx = user_recent_context if isinstance(user_recent_context, dict) else {'enabled': False, 'user_id': uid, 'path': '', 'entries': []}
    group_ctx = group_recent_context if isinstance(group_recent_context, dict) else {'enabled': False, 'group_id': gid, 'path': '', 'entries': []}
    user_entries = _normalize_entries(
        user_ctx.get('entries') if isinstance(user_ctx, dict) else [],
        current_text_norm=current_norm,
        current_user_id=uid,
        current_group_id=gid,
        source='user_recent_context',
    )
    group_recent_raw = group_ctx.get('entries') if isinstance(group_ctx, dict) else []
    # Select the recent-context window before using it as a dedupe set.  A
    # stale raw row must not suppress a semantically relevant today-memory
    # candidate that is still eligible for L1.
    group_recent_entries = _normalize_entries(
        group_recent_raw,
        current_text_norm=current_norm,
        current_user_id=uid,
        current_group_id=gid,
        source='group_recent_context',
    )
    selected_group_recent = select_l1_prompt_messages(
        group_recent_entries,
        current_text=current_text,
        current_user_id=uid,
        current_group_id=gid,
    )
    today_recall = recall_today_group_memory(
        group_id=gid,
        current_text=current_text,
        existing_entries=selected_group_recent,
    ) if gid else {'items': [], 'audit': {'source': 'group_memory_today_nomic', 'status': 'disabled', 'group_id': gid}}
    today_entries = _normalize_entries(
        today_recall.get('items') if isinstance(today_recall, dict) else [],
        current_text_norm=current_norm,
        current_user_id=uid,
        current_group_id=gid,
        source='group_memory_today_nomic',
    )
    group_entries = [*selected_group_recent, *today_entries]
    all_entries = _sorted_entries([*user_entries, *group_entries])
    l1_segments = build_l1_segments(all_entries)
    prompt_messages = select_l1_prompt_messages(
        all_entries,
        current_text=current_text,
        current_user_id=uid,
        current_group_id=gid,
    )
    packet = {
        'schema_version': 'qqma_memory_v2_l1_packet_v1',
        'user_id': uid,
        'group_id': gid,
        'sources': {
            'user_recent_context': {
                'path': str(user_ctx.get('path') or '') if isinstance(user_ctx, dict) else '',
                'entries': len(user_entries),
            },
            'group_recent_context': {
                'path': str(group_ctx.get('path') or '') if isinstance(group_ctx, dict) else '',
                'entries': len([item for item in group_entries if str(item.get('source') or '') == 'group_recent_context']),
            },
            'group_memory_today_nomic': today_recall.get('audit', {}) if isinstance(today_recall, dict) else {},
        },
        'user_recent_context': user_entries,
        'group_recent_context': [item for item in group_entries if str(item.get('source') or '') == 'group_recent_context'],
        'group_memory_today_nomic': [item for item in group_entries if str(item.get('source') or '') == 'group_memory_today_nomic'],
        'l1_segments': l1_segments,
        'prompt_messages': prompt_messages,
        'possible_scene': _normalize_possible_scene_list(possible_scene),
    }
    return packet


def possible_scene_db_path() -> Path:
    override = str(os.environ.get('QQMA_POSSIBLE_SCENE_DB_PATH') or '').strip()
    if override:
        return Path(override).expanduser()
    return get_qqmanager_memory_root() / 'indexes' / 'qqma_memory_v2_l1_scene.sqlite3'


def update_possible_scene(
    *,
    user_id: Any,
    group_id: Any,
    scene: Any,
    source_message_id: Any = '',
    now: datetime | None = None,
) -> dict[str, Any]:
    uid = _safe_id(user_id)
    gid = _safe_id(group_id)
    normalized = _normalize_scene_update(scene)
    if not gid and not uid:
        return {'updated': False, 'reason': 'missing_user_id'}
    if not normalized:
        return {'updated': False, 'reason': 'invalid_scene'}
    if float(normalized['confidence']) < POSSIBLE_SCENE_MIN_CONFIDENCE:
        return {'updated': False, 'reason': 'low_confidence', 'threshold': POSSIBLE_SCENE_MIN_CONFIDENCE}

    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    scope = _possible_scene_scope(uid, gid)
    path = possible_scene_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=5)) as con:
        _ensure_possible_scene_schema(con)
        _expire_possible_scenes(con, current_time)
        if gid:
            _migrate_legacy_group_scene_scope(con, gid, current_time)
        rows = con.execute(
            'SELECT number, text, confidence, created_at, expires_at FROM possible_scene WHERE scope = ? ORDER BY number',
            (scope,),
        ).fetchall()
        existing_numbers = [int(row[0]) for row in rows]
        number = int(normalized['number'])
        if number not in existing_numbers and number != len(existing_numbers) + 1:
            return {'updated': False, 'reason': 'non_contiguous_number', 'expected_number': len(existing_numbers) + 1}

        text = str(normalized['text'])
        if not text:
            con.execute('DELETE FROM possible_scene WHERE scope = ? AND number = ?', (scope, number))
            remaining = con.execute(
                'SELECT number, text, confidence, created_at, updated_at, expires_at, source_message_id FROM possible_scene WHERE scope = ? ORDER BY number',
                (scope,),
            ).fetchall()
            con.execute('DELETE FROM possible_scene WHERE scope = ?', (scope,))
            for new_number, row in enumerate(remaining, 1):
                con.execute(
                    'INSERT INTO possible_scene(scope, number, text, confidence, created_at, updated_at, expires_at, source_message_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                    (scope, new_number, row[1], row[2], row[3], row[4], row[5], row[6]),
                )
            con.commit()
            return {'updated': True, 'action': 'cleared', 'number': number, 'items': get_possible_scenes(user_id=uid, group_id=gid, now=current_time)}

        existing = next((row for row in rows if int(row[0]) == number), None)
        created_at = str(existing[3]) if existing else current_time.isoformat()
        expires_at = str(existing[4]) if existing else (current_time + timedelta(seconds=POSSIBLE_SCENE_TTL_SECONDS)).isoformat()
        con.execute(
            '''
            INSERT INTO possible_scene(scope, number, text, confidence, created_at, updated_at, expires_at, source_message_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(scope, number) DO UPDATE SET
              text = excluded.text,
              confidence = excluded.confidence,
              created_at = excluded.created_at,
              updated_at = excluded.updated_at,
              expires_at = excluded.expires_at,
              source_message_id = excluded.source_message_id
            ''',
            (
                scope,
                number,
                text,
                float(normalized['confidence']),
                created_at,
                current_time.isoformat(),
                expires_at,
                str(source_message_id or '').strip()[:80],
            ),
        )
        con.commit()
    return {'updated': True, 'action': 'upserted', 'number': number, 'items': get_possible_scenes(user_id=uid, group_id=gid, now=current_time)}


def get_possible_scenes(*, user_id: Any, group_id: Any, now: datetime | None = None) -> list[dict[str, Any]]:
    uid = _safe_id(user_id)
    gid = _safe_id(group_id)
    path = possible_scene_db_path()
    if (not gid and not uid) or not path.exists():
        return []
    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    scope = _possible_scene_scope(uid, gid)
    with closing(sqlite3.connect(path, timeout=5)) as con:
        _ensure_possible_scene_schema(con)
        _expire_possible_scenes(con, current_time)
        if gid:
            _migrate_legacy_group_scene_scope(con, gid, current_time)
        rows = con.execute(
            'SELECT number, text, confidence, created_at, updated_at, expires_at FROM possible_scene WHERE scope = ? ORDER BY number LIMIT ?',
            (scope, POSSIBLE_SCENE_LIMIT),
        ).fetchall()
        con.commit()
    return [
        {
            'number': int(row[0]),
            'text': str(row[1]),
            'confidence': float(row[2]),
            'created_at': str(row[3]),
            'updated_at': str(row[4]),
            'expires_at': str(row[5]),
        }
        for row in rows
    ]


def _possible_scene_scope(user_id: str, group_id: str) -> str:
    return f'group:{group_id}' if group_id else f'private:{user_id}'


def _ensure_possible_scene_schema(con: sqlite3.Connection) -> None:
    con.execute(
        '''
        CREATE TABLE IF NOT EXISTS possible_scene (
          scope TEXT NOT NULL,
          number INTEGER NOT NULL CHECK(number BETWEEN 1 AND 3),
          text TEXT NOT NULL,
          confidence REAL NOT NULL,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          expires_at TEXT NOT NULL,
          source_message_id TEXT NOT NULL DEFAULT '',
          PRIMARY KEY(scope, number)
        )
        '''
    )
    columns = {str(row[1]) for row in con.execute('PRAGMA table_info(possible_scene)').fetchall()}
    if 'anchor_image' in columns:
        con.execute('ALTER TABLE possible_scene DROP COLUMN anchor_image')
    con.execute(
        '''
        CREATE TABLE IF NOT EXISTS possible_scene_scope_migration (
          scope TEXT PRIMARY KEY,
          migrated_at TEXT NOT NULL
        )
        '''
    )


def _migrate_legacy_group_scene_scope(con: sqlite3.Connection, group_id: str, now: datetime) -> None:
    """Adopt the newest legacy per-user snapshot once, then let legacy rows expire by TTL."""
    target_scope = f'group:{group_id}'
    migrated = con.execute(
        'SELECT 1 FROM possible_scene_scope_migration WHERE scope = ?',
        (target_scope,),
    ).fetchone()
    if migrated:
        return

    target_exists = con.execute(
        'SELECT 1 FROM possible_scene WHERE scope = ? LIMIT 1',
        (target_scope,),
    ).fetchone()
    if not target_exists:
        legacy_prefix = f'{target_scope}:user:'
        legacy_scopes = [
            (str(row[0]), str(row[1] or ''))
            for row in con.execute('SELECT scope, MAX(updated_at) FROM possible_scene GROUP BY scope').fetchall()
            if str(row[0]).startswith(legacy_prefix)
        ]
        if legacy_scopes:
            source_scope = max(legacy_scopes, key=lambda item: (item[1], item[0]))[0]
            rows = con.execute(
                'SELECT number, text, confidence, created_at, updated_at, expires_at, source_message_id FROM possible_scene WHERE scope = ? ORDER BY number',
                (source_scope,),
            ).fetchall()
            con.executemany(
                'INSERT OR IGNORE INTO possible_scene(scope, number, text, confidence, created_at, updated_at, expires_at, source_message_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                [(target_scope, *row) for row in rows],
            )
    con.execute(
        'INSERT OR IGNORE INTO possible_scene_scope_migration(scope, migrated_at) VALUES (?, ?)',
        (target_scope, now.isoformat()),
    )


def _expire_possible_scenes(con: sqlite3.Connection, now: datetime) -> None:
    expired_scopes = [
        str(row[0])
        for row in con.execute('SELECT DISTINCT scope FROM possible_scene WHERE expires_at <= ?', (now.isoformat(),)).fetchall()
    ]
    con.execute('DELETE FROM possible_scene WHERE expires_at <= ?', (now.isoformat(),))
    for scope in expired_scopes:
        rows = con.execute(
            'SELECT text, confidence, created_at, updated_at, expires_at, source_message_id FROM possible_scene WHERE scope = ? ORDER BY number',
            (scope,),
        ).fetchall()
        con.execute('DELETE FROM possible_scene WHERE scope = ?', (scope,))
        for number, row in enumerate(rows, 1):
            con.execute(
                'INSERT INTO possible_scene(scope, number, text, confidence, created_at, updated_at, expires_at, source_message_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (scope, number, row[0], row[1], row[2], row[3], row[4], row[5]),
            )


def _normalize_scene_update(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    try:
        number = int(value.get('number'))
        confidence = float(value.get('confidence'))
    except (TypeError, ValueError):
        return None
    if number < 1 or number > POSSIBLE_SCENE_LIMIT:
        return None
    text = _clean_scene_text(value.get('text') if 'text' in value else value.get('scene'))
    return {'number': number, 'text': text, 'confidence': max(0.0, min(1.0, confidence))}


def _normalize_possible_scene_list(value: Any) -> list[dict[str, Any]]:
    rows = value if isinstance(value, list) else []
    out: list[dict[str, Any]] = []
    for raw in rows[:POSSIBLE_SCENE_LIMIT]:
        normalized = _normalize_scene_update(raw)
        if normalized and normalized['text']:
            out.append(normalized)
    return out


def _clean_scene_text(value: Any) -> str:
    text = _clean_text(value)
    return text[:MAX_POSSIBLE_SCENE_TEXT_CHARS]


def render_l1_packet(packet: dict[str, Any], *, recall_query: str = '') -> str:
    user_entries = packet.get('user_recent_context') if isinstance(packet.get('user_recent_context'), list) else []
    group_entries = packet.get('group_recent_context') if isinstance(packet.get('group_recent_context'), list) else []
    segments = packet.get('l1_segments') if isinstance(packet.get('l1_segments'), dict) else build_l1_segments(_sorted_entries([*user_entries, *group_entries]))
    inject_entries = segments.get('inject_messages') if isinstance(segments.get('inject_messages'), list) else []
    current_user_id = str(packet.get('user_id') or '')
    is_group = bool(str(packet.get('group_id') or ''))
    lines = ['【L1候选调试】']
    lines.append('近期群聊记录:' if is_group else '近期对话记录:')
    if inject_entries:
        lines.append('← 较早')
        for entry in inject_entries:
            lines.append(_render_l1_inject_entry(entry, current_user_id=current_user_id))
        lines.append('较新 →')
    else:
        lines.append('- 无')
    return '\n'.join(lines).strip()


def build_l1_segments(
    entries: list[dict[str, str]],
    *,
    segment_1_length: int = DEFAULT_L1_SEGMENT_1_LENGTH,
    segment_3_length: int = DEFAULT_L1_SEGMENT_3_LENGTH,
    inject_queue_length: int = DEFAULT_L1_INJECT_QUEUE_LENGTH,
) -> dict[str, Any]:
    rows = _sorted_entries(entries)
    inject_count = max(1, int(inject_queue_length or DEFAULT_L1_INJECT_QUEUE_LENGTH))
    segment_1_count = max(1, int(segment_1_length or DEFAULT_L1_SEGMENT_1_LENGTH))
    segment_3_count = max(0, int(segment_3_length or DEFAULT_L1_SEGMENT_3_LENGTH))
    inject_messages = rows[-inject_count:]
    older = rows[:-len(inject_messages)] if inject_messages else rows
    segment_1 = inject_messages[-segment_1_count:]
    segment_2 = inject_messages[:-segment_1_count] if len(inject_messages) > segment_1_count else []
    segment_3 = older[-segment_3_count:] if segment_3_count else []
    return {
        'schema_version': 'qqma_l1_segmented_fifo_v1',
        'segment_1_latest': segment_1,
        'segment_2_main': segment_2,
        'segment_3_auxiliary': segment_3,
        'inject_messages': [*segment_2, *segment_1],
        'all_messages': [*segment_3, *segment_2, *segment_1],
        'limits': {
            'segment_1_length': segment_1_count,
            'segment_3_length': segment_3_count,
            'inject_queue_length': inject_count,
        },
    }


def select_l1_prompt_messages(
    entries: list[dict[str, Any]],
    *,
    current_text: str,
    current_user_id: str,
    current_group_id: str,
) -> list[dict[str, Any]]:
    rows = _sorted_entries([entry for entry in entries if isinstance(entry, dict)])
    current_terms = _query_terms(current_text)
    followup = _has_followup_marker(current_text)
    reference_time = _reference_time(rows)
    selected_user: list[dict[str, Any]] = []
    group_recent: list[dict[str, Any]] = []
    today_group: list[dict[str, Any]] = []
    for entry in rows:
        source = str(entry.get('source') or '')
        entry_group_id = str(entry.get('group_id') or '')
        if source == 'group_memory_today_nomic':
            if not current_group_id or entry_group_id != current_group_id:
                continue
            item = dict(entry)
            item['l1_score'] = max(0.40, min(0.99, float(item.get('nomic_score') or item.get('score') or 0.0)))
            item['l1_bucket'] = 'group_memory_today_nomic'
            today_group.append(item)
            continue
        if source == 'group_recent_context':
            if current_group_id and entry_group_id and entry_group_id != current_group_id:
                continue
            item = dict(entry)
            age_seconds = _age_seconds(entry.get('ts'), reference_time=reference_time)
            if age_seconds > GROUP_RECENT_TTL_SECONDS:
                continue
            item['age_seconds'] = int(age_seconds)
            item['age_minutes'] = round(age_seconds / 60.0, 1)
            item['l1_score'] = 0.55
            item['l1_bucket'] = 'group_recent_window'
            group_recent.append(item)
            continue
        scored = _score_user_recent_entry(
            entry,
            current_terms=current_terms,
            followup=followup,
            reference_time=reference_time,
            current_user_id=current_user_id,
            current_group_id=current_group_id,
        )
        if scored:
            selected_user.append(scored)
    group_recent = group_recent[-DEFAULT_L1_GROUP_PROMPT_LIMIT:]
    today_group = sorted(today_group, key=lambda item: (float(item.get('l1_score') or 0.0), str(item.get('ts') or '')), reverse=True)[:4]
    group_keys = {_l1_entry_key(item) for item in [*group_recent, *today_group]}
    selected_user = [item for item in selected_user if _l1_entry_key(item) not in group_keys]
    selected_user.sort(key=lambda item: (float(item.get('l1_score') or 0.0), str(item.get('ts') or '')), reverse=True)
    merged = [*selected_user[:DEFAULT_L1_USER_PROMPT_LIMIT], *group_recent, *today_group]
    merged.sort(key=lambda item: str(item.get('ts') or ''))
    return merged


def _score_user_recent_entry(
    entry: dict[str, Any],
    *,
    current_terms: set[str],
    followup: bool,
    reference_time: datetime,
    current_user_id: str,
    current_group_id: str,
) -> dict[str, Any] | None:
    text = str(entry.get('text') or '')
    if not text:
        return None
    age_seconds = _age_seconds(entry.get('ts'), reference_time=reference_time)
    source = str(entry.get('source') or '')
    role = str(entry.get('role') or '').lower()
    entry_user_id = str(entry.get('user_id') or '')
    same_user = bool(current_user_id and entry_user_id == current_user_id)
    overlap = current_terms & _query_terms(text)
    is_assistant = role == 'assistant'
    item = dict(entry)
    item['age_seconds'] = int(age_seconds)
    item['age_minutes'] = round(age_seconds / 60.0, 1)
    item['l1_overlap_terms'] = sorted(overlap)[:8]
    if source != 'user_recent_context':
        return None
    if bool(entry.get('instruction_interaction')) and same_user:
        item['l1_score'] = 0.99
        item['l1_bucket'] = 'instruction_interaction_unread'
        return item
    if is_assistant and not (followup and age_seconds <= ASSISTANT_RECENT_TTL_SECONDS and overlap):
        return None
    if age_seconds <= USER_RECENT_TTL_SECONDS:
        if same_user or overlap:
            item['l1_score'] = 0.70 + min(0.20, len(overlap) * 0.05) - min(0.20, age_seconds / USER_RECENT_TTL_SECONDS * 0.20)
            item['l1_bucket'] = 'turn_thread'
            return item
    return None


def _l1_entry_key(item: dict[str, Any]) -> tuple[str, str, str]:
    message_id = str(item.get('message_id') or '')
    if message_id:
        return str(item.get('user_id') or ''), message_id, ''
    text = _norm(str(item.get('text') or ''))
    return str(item.get('user_id') or ''), '', text


def _normalize_entries(
    entries: Any,
    *,
    current_text_norm: str,
    current_user_id: str,
    current_group_id: str,
    source: str,
) -> list[dict[str, Any]]:
    rows = entries if isinstance(entries, list) else []
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str, str]] = set()
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        if raw.get('qqma_prompt_injected_at'):
            continue
        source_facts = _clean_source_facts(raw.get('source_facts'), message_id=prompt_message_id(raw.get('message_id')))
        text = clean_recent_context_prompt_text(raw.get('text'))
        image_refs = _image_refs_prompt_text(source_facts)
        if image_refs:
            text = RECENT_CONTEXT_IMAGE_DISPLAY_RE.sub(' ', text)
            text = f'{text} {image_refs}'.strip()
        else:
            text = ' '.join(RECENT_CONTEXT_IMAGE_DISPLAY_RE.sub(' ', text).split())
        if not text or _norm(text) == current_text_norm:
            continue
        role = str(raw.get('role') or '').strip().lower()[:20]
        uid = _safe_id(raw.get('user_id')) or current_user_id
        raw_scope = str(raw.get('scope') or '').strip().lower()
        if source == 'user_recent_context' and raw_scope == 'private':
            gid = ''
        else:
            gid = _safe_id(raw.get('group_id')) or (current_group_id if source in {'group_recent_context', 'group_memory_today_nomic'} else '')
        mid = prompt_message_id(raw.get('message_id'))
        key = (role, uid, gid, mid, _norm(text))
        if key in seen:
            continue
        seen.add(key)
        normalized = {
            'source': source,
            'ts': str(raw.get('ts') or '')[:40],
            'role': role or 'user',
            'user_id': uid,
            'user_name': _clean_identity(raw.get('user_name')),
            'nickname': _clean_identity(raw.get('nickname')),
            'display_name': _clean_identity(raw.get('display_name')),
            'sender_card': _clean_identity(raw.get('sender_card')),
            'aliases': _clean_aliases(raw.get('aliases')),
            'group_id': gid,
            'message_id': mid,
            'text': text,
            **({'instruction_interaction': True} if raw.get('instruction_interaction') is True else {}),
            **({'candidate_source': 'group_memory_today_nomic', 'day': str(raw.get('day') or ''), 'score': raw.get('score'), 'nomic_score': raw.get('nomic_score'), 'recall_path': 'group_memory_today_nomic'} if source == 'group_memory_today_nomic' and str(raw.get('candidate_source') or '') == 'group_memory_today_nomic' else {}),
        }
        if source_facts:
            normalized['source_facts'] = source_facts
        out.append(normalized)
    return out


def _render_entry(entry: dict[str, Any], *, include_user_id: bool, include_group_id: bool) -> str:
    role = str(entry.get('role') or 'user')
    uid = str(entry.get('user_id') or '')
    gid = str(entry.get('group_id') or '')
    mid = str(entry.get('message_id') or '')
    text = str(entry.get('text') or '')
    meta = '; '.join(item for item in (
        f'role={role}',
        f'user_id={uid}' if include_user_id and uid else '',
        f'user_name={_display_user_name(entry)}' if _display_user_name(entry) else '',
        f'group_id={gid}' if include_group_id and gid else '',
        f'message_id={mid}' if mid else '',
    ) if item)
    return f'- {meta}: {text}'


def _render_l1_inject_entry(entry: dict[str, Any], *, current_user_id: str) -> str:
    include_user_id = bool(str(entry.get('group_id') or ''))
    return _render_entry(entry, include_user_id=include_user_id, include_group_id=False)


def _sorted_entries(entries: list[dict[str, str]]) -> list[dict[str, str]]:
    return sorted(
        [entry for entry in entries if isinstance(entry, dict)],
        key=lambda entry: (
            str(entry.get('ts') or ''),
            str(entry.get('message_id') or ''),
            str(entry.get('user_id') or ''),
            str(entry.get('text') or ''),
        ),
    )


def _reference_time(entries: list[dict[str, Any]]) -> datetime:
    return datetime.now(timezone.utc)


def _age_seconds(value: Any, *, reference_time: datetime) -> float:
    parsed = _parse_ts(value)
    if parsed is None:
        return 10**9
    return max(0.0, (reference_time - parsed).total_seconds())


def _parse_ts(value: Any) -> datetime | None:
    text = str(value or '').strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except Exception:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _has_followup_marker(text: str) -> bool:
    compact = re.sub(r'\s+', '', str(text or '').lower())
    return any(term in compact for term in FOLLOWUP_TERMS)


def _query_terms(text: str) -> set[str]:
    terms: set[str] = set()
    lowered = str(text or '').lower()
    for chunk in re.findall(r'[a-z0-9_+-]+|[\u4e00-\u9fff]+', lowered):
        if re.fullmatch(r'[a-z0-9_+-]+', chunk):
            token = chunk.strip('-+_')
            if len(token) >= 2 and token not in WEAK_QUERY_TERMS:
                terms.add(token)
            continue
        if len(chunk) <= 2:
            if chunk not in WEAK_QUERY_TERMS:
                terms.add(chunk)
            continue
        for idx in range(len(chunk) - 1):
            token = chunk[idx:idx + 2]
            if token not in WEAK_QUERY_TERMS:
                terms.add(token)
    return terms


def _safe_id(value: Any) -> str:
    return ''.join(ch for ch in str(value or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64]


def _clean_text(value: Any) -> str:
    text = ' '.join(str(value or '').split())
    text = _redact_paths(text)
    for marker, replacement in RESERVED_PROMPT_MARKERS.items():
        text = text.replace(marker, replacement)
    return text[:MAX_ENTRY_TEXT_CHARS]


def clean_recent_context_prompt_text(value: Any) -> str:
    text = RECENT_CONTEXT_IMAGE_REF_RE.sub(lambda match: f'[图片 media_ref={match.group(1)}]', _clean_text(value))
    return ' '.join(text.split())[:MAX_ENTRY_TEXT_CHARS]


def _image_refs_prompt_text(source_facts: list[dict[str, Any]]) -> str:
    refs: list[str] = []
    for item in source_facts[:4]:
        media_ref = _clean_identity(item.get('media_ref'))
        source_message_id = prompt_message_id(item.get('source_message_id'))
        if not media_ref and source_message_id:
            media_ref = f"qq_image:{source_message_id}:{int(item.get('index') or 0)}"
        if not media_ref:
            continue
        suffix = f' source_message_id={source_message_id}' if source_message_id else ''
        refs.append(f'[图片 media_ref={media_ref}{suffix}]')
    return ' '.join(refs)


def _clean_identity(value: Any) -> str:
    text = ' '.join(str(value or '').split())
    text = _redact_paths(text)
    return text[:80]


def _clean_aliases(value: Any) -> list[str]:
    aliases = value if isinstance(value, list) else []
    out: list[str] = []
    seen: set[str] = set()
    for item in aliases:
        text = _clean_identity(item)
        key = text.lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out[:8]


def _clean_source_facts(value: Any, *, message_id: str = '') -> list[dict[str, Any]]:
    rows = value if isinstance(value, list) else []
    out: list[dict[str, Any]] = []
    mid = prompt_message_id(message_id)
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        if str(raw.get('type') or '').strip() != 'qq_chat_image_path':
            continue
        path = str(raw.get('path') or '').strip()
        if not path:
            continue
        item = {
            'type': 'qq_chat_image_path',
            'index': int(raw.get('index') or 0),
            'path': path,
            'name': _clean_identity(raw.get('name')),
            'mimeType': _clean_identity(raw.get('mimeType') or raw.get('mime_type')),
            'mime_type': _clean_identity(raw.get('mime_type') or raw.get('mimeType')),
            'source': _clean_identity(raw.get('source')),
            'image_context': _clean_identity(raw.get('image_context') or 'group_context_memory'),
            'is_quoted_image': bool(raw.get('is_quoted_image', False)),
            'is_forward_record_image': bool(raw.get('is_forward_record_image', False)),
            'recent_context_scope': _clean_identity(raw.get('recent_context_scope') or ''),
        }
        source_mid = prompt_message_id(raw.get('source_message_id')) or mid
        if source_mid:
            item['source_message_id'] = source_mid
            item['media_ref'] = _clean_identity(raw.get('media_ref') or f"qq_image:{source_mid}:{item['index']}")
        out.append(item)
        if len(out) >= 4:
            break
    return out


def resolve_user_qq_nickname(user_id: Any, group_id: Any = '') -> str:
    """Resolve the user's own QQ nickname from user_profile_v2, not a group card."""
    uid = _safe_id(user_id)
    if not uid:
        return ''
    try:
        profile_path = get_qqmanager_memory_root() / 'user_profile_v2' / f'{uid}.json'
        if not profile_path.exists():
            return ''
        data = json.loads(profile_path.read_text(encoding='utf-8'))
    except Exception:
        return ''
    if not isinstance(data, dict):
        return ''
    runtime_profile = data.get('runtime_profile') if isinstance(data.get('runtime_profile'), dict) else {}
    candidates = [str(runtime_profile.get('display_name') or ''), str(data.get('display_name') or '')]
    gid = _safe_id(group_id)
    groups_seen = runtime_profile.get('groups_seen') if isinstance(runtime_profile.get('groups_seen'), dict) else {}
    if not gid or not isinstance(groups_seen.get(gid), dict):
        groups_seen = data.get('groups_seen') if isinstance(data.get('groups_seen'), dict) else {}
    if gid and isinstance(groups_seen.get(gid), dict):
        candidates.append(str(groups_seen[gid].get('display_name') or ''))
    history = runtime_profile.get('nickname_history') if isinstance(runtime_profile.get('nickname_history'), list) else data.get('nickname_history') if isinstance(data.get('nickname_history'), list) else []
    if history:
        candidates.append(str(history[-1]))
    for value in candidates:
        text = _clean_identity(value)
        if text and text != uid:
            return text[:80]
    return ''


def _display_user_name(entry: dict[str, Any]) -> str:
    for key in ('nickname', 'display_name', 'user_name', 'sender_card'):
        value = _clean_identity(entry.get(key))
        if value:
            return value
    uid = str(entry.get('user_id') or '').strip()
    gid = str(entry.get('group_id') or '').strip()
    if uid:
        return resolve_user_qq_nickname(uid, gid)
    return ''


def _norm(value: Any) -> str:
    text = ' '.join(str(value or '').split()).lower()
    return text.strip(' \t\r\n。！？!?.,，、；;：:')


def _redact_paths(text: str) -> str:
    value = str(text or '')
    value = re.sub(r'(?i)(?:[A-Z]:\\|/home/)[^\s，,;；)）\]}]+', '[path_redacted]', value)
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description='Build QQMA memory v2 L1 packet.')
    parser.add_argument('--user-id', required=True)
    parser.add_argument('--group-id', default='')
    parser.add_argument('--current-text', default='')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    packet = build_l1_packet(user_id=args.user_id, group_id=args.group_id, current_text=args.current_text)
    print(json.dumps(packet, ensure_ascii=False, indent=2) if args.json else render_l1_packet(packet))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
