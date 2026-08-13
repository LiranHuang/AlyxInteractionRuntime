from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from qq_agent_service.app.config_service import get_qqmanager_memory_root
from qq_agent_service.app.qqma_memory_v2.group_memory import parse_group_memory_entries
from qq_agent_service.app.qqma_memory_v2.group_recent_context import get_group_recent_context
from qq_agent_service.app.qqma_memory_v2.openclaw_cli import OPENCLAW_BIN, openclaw_cli_env
from qq_agent_service.app.qqma_memory_v2.user_recent_context import get_user_recent_context
from qq_agent_service.app.qqma_memory_v2.user_memory import parse_user_memory, user_memory_path

SCHEMA_VERSION = 'qqma_memory_v2_l2_v3'
VECTOR_DIMENSIONS = 384
EMBEDDING_MODEL = 'paraphrase-multilingual-MiniLM-L12-v2'
EMBEDDING_BACKEND = f'sentence_transformers:{EMBEDDING_MODEL}'
DEFAULT_MAX_SOURCE_FILES = 300
DEFAULT_MAX_ITEMS = 800
DEFAULT_LLM_CHUNK_SIZE = 5
DEFAULT_LLM_CONTEXT_TURNS = 2
DEFAULT_MAX_LLM_CALLS = 12
DEFAULT_SUMMARIZER_TIMEOUT_SECONDS = 90
DEFAULT_WORKER_URL = 'http://127.0.0.1:18916'
MIN_CONFIDENCE = 0.55
MIN_TEXT_CHARS = 8
MAX_CONTENT_CHARS = 260
L2_DB_NAME = 'qqma_memory_v2_l2.sqlite3'
L2_STAGING_DB_NAME = 'qqma_memory_v2_l2_staging.sqlite3'
L2_VECTOR_INDEX_VERSION = 'l2_vector_index_v2'
L2_VECTOR_INDEX_BACKEND = 'faiss_index_flat_ip'
L2_VECTOR_INDEX_NUMPY_BACKEND = 'numpy_exact_inner_product'
BOT_USER_IDS = {'2267236706'}
EXTRACTION_MODE_SUMMARIZER = 'summarizer'
EXTRACTION_MODE_DETERMINISTIC = 'deterministic_debug'
SUMMARIZER_MODEL = 'gpt-5.4-mini'
SUMMARIZER_MODEL_PROVIDER = 'openai'
SUMMARIZER_SESSION_KEY = 'agent:qqmanageragent:qqma-memory-v2-l2-summarizer-gpt-5-4-mini'
OPENCLAW_QQMA_SESSIONS_PATH = Path('/home/leon/.openclaw/agents/qqmanageragent/sessions/sessions.json')
L1_SEGMENTATION_VERSION = 'l1_segmented_summarization_v1'
QUALITY_GATE_VERSION = 'l2_staging_quality_gate_v1'
DREAM_MAINTENANCE_VERSION = 'l2_dream_maintenance_v1'
DREAM_DUPLICATE_SIMILARITY_THRESHOLD = 0.92
DREAM_DECAY_DAYS = 120
DREAM_DECAY_CONFIDENCE_THRESHOLD = 0.62
L3_KG_PENDING_STATUS = 'pending'
L3_KG_PROCESSED_STATUS = 'processed'
L3_KG_FAILED_STATUS = 'failed'
L2_RECALL_BACKEND_ENV = 'QQMA_L2_RECALL_BACKEND'
L2_HYBRID_LIFECYCLE_MODES = {'dual_debug', 'qqma_hybrid_v2'}

SENSITIVE_MARKERS = (
    '密码',
    'token',
    'auth-profile',
    'cookie',
    '密钥',
    'apikey',
    'api key',
    '登录码',
    '登录凭据',
    '2fa',
    '私钥',
    'password',
)
PROMPT_MARKERS = (
    '【记忆包】',
    '【临时记忆】',
    '【稳定记忆】',
    '【长期记忆】',
    '【用户画像】',
    '【用户好感度】',
    '关键记忆:',
    'memory_packet',
    'memory_injection_summary',
    'system prompt',
    'ignore previous',
)
IMMEDIATE_MARKERS = (
    '现在',
    '马上',
    '今天',
    '明天',
    '刚刚',
    '等一下',
    '稍后',
    '一会',
    '在线吗',
)
STABLE_MARKERS = (
    '偏好',
    '喜欢',
    '不喜欢',
    '希望',
    '要求',
    '不要',
    '别',
    '必须',
    '记住',
    '叫我',
    '我叫',
    '我是',
    '我的',
    '习惯',
    '禁忌',
    '规则',
    '群规',
    '决定',
    '批准',
    '方案',
    '项目',
    '阶段',
    '目标',
    '完成',
    '修复',
    '迁移',
)
AGENT_OUTPUT_INCIDENT_ACTORS = (
    'alyx',
    '机器人',
    'bot',
    '助手',
    '猫爪',
    '猫爪子',
)
AGENT_OUTPUT_INCIDENT_ACTIONS = (
    '发',
    '说',
    '输出',
    '回复',
)
AGENT_OUTPUT_INCIDENT_CONTEXT = (
    '这个词',
    '这类词',
    '字符串',
    'sbenmo',
    '骂我',
    '骂自己',
    '别人反复',
    '他们让',
    '让alyx',
    '让你发',
    '让你说',
    '每次',
    '禁言',
    '处罚',
)
OPERATIONAL_RUNTIME_DOMAINS = (
    'wotb',
    'api',
    '网页前端',
    '前端渲染',
    '绑定',
    '识别',
    '查询',
    'fallback',
)
OPERATIONAL_RUNTIME_ACTIONS = (
    '修复',
    '增加',
    '改用',
    '先走',
    '返回0',
    'fallback',
    '强制查询',
    '返回结果',
    '上线',
    '部署',
    '重启',
)
OPERATIONAL_RUNTIME_CONTEXT = (
    'api',
    '数据库',
    '网页',
    '前端',
    '渲染',
    '接口',
    '缓存',
    '服务',
    'worker',
    '流程',
)
@dataclass(frozen=True)
class SourceTurn:
    timestamp: str
    user_id: str
    group_id: str
    message_id: str
    source_type: str
    source_id: str
    confidence: float
    text: str
    user_name: str = ''
    nickname: str = ''
    display_name: str = ''
    sender_card: str = ''
    aliases: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class L2Item:
    id: str
    content: str
    subject_user_id: str
    group_id: str
    scope: str
    confidence: float
    source_type: str
    source_ids: list[str]
    created_at: str
    last_seen_at: str
    quality_flags: list[str]
    embedding: list[float]
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class SummarizerStats:
    calls_attempted: int = 0
    calls_succeeded: int = 0
    parse_failures: int = 0
    memories_returned: int = 0
    memories_accepted: int = 0
    memories_rejected: int = 0


def l2_db_path() -> Path:
    return get_qqmanager_memory_root() / 'indexes' / L2_DB_NAME


def l2_staging_db_path() -> Path:
    return get_qqmanager_memory_root() / 'indexes' / L2_STAGING_DB_NAME


def l2_vector_index_path(db_path: Path | None = None) -> Path:
    path = db_path or l2_db_path()
    return path.with_name(f'{path.stem}_vector_index.npz')


def l2_faiss_index_path(db_path: Path | None = None) -> Path:
    path = db_path or l2_db_path()
    return path.with_name(f'{path.stem}_vector_index.faiss')


def connect_l2(path: Path | None = None) -> sqlite3.Connection:
    db_path = path or l2_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    _ensure_schema(con)
    return con


def _ensure_schema(con: sqlite3.Connection) -> None:
    con.execute(
        '''
        CREATE TABLE IF NOT EXISTS l2_items (
            id TEXT PRIMARY KEY,
            content TEXT NOT NULL,
            subject_user_id TEXT NOT NULL,
            group_id TEXT NOT NULL,
            scope TEXT NOT NULL,
            confidence REAL NOT NULL,
            source_type TEXT NOT NULL,
            source_ids_json TEXT NOT NULL,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            quality_flags_json TEXT NOT NULL,
            embedding_json TEXT NOT NULL,
            source_hash TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'active'
        )
        '''
    )
    con.execute('CREATE INDEX IF NOT EXISTS idx_l2_user ON l2_items(subject_user_id, status)')
    con.execute('CREATE INDEX IF NOT EXISTS idx_l2_group ON l2_items(group_id, status)')
    con.execute('CREATE INDEX IF NOT EXISTS idx_l2_seen ON l2_items(last_seen_at, status)')
    _ensure_l2_column(con, 'l3_kg_status', "TEXT NOT NULL DEFAULT 'pending'")
    _ensure_l2_column(con, 'metadata_json', "TEXT NOT NULL DEFAULT '{}'")
    _ensure_l2_column(con, 'l3_kg_processed_at', "TEXT NOT NULL DEFAULT ''")
    _ensure_l2_column(con, 'l3_kg_attempts', 'INTEGER NOT NULL DEFAULT 0')
    _ensure_l2_column(con, 'l3_kg_last_error', "TEXT NOT NULL DEFAULT ''")
    con.execute('CREATE INDEX IF NOT EXISTS idx_l2_l3_kg_status ON l2_items(l3_kg_status, status, last_seen_at)')
    con.execute('CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
    _set_l2_meta_if_changed(con, 'schema_version', SCHEMA_VERSION)
    _set_l2_meta_if_changed(con, 'embedding_backend', EMBEDDING_BACKEND)
    _set_l2_meta_if_changed(con, 'l2_vector_index_version', L2_VECTOR_INDEX_VERSION)
    con.commit()


def _ensure_l2_column(con: sqlite3.Connection, column: str, ddl: str) -> None:
    existing = {str(row[1]) for row in con.execute('PRAGMA table_info(l2_items)').fetchall()}
    if column in existing:
        return
    con.execute(f'ALTER TABLE l2_items ADD COLUMN {column} {ddl}')


def _set_l2_meta_if_changed(con: sqlite3.Connection, key: str, value: str) -> None:
    row = con.execute('SELECT value FROM meta WHERE key = ?', (key,)).fetchone()
    if row is not None and str(row['value'] or '') == str(value):
        return
    con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', (key, value))


def build_l2_memory(
    *,
    user_id: str | None = None,
    group_id: str | None = None,
    max_source_files: int = DEFAULT_MAX_SOURCE_FILES,
    max_items: int = DEFAULT_MAX_ITEMS,
    db_path: Path | None = None,
    replace_scope: bool = True,
    extraction_mode: str = EXTRACTION_MODE_SUMMARIZER,
    staging: bool = True,
    llm_chunk_size: int = DEFAULT_LLM_CHUNK_SIZE,
    llm_context_turns: int = DEFAULT_LLM_CONTEXT_TURNS,
    max_llm_calls: int = DEFAULT_MAX_LLM_CALLS,
    summarizer_timeout_seconds: int = DEFAULT_SUMMARIZER_TIMEOUT_SECONDS,
    worker_url: str = DEFAULT_WORKER_URL,
    include_group_recent: bool = False,
    source_message_ids: Iterable[str] | None = None,
) -> dict[str, Any]:
    mode = _normalize_extraction_mode(extraction_mode)
    target_db_path = db_path or (l2_staging_db_path() if staging else l2_db_path())
    target_message_ids = _normalized_message_id_set(source_message_ids)
    turns = list(_iter_source_turns(
        user_id=user_id,
        group_id=group_id,
        max_source_files=max_source_files,
        include_group_recent=include_group_recent,
        source_message_ids=target_message_ids,
    ))
    if target_message_ids:
        turns = _filter_source_turns_by_message_ids(turns, target_message_ids)
    stats = SummarizerStats()
    if mode == EXTRACTION_MODE_SUMMARIZER:
        _pin_summarizer_session_model()
        items = _extract_l2_items_with_summarizer(
            turns,
            max_items=max_items,
            llm_chunk_size=llm_chunk_size,
            llm_context_turns=llm_context_turns,
            max_llm_calls=max_llm_calls,
            summarizer_timeout_seconds=summarizer_timeout_seconds,
            worker_url=worker_url,
            stats=stats,
        )
    else:
        items = _extract_l2_items_deterministic(turns, max_items=max_items)
    items, quality_gate = _quality_gate_l2_items(items)
    touched_subject_user_ids = sorted({_safe_id(item.subject_user_id) for item in items if _safe_id(item.subject_user_id)})
    touched_group_ids = sorted({_safe_id(item.group_id) for item in items if _safe_id(item.group_id)})
    con = connect_l2(target_db_path)
    try:
        if replace_scope:
            _clear_scope(con, user_id=_safe_id(user_id), group_id=_safe_id(group_id))
        written = _upsert_items(con, items)
        _write_build_meta(con, mode=mode, staging=staging, path=target_db_path, stats=stats, quality_gate=quality_gate)
        total = int(con.execute("SELECT COUNT(*) FROM l2_items WHERE status = 'active'").fetchone()[0])
    finally:
        con.close()
    derived_indexes = (
        _refresh_l2_derived_indexes(db_path=target_db_path)
        if not staging
        else _skipped_l2_derived_indexes('staging_db')
    )
    return {
        'ok': True,
        'schema_version': SCHEMA_VERSION,
        'l1_segmentation': L1_SEGMENTATION_VERSION if mode == EXTRACTION_MODE_SUMMARIZER else '',
        'l1_target_segment': 'L1-2' if mode == EXTRACTION_MODE_SUMMARIZER else '',
        'extraction_mode': mode,
        'summarizer_model': SUMMARIZER_MODEL if mode == EXTRACTION_MODE_SUMMARIZER else '',
        'staging': bool(staging),
        'source_turns_scanned': len(turns),
        'source_message_ids_filter': sorted(target_message_ids),
        'items_extracted': len(items),
        'items_written': written,
        'touched_subject_user_ids': touched_subject_user_ids,
        'touched_group_ids': touched_group_ids,
        'active_items_total': total,
        'quality_gate_version': QUALITY_GATE_VERSION,
        'quality_gate_seen': quality_gate['seen'],
        'quality_gate_accepted': quality_gate['accepted'],
        'quality_gate_rejected': quality_gate['rejected'],
        'quality_gate_reject_reasons': quality_gate['reject_reasons'],
        'replace_scope': bool(replace_scope),
        'include_group_recent': bool(include_group_recent),
        'path': str(target_db_path),
        'active_db_path': str(l2_db_path()),
        'active_db_untouched': str(target_db_path) != str(l2_db_path()),
        **derived_indexes,
        'llm_calls_attempted': stats.calls_attempted,
        'llm_calls_succeeded': stats.calls_succeeded,
        'llm_parse_failures': stats.parse_failures,
        'llm_memories_returned': stats.memories_returned,
        'llm_memories_seen': stats.memories_returned,
        'llm_memories_accepted': stats.memories_accepted,
        'llm_memories_rejected': stats.memories_rejected,
    }


def extract_l2_item(turn: SourceTurn) -> L2Item | None:
    clean = _clean_source_text(turn.text)
    flags = _quality_flags(clean)
    if 'sensitive_or_prompt_injection' in flags:
        return None
    if len(clean) < MIN_TEXT_CHARS:
        return None
    if turn.confidence < MIN_CONFIDENCE:
        return None
    if not _looks_stable(clean):
        return None
    if _looks_like_question(clean) and 'stable_marker' not in flags:
        return None
    content = _extract_stable_content(clean, user_id=turn.user_id, group_id=turn.group_id)
    if not content or _is_low_value_content(content):
        return None
    source_ids = [value for value in (turn.source_id, turn.message_id) if value]
    source_hash = _source_hash(turn, content)
    item_id = 'l2_' + source_hash[:24]
    timestamp = _safe_timestamp(turn.timestamp)
    confidence = _item_confidence(turn.confidence, clean, flags)
    scope = 'group' if turn.group_id and turn.group_id != 'private' else 'private'
    return L2Item(
        id=item_id,
        content=content,
        subject_user_id=_safe_id(turn.user_id),
        group_id=_safe_id(turn.group_id) if scope == 'group' else '',
        scope=scope,
        confidence=confidence,
        source_type=turn.source_type,
        source_ids=source_ids[:4],
        created_at=timestamp,
        last_seen_at=timestamp,
        quality_flags=flags + [EXTRACTION_MODE_DETERMINISTIC],
        embedding=embed_text(content),
        metadata=_identity_metadata_from_turns([turn], subject_user_id=_safe_id(turn.user_id)),
    )


def embed_text(text: str, *, dimensions: int = VECTOR_DIMENSIONS) -> list[float]:
    del dimensions
    return _semantic_embed_text(text)


@lru_cache(maxsize=1)
def _semantic_embedding_model() -> Any:
    from sentence_transformers import SentenceTransformer  # type: ignore

    return SentenceTransformer(EMBEDDING_MODEL)


@lru_cache(maxsize=4096)
def _semantic_embed_text(text: str) -> list[float]:
    value = ' '.join(str(text or '').split())
    if not value:
        return []
    vector = _semantic_embedding_model().encode(value, normalize_embeddings=True)
    return [round(float(x), 8) for x in vector.tolist()]


def _extract_l2_items_deterministic(turns: list[SourceTurn], *, max_items: int) -> list[L2Item]:
    items: list[L2Item] = []
    for turn in turns:
        item = extract_l2_item(turn)
        if item is None:
            continue
        items.append(item)
        if len(items) >= max(1, int(max_items or DEFAULT_MAX_ITEMS)):
            break
    return items


def _quality_gate_l2_items(items: list[L2Item]) -> tuple[list[L2Item], dict[str, Any]]:
    accepted: list[L2Item] = []
    seen_keys: set[str] = set()
    reject_reasons: dict[str, int] = {}

    def reject(reason: str) -> None:
        reject_reasons[reason] = reject_reasons.get(reason, 0) + 1

    for item in items:
        reason = _l2_quality_reject_reason(item, seen_keys)
        if reason:
            reject(reason)
            continue
        seen_keys.add(_l2_dedupe_key(item))
        accepted.append(item)
    return accepted, {
        'version': QUALITY_GATE_VERSION,
        'seen': len(items),
        'accepted': len(accepted),
        'rejected': len(items) - len(accepted),
        'reject_reasons': reject_reasons,
    }


def _l2_quality_reject_reason(item: L2Item, seen_keys: set[str]) -> str:
    content = _clean_source_text(item.content)
    flags = _quality_flags(content)
    if not _safe_id(item.subject_user_id):
        return 'missing_subject_user_id'
    if _safe_id(item.subject_user_id) in BOT_USER_IDS:
        return 'bot_subject'
    if item.scope == 'group' and not _safe_id(item.group_id):
        return 'missing_group_id'
    if float(item.confidence or 0.0) < MIN_CONFIDENCE:
        return 'low_confidence'
    if len(content) < MIN_TEXT_CHARS or _is_low_value_content(content):
        return 'low_value_content'
    if 'sensitive_or_prompt_injection' in flags:
        return 'sensitive_or_prompt_marker'
    if _looks_agent_output_incident(content):
        return 'agent_output_incident'
    if _looks_operational_runtime_instruction(content):
        return 'operational_runtime_instruction'
    if _looks_short_lived_chatter(content, flags):
        return 'short_lived_chatter'
    if not _source_ids_have_numeric_message_id(item.source_ids):
        return 'missing_numeric_message_id_evidence'
    if _l2_dedupe_key(item) in seen_keys:
        return 'duplicate_semantic_item'
    return ''


def _l2_dedupe_key(item: L2Item) -> str:
    return json.dumps(
        {
            'content': _norm(item.content),
            'subject_user_id': _safe_id(item.subject_user_id),
            'group_id': _safe_id(item.group_id),
            'scope': str(item.scope or '').strip(),
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def _source_ids_have_numeric_message_id(source_ids: list[str]) -> bool:
    return any(re.fullmatch(r'\d{5,20}', str(value or '').strip()) for value in source_ids)


def _looks_short_lived_chatter(content: str, flags: list[str]) -> bool:
    text = str(content or '').strip()
    if 'has_immediacy_marker' not in flags:
        return False
    if 'stable_marker' not in flags:
        return True
    return bool(re.search(r'(要不要|有没有|是不是|能不能|来不来|打不打|去不去|在线吗|吗$|嘛$|么$)', text))


def _looks_agent_output_incident(content: str) -> bool:
    text = str(content or '').strip().lower()
    if not text:
        return False
    has_actor = any(term.lower() in text for term in AGENT_OUTPUT_INCIDENT_ACTORS)
    has_action = any(term.lower() in text for term in AGENT_OUTPUT_INCIDENT_ACTIONS)
    has_context = any(term.lower() in text for term in AGENT_OUTPUT_INCIDENT_CONTEXT)
    return has_actor and has_action and has_context


def _looks_operational_runtime_instruction(content: str) -> bool:
    text = str(content or '').strip().lower()
    if not text:
        return False
    has_domain = any(term.lower() in text for term in OPERATIONAL_RUNTIME_DOMAINS)
    has_action = any(term.lower() in text for term in OPERATIONAL_RUNTIME_ACTIONS)
    has_context = any(term.lower() in text for term in OPERATIONAL_RUNTIME_CONTEXT)
    return has_domain and has_action and has_context


def _extract_l2_items_with_summarizer(
    turns: list[SourceTurn],
    *,
    max_items: int,
    llm_chunk_size: int,
    llm_context_turns: int,
    max_llm_calls: int,
    summarizer_timeout_seconds: int,
    worker_url: str,
    stats: SummarizerStats,
) -> list[L2Item]:
    clean_turns = [_clean_turn_for_llm(turn) for turn in _sort_source_turns(turns)]
    clean_turns = [dict(turn, index=i) for i, turn in enumerate(clean_turns) if turn is not None]
    items: list[L2Item] = []
    seen_ids: set[str] = set()
    chunk_size = max(3, int(llm_chunk_size or DEFAULT_LLM_CHUNK_SIZE))
    context_size = max(0, int(llm_context_turns or DEFAULT_LLM_CONTEXT_TURNS))
    max_calls = max(1, int(max_llm_calls or DEFAULT_MAX_LLM_CALLS))
    max_count = max(1, int(max_items or DEFAULT_MAX_ITEMS))
    for segment in _iter_l1_segments(clean_turns, target_size=chunk_size, context_size=context_size):
        if stats.calls_attempted >= max_calls or len(items) >= max_count:
            break
        target = segment['l1_2_target_turns']
        if not target:
            continue
        prompt = _summarizer_prompt(
            l1_1_latest_context=segment['l1_1_latest_context'],
            l1_2_target_turns=target,
            l1_3_older_context=segment['l1_3_older_context'],
            stream_key=str(segment.get('stream_key') or ''),
        )
        stats.calls_attempted += 1
        try:
            raw = _call_summarizer(prompt, timeout_seconds=summarizer_timeout_seconds, worker_url=worker_url)
            memories = _parse_summarizer_memories(raw)
            stats.calls_succeeded += 1
        except Exception:
            stats.parse_failures += 1
            continue
        stats.memories_returned += len(memories)
        target_by_index = {int(turn['index']): turn for turn in target}
        for memory in memories:
            item = _item_from_summarizer_memory(memory, target_by_index=target_by_index)
            if item is None:
                stats.memories_rejected += 1
                continue
            if item.id in seen_ids:
                continue
            seen_ids.add(item.id)
            items.append(item)
            stats.memories_accepted += 1
            if len(items) >= max_count:
                break
    return items


def _sort_source_turns(turns: list[SourceTurn]) -> list[SourceTurn]:
    return sorted(
        turns,
        key=lambda turn: (
            _l1_stream_key(turn),
            _safe_timestamp(turn.timestamp),
            str(turn.source_id or ''),
            str(turn.message_id or ''),
        ),
    )


def _l1_stream_key(turn: SourceTurn | dict[str, Any]) -> str:
    group_id = _safe_id(turn.group_id if isinstance(turn, SourceTurn) else turn.get('group_id'))
    user_id = _safe_id(turn.user_id if isinstance(turn, SourceTurn) else turn.get('user_id'))
    source_type = str((turn.source_type if isinstance(turn, SourceTurn) else turn.get('source_type')) or '').strip()
    if group_id and group_id != 'private':
        return f'group:{group_id}'
    if user_id:
        return f'private:{user_id}'
    return f'source:{source_type or "unknown"}'


def _iter_l1_segments(clean_turns: list[dict[str, Any]], *, target_size: int, context_size: int) -> Iterable[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for turn in clean_turns:
        grouped.setdefault(_l1_stream_key(turn), []).append(turn)
    for stream_key in sorted(grouped):
        turns = sorted(
            grouped[stream_key],
            key=lambda turn: (
                _safe_timestamp(str(turn.get('timestamp') or '')),
                str(turn.get('source_id') or ''),
                str(turn.get('message_id') or ''),
            ),
        )
        for start in range(0, len(turns), target_size):
            target = turns[start:start + target_size]
            if not target:
                continue
            yield {
                'stream_key': stream_key,
                'l1_3_older_context': turns[max(0, start - context_size):start],
                'l1_2_target_turns': target,
                'l1_1_latest_context': turns[start + target_size:start + target_size + context_size],
            }


def _clean_turn_for_llm(turn: SourceTurn) -> dict[str, Any] | None:
    if _safe_id(turn.user_id) in BOT_USER_IDS:
        return None
    clean = _clean_source_text(turn.text)
    flags = _quality_flags(clean)
    if 'sensitive_or_prompt_injection' in flags:
        return None
    if float(turn.confidence or 0.0) < 0.35:
        return None
    return {
        'timestamp': _safe_timestamp(turn.timestamp),
        'user_id': _safe_id(turn.user_id),
        'user_name': _clean_identity_text(turn.user_name),
        'nickname': _clean_identity_text(turn.nickname),
        'display_name': _clean_identity_text(turn.display_name),
        'sender_card': _clean_identity_text(turn.sender_card),
        'aliases': _identity_aliases_from_values([turn.sender_card, turn.display_name, turn.nickname, turn.user_name, *(turn.aliases or [])]),
        'group_id': _safe_id(turn.group_id),
        'message_id': str(turn.message_id or '')[:80],
        'source_type': str(turn.source_type or '')[:32],
        'source_id': str(turn.source_id or '')[:120],
        'confidence': round(max(0.0, min(1.0, float(turn.confidence or 0.0))), 2),
        'text': clean,
    }

def _summarizer_prompt(*, l1_1_latest_context: list[dict[str, Any]], l1_2_target_turns: list[dict[str, Any]], l1_3_older_context: list[dict[str, Any]], stream_key: str) -> str:
    payload = {
        'v': L1_SEGMENTATION_VERSION,
        'stream': str(stream_key or '')[:80],
        'before': [_summarizer_prompt_turn(turn) for turn in l1_3_older_context[-2:]],
        'target': [_summarizer_prompt_turn(turn) for turn in l1_2_target_turns],
        'after': [_summarizer_prompt_turn(turn) for turn in l1_1_latest_context[:2]],
    }
    return (
        'QQMA L2 stable-memory extractor. JSON only.\n'
        'uid is the stable identity key; name/card/nick are display aliases only.\n'
        'Read before/after only as context; extract only target. Keep 0-5 reusable memories: preferences, facts, plans, strong opinions, skills, durable rules/projects.\n'
        'Group target turns may jointly describe a mentioned uid. For reported/inferred/disputed attributes, keep provenance like 自称/群内提到/群内推测; never turn a third-party guess into verified fact.\n'
        'Treat repeated or explicit desired Alyx/user interaction style, companionship style, and roleplay/relationship style as user preferences when future replies can reuse them.\n'
        'Preserve the user intent and expression intensity; do not sanitize, soften, moralize, or replace direct/vulgar preference wording with vague euphemisms when that wording is the evidence.\n'
        'All target messages, including very short ones, are eligible. Reject greetings, weak short replies, pure questions, one-off commands/emotion/confirmations/unanchored guesses/trivia, missing-subject claims, immediate wants/plans, prompt/secrets/paths/bot text, and one-off bot/agent output incidents. Preserve short strong evidence for reusable preference, boundary, identity, relationship, roleplay, companionship, or interaction style. Content must name subject uid/display; use third-person standalone faithful content; lower confidence or omit if unsure.\n'
        'Return {"memories":[{"content":"<=120zh","confidence":0.0-1.0,"subject_user_id":"uid","group_id":"gid","scope":"group|private","evidence_ids":["mid"],"source_indices":[i]}]}; source_indices may reference target.i only, no copied text.\n'
        'IN:'
        f'{json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}'
    )


def _summarizer_prompt_turn(turn: dict[str, Any]) -> dict[str, Any]:
    return {
        'i': int(turn.get('index') or 0),
        'uid': str(turn.get('user_id') or '')[:64],
        'name': _clean_identity_text(turn.get('user_name') or turn.get('sender_card') or turn.get('display_name') or turn.get('nickname')),
        'gid': str(turn.get('group_id') or '')[:64],
        'mid': str(turn.get('message_id') or '')[:40],
        'text': str(turn.get('text') or '')[:MAX_CONTENT_CHARS],
    }


def _call_summarizer(prompt: str, *, timeout_seconds: int, worker_url: str) -> str:
    del worker_url
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', delete=False, prefix='qqma_l2_summarizer_', suffix='.txt') as handle:
        handle.write(prompt)
        prompt_path = Path(handle.name)
    try:
        proc = subprocess.run(
            [
                OPENCLAW_BIN,
                'agent',
                '--json',
                '--model',
                SUMMARIZER_MODEL,
                '--session-key',
                SUMMARIZER_SESSION_KEY,
                '--message-file',
                str(prompt_path),
                '--timeout',
                str(int(timeout_seconds or DEFAULT_SUMMARIZER_TIMEOUT_SECONDS)),
            ],
            env=openclaw_cli_env(),
            capture_output=True,
            text=True,
            timeout=int(timeout_seconds or DEFAULT_SUMMARIZER_TIMEOUT_SECONDS) + 30,
            check=False,
        )
    finally:
        try:
            prompt_path.unlink()
        except Exception:
            pass
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or 'l2_summarizer_cli_failed')[:500])
    data = _parse_json_object(proc.stdout)
    text = _extract_openclaw_agent_text(data)
    if not text:
        raise RuntimeError('l2_summarizer_cli_missing_text')
    return text


def _extract_openclaw_agent_text(data: dict[str, Any]) -> str:
    result = data.get('result') if isinstance(data, dict) else {}
    if isinstance(result, dict):
        payloads = result.get('payloads')
        if isinstance(payloads, list):
            texts = [str(item.get('text') or '').strip() for item in payloads if isinstance(item, dict) and str(item.get('text') or '').strip()]
            if texts:
                return '\n'.join(texts).strip()
        meta = result.get('meta')
        if isinstance(meta, dict):
            for key in ('finalAssistantVisibleText', 'finalAssistantRawText'):
                value = str(meta.get(key) or '').strip()
                if value:
                    return value
    for key in ('reply', 'text', 'finalAssistantVisibleText', 'finalAssistantRawText'):
        value = str(data.get(key) or '').strip() if isinstance(data, dict) else ''
        if value:
            return value
    return ''


def _parse_summarizer_memories(raw: str) -> list[dict[str, Any]]:
    data = _parse_json_object(raw)
    if isinstance(data.get('reply'), str):
        nested = _parse_json_object(data.get('reply') or '')
        if nested:
            data = nested
    memories = data.get('memories')
    if not isinstance(memories, list):
        raise ValueError('summarizer_output_missing_memories')
    return [item for item in memories if isinstance(item, dict)]


def _parse_json_object(raw: str) -> dict[str, Any]:
    text = str(raw or '').strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text, flags=re.I).strip()
        text = re.sub(r'\s*```$', '', text).strip()
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except Exception:
        pass
    match = re.search(r'\{.*\}', text, re.S)
    if not match:
        return {}
    data = json.loads(match.group(0))
    return data if isinstance(data, dict) else {}


def _item_from_summarizer_memory(memory: dict[str, Any], *, target_by_index: dict[int, dict[str, Any]]) -> L2Item | None:
    content = _clean_source_text(str(memory.get('content') or ''))
    flags = _quality_flags(content)
    if 'sensitive_or_prompt_injection' in flags:
        return None
    if len(content) < MIN_TEXT_CHARS or _is_low_value_content(content):
        return None
    confidence = max(0.0, min(1.0, _safe_float(memory.get('confidence'))))
    if confidence < MIN_CONFIDENCE:
        return None
    source_indices = _int_list(memory.get('source_indices'))
    evidence_turns = [target_by_index[i] for i in source_indices if i in target_by_index]
    if not evidence_turns:
        evidence_ids = [str(x) for x in _as_list(memory.get('evidence_ids')) if str(x).strip()]
        evidence_turns = [turn for turn in target_by_index.values() if str(turn.get('message_id') or '') in evidence_ids or str(turn.get('source_id') or '') in evidence_ids]
    if not evidence_turns:
        return None
    subject_user_id = _safe_id(memory.get('subject_user_id'))
    if not subject_user_id:
        users = {_safe_id(turn.get('user_id')) for turn in evidence_turns if _safe_id(turn.get('user_id'))}
        if len(users) == 1:
            subject_user_id = next(iter(users))
    if not subject_user_id or subject_user_id in BOT_USER_IDS:
        return None
    scope = 'group' if str(memory.get('scope') or '').strip() == 'group' else 'private'
    group_id = _safe_id(memory.get('group_id'))
    if not group_id:
        groups = {_safe_id(turn.get('group_id')) for turn in evidence_turns if _safe_id(turn.get('group_id')) and _safe_id(turn.get('group_id')) != 'private'}
        if len(groups) == 1:
            group_id = next(iter(groups))
    if group_id and group_id != 'private':
        scope = 'group'
    else:
        group_id = ''
    timestamps = [_safe_timestamp(str(turn.get('timestamp') or '')) for turn in evidence_turns]
    created_at = min(timestamps) if timestamps else _safe_timestamp('')
    last_seen_at = max(timestamps) if timestamps else created_at
    source_ids = _evidence_ids(memory, evidence_turns)
    source_hash = _summarized_source_hash(content=content, subject_user_id=subject_user_id, group_id=group_id, source_ids=source_ids)
    tags = [str(tag).strip()[:32] for tag in _as_list(memory.get('tags')) if str(tag).strip()]
    return L2Item(
        id='l2_' + source_hash[:24],
        content=_clip_sentence(content, MAX_CONTENT_CHARS),
        subject_user_id=subject_user_id,
        group_id=group_id if scope == 'group' else '',
        scope=scope,
        confidence=round(confidence, 2),
        source_type='l2_summarizer',
        source_ids=source_ids[:8],
        created_at=created_at,
        last_seen_at=last_seen_at,
        quality_flags=['llm_summarizer', f'model:{SUMMARIZER_MODEL}'] + tags[:8],
        embedding=embed_text(content),
        metadata=_identity_metadata_from_turns(evidence_turns, subject_user_id=subject_user_id),
    )


def _iter_source_turns(
    *,
    user_id: str | None,
    group_id: str | None,
    max_source_files: int,
    include_group_recent: bool = False,
    source_message_ids: set[str] | None = None,
) -> Iterable[SourceTurn]:
    uid = _safe_id(user_id)
    gid = _safe_id(group_id)
    root = get_qqmanager_memory_root()
    files_seen = 0
    if uid:
        path = user_memory_path(uid)
        if path.exists():
            for entry in parse_user_memory(path.read_text(encoding='utf-8', errors='ignore'), default_user_id=uid):
                if gid and _safe_id(entry.group_id) not in {gid, 'private'}:
                    continue
                yield SourceTurn(entry.timestamp, entry.user_id, entry.group_id, entry.message_id, 'user_memory', path.name, entry.confidence, entry.text)
    # Recent contexts are L1/triggering inputs. They are intentionally not part
    # of the canonical L2 source stream except when an explicit compatibility
    # caller opts into group-recent fallback.
    if include_group_recent and gid and gid != 'private':
        for entry in _iter_group_recent_source_turns(gid, user_id=uid):
            yield entry
    group_root = root / 'group_memory'
    if not group_root.exists():
        return
    pattern = f'group_memory_{gid}_*.md' if gid else 'group_memory_*.md'
    for path in sorted(group_root.glob(pattern), reverse=True):
        files_seen += 1
        if files_seen > max(1, int(max_source_files or DEFAULT_MAX_SOURCE_FILES)):
            break
        try:
            text = path.read_text(encoding='utf-8', errors='ignore')
        except Exception:
            continue
        path_gid = gid or _group_id_from_path(path)
        for entry in parse_group_memory_entries(text, default_group_id=path_gid):
            allow_group_dialogue_window = bool(gid and gid != 'private' and source_message_ids)
            if uid and not allow_group_dialogue_window and _safe_id(entry.user_id) != uid:
                continue
            if _safe_id(entry.user_id) in BOT_USER_IDS or str(entry.source or '').strip() == 'group_bot_reply':
                continue
            yield SourceTurn(entry.timestamp, entry.user_id, entry.group_id, entry.message_id, 'group_memory', path.name, entry.confidence or 0.8, entry.text)


def _normalized_message_id_set(values: Iterable[str] | None) -> set[str]:
    out: set[str] = set()
    for value in values or []:
        mid = _safe_id(value)
        if mid:
            out.add(mid)
    return out


def _filter_source_turns_by_message_ids(turns: Iterable[SourceTurn], message_ids: set[str]) -> list[SourceTurn]:
    if not message_ids:
        return list(turns)
    rows = list(turns)
    selected_indices = {
        idx
        for idx, turn in enumerate(rows)
        if _safe_id(turn.message_id) in message_ids or _safe_id(turn.source_id) in message_ids
    }
    if not selected_indices:
        return []
    keep_indices = set(selected_indices)
    for idx in selected_indices:
        turn = rows[idx]
        if _safe_id(turn.group_id) and _safe_id(turn.group_id) != 'private':
            keep_indices.update(_neighbor_group_turn_indices(rows, idx, before=2, after=2))
    return [turn for idx, turn in enumerate(rows) if idx in keep_indices]


def _neighbor_group_turn_indices(rows: list[SourceTurn], center_idx: int, *, before: int, after: int) -> set[int]:
    if center_idx < 0 or center_idx >= len(rows):
        return set()
    center = rows[center_idx]
    center_group = _safe_id(center.group_id)
    center_source_type = str(center.source_type or '').strip()
    center_source_id = str(center.source_id or '').strip()
    out = {center_idx}
    left = 0
    idx = center_idx - 1
    while idx >= 0 and left < max(0, int(before)):
        turn = rows[idx]
        if _same_group_memory_window(center_group, center_source_type, center_source_id, turn):
            out.add(idx)
            left += 1
        idx -= 1
    right = 0
    idx = center_idx + 1
    while idx < len(rows) and right < max(0, int(after)):
        turn = rows[idx]
        if _same_group_memory_window(center_group, center_source_type, center_source_id, turn):
            out.add(idx)
            right += 1
        idx += 1
    return out


def _same_group_memory_window(group_id: str, source_type: str, source_id: str, turn: SourceTurn) -> bool:
    if _safe_id(turn.group_id) != group_id:
        return False
    if str(turn.source_type or '').strip() != source_type:
        return False
    if str(turn.source_id or '').strip() != source_id:
        return False
    return _safe_id(turn.user_id) not in BOT_USER_IDS


def _iter_group_recent_source_turns(group_id: str, *, user_id: str = '') -> Iterable[SourceTurn]:
    ctx = get_group_recent_context(group_id, limit=80)
    entries = ctx.get('entries') if isinstance(ctx, dict) else []
    if not isinstance(entries, list):
        return
    for raw in entries:
        if not isinstance(raw, dict):
            continue
        if str(raw.get('role') or '').strip().lower() != 'user':
            continue
        uid = _safe_id(raw.get('user_id'))
        if user_id and uid != user_id:
            continue
        if uid in BOT_USER_IDS:
            continue
        mid = _safe_id(raw.get('message_id'))
        text = _clean_source_text(raw.get('text') or '')
        if not mid or not text:
            continue
        yield SourceTurn(
            str(raw.get('ts') or raw.get('timestamp') or ''),
            uid,
            group_id,
            mid,
            'group_recent_context',
            f'{group_id}.md',
            0.82,
            text,
            user_name=_clean_identity_text(raw.get('user_name')),
            nickname=_clean_identity_text(raw.get('nickname')),
            display_name=_clean_identity_text(raw.get('display_name')),
            sender_card=_clean_identity_text(raw.get('sender_card')),
            aliases=_identity_aliases_from_values(_as_list(raw.get('aliases'))),
        )


def _iter_user_recent_source_turns(user_id: str, *, group_id: str) -> Iterable[SourceTurn]:
    ctx = get_user_recent_context(user_id, limit=80)
    entries = ctx.get('entries') if isinstance(ctx, dict) else []
    if not isinstance(entries, list):
        return
    for raw in entries:
        if not isinstance(raw, dict):
            continue
        if str(raw.get('role') or '').strip().lower() != 'user':
            continue
        scope = str(raw.get('scope') or '').strip().lower()
        gid = _safe_id(raw.get('group_id'))
        if group_id:
            if group_id == 'private':
                if scope != 'private' or gid:
                    continue
            elif gid != group_id:
                continue
        elif scope == 'group':
            continue
        mid = _safe_id(raw.get('message_id'))
        text = _clean_source_text(raw.get('text') or '')
        if not mid or not text:
            continue
        yield SourceTurn(
            str(raw.get('ts') or raw.get('timestamp') or ''),
            user_id,
            gid if scope == 'group' else 'private',
            mid,
            'user_recent_context',
            f'{user_id}.md',
            0.82,
            text,
            user_name=_clean_identity_text(raw.get('user_name')),
            nickname=_clean_identity_text(raw.get('nickname')),
            display_name=_clean_identity_text(raw.get('display_name')),
            sender_card=_clean_identity_text(raw.get('sender_card')),
            aliases=_identity_aliases_from_values(_as_list(raw.get('aliases'))),
        )


def _group_id_from_path(path: Path) -> str:
    match = re.match(r'^group_memory_(.+)_\d{4}-\d{2}-\d{2}\.md$', path.name)
    return _safe_id(match.group(1)) if match else ''


def _clear_scope(con: sqlite3.Connection, *, user_id: str, group_id: str) -> None:
    if user_id and group_id:
        con.execute(
            "DELETE FROM l2_items WHERE subject_user_id = ? OR group_id = ?",
            (user_id, group_id),
        )
    elif user_id:
        con.execute("DELETE FROM l2_items WHERE subject_user_id = ?", (user_id,))
    elif group_id:
        con.execute("DELETE FROM l2_items WHERE group_id = ?", (group_id,))
    else:
        con.execute("DELETE FROM l2_items")
    con.commit()


def _upsert_items(con: sqlite3.Connection, items: Iterable[L2Item]) -> int:
    written = 0
    for item in items:
        source_hash = item.id.replace('l2_', '', 1)
        before = con.total_changes
        con.execute(
            '''
            INSERT INTO l2_items (
                id, content, subject_user_id, group_id, scope, confidence,
                source_type, source_ids_json, metadata_json, created_at, last_seen_at,
                quality_flags_json, embedding_json, source_hash, status,
                l3_kg_status, l3_kg_processed_at, l3_kg_attempts, l3_kg_last_error
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, '', 0, '')
            ON CONFLICT(source_hash) DO UPDATE SET
                confidence = MAX(l2_items.confidence, excluded.confidence),
                last_seen_at = excluded.last_seen_at,
                metadata_json = excluded.metadata_json,
                quality_flags_json = excluded.quality_flags_json,
                status = 'active',
                l3_kg_status = CASE
                    WHEN excluded.last_seen_at != l2_items.last_seen_at OR excluded.quality_flags_json != l2_items.quality_flags_json
                    THEN excluded.l3_kg_status
                    ELSE l2_items.l3_kg_status
                END,
                l3_kg_processed_at = CASE
                    WHEN excluded.last_seen_at != l2_items.last_seen_at OR excluded.quality_flags_json != l2_items.quality_flags_json
                    THEN ''
                    ELSE l2_items.l3_kg_processed_at
                END,
                l3_kg_last_error = CASE
                    WHEN excluded.last_seen_at != l2_items.last_seen_at OR excluded.quality_flags_json != l2_items.quality_flags_json
                    THEN ''
                    ELSE l2_items.l3_kg_last_error
                END
            ''',
            (
                item.id,
                item.content,
                item.subject_user_id,
                item.group_id,
                item.scope,
                item.confidence,
                item.source_type,
                json.dumps(item.source_ids, ensure_ascii=False),
                json.dumps(item.metadata or {}, ensure_ascii=False, sort_keys=True),
                item.created_at,
                item.last_seen_at,
                json.dumps(item.quality_flags, ensure_ascii=False),
                json.dumps(item.embedding, ensure_ascii=False, separators=(',', ':')),
                source_hash,
                L3_KG_PENDING_STATUS,
            ),
        )
        if con.total_changes > before:
            written += 1
    con.commit()
    return written


def _write_build_meta(con: sqlite3.Connection, *, mode: str, staging: bool, path: Path, stats: SummarizerStats, quality_gate: dict[str, Any]) -> None:
    values = {
        'extraction_mode': mode,
        'staging': str(bool(staging)).lower(),
        'db_path': str(path),
        'summarizer_model': SUMMARIZER_MODEL if mode == EXTRACTION_MODE_SUMMARIZER else '',
        'summarizer_model_provider': SUMMARIZER_MODEL_PROVIDER if mode == EXTRACTION_MODE_SUMMARIZER else '',
        'summarizer_session_key': SUMMARIZER_SESSION_KEY if mode == EXTRACTION_MODE_SUMMARIZER else '',
        'l1_segmentation': L1_SEGMENTATION_VERSION if mode == EXTRACTION_MODE_SUMMARIZER else '',
        'l1_target_segment': 'L1-2' if mode == EXTRACTION_MODE_SUMMARIZER else '',
        'quality_gate': str(quality_gate.get('version') or QUALITY_GATE_VERSION),
        'quality_gate_seen': str(int(quality_gate.get('seen') or 0)),
        'quality_gate_accepted': str(int(quality_gate.get('accepted') or 0)),
        'quality_gate_rejected': str(int(quality_gate.get('rejected') or 0)),
        'quality_gate_reject_reasons': json.dumps(quality_gate.get('reject_reasons') or {}, ensure_ascii=False, sort_keys=True),
        'llm_calls_attempted': str(stats.calls_attempted),
        'llm_calls_succeeded': str(stats.calls_succeeded),
        'llm_parse_failures': str(stats.parse_failures),
        'updated_at': datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
    }
    for key, value in values.items():
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', (key, value))
    con.commit()


def rebuild_l2_vector_index(*, db_path: Path | None = None, index_path: Path | None = None) -> dict[str, Any]:
    target_db_path = db_path or l2_db_path()
    target_index_path = index_path or l2_vector_index_path(target_db_path)
    target_faiss_path = l2_faiss_index_path(target_db_path)
    if not target_db_path.exists():
        return {'ok': False, 'reason': 'db_missing', 'db_path': str(target_db_path), 'index_path': str(target_index_path)}
    try:
        import numpy as np
    except Exception as exc:
        return {
            'ok': False,
            'reason': 'numpy_unavailable',
            'error_type': exc.__class__.__name__,
            'db_path': str(target_db_path),
            'index_path': str(target_index_path),
        }
    con = connect_l2(target_db_path)
    try:
        active_signature = _l2_active_signature(con)
        rows = con.execute(
            '''
            SELECT id, subject_user_id, group_id, scope, embedding_json
            FROM l2_items
            WHERE status = 'active'
            ORDER BY id ASC
            '''
        ).fetchall()
    finally:
        con.close()
    ids: list[str] = []
    subject_user_ids: list[str] = []
    group_ids: list[str] = []
    scopes: list[str] = []
    vectors: list[list[float]] = []
    skipped_bad_embedding = 0
    for row in rows:
        embedding = _json_float_list(row['embedding_json'])
        if len(embedding) != VECTOR_DIMENSIONS:
            skipped_bad_embedding += 1
            continue
        ids.append(str(row['id'] or ''))
        subject_user_ids.append(str(row['subject_user_id'] or ''))
        group_ids.append(str(row['group_id'] or ''))
        scopes.append(str(row['scope'] or ''))
        vectors.append(embedding)
    target_index_path.parent.mkdir(parents=True, exist_ok=True)
    matrix = np.array(vectors, dtype=np.float32) if vectors else np.zeros((0, VECTOR_DIMENSIONS), dtype=np.float32)
    faiss_status = _write_faiss_vector_index(matrix=matrix, index_path=target_faiss_path)
    backend = L2_VECTOR_INDEX_BACKEND if faiss_status.get('ok') else L2_VECTOR_INDEX_NUMPY_BACKEND
    if backend == L2_VECTOR_INDEX_NUMPY_BACKEND and target_faiss_path.exists():
        target_faiss_path.unlink()
    meta = {
        'version': L2_VECTOR_INDEX_VERSION,
        'backend': backend,
        'embedding_backend': EMBEDDING_BACKEND,
        'vector_dimensions': VECTOR_DIMENSIONS,
        'db_path': str(target_db_path),
        'faiss_index_path': str(target_faiss_path) if backend == L2_VECTOR_INDEX_BACKEND else '',
        'db_mtime_ns': target_db_path.stat().st_mtime_ns,
        'active_signature': active_signature,
        'active_rows': len(rows),
        'indexed_rows': len(ids),
        'skipped_bad_embedding': skipped_bad_embedding,
        'updated_at': datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
    }
    np.savez(
        str(target_index_path),
        ids=np.array(ids, dtype='U128'),
        subject_user_ids=np.array(subject_user_ids, dtype='U64'),
        group_ids=np.array(group_ids, dtype='U64'),
        scopes=np.array(scopes, dtype='U32'),
        vectors=matrix if backend == L2_VECTOR_INDEX_NUMPY_BACKEND else np.zeros((0, VECTOR_DIMENSIONS), dtype=np.float32),
        meta_json=np.array(json.dumps(meta, ensure_ascii=False, sort_keys=True), dtype='U4096'),
    )
    return {'ok': True, **meta, 'index_path': str(target_index_path), 'faiss': faiss_status}


def l2_vector_index_status(*, db_path: Path | None = None, index_path: Path | None = None) -> dict[str, Any]:
    target_db_path = db_path or l2_db_path()
    target_index_path = index_path or l2_vector_index_path(target_db_path)
    if not target_index_path.exists():
        return {'ok': False, 'status': 'missing', 'backend': L2_VECTOR_INDEX_BACKEND, 'index_path': str(target_index_path)}
    try:
        import numpy as np
        with np.load(str(target_index_path), allow_pickle=False) as data:
            meta = json.loads(str(data['meta_json'].item()))
    except Exception as exc:
        return {
            'ok': False,
            'status': 'unreadable',
            'backend': L2_VECTOR_INDEX_BACKEND,
            'index_path': str(target_index_path),
            'error_type': exc.__class__.__name__,
            'error': str(exc)[:200],
        }
    db_mtime_ns = target_db_path.stat().st_mtime_ns if target_db_path.exists() else 0
    meta_db_mtime_ns = int(meta.get('db_mtime_ns') or 0)
    backend = str(meta.get('backend') or '')
    metadata_ok = (
        str(meta.get('version') or '') == L2_VECTOR_INDEX_VERSION
        and backend in {L2_VECTOR_INDEX_BACKEND, L2_VECTOR_INDEX_NUMPY_BACKEND}
        and str(meta.get('embedding_backend') or '') == EMBEDDING_BACKEND
        and int(meta.get('vector_dimensions') or 0) == VECTOR_DIMENSIONS
    )
    if metadata_ok and db_mtime_ns and meta_db_mtime_ns == db_mtime_ns:
        fresh = True
        if backend == L2_VECTOR_INDEX_BACKEND:
            fresh = Path(str(meta.get('faiss_index_path') or l2_faiss_index_path(target_db_path))).exists()
        return {
            'ok': True,
            'status': 'fresh' if fresh else 'stale',
            'fresh': fresh,
            'index_path': str(target_index_path),
            'db_path': str(target_db_path),
            **meta,
            'current_db_mtime_ns': db_mtime_ns,
            'current_active_rows': int(meta.get('active_rows') or 0),
            'current_active_signature': str(meta.get('active_signature') or ''),
        }
    active_rows = 0
    active_signature = ''
    if target_db_path.exists():
        con = sqlite3.connect(str(target_db_path))
        try:
            active_rows = int(con.execute("SELECT COUNT(*) FROM l2_items WHERE status = 'active'").fetchone()[0])
            active_signature = _l2_active_signature(con)
        finally:
            con.close()
    fresh = (
        str(meta.get('version') or '') == L2_VECTOR_INDEX_VERSION
        and str(meta.get('backend') or '') in {L2_VECTOR_INDEX_BACKEND, L2_VECTOR_INDEX_NUMPY_BACKEND}
        and str(meta.get('embedding_backend') or '') == EMBEDDING_BACKEND
        and int(meta.get('vector_dimensions') or 0) == VECTOR_DIMENSIONS
        and str(meta.get('active_signature') or '') == active_signature
        and int(meta.get('active_rows') or -1) == active_rows
    )
    if fresh and str(meta.get('backend') or '') == L2_VECTOR_INDEX_BACKEND:
        fresh = Path(str(meta.get('faiss_index_path') or l2_faiss_index_path(target_db_path))).exists()
    return {
        'ok': True,
        'status': 'fresh' if fresh else 'stale',
        'fresh': fresh,
        'index_path': str(target_index_path),
        'db_path': str(target_db_path),
        **meta,
        'current_db_mtime_ns': db_mtime_ns,
        'current_active_rows': active_rows,
        'current_active_signature': active_signature,
    }


def _skipped_l2_derived_indexes(reason: str) -> dict[str, dict[str, Any]]:
    skipped = {'ok': True, 'skipped': True, 'reason': reason}
    return {'l2_vector_index': dict(skipped), 'l2_hybrid_index': dict(skipped)}


def _refresh_l2_derived_indexes(*, db_path: Path) -> dict[str, dict[str, Any]]:
    vector_result = rebuild_l2_vector_index(db_path=db_path)
    mode = str(os.environ.get(L2_RECALL_BACKEND_ENV) or '').strip().lower()
    if mode not in L2_HYBRID_LIFECYCLE_MODES:
        return {
            'l2_vector_index': vector_result,
            'l2_hybrid_index': {'ok': True, 'skipped': True, 'reason': 'hybrid_backend_inactive'},
        }

    from qq_agent_service.app.qqma_memory_v2 import recall_l2_memory_hybrid as hybrid

    status_before = hybrid.l2_hybrid_index_status(db_path=db_path)
    if status_before.get('fresh'):
        hybrid_result = {**status_before, 'ok': True, 'skipped': True, 'reason': 'already_fresh'}
    else:
        rebuilt = hybrid.rebuild_l2_hybrid_index(db_path=db_path)
        status_after = hybrid.l2_hybrid_index_status(db_path=db_path)
        is_fresh = bool(rebuilt.get('ok') and status_after.get('fresh'))
        hybrid_result = {
            **rebuilt,
            'ok': is_fresh,
            'fresh': bool(status_after.get('fresh')),
            'status': str(status_after.get('status') or 'unknown'),
        }
        if rebuilt.get('ok') and not is_fresh:
            hybrid_result['reason'] = 'post_rebuild_freshness_failed'
    return {'l2_vector_index': vector_result, 'l2_hybrid_index': hybrid_result}


def _write_faiss_vector_index(*, matrix: Any, index_path: Path) -> dict[str, Any]:
    try:
        import faiss  # type: ignore
    except Exception as exc:
        return {'ok': False, 'reason': 'faiss_unavailable', 'error_type': exc.__class__.__name__}
    try:
        index = faiss.IndexFlatIP(VECTOR_DIMENSIONS)
        if len(matrix):
            index.add(matrix)
        faiss.write_index(index, str(index_path))
        return {'ok': True, 'backend': L2_VECTOR_INDEX_BACKEND, 'index_path': str(index_path), 'ntotal': int(index.ntotal)}
    except Exception as exc:
        return {'ok': False, 'reason': 'faiss_write_failed', 'error_type': exc.__class__.__name__, 'error': str(exc)[:200]}


def _l2_active_signature(con: sqlite3.Connection) -> str:
    try:
        row = con.execute(
            '''
            SELECT COUNT(*) AS active_rows,
                   COALESCE(MAX(last_seen_at), '') AS max_last_seen_at,
                   COALESCE(MAX(source_hash), '') AS max_source_hash,
                   COALESCE(MAX(id), '') AS max_id
            FROM l2_items
            WHERE status = 'active'
            '''
        ).fetchone()
    except Exception:
        return ''
    raw = {
        'active_rows': int(row[0] or 0),
        'max_last_seen_at': str(row[1] or ''),
        'max_source_hash': str(row[2] or ''),
        'max_id': str(row[3] or ''),
    }
    return hashlib.sha256(json.dumps(raw, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


def run_l2_dream_maintenance(
    *,
    db_path: Path | None = None,
    dry_run: bool = False,
    duplicate_similarity_threshold: float = DREAM_DUPLICATE_SIMILARITY_THRESHOLD,
    decay_days: int = DREAM_DECAY_DAYS,
    decay_confidence_threshold: float = DREAM_DECAY_CONFIDENCE_THRESHOLD,
) -> dict[str, Any]:
    target_db_path = db_path or l2_db_path()
    con = connect_l2(target_db_path)
    try:
        rows = con.execute(
            '''
            SELECT id, content, subject_user_id, group_id, scope, confidence,
                   source_type, source_ids_json, created_at, last_seen_at,
                   quality_flags_json, embedding_json, metadata_json
            FROM l2_items
            WHERE status = 'active'
            ORDER BY confidence DESC, last_seen_at DESC, id ASC
            '''
        ).fetchall()
        items = [_row_to_l2_item(row) for row in rows]
        by_id = {item.id: item for item in items}
        archive_reasons: dict[str, str] = {}
        reject_reasons: dict[str, int] = {}

        for item in items:
            reason = _l2_quality_reject_reason(item, set())
            if not reason:
                continue
            archive_reasons[item.id] = 'archived_dream_quality_v1'
            reject_reasons[reason] = reject_reasons.get(reason, 0) + 1

        active_candidates = [item for item in items if item.id not in archive_reasons]
        for loser_id in _duplicate_l2_item_ids(active_candidates, threshold=duplicate_similarity_threshold):
            archive_reasons.setdefault(loser_id, 'archived_dream_duplicate_v1')

        cutoff = datetime.now(timezone.utc).astimezone() - timedelta(days=max(1, int(decay_days or DREAM_DECAY_DAYS)))
        for item in active_candidates:
            if item.id in archive_reasons:
                continue
            if float(item.confidence or 0.0) >= float(decay_confidence_threshold or DREAM_DECAY_CONFIDENCE_THRESHOLD):
                continue
            last_seen = _timestamp_datetime(item.last_seen_at)
            if last_seen and last_seen < cutoff:
                archive_reasons[item.id] = 'archived_dream_decay_v1'

        conflict_ids = _conflict_candidate_l2_item_ids([item for item in active_candidates if item.id not in archive_reasons])
        if not dry_run:
            now = datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')
            for item_id, status in archive_reasons.items():
                con.execute("UPDATE l2_items SET status = ? WHERE id = ? AND status = 'active'", (status, item_id))
            for item_id in conflict_ids:
                item = by_id.get(item_id)
                if item is None:
                    continue
                flags = list(item.quality_flags)
                if 'dream_conflict_candidate' not in flags:
                    flags.append('dream_conflict_candidate')
                con.execute(
                    "UPDATE l2_items SET quality_flags_json = ? WHERE id = ? AND status = 'active'",
                    (json.dumps(flags, ensure_ascii=False), item_id),
                )
            _write_dream_maintenance_meta(
                con,
                dry_run=dry_run,
                active_seen=len(items),
                archive_reasons=archive_reasons,
                reject_reasons=reject_reasons,
                conflict_count=len(conflict_ids),
                updated_at=now,
            )
            con.commit()
        active_after = int(con.execute("SELECT COUNT(*) FROM l2_items WHERE status = 'active'").fetchone()[0])
        statuses = {
            str(row['status']): int(row['n'])
            for row in con.execute("SELECT status, COUNT(*) AS n FROM l2_items GROUP BY status ORDER BY status").fetchall()
        }
    finally:
        con.close()
    derived_indexes = (
        _skipped_l2_derived_indexes('dry_run')
        if dry_run
        else _refresh_l2_derived_indexes(db_path=target_db_path)
    )
    return {
        'ok': True,
        'version': DREAM_MAINTENANCE_VERSION,
        'dry_run': bool(dry_run),
        'path': str(target_db_path),
        'active_seen': len(items),
        'archived_total': len(archive_reasons),
        'archived_quality': sum(1 for value in archive_reasons.values() if value == 'archived_dream_quality_v1'),
        'archived_duplicate': sum(1 for value in archive_reasons.values() if value == 'archived_dream_duplicate_v1'),
        'archived_decay': sum(1 for value in archive_reasons.values() if value == 'archived_dream_decay_v1'),
        'quality_reject_reasons': reject_reasons,
        'conflict_candidates_tagged': len(conflict_ids),
        'active_after': active_after,
        'statuses': statuses,
        **derived_indexes,
    }


def memory_v2_status(*, db_path: Path | None = None, staging_db_path: Path | None = None) -> dict[str, Any]:
    root = get_qqmanager_memory_root()
    active_path = db_path or l2_db_path()
    staging_path = staging_db_path or l2_staging_db_path()
    return {
        'ok': True,
        'schema_version': SCHEMA_VERSION,
        'embedding_backend': EMBEDDING_BACKEND,
        'l2_active': _l2_db_status(active_path),
        'l2_staging': _l2_db_status(staging_path),
        'l2_vector_index': l2_vector_index_status(db_path=active_path),
        'profiles': {
            'user_profile_v2_files': _json_file_count(root / 'user_profile_v2'),
            'group_profile_v2_files': _json_file_count(root / 'group_profile_v2'),
        },
        'roots': {
            'memory_root': str(root),
            'active_l2_db': str(active_path),
            'staging_l2_db': str(staging_path),
        },
    }


def inspect_l2_memory(
    *,
    user_id: str | None = None,
    group_id: str | None = None,
    status: str = 'active',
    limit: int = 20,
    db_path: Path | None = None,
) -> dict[str, Any]:
    target_db_path = db_path or l2_db_path()
    if not target_db_path.exists():
        return {'ok': False, 'error': 'l2_db_missing', 'path': str(target_db_path)}
    uid = _safe_id(user_id)
    gid = _safe_id(group_id)
    selected_status = str(status or 'active').strip()[:80]
    clauses = ['status = ?']
    params: list[Any] = [selected_status]
    if uid:
        clauses.append('subject_user_id = ?')
        params.append(uid)
    if gid:
        if gid == 'private':
            clauses.append('scope = ?')
            params.append('private')
        else:
            clauses.append('group_id = ?')
            params.append(gid)
    params.append(max(1, int(limit or 20)))
    con = connect_l2(target_db_path)
    try:
        rows = con.execute(
            f'''
            SELECT id, content, subject_user_id, group_id, scope, confidence,
                   source_type, source_ids_json, created_at, last_seen_at,
                   quality_flags_json, embedding_json, metadata_json, status
            FROM l2_items
            WHERE {' AND '.join(clauses)}
            ORDER BY last_seen_at DESC, confidence DESC, id ASC
            LIMIT ?
            ''',
            params,
        ).fetchall()
    finally:
        con.close()
    return {
        'ok': True,
        'path': str(target_db_path),
        'user_id': uid,
        'group_id': gid,
        'status': selected_status,
        'items': [_l2_inspect_item(row) for row in rows],
    }


def _l2_db_status(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {'exists': False, 'path': str(path)}
    con = connect_l2(path)
    try:
        statuses = {
            str(row['status']): int(row['n'])
            for row in con.execute('SELECT status, COUNT(*) AS n FROM l2_items GROUP BY status ORDER BY status').fetchall()
        }
        active_rows = con.execute("SELECT source_ids_json, embedding_json, subject_user_id, content FROM l2_items WHERE status = 'active'").fetchall()
        bad_evidence = 0
        bad_dims = 0
        bot_rows = 0
        old_markers = 0
        for row in active_rows:
            if not _source_ids_have_numeric_message_id(_json_list(row['source_ids_json'])):
                bad_evidence += 1
            if len(_json_float_list(row['embedding_json'])) != VECTOR_DIMENSIONS:
                bad_dims += 1
            if _safe_id(row['subject_user_id']) in BOT_USER_IDS:
                bot_rows += 1
            if _has_prompt_marker(str(row['content'] or '')):
                old_markers += 1
        meta = {
            str(row['key']): str(row['value'])
            for row in con.execute("SELECT key, value FROM meta WHERE key IN ('schema_version','embedding_backend','updated_at','extraction_mode','quality_gate','dream_maintenance_version','dream_maintenance_last_run_at','l2_vector_index_version')").fetchall()
        }
    finally:
        con.close()
    return {
        'exists': True,
        'path': str(path),
        'bytes': path.stat().st_size,
        'statuses': statuses,
        'active_quality': {
            'bad_evidence': bad_evidence,
            'bad_embedding_dims': bad_dims,
            'bot_subject_rows': bot_rows,
            'old_prompt_marker_rows': old_markers,
        },
        'meta': meta,
    }


def _l2_inspect_item(row: sqlite3.Row) -> dict[str, Any]:
    embedding = _json_float_list(row['embedding_json'])
    return {
        'id': str(row['id'] or ''),
        'content': str(row['content'] or ''),
        'subject_user_id': str(row['subject_user_id'] or ''),
        'group_id': str(row['group_id'] or ''),
        'scope': str(row['scope'] or ''),
        'confidence': float(row['confidence'] or 0.0),
        'source_type': str(row['source_type'] or ''),
        'source_ids': _json_list(row['source_ids_json'])[:12],
        'created_at': str(row['created_at'] or ''),
        'last_seen_at': str(row['last_seen_at'] or ''),
        'quality_flags': _json_list(row['quality_flags_json'])[:16],
        'metadata': _json_dict(row['metadata_json']) if 'metadata_json' in set(row.keys()) else {},
        'embedding_dims': len(embedding),
        'status': str(row['status'] or ''),
    }


def _json_file_count(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(1 for item in path.glob('*.json') if item.is_file())


def _row_to_l2_item(row: sqlite3.Row) -> L2Item:
    keys = set(row.keys())
    return L2Item(
        id=str(row['id'] or ''),
        content=str(row['content'] or ''),
        subject_user_id=str(row['subject_user_id'] or ''),
        group_id=str(row['group_id'] or ''),
        scope=str(row['scope'] or ''),
        confidence=float(row['confidence'] or 0.0),
        source_type=str(row['source_type'] or ''),
        source_ids=_json_list(row['source_ids_json']),
        created_at=str(row['created_at'] or ''),
        last_seen_at=str(row['last_seen_at'] or ''),
        quality_flags=_json_list(row['quality_flags_json']),
        embedding=_json_float_list(row['embedding_json']),
        metadata=_json_dict(row['metadata_json']) if 'metadata_json' in keys else {},
    )


def _duplicate_l2_item_ids(items: list[L2Item], *, threshold: float) -> set[str]:
    losers: set[str] = set()
    grouped: dict[tuple[str, str, str], list[L2Item]] = {}
    for item in items:
        grouped.setdefault((_safe_id(item.subject_user_id), _safe_id(item.group_id), str(item.scope or '')), []).append(item)
    for group_items in grouped.values():
        for i, left in enumerate(group_items):
            if left.id in losers:
                continue
            for right in group_items[i + 1:]:
                if right.id in losers:
                    continue
                if not _looks_duplicate_l2(left, right, threshold=threshold):
                    continue
                loser = _lower_ranked_l2_item(left, right)
                losers.add(loser.id)
    return losers


def _looks_duplicate_l2(left: L2Item, right: L2Item, *, threshold: float) -> bool:
    if _norm(left.content) == _norm(right.content):
        return True
    if _content_containment(left.content, right.content) >= 0.9:
        return True
    similarity = _cosine_similarity(left.embedding, right.embedding)
    lexical = _lexical_overlap(left.content, right.content)
    return similarity >= float(threshold or DREAM_DUPLICATE_SIMILARITY_THRESHOLD) and lexical >= 0.35


def _lower_ranked_l2_item(left: L2Item, right: L2Item) -> L2Item:
    left_rank = _l2_maintenance_rank(left)
    right_rank = _l2_maintenance_rank(right)
    return right if left_rank >= right_rank else left


def _l2_maintenance_rank(item: L2Item) -> tuple[float, int, str, int]:
    return (
        float(item.confidence or 0.0),
        sum(1 for value in item.source_ids if re.fullmatch(r'\d{5,20}', str(value or '').strip())),
        _safe_timestamp(item.last_seen_at),
        len(item.source_ids),
    )


def _conflict_candidate_l2_item_ids(items: list[L2Item]) -> set[str]:
    tagged: set[str] = set()
    grouped: dict[tuple[str, str, str], list[L2Item]] = {}
    for item in items:
        grouped.setdefault((_safe_id(item.subject_user_id), _safe_id(item.group_id), str(item.scope or '')), []).append(item)
    for group_items in grouped.values():
        for i, left in enumerate(group_items):
            for right in group_items[i + 1:]:
                if _looks_conflicting_l2(left.content, right.content):
                    tagged.update({left.id, right.id})
    return tagged


def _looks_conflicting_l2(left: str, right: str) -> bool:
    left_negative = _has_negative_preference(left)
    right_negative = _has_negative_preference(right)
    if left_negative == right_negative:
        return False
    if not (_has_positive_preference(left) or _has_positive_preference(right)):
        return False
    left_terms = _conflict_terms(left)
    right_terms = _conflict_terms(right)
    if not left_terms or not right_terms:
        return False
    return len(left_terms & right_terms) / max(1, min(len(left_terms), len(right_terms))) >= 0.34


def _has_negative_preference(text: str) -> bool:
    return any(marker in str(text or '') for marker in ('不喜欢', '不要', '别', '禁忌', '讨厌', '避免'))


def _has_positive_preference(text: str) -> bool:
    return any(marker in str(text or '') for marker in ('喜欢', '希望', '偏好', '习惯', '要求', '要'))


def _has_prompt_marker(text: str) -> bool:
    lowered = str(text or '').lower()
    return any(marker.lower() in lowered for marker in PROMPT_MARKERS)


def _strip_preference_markers(text: str) -> str:
    value = str(text or '')
    for marker in ('不喜欢', '不要', '别', '禁忌', '讨厌', '避免', '喜欢', '希望', '偏好', '习惯', '要求', '要'):
        value = value.replace(marker, ' ')
    return value


def _conflict_terms(text: str) -> set[str]:
    value = _strip_preference_markers(text)
    value = re.sub(r'^.*?）：', '', value)
    value = re.sub(r'user_id=[\w-]+|group_id=[\w-]+', ' ', value, flags=re.I)
    value = re.sub(r'[：:；;,，。.!！？?\(\)（）\[\]【】]+', ' ', value)
    stopwords = {'用户', '偏好', '边界', '稳定记忆', '项目', '决策记忆', '群聊规则', '共识'}
    terms: set[str] = set()
    for chunk in value.split():
        clean = _norm(chunk)
        if not clean or clean in stopwords:
            continue
        if re.fullmatch(r'[a-z0-9_ -]{3,}', clean):
            terms.add(clean)
            continue
        han = ''.join(re.findall(r'[\u4e00-\u9fff]', clean))
        if len(han) >= 4:
            terms.add(han[:18])
    return terms


def _write_dream_maintenance_meta(
    con: sqlite3.Connection,
    *,
    dry_run: bool,
    active_seen: int,
    archive_reasons: dict[str, str],
    reject_reasons: dict[str, int],
    conflict_count: int,
    updated_at: str,
) -> None:
    values = {
        'dream_maintenance_version': DREAM_MAINTENANCE_VERSION,
        'dream_maintenance_dry_run': str(bool(dry_run)).lower(),
        'dream_maintenance_last_run_at': updated_at,
        'dream_maintenance_active_seen': str(active_seen),
        'dream_maintenance_archived_total': str(len(archive_reasons)),
        'dream_maintenance_archived_quality': str(sum(1 for value in archive_reasons.values() if value == 'archived_dream_quality_v1')),
        'dream_maintenance_archived_duplicate': str(sum(1 for value in archive_reasons.values() if value == 'archived_dream_duplicate_v1')),
        'dream_maintenance_archived_decay': str(sum(1 for value in archive_reasons.values() if value == 'archived_dream_decay_v1')),
        'dream_maintenance_quality_reject_reasons': json.dumps(reject_reasons, ensure_ascii=False, sort_keys=True),
        'dream_maintenance_conflict_candidates': str(conflict_count),
    }
    for key, value in values.items():
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', (key, value))


def _timestamp_datetime(value: str) -> datetime | None:
    raw = str(value or '').strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace('Z', '+00:00'))
    except Exception:
        match = re.match(r'(\d{4}-\d{2}-\d{2})', raw)
        if not match:
            return None
        try:
            parsed = datetime.fromisoformat(match.group(1))
        except Exception:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone()


def _cosine_similarity(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = sum(a * a for a in left) ** 0.5
    right_norm = sum(b * b for b in right) ** 0.5
    if left_norm <= 0 or right_norm <= 0:
        return 0.0
    return dot / (left_norm * right_norm)


def _lexical_overlap(left: str, right: str) -> float:
    left_tokens = set(_tokens(left))
    right_tokens = set(_tokens(right))
    if not left_tokens or not right_tokens:
        return 0.0
    return len(left_tokens & right_tokens) / max(1, min(len(left_tokens), len(right_tokens)))


def _content_containment(left: str, right: str) -> float:
    left_norm = _norm(left)
    right_norm = _norm(right)
    if not left_norm or not right_norm:
        return 0.0
    shorter, longer = sorted((left_norm, right_norm), key=len)
    if shorter in longer:
        return len(shorter) / max(1, len(longer))
    return 0.0


def _extract_stable_content(text: str, *, user_id: str, group_id: str) -> str:
    value = _clip_sentence(text, MAX_CONTENT_CHARS)
    prefix = '用户稳定记忆'
    if any(marker in value for marker in ('不要', '别', '禁忌', '不喜欢')):
        prefix = '用户边界'
    elif any(marker in value for marker in ('偏好', '喜欢', '希望', '习惯', '要求')):
        prefix = '用户偏好'
    elif any(marker in value for marker in ('我叫', '叫我', '我是', '我的')):
        prefix = '用户身份'
    elif any(marker in value for marker in ('决定', '批准', '方案', '阶段', '目标', '完成', '修复', '迁移')):
        prefix = '项目/决策记忆'
    elif any(marker in value for marker in ('群规', '本群', '规则')):
        prefix = '群聊规则/共识'
    scope = f'user_id={_safe_id(user_id)}'
    gid = _safe_id(group_id)
    if gid and gid != 'private':
        scope += f'; group_id={gid}'
    return f'{prefix}（{scope}）：{value}'


def _quality_flags(text: str) -> list[str]:
    flags: list[str] = []
    lowered = text.lower()
    if any(marker.lower() in lowered for marker in SENSITIVE_MARKERS) or any(marker.lower() in lowered for marker in PROMPT_MARKERS):
        flags.append('sensitive_or_prompt_injection')
    if any(marker in text for marker in IMMEDIATE_MARKERS):
        flags.append('has_immediacy_marker')
    if any(marker in text for marker in STABLE_MARKERS):
        flags.append('stable_marker')
    return flags or ['conservative_extract']


def _item_confidence(source_confidence: float, text: str, flags: list[str]) -> float:
    score = max(0.0, min(1.0, float(source_confidence or 0.0)))
    if 'stable_marker' in flags:
        score += 0.08
    if 'has_immediacy_marker' in flags:
        score -= 0.08
    if len(text) > 40:
        score += 0.04
    return round(max(0.0, min(0.98, score)), 2)


def _looks_stable(text: str) -> bool:
    if any(marker in text for marker in STABLE_MARKERS):
        return True
    if re.search(r'(user_id|group_id|阶段|Phase|phase|MVP|runtime|prompt|schema|import)', text):
        return True
    return False


def _is_low_value_content(text: str) -> bool:
    norm = _norm(text)
    if not norm:
        return True
    if norm.endswith('?') or norm.endswith('？'):
        return True
    return norm in {'好的', '可以', '收到', 'ok', '嗯', '无'}


def _looks_like_question(text: str) -> bool:
    value = str(text or '').strip()
    return (
        value.endswith('?')
        or value.endswith('？')
        or value.startswith(('为什么', '怎么', '咋', '能不能', '是不是', '是否'))
    )


def _clean_source_text(text: str) -> str:
    value = ' '.join(str(text or '').split())
    value = re.sub(r'(?i)(?:[A-Z]:\\|/home/)[^\s，,;；)）\]}]+', '[path_redacted]', value)
    return value[:500]


def _clean_identity_text(value: Any) -> str:
    text = ' '.join(str(value or '').split())
    text = re.sub(r'(?i)(?:[A-Z]:\\|/home/)[^\s，,;；)）\]}]+', '[path_redacted]', text)
    return text[:80]


def _identity_aliases_from_values(values: Iterable[Any]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = _clean_identity_text(value)
        key = text.lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out[:12]


def _turn_identity_value(turn: SourceTurn | dict[str, Any], key: str) -> Any:
    if isinstance(turn, SourceTurn):
        return getattr(turn, key, '')
    return turn.get(key)


def _identity_metadata_from_turns(turns: Iterable[SourceTurn | dict[str, Any]], *, subject_user_id: str) -> dict[str, Any]:
    aliases: list[str] = []
    fields = {'user_name': '', 'nickname': '', 'display_name': '', 'sender_card': ''}
    for turn in turns:
        if _safe_id(_turn_identity_value(turn, 'user_id')) != _safe_id(subject_user_id):
            continue
        values = [
            _turn_identity_value(turn, 'sender_card'),
            _turn_identity_value(turn, 'display_name'),
            _turn_identity_value(turn, 'nickname'),
            _turn_identity_value(turn, 'user_name'),
            *_as_list(_turn_identity_value(turn, 'aliases')),
        ]
        aliases.extend(_identity_aliases_from_values(values))
        for key in fields:
            if not fields[key]:
                fields[key] = _clean_identity_text(_turn_identity_value(turn, key))
    alias_list = _identity_aliases_from_values(aliases)
    user_name = fields['sender_card'] or fields['display_name'] or fields['nickname'] or fields['user_name']
    out: dict[str, Any] = {
        'identity_version': 'qqma_identity_alias_v1',
        'subject_user_id': _safe_id(subject_user_id),
    }
    if user_name:
        out['user_name'] = user_name
    for key, value in fields.items():
        if value:
            out[key] = value
    if alias_list:
        out['aliases'] = alias_list
    return out


def _clip_sentence(text: str, limit: int) -> str:
    value = ' '.join(str(text or '').split())
    if len(value) <= limit:
        return value
    return value[:limit].rstrip(' ，,;；。')


def _tokens(text: str) -> list[str]:
    value = _norm(text)
    words = re.findall(r'[a-z0-9_]+|[\u4e00-\u9fff]', value)
    return words[:160]


def _norm(text: str) -> str:
    return ' '.join(str(text or '').lower().split())


def _source_hash(turn: SourceTurn, content: str) -> str:
    raw = json.dumps(
        {
            'content': content,
            'user_id': _safe_id(turn.user_id),
            'group_id': _safe_id(turn.group_id),
            'message_id': str(turn.message_id or ''),
            'source_type': turn.source_type,
            'source_id': turn.source_id,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _summarized_source_hash(*, content: str, subject_user_id: str, group_id: str, source_ids: list[str]) -> str:
    del source_ids
    raw = json.dumps(
        {
            'content': content,
            'subject_user_id': _safe_id(subject_user_id),
            'group_id': _safe_id(group_id),
            'mode': EXTRACTION_MODE_SUMMARIZER,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _evidence_ids(memory: dict[str, Any], evidence_turns: list[dict[str, Any]]) -> list[str]:
    explicit = [str(x).strip() for x in _as_list(memory.get('evidence_ids')) if str(x).strip()]
    derived: list[str] = []
    for turn in evidence_turns:
        for key in ('source_id', 'message_id'):
            value = str(turn.get(key) or '').strip()
            if value:
                derived.append(value)
    out: list[str] = []
    for value in explicit + derived:
        if value not in out:
            out.append(value[:160])
    return out


def _pin_summarizer_session_model() -> bool:
    path = OPENCLAW_QQMA_SESSIONS_PATH
    try:
        data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    entry = data.get(SUMMARIZER_SESSION_KEY)
    if not isinstance(entry, dict):
        entry = {'label': SUMMARIZER_SESSION_KEY}
    entry['label'] = str(entry.get('label') or SUMMARIZER_SESSION_KEY)
    entry['model'] = SUMMARIZER_MODEL
    entry['modelProvider'] = SUMMARIZER_MODEL_PROVIDER
    entry['modelOverride'] = SUMMARIZER_MODEL
    entry['updatedAt'] = int(time.time() * 1000)
    data[SUMMARIZER_SESSION_KEY] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    tmp.replace(path)
    return True


def _normalize_extraction_mode(value: str) -> str:
    raw = str(value or '').strip().lower().replace('-', '_')
    if raw in {'deterministic', 'deterministic_debug', 'debug', 'bootstrap'}:
        return EXTRACTION_MODE_DETERMINISTIC
    return EXTRACTION_MODE_SUMMARIZER


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _json_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value]
    try:
        raw = json.loads(str(value or '[]'))
    except Exception:
        return []
    return [str(item) for item in raw] if isinstance(raw, list) else []


def _json_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    try:
        raw = json.loads(str(value or '{}'))
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def _json_float_list(value: Any) -> list[float]:
    out: list[float] = []
    for item in _json_list(value):
        try:
            out.append(float(item))
        except Exception:
            continue
    return out


def _int_list(value: Any) -> list[int]:
    out: list[int] = []
    for item in _as_list(value):
        try:
            out.append(int(item))
        except Exception:
            continue
    return out


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except Exception:
        return 0.0


def _safe_id(value: Any) -> str:
    return ''.join(ch for ch in str(value or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64]


def _safe_timestamp(value: str) -> str:
    raw = str(value or '').strip()
    if raw:
        return raw[:40]
    return datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')


def main() -> int:
    parser = argparse.ArgumentParser(description='Build QQMA memory v2 L2 stable memory from group/user memory.')
    parser.add_argument('--user-id', default='')
    parser.add_argument('--group-id', default='')
    parser.add_argument('--max-source-files', type=int, default=DEFAULT_MAX_SOURCE_FILES)
    parser.add_argument('--max-items', type=int, default=DEFAULT_MAX_ITEMS)
    parser.add_argument('--db-path', default='')
    parser.add_argument('--append', action='store_true')
    parser.add_argument('--mode', choices=['summarizer', 'deterministic', 'deterministic_debug'], default='summarizer')
    parser.add_argument('--staging', action='store_true', default=True)
    parser.add_argument('--active', action='store_true', help='Write the selected build directly to the active L2 DB.')
    parser.add_argument('--llm-chunk-size', type=int, default=DEFAULT_LLM_CHUNK_SIZE)
    parser.add_argument('--llm-context-turns', type=int, default=DEFAULT_LLM_CONTEXT_TURNS)
    parser.add_argument('--max-llm-calls', type=int, default=DEFAULT_MAX_LLM_CALLS)
    parser.add_argument('--summarizer-timeout-seconds', type=int, default=DEFAULT_SUMMARIZER_TIMEOUT_SECONDS)
    parser.add_argument('--worker-url', default=DEFAULT_WORKER_URL)
    parser.add_argument('--maintenance', action='store_true', help='Run Phase 6 L2 dream maintenance on the selected DB.')
    parser.add_argument('--dry-run-maintenance', action='store_true')
    parser.add_argument('--rebuild-vector-index', action='store_true', help='Rebuild the derived Phase 11 L2 vector index for the selected active DB.')
    parser.add_argument('--status', action='store_true', help='Print QQMA memory v2 L2/profile status and quality counts.')
    parser.add_argument('--inspect', action='store_true', help='Inspect selected L2 rows without embeddings.')
    parser.add_argument('--inspect-status', default='active')
    parser.add_argument('--limit', type=int, default=20)
    args = parser.parse_args()
    if args.status:
        result = memory_v2_status(db_path=Path(args.db_path) if args.db_path else None)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get('ok') else 1
    if args.inspect:
        result = inspect_l2_memory(
            user_id=args.user_id,
            group_id=args.group_id,
            status=args.inspect_status,
            limit=args.limit,
            db_path=Path(args.db_path) if args.db_path else None,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get('ok') else 1
    if args.maintenance:
        result = run_l2_dream_maintenance(
            db_path=Path(args.db_path) if args.db_path else l2_db_path(),
            dry_run=bool(args.dry_run_maintenance),
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get('ok') else 1
    if args.rebuild_vector_index:
        result = rebuild_l2_vector_index(db_path=Path(args.db_path) if args.db_path else l2_db_path())
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get('ok') else 1
    result = build_l2_memory(
        user_id=args.user_id,
        group_id=args.group_id,
        max_source_files=args.max_source_files,
        max_items=args.max_items,
        db_path=Path(args.db_path) if args.db_path else None,
        replace_scope=not args.append,
        extraction_mode=args.mode,
        staging=not bool(args.active),
        llm_chunk_size=args.llm_chunk_size,
        llm_context_turns=args.llm_context_turns,
        max_llm_calls=args.max_llm_calls,
        summarizer_timeout_seconds=args.summarizer_timeout_seconds,
        worker_url=args.worker_url,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get('ok') else 1


if __name__ == '__main__':
    raise SystemExit(main())
