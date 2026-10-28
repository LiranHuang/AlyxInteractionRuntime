"""Memory plugin index for forwarded-message incidents."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from qq_agent_service.app.config_service import get_qqmanager_memory_root
from qq_agent_service.app.message_ids import prompt_message_id
from qq_agent_service.app.qqma_memory_v2.user_memory import has_sensitive_memory_text, load_user_memory

SCHEMA_VERSION = 'qqma_forward_incident_v1'
MAX_STORED_PREVIEW_CHARS = 1200
MAX_PROMPT_PREVIEW_CHARS = 420
FORWARD_MARKERS = ('合并转发聊天记录', '合并转发聊天记录卡片')

def forward_incident_db_path() -> Path:
    return get_qqmanager_memory_root() / 'forward_incidents.sqlite3'


def _safe_id(value: Any) -> str:
    return ''.join(ch for ch in str(value or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64]


def _clean_text(value: Any, limit: int) -> str:
    text = ' '.join(str(value or '').split())
    if not text or has_sensitive_memory_text(text):
        return ''
    return text[:max(1, int(limit))]


def _is_forward_text(value: Any) -> bool:
    text = str(value or '')
    return any(marker in text for marker in FORWARD_MARKERS)


def _connect(path: Path | None = None) -> sqlite3.Connection:
    target = path or forward_incident_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(target))
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('''
        CREATE TABLE IF NOT EXISTS forward_incidents (
            event_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            group_id TEXT NOT NULL,
            message_id TEXT NOT NULL DEFAULT '',
            observed_at TEXT NOT NULL,
            forward_ids_json TEXT NOT NULL DEFAULT '[]',
            content_preview TEXT NOT NULL DEFAULT '',
            content_hash TEXT NOT NULL,
            content_chars INTEGER NOT NULL DEFAULT 0,
            provenance_status TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    ''')
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_forward_incident_message ON forward_incidents(user_id, group_id, message_id) WHERE message_id != ''")
    con.execute('CREATE INDEX IF NOT EXISTS idx_forward_incident_subject_time ON forward_incidents(user_id, group_id, observed_at DESC)')
    con.execute('CREATE TABLE IF NOT EXISTS meta_forward_incident(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
    con.execute('INSERT OR REPLACE INTO meta_forward_incident(key, value) VALUES (?, ?)', ('schema_version', SCHEMA_VERSION))
    return con


def _forward_identity_from_text(value: Any) -> str:
    match = re.search(r'\[合并转发聊天记录卡片:id=([^]\s]+)\]', str(value or ''))
    return str(match.group(1) if match else '').strip()[:256]


def _event_id(*, user_id: str, group_id: str, message_id: str, observed_at: str, content_hash: str, forward_identity: str = '') -> str:
    source_identity = str(message_id or '').strip() or (f'forward:{forward_identity}' if forward_identity else '')
    stable = '|'.join((user_id, group_id, source_identity, '' if source_identity else observed_at, '' if source_identity else content_hash))
    return 'fwd_' + hashlib.sha256(stable.encode('utf-8')).hexdigest()[:24]


def _prompt_preview(value: Any) -> str:
    text = _clean_text(value, MAX_STORED_PREVIEW_CHARS)
    text = re.sub(r'^\[合并转发聊天记录卡片:id=[^]]+\]\s*', '', text)
    text = re.sub(r'^【合并转发聊天记录内容】[^\s]+\s*', '', text)
    return text[:MAX_PROMPT_PREVIEW_CHARS]


def record_forward_incident(
    *,
    user_id: Any,
    group_id: Any,
    message_id: Any,
    text: Any,
    forward_ids: Iterable[Any] | None = None,
    observed_at: str = '',
    db_path: Path | None = None,
) -> dict[str, Any]:
    uid = _safe_id(user_id)
    gid = _safe_id(group_id)
    mid = prompt_message_id(message_id)
    clean = _clean_text(text, MAX_STORED_PREVIEW_CHARS)
    if not uid or not gid or not clean or not _is_forward_text(clean):
        return {'recorded': False, 'reason': 'invalid_or_not_forward'}
    timestamp = str(observed_at or datetime.now().astimezone().isoformat(timespec='seconds')).strip()
    digest = hashlib.sha256(clean.encode('utf-8')).hexdigest()
    ids = list(dict.fromkeys(str(value or '').strip() for value in (forward_ids or []) if str(value or '').strip()))[:32]
    forward_identity = ids[0] if ids else _forward_identity_from_text(clean)
    event_id = _event_id(user_id=uid, group_id=gid, message_id=mid, observed_at=timestamp, content_hash=digest, forward_identity=forward_identity)
    status = 'verified_message_id' if mid else 'legacy_unverified'
    con = _connect(db_path)
    try:
        existing = con.execute(
            "SELECT event_id, content_chars FROM forward_incidents WHERE event_id = ? OR (user_id = ? AND group_id = ? AND message_id = ? AND message_id != '') LIMIT 1",
            (event_id, uid, gid, mid),
        ).fetchone()
        now = datetime.now().astimezone().isoformat(timespec='seconds')
        if existing is not None:
            if len(clean) >= int(existing['content_chars'] or 0):
                con.execute(
                    '''UPDATE forward_incidents SET observed_at=?, forward_ids_json=?, content_preview=?, content_hash=?, content_chars=?, provenance_status=?, updated_at=? WHERE event_id=?''',
                    (timestamp, json.dumps(ids, ensure_ascii=False), clean, digest, len(clean), status, now, str(existing['event_id'])),
                )
            con.commit()
            return {'recorded': True, 'updated': True, 'event_id': str(existing['event_id']), 'message_id': mid}
        con.execute(
            '''INSERT OR IGNORE INTO forward_incidents(event_id,user_id,group_id,message_id,observed_at,forward_ids_json,content_preview,content_hash,content_chars,provenance_status,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
            (event_id, uid, gid, mid, timestamp, json.dumps(ids, ensure_ascii=False), clean, digest, len(clean), status, now),
        )
        con.commit()
        return {'recorded': True, 'updated': False, 'event_id': event_id, 'message_id': mid}
    finally:
        con.close()


def _query_terms(query: str) -> set[str]:
    raw = str(query or '').lower()
    terms = set(re.findall(r'[a-z0-9_]+|[\u4e00-\u9fff]{1,4}', raw))
    if any(marker in raw for marker in ('低俗', '色情', '成人', '黄段子', '开车', '下流')):
        terms.update({'低俗', '色情', '成人', '性', '黄', '小矮人', '玩笑'})
    if '转发' in raw:
        terms.update({'转发', '合并转发', '聊天记录'})
    return {term for term in terms if term}


def _candidate_score(text: str, terms: set[str], timestamp: str) -> tuple[int, str]:
    lowered = str(text or '').lower()
    return (sum(1 for term in terms if term in lowered), str(timestamp or ''))


def recall_forward_incidents(
    *,
    user_id: Any,
    group_id: Any,
    query: str = '',
    limit: int = 8,
    db_path: Path | None = None,
    include_legacy_user_memory: bool = True,
) -> list[dict[str, Any]]:
    uid, gid = _safe_id(user_id), _safe_id(group_id)
    if not uid or not gid:
        return []
    rows: list[dict[str, Any]] = []
    target = db_path or forward_incident_db_path()
    if target.exists():
        con = _connect(target)
        try:
            rows.extend(dict(row) for row in con.execute(
                'SELECT * FROM forward_incidents WHERE user_id=? AND group_id=? ORDER BY observed_at DESC LIMIT 120',
                (uid, gid),
            ).fetchall())
        finally:
            con.close()
    if include_legacy_user_memory:
        for entry in load_user_memory(uid):
            if _safe_id(entry.group_id) != gid or not _is_forward_text(entry.text):
                continue
            clean = _clean_text(entry.text, MAX_STORED_PREVIEW_CHARS)
            digest = hashlib.sha256(clean.encode('utf-8')).hexdigest()
            mid = prompt_message_id(entry.message_id)
            rows.append({
                'event_id': _event_id(user_id=uid, group_id=gid, message_id=mid, observed_at=entry.timestamp, content_hash=digest, forward_identity=_forward_identity_from_text(clean)),
                'user_id': uid,
                'group_id': gid,
                'message_id': mid,
                'observed_at': entry.timestamp,
                'forward_ids_json': '[]',
                'content_preview': clean,
                'content_hash': digest,
                'content_chars': len(clean),
                'provenance_status': 'verified_message_id' if mid else 'legacy_unverified',
                'source': 'user_memory_legacy',
            })
    deduped: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = (
            str(row.get('message_id') or '').strip()
            or _forward_identity_from_text(row.get('content_preview'))
            or str(row.get('event_id') or '').strip()
            or str(row.get('content_hash') or '').strip()
        )
        if not key:
            continue
        old = deduped.get(key)
        if old is None or len(str(row.get('content_preview') or '')) > len(str(old.get('content_preview') or '')):
            deduped[key] = row
    terms = _query_terms(query)
    ranked = sorted(
        deduped.values(),
        key=lambda row: _candidate_score(str(row.get('content_preview') or ''), terms, str(row.get('observed_at') or '')),
        reverse=True,
    )
    out: list[dict[str, Any]] = []
    for row in ranked[:max(1, min(20, int(limit or 8)))]:
        preview = _prompt_preview(row.get('content_preview'))
        if not preview:
            continue
        out.append({
            'content': f'该用户转发了一条合并聊天记录；外层转发内容摘录：{preview}',
            'subject_user_id': uid,
            'group_id': gid,
            'message_id': str(row.get('message_id') or ''),
            'observed_at': str(row.get('observed_at') or ''),
            'source': 'forward_incident_history',
            'provenance_status': str(row.get('provenance_status') or 'legacy_unverified'),
            'confidence': 0.90 if row.get('message_id') else 0.55,
        })
    return out


def is_forward_incident_history_query(text: Any) -> bool:
    raw = str(text or '').lower()
    return '转发' in raw and any(marker in raw for marker in ('历史', '几次', '多次', '以前', '曾经', '记录', '印象', '低俗', '内容'))
