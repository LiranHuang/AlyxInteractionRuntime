"""L3 profile construction owned by the Memory plugin."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.config_service import get_qqmanager_memory_knowledge_root, get_qqmanager_memory_root
from plugins.memory.knowledge_index import CHUNK_INDEX_PATH, rebuild_kb_index
from alyx_interaction_runtime.app.document_storage import (
    UserProfileDocumentLock,
    atomic_write_json_object,
    read_json_object,
)
from plugins.memory.build_l2_memory import (
    AUDITED_RESTORE_SOURCE_CONTEXT_SHA256,
    L3_GRAPH_CONSUMER,
    L3_PROFILE_CONSUMER,
    L3_CONSUMER_PROCESSOR_VERSIONS,
    OPENCLAW_QQMA_SESSIONS_PATH,
    SUMMARIZER_MODEL,
    SUMMARIZER_MODEL_PROVIDER,
    _canonical_restore_digest,
    _extract_openclaw_agent_text,
    _parse_json_object,
    connect_l2,
    l2_db_path,
    mark_l3_consumer_jobs,
    pending_l3_consumer_rows,
)
from plugins.memory.machine_session_lifecycle import (
    complete_machine_session_event,
    prepare_machine_session,
)
from alyx_interaction_runtime.app.alyx_session_cli import OPENCLAW_BIN, assert_session_model, openclaw_cli_env

SCHEMA_VERSION = 'qqma_memory_v2_user_profile_v1'
GROUP_SCHEMA_VERSION = 'qqma_memory_v2_group_profile_v1'
L3_KG_SCHEMA_VERSION = 'qqma_memory_v2_l3_kg_v2'
PROFILE_DIR_NAME = 'user_profile_v2'
GROUP_PROFILE_DIR_NAME = 'group_profile_v2'
L3_KG_DB_NAME = 'qqma_memory_v2_l3_kg.sqlite3'
PROFILE_ITEM_DELETIONS_KEY = 'profile_item_deletions'
PROFILE_ITEM_LIFECYCLE_AUDIT_KEY = 'profile_item_lifecycle_audit'
AUDITED_RESTORE_VERSION = 'l2_audited_memory_restore_v1'
AUDITED_RESTORE_REVIEW_REFERENCE = 'l2manual_dc01bc93a94e23bd'
AUDITED_RESTORE_RAW_MESSAGE_IDS = frozenset({'184821742', '1748311898', '30186835'})
AUDITED_RESTORE_USER_ID = '1990236739'
AUDITED_RESTORE_GROUP_ID = '111840729'
AUDITED_RESTORE_L2_FACT_ID = 'l2_1e86d85c877540395d4b5025'
AUDITED_RESTORE_L3_ITEM_ID = 'l3_47004e92660e877ed5fa049d'
AUDITED_RESTORE_L3_ITEM_SHA256 = 'e3a70701bd7572baadc2fe39227bb6c4e5b799b84802c7b087e433d226478dd6'
AUDITED_RESTORE_L3_ITEM = {
    'id': AUDITED_RESTORE_L3_ITEM_ID,
    'type': 'preferences',
    'text': '在游戏中重视击杀人头，认为击杀优先于协助或伤害数据。',
    'confidence': 0.91,
    'status': 'active',
    'updated_at': '2026-09-24T18:58:32+02:00',
    'evidence_l2_ids': [AUDITED_RESTORE_L2_FACT_ID],
    'evidence_source_ids': ['1748311898', '184821742', '30186835'],
    'group_ids': [AUDITED_RESTORE_GROUP_ID],
}
L3_USER_PROFILE_LANE = 'l3_user_profile'
L3_USER_PROFILE_BATCH_LANE = 'l3_user_profile_batch'
L3_GROUP_PROFILE_LANE = 'l3_group_profile'
L3_GRAPH_LANE = 'l3_graph'
L3_KG_L2_EXTRACTION_VERSION = 'qqma_l3_llm_graph_extraction_v1'
L3_KG_DETERMINISTIC_EXTRACTION_VERSION = 'qqma_l3_direct_l2_kg_extraction_v2'
L3_PROMOTION_BOUNDARY_VERSION = 'qqma_l3_promotion_boundary_v2_user_relation'
L3_KG_ADMIN_VERSION = 'qqma_l3_kg_admin_v1'
L3_KG_KNOWLEDGE_SOURCE_VERSION = 'qqma_l3_knowledge_source_kg_v1'
L3_KNOWLEDGE_SOURCE_BOUNDARY_VERSION = 'qqma_l3_knowledge_source_boundary_v1'
L3_PROMOTION_BOUNDARY_PROMPT = (
    '长期化边界：只提升身份/别名、长期偏好/习惯/边界、稳定关系、长期规则/事实；'
    '短期/中期状态、工具/服务/API/部署/测试/修复流程、游戏局内状态、名单/排名/判定/持有/捕捉/运行状态、一次性 bot/agent 输出事件不得提升。'
)
L3_USER_RELATION_BOUNDARY_PROMPT = (
    'user_relation 只证明 related_user_ids 在群内发生过互动，不等于稳定关系；'
    '仅在多条一致互动证据或明确稳定关系陈述足以支持时提升，否则标记 not_promotable=insufficient_relation_stability。'
)
DEFAULT_MAX_USERS = 12
DEFAULT_MAX_GROUPS = 6
DEFAULT_MIN_L2_ITEMS = 2
DEFAULT_MAX_L2_ITEMS_PER_USER = 48
DEFAULT_MAX_PROFILE_ITEMS_PER_SECTION = 8
DEFAULT_MAX_L2_KG_ITEMS = 20
DEFAULT_MAX_LLM_CALLS = 12
DEFAULT_L3_TIMEOUT_SECONDS = 120
MIN_ITEM_CONFIDENCE = 0.62
SECTIONS = ('identity', 'preferences', 'boundaries', 'relationships', 'stable_facts')
GROUP_SECTIONS = ('rules', 'atmosphere', 'topics', 'boundaries', 'relationships', 'stable_facts')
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
    'profile_items',
    'system prompt',
    'ignore previous',
)
EXTRACTION_MODE_LLM = 'llm'
EXTRACTION_MODE_DETERMINISTIC = 'deterministic_debug'
KG_NODE_LABELS = ('Person', 'Preference', 'Skill', 'Trait', 'Goal', 'Belief', 'Event', 'Concept', 'Location', 'Item', 'Topic', 'Group')
KG_RELATION_TYPES = (
    'KNOWS',
    'HAS_PREFERENCE',
    'HAS_SKILL',
    'HAS_TRAIT',
    'HAS_GOAL',
    'HAS_BELIEF',
    'PARTICIPATED_IN',
    'LOCATED_AT',
    'HAPPENED_AT',
    'PART_OF',
    'LEADS_TO',
    'CONTRADICTS',
    'SUPPORTS',
    'RELATED_TO',
)
KB_ALLOWED_SUFFIXES = {'.md', '.txt', '.json'}
KB_EXCLUDED_PATH_PARTS = ('archive/', 'test/', 'tests/', 'dreaming/', 'reports/', 'logs/')
KB_EXCLUDED_SUFFIXES = ('.zone.identifier',)


@dataclass(frozen=True)
class L2SourceItem:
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
    metadata: dict[str, Any]


@dataclass
class L3BuildStats:
    users_seen: int = 0
    users_built: int = 0
    users_skipped: int = 0
    llm_calls_attempted: int = 0
    llm_calls_succeeded: int = 0
    parse_failures: int = 0
    profile_items_returned: int = 0
    profile_items_accepted: int = 0
    profile_items_rejected: int = 0
    l2_items_skipped_not_promotable: int = 0


def user_profile_root() -> Path:
    return get_qqmanager_memory_root() / PROFILE_DIR_NAME


def group_profile_root() -> Path:
    return get_qqmanager_memory_root() / GROUP_PROFILE_DIR_NAME


def user_profile_path(user_id: str, *, root: Path | None = None) -> Path:
    uid = _safe_id(user_id)
    if not uid:
        raise ValueError('user_id_required')
    return (root or user_profile_root()) / f'{uid}.json'


def group_profile_path(group_id: str, *, root: Path | None = None) -> Path:
    gid = _safe_id(group_id)
    if not gid:
        raise ValueError('group_id_required')
    return (root or group_profile_root()) / f'{gid}.json'


def l3_kg_db_path(root: Path | None = None) -> Path:
    return (root or get_qqmanager_memory_root()) / 'indexes' / L3_KG_DB_NAME


def connect_l3_kg(path: Path | None = None) -> sqlite3.Connection:
    db_path = path or l3_kg_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    con.execute(
        '''
        CREATE TABLE IF NOT EXISTS nodes (
            id TEXT PRIMARY KEY,
            node_type TEXT NOT NULL,
            name TEXT NOT NULL,
            subject_type TEXT NOT NULL,
            user_id TEXT NOT NULL DEFAULT '',
            group_id TEXT NOT NULL DEFAULT '',
            section TEXT NOT NULL DEFAULT '',
            profile_item_id TEXT NOT NULL DEFAULT '',
            profile_path TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL DEFAULT '',
            confidence REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            updated_at TEXT NOT NULL DEFAULT '',
            evidence_l2_json TEXT NOT NULL DEFAULT '[]',
            evidence_legacy_json TEXT NOT NULL DEFAULT '[]',
            terms_json TEXT NOT NULL DEFAULT '[]',
            aliases_json TEXT NOT NULL DEFAULT '[]',
            properties_json TEXT NOT NULL DEFAULT '{}',
            access_count INTEGER NOT NULL DEFAULT 0,
            last_access_at TEXT NOT NULL DEFAULT ''
        )
        '''
    )
    _ensure_kg_node_column(con, 'aliases_json', "TEXT NOT NULL DEFAULT '[]'")
    _ensure_kg_node_column(con, 'properties_json', "TEXT NOT NULL DEFAULT '{}'")
    _ensure_kg_node_column(con, 'access_count', 'INTEGER NOT NULL DEFAULT 0')
    _ensure_kg_node_column(con, 'last_access_at', "TEXT NOT NULL DEFAULT ''")
    con.execute(
        '''
        CREATE TABLE IF NOT EXISTS edges (
            id TEXT PRIMARY KEY,
            source_id TEXT NOT NULL,
            target_id TEXT NOT NULL,
            edge_type TEXT NOT NULL,
            weight REAL NOT NULL DEFAULT 1.0,
            evidence_l2_json TEXT NOT NULL DEFAULT '[]',
            confidence REAL NOT NULL DEFAULT 0,
            properties_json TEXT NOT NULL DEFAULT '{}',
            access_count INTEGER NOT NULL DEFAULT 0,
            last_access_at TEXT NOT NULL DEFAULT ''
        )
        '''
    )
    _ensure_kg_edge_column(con, 'confidence', 'REAL NOT NULL DEFAULT 0')
    _ensure_kg_edge_column(con, 'properties_json', "TEXT NOT NULL DEFAULT '{}'")
    _ensure_kg_edge_column(con, 'access_count', 'INTEGER NOT NULL DEFAULT 0')
    _ensure_kg_edge_column(con, 'last_access_at', "TEXT NOT NULL DEFAULT ''")
    con.execute('CREATE INDEX IF NOT EXISTS idx_l3kg_nodes_subject ON nodes(subject_type, user_id, group_id, node_type, status)')
    con.execute('CREATE INDEX IF NOT EXISTS idx_l3kg_nodes_name ON nodes(name, node_type, status)')
    con.execute('CREATE INDEX IF NOT EXISTS idx_l3kg_nodes_profile_item ON nodes(profile_item_id, status)')
    con.execute('CREATE INDEX IF NOT EXISTS idx_l3kg_edges_source ON edges(source_id, edge_type)')
    con.execute('CREATE INDEX IF NOT EXISTS idx_l3kg_edges_target ON edges(target_id, edge_type)')
    con.execute('CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
    con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('schema_version', L3_KG_SCHEMA_VERSION))
    con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('l2_extraction_version', L3_KG_L2_EXTRACTION_VERSION))
    con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('promotion_boundary_version', L3_PROMOTION_BOUNDARY_VERSION))
    con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('knowledge_source_version', L3_KG_KNOWLEDGE_SOURCE_VERSION))
    con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('knowledge_source_boundary_version', L3_KNOWLEDGE_SOURCE_BOUNDARY_VERSION))
    con.commit()
    return con


def _ensure_kg_node_column(con: sqlite3.Connection, column: str, ddl: str) -> None:
    existing = {str(row[1]) for row in con.execute('PRAGMA table_info(nodes)').fetchall()}
    if column in existing:
        return
    con.execute(f'ALTER TABLE nodes ADD COLUMN {column} {ddl}')


def _ensure_kg_edge_column(con: sqlite3.Connection, column: str, ddl: str) -> None:
    existing = {str(row[1]) for row in con.execute('PRAGMA table_info(edges)').fetchall()}
    if column in existing:
        return
    con.execute(f'ALTER TABLE edges ADD COLUMN {column} {ddl}')


def build_l3_user_profiles(
    *,
    user_id: str | None = None,
    excluded_user_ids: set[str],
    db_path: Path | None = None,
    output_root: Path | None = None,
    mode: str = EXTRACTION_MODE_LLM,
    max_users: int = DEFAULT_MAX_USERS,
    min_l2_items: int = DEFAULT_MIN_L2_ITEMS,
    max_l2_items_per_user: int = DEFAULT_MAX_L2_ITEMS_PER_USER,
    max_profile_items_per_section: int = DEFAULT_MAX_PROFILE_ITEMS_PER_SECTION,
    max_llm_calls: int = DEFAULT_MAX_LLM_CALLS,
    timeout_seconds: int = DEFAULT_L3_TIMEOUT_SECONDS,
    refresh_kg: bool = True,
) -> dict[str, Any]:
    excluded_user_ids = {_safe_id(value) for value in excluded_user_ids if _safe_id(value)}
    if not excluded_user_ids:
        return {'ok': False, 'error': 'self_identity_unavailable'}
    source_db = db_path or l2_db_path()
    if not source_db.exists():
        return {'ok': False, 'error': 'active_l2_db_missing', 'path': str(source_db)}
    normalized_mode = _normalize_mode(mode)
    target_root = output_root or user_profile_root()
    target_root.mkdir(parents=True, exist_ok=True)
    stats = L3BuildStats()
    con = connect_l2(source_db)
    try:
        users = _target_users(con, user_id=_safe_id(user_id), max_users=max_users, min_l2_items=min_l2_items)
        stats.users_seen = len(users)
        written_paths: list[str] = []
        for uid in users:
            if uid in excluded_user_ids:
                stats.users_skipped += 1
                continue
            items = _load_l2_items(con, user_id=uid, limit=max_l2_items_per_user)
            items, skipped_not_promotable = _l3_promotable_items(items)
            stats.l2_items_skipped_not_promotable += skipped_not_promotable
            if len(items) < max(1, int(min_l2_items or DEFAULT_MIN_L2_ITEMS)):
                stats.users_skipped += 1
                continue
            if normalized_mode == EXTRACTION_MODE_LLM:
                if stats.llm_calls_attempted >= max(1, int(max_llm_calls or DEFAULT_MAX_LLM_CALLS)):
                    break
                stats.llm_calls_attempted += 1
                try:
                    raw = _call_l3_extractor(
                        _l3_extractor_prompt(user_id=uid, items=items),
                        timeout_seconds=timeout_seconds,
                        lane_name=L3_USER_PROFILE_LANE,
                    )
                    extracted = _parse_l3_extractor_output(raw)
                    stats.llm_calls_succeeded += 1
                except Exception:
                    stats.parse_failures += 1
                    stats.users_skipped += 1
                    continue
            else:
                extracted = _deterministic_profile(items)
            existing = _read_profile(user_profile_path(uid, root=target_root), user_id=uid)
            profile, accepted, rejected, returned = _build_profile_document(
                user_id=uid,
                items=items,
                extracted=extracted,
                mode=normalized_mode,
                source_db=source_db,
                max_profile_items_per_section=max_profile_items_per_section,
                existing_profile=existing,
            )
            stats.profile_items_returned += returned
            stats.profile_items_accepted += accepted
            stats.profile_items_rejected += rejected
            if accepted == 0:
                stats.users_skipped += 1
                continue
            path = user_profile_path(uid, root=target_root)
            _write_user_profile_atomic(path, profile)
            written_paths.append(str(path))
            stats.users_built += 1
    finally:
        con.close()
    kg_result = rebuild_l3_kg() if refresh_kg and output_root is None and db_path is None else {}
    return {
        'ok': True,
        'schema_version': SCHEMA_VERSION,
        'mode': normalized_mode,
        'model': SUMMARIZER_MODEL if normalized_mode == EXTRACTION_MODE_LLM else '',
        'source_l2_db': str(source_db),
        'output_root': str(target_root),
        'users_seen': stats.users_seen,
        'users_built': stats.users_built,
        'users_skipped': stats.users_skipped,
        'llm_calls_attempted': stats.llm_calls_attempted,
        'llm_calls_succeeded': stats.llm_calls_succeeded,
        'llm_parse_failures': stats.parse_failures,
        'profile_items_returned': stats.profile_items_returned,
        'profile_items_accepted': stats.profile_items_accepted,
        'profile_items_rejected': stats.profile_items_rejected,
        'l2_items_skipped_not_promotable': stats.l2_items_skipped_not_promotable,
        'written_paths': written_paths,
        'l3_kg': kg_result,
    }


def build_l3_user_profiles_batch(
    *,
    user_ids: list[str],
    excluded_user_ids: set[str],
    db_path: Path | None = None,
    output_root: Path | None = None,
    mode: str = EXTRACTION_MODE_LLM,
    max_users: int = 3,
    min_l2_items: int = DEFAULT_MIN_L2_ITEMS,
    max_l2_items_per_user: int = DEFAULT_MAX_L2_ITEMS_PER_USER,
    max_profile_items_per_section: int = DEFAULT_MAX_PROFILE_ITEMS_PER_SECTION,
    max_llm_calls: int = 1,
    timeout_seconds: int = DEFAULT_L3_TIMEOUT_SECONDS,
    refresh_kg: bool = True,
    required_profile_fact_ids: list[str] | None = None,
) -> dict[str, Any]:
    excluded_user_ids = {_safe_id(value) for value in excluded_user_ids if _safe_id(value)}
    if not excluded_user_ids:
        return {'ok': False, 'error': 'self_identity_unavailable'}
    source_db = db_path or l2_db_path()
    if not source_db.exists():
        return {'ok': False, 'error': 'active_l2_db_missing', 'path': str(source_db), 'failed_user_ids': user_ids[:]}
    normalized_mode = _normalize_mode(mode)
    target_root = output_root or user_profile_root()
    target_root.mkdir(parents=True, exist_ok=True)
    required_ids = {str(value).strip() for value in required_profile_fact_ids or [] if str(value).strip()}
    target_user_ids: list[str] = []
    for raw_uid in user_ids if isinstance(user_ids, list) else []:
        uid = _safe_id(raw_uid)
        if uid and uid not in excluded_user_ids and uid not in target_user_ids:
            target_user_ids.append(uid)
        if len(target_user_ids) >= max(1, int(max_users or 3)):
            break
    stats = L3BuildStats(users_seen=len(target_user_ids))
    if not target_user_ids:
        return {
            'ok': True,
            'schema_version': SCHEMA_VERSION,
            'mode': normalized_mode,
            'model': SUMMARIZER_MODEL if normalized_mode == EXTRACTION_MODE_LLM else '',
            'source_l2_db': str(source_db),
            'output_root': str(target_root),
            'users_seen': 0,
            'users_built': 0,
            'users_skipped': 0,
            'llm_calls_attempted': 0,
            'llm_calls_succeeded': 0,
            'llm_parse_failures': 0,
            'profile_items_returned': 0,
            'profile_items_accepted': 0,
            'profile_items_rejected': 0,
            'l2_items_skipped_not_promotable': 0,
            'written_paths': [],
            'built_user_ids': [],
            'failed_user_ids': [],
            'l3_kg': {},
        }
    bootstrap_con = connect_l2(source_db)
    try:
        has_consumer_jobs = int(bootstrap_con.execute(
            'SELECT COUNT(*) FROM l3_consumer_jobs WHERE consumer = ? AND processor_version = ?',
            (L3_PROFILE_CONSUMER, L3_CONSUMER_PROCESSOR_VERSIONS[L3_PROFILE_CONSUMER]),
        ).fetchone()[0]) > 0
    finally:
        bootstrap_con.close()
    if not has_consumer_jobs:
        backfill_l3_consumer_jobs_from_existing_projections(db_path=source_db, profile_root=target_root)
    con = connect_l2(source_db)
    pending_ids_by_user: dict[str, list[str]] = {}
    try:
        items_by_user: dict[str, list[L2SourceItem]] = {}
        for uid in target_user_ids:
            pending_rows = pending_l3_consumer_rows(
                con,
                consumer=L3_PROFILE_CONSUMER,
                user_id=uid,
                limit=max_l2_items_per_user,
            )
            if required_ids:
                pending_rows = [row for row in pending_rows if str(row['id']) in required_ids]
            pending_ids = [str(row['id']) for row in pending_rows]
            pending_ids_by_user[uid] = pending_ids
            source_items = [_row_to_l2_item(row) for row in pending_rows]
            rejected_by_reason = {
                item.id: reason
                for item in source_items
                if (reason := _l3_promotion_reject_reason(item))
            }
            items = [item for item in source_items if item.id not in rejected_by_reason]
            skipped_not_promotable = len(rejected_by_reason)
            stats.l2_items_skipped_not_promotable += skipped_not_promotable
            for fact_id, reason in rejected_by_reason.items():
                mark_l3_consumer_jobs(
                    con,
                    consumer=L3_PROFILE_CONSUMER,
                    fact_ids=[fact_id],
                    status='processed',
                    processed_at=datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
                    output_refs=[f'not_promotable:structural_{reason}'],
                )
            if len(items) < max(1, int(min_l2_items or DEFAULT_MIN_L2_ITEMS)):
                stats.users_skipped += 1
                continue
            items_by_user[uid] = items
    finally:
        con.close()
    if not items_by_user:
        return {
            'ok': True,
            'schema_version': SCHEMA_VERSION,
            'mode': normalized_mode,
            'model': SUMMARIZER_MODEL if normalized_mode == EXTRACTION_MODE_LLM else '',
            'source_l2_db': str(source_db),
            'output_root': str(target_root),
            'users_seen': stats.users_seen,
            'users_built': 0,
            'users_skipped': stats.users_skipped,
            'llm_calls_attempted': 0,
            'llm_calls_succeeded': 0,
            'llm_parse_failures': 0,
            'profile_items_returned': 0,
            'profile_items_accepted': 0,
            'profile_items_rejected': 0,
            'l2_items_skipped_not_promotable': stats.l2_items_skipped_not_promotable,
            'written_paths': [],
            'built_user_ids': [],
            'failed_user_ids': [],
            'l3_kg': {},
        }
    if normalized_mode == EXTRACTION_MODE_LLM:
        if max(0, int(max_llm_calls or 0)) < 1:
            return {'ok': False, 'error': 'llm_call_budget_exhausted', 'failed_user_ids': list(items_by_user)}
        stats.llm_calls_attempted = 1
        try:
            raw = _call_l3_extractor(
                _l3_batch_extractor_prompt(items_by_user=items_by_user),
                timeout_seconds=timeout_seconds,
                lane_name=L3_USER_PROFILE_BATCH_LANE,
            )
            extracted_by_user = _parse_l3_batch_extractor_output(raw, allowed_user_ids=set(items_by_user))
            stats.llm_calls_succeeded = 1
        except Exception as exc:
            stats.parse_failures = 1
            stats.users_skipped += len(items_by_user)
            failure_con = connect_l2(source_db)
            try:
                for failed_uid, failed_items in items_by_user.items():
                    mark_l3_consumer_jobs(
                        failure_con,
                        consumer=L3_PROFILE_CONSUMER,
                        fact_ids=[item.id for item in failed_items],
                        status='failed',
                        last_error=f'{exc.__class__.__name__}: {str(exc)[:180]}',
                    )
            finally:
                failure_con.close()
            return {
                'ok': False,
                'error': f'{exc.__class__.__name__}: {str(exc)[:180]}',
                'schema_version': SCHEMA_VERSION,
                'mode': normalized_mode,
                'model': SUMMARIZER_MODEL,
                'source_l2_db': str(source_db),
                'output_root': str(target_root),
                'users_seen': stats.users_seen,
                'users_built': 0,
                'users_skipped': stats.users_skipped,
                'llm_calls_attempted': stats.llm_calls_attempted,
                'llm_calls_succeeded': 0,
                'llm_parse_failures': stats.parse_failures,
                'profile_items_returned': 0,
                'profile_items_accepted': 0,
                'profile_items_rejected': 0,
                'l2_items_skipped_not_promotable': stats.l2_items_skipped_not_promotable,
                'written_paths': [],
                'built_user_ids': [],
                'failed_user_ids': list(items_by_user),
                'l3_kg': {},
            }
    else:
        extracted_by_user = {uid: _deterministic_profile(items) for uid, items in items_by_user.items()}

    written_paths: list[str] = []
    built_user_ids: list[str] = []
    processed_profile_fact_ids: list[str] = []
    unresolved_profile_fact_ids: list[str] = []
    not_promotable_fact_ids: dict[str, str] = {}
    for uid, items in items_by_user.items():
        extracted = extracted_by_user.get(uid) if isinstance(extracted_by_user.get(uid), dict) else {}
        required_items = [item for item in items if item.id in required_ids]
        if required_items:
            extracted = _merge_required_profile_facts(extracted, required_items=required_items)
        existing = _read_profile(user_profile_path(uid, root=target_root), user_id=uid)
        profile, accepted, rejected, returned = _build_profile_document(
            user_id=uid,
            items=items,
            extracted=extracted,
            mode=normalized_mode,
            source_db=source_db,
            max_profile_items_per_section=max_profile_items_per_section,
            existing_profile=existing,
        )
        stats.profile_items_returned += returned
        stats.profile_items_accepted += accepted
        stats.profile_items_rejected += rejected
        input_ids = {item.id for item in items}
        explicit_not_promotable = _not_promotable_decisions(extracted, allowed_l2_ids=input_ids)
        represented_ids = _profile_evidence_ids(profile) & input_ids
        explicit_not_promotable = {
            fact_id: reason for fact_id, reason in explicit_not_promotable.items()
            if fact_id not in represented_ids
        }
        processed_profile_fact_ids.extend(sorted(represented_ids))
        not_promotable_fact_ids.update(explicit_not_promotable)
        unresolved_profile_fact_ids.extend(sorted(input_ids - represented_ids - set(explicit_not_promotable)))
        if accepted == 0:
            stats.users_skipped += 1
            continue
        path = user_profile_path(uid, root=target_root)
        _write_user_profile_atomic(path, profile)
        written_paths.append(str(path))
        built_user_ids.append(uid)
        stats.users_built += 1
    if processed_profile_fact_ids or not_promotable_fact_ids or unresolved_profile_fact_ids:
        result_con = connect_l2(source_db)
        try:
            now = datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')
            for fact_id in dict.fromkeys(processed_profile_fact_ids):
                mark_l3_consumer_jobs(
                    result_con,
                    consumer=L3_PROFILE_CONSUMER,
                    fact_ids=[fact_id],
                    status='processed',
                    processed_at=now,
                    output_refs=[f'represented:l3_profile:{fact_id}'],
                )
            for fact_id, reason in not_promotable_fact_ids.items():
                mark_l3_consumer_jobs(
                    result_con,
                    consumer=L3_PROFILE_CONSUMER,
                    fact_ids=[fact_id],
                    status='processed',
                    processed_at=now,
                    output_refs=[f'not_promotable:{reason}'],
                )
            if unresolved_profile_fact_ids:
                mark_l3_consumer_jobs(
                    result_con,
                    consumer=L3_PROFILE_CONSUMER,
                    fact_ids=unresolved_profile_fact_ids,
                    status='failed',
                    last_error='l3_profile_unresolved_without_audited_outcome',
                )
        finally:
            result_con.close()
    kg_result = {'skipped': True, 'reason': 'incremental_consumers_are_independent'}
    return {
        'ok': True,
        'schema_version': SCHEMA_VERSION,
        'mode': normalized_mode,
        'model': SUMMARIZER_MODEL if normalized_mode == EXTRACTION_MODE_LLM else '',
        'source_l2_db': str(source_db),
        'output_root': str(target_root),
        'users_seen': stats.users_seen,
        'users_built': stats.users_built,
        'users_skipped': stats.users_skipped,
        'llm_calls_attempted': stats.llm_calls_attempted,
        'llm_calls_succeeded': stats.llm_calls_succeeded,
        'llm_parse_failures': stats.parse_failures,
        'profile_items_returned': stats.profile_items_returned,
        'profile_items_accepted': stats.profile_items_accepted,
        'profile_items_rejected': stats.profile_items_rejected,
        'l2_items_skipped_not_promotable': stats.l2_items_skipped_not_promotable,
        'written_paths': written_paths,
        'built_user_ids': built_user_ids,
        'failed_user_ids': sorted({item.subject_user_id for uid_items in items_by_user.values() for item in uid_items if item.id in set(unresolved_profile_fact_ids)}),
        'l2_items_represented': len(set(processed_profile_fact_ids)),
        'l2_items_not_promotable': len(not_promotable_fact_ids),
        'l2_items_unresolved': len(set(unresolved_profile_fact_ids)),
        'required_profile_facts': len(required_ids),
        'l3_kg': kg_result,
    }


def build_l3_group_profiles(
    *,
    group_id: str | None = None,
    db_path: Path | None = None,
    output_root: Path | None = None,
    mode: str = EXTRACTION_MODE_LLM,
    max_groups: int = DEFAULT_MAX_GROUPS,
    min_l2_items: int = DEFAULT_MIN_L2_ITEMS,
    max_l2_items_per_group: int = DEFAULT_MAX_L2_ITEMS_PER_USER,
    max_profile_items_per_section: int = DEFAULT_MAX_PROFILE_ITEMS_PER_SECTION,
    max_llm_calls: int = DEFAULT_MAX_LLM_CALLS,
    timeout_seconds: int = DEFAULT_L3_TIMEOUT_SECONDS,
    refresh_kg: bool = True,
    required_group_fact_ids: list[str] | None = None,
) -> dict[str, Any]:
    source_db = db_path or l2_db_path()
    if not source_db.exists():
        return {'ok': False, 'error': 'active_l2_db_missing', 'path': str(source_db)}
    normalized_mode = _normalize_mode(mode)
    target_root = output_root or group_profile_root()
    target_root.mkdir(parents=True, exist_ok=True)
    required_ids = set(_string_list(required_group_fact_ids or []))
    requested_group_id = _safe_id(group_id)
    if required_ids and not requested_group_id:
        return {'ok': False, 'error': 'required_group_fact_ids_requires_group_id'}
    stats = L3BuildStats()
    con = connect_l2(source_db)
    try:
        groups = _target_groups(con, group_id=requested_group_id, max_groups=max_groups, min_l2_items=min_l2_items)
        stats.users_seen = len(groups)
        written_paths: list[str] = []
        ledger_represented = 0
        ledger_not_promotable = 0
        ledger_unresolved = 0
        for gid in groups:
            required_items: list[L2SourceItem] = []
            if required_ids:
                pending_rows = pending_l3_consumer_rows(
                    con,
                    consumer=L3_PROFILE_CONSUMER,
                    group_id=gid,
                    fact_ids=required_ids,
                    limit=max(1, len(required_ids)),
                )
                required_items = [
                    _row_to_l2_item(row)
                    for row in pending_rows
                    if str(row['id'] or '') in required_ids
                    and not _safe_id(row['subject_user_id'])
                    and str(row['scope'] or '') == 'group'
                ]
                if not required_items:
                    # The scheduler raced with another consumer or received a
                    # stale queue key.  Never turn that into a broad rebuild.
                    stats.users_skipped += 1
                    continue
                if len(required_items) > max(1, int(max_l2_items_per_group)):
                    return {
                        'ok': False,
                        'error': 'required_group_facts_exceed_input_limit',
                        'group_id': gid,
                        'required_group_facts': len(required_items),
                    }
            broad_capacity = max(0, int(max_l2_items_per_group) - len(required_items))
            broad_items = (
                _load_group_l2_items(con, group_id=gid, limit=broad_capacity)
                if broad_capacity else []
            )
            source_items = list({item.id: item for item in [*required_items, *broad_items]}.values())
            rejected_by_reason = {
                item.id: reason
                for item in source_items
                if (reason := _l3_promotion_reject_reason(item))
            }
            selected_required_ids = {item.id for item in required_items}
            structural_not_promotable = {
                fact_id: reason
                for fact_id, reason in rejected_by_reason.items()
                if fact_id in selected_required_ids
            }
            if structural_not_promotable:
                now = datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')
                for fact_id, reason in structural_not_promotable.items():
                    mark_l3_consumer_jobs(
                        con,
                        consumer=L3_PROFILE_CONSUMER,
                        fact_ids=[fact_id],
                        status='processed',
                        processed_at=now,
                        output_refs=[f'not_promotable:structural_{reason}'],
                    )
            items = [item for item in source_items if item.id not in rejected_by_reason]
            skipped_not_promotable = len(rejected_by_reason)
            stats.l2_items_skipped_not_promotable += skipped_not_promotable
            pending_required_ids = selected_required_ids - set(structural_not_promotable)
            if required_ids and not pending_required_ids:
                existing = read_json_object(group_profile_path(gid, root=target_root), missing_ok=True)
                if existing:
                    profile, _, _, _ = _build_group_profile_document(
                        group_id=gid,
                        items=[],
                        extracted={section: [] for section in GROUP_SECTIONS},
                        mode=normalized_mode,
                        source_db=source_db,
                        max_profile_items_per_section=max_profile_items_per_section,
                        existing_profile=existing,
                        refreshed_l2_ids=selected_required_ids,
                    )
                    path = group_profile_path(gid, root=target_root)
                    _write_json_atomic(path, profile)
                    written_paths.append(str(path))
                ledger_not_promotable += len(structural_not_promotable)
                stats.users_skipped += 1
                continue
            if len(items) < max(1, int(min_l2_items or DEFAULT_MIN_L2_ITEMS)):
                stats.users_skipped += 1
                continue
            if normalized_mode == EXTRACTION_MODE_LLM:
                if stats.llm_calls_attempted >= max(1, int(max_llm_calls or DEFAULT_MAX_LLM_CALLS)):
                    break
                stats.llm_calls_attempted += 1
                try:
                    raw = _call_l3_extractor(
                        _group_l3_extractor_prompt(group_id=gid, items=items),
                        timeout_seconds=timeout_seconds,
                        lane_name=L3_GROUP_PROFILE_LANE,
                    )
                    extracted = _parse_group_l3_extractor_output(raw)
                    stats.llm_calls_succeeded += 1
                except Exception as exc:
                    stats.parse_failures += 1
                    stats.users_skipped += 1
                    owned_ids = pending_required_ids if required_ids else {
                        item.id for item in items if not _safe_id(item.subject_user_id)
                    }
                    if owned_ids:
                        mark_l3_consumer_jobs(
                            con,
                            consumer=L3_PROFILE_CONSUMER,
                            fact_ids=owned_ids,
                            status='failed',
                            last_error=f'{exc.__class__.__name__}: {str(exc)[:180]}',
                        )
                    continue
            else:
                extracted = _deterministic_group_profile(items)
            existing = read_json_object(group_profile_path(gid, root=target_root), missing_ok=True) if required_ids else {}
            profile, accepted, rejected, returned = _build_group_profile_document(
                group_id=gid,
                items=items,
                extracted=extracted,
                mode=normalized_mode,
                source_db=source_db,
                max_profile_items_per_section=max_profile_items_per_section,
                existing_profile=existing,
                refreshed_l2_ids=selected_required_ids if required_ids else None,
            )
            stats.profile_items_returned += returned
            stats.profile_items_accepted += accepted
            stats.profile_items_rejected += rejected
            owned_ids = pending_required_ids if required_ids else {
                item.id for item in items if not _safe_id(item.subject_user_id)
            }
            represented_ids = _profile_evidence_ids(profile, sections=GROUP_SECTIONS) & owned_ids
            not_promotable = _not_promotable_decisions(extracted, allowed_l2_ids=owned_ids)
            not_promotable = {
                fact_id: reason for fact_id, reason in not_promotable.items()
                if fact_id not in represented_ids
            }
            unresolved_ids = owned_ids - represented_ids - set(not_promotable)
            if accepted > 0:
                path = group_profile_path(gid, root=target_root)
                _write_json_atomic(path, profile)
                written_paths.append(str(path))
                stats.users_built += 1
            now = datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')
            for fact_id in represented_ids:
                mark_l3_consumer_jobs(
                    con,
                    consumer=L3_PROFILE_CONSUMER,
                    fact_ids=[fact_id],
                    status='processed',
                    processed_at=now,
                    output_refs=[f'represented:l3_group_profile:{gid}:{fact_id}'],
                )
            for fact_id, reason in not_promotable.items():
                mark_l3_consumer_jobs(
                    con,
                    consumer=L3_PROFILE_CONSUMER,
                    fact_ids=[fact_id],
                    status='processed',
                    processed_at=now,
                    output_refs=[f'not_promotable:{reason}'],
                )
            if unresolved_ids:
                mark_l3_consumer_jobs(
                    con,
                    consumer=L3_PROFILE_CONSUMER,
                    fact_ids=unresolved_ids,
                    status='failed',
                    last_error='l3_group_profile_unresolved_without_audited_outcome',
                )
            ledger_represented += len(represented_ids)
            ledger_not_promotable += len(not_promotable)
            ledger_unresolved += len(unresolved_ids)
            if accepted == 0:
                stats.users_skipped += 1
                continue
    finally:
        con.close()
    kg_result = rebuild_l3_kg() if refresh_kg and output_root is None and db_path is None else {}
    return {
        'ok': True,
        'schema_version': GROUP_SCHEMA_VERSION,
        'mode': normalized_mode,
        'model': SUMMARIZER_MODEL if normalized_mode == EXTRACTION_MODE_LLM else '',
        'source_l2_db': str(source_db),
        'output_root': str(target_root),
        'groups_seen': stats.users_seen,
        'groups_built': stats.users_built,
        'groups_skipped': stats.users_skipped,
        'llm_calls_attempted': stats.llm_calls_attempted,
        'llm_calls_succeeded': stats.llm_calls_succeeded,
        'llm_parse_failures': stats.parse_failures,
        'profile_items_returned': stats.profile_items_returned,
        'profile_items_accepted': stats.profile_items_accepted,
        'profile_items_rejected': stats.profile_items_rejected,
        'l2_items_skipped_not_promotable': stats.l2_items_skipped_not_promotable,
        'written_paths': written_paths,
        'l2_items_represented': ledger_represented,
        'l2_items_not_promotable': ledger_not_promotable,
        'l2_items_unresolved': ledger_unresolved,
        'required_group_facts': len(required_ids),
        'l3_kg': kg_result,
    }


def backfill_l3_consumer_jobs_from_existing_projections(
    *,
    db_path: Path | None = None,
    profile_root: Path | None = None,
    group_root: Path | None = None,
) -> dict[str, Any]:
    source_db = db_path or l2_db_path()
    profile_evidence: set[str] = set()
    for root, sections in (
        (profile_root or user_profile_root(), SECTIONS),
        (group_root or group_profile_root(), GROUP_SECTIONS),
    ):
        if not root.exists():
            continue
        for path in sorted(root.glob('*.json')):
            try:
                profile = json.loads(path.read_text(encoding='utf-8'))
            except Exception:
                continue
            if not isinstance(profile, dict):
                continue
            profile_evidence.update(_string_list((profile.get('evidence') or {}).get('l2_item_ids')))
            for section in sections:
                for item in profile.get(section) if isinstance(profile.get(section), list) else []:
                    if isinstance(item, dict) and str(item.get('status') or 'active') == 'active':
                        profile_evidence.update(_string_list(item.get('evidence_l2_ids')))
    con = connect_l2(source_db)
    now = datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')
    inserted = {L3_PROFILE_CONSUMER: 0, L3_GRAPH_CONSUMER: 0}
    try:
        rows = con.execute(
            "SELECT id, revision, l3_kg_status, created_at FROM l2_items WHERE status = 'active'"
        ).fetchall()
        for row in rows:
            fact_id = str(row['id'])
            revision = int(row['revision'] or 1)
            created_at = str(row['created_at'] or now)
            statuses = {
                L3_PROFILE_CONSUMER: 'processed' if fact_id in profile_evidence else 'pending',
                L3_GRAPH_CONSUMER: 'processed' if str(row['l3_kg_status'] or '') == 'processed' else 'pending',
            }
            for consumer, status in statuses.items():
                before = con.total_changes
                con.execute(
                    '''
                    INSERT OR IGNORE INTO l3_consumer_jobs (
                        consumer, l2_fact_id, l2_revision, processor_version, status,
                        created_at, processed_at, output_refs_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(consumer, l2_fact_id, l2_revision, processor_version)
                    DO UPDATE SET status = excluded.status,
                                  processed_at = excluded.processed_at,
                                  last_error = '',
                                  output_refs_json = excluded.output_refs_json
                    WHERE excluded.status = 'processed'
                      AND l3_consumer_jobs.status != 'processed'
                    ''',
                    (
                        consumer,
                        fact_id,
                        revision,
                        L3_CONSUMER_PROCESSOR_VERSIONS[consumer],
                        status,
                        created_at,
                        now if status == 'processed' else '',
                        json.dumps([f'represented:historical_projection:{fact_id}']) if status == 'processed' else '[]',
                    ),
                )
                if con.total_changes > before:
                    inserted[consumer] += 1
        con.commit()
    finally:
        con.close()
    return {
        'ok': True,
        'source_l2_db': str(source_db),
        'active_rows': len(rows),
        'profile_evidence_rows': len(profile_evidence),
        'inserted': inserted,
    }


def retire_l3_profile_items_without_active_evidence(
    *,
    db_path: Path | None = None,
    user_root: Path | None = None,
    group_root: Path | None = None,
) -> dict[str, Any]:
    source_db = db_path or l2_db_path()
    con = connect_l2(source_db)
    try:
        active_ids = {
            str(row['id'])
            for row in con.execute("SELECT id FROM l2_items WHERE status = 'active'").fetchall()
        }
    finally:
        con.close()
    profiles_seen = 0
    profiles_updated = 0
    items_retired = 0
    specs = (
        (user_root or user_profile_root(), SECTIONS, True),
        (group_root or group_profile_root(), GROUP_SECTIONS, False),
    )
    now = datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')
    for root, sections, is_user_profile in specs:
        if not root.exists():
            continue
        for path in sorted(root.glob('*.json')):
            profile = read_json_object(path)
            profiles_seen += 1
            changed = False
            for section in sections:
                values = profile.get(section) if isinstance(profile.get(section), list) else []
                for item in values:
                    if not isinstance(item, dict) or str(item.get('status') or 'active') != 'active':
                        continue
                    evidence = set(_string_list(item.get('evidence_l2_ids')))
                    if evidence and evidence & active_ids:
                        continue
                    item['status'] = 'retired'
                    item['retired_at'] = now
                    item['retirement_reason'] = 'no_active_l2_evidence'
                    changed = True
                    items_retired += 1
            if changed:
                profile['updated_at'] = now
                if is_user_profile:
                    _write_user_profile_atomic(path, profile)
                else:
                    _write_json_atomic(path, profile)
                profiles_updated += 1
    return {
        'ok': True,
        'profiles_seen': profiles_seen,
        'profiles_updated': profiles_updated,
        'items_retired': items_retired,
    }


def rebuild_l3_entity_indexes(
    *,
    user_id: str | None = None,
    group_id: str | None = None,
    profile_root: Path | None = None,
    max_profiles: int = 100,
    group_profiles: bool = False,
) -> dict[str, Any]:
    uid = _safe_id(user_id)
    gid = _safe_id(group_id)
    if uid and gid:
        return {'ok': False, 'error': 'choose_user_id_or_group_id'}
    if gid or group_profiles:
        root = profile_root or group_profile_root()
        paths = [group_profile_path(gid, root=root)] if gid else sorted(root.glob('*.json'))[:max(1, int(max_profiles or 100))]
        sections = GROUP_SECTIONS
        subject_type = 'group'
        schema = GROUP_SCHEMA_VERSION
    else:
        root = profile_root or user_profile_root()
        paths = [user_profile_path(uid, root=root)] if uid else sorted(root.glob('*.json'))[:max(1, int(max_profiles or 100))]
        sections = SECTIONS
        subject_type = 'user'
        schema = SCHEMA_VERSION
    updated = 0
    skipped = 0
    written_paths: list[str] = []
    for path in paths:
        profile = read_json_object(path)
        if profile.get('schema_version') != schema:
            skipped += 1
            continue
        _attach_entity_index(profile, sections=sections, subject_type=subject_type)
        profile['updated_at'] = str(profile.get('updated_at') or datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'))
        if subject_type == 'user':
            _write_user_profile_atomic(path, profile)
        else:
            _write_json_atomic(path, profile)
        updated += 1
        written_paths.append(str(path))
    return {
        'ok': True,
        'schema_version': 'qqma_l3_entity_index_v1',
        'subject_type': subject_type,
        'profile_root': str(root),
        'profiles_seen': len(paths),
        'profiles_updated': updated,
        'profiles_skipped': skipped,
        'written_paths': written_paths,
    }


def rebuild_l3_kg(
    *,
    kg_path: Path | None = None,
    user_root: Path | None = None,
    group_root: Path | None = None,
    max_user_profiles: int = 100,
    max_group_profiles: int = 100,
    include_knowledge: bool | None = None,
) -> dict[str, Any]:
    target_path = kg_path or l3_kg_db_path()
    con = connect_l3_kg(target_path)
    user_paths = sorted((user_root or user_profile_root()).glob('*.json'))[:max(1, int(max_user_profiles or 100))]
    group_paths = sorted((group_root or group_profile_root()).glob('*.json'))[:max(1, int(max_group_profiles or 100))]
    now = datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')
    try:
        con.execute('DELETE FROM edges')
        con.execute('DELETE FROM nodes')
        stats = {'user_profiles': 0, 'group_profiles': 0, 'nodes': 0, 'edges': 0, 'profile_items': 0, 'l2_items': 0}
        for path in user_paths:
            try:
                profile = json.loads(path.read_text(encoding='utf-8'))
            except Exception:
                continue
            if not isinstance(profile, dict) or profile.get('schema_version') != SCHEMA_VERSION:
                continue
            delta = _insert_profile_kg(con, profile=profile, profile_path=path, sections=SECTIONS, subject_type='user')
            stats['user_profiles'] += 1
            for key in ('nodes', 'edges', 'profile_items'):
                stats[key] += delta.get(key, 0)
        for path in group_paths:
            try:
                profile = json.loads(path.read_text(encoding='utf-8'))
            except Exception:
                continue
            if not isinstance(profile, dict) or profile.get('schema_version') != GROUP_SCHEMA_VERSION:
                continue
            delta = _insert_profile_kg(con, profile=profile, profile_path=path, sections=GROUP_SECTIONS, subject_type='group')
            stats['group_profiles'] += 1
            for key in ('nodes', 'edges', 'profile_items'):
                stats[key] += delta.get(key, 0)
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('schema_version', L3_KG_SCHEMA_VERSION))
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('rebuilt_at', now))
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('source', 'user_profile_v2_plus_group_profile_v2_plus_direct_l2'))
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('l2_extraction_version', L3_KG_L2_EXTRACTION_VERSION))
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('promotion_boundary_version', L3_PROMOTION_BOUNDARY_VERSION))
        direct = refresh_l3_kg_from_l2(
            kg_path=target_path,
            max_items=10_000,
            only_pending=False,
            mark_processed=False,
            mode=EXTRACTION_MODE_DETERMINISTIC,
            _connection=con,
        )
        stats['l2_items'] = int(direct.get('processed') or 0)
        stats['nodes'] += int(direct.get('nodes') or 0)
        stats['edges'] += int(direct.get('edges') or 0)
        should_include_knowledge = bool(include_knowledge) if include_knowledge is not None else (user_root is None and group_root is None)
        if should_include_knowledge:
            knowledge = refresh_l3_kg_from_knowledge_base(
                kg_path=target_path,
                rebuild_index=True,
                _connection=con,
            )
            stats['knowledge_chunks'] = int(knowledge.get('chunks_indexed') or 0)
            stats['nodes'] += int(knowledge.get('nodes') or 0)
            stats['edges'] += int(knowledge.get('edges') or 0)
        else:
            stats['knowledge_chunks'] = 0
        con.commit()
    finally:
        con.close()
    return {
        'ok': True,
        'schema_version': L3_KG_SCHEMA_VERSION,
        'kg_path': str(target_path),
        **stats,
    }


def l3_kg_status(*, kg_path: Path | None = None) -> dict[str, Any]:
    path = kg_path or l3_kg_db_path()
    if not path.exists():
        return {'ok': False, 'status': 'missing', 'kg_path': str(path)}
    con = connect_l3_kg(path)
    try:
        statuses = {
            row['node_type']: int(row['n'])
            for row in con.execute("SELECT node_type, COUNT(*) AS n FROM nodes WHERE status='active' GROUP BY node_type ORDER BY node_type").fetchall()
        }
        edge_types = {
            row['edge_type']: int(row['n'])
            for row in con.execute('SELECT edge_type, COUNT(*) AS n FROM edges GROUP BY edge_type ORDER BY edge_type').fetchall()
        }
        meta = {row['key']: row['value'] for row in con.execute('SELECT key, value FROM meta').fetchall()}
    finally:
        con.close()
    l2_lifecycle = l2_kg_lifecycle_status()
    return {
        'ok': True,
        'status': 'ready',
        'kg_path': str(path),
        'schema_version': meta.get('schema_version', ''),
        'l2_extraction_version': meta.get('l2_extraction_version', ''),
        'knowledge_source_version': meta.get('knowledge_source_version', ''),
        'knowledge_source_boundary_version': meta.get('knowledge_source_boundary_version', ''),
        'knowledge_root': meta.get('knowledge_root', ''),
        'knowledge_refreshed_at': meta.get('knowledge_refreshed_at', ''),
        'knowledge_chunks_indexed': int(meta.get('knowledge_chunks_indexed', '0') or 0),
        'rebuilt_at': meta.get('rebuilt_at', ''),
        'nodes': statuses,
        'edges': edge_types,
        'l2_kg_lifecycle': l2_lifecycle,
    }


def refresh_l3_kg_from_knowledge_base(
    *,
    kg_path: Path | None = None,
    max_chunks: int = 500,
    rebuild_index: bool = True,
    _connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    kb_root = get_qqmanager_memory_knowledge_root().resolve()
    if not kb_root.exists():
        return {'ok': False, 'error': 'knowledge_root_missing', 'knowledge_root': str(kb_root)}
    now = datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')
    kb_index = rebuild_kb_index() if rebuild_index else {}
    try:
        chunk_data = json.loads(CHUNK_INDEX_PATH.read_text(encoding='utf-8'))
    except Exception:
        return {'ok': False, 'error': 'knowledge_chunk_index_missing', 'chunk_index_path': str(CHUNK_INDEX_PATH)}
    chunks = chunk_data.get('chunks') if isinstance(chunk_data, dict) else None
    if not isinstance(chunks, list):
        return {'ok': False, 'error': 'knowledge_chunk_index_invalid', 'chunk_index_path': str(CHUNK_INDEX_PATH)}
    own_kg_connection = _connection is None
    con = _connection or connect_l3_kg(kg_path)
    nodes = 0
    edges = 0
    chunks_indexed = 0
    chunks_skipped = 0
    docs_seen: set[str] = set()
    try:
        _delete_existing_knowledge_kg(con)
        for raw in chunks[:max(1, int(max_chunks or 500))]:
            if not isinstance(raw, dict):
                chunks_skipped += 1
                continue
            if not _knowledge_chunk_allowed(raw, kb_root=kb_root):
                chunks_skipped += 1
                continue
            delta = _insert_knowledge_chunk_kg(con, raw=raw, kb_root=kb_root, updated_at=now)
            nodes += int(delta.get('nodes') or 0)
            edges += int(delta.get('edges') or 0)
            chunks_indexed += 1
            docs_seen.add(str(raw.get('relative_path') or '').replace('\\', '/'))
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('knowledge_source_version', L3_KG_KNOWLEDGE_SOURCE_VERSION))
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('knowledge_source_boundary_version', L3_KNOWLEDGE_SOURCE_BOUNDARY_VERSION))
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('knowledge_root', str(kb_root)))
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('knowledge_refreshed_at', now))
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('knowledge_docs_indexed', str(len(docs_seen))))
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('knowledge_chunks_indexed', str(chunks_indexed)))
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('knowledge_chunks_skipped', str(chunks_skipped)))
        if own_kg_connection:
            con.commit()
    finally:
        if own_kg_connection:
            con.close()
    return {
        'ok': True,
        'schema_version': L3_KG_SCHEMA_VERSION,
        'knowledge_source_version': L3_KG_KNOWLEDGE_SOURCE_VERSION,
        'knowledge_source_boundary_version': L3_KNOWLEDGE_SOURCE_BOUNDARY_VERSION,
        'knowledge_root': str(kb_root),
        'kg_path': str(kg_path or l3_kg_db_path()),
        'kb_index': kb_index,
        'documents_indexed': len(docs_seen),
        'chunks_indexed': chunks_indexed,
        'chunks_skipped': chunks_skipped,
        'nodes': nodes,
        'edges': edges,
    }


def _delete_existing_knowledge_kg(con: sqlite3.Connection) -> None:
    rows = con.execute(
        '''
        SELECT id FROM nodes
        WHERE subject_type = 'knowledge'
           OR properties_json LIKE '%"source_kind":"knowledge_base"%'
        '''
    ).fetchall()
    node_ids = [str(row['id'] or '') for row in rows if str(row['id'] or '')]
    if not node_ids:
        return
    placeholders = ','.join('?' for _ in node_ids)
    con.execute(f'DELETE FROM edges WHERE source_id IN ({placeholders}) OR target_id IN ({placeholders})', (*node_ids, *node_ids))
    con.execute(f'DELETE FROM nodes WHERE id IN ({placeholders})', node_ids)


def _knowledge_chunk_allowed(chunk: dict[str, Any], *, kb_root: Path) -> bool:
    rel = str(chunk.get('relative_path') or '').replace('\\', '/').strip()
    if not rel or rel.startswith('/'):
        return False
    lowered = rel.lower()
    if lowered.endswith(KB_EXCLUDED_SUFFIXES):
        return False
    if any(part in lowered for part in KB_EXCLUDED_PATH_PARTS):
        return False
    if Path(rel).suffix.lower() not in KB_ALLOWED_SUFFIXES:
        return False
    if str(chunk.get('source_type') or 'content') != 'content':
        return False
    try:
        path = (kb_root / rel).resolve()
        path.relative_to(kb_root)
    except Exception:
        return False
    if path.is_symlink() or not path.exists() or not path.is_file():
        return False
    text = _clean_profile_text(chunk.get('text') or '')
    return len(text) >= 8 and not _has_prompt_marker(text)


def _insert_knowledge_chunk_kg(con: sqlite3.Connection, *, raw: dict[str, Any], kb_root: Path, updated_at: str) -> dict[str, int]:
    rel = str(raw.get('relative_path') or '').replace('\\', '/').strip()
    title = _clean_profile_text(raw.get('title') or Path(rel).stem)
    heading = _clean_profile_text(raw.get('heading') or '')
    text = _clean_profile_text(raw.get('text') or '')
    chunk_index = int(raw.get('chunk_index') or 0)
    chunk_key = f'{rel}#{chunk_index}'
    source_ref = f'kb:{rel}#chunk{chunk_index}'
    source_hash = hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]
    category = str(raw.get('category') or '').replace('\\', '/')
    doc_id = _kg_knowledge_doc_node_id(rel)
    chunk_id = _kg_knowledge_chunk_node_id(rel=rel, chunk_index=chunk_index)
    summary_text = ' '.join(part for part in (heading, text) if part).strip()[:420]
    common_properties = {
        'source_kind': 'knowledge_base',
        'source_path': rel,
        'source_ref': source_ref,
        'chunk_id': chunk_key,
        'source_hash': source_hash,
        'category': category,
        'knowledge_source_version': L3_KG_KNOWLEDGE_SOURCE_VERSION,
        'knowledge_source_boundary_version': L3_KNOWLEDGE_SOURCE_BOUNDARY_VERSION,
    }
    terms = _dedupe_terms([
        title,
        heading,
        category,
        rel,
        *_string_list(raw.get('keywords')),
        *_entity_terms(' '.join((title, heading, text[:800], category))),
    ], limit=80)
    nodes = 0
    edges = 0
    nodes += _upsert_kg_node(
        con,
        node_id=doc_id,
        node_type='knowledge_doc',
        name=title[:120] or rel[:120],
        subject_type='knowledge',
        text=title[:220] or rel[:220],
        confidence=0.86,
        updated_at=updated_at,
        terms=_dedupe_terms([title, category, rel], limit=40),
        properties={
            **common_properties,
            'source_ref': f'kb:{rel}',
            'chunk_id': '',
            'document_path': rel,
        },
    )
    nodes += _upsert_kg_node(
        con,
        node_id=chunk_id,
        node_type='knowledge_chunk',
        name=(heading or title or rel)[:120],
        subject_type='knowledge',
        text=summary_text,
        confidence=0.82,
        updated_at=updated_at,
        terms=terms,
        properties={
            **common_properties,
            'title': title,
            'heading': heading,
            'chunk_index': chunk_index,
        },
    )
    edges += _insert_kg_edge(con, source_id=chunk_id, target_id=doc_id, edge_type='PART_OF', confidence=0.86, properties=common_properties)
    for term in terms[:20]:
        entity_id = _kg_knowledge_entity_node_id(term)
        nodes += _upsert_kg_node(
            con,
            node_id=entity_id,
            node_type='entity',
            name=term,
            subject_type='knowledge',
            confidence=0.78,
            updated_at=updated_at,
            terms=[term],
            properties={'source_kind': 'knowledge_base', 'knowledge_source_version': L3_KG_KNOWLEDGE_SOURCE_VERSION},
        )
        edges += _insert_kg_edge(con, source_id=entity_id, target_id=chunk_id, edge_type='RELATED_TO', confidence=0.78, properties=common_properties)
    return {'nodes': nodes, 'edges': edges}


def _kg_knowledge_doc_node_id(rel: str) -> str:
    return 'kbdoc:' + hashlib.sha256(str(rel or '').encode('utf-8')).hexdigest()[:24]


def _kg_knowledge_chunk_node_id(*, rel: str, chunk_index: int) -> str:
    raw = json.dumps({'source': 'knowledge_base', 'rel': str(rel or ''), 'chunk_index': int(chunk_index or 0)}, ensure_ascii=False, sort_keys=True)
    return 'kbchunk:' + hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]


def _kg_knowledge_entity_node_id(term: str) -> str:
    return 'kbent:' + hashlib.sha256(_clean_entity_name(term).encode('utf-8')).hexdigest()[:20]


def l2_kg_lifecycle_status(*, db_path: Path | None = None) -> dict[str, Any]:
    source_db = db_path or l2_db_path()
    if not source_db.exists():
        return {'ok': False, 'status': 'l2_db_missing', 'source_l2_db': str(source_db)}
    con = connect_l2(source_db)
    try:
        rows = con.execute(
            '''
            SELECT l3_kg_status, COUNT(*) AS n
            FROM l2_items
            WHERE status = 'active'
            GROUP BY l3_kg_status
            ORDER BY l3_kg_status
            '''
        ).fetchall()
        counts = {str(row['l3_kg_status'] or 'pending'): int(row['n'] or 0) for row in rows}
        total = int(con.execute("SELECT COUNT(*) FROM l2_items WHERE status = 'active'").fetchone()[0])
    finally:
        con.close()
    return {'ok': True, 'source_l2_db': str(source_db), 'active_items': total, 'counts': counts}


def l3_kg_health_report(
    *,
    kg_path: Path | None = None,
    db_path: Path | None = None,
    pending_warn_threshold: int = 0,
    stale_warn_threshold: int = 0,
    retry_warn_threshold: int = 3,
) -> dict[str, Any]:
    source_db = db_path or l2_db_path()
    lifecycle = l2_kg_lifecycle_status(db_path=source_db)
    status = l3_kg_status(kg_path=kg_path)
    admin = l3_kg_admin_report(kg_path=kg_path, db_path=source_db)
    processed_details: dict[str, int] = {}
    retry_rows = 0
    if source_db.exists():
        con = connect_l2(source_db)
        try:
            processed_details = {
                str(row['detail'] or ''): int(row['n'] or 0)
                for row in con.execute(
                    '''
                    SELECT COALESCE(l3_kg_last_error, '') AS detail, COUNT(*) AS n
                    FROM l2_items
                    WHERE status = 'active' AND COALESCE(l3_kg_status, 'pending') = 'processed'
                    GROUP BY COALESCE(l3_kg_last_error, '')
                    ORDER BY detail
                    '''
                ).fetchall()
            }
            retry_rows = int(con.execute(
                '''
                SELECT COUNT(*)
                FROM l2_items
                WHERE status = 'active'
                  AND COALESCE(l3_kg_status, 'pending') != 'processed'
                  AND COALESCE(l3_kg_attempts, 0) >= ?
                ''',
                (max(1, int(retry_warn_threshold or 3)),),
            ).fetchone()[0])
        finally:
            con.close()
    counts = lifecycle.get('counts') if isinstance(lifecycle.get('counts'), dict) else {}
    pending = int(counts.get('pending') or 0)
    failed = int(counts.get('failed') or 0)
    stale_total = sum(int((admin.get(key) or {}).get('count') or 0) for key in ('orphan_edges', 'orphan_nodes', 'stale_l2_source_nodes', 'stale_l2_source_edges', 'low_confidence_nodes', 'duplicate_node_groups')) if admin.get('ok') else 0
    warnings: list[str] = []
    if pending > int(pending_warn_threshold):
        warnings.append('l2_kg_pending')
    if failed:
        warnings.append('l2_kg_failed')
    if retry_rows:
        warnings.append('l2_kg_retry_threshold')
    if stale_total > int(stale_warn_threshold):
        warnings.append('kg_admin_findings')
    return {
        'ok': bool(status.get('ok') and lifecycle.get('ok') and admin.get('ok') and not warnings),
        'version': 'qqma_l3_kg_health_v1',
        'warnings': warnings,
        'kg_status': status,
        'l2_kg_lifecycle': lifecycle,
        'processed_details': processed_details,
        'retry_rows_at_or_above_threshold': retry_rows,
        'admin_summary': {
            key: int((admin.get(key) or {}).get('count') or 0)
            for key in ('orphan_edges', 'orphan_nodes', 'stale_l2_source_nodes', 'stale_l2_source_edges', 'low_confidence_nodes', 'duplicate_node_groups')
        } if admin.get('ok') else {},
    }


def l3_kg_admin_report(
    *,
    kg_path: Path | None = None,
    db_path: Path | None = None,
    low_confidence_threshold: float = 0.45,
    sample_limit: int = 20,
) -> dict[str, Any]:
    path = kg_path or l3_kg_db_path()
    if not path.exists():
        return {'ok': False, 'status': 'missing', 'kg_path': str(path)}
    active_l2_ids = _active_l2_ids(db_path=db_path)
    con = connect_l3_kg(path)
    try:
        nodes = [dict(row) for row in con.execute('SELECT * FROM nodes').fetchall()]
        edges = [dict(row) for row in con.execute('SELECT * FROM edges').fetchall()]
        active_node_ids = {row['id'] for row in nodes if row.get('status') == 'active'}
        orphan_edges = [row['id'] for row in edges if row['source_id'] not in active_node_ids or row['target_id'] not in active_node_ids]
        stale_nodes = [
            row['id'] for row in nodes
            if _kg_row_has_stale_l2_source(row, active_l2_ids=active_l2_ids) and row.get('status') == 'active'
        ]
        stale_edges = [
            row['id'] for row in edges
            if _kg_row_has_stale_l2_source(row, active_l2_ids=active_l2_ids)
        ]
        low_confidence_nodes = [
            row['id'] for row in nodes
            if row.get('status') == 'active' and 0 < float(row.get('confidence') or 0) < low_confidence_threshold
        ]
        linked_node_ids = {row['source_id'] for row in edges} | {row['target_id'] for row in edges}
        orphan_nodes = [
            row['id'] for row in nodes
            if row.get('status') == 'active' and row['id'] not in linked_node_ids and row.get('node_type') not in {'subject_user', 'subject_group'}
        ]
        duplicates = _kg_duplicate_node_groups(nodes)
    finally:
        con.close()
    return {
        'ok': True,
        'version': L3_KG_ADMIN_VERSION,
        'kg_path': str(path),
        'active_l2_ids': len(active_l2_ids),
        'orphan_edges': {'count': len(orphan_edges), 'sample': orphan_edges[:sample_limit]},
        'orphan_nodes': {'count': len(orphan_nodes), 'sample': orphan_nodes[:sample_limit]},
        'stale_l2_source_nodes': {'count': len(stale_nodes), 'sample': stale_nodes[:sample_limit]},
        'stale_l2_source_edges': {'count': len(stale_edges), 'sample': stale_edges[:sample_limit]},
        'low_confidence_nodes': {'count': len(low_confidence_nodes), 'threshold': low_confidence_threshold, 'sample': low_confidence_nodes[:sample_limit]},
        'duplicate_node_groups': {'count': len(duplicates), 'sample': duplicates[:sample_limit]},
    }


def run_l3_kg_maintenance(
    *,
    kg_path: Path | None = None,
    db_path: Path | None = None,
    dry_run: bool = True,
    low_confidence_threshold: float = 0.45,
) -> dict[str, Any]:
    path = kg_path or l3_kg_db_path()
    if not path.exists():
        return {'ok': False, 'status': 'missing', 'kg_path': str(path)}
    active_l2_ids = _active_l2_ids(db_path=db_path)
    con = connect_l3_kg(path)
    now = datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')
    actions = {
        'duplicate_nodes_merged': 0,
        'orphan_edges_deleted': 0,
        'orphan_nodes_marked': 0,
        'stale_l2_source_nodes_marked': 0,
        'stale_l2_source_edges_deleted': 0,
        'low_confidence_nodes_marked': 0,
    }
    try:
        nodes = [dict(row) for row in con.execute('SELECT * FROM nodes').fetchall()]
        edges = [dict(row) for row in con.execute('SELECT * FROM edges').fetchall()]
        for group in _kg_duplicate_node_groups(nodes):
            ids = group.get('ids') or []
            if len(ids) < 2:
                continue
            for drop_id in ids[1:]:
                if not dry_run:
                    _kg_merge_nodes(con, keep_id=ids[0], drop_id=drop_id, reason='duplicate_maintenance', updated_at=now)
                actions['duplicate_nodes_merged'] += 1
        nodes = [dict(row) for row in con.execute('SELECT * FROM nodes').fetchall()]
        edges = [dict(row) for row in con.execute('SELECT * FROM edges').fetchall()]
        active_node_ids = {row['id'] for row in nodes if row.get('status') == 'active'}
        orphan_edges = [row['id'] for row in edges if row['source_id'] not in active_node_ids or row['target_id'] not in active_node_ids]
        stale_edges = [row['id'] for row in edges if _kg_row_has_stale_l2_source(row, active_l2_ids=active_l2_ids)]
        stale_nodes = [row['id'] for row in nodes if row.get('status') == 'active' and _kg_row_has_stale_l2_source(row, active_l2_ids=active_l2_ids)]
        low_nodes = [row['id'] for row in nodes if row.get('status') == 'active' and 0 < float(row.get('confidence') or 0) < low_confidence_threshold]
        linked_node_ids = {row['source_id'] for row in edges} | {row['target_id'] for row in edges}
        orphan_nodes = [
            row['id'] for row in nodes
            if row.get('status') == 'active' and row['id'] not in linked_node_ids and row.get('node_type') not in {'subject_user', 'subject_group'}
        ]
        marked_node_ids = set(stale_nodes + low_nodes + orphan_nodes)
        post_mark_orphan_edges = [
            row['id'] for row in edges
            if row['source_id'] in marked_node_ids or row['target_id'] in marked_node_ids
        ]
        if not dry_run:
            _kg_delete_edges(con, sorted(set(orphan_edges + stale_edges + post_mark_orphan_edges)))
            _kg_mark_nodes(con, stale_nodes, status='stale_source_l2', reason='source_l2_not_active', updated_at=now)
            _kg_mark_nodes(con, low_nodes, status='low_confidence', reason='low_confidence', updated_at=now)
            _kg_mark_nodes(con, orphan_nodes, status='orphan', reason='no_active_edges', updated_at=now)
            con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('kg_admin_version', L3_KG_ADMIN_VERSION))
            con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('kg_maintenance_last_run_at', now))
            con.commit()
        actions['orphan_edges_deleted'] = len(set(orphan_edges + post_mark_orphan_edges))
        actions['stale_l2_source_edges_deleted'] = len(stale_edges)
        actions['stale_l2_source_nodes_marked'] = len(stale_nodes)
        actions['low_confidence_nodes_marked'] = len(low_nodes)
        actions['orphan_nodes_marked'] = len(orphan_nodes)
    finally:
        con.close()
    return {'ok': True, 'version': L3_KG_ADMIN_VERSION, 'kg_path': str(path), 'dry_run': dry_run, **actions}


def search_l3_kg(
    *,
    query: str,
    user_id: str = '',
    group_id: str = '',
    kg_path: Path | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    terms = _entity_terms(query) or _string_list(query)
    path = kg_path or l3_kg_db_path()
    if not path.exists():
        return {'ok': False, 'status': 'missing', 'kg_path': str(path)}
    con = connect_l3_kg(path)
    try:
        clauses = ["status = 'active'"]
        params: list[Any] = []
        if _safe_id(user_id):
            clauses.append("user_id = ?")
            params.append(_safe_id(user_id))
        if _safe_id(group_id):
            clauses.append("group_id = ?")
            params.append(_safe_id(group_id))
        term_clauses: list[str] = []
        for term in terms[:24]:
            text = str(term or '').strip().lower()
            if len(text) < 2:
                continue
            term_clauses.append('(LOWER(name) LIKE ? OR LOWER(text) LIKE ? OR LOWER(terms_json) LIKE ? OR LOWER(aliases_json) LIKE ? OR LOWER(properties_json) LIKE ?)')
            like = f'%{text}%'
            params.extend([like, like, like, like, like])
        if term_clauses:
            clauses.append('(' + ' OR '.join(term_clauses) + ')')
        rows = [dict(row) for row in con.execute(
            f"SELECT * FROM nodes WHERE {' AND '.join(clauses)} LIMIT ?",
            (*params, max(1, int(limit or 20)) * 20),
        ).fetchall()]
    finally:
        con.close()
    scored: list[tuple[int, dict[str, Any]]] = []
    for row in rows:
        haystack = ' '.join([
            str(row.get('name') or ''),
            str(row.get('text') or ''),
            ' '.join(_json_list(row.get('terms_json'))),
            ' '.join(_json_list(row.get('aliases_json'))),
        ]).lower()
        score = sum(1 for term in terms if term.lower() in haystack)
        if score:
            scored.append((score, _compact_kg_node(row)))
    scored.sort(key=lambda pair: (-pair[0], str(pair[1].get('id') or '')))
    return {'ok': True, 'query': query, 'returned_count': min(len(scored), limit), 'items': [row for _, row in scored[:limit]]}


def export_l3_kg(*, output_path: Path, kg_path: Path | None = None) -> dict[str, Any]:
    path = kg_path or l3_kg_db_path()
    con = connect_l3_kg(path)
    try:
        data = {
            'version': L3_KG_ADMIN_VERSION,
            'kg_schema_version': L3_KG_SCHEMA_VERSION,
            'meta': [dict(row) for row in con.execute('SELECT * FROM meta ORDER BY key').fetchall()],
            'nodes': [dict(row) for row in con.execute('SELECT * FROM nodes ORDER BY id').fetchall()],
            'edges': [dict(row) for row in con.execute('SELECT * FROM edges ORDER BY id').fetchall()],
        }
    finally:
        con.close()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return {'ok': True, 'path': str(output_path), 'nodes': len(data['nodes']), 'edges': len(data['edges'])}


def import_l3_kg(*, input_path: Path, kg_path: Path | None = None) -> dict[str, Any]:
    data = json.loads(input_path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or not isinstance(data.get('nodes'), list) or not isinstance(data.get('edges'), list):
        return {'ok': False, 'error': 'invalid_kg_export'}
    con = connect_l3_kg(kg_path)
    try:
        con.execute('DELETE FROM edges')
        con.execute('DELETE FROM nodes')
        for row in data.get('nodes') or []:
            if isinstance(row, dict) and row.get('id'):
                _insert_raw_node(con, row)
        for row in data.get('edges') or []:
            if isinstance(row, dict) and row.get('id'):
                _insert_raw_edge(con, row)
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('kg_admin_version', L3_KG_ADMIN_VERSION))
        con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('kg_imported_at', datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')))
        con.commit()
    finally:
        con.close()
    return {'ok': True, 'path': str(input_path), 'nodes': len(data.get('nodes') or []), 'edges': len(data.get('edges') or [])}


def save_l3_kg_node(
    *,
    node_id: str,
    node_type: str,
    name: str,
    text: str = '',
    subject_type: str = 'user',
    user_id: str = '',
    group_id: str = '',
    confidence: float = 0.8,
    evidence_l2_ids: list[str] | None = None,
    kg_path: Path | None = None,
) -> dict[str, Any]:
    if not node_id or not node_type or not name:
        return {'ok': False, 'error': 'node_id_node_type_name_required'}
    con = connect_l3_kg(kg_path)
    try:
        delta = _upsert_kg_node(
            con,
            node_id=node_id,
            node_type=node_type,
            name=name,
            subject_type='group' if subject_type == 'group' else 'user',
            user_id=_safe_id(user_id),
            group_id=_safe_id(group_id),
            text=_clean_profile_text(text),
            confidence=confidence,
            updated_at=datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
            evidence_l2_ids=evidence_l2_ids or [],
            terms=_dedupe_terms([name, text], limit=40),
            properties={'admin_version': L3_KG_ADMIN_VERSION},
        )
        con.commit()
    finally:
        con.close()
    return {'ok': True, 'node_id': node_id, 'nodes_changed': delta}


def correct_l3_kg_node(
    *,
    node_id: str,
    name: str = '',
    text: str = '',
    confidence: float = -1.0,
    kg_path: Path | None = None,
) -> dict[str, Any]:
    if not node_id:
        return {'ok': False, 'error': 'node_id_required'}
    con = connect_l3_kg(kg_path)
    try:
        row = con.execute('SELECT * FROM nodes WHERE id = ?', (node_id,)).fetchone()
        if not row:
            return {'ok': False, 'error': 'node_not_found', 'node_id': node_id}
        updates: list[str] = []
        params: list[Any] = []
        if name:
            updates.append('name = ?')
            params.append(name)
        if text:
            updates.append('text = ?')
            params.append(_clean_profile_text(text))
        if confidence >= 0:
            updates.append('confidence = ?')
            params.append(max(0.0, min(0.99, confidence)))
        updates.append('updated_at = ?')
        params.append(datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'))
        params.append(node_id)
        con.execute(f"UPDATE nodes SET {', '.join(updates)} WHERE id = ?", params)
        con.commit()
    finally:
        con.close()
    return {'ok': True, 'node_id': node_id, 'updated_fields': [part.split()[0] for part in updates]}


def delete_l3_kg_node(*, node_id: str, kg_path: Path | None = None, hard: bool = False) -> dict[str, Any]:
    if not node_id:
        return {'ok': False, 'error': 'node_id_required'}
    con = connect_l3_kg(kg_path)
    try:
        if hard:
            edge_count = con.execute('DELETE FROM edges WHERE source_id = ? OR target_id = ?', (node_id, node_id)).rowcount
            node_count = con.execute('DELETE FROM nodes WHERE id = ?', (node_id,)).rowcount
        else:
            node_count = con.execute(
                "UPDATE nodes SET status = ?, updated_at = ? WHERE id = ?",
                ('archived_manual_delete', datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'), node_id),
            ).rowcount
            edge_count = 0
        con.commit()
    finally:
        con.close()
    return {'ok': True, 'node_id': node_id, 'hard': hard, 'nodes_changed': node_count, 'edges_changed': edge_count}


def merge_l3_kg_nodes(*, keep_id: str, drop_id: str, kg_path: Path | None = None) -> dict[str, Any]:
    if not keep_id or not drop_id:
        return {'ok': False, 'error': 'keep_id_and_drop_id_required'}
    con = connect_l3_kg(kg_path)
    try:
        _kg_merge_nodes(
            con,
            keep_id=keep_id,
            drop_id=drop_id,
            reason='manual_merge',
            updated_at=datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
        )
        con.commit()
    finally:
        con.close()
    return {'ok': True, 'keep_id': keep_id, 'drop_id': drop_id}


def retire_l3_kg_without_active_evidence(
    *,
    l2_con: sqlite3.Connection,
    kg_con: sqlite3.Connection,
) -> dict[str, int]:
    active_ids = {
        str(row['id'])
        for row in l2_con.execute("SELECT id FROM l2_items WHERE status = 'active'").fetchall()
    }
    nodes_deleted = 0
    nodes_updated = 0
    edges_deleted = 0
    edges_updated = 0
    for row in kg_con.execute(
        "SELECT id, node_type, evidence_l2_json FROM nodes WHERE evidence_l2_json != '[]'"
    ).fetchall():
        evidence = [value for value in _json_list(row['evidence_l2_json']) if value in active_ids]
        if evidence:
            if evidence != _json_list(row['evidence_l2_json']):
                kg_con.execute('UPDATE nodes SET evidence_l2_json = ? WHERE id = ?', (json.dumps(evidence), row['id']))
                nodes_updated += 1
            continue
        if str(row['node_type']) in {'knowledge_doc', 'knowledge_chunk'}:
            continue
        kg_con.execute('DELETE FROM edges WHERE source_id = ? OR target_id = ?', (row['id'], row['id']))
        kg_con.execute('DELETE FROM nodes WHERE id = ?', (row['id'],))
        nodes_deleted += 1
    for row in kg_con.execute(
        "SELECT id, evidence_l2_json FROM edges WHERE evidence_l2_json != '[]'"
    ).fetchall():
        evidence = [value for value in _json_list(row['evidence_l2_json']) if value in active_ids]
        if evidence:
            if evidence != _json_list(row['evidence_l2_json']):
                kg_con.execute('UPDATE edges SET evidence_l2_json = ? WHERE id = ?', (json.dumps(evidence), row['id']))
                edges_updated += 1
            continue
        kg_con.execute('DELETE FROM edges WHERE id = ?', (row['id'],))
        edges_deleted += 1
    return {
        'nodes_deleted': nodes_deleted,
        'nodes_updated': nodes_updated,
        'edges_deleted': edges_deleted,
        'edges_updated': edges_updated,
    }


def refresh_l3_kg_from_l2(
    *,
    kg_path: Path | None = None,
    db_path: Path | None = None,
    max_items: int = DEFAULT_MAX_L2_KG_ITEMS,
    only_pending: bool = True,
    mark_processed: bool = True,
    mode: str = EXTRACTION_MODE_LLM,
    max_llm_calls: int = 1,
    timeout_seconds: int = DEFAULT_L3_TIMEOUT_SECONDS,
    _connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    source_db = db_path or l2_db_path()
    if not source_db.exists():
        return {'ok': False, 'error': 'active_l2_db_missing', 'source_l2_db': str(source_db)}
    l2_con = connect_l2(source_db)
    own_kg_connection = _connection is None
    kg_con = _connection or connect_l3_kg(kg_path)
    now = datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')
    normalized_mode = _normalize_mode(mode)
    processed = 0
    failed = 0
    pending_retry = 0
    no_graph_processed = 0
    nodes = 0
    edges = 0
    skipped_not_promotable = 0
    llm_calls_attempted = 0
    llm_calls_succeeded = 0
    retirement = {'nodes_deleted': 0, 'nodes_updated': 0, 'edges_deleted': 0, 'edges_updated': 0}
    try:
        if own_kg_connection:
            retirement = retire_l3_kg_without_active_evidence(l2_con=l2_con, kg_con=kg_con)
        if only_pending:
            rows = pending_l3_consumer_rows(
                l2_con,
                consumer=L3_GRAPH_CONSUMER,
                limit=max_items,
            )
        else:
            rows = l2_con.execute(
                '''
                SELECT id, content, subject_user_id, group_id, scope, confidence, source_type,
                       source_ids_json, created_at, last_seen_at, quality_flags_json, metadata_json
                FROM l2_items
                WHERE status = 'active'
                ORDER BY last_seen_at ASC, id ASC
                LIMIT ?
                ''',
                (max(1, int(max_items or DEFAULT_MAX_L2_KG_ITEMS)),),
            ).fetchall()
        items = [_row_to_l2_item(row) for row in rows]
        promotable_items: list[L2SourceItem] = []
        for item in items:
            reason = _l3_promotion_reject_reason(item)
            if reason:
                skipped_not_promotable += 1
                processed += 1
                if mark_processed and item.id:
                    _mark_l2_kg_processed(l2_con, l2_id=item.id, processed_at=now, detail=f'not_promotable:{reason}')
                continue
            promotable_items.append(item)
        items = promotable_items
        if normalized_mode == EXTRACTION_MODE_LLM and items:
            batches = [items[:max(1, int(max_items or DEFAULT_MAX_L2_KG_ITEMS))]]
        else:
            batches = [[item] for item in items]
        for batch in batches:
            if not batch:
                continue
            if normalized_mode == EXTRACTION_MODE_LLM:
                if llm_calls_attempted >= max(1, int(max_llm_calls or 1)):
                    break
                batch_ids = [item.id for item in batch if item.id]
                llm_calls_attempted += 1
                try:
                    for item in batch:
                        delta = _insert_l2_item_anchor_kg(kg_con, item=item)
                        nodes += int(delta.get('nodes') or 0)
                        edges += int(delta.get('edges') or 0)
                    raw = _call_l3_graph_extractor(_l3_graph_extractor_prompt(items=batch), timeout_seconds=timeout_seconds)
                    graph = _parse_l3_graph_extractor_output(raw, allowed_l2_ids=set(batch_ids))
                    delta = _insert_l3_graph_kg(kg_con, items=batch, graph=graph)
                    nodes += int(delta.get('nodes') or 0)
                    edges += int(delta.get('edges') or 0)
                    accepted_l2_ids = set(delta.get('accepted_l2_ids') or [])
                    llm_calls_succeeded += 1
                    for item in batch:
                        if item.id in accepted_l2_ids:
                            processed += 1
                            if mark_processed:
                                _mark_l2_kg_processed(l2_con, l2_id=item.id, processed_at=now)
                        else:
                            no_graph_processed += 1
                            processed += 1
                            if mark_processed:
                                _mark_l2_kg_processed(l2_con, l2_id=item.id, processed_at=now, detail='no_graph_processed')
                except Exception as exc:
                    failed += len(batch_ids)
                    if mark_processed:
                        for l2_id in batch_ids:
                            _mark_l2_kg_failed(l2_con, l2_id=l2_id, error=f'{exc.__class__.__name__}: {str(exc)[:180]}')
                continue
            for item in batch:
                l2_id = item.id
                try:
                    delta = _insert_l2_item_kg(kg_con, item=item)
                    nodes += int(delta.get('nodes') or 0)
                    edges += int(delta.get('edges') or 0)
                    processed += 1
                    if mark_processed:
                        _mark_l2_kg_processed(l2_con, l2_id=l2_id, processed_at=now)
                except Exception as exc:
                    failed += 1
                    if mark_processed and l2_id:
                        _mark_l2_kg_failed(l2_con, l2_id=l2_id, error=f'{exc.__class__.__name__}: {str(exc)[:180]}')
        extraction_version = L3_KG_L2_EXTRACTION_VERSION if normalized_mode == EXTRACTION_MODE_LLM else L3_KG_DETERMINISTIC_EXTRACTION_VERSION
        existing_l2_extraction_row = kg_con.execute("SELECT value FROM meta WHERE key = 'l2_extraction_version'").fetchone()
        existing_l2_extraction_version = str(existing_l2_extraction_row['value'] or '') if existing_l2_extraction_row else ''
        canonical_extraction_version = existing_l2_extraction_version or extraction_version
        if normalized_mode == EXTRACTION_MODE_LLM:
            canonical_extraction_version = L3_KG_L2_EXTRACTION_VERSION
        kg_con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('l2_extraction_version', canonical_extraction_version))
        kg_con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('l2_last_refresh_extraction_version', extraction_version))
        kg_con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('l2_refreshed_at', now))
        kg_con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('promotion_boundary_version', L3_PROMOTION_BOUNDARY_VERSION))
        kg_con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('source', 'user_profile_v2_plus_group_profile_v2_plus_l2_graph'))
        l2_con.commit()
        kg_con.commit()
    finally:
        l2_con.close()
        if own_kg_connection:
            kg_con.close()
    return {
        'ok': True,
        'schema_version': L3_KG_SCHEMA_VERSION,
        'l2_extraction_version': extraction_version,
        'mode': normalized_mode,
        'source_l2_db': str(source_db),
        'kg_path': str(kg_path or l3_kg_db_path()),
        'only_pending': bool(only_pending),
        'processed': processed,
        'failed': failed,
        'pending_retry': pending_retry,
        'no_graph_processed': no_graph_processed,
        'skipped_not_promotable': skipped_not_promotable,
        'nodes': nodes,
        'edges': edges,
        'llm_calls_attempted': llm_calls_attempted,
        'llm_calls_succeeded': llm_calls_succeeded,
        'retirement': retirement,
    }


def _insert_l2_item_kg(con: sqlite3.Connection, *, item: L2SourceItem) -> dict[str, int]:
    # Deterministic rebuilds preserve only L2/subject/group anchors. Semantic
    # graph nodes are owned exclusively by the structured LLM graph extractor.
    return _insert_l2_item_anchor_kg(con, item=item)


def _insert_l2_item_anchor_kg(con: sqlite3.Connection, *, item: L2SourceItem) -> dict[str, int]:
    text = _clean_profile_text(item.content)
    if not item.id or not text:
        return {'nodes': 0, 'edges': 0}
    # A group scope is where a fact was observed, not who owns it. Any L2
    # fact with an explicit speaker/subject remains user-owned; only a true
    # group fact without a subject user can become group-owned.
    subject_type = 'user' if item.subject_user_id else ('group' if item.group_id else 'user')
    relation_type = _l2_relation_type(item)
    terms = _entity_terms(text)
    nodes = 0
    edges = 0
    l2_node_id = _kg_l2_item_node_id(item.id)
    nodes += _upsert_kg_node(
        con,
        node_id=l2_node_id,
        node_type='l2_item',
        name=text[:80],
        subject_type=subject_type,
        user_id=item.subject_user_id,
        group_id=item.group_id,
        text=text,
        confidence=item.confidence,
        updated_at=item.last_seen_at or item.created_at,
        evidence_l2_ids=[item.id],
        terms=terms,
    )
    evidence_node_id = _kg_l2_node_id(item.id)
    nodes += _upsert_kg_node(
        con,
        node_id=evidence_node_id,
        node_type='l2_evidence',
        name=item.id,
        subject_type=subject_type,
        user_id=item.subject_user_id,
        group_id=item.group_id,
        evidence_l2_ids=[item.id],
    )
    edges += _insert_kg_edge(con, source_id=l2_node_id, target_id=evidence_node_id, edge_type='l2_item_evidence_l2', evidence_l2_ids=[item.id])
    if item.subject_user_id:
        subject_node_id = _kg_subject_node_id(subject_type='user', subject_id=item.subject_user_id)
        identity = _l2_identity_properties(item)
        nodes += _upsert_kg_node(
            con,
            node_id=subject_node_id,
            node_type='subject_user',
            name=item.subject_user_id,
            subject_type='user',
            user_id=item.subject_user_id,
            evidence_l2_ids=[item.id],
            terms=[item.subject_user_id, *identity.get('aliases', [])],
            aliases=identity.get('aliases', []),
            properties=identity,
        )
        edges += _insert_kg_edge(con, source_id=l2_node_id, target_id=subject_node_id, edge_type=f'l2_item_{relation_type}_subject', evidence_l2_ids=[item.id])
    if item.group_id:
        group_node_id = _kg_subject_node_id(subject_type='group', subject_id=item.group_id)
        nodes += _upsert_kg_node(
            con,
            node_id=group_node_id,
            node_type='subject_group',
            name=item.group_id,
            subject_type='group',
            group_id=item.group_id,
            evidence_l2_ids=[item.id],
        )
        edges += _insert_kg_edge(con, source_id=l2_node_id, target_id=group_node_id, edge_type='l2_item_group_context', evidence_l2_ids=[item.id])
    return {'nodes': nodes, 'edges': edges}


def _insert_l3_graph_kg(con: sqlite3.Connection, *, items: list[L2SourceItem], graph: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    item_by_id = {item.id: item for item in items}
    nodes = 0
    edges = 0
    accepted_l2_ids: set[str] = set()
    temp_to_node_id: dict[str, str] = {}
    for node in graph.get('nodes') or []:
        evidence = [l2_id for l2_id in _string_list(node.get('source_l2_ids')) if l2_id in item_by_id]
        if not evidence:
            continue
        primary = item_by_id[evidence[0]]
        label = str(node.get('label') or '')
        aliases = _string_list(node.get('aliases'))[:20]
        user_id = _safe_id(node.get('user_id')) or primary.subject_user_id
        group_id = _safe_id(node.get('group_id')) or primary.group_id
        name = str(node.get('name') or '').strip()
        if label == 'Person':
            user_id = user_id or primary.subject_user_id
            name = user_id or name
            aliases = _dedupe_identity_aliases([name, *aliases, *_string_list((primary.metadata or {}).get('aliases'))], limit=40)
        elif label == 'Group':
            group_id = group_id or primary.group_id
            name = group_id or name
        node_id = _kg_graph_node_id(label=label, name=name, user_id=user_id, group_id=group_id, source_l2_ids=evidence)
        properties = node.get('properties') if isinstance(node.get('properties'), dict) else {}
        properties = {
            **properties,
            'graph_extraction_version': L3_KG_L2_EXTRACTION_VERSION,
            'label': label,
            'source_l2_ids': evidence,
        }
        nodes += _upsert_kg_node(
            con,
            node_id=node_id,
            node_type=label,
            name=name[:120],
            # Graph entity ownership follows the source fact's owner. A group
            # scope only records the conversation context. The only group-owned
            # graph entity is an explicit Group node / true group fact.
            subject_type='group' if label == 'Group' and not primary.subject_user_id else 'user',
            user_id=user_id if label == 'Person' or primary.subject_user_id else '',
            group_id=group_id,

            text=_clean_profile_text(node.get('content') or name),
            confidence=_safe_float(node.get('confidence')),
            updated_at=primary.last_seen_at or primary.created_at,
            evidence_l2_ids=evidence,
            terms=_dedupe_terms([name, str(node.get('content') or ''), *aliases], limit=80),
            aliases=aliases,
            properties=properties,
        )
        temp_to_node_id[str(node.get('temp_id') or '')] = node_id
        accepted_l2_ids.update(evidence)
    for edge in graph.get('edges') or []:
        source_id = temp_to_node_id.get(str(edge.get('source') or ''))
        target_id = temp_to_node_id.get(str(edge.get('target') or ''))
        evidence = [l2_id for l2_id in _string_list(edge.get('source_l2_ids')) if l2_id in item_by_id]
        relation = str(edge.get('relation') or '')
        if not source_id or not target_id or not evidence or relation not in KG_RELATION_TYPES:
            continue
        edges += _insert_kg_edge(
            con,
            source_id=source_id,
            target_id=target_id,
            edge_type=relation,
            weight=_safe_float(edge.get('confidence')) or 0.65,
            confidence=_safe_float(edge.get('confidence')) or 0.65,
            evidence_l2_ids=evidence,
            properties={'graph_extraction_version': L3_KG_L2_EXTRACTION_VERSION},
        )
        for l2_id in evidence:
            edges += _insert_kg_edge(con, source_id=_kg_l2_item_node_id(l2_id), target_id=source_id, edge_type='l2_item_seeds_graph_node', evidence_l2_ids=[l2_id])
            edges += _insert_kg_edge(con, source_id=_kg_l2_item_node_id(l2_id), target_id=target_id, edge_type='l2_item_seeds_graph_node', evidence_l2_ids=[l2_id])
        accepted_l2_ids.update(evidence)
    return {'nodes': nodes, 'edges': edges, 'accepted_l2_ids': sorted(accepted_l2_ids)}


def _l2_identity_properties(item: L2SourceItem) -> dict[str, Any]:
    metadata = item.metadata if isinstance(item.metadata, dict) else {}
    sender_card = metadata.get('sender_card')
    aliases = _identity_aliases_from_values([
        metadata.get('display_name'),
        metadata.get('nickname'),
        metadata.get('user_name'),
        *(metadata.get('aliases') if isinstance(metadata.get('aliases'), list) else []),
    ], excluded_values=[sender_card])
    out: dict[str, Any] = {
        'identity_version': 'qqma_identity_alias_v1',
        'user_id': _safe_id(item.subject_user_id),
    }
    for key in ('user_name', 'nickname', 'display_name', 'sender_card'):
        value = _clean_identity_text(metadata.get(key))
        if key in {'user_name', 'nickname', 'display_name'} and _identity_alias_key(value) == _identity_alias_key(sender_card):
            value = ''
        if value:
            out[key] = value
    if aliases:
        out['aliases'] = aliases
    return out


def _insert_profile_kg(
    con: sqlite3.Connection,
    *,
    profile: dict[str, Any],
    profile_path: Path,
    sections: tuple[str, ...],
    subject_type: str,
) -> dict[str, int]:
    user_id = _safe_id(profile.get('user_id')) if subject_type == 'user' else ''
    group_id = _safe_id(profile.get('group_id')) if subject_type == 'group' else ''
    nodes = 0
    edges = 0
    profile_items = 0
    for section in sections:
        for item in profile.get(section) or []:
            if not isinstance(item, dict) or str(item.get('status') or 'active') != 'active':
                continue
            item_id = str(item.get('id') or '').strip()
            text = _clean_profile_text(item.get('text') or '')
            if not item_id or not text:
                continue
            if _l3_promotion_reject_text(text):
                continue
            evidence_l2_ids = _string_list(item.get('evidence_l2_ids'))
            if not evidence_l2_ids:
                continue
            item_node_id = _kg_profile_item_node_id(item_id)
            item_terms = _entity_terms(text)
            nodes += _upsert_kg_node(
                con,
                node_id=item_node_id,
                node_type='profile_item',
                name=text[:80],
                subject_type=subject_type,
                user_id=user_id,
                group_id=group_id,
                section=section,
                profile_item_id=item_id,
                profile_path='',
                text=text,
                confidence=_safe_float(item.get('confidence')),
                updated_at=str(item.get('updated_at') or profile.get('updated_at') or ''),
                evidence_l2_ids=evidence_l2_ids,
                terms=item_terms,
            )
            profile_items += 1
            for l2_id in evidence_l2_ids:
                evidence_node_id = _kg_l2_node_id(l2_id)
                nodes += _upsert_kg_node(
                    con,
                    node_id=evidence_node_id,
                    node_type='l2_evidence',
                    name=l2_id,
                    subject_type=subject_type,
                    user_id=user_id,
                    group_id=group_id,
                    evidence_l2_ids=[l2_id],
                )
                edges += _insert_kg_edge(con, source_id=item_node_id, target_id=evidence_node_id, edge_type='profile_item_evidence_l2', evidence_l2_ids=[l2_id])
    return {'nodes': nodes, 'edges': edges, 'profile_items': profile_items}


def _upsert_kg_node(
    con: sqlite3.Connection,
    *,
    node_id: str,
    node_type: str,
    name: str,
    subject_type: str,
    user_id: str = '',
    group_id: str = '',
    section: str = '',
    profile_item_id: str = '',
    profile_path: str = '',
    text: str = '',
    confidence: float = 0.0,
    updated_at: str = '',
    evidence_l2_ids: list[str] | None = None,
    terms: list[str] | None = None,
    aliases: list[str] | None = None,
    properties: dict[str, Any] | None = None,
) -> int:
    alias_terms = _dedupe_identity_aliases(aliases or [], limit=80)
    existing = con.execute('SELECT evidence_l2_json, evidence_legacy_json, terms_json, aliases_json, properties_json FROM nodes WHERE id = ?', (node_id,)).fetchone()
    existing_l2 = _json_list(existing['evidence_l2_json']) if existing is not None else []
    existing_terms = _json_list(existing['terms_json']) if existing is not None else []
    existing_aliases = _json_list(existing['aliases_json']) if existing is not None else []
    existing_properties = _json_dict(existing['properties_json']) if existing is not None else {}
    merged_aliases = _dedupe_identity_aliases([*existing_aliases, *alias_terms], limit=80)
    merged_properties = {**existing_properties, **(properties or {})}
    if existing_aliases or alias_terms:
        merged_properties['aliases'] = merged_aliases
    con.execute(
        '''
        INSERT OR REPLACE INTO nodes (
            id, node_type, name, subject_type, user_id, group_id, section, profile_item_id,
            profile_path, text, confidence, status, updated_at, evidence_l2_json,
            evidence_legacy_json, terms_json, aliases_json, properties_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)
        ''',
        (
            node_id,
            node_type,
            name,
            subject_type,
            user_id,
            group_id,
            section,
            profile_item_id,
            profile_path,
            text,
            max(0.0, min(1.0, float(confidence or 0.0))),
            updated_at,
            json.dumps(_dedupe_terms([*existing_l2, *_string_list(evidence_l2_ids or [])], limit=160), ensure_ascii=False, separators=(',', ':')),
            '[]',
            json.dumps(_dedupe_terms([*existing_terms, *(terms or []), *merged_aliases], limit=80), ensure_ascii=False, separators=(',', ':')),
            json.dumps(merged_aliases, ensure_ascii=False, separators=(',', ':')),
            json.dumps(merged_properties, ensure_ascii=False, sort_keys=True, separators=(',', ':')),
        ),
    )
    return 1


def _insert_kg_edge(
    con: sqlite3.Connection,
    *,
    source_id: str,
    target_id: str,
    edge_type: str,
    weight: float = 1.0,
    evidence_l2_ids: list[str] | None = None,
    confidence: float = 0.0,
    properties: dict[str, Any] | None = None,
) -> int:
    raw = json.dumps({'source': source_id, 'target': target_id, 'type': edge_type}, ensure_ascii=False, sort_keys=True)
    edge_id = 'l3edge_' + hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]
    existing = con.execute('SELECT evidence_l2_json, properties_json FROM edges WHERE id = ?', (edge_id,)).fetchone()
    existing_l2 = _json_list(existing['evidence_l2_json']) if existing is not None else []
    existing_properties = _json_dict(existing['properties_json']) if existing is not None else {}
    merged_properties = {**existing_properties, **(properties or {})}
    con.execute(
        '''
        INSERT OR REPLACE INTO edges(id, source_id, target_id, edge_type, weight, evidence_l2_json, confidence, properties_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        (
            edge_id,
            source_id,
            target_id,
            edge_type,
            max(0.0, min(1.0, float(weight or 0.0))),
            json.dumps(_dedupe_terms([*existing_l2, *_string_list(evidence_l2_ids or [])], limit=160), ensure_ascii=False, separators=(',', ':')),
            max(0.0, min(1.0, float(confidence or weight or 0.0))),
            json.dumps(merged_properties, ensure_ascii=False, sort_keys=True, separators=(',', ':')),
        ),
    )
    return 1


def _kg_profile_item_node_id(profile_item_id: str) -> str:
    return 'profile_item:' + str(profile_item_id)


def _kg_l2_node_id(l2_id: str) -> str:
    return 'l2:' + str(l2_id)


def _kg_l2_item_node_id(l2_id: str) -> str:
    return 'l2_item:' + str(l2_id)


def _kg_subject_node_id(*, subject_type: str, subject_id: str) -> str:
    raw = json.dumps({'subject_type': subject_type, 'subject_id': str(subject_id or '')}, ensure_ascii=False, sort_keys=True)
    return f'subject_{subject_type}:' + hashlib.sha256(raw.encode('utf-8')).hexdigest()[:20]


def _direct_l2_entity_node_id(*, subject_type: str, user_id: str, group_id: str, term: str) -> str:
    raw = json.dumps(
        {
            'source': 'direct_l2',
            'subject_type': subject_type,
            'user_id': user_id if subject_type == 'user' else '',
            'group_id': group_id if subject_type == 'group' else '',
            'term': term,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return 'l2ent_' + hashlib.sha256(raw.encode('utf-8')).hexdigest()[:20]


def _kg_graph_node_id(*, label: str, name: str, user_id: str, group_id: str, source_l2_ids: list[str]) -> str:
    canonical_name = _safe_id(user_id) if label == 'Person' and _safe_id(user_id) else ' '.join(str(name or '').lower().split())
    raw = json.dumps(
        {
            'source': 'l3_graph_extractor',
            'label': label,
            'name': canonical_name[:160],
            'user_id': _safe_id(user_id),
            'group_id': _safe_id(group_id),
            'source_l2_ids': sorted(_string_list(source_l2_ids))[:8],
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return 'kggraph_' + hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]


def _l2_relation_type(item: L2SourceItem) -> str:
    text = str(item.content or '')
    if any(marker in text for marker in ('不要', '别', '禁忌', '不喜欢', '避免')):
        return 'boundary'
    if any(marker in text for marker in ('喜欢', '偏好', '习惯', '希望', '要求', '风格')):
        return 'preference'
    if any(marker in text for marker in ('关系', '管理员', '协作', '负责', '权限', '主人', '宝宝')):
        return 'relationship'
    if any(marker in text for marker in ('叫我', '我叫', '我是', '身份', '别名', '昵称')):
        return 'identity'
    if any(marker in text for marker in ('规则', '流程', '必须', '需要', '审核', '群规')):
        return 'rule'
    if any(marker in text for marker in ('项目', '阶段', '目标', '完成', '修复', '迁移', '方案')):
        return 'project_fact'
    return 'stable_fact'


def _clean_entity_name(value: Any) -> str:
    return ' '.join(str(value or '').split()).lower()[:80]


def _target_users(con: sqlite3.Connection, *, user_id: str, max_users: int, min_l2_items: int) -> list[str]:
    if user_id:
        return [user_id]
    rows = con.execute(
        '''
        SELECT subject_user_id, COUNT(*) AS n, AVG(confidence) AS avg_confidence
        FROM l2_items
        WHERE status = 'active' AND subject_user_id != ''
        GROUP BY subject_user_id
        HAVING n >= ?
        ORDER BY n DESC, avg_confidence DESC, subject_user_id ASC
        LIMIT ?
        ''',
        (max(1, int(min_l2_items or DEFAULT_MIN_L2_ITEMS)), max(1, int(max_users or DEFAULT_MAX_USERS))),
    ).fetchall()
    return [_safe_id(row['subject_user_id']) for row in rows if _safe_id(row['subject_user_id'])]


def _target_groups(con: sqlite3.Connection, *, group_id: str, max_groups: int, min_l2_items: int) -> list[str]:
    if group_id:
        return [group_id]
    rows = con.execute(
        '''
        SELECT group_id, COUNT(*) AS n, AVG(confidence) AS avg_confidence
        FROM l2_items
        WHERE status = 'active' AND group_id != '' AND scope = 'group'
        GROUP BY group_id
        HAVING n >= ?
        ORDER BY n DESC, avg_confidence DESC, group_id ASC
        LIMIT ?
        ''',
        (max(1, int(min_l2_items or DEFAULT_MIN_L2_ITEMS)), max(1, int(max_groups or DEFAULT_MAX_GROUPS))),
    ).fetchall()
    return [_safe_id(row['group_id']) for row in rows if _safe_id(row['group_id'])]


def _load_l2_items(con: sqlite3.Connection, *, user_id: str, limit: int) -> list[L2SourceItem]:
    rows = con.execute(
        '''
        SELECT id, content, subject_user_id, group_id, scope, confidence, source_type,
               source_ids_json, created_at, last_seen_at, quality_flags_json, metadata_json
        FROM l2_items
        WHERE status = 'active' AND subject_user_id = ?
        ORDER BY confidence DESC, last_seen_at DESC, id ASC
        LIMIT ?
        ''',
        (user_id, max(1, int(limit or DEFAULT_MAX_L2_ITEMS_PER_USER))),
    ).fetchall()
    return [_row_to_l2_item(row) for row in rows]


def _load_group_l2_items(con: sqlite3.Connection, *, group_id: str, limit: int) -> list[L2SourceItem]:
    rows = con.execute(
        '''
        SELECT id, content, subject_user_id, group_id, scope, confidence, source_type,
               source_ids_json, created_at, last_seen_at, quality_flags_json, metadata_json
        FROM l2_items
        WHERE status = 'active' AND group_id = ? AND scope = 'group'
        ORDER BY CASE WHEN subject_user_id = '' THEN 0 ELSE 1 END,
                 confidence DESC, last_seen_at DESC, id ASC
        LIMIT ?
        ''',
        (group_id, max(1, int(limit or DEFAULT_MAX_L2_ITEMS_PER_USER))),
    ).fetchall()
    return [_row_to_l2_item(row) for row in rows]


def _row_to_l2_item(row: sqlite3.Row) -> L2SourceItem:
    keys = set(row.keys())
    return L2SourceItem(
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
        metadata=_json_dict(row['metadata_json']) if 'metadata_json' in keys else {},
    )


_GAMEPLAY_DOMAIN_TERMS = (
    '口袋帕佬',
    '帕佬',
    '帕鲁',
    'palworld',
)
_GAMEPLAY_STATE_TERMS = (
    '训练家',
    '名单',
    '最强',
    '排行',
    '排名',
    '判定',
    '持有',
    '拥有',
    '捕捉',
    '收服',
    '训练师',
    '对决',
    '胜率',
    '升级',
    '阵容',
    '队伍',
    'help',
    '帮助',
    '入口',
    '文案',
    '旧版',
    'emoji',
    '持续',
    '当前',
    '最近',
    '本轮',
    '这次',
    '今天',
)
_PROJECT_STATE_TERMS = (
    '当前',
    '最近',
    '本轮',
    '这次',
    '今天',
    '刚刚',
    '已经',
    '正在',
    '触发',
    '计数',
    '上线',
    '重启',
    'health',
)
_PROJECT_CONTEXT_TERMS = (
    '修复',
    '部署',
    '服务',
    'worker',
    '测试',
    '回归',
    '队列',
    '任务',
    '阶段',
    '进度',
)
_DURABLE_USER_TERMS = (
    '喜欢',
    '偏好',
    '偏向',
    '倾向',
    '习惯',
    '希望',
    '要求',
    '不要',
    '别',
    '禁忌',
    '不喜欢',
    '反感',
    '不接受',
    '不想',
    '关注',
    '重视',
    '看重',
    '在意',
    '适合',
    '认为',
    '会',
    '经常',
    '通常',
    '已有',
    '不允许',
    '需要',
    '经验',
    '记录',
    '技术流',
    '身份',
    '别名',
    '昵称',
    '关系',
    '权限',
    '长期',
    '稳定',
)
_DURABLE_POLICY_TERMS = (
    '规则',
    '群规',
    '边界',
    '必须',
    '禁止',
    '不能',
    '不要',
    '默认',
    '固定',
    '总是',
    '每次',
    '回复时',
    '处理时',
    '要配',
    '嵌入',
    '依赖',
    '显式@',
    '已取消',
    '门禁',
    '长期',
    '稳定',
    'owner',
)
_DURABLE_IDENTITY_FACT_TERMS = (
    '身份',
    '别名',
    '显示名',
    '常用显示名',
    '自述',
    '来自',
    '常用称呼',
    '绑定名',
    'qq号',
    '账号',
    '车库',
    '军团标签',
    '担任',
    '负责',
    'leader',
    '管理角色',
    '背景',
    '学历',
    '工作',
    '职业',
    '读硕士',
    '毕业论文',
)
_TRANSIENT_LIFESPAN_TERMS = (
    '一次性',
    '临时',
    '本次',
    '本轮',
    '本周',
    '这次',
    '当前',
    '最近',
    '今天',
    '刚刚',
    '短期',
    '中期',
    '进度',
    '状态',
)


def _l3_promotion_reject_text(text: str) -> str:
    content = _clean_profile_text(text)
    if not content:
        return 'empty_l2_content'
    lifespan, reason = _classify_l3_lifespan_text(content)
    if lifespan != 'long_term':
        return reason
    return ''


def _classify_l3_lifespan_text(text: str) -> tuple[str, str]:
    content = _clean_profile_text(text)
    if not content:
        return 'reject', 'empty_l2_content'
    # L2 active status is the canonical semantic quality/lifespan decision made by
    # the 5.4 Mini abstractor. L3 must not apply a competing keyword classifier.
    return 'long_term', 'active_l2_semantic_quality'


def _looks_durable_identity_fact(content: str) -> bool:
    lowered = content.lower()
    return any(term.lower() in lowered for term in _DURABLE_IDENTITY_FACT_TERMS)


def _looks_durable_policy_or_preference(content: str) -> bool:
    lowered = content.lower()
    has_preference = any(term.lower() in lowered for term in _DURABLE_USER_TERMS)
    has_policy = any(term.lower() in lowered for term in _DURABLE_POLICY_TERMS)
    if not (has_preference or has_policy):
        return False
    return True


def _looks_durable_relationship(content: str) -> bool:
    lowered = content.lower()
    if any(term in lowered for term in ('关系', '认识', '绑定关系', '称呼关系', '互动', '称作')):
        return True
    return bool(re.search(r'(和|与).{1,16}(关系|绑定|互称|认识)', content))


def _looks_strong_durable_statement(content: str) -> bool:
    lowered = content.lower()
    strong_terms = (
        '偏好', '偏向', '倾向', '喜欢', '不喜欢', '习惯', '希望', '要求', '不要', '别',
        '禁忌', '反感', '不接受', '身份', '别名', '常用', '长期', '稳定', '固定',
        '默认', '每次', '总是', '关系',
    )
    return (
        any(term.lower() in lowered for term in strong_terms)
        or _looks_durable_identity_fact(content)
        or _looks_durable_relationship(content)
    )


def _l3_promotion_reject_reason(item: L2SourceItem, *, text: str = '') -> str:
    return _l3_promotion_reject_text(' '.join(part for part in (item.content, text) if part))


def _l3_promotable_items(items: list[L2SourceItem]) -> tuple[list[L2SourceItem], int]:
    out = [item for item in items if not _l3_promotion_reject_reason(item)]
    return out, len(items) - len(out)


def _mark_l2_kg_processed(con: sqlite3.Connection, *, l2_id: str, processed_at: str, detail: str = '') -> None:
    con.execute(
        '''
        UPDATE l2_items
        SET l3_kg_status = 'processed',
            l3_kg_processed_at = ?,
            l3_kg_attempts = l3_kg_attempts + 1,
            l3_kg_last_error = ?
        WHERE id = ?
        ''',
        (processed_at, detail[:220], l2_id),
    )
    con.execute(
        '''
        UPDATE l3_consumer_jobs
        SET status = 'processed', attempts = attempts + 1, processed_at = ?,
            last_error = ?, output_refs_json = ?
        WHERE consumer = ? AND l2_fact_id = ?
          AND l2_revision = (SELECT revision FROM l2_items WHERE id = ?)
        ''',
        (processed_at, detail[:220], json.dumps([f'kg:l2:{l2_id}']), L3_GRAPH_CONSUMER, l2_id, l2_id),
    )


def _mark_l2_kg_retry(con: sqlite3.Connection, *, l2_id: str, error: str) -> None:
    con.execute(
        '''
        UPDATE l2_items
        SET l3_kg_status = 'pending',
            l3_kg_attempts = l3_kg_attempts + 1,
            l3_kg_last_error = ?
        WHERE id = ?
        ''',
        (error[:220], l2_id),
    )
    con.execute(
        '''
        UPDATE l3_consumer_jobs
        SET status = 'pending', attempts = attempts + 1, last_error = ?
        WHERE consumer = ? AND l2_fact_id = ?
          AND l2_revision = (SELECT revision FROM l2_items WHERE id = ?)
        ''',
        (error[:220], L3_GRAPH_CONSUMER, l2_id, l2_id),
    )


def _mark_l2_kg_failed(con: sqlite3.Connection, *, l2_id: str, error: str) -> None:
    con.execute(
        '''
        UPDATE l2_items
        SET l3_kg_status = 'failed',
            l3_kg_attempts = l3_kg_attempts + 1,
            l3_kg_last_error = ?
        WHERE id = ?
        ''',
        (error[:220], l2_id),
    )
    con.execute(
        '''
        UPDATE l3_consumer_jobs
        SET status = 'failed', attempts = attempts + 1, last_error = ?
        WHERE consumer = ? AND l2_fact_id = ?
          AND l2_revision = (SELECT revision FROM l2_items WHERE id = ?)
        ''',
        (error[:220], L3_GRAPH_CONSUMER, l2_id, l2_id),
    )


def _l3_graph_extractor_prompt(*, items: list[L2SourceItem]) -> str:
    payload = {
        'node_labels': list(KG_NODE_LABELS),
        'relations': list(KG_RELATION_TYPES),
        'l2_items': [
            {
                'id': item.id,
                'content': item.content[:500],
                'subject_user_id': item.subject_user_id,
                'memory_kind': str((item.metadata or {}).get('memory_kind') or 'user_fact'),
                'related_user_ids': _string_list((item.metadata or {}).get('related_user_ids'))[:2],
                'group_id': item.group_id,
                'scope': item.scope,
                'confidence': round(item.confidence, 2),
                'source_ids': item.source_ids[:5],
                'user_name': str((item.metadata or {}).get('user_name') or '')[:80],
                'nickname': str((item.metadata or {}).get('nickname') or '')[:80],
                'aliases': _string_list((item.metadata or {}).get('aliases'))[:6],
                'last_seen_at': item.last_seen_at,
            }
            for item in items
        ],
    }
    return (
        '你是 QQMA L3 知识图谱抽取器。只输出 JSON。\n'
        '从 active L2 候选抽取可长期化的白名单 nodes/edges；不要猜测。Person 的 name 必须用稳定 user_id，昵称只放 aliases。\n'
        f'{L3_PROMOTION_BOUNDARY_PROMPT}\n'
        f'{L3_USER_RELATION_BOUNDARY_PROMPT}\n'
        '输出格式：{"nodes":[{"temp_id":"n1","label":"Person|Preference|Skill|Trait|Goal|Belief|Event|Concept|Location|Item|Topic|Group","name":"...","content":"...","confidence":0.0-1.0,"user_id":"","group_id":"","aliases":[],"source_l2_ids":["l2_..."],"properties":{}}],"edges":[{"source":"n1","target":"n2","relation":"HAS_PREFERENCE|HAS_SKILL|HAS_TRAIT|HAS_GOAL|HAS_BELIEF|KNOWS|PARTICIPATED_IN|LOCATED_AT|HAPPENED_AT|PART_OF|LEADS_TO|CONTRADICTS|SUPPORTS|RELATED_TO","confidence":0.0-1.0,"source_l2_ids":["l2_..."]}]}\n'
        '每个 node/edge 必须引用输入 L2 id。无长期知识输出空数组。\n'
        '输入 JSON：\n'
        f'{json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}'
    )


def _l3_extractor_prompt(*, user_id: str, items: list[L2SourceItem]) -> str:
    payload = {
        'subject_user_id': user_id,
        'l2_items': [
            {
                'id': item.id,
                'content': item.content,
                'group_id': item.group_id,
                'scope': item.scope,
                'confidence': round(item.confidence, 2),
                'source_ids': item.source_ids[:6],
                'user_name': str((item.metadata or {}).get('user_name') or '')[:80],
                'aliases': _string_list((item.metadata or {}).get('aliases'))[:6],
                'last_seen_at': item.last_seen_at,
                'quality_flags': item.quality_flags[:8],
            }
            for item in items
        ],
    }
    return (
        '你是 QQMA memory v2 的 L3 user_profile 抽象器。只输出 JSON，不要解释。\n'
        '任务：只从输入的 active L2 稳定记忆中，为指定 subject_user_id 抽象长期用户画像。\n'
        '要合并近义重复，避免复制 L2 原文。宁缺毋滥，只保留长期稳定、可复用的信息。\n'
        f'{L3_PROMOTION_BOUNDARY_PROMPT}\n'
        '不要加入群整体事实，除非该事实明确描述这个用户。不要猜测，不要补充外部知识。\n'
        '过滤：一次性即时事件、低置信项、prompt 标记、本地路径、密码/token/密钥、无证据项。\n'
        '分类：identity=身份/称呼/别名；preferences=偏好/习惯；boundaries=禁忌/明确不要；relationships=关系/权限/协作关系；stable_facts=长期稳定事实。\n'
        '必须输出：{"identity":[{"text":"...","confidence":0.0-1.0,"evidence_l2_ids":["l2_..."]}],'
        '"preferences":[],"boundaries":[],"relationships":[],"stable_facts":[],"conflicts":[]}\n'
        '约束：每条 text 不超过 120 中文字；confidence 取保守值；每条必须有 evidence_l2_ids，且只能引用输入里的 L2 id。\n'
        '输入 JSON：\n'
        f'{json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}'
    )


def _l3_batch_extractor_prompt(*, items_by_user: dict[str, list[L2SourceItem]]) -> str:
    payload = {
        'users': [
            {
                'user_id': user_id,
                'l2_items': [
                    {
                        'id': item.id,
                        'content': item.content,
                        'group_id': item.group_id,
                        'scope': item.scope,
                        'confidence': round(item.confidence, 2),
                        'source_ids': item.source_ids[:6],
                        'user_name': str((item.metadata or {}).get('user_name') or '')[:80],
                        'aliases': _string_list((item.metadata or {}).get('aliases'))[:6],
                        'last_seen_at': item.last_seen_at,
                        'quality_flags': item.quality_flags[:8],
                    }
                    for item in items
                ],
            }
            for user_id, items in items_by_user.items()
        ],
    }
    return (
        '你是 QQMA memory v2 的 L3 user_profile 批量抽象器。只输出 JSON，不要解释。\n'
        '任务：一次只从输入 active L2 中，为最多 3 个 user_id 分别抽象长期用户画像；不要把 A 用户事实写到 B 用户。\n'
        f'{L3_PROMOTION_BOUNDARY_PROMPT}\n'
        '标准：合并近义重复，宁缺毋滥；只保留长期稳定可复用信息；过滤即时事件、低置信、prompt/path/secrets、无证据项。\n'
        '分类：identity=身份/称呼/别名；preferences=偏好/习惯；boundaries=禁忌；relationships=关系/权限/协作；stable_facts=长期事实。\n'
        '每个输入 L2 必须有且仅有一个结论：被某条画像 evidence_l2_ids 引用（可与近义事实合并），或列入 not_promotable。'
        'not_promotable 只允许事实确实非长期画像时使用，reason 必须是简短英文原因码，不得用于省略可提升事实。\n'
        '必须输出：{"users":[{"user_id":"...","identity":[{"text":"...","confidence":0.0-1.0,"evidence_l2_ids":["l2_..."]}],'
        '"preferences":[],"boundaries":[],"relationships":[],"stable_facts":[],"conflicts":[],"not_promotable":[{"l2_id":"l2_...","reason":"transient_event"}]}]}。\n'
        '约束：每条 text 不超过 120 中文字；每条 evidence_l2_ids 和 not_promotable.l2_id 只能引用同一 user 输入里的 L2 id。\n'
        '输入 JSON：\n'
        f'{json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}'
    )


def _group_l3_extractor_prompt(*, group_id: str, items: list[L2SourceItem]) -> str:
    payload = {
        'group_id': group_id,
        'l2_items': [
            {
                'id': item.id,
                'content': item.content,
                'subject_user_id': item.subject_user_id,
                'memory_kind': str((item.metadata or {}).get('memory_kind') or 'user_fact'),
                'related_user_ids': _string_list((item.metadata or {}).get('related_user_ids'))[:2],
                'scope': item.scope,
                'user_name': str((item.metadata or {}).get('user_name') or '')[:80],
                'aliases': _string_list((item.metadata or {}).get('aliases'))[:6],
                'confidence': round(item.confidence, 2),
                'source_ids': item.source_ids[:6],
                'last_seen_at': item.last_seen_at,
                'quality_flags': item.quality_flags[:8],
            }
            for item in items
        ],
    }
    return (
        '你是 QQMA memory v2 的 L3 group_profile 抽象器。只输出 JSON，不要解释。\n'
        '任务：只从输入的当前群 active L2 候选中，抽象群长期画像。\n'
        '要合并近义重复，避免复制 L2 原文。宁缺毋滥，只保留长期稳定、可复用的群聊事实。\n'
        f'{L3_PROMOTION_BOUNDARY_PROMPT}\n'
        f'{L3_USER_RELATION_BOUNDARY_PROMPT}\n'
        '不要输出单个用户画像偏好，除非它描述的是该用户在当前群里的稳定角色/关系。跨用户事实保留 subject_user_id；group_lexicon 是群所有、subject 可为空，只能作为语境解释放入 topics/stable_facts，不得变成机器人复用辱骂词的风格。不得跨 group。不要猜测，不要补充外部知识。\n'
        '过滤：一次性即时事件、低置信项、prompt 标记、本地路径、密码/token/密钥、无证据项。\n'
        '分类：rules=群规则/流程；atmosphere=群氛围/语气；topics=长期话题/长期梗；boundaries=群禁忌/不要；relationships=成员关系/群内角色；stable_facts=其他长期群事实。\n'
        '每个输入 L2 必须有且仅有一个结论：被某条画像 evidence_l2_ids 引用（可合并），或列入 not_promotable；reason 必须是简短英文原因码。\n'
        '必须输出：{"rules":[{"text":"...","confidence":0.0-1.0,"evidence_l2_ids":["l2_..."]}],'
        '"atmosphere":[],"topics":[],"boundaries":[],"relationships":[],"stable_facts":[],"conflicts":[],"not_promotable":[{"l2_id":"l2_...","reason":"user_only_fact"}]}\n'
        '约束：每条 text 不超过 120 中文字；confidence 取保守值；每条必须有 evidence_l2_ids，且只能引用输入里的 L2 id。\n'
        '输入 JSON：\n'
        f'{json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}'
    )


def _call_l3_extractor(prompt: str, *, timeout_seconds: int, lane_name: str) -> str:
    if lane_name not in {
        L3_USER_PROFILE_LANE,
        L3_USER_PROFILE_BATCH_LANE,
        L3_GROUP_PROFILE_LANE,
    }:
        raise ValueError(f'unsupported_l3_profile_lane:{lane_name}')
    session_key = prepare_machine_session(lane_name, SUMMARIZER_MODEL)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', delete=False, prefix='qqma_l3_user_profile_', suffix='.txt') as handle:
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
                session_key,
                '--message-file',
                str(prompt_path),
                '--timeout',
                str(int(timeout_seconds or DEFAULT_L3_TIMEOUT_SECONDS)),
            ],
            env=openclaw_cli_env(),
            capture_output=True,
            text=True,
            timeout=int(timeout_seconds or DEFAULT_L3_TIMEOUT_SECONDS) + 30,
            check=False,
        )
    finally:
        try:
            prompt_path.unlink()
        except Exception:
            pass
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or 'l3_user_profile_cli_failed')[:500])
    data = _parse_json_object(proc.stdout)
    text = _extract_openclaw_agent_text(data)
    if not text:
        raise RuntimeError('l3_user_profile_cli_missing_text')
    assert_session_model(session_key, SUMMARIZER_MODEL)
    complete_machine_session_event(lane_name, session_key)
    return text


def _call_l3_graph_extractor(prompt: str, *, timeout_seconds: int) -> str:
    session_key = prepare_machine_session(L3_GRAPH_LANE, SUMMARIZER_MODEL)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', delete=False, prefix='qqma_l3_graph_', suffix='.txt') as handle:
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
                session_key,
                '--message-file',
                str(prompt_path),
                '--timeout',
                str(int(timeout_seconds or DEFAULT_L3_TIMEOUT_SECONDS)),
            ],
            env=openclaw_cli_env(),
            capture_output=True,
            text=True,
            timeout=int(timeout_seconds or DEFAULT_L3_TIMEOUT_SECONDS) + 30,
            check=False,
        )
    finally:
        try:
            prompt_path.unlink()
        except Exception:
            pass
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or 'l3_graph_cli_failed')[:500])
    data = _parse_json_object(proc.stdout)
    text = _extract_openclaw_agent_text(data)
    if not text:
        raise RuntimeError('l3_graph_cli_missing_text')
    assert_session_model(session_key, SUMMARIZER_MODEL)
    complete_machine_session_event(L3_GRAPH_LANE, session_key)
    return text


def _parse_l3_extractor_output(raw: str) -> dict[str, Any]:
    data = _parse_json_object(raw)
    if isinstance(data.get('reply'), str):
        nested = _parse_json_object(data.get('reply') or '')
        if nested:
            data = nested
    if not any(isinstance(data.get(section), list) for section in SECTIONS):
        raise ValueError('l3_output_missing_sections')
    return data


def _parse_l3_graph_extractor_output(raw: str, *, allowed_l2_ids: set[str]) -> dict[str, list[dict[str, Any]]]:
    data = _parse_json_object(raw)
    if isinstance(data.get('reply'), str):
        nested = _parse_json_object(data.get('reply') or '')
        if nested:
            data = nested
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    for raw_node in data.get('nodes') or []:
        if not isinstance(raw_node, dict):
            continue
        label = str(raw_node.get('label') or raw_node.get('type') or '').strip()
        if label not in KG_NODE_LABELS:
            continue
        evidence = [l2_id for l2_id in _string_list(raw_node.get('source_l2_ids') or raw_node.get('evidence_l2_ids')) if l2_id in allowed_l2_ids]
        if not evidence:
            continue
        name = ' '.join(str(raw_node.get('name') or '').split())[:120]
        content = _clean_profile_text(raw_node.get('content') or name)
        if not name and not content:
            continue
        confidence = max(0.0, min(1.0, _safe_float(raw_node.get('confidence'))))
        if confidence < 0.45:
            continue
        nodes.append({
            'temp_id': str(raw_node.get('temp_id') or raw_node.get('id') or f'n{len(nodes) + 1}'),
            'label': label,
            'name': name or content[:80],
            'content': content or name,
            'confidence': confidence,
            'user_id': _safe_id(raw_node.get('user_id')),
            'group_id': _safe_id(raw_node.get('group_id')),
            'aliases': _string_list(raw_node.get('aliases'))[:20],
            'source_l2_ids': evidence[:24],
            'properties': raw_node.get('properties') if isinstance(raw_node.get('properties'), dict) else {},
        })
    node_refs = {str(node.get('temp_id') or '') for node in nodes}
    for raw_edge in data.get('edges') or []:
        if not isinstance(raw_edge, dict):
            continue
        relation = str(raw_edge.get('relation') or raw_edge.get('type') or '').strip()
        source = str(raw_edge.get('source') or raw_edge.get('source_id') or '')
        target = str(raw_edge.get('target') or raw_edge.get('target_id') or '')
        if relation not in KG_RELATION_TYPES or source not in node_refs or target not in node_refs:
            continue
        evidence = [l2_id for l2_id in _string_list(raw_edge.get('source_l2_ids') or raw_edge.get('evidence_l2_ids')) if l2_id in allowed_l2_ids]
        if not evidence:
            continue
        edges.append({
            'source': source,
            'target': target,
            'relation': relation,
            'confidence': max(0.0, min(1.0, _safe_float(raw_edge.get('confidence')) or 0.65)),
            'source_l2_ids': evidence[:24],
        })
    return {'nodes': nodes, 'edges': edges}


def _parse_l3_batch_extractor_output(raw: str, *, allowed_user_ids: set[str]) -> dict[str, dict[str, Any]]:
    data = _parse_json_object(raw)
    if isinstance(data.get('reply'), str):
        nested = _parse_json_object(data.get('reply') or '')
        if nested:
            data = nested
    raw_users = data.get('users')
    if not isinstance(raw_users, list):
        raise ValueError('l3_batch_output_missing_users')
    out: dict[str, dict[str, Any]] = {}
    for raw_user in raw_users:
        if not isinstance(raw_user, dict):
            continue
        uid = _safe_id(raw_user.get('user_id'))
        if not uid or uid not in allowed_user_ids or uid in out:
            continue
        if not any(isinstance(raw_user.get(section), list) for section in SECTIONS):
            continue
        out[uid] = {section: raw_user.get(section) if isinstance(raw_user.get(section), list) else [] for section in SECTIONS}
        out[uid]['conflicts'] = raw_user.get('conflicts') if isinstance(raw_user.get('conflicts'), list) else []
        out[uid]['not_promotable'] = raw_user.get('not_promotable') if isinstance(raw_user.get('not_promotable'), list) else []
    if not out:
        raise ValueError('l3_batch_output_no_valid_users')
    return out


def _parse_group_l3_extractor_output(raw: str) -> dict[str, Any]:
    data = _parse_json_object(raw)
    if isinstance(data.get('reply'), str):
        nested = _parse_json_object(data.get('reply') or '')
        if nested:
            data = nested
    if not any(isinstance(data.get(section), list) for section in GROUP_SECTIONS):
        raise ValueError('group_l3_output_missing_sections')
    return data


def _not_promotable_decisions(extracted: dict[str, Any], *, allowed_l2_ids: set[str]) -> dict[str, str]:
    """Return only explicit, auditable per-L2 rejection decisions."""
    decisions: dict[str, str] = {}
    for raw in extracted.get('not_promotable') if isinstance(extracted.get('not_promotable'), list) else []:
        if not isinstance(raw, dict):
            continue
        fact_id = str(raw.get('l2_id') or raw.get('id') or '').strip()
        reason = '_'.join(re.findall(r'[a-z0-9]+', str(raw.get('reason') or '').lower()))[:80]
        if fact_id in allowed_l2_ids and reason:
            decisions[fact_id] = reason
    return decisions


def _profile_evidence_ids(profile: dict[str, Any], *, sections: tuple[str, ...] = SECTIONS) -> set[str]:
    evidence = set(_string_list((profile.get('evidence') or {}).get('l2_item_ids')))
    for section in sections:
        for item in profile.get(section) if isinstance(profile.get(section), list) else []:
            if isinstance(item, dict) and str(item.get('status') or 'active') == 'active':
                evidence.update(_string_list(item.get('evidence_l2_ids')))
    return evidence


def _build_profile_document(
    *,
    user_id: str,
    items: list[L2SourceItem],
    extracted: dict[str, Any],
    mode: str,
    source_db: Path,
    max_profile_items_per_section: int,
    existing_profile: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], int, int, int]:
    now = datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')
    evidence_by_id = {item.id: item for item in items}
    sections: dict[str, list[dict[str, Any]]] = {section: [] for section in SECTIONS}
    seen_text: set[str] = set()
    deletion_records = _profile_item_deletion_records(existing_profile or {})
    accepted = 0
    rejected = 0
    returned = 0
    for section in SECTIONS:
        raw_items = extracted.get(section)
        if not isinstance(raw_items, list):
            continue
        for raw_item in raw_items:
            if not isinstance(raw_item, dict):
                continue
            returned += 1
            normalized = _normalize_profile_item(
                raw_item,
                user_id=user_id,
                section=section,
                evidence_by_id=evidence_by_id,
                updated_at=now,
            )
            if normalized is None:
                rejected += 1
                continue
            if _profile_item_is_deleted(normalized, deletion_records):
                rejected += 1
                continue
            key = f"{section}:{_norm(normalized['text'])}"
            if key in seen_text:
                rejected += 1
                continue
            seen_text.add(key)
            sections[section].append(normalized)
            accepted += 1
            if len(sections[section]) >= max(1, int(max_profile_items_per_section or DEFAULT_MAX_PROFILE_ITEMS_PER_SECTION)):
                break
    conflicts = _normalize_conflicts(extracted.get('conflicts'), user_id=user_id, evidence_by_id=evidence_by_id, updated_at=now)
    sections = _merge_existing_profile_sections(
        sections=sections,
        existing_profile=existing_profile or {},
        source_db=source_db,
        max_items=max_profile_items_per_section,
        refreshed_l2_ids=set(evidence_by_id),
    )
    evidence_l2_ids = sorted({l2_id for values in sections.values() for item in values for l2_id in item['evidence_l2_ids']})
    source_ids = sorted({source_id for l2_id in evidence_l2_ids for source_id in (evidence_by_id[l2_id].source_ids if l2_id in evidence_by_id else [])})
    confidences = [float(item['confidence']) for values in sections.values() for item in values]
    profile = {
        'schema_version': SCHEMA_VERSION,
        'user_id': user_id,
        'status': 'active',
        'confidence': round(sum(confidences) / len(confidences), 3) if confidences else 0.0,
        'generated_at': now,
        'updated_at': now,
        'source': {
            'type': 'qqma_memory_v2_l2_active',
            'l2_db_name': source_db.name,
            'l2_item_count': len(items),
            'builder': 'build_l3_user_profile.py',
            'mode': mode,
            'model': SUMMARIZER_MODEL if mode == EXTRACTION_MODE_LLM else '',
        },
        'identity': sections['identity'],
        'preferences': sections['preferences'],
        'boundaries': sections['boundaries'],
        'relationships': sections['relationships'],
        'stable_facts': sections['stable_facts'],
        'conflicts': conflicts,
        'evidence': {
            'l2_item_ids': evidence_l2_ids,
            'source_ids': source_ids[:80],
        },
    }
    if deletion_records:
        profile[PROFILE_ITEM_DELETIONS_KEY] = deletion_records
    _preserve_runtime_profile(profile=profile, existing=existing_profile or {})
    _attach_entity_index(profile, sections=SECTIONS, subject_type='user')
    return profile, accepted, rejected, returned


def _merge_existing_profile_sections(
    *,
    sections: dict[str, list[dict[str, Any]]],
    existing_profile: dict[str, Any],
    source_db: Path,
    max_items: int,
    refreshed_l2_ids: set[str] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    evidence_ids = {
        l2_id
        for section in SECTIONS
        for item in (existing_profile.get(section) if isinstance(existing_profile.get(section), list) else [])
        if isinstance(item, dict) and str(item.get('status') or 'active') == 'active'
        for l2_id in _string_list(item.get('evidence_l2_ids'))
    }
    active_evidence = _active_l2_ids(db_path=source_db) & evidence_ids
    refreshed = {str(value) for value in (refreshed_l2_ids or set()) if str(value)}
    merged: dict[str, list[dict[str, Any]]] = {}
    for section in SECTIONS:
        new_items = list(sections.get(section) or [])
        seen = {_norm(str(item.get('text') or '')) for item in new_items}
        for item in existing_profile.get(section) if isinstance(existing_profile.get(section), list) else []:
            if not isinstance(item, dict) or str(item.get('status') or 'active') != 'active':
                continue
            evidence = set(_string_list(item.get('evidence_l2_ids')))
            if not evidence or not (evidence & active_evidence):
                continue
            # An incremental L2 revision re-abstracts every profile claim
            # backed by that fact id. Keeping the previous text merely because
            # the L2 row is still active leaves stale claims (for example an
            # old device) beside the new abstraction.
            if evidence & refreshed:
                continue
            key = _norm(str(item.get('text') or ''))
            if not key or key in seen:
                continue
            seen.add(key)
            new_items.append(item)
        merged[section] = new_items[:max(1, int(max_items or DEFAULT_MAX_PROFILE_ITEMS_PER_SECTION))]
    return merged



def _build_group_profile_document(
    *,
    group_id: str,
    items: list[L2SourceItem],
    extracted: dict[str, Any],
    mode: str,
    source_db: Path,
    max_profile_items_per_section: int,
    existing_profile: dict[str, Any] | None = None,
    refreshed_l2_ids: set[str] | None = None,
) -> tuple[dict[str, Any], int, int, int]:
    now = datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')
    evidence_by_id = {item.id: item for item in items}
    sections: dict[str, list[dict[str, Any]]] = {section: [] for section in GROUP_SECTIONS}
    seen_text: set[str] = set()
    accepted = 0
    rejected = 0
    returned = 0
    for section in GROUP_SECTIONS:
        raw_items = extracted.get(section)
        if not isinstance(raw_items, list):
            continue
        for raw_item in raw_items:
            if not isinstance(raw_item, dict):
                continue
            returned += 1
            normalized = _normalize_group_profile_item(
                raw_item,
                group_id=group_id,
                section=section,
                evidence_by_id=evidence_by_id,
                updated_at=now,
            )
            if normalized is None:
                rejected += 1
                continue
            key = f"{section}:{_norm(normalized['text'])}"
            if key in seen_text:
                rejected += 1
                continue
            seen_text.add(key)
            sections[section].append(normalized)
            accepted += 1
            if len(sections[section]) >= max(1, int(max_profile_items_per_section or DEFAULT_MAX_PROFILE_ITEMS_PER_SECTION)):
                break
    conflicts = _normalize_group_conflicts(extracted.get('conflicts'), group_id=group_id, evidence_by_id=evidence_by_id, updated_at=now)
    if existing_profile:
        sections = _merge_existing_group_profile_sections(
            sections=sections,
            existing_profile=existing_profile,
            source_db=source_db,
            max_items=max_profile_items_per_section,
            refreshed_l2_ids=refreshed_l2_ids if refreshed_l2_ids is not None else set(evidence_by_id),
        )
    evidence_l2_ids = sorted({l2_id for values in sections.values() for item in values for l2_id in item['evidence_l2_ids']})
    source_ids = sorted({
        *{source_id for l2_id in evidence_l2_ids for source_id in (evidence_by_id[l2_id].source_ids if l2_id in evidence_by_id else [])},
        *_string_list(((existing_profile or {}).get('evidence') or {}).get('source_ids')),
    })
    subject_user_ids = sorted({
        *{evidence_by_id[l2_id].subject_user_id for l2_id in evidence_l2_ids if l2_id in evidence_by_id and evidence_by_id[l2_id].subject_user_id},
        *_string_list(((existing_profile or {}).get('evidence') or {}).get('subject_user_ids')),
    })
    confidences = [float(item['confidence']) for values in sections.values() for item in values]
    profile = {
        'schema_version': GROUP_SCHEMA_VERSION,
        'group_id': group_id,
        'status': 'active',
        'confidence': round(sum(confidences) / len(confidences), 3) if confidences else 0.0,
        'generated_at': now,
        'updated_at': now,
        'source': {
            'type': 'qqma_memory_v2_l2_group_active',
            'l2_db_name': source_db.name,
            'l2_item_count': len(items),
            'builder': 'build_l3_user_profile.py',
            'mode': mode,
            'model': SUMMARIZER_MODEL if mode == EXTRACTION_MODE_LLM else '',
        },
        'rules': sections['rules'],
        'atmosphere': sections['atmosphere'],
        'topics': sections['topics'],
        'boundaries': sections['boundaries'],
        'relationships': sections['relationships'],
        'stable_facts': sections['stable_facts'],
        'conflicts': conflicts,
        'evidence': {
            'l2_item_ids': evidence_l2_ids,
            'source_ids': source_ids[:80],
            'subject_user_ids': subject_user_ids[:80],
        },
    }
    _attach_entity_index(profile, sections=GROUP_SECTIONS, subject_type='group')
    return profile, accepted, rejected, returned


def _merge_existing_group_profile_sections(
    *,
    sections: dict[str, list[dict[str, Any]]],
    existing_profile: dict[str, Any],
    source_db: Path,
    max_items: int,
    refreshed_l2_ids: set[str],
) -> dict[str, list[dict[str, Any]]]:
    """Keep active group claims not re-abstracted by this exact queue slice."""
    evidence_ids = {
        l2_id
        for section in GROUP_SECTIONS
        for item in (existing_profile.get(section) if isinstance(existing_profile.get(section), list) else [])
        if isinstance(item, dict) and str(item.get('status') or 'active') == 'active'
        for l2_id in _string_list(item.get('evidence_l2_ids'))
    }
    active_evidence = _active_l2_ids(db_path=source_db) & evidence_ids
    merged: dict[str, list[dict[str, Any]]] = {}
    for section in GROUP_SECTIONS:
        new_items = list(sections.get(section) or [])
        seen = {_norm(str(item.get('text') or '')) for item in new_items if isinstance(item, dict)}
        for item in existing_profile.get(section) if isinstance(existing_profile.get(section), list) else []:
            if not isinstance(item, dict) or str(item.get('status') or 'active') != 'active':
                continue
            evidence = set(_string_list(item.get('evidence_l2_ids')))
            if not evidence or not (evidence & active_evidence) or evidence & refreshed_l2_ids:
                continue
            key = _norm(str(item.get('text') or ''))
            if not key or key in seen:
                continue
            seen.add(key)
            new_items.append(item)
        merged[section] = new_items[:max(1, int(max_items or DEFAULT_MAX_PROFILE_ITEMS_PER_SECTION))]
    return merged


def _normalize_profile_item(
    item: dict[str, Any],
    *,
    user_id: str,
    section: str,
    evidence_by_id: dict[str, L2SourceItem],
    updated_at: str,
) -> dict[str, Any] | None:
    text = _clean_profile_text(item.get('text') or item.get('content') or '')
    if not text or len(text) < 4 or _has_prompt_marker(text):
        return None
    evidence_l2_ids = [value for value in _string_list(item.get('evidence_l2_ids') or item.get('evidence_ids')) if value in evidence_by_id]
    if not evidence_l2_ids:
        return None
    if any(_l3_promotion_reject_reason(evidence_by_id[l2_id], text=text) for l2_id in evidence_l2_ids):
        return None
    confidence = _safe_float(item.get('confidence'))
    if confidence <= 0:
        confidence = min(evidence_by_id[l2_id].confidence for l2_id in evidence_l2_ids)
    confidence = round(max(0.0, min(0.99, confidence)), 2)
    if confidence < MIN_ITEM_CONFIDENCE:
        return None
    group_ids = sorted({evidence_by_id[l2_id].group_id for l2_id in evidence_l2_ids if evidence_by_id[l2_id].group_id})
    source_ids = sorted({source_id for l2_id in evidence_l2_ids for source_id in evidence_by_id[l2_id].source_ids})
    item_id = _profile_item_id(user_id=user_id, section=section, text=text, evidence_l2_ids=evidence_l2_ids)
    return {
        'id': item_id,
        'type': section,
        'text': text,
        'confidence': confidence,
        'status': 'active',
        'updated_at': updated_at,
        'evidence_l2_ids': evidence_l2_ids,
        'evidence_source_ids': source_ids[:16],
        'group_ids': group_ids[:12],
    }


def _profile_item_fingerprint(*, section: str, text: str) -> str:
    payload = f'{section}\0{_norm(text)}'.encode('utf-8')
    return 'sha256:' + hashlib.sha256(payload).hexdigest()


def _profile_item_deletion_records(profile: dict[str, Any]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    seen: set[tuple[str, str, tuple[str, ...]]] = set()
    raw_records = profile.get(PROFILE_ITEM_DELETIONS_KEY)
    if not isinstance(raw_records, list):
        return records
    for raw in raw_records:
        if not isinstance(raw, dict):
            continue
        section = str(raw.get('section') or '').strip()
        fingerprint = str(raw.get('text_fingerprint') or '').strip()
        evidence_l2_ids = sorted(set(_string_list(raw.get('evidence_l2_ids'))))
        if section not in SECTIONS or not fingerprint.startswith('sha256:'):
            continue
        key = (section, fingerprint, tuple(evidence_l2_ids))
        if key in seen:
            continue
        seen.add(key)
        records.append({
            'item_id': _safe_id(raw.get('item_id')),
            'section': section,
            'text_fingerprint': fingerprint,
            'evidence_l2_ids': evidence_l2_ids,
            'deleted_at': str(raw.get('deleted_at') or ''),
            'restored_at': str(raw.get('restored_at') or ''),
            'restore_audit_id': _safe_id(raw.get('restore_audit_id')),
            'restore_reference': str(raw.get('restore_reference') or ''),
        })
    return records


def _profile_item_is_deleted(item: dict[str, Any], deletion_records: list[dict[str, Any]]) -> bool:
    section = str(item.get('type') or '')
    fingerprint = _profile_item_fingerprint(section=section, text=str(item.get('text') or ''))
    evidence_ids = set(_string_list(item.get('evidence_l2_ids')))
    for record in deletion_records:
        if record['section'] != section:
            continue
        if record.get('restored_at'):
            continue
        if record['text_fingerprint'] == fingerprint:
            return True
        deleted_evidence_ids = set(_string_list(record.get('evidence_l2_ids')))
        if evidence_ids and deleted_evidence_ids and evidence_ids.issubset(deleted_evidence_ids):
            return True
    return False


def delete_l3_profile_item(
    *,
    user_id: str,
    item_id: str,
    profile_root: Path | None = None,
    kg_path: Path | None = None,
) -> dict[str, Any]:
    uid = _safe_id(user_id)
    target_item_id = _safe_id(item_id)
    if not uid or not target_item_id:
        return {'ok': False, 'error': 'user_id_and_item_id_required'}
    path = user_profile_path(uid, root=profile_root or user_profile_root())
    profile = _read_profile(path, user_id=uid)
    found: dict[str, Any] | None = None
    found_section = ''
    for section in SECTIONS:
        for item in profile.get(section, []):
            if isinstance(item, dict) and _safe_id(item.get('id')) == target_item_id:
                found = item
                found_section = section
                break
        if found is not None:
            break
    if found is None:
        return {'ok': False, 'error': 'profile_item_not_found', 'user_id': uid, 'item_id': target_item_id}

    now = datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')
    records = _profile_item_deletion_records(profile)
    records.append({
        'item_id': target_item_id,
        'section': found_section,
        'text_fingerprint': _profile_item_fingerprint(section=found_section, text=str(found.get('text') or '')),
        'evidence_l2_ids': sorted(set(_string_list(found.get('evidence_l2_ids')))),
        'deleted_at': now,
    })
    profile[PROFILE_ITEM_DELETIONS_KEY] = _profile_item_deletion_records({PROFILE_ITEM_DELETIONS_KEY: records})
    profile[found_section] = [
        item for item in profile.get(found_section, [])
        if not isinstance(item, dict) or _safe_id(item.get('id')) != target_item_id
    ]
    profile['confidence'] = _profile_confidence(profile)
    profile['updated_at'] = now
    _attach_entity_index(profile, sections=SECTIONS, subject_type='user')
    _write_user_profile_atomic(path, profile)
    kg_result = delete_l3_kg_node(
        node_id=_kg_profile_item_node_id(target_item_id),
        kg_path=kg_path,
        hard=True,
    )
    return {
        'ok': True,
        'user_id': uid,
        'item_id': target_item_id,
        'profile_path': str(path),
        'kg': kg_result,
    }



def _exact_profile_item(profile: dict[str, Any], *, section: str, item_id: str) -> dict[str, Any] | None:
    for item in profile.get(section, []) if isinstance(profile.get(section), list) else []:
        if isinstance(item, dict) and _safe_id(item.get('id')) == item_id:
            return item
    return None


def restore_l3_profile_item_tombstone(
    *,
    evidence: dict[str, Any],
    profile_root: Path | None = None,
    kg_path: Path | None = None,
    rebuild_derived: bool = True,
) -> dict[str, Any]:
    """Restore one deleted profile item without erasing its deletion audit."""
    if not isinstance(evidence, dict):
        return {'ok': False, 'error': 'frozen_restore_evidence_required'}
    audit_id = str(evidence.get('corrective_audit_id') or '').strip()
    reference = str(evidence.get('review_reference') or '').strip()
    if not audit_id or reference != AUDITED_RESTORE_REVIEW_REFERENCE:
        return {'ok': False, 'error': 'corrective_audit_reference_required'}
    uid = _safe_id(evidence.get('user_id'))
    section = str(evidence.get('section') or '').strip()
    item_id = _safe_id(evidence.get('item_id'))
    tombstone = evidence.get('current_tombstone')
    restore_item = evidence.get('restore_item')
    restore_index = evidence.get('restore_index')
    if not uid or section not in SECTIONS or not item_id or not isinstance(tombstone, dict) or not isinstance(restore_item, dict):
        return {'ok': False, 'error': 'complete_l3_restore_evidence_required'}
    if not isinstance(restore_index, int) or restore_index < 0:
        return {'ok': False, 'error': 'restore_index_required'}
    if (
        uid != AUDITED_RESTORE_USER_ID
        or section != 'preferences'
        or item_id != AUDITED_RESTORE_L3_ITEM_ID
        or restore_item != AUDITED_RESTORE_L3_ITEM
        or tombstone.get('item_id') != item_id
        or tombstone.get('section') != section
        or tombstone.get('text_fingerprint') != _profile_item_fingerprint(section=section, text=str(restore_item.get('text') or ''))
        or set(_string_list(tombstone.get('evidence_l2_ids'))) != {AUDITED_RESTORE_L2_FACT_ID}
    ):
        return {'ok': False, 'error': 'restore_item_identity_mismatch'}
    if _canonical_restore_digest(restore_item) != AUDITED_RESTORE_L3_ITEM_SHA256:
        return {'ok': False, 'error': 'frozen_l3_item_mismatch'}
    if _canonical_restore_digest(evidence.get('source_context')) != AUDITED_RESTORE_SOURCE_CONTEXT_SHA256:
        return {'ok': False, 'error': 'source_context_evidence_mismatch'}
    if tombstone.get('restored_at') or tombstone.get('restore_audit_id') or tombstone.get('restore_reference'):
        return {'ok': False, 'error': 'tombstone_already_restored'}

    path = user_profile_path(uid, root=profile_root or user_profile_root())
    profile = _read_profile(path, user_id=uid)
    original_profile = json.loads(json.dumps(profile, ensure_ascii=False))
    if _exact_profile_item(profile, section=section, item_id=item_id) is not None:
        return {'ok': False, 'error': 'l3_current_item_mismatch'}
    records = _profile_item_deletion_records(profile)
    matching = [record for record in records if record == tombstone and record.get('item_id') == item_id and record.get('section') == section]
    if len(matching) != 1:
        return {'ok': False, 'error': 'l3_tombstone_mismatch'}
    if audit_id in [str(row.get('audit_id') or '') for row in profile.get(PROFILE_ITEM_LIFECYCLE_AUDIT_KEY, []) if isinstance(row, dict)]:
        return {'ok': False, 'error': 'corrective_audit_id_already_used'}
    items = profile.get(section) if isinstance(profile.get(section), list) else []
    if restore_index > len(items):
        return {'ok': False, 'error': 'restore_index_out_of_range'}

    restored_tombstone = dict(tombstone)
    restored_tombstone.update({
        'restored_at': datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
        'restore_audit_id': audit_id,
        'restore_reference': reference,
    })
    profile[PROFILE_ITEM_DELETIONS_KEY] = [
        restored_tombstone if record == tombstone else record
        for record in records
    ]
    profile[section] = [*items[:restore_index], dict(restore_item), *items[restore_index:]]
    audit = {
        'audit_id': audit_id,
        'version': AUDITED_RESTORE_VERSION,
        'operation': 'corrective_restore',
        'review_reference': reference,
        'user_id': uid,
        'item_id': item_id,
        'section': section,
        'raw_message_ids': [str(value).strip() for value in evidence.get('raw_message_ids', []) if str(value).strip()],
        'created_at': datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
    }
    if not audit['raw_message_ids']:
        return {'ok': False, 'error': 'raw_message_evidence_required'}
    if set(audit['raw_message_ids']) != AUDITED_RESTORE_RAW_MESSAGE_IDS:
        return {'ok': False, 'error': 'raw_message_evidence_mismatch'}
    lifecycle_audits = profile.get(PROFILE_ITEM_LIFECYCLE_AUDIT_KEY)
    if not isinstance(lifecycle_audits, list):
        lifecycle_audits = []
    profile[PROFILE_ITEM_LIFECYCLE_AUDIT_KEY] = [*lifecycle_audits, audit]
    profile['confidence'] = _profile_confidence(profile)
    profile['updated_at'] = audit['created_at']
    _attach_entity_index(profile, sections=SECTIONS, subject_type='user')
    derived: dict[str, Any] = {'skipped': True}
    kg_con: sqlite3.Connection | None = None
    profile_written = False
    try:
        if rebuild_derived:
            kg_con = connect_l3_kg(kg_path)
            kg_con.execute('BEGIN IMMEDIATE')
            kg_result = _insert_profile_kg(
                kg_con,
                profile={'user_id': uid, section: [dict(restore_item)]},
                profile_path=path,
                sections=SECTIONS,
                subject_type='user',
            )
            derived = {
                'entity_index': {'ok': True, 'profiles_updated': 1, 'written_paths': [str(path)]},
                'kg': {'ok': True, 'mode': 'targeted_upsert', **kg_result},
            }
        _write_user_profile_atomic(path, profile)
        profile_written = True
        if kg_con is not None:
            kg_con.commit()
    except Exception as exc:
        if kg_con is not None:
            kg_con.rollback()
        if profile_written:
            try:
                _write_user_profile_atomic(path, original_profile)
            except Exception as rollback_exc:
                raise RuntimeError('l3_restore_profile_rollback_failed') from rollback_exc
        raise exc
    finally:
        if kg_con is not None:
            kg_con.close()
    return {
        'ok': True,
        'version': AUDITED_RESTORE_VERSION,
        'corrective_audit_id': audit_id,
        'review_reference': reference,
        'user_id': uid,
        'item_id': item_id,
        'profile_path': str(path),
        'derived': derived,
    }

def _normalize_group_profile_item(
    item: dict[str, Any],
    *,
    group_id: str,
    section: str,
    evidence_by_id: dict[str, L2SourceItem],
    updated_at: str,
) -> dict[str, Any] | None:
    text = _clean_profile_text(item.get('text') or item.get('content') or '')
    if not text or len(text) < 4 or _has_prompt_marker(text):
        return None
    evidence_l2_ids = [value for value in _string_list(item.get('evidence_l2_ids') or item.get('evidence_ids')) if value in evidence_by_id]
    if not evidence_l2_ids:
        return None
    if any(_l3_promotion_reject_reason(evidence_by_id[l2_id], text=text) for l2_id in evidence_l2_ids):
        return None
    if any(evidence_by_id[l2_id].group_id != group_id for l2_id in evidence_l2_ids):
        return None
    confidence = _safe_float(item.get('confidence'))
    if confidence <= 0:
        confidence = min(evidence_by_id[l2_id].confidence for l2_id in evidence_l2_ids)
    confidence = round(max(0.0, min(0.99, confidence)), 2)
    if confidence < MIN_ITEM_CONFIDENCE:
        return None
    subject_user_ids = sorted({evidence_by_id[l2_id].subject_user_id for l2_id in evidence_l2_ids if evidence_by_id[l2_id].subject_user_id})
    source_ids = sorted({source_id for l2_id in evidence_l2_ids for source_id in evidence_by_id[l2_id].source_ids})
    item_id = _profile_item_id(user_id=f'group:{group_id}', section=section, text=text, evidence_l2_ids=evidence_l2_ids)
    return {
        'id': item_id,
        'type': section,
        'text': text,
        'confidence': confidence,
        'status': 'active',
        'updated_at': updated_at,
        'evidence_l2_ids': evidence_l2_ids,
        'evidence_source_ids': source_ids[:16],
        'subject_user_ids': subject_user_ids[:16],
    }


def _normalize_conflicts(value: Any, *, user_id: str, evidence_by_id: dict[str, L2SourceItem], updated_at: str) -> list[dict[str, Any]]:
    conflicts: list[dict[str, Any]] = []
    if not isinstance(value, list):
        return conflicts
    for raw in value:
        if not isinstance(raw, dict):
            continue
        text = _clean_profile_text(raw.get('text') or raw.get('issue') or '')
        evidence_l2_ids = [item for item in _string_list(raw.get('evidence_l2_ids') or raw.get('evidence_ids')) if item in evidence_by_id]
        if not text or not evidence_l2_ids:
            continue
        conflicts.append({
            'id': _profile_item_id(user_id=user_id, section='conflict', text=text, evidence_l2_ids=evidence_l2_ids),
            'text': text,
            'status': 'conflict',
            'updated_at': updated_at,
            'evidence_l2_ids': evidence_l2_ids,
        })
    return conflicts[:8]


def _normalize_group_conflicts(value: Any, *, group_id: str, evidence_by_id: dict[str, L2SourceItem], updated_at: str) -> list[dict[str, Any]]:
    conflicts: list[dict[str, Any]] = []
    if not isinstance(value, list):
        return conflicts
    for raw in value:
        if not isinstance(raw, dict):
            continue
        text = _clean_profile_text(raw.get('text') or raw.get('issue') or '')
        evidence_l2_ids = [item for item in _string_list(raw.get('evidence_l2_ids') or raw.get('evidence_ids')) if item in evidence_by_id]
        if not text or not evidence_l2_ids:
            continue
        if any(evidence_by_id[l2_id].group_id != group_id for l2_id in evidence_l2_ids):
            continue
        conflicts.append({
            'id': _profile_item_id(user_id=f'group:{group_id}', section='conflict', text=text, evidence_l2_ids=evidence_l2_ids),
            'text': text,
            'status': 'conflict',
            'updated_at': updated_at,
            'evidence_l2_ids': evidence_l2_ids,
        })
    return conflicts[:8]


def _base_profile(*, existing: dict[str, Any], user_id: str, updated_at: str) -> dict[str, Any]:
    if existing.get('schema_version') == SCHEMA_VERSION and str(existing.get('user_id') or '') == user_id:
        profile = json.loads(json.dumps(existing, ensure_ascii=False))
    else:
        profile = {
            'schema_version': SCHEMA_VERSION,
            'user_id': user_id,
            'status': 'active',
            'confidence': 0.0,
            'generated_at': updated_at,
            'updated_at': updated_at,
            'source': {'type': 'legacy_user_profile_migration', 'builder': 'build_l3_user_profile.py'},
            'evidence': {},
        }
        for section in SECTIONS:
            profile[section] = []
        profile['conflicts'] = []
    for section in SECTIONS:
        if not isinstance(profile.get(section), list):
            profile[section] = []
    if not isinstance(profile.get('conflicts'), list):
        profile['conflicts'] = []
    if not isinstance(profile.get('evidence'), dict):
        profile['evidence'] = {}
    _preserve_runtime_profile(profile=profile, existing=existing)
    return profile


def _preserve_runtime_profile(*, profile: dict[str, Any], existing: dict[str, Any]) -> None:
    runtime = existing.get('runtime_profile') if isinstance(existing.get('runtime_profile'), dict) else None
    if not runtime:
        return
    profile['runtime_profile'] = json.loads(json.dumps(runtime, ensure_ascii=False))
    profile['runtime_profile_schema_version'] = str(existing.get('runtime_profile_schema_version') or 'qqma_user_profile_runtime_v1')
    source = profile.setdefault('source', {})
    if isinstance(source, dict):
        source['runtime_owner'] = 'profile_state.py'
        source['legacy_user_profiles_active'] = False


def _read_profile(path: Path, *, user_id: str) -> dict[str, Any]:
    if not path.exists():
        return _base_profile(existing={}, user_id=user_id, updated_at=datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'))
    return read_json_object(path)


def _profile_confidence(profile: dict[str, Any]) -> float:
    confidences = [float(item.get('confidence') or 0.0) for section in SECTIONS for item in profile.get(section, []) if isinstance(item, dict)]
    return round(sum(confidences) / len(confidences), 3) if confidences else 0.0


def _deterministic_profile(items: list[L2SourceItem]) -> dict[str, Any]:
    out: dict[str, list[dict[str, Any]]] = {section: [] for section in SECTIONS}
    for item in items:
        if _l3_promotion_reject_reason(item):
            continue
        section = 'stable_facts'
        content = item.content
        if any(marker in content for marker in ('叫我', '我叫', '我是', '身份', '别名')):
            section = 'identity'
        elif any(marker in content for marker in ('不要', '别', '禁忌', '不喜欢')):
            section = 'boundaries'
        elif any(marker in content for marker in ('喜欢', '偏好', '习惯', '希望', '要求')):
            section = 'preferences'
        elif any(marker in content for marker in ('关系', '管理员', '协作', '负责', '权限')):
            section = 'relationships'
        out[section].append({
            'text': _clean_profile_text(content),
            'confidence': item.confidence,
            'evidence_l2_ids': [item.id],
        })
    out['conflicts'] = []
    return out


def _merge_required_profile_facts(
    extracted: dict[str, Any],
    *,
    required_items: list[L2SourceItem],
) -> dict[str, Any]:
    """Use the audited L2 text as the canonical projection for a controlled replay."""
    required_ids = {item.id for item in required_items}
    merged = json.loads(json.dumps(extracted if isinstance(extracted, dict) else {}, ensure_ascii=False))
    for section in SECTIONS:
        merged[section] = [
            item for item in (merged.get(section) if isinstance(merged.get(section), list) else [])
            if not isinstance(item, dict) or not (set(_string_list(item.get('evidence_l2_ids'))) & required_ids)
        ]
    merged['not_promotable'] = [
        item for item in (merged.get('not_promotable') if isinstance(merged.get('not_promotable'), list) else [])
        if not isinstance(item, dict) or str(item.get('l2_id') or item.get('id') or '') not in required_ids
    ]
    deterministic = _deterministic_profile(required_items)
    for section in SECTIONS:
        merged[section].extend(deterministic.get(section) or [])
    if not isinstance(merged.get('conflicts'), list):
        merged['conflicts'] = []
    return merged


def _deterministic_group_profile(items: list[L2SourceItem]) -> dict[str, Any]:
    out: dict[str, list[dict[str, Any]]] = {section: [] for section in GROUP_SECTIONS}
    for item in items:
        if _l3_promotion_reject_reason(item):
            continue
        if str((item.metadata or {}).get('memory_kind') or '') == 'user_relation':
            # Debug projection has no semantic stability judge; a raw interaction
            # must not be relabeled as a durable relationship by keyword fallback.
            continue
        content = _clean_profile_text(item.content)
        if not content:
            continue
        section = 'stable_facts'
        if any(marker in content for marker in ('规则', '流程', '必须', '需要', '权限', '审核', '申请')):
            section = 'rules'
        elif any(marker in content for marker in ('氛围', '语气', '玩笑', '吐槽', '聊天风格', '群风格')):
            section = 'atmosphere'
        elif any(marker in content for marker in ('话题', '长期', '常聊', '梗', '军团', 'WOTB', '坦克')):
            section = 'topics'
        elif any(marker in content for marker in ('不要', '别', '禁忌', '不喜欢', '避免')):
            section = 'boundaries'
        elif any(marker in content for marker in ('关系', '管理员', '群主', '负责', '成员', '协作')):
            section = 'relationships'
        out[section].append({
            'text': content,
            'confidence': item.confidence,
            'evidence_l2_ids': [item.id],
        })
    out['conflicts'] = []
    return out


def _attach_entity_index(profile: dict[str, Any], *, sections: tuple[str, ...], subject_type: str) -> None:
    nodes_by_name: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, str]] = []
    for section in sections:
        for item in profile.get(section) or []:
            if not isinstance(item, dict) or str(item.get('status') or 'active') != 'active':
                continue
            item_id = str(item.get('id') or '').strip()
            text = _clean_profile_text(item.get('text') or '')
            if not item_id or not text:
                continue
            evidence_l2_ids = _string_list(item.get('evidence_l2_ids'))
            for term in _entity_terms(text):
                node = nodes_by_name.setdefault(term, {
                    'id': _entity_node_id(profile=profile, name=term),
                    'type': 'entity',
                    'subject_type': subject_type,
                    'name': term,
                    'aliases': [],
                    'sections': [],
                    'profile_item_ids': [],
                    'evidence_l2_ids': [],
                })
                _append_unique(node['sections'], section, limit=12)
                _append_unique(node['profile_item_ids'], item_id, limit=24)
                for l2_id in evidence_l2_ids:
                    _append_unique(node['evidence_l2_ids'], l2_id, limit=32)
                edge_id = f"{node['id']}->{item_id}"
                if not any(edge.get('id') == edge_id for edge in edges):
                    edges.append({
                        'id': edge_id,
                        'source': node['id'],
                        'target': item_id,
                        'type': 'entity_mentions_profile_item',
                    })
    nodes = sorted(nodes_by_name.values(), key=lambda node: (len(node.get('profile_item_ids') or []), len(node.get('evidence_l2_ids') or []), str(node.get('name') or '')), reverse=True)[:160]
    keep_node_ids = {str(node.get('id') or '') for node in nodes}
    profile['entity_index'] = {
        'schema_version': 'qqma_l3_entity_index_v1',
        'source': 'profile_items_and_l2_evidence',
        'subject_type': subject_type,
        'nodes': nodes,
        'edges': [edge for edge in edges if edge.get('source') in keep_node_ids][:320],
    }


def _entity_node_id(*, profile: dict[str, Any], name: str) -> str:
    subject = str(profile.get('user_id') or profile.get('group_id') or '')
    raw = json.dumps({'subject': subject, 'name': name}, ensure_ascii=False, sort_keys=True)
    return 'l3ent_' + hashlib.sha256(raw.encode('utf-8')).hexdigest()[:20]


def _kg_profile_entity_node_id(*, subject_type: str, user_id: str, group_id: str, name: str) -> str:
    return _direct_l2_entity_node_id(
        subject_type=subject_type,
        user_id=_safe_id(user_id),
        group_id=_safe_id(group_id),
        term=_clean_entity_name(name),
    )


def _entity_terms(text: str) -> list[str]:
    value = str(text or '').lower()
    terms: list[str] = []
    for term in re.findall(r'[a-z0-9_]+', value):
        if len(term) >= 2 and term not in _ENTITY_STOP_TERMS:
            terms.append(term)
    for chunk in re.findall(r'[\u4e00-\u9fff]+', value):
        if len(chunk) <= 2:
            if chunk not in _ENTITY_STOP_TERMS:
                terms.append(chunk)
            continue
        for idx in range(len(chunk) - 1):
            term = chunk[idx:idx + 2]
            if term not in _ENTITY_STOP_TERMS:
                terms.append(term)
    return _dedupe_terms(terms, limit=48)


def _append_unique(values: list[str], value: str, *, limit: int) -> None:
    text = str(value or '').strip()
    if not text or text in values or len(values) >= limit:
        return
    values.append(text)


def _dedupe_terms(values: list[str], *, limit: int) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value or '').strip().lower()
        if len(text) < 2 or text in seen:
            continue
        seen.add(text)
        out.append(text[:40])
        if len(out) >= limit:
            break
    return out


def _active_l2_ids(*, db_path: Path | None = None) -> set[str]:
    source_db = db_path or l2_db_path()
    if not source_db.exists():
        return set()
    con = connect_l2(source_db)
    try:
        return {str(row['id'] or '') for row in con.execute("SELECT id FROM l2_items WHERE status = 'active'").fetchall()}
    finally:
        con.close()


def _kg_row_has_stale_l2_source(row: dict[str, Any], *, active_l2_ids: set[str]) -> bool:
    evidence_l2_ids = _json_list(row.get('evidence_l2_json'))
    if not evidence_l2_ids:
        return False
    return not bool(set(evidence_l2_ids) & active_l2_ids)


def _kg_duplicate_node_groups(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = {}
    for row in nodes:
        if row.get('status') != 'active':
            continue
        properties = _json_dict(row.get('properties_json'))
        source_ref = str(properties.get('source_ref') or '').strip()
        chunk_id = str(properties.get('chunk_id') or '').strip()
        knowledge_identity = ''
        if str(properties.get('source_kind') or '') == 'knowledge_base':
            knowledge_identity = source_ref or chunk_id or str(properties.get('source_path') or '').strip()
        key = json.dumps(
            {
                'subject_type': row.get('subject_type') or '',
                'user_id': row.get('user_id') or '',
                'group_id': row.get('group_id') or '',
                'node_type': row.get('node_type') or '',
                'name': str(row.get('name') or '').strip().lower(),
                'text': str(row.get('text') or '').strip().lower(),
                'knowledge_identity': knowledge_identity,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        buckets.setdefault(key, []).append(row)
    groups: list[dict[str, Any]] = []
    for rows in buckets.values():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda row: (-int(row.get('access_count') or 0), -float(row.get('confidence') or 0), str(row.get('id') or '')))
        groups.append({
            'keep_id': rows[0]['id'],
            'ids': [row['id'] for row in rows],
            'node_type': rows[0].get('node_type') or '',
            'name': rows[0].get('name') or '',
            'count': len(rows),
        })
    return sorted(groups, key=lambda group: (-int(group.get('count') or 0), str(group.get('keep_id') or '')))


def _kg_merge_nodes(con: sqlite3.Connection, *, keep_id: str, drop_id: str, reason: str, updated_at: str) -> None:
    keep = con.execute('SELECT * FROM nodes WHERE id = ?', (keep_id,)).fetchone()
    drop = con.execute('SELECT * FROM nodes WHERE id = ?', (drop_id,)).fetchone()
    if not keep or not drop or keep_id == drop_id:
        return
    keep_dict = dict(keep)
    drop_dict = dict(drop)
    evidence_l2 = _dedupe_terms(_json_list(keep_dict.get('evidence_l2_json')) + _json_list(drop_dict.get('evidence_l2_json')), limit=200)
    terms = _dedupe_terms(_json_list(keep_dict.get('terms_json')) + _json_list(drop_dict.get('terms_json')), limit=200)
    aliases = _dedupe_terms(_json_list(keep_dict.get('aliases_json')) + _json_list(drop_dict.get('aliases_json')), limit=200)
    properties = _json_dict(keep_dict.get('properties_json'))
    properties.update(_json_dict(drop_dict.get('properties_json')))
    properties['merged_drop_node_id'] = drop_id
    properties['merge_reason'] = reason
    con.execute(
        '''
        UPDATE nodes
        SET confidence = MAX(confidence, ?),
            evidence_l2_json = ?,
            evidence_legacy_json = ?,
            terms_json = ?,
            aliases_json = ?,
            properties_json = ?,
            updated_at = ?
        WHERE id = ?
        ''',
        (
            float(drop_dict.get('confidence') or 0),
            json.dumps(evidence_l2, ensure_ascii=False),
            '[]',
            json.dumps(terms, ensure_ascii=False),
            json.dumps(aliases, ensure_ascii=False),
            json.dumps(properties, ensure_ascii=False, sort_keys=True),
            updated_at,
            keep_id,
        ),
    )
    con.execute('UPDATE edges SET source_id = ? WHERE source_id = ?', (keep_id, drop_id))
    con.execute('UPDATE edges SET target_id = ? WHERE target_id = ?', (keep_id, drop_id))
    con.execute("UPDATE nodes SET status = ?, updated_at = ? WHERE id = ?", (f'archived_{reason}', updated_at, drop_id))


def _kg_delete_edges(con: sqlite3.Connection, edge_ids: list[str]) -> None:
    ids = [edge_id for edge_id in edge_ids if edge_id]
    if not ids:
        return
    con.executemany('DELETE FROM edges WHERE id = ?', [(edge_id,) for edge_id in ids])


def _kg_mark_nodes(con: sqlite3.Connection, node_ids: list[str], *, status: str, reason: str, updated_at: str) -> None:
    for node_id in node_ids:
        row = con.execute('SELECT properties_json FROM nodes WHERE id = ?', (node_id,)).fetchone()
        if not row:
            continue
        properties = _json_dict(row['properties_json'])
        properties['maintenance_reason'] = reason
        properties['maintenance_version'] = L3_KG_ADMIN_VERSION
        con.execute(
            'UPDATE nodes SET status = ?, updated_at = ?, properties_json = ? WHERE id = ?',
            (status, updated_at, json.dumps(properties, ensure_ascii=False, sort_keys=True), node_id),
        )


def _compact_kg_node(row: dict[str, Any]) -> dict[str, Any]:
    return {
        'id': row.get('id') or '',
        'node_type': row.get('node_type') or '',
        'name': row.get('name') or '',
        'text': row.get('text') or '',
        'subject_type': row.get('subject_type') or '',
        'user_id': row.get('user_id') or '',
        'group_id': row.get('group_id') or '',
        'confidence': row.get('confidence') or 0,
        'evidence_l2_ids': _json_list(row.get('evidence_l2_json')),
        'status': row.get('status') or '',
    }


def _insert_raw_node(con: sqlite3.Connection, row: dict[str, Any]) -> None:
    columns = [info[1] for info in con.execute('PRAGMA table_info(nodes)').fetchall()]
    values = {column: row.get(column) for column in columns}
    placeholders = ','.join('?' for _ in columns)
    con.execute(
        f"INSERT OR REPLACE INTO nodes({','.join(columns)}) VALUES ({placeholders})",
        [values[column] for column in columns],
    )


def _insert_raw_edge(con: sqlite3.Connection, row: dict[str, Any]) -> None:
    columns = [info[1] for info in con.execute('PRAGMA table_info(edges)').fetchall()]
    values = {column: row.get(column) for column in columns}
    placeholders = ','.join('?' for _ in columns)
    con.execute(
        f"INSERT OR REPLACE INTO edges({','.join(columns)}) VALUES ({placeholders})",
        [values[column] for column in columns],
    )


def _json_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            data = json.loads(value)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}


_ENTITY_STOP_TERMS = {
    '用户', '偏好', '要求', '希望', '长期', '稳定', '记忆', '系统', '当前', '这个', '那个',
    '需要', '可以', '不要', '没有', '进行', '应该', '时候', 'the', 'and', 'for',
}


def _pin_l3_builder_session_model() -> bool:
    return _pin_openclaw_session_model(L3_USER_PROFILE_LANE)


def _pin_l3_graph_session_model() -> bool:
    return _pin_openclaw_session_model(L3_GRAPH_LANE)


def _pin_openclaw_session_model(lane_name: str) -> bool:
    prepare_machine_session(lane_name, SUMMARIZER_MODEL)
    return True


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    atomic_write_json_object(path, data)


def _write_user_profile_atomic(path: Path, profile: dict[str, Any]) -> None:
    with UserProfileDocumentLock(path):
        latest = read_json_object(path, missing_ok=True)
        _preserve_runtime_profile(profile=profile, existing=latest)
        atomic_write_json_object(path, profile)


def _profile_item_id(*, user_id: str, section: str, text: str, evidence_l2_ids: list[str]) -> str:
    raw = json.dumps(
        {
            'user_id': user_id,
            'section': section,
            'text': _norm(text),
            'evidence_l2_ids': sorted(evidence_l2_ids),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return 'l3_' + hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]


def _clean_profile_text(value: Any) -> str:
    text = ' '.join(str(value or '').split())
    text = re.sub(r'(?i)(?:[A-Z]:\\|/home/)[^\s，,;；)）\]}]+', '[path_redacted]', text)
    return text[:180].strip()


def _clean_identity_text(value: Any) -> str:
    text = ' '.join(str(value or '').split())
    text = re.sub(r'(?i)(?:[A-Z]:\\|/home/)[^\s，,;；)）\]}]+', '[path_redacted]', text)
    return text[:80]


def _identity_alias_key(value: Any) -> str:
    return ''.join(_clean_identity_text(value).split()).lower()


def _identity_aliases_from_values(values: list[Any], *, excluded_values: list[Any] | None = None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    excluded = {_identity_alias_key(value) for value in (excluded_values or [])}
    excluded.discard('')
    for value in values:
        text = _clean_identity_text(value)
        key = _identity_alias_key(text)
        if not key or key in seen or key in excluded:
            continue
        seen.add(key)
        out.append(text)
    return out[:12]


def _dedupe_identity_aliases(values: list[Any], *, limit: int) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = _clean_identity_text(value)
        key = text.lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= limit:
            break
    return out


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


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = str(item or '').strip()
        if text and text not in out:
            out.append(text[:120])
    return out


def _safe_id(value: Any) -> str:
    return ''.join(ch for ch in str(value or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64]


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except Exception:
        return 0.0


def _safe_int(value: Any) -> int | None:
    try:
        return int(value)
    except Exception:
        return None


def _has_prompt_marker(text: str) -> bool:
    lowered = str(text or '').lower()
    return any(marker.lower() in lowered for marker in PROMPT_MARKERS)


def _norm(text: str) -> str:
    return ' '.join(str(text or '').lower().split())


def _normalize_mode(value: str) -> str:
    raw = str(value or '').strip().lower().replace('-', '_')
    if raw in {'deterministic', 'deterministic_debug', 'debug', 'bootstrap'}:
        return EXTRACTION_MODE_DETERMINISTIC
    return EXTRACTION_MODE_LLM


def main() -> int:
    parser = argparse.ArgumentParser(description='Build QQMA memory v2 L3 user_profile from active L2 memory.')
    parser.add_argument('--user-id', default='')
    parser.add_argument('--self-user-id', action='append', default=[], help='Current adapter account ID; required for user profile builds.')
    parser.add_argument('--group-id', default='')
    parser.add_argument('--db-path', default='')
    parser.add_argument('--output-root', default='')
    parser.add_argument('--build-group-profiles', action='store_true', help='Build group_profile_v2 from active L2 group memories.')
    parser.add_argument('--rebuild-entity-index', action='store_true', help='Refresh derived L3 entity_index inside existing user/group profile JSON.')
    parser.add_argument('--rebuild-kg', action='store_true', help='Rebuild derived SQLite L3 KG from user/group profile v2 JSON.')
    parser.add_argument('--refresh-l2-kg', action='store_true', help='Incrementally extract pending active L2 rows into the derived SQLite L3 KG.')
    parser.add_argument('--refresh-knowledge-kg', action='store_true', help='Refresh curated memory/knowledge_base chunks into the derived SQLite L3 KG.')
    parser.add_argument('--kg-status', action='store_true', help='Inspect derived SQLite L3 KG status.')
    parser.add_argument('--kg-path', default='')
    parser.add_argument('--kg-health', action='store_true', help='Inspect L3 KG lifecycle/admin health for scheduler or daily reports.')
    parser.add_argument('--kg-admin-report', action='store_true', help='Inspect KG maintenance/admin findings.')
    parser.add_argument('--kg-maintenance', action='store_true', help='Run KG maintenance inside the existing L3 owner.')
    parser.add_argument('--dry-run', action='store_true', help='Preview maintenance/admin changes without mutating.')
    parser.add_argument('--kg-search', default='', help='Search KG nodes by bounded query.')
    parser.add_argument('--kg-export', default='', help='Export KG nodes/edges/meta to JSON.')
    parser.add_argument('--kg-import', dest='kg_import', default='', help='Import a KG JSON export.')
    parser.add_argument('--kg-save-node', action='store_true', help='Create or update one KG node.')
    parser.add_argument('--kg-correct-node', default='', help='Correct one KG node id.')
    parser.add_argument('--kg-delete-node', default='', help='Archive or hard-delete one KG node id.')
    parser.add_argument('--kg-delete-hard', action='store_true')
    parser.add_argument('--delete-profile-item', default='', help='Permanently delete one user L3 profile item and suppress its regeneration.')
    parser.add_argument('--kg-merge-keep', default='')
    parser.add_argument('--kg-merge-drop', default='')
    parser.add_argument('--kg-node-id', default='')
    parser.add_argument('--kg-node-type', default='')
    parser.add_argument('--kg-node-name', default='')
    parser.add_argument('--kg-node-text', default='')
    parser.add_argument('--kg-node-subject-type', choices=['user', 'group'], default='user')
    parser.add_argument('--kg-node-confidence', type=float, default=-1.0)
    parser.add_argument('--all-l2-kg', action='store_true', help='Refresh direct L2 KG extraction for all active L2 rows instead of pending rows only.')
    parser.add_argument('--mode', choices=['llm', 'deterministic', 'deterministic_debug'], default='llm')
    parser.add_argument('--max-users', type=int, default=DEFAULT_MAX_USERS)
    parser.add_argument('--max-groups', type=int, default=DEFAULT_MAX_GROUPS)
    parser.add_argument('--min-l2-items', type=int, default=DEFAULT_MIN_L2_ITEMS)
    parser.add_argument('--max-l2-items-per-user', type=int, default=DEFAULT_MAX_L2_ITEMS_PER_USER)
    parser.add_argument('--max-l2-items-per-group', type=int, default=DEFAULT_MAX_L2_ITEMS_PER_USER)
    parser.add_argument('--max-profile-items-per-section', type=int, default=DEFAULT_MAX_PROFILE_ITEMS_PER_SECTION)
    parser.add_argument('--max-llm-calls', type=int, default=DEFAULT_MAX_LLM_CALLS)
    parser.add_argument('--timeout-seconds', type=int, default=DEFAULT_L3_TIMEOUT_SECONDS)
    args = parser.parse_args()
    if args.delete_profile_item:
        result = delete_l3_profile_item(
            user_id=args.user_id,
            item_id=args.delete_profile_item,
            profile_root=Path(args.output_root) if args.output_root else None,
            kg_path=Path(args.kg_path) if args.kg_path else None,
        )
    elif args.kg_status:
        result = l3_kg_status(kg_path=Path(args.kg_path) if args.kg_path else None)
    elif args.kg_health:
        result = l3_kg_health_report(
            kg_path=Path(args.kg_path) if args.kg_path else None,
            db_path=Path(args.db_path) if args.db_path else None,
        )
    elif args.kg_admin_report:
        result = l3_kg_admin_report(
            kg_path=Path(args.kg_path) if args.kg_path else None,
            db_path=Path(args.db_path) if args.db_path else None,
        )
    elif args.kg_maintenance:
        result = run_l3_kg_maintenance(
            kg_path=Path(args.kg_path) if args.kg_path else None,
            db_path=Path(args.db_path) if args.db_path else None,
            dry_run=bool(args.dry_run),
        )
    elif args.kg_search:
        result = search_l3_kg(
            query=args.kg_search,
            user_id=args.user_id,
            group_id=args.group_id,
            kg_path=Path(args.kg_path) if args.kg_path else None,
        )
    elif args.kg_export:
        result = export_l3_kg(output_path=Path(args.kg_export), kg_path=Path(args.kg_path) if args.kg_path else None)
    elif args.kg_import:
        result = import_l3_kg(input_path=Path(args.kg_import), kg_path=Path(args.kg_path) if args.kg_path else None)
    elif args.kg_save_node:
        result = save_l3_kg_node(
            node_id=args.kg_node_id,
            node_type=args.kg_node_type,
            name=args.kg_node_name,
            text=args.kg_node_text,
            subject_type=args.kg_node_subject_type,
            user_id=args.user_id,
            group_id=args.group_id,
            confidence=args.kg_node_confidence if args.kg_node_confidence >= 0 else 0.8,
            kg_path=Path(args.kg_path) if args.kg_path else None,
        )
    elif args.kg_correct_node:
        result = correct_l3_kg_node(
            node_id=args.kg_correct_node,
            name=args.kg_node_name,
            text=args.kg_node_text,
            confidence=args.kg_node_confidence,
            kg_path=Path(args.kg_path) if args.kg_path else None,
        )
    elif args.kg_delete_node:
        result = delete_l3_kg_node(node_id=args.kg_delete_node, kg_path=Path(args.kg_path) if args.kg_path else None, hard=bool(args.kg_delete_hard))
    elif args.kg_merge_keep or args.kg_merge_drop:
        result = merge_l3_kg_nodes(keep_id=args.kg_merge_keep, drop_id=args.kg_merge_drop, kg_path=Path(args.kg_path) if args.kg_path else None)
    elif args.refresh_l2_kg:
        result = refresh_l3_kg_from_l2(
            kg_path=Path(args.kg_path) if args.kg_path else None,
            db_path=Path(args.db_path) if args.db_path else None,
            max_items=args.max_l2_items_per_user,
            only_pending=not bool(args.all_l2_kg),
            mark_processed=True,
            mode=args.mode,
            max_llm_calls=args.max_llm_calls,
            timeout_seconds=args.timeout_seconds,
        )
    elif args.refresh_knowledge_kg:
        result = refresh_l3_kg_from_knowledge_base(
            kg_path=Path(args.kg_path) if args.kg_path else None,
        )
    elif args.rebuild_kg:
        result = rebuild_l3_kg(
            kg_path=Path(args.kg_path) if args.kg_path else None,
            max_user_profiles=args.max_users,
            max_group_profiles=args.max_groups,
        )
    elif args.rebuild_entity_index:
        result = rebuild_l3_entity_indexes(
            user_id=args.user_id,
            group_id=args.group_id,
            profile_root=Path(args.output_root) if args.output_root else None,
            max_profiles=args.max_groups if args.build_group_profiles or args.group_id else args.max_users,
            group_profiles=bool(args.build_group_profiles),
        )
    elif args.build_group_profiles or args.group_id:
        result = build_l3_group_profiles(
            group_id=args.group_id,
            db_path=Path(args.db_path) if args.db_path else None,
            output_root=Path(args.output_root) if args.output_root else None,
            mode=args.mode,
            max_groups=args.max_groups,
            min_l2_items=args.min_l2_items,
            max_l2_items_per_group=args.max_l2_items_per_group,
            max_profile_items_per_section=args.max_profile_items_per_section,
            max_llm_calls=args.max_llm_calls,
            timeout_seconds=args.timeout_seconds,
        )
    else:
        result = build_l3_user_profiles(
            user_id=args.user_id,
            excluded_user_ids=set(args.self_user_id),
            db_path=Path(args.db_path) if args.db_path else None,
            output_root=Path(args.output_root) if args.output_root else None,
            mode=args.mode,
            max_users=args.max_users,
            min_l2_items=args.min_l2_items,
            max_l2_items_per_user=args.max_l2_items_per_user,
            max_profile_items_per_section=args.max_profile_items_per_section,
            max_llm_calls=args.max_llm_calls,
            timeout_seconds=args.timeout_seconds,
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get('ok') else 1


if __name__ == '__main__':
    raise SystemExit(main())
