from __future__ import annotations

import time
from typing import Any

from qq_agent_service.app.group_memory_service import group_memory_path
from qq_agent_service.app.group_recent_context_service import get_group_recent_context
from qq_agent_service.app import memory_semantic_index
from qq_agent_service.app import memory_offline_organizer
from qq_agent_service.app.user_profile_service import (
    PROFILE_CONSOLIDATION_LIGHTWEIGHT_MODEL,
    get_affinity_context,
    load_user_profile,
    profile_items_audit_summary,
    select_profile_items_for_prompt,
    summarize_user_profile,
    user_profile_impression_path,
    user_profile_path,
)
from qq_agent_service.app.user_recent_context_service import get_user_recent_context


MEMORY_PACKET_SCHEMA_VERSION = 'memory_packet_v1'
MEMORY_RECONSTRUCTION_ITEM_LIMIT = 8
MEMORY_RECONSTRUCTION_RECENT_LIMIT = 3
MEMORY_RECONSTRUCTION_USER_RECENT_LIMIT = 8
MEMORY_SEMANTIC_CANDIDATE_LIMIT = 4
MEMORY_SEMANTIC_CANDIDATE_MIN_SCORE = 0.24
MEMORY_SEMANTIC_CONTEXT_SCAN_LIMIT = 40
MEMORY_PROMPT_RESERVED_LABELS = ('【记忆包】', '【单用户先前对话记录】')


def _turn_memory_key(user_id: str | None, group_id: str | None) -> dict[str, str]:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    if gid:
        return {'scope': 'group', 'key': gid}
    return {'scope': 'private', 'key': f'private:{uid or "unknown"}'}


def _source_status(ctx: dict[str, Any] | None, *, source: str, enabled: bool) -> dict[str, Any]:
    data = ctx if isinstance(ctx, dict) else {}
    entries = data.get('entries') if isinstance(data.get('entries'), list) else []
    status = 'ok' if enabled and (entries or source in {'user_profile', 'affinity', 'group_memory'}) else 'missing'
    if not enabled:
        status = 'disabled'
    return {
        'source': source,
        'enabled': enabled,
        'status': status,
        'path': str(data.get('path') or ''),
        'entry_count': len(entries),
    }


def _error_source(source: str, exc: Exception) -> dict[str, Any]:
    return {
        'source': source,
        'enabled': True,
        'status': 'error',
        'error_type': exc.__class__.__name__,
        'error': str(exc)[:200],
    }


def _minimal_profile_context(user_id: str, *, reason: str) -> dict[str, Any]:
    return {
        'enabled': False,
        'user_id': user_id,
        'profile_path': str(user_profile_path(user_id)),
        'profile_impression_path': str(user_profile_impression_path(user_id)),
        'profile_items': [],
        'profile_items_audit': {'owner': 'profile_items[]', 'active_count': 0, 'conflict_count': 0, 'duplicate_semantic_count': 0},
        'profile_consolidation_model': PROFILE_CONSOLIDATION_LIGHTWEIGHT_MODEL,
        'profile_summary': '',
        'recent_context_path': '',
        'recent_context_entries': [],
        'recent_user_memory_count': 0,
        'groups_seen': [],
        'wotb': {},
        'roles': {},
        'affinity': {'score': 50, 'level': 'neutral'},
        'degraded_reason': reason,
    }


def _compact_recent_entries(ctx: dict[str, Any] | None, *, limit: int = MEMORY_RECONSTRUCTION_RECENT_LIMIT) -> list[dict[str, str]]:
    data = ctx if isinstance(ctx, dict) else {}
    entries = data.get('entries') if isinstance(data.get('entries'), list) else []
    out: list[dict[str, str]] = []
    for raw in entries[-max(0, int(limit or 0)):]:
        if not isinstance(raw, dict):
            continue
        text = _sanitize_prompt_reserved_labels(' '.join(str(raw.get('text') or '').split()))[:120]
        if not text:
            continue
        out.append({
            'role': str(raw.get('role') or '')[:20],
            'scope': str(raw.get('scope') or '')[:20],
            'user_id': str(raw.get('user_id') or '')[:40],
            'group_id': str(raw.get('group_id') or '')[:40],
            'message_id': str(raw.get('message_id') or raw.get('inbound_message_id') or '')[:80],
            'text': text,
        })
    return out


def _sanitize_prompt_reserved_labels(text: str) -> str:
    value = str(text or '')
    for label in MEMORY_PROMPT_RESERVED_LABELS:
        value = value.replace(label, label.strip('【】'))
    return value


def _memory_text_norm(text: str) -> str:
    return ' '.join(str(text or '').split())


def _profile_item_memory_contract(item: dict[str, Any]) -> dict[str, Any]:
    return {
        'id': str(item.get('id') or ''),
        'source': str(item.get('source') or ''),
        'category': str(item.get('category') or 'general'),
        'confidence': float(item.get('confidence', 0) or 0),
        'updated_at': str(item.get('updated_at') or ''),
        'update_count': int(item.get('update_count', item.get('evidence_count', 0)) or 0),
        'polarity': str(item.get('polarity') or 'neutral'),
        'status': str(item.get('status') or 'active'),
        'text': str(item.get('text') or '')[:160],
    }


def _build_semantic_candidates(
    *,
    current_text: str,
    task_type: str,
    user_recent_ctx: dict[str, Any],
    group_recent_ctx: dict[str, Any],
    gid: str,
    uid: str,
    limit: int = MEMORY_SEMANTIC_CANDIDATE_LIMIT,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return bounded L2 candidates from the SQLite semantic index.

    These are prompt evidence candidates only; they do not overwrite profile_items[].
    """
    user_entries = user_recent_ctx.get('entries') if isinstance(user_recent_ctx.get('entries'), list) else []
    group_entries = group_recent_ctx.get('entries') if isinstance(group_recent_ctx.get('entries'), list) else []
    index_status = memory_semantic_index.upsert_recent_entries(
        user_id=uid,
        group_id=gid,
        user_recent_entries=user_entries,
        group_recent_entries=group_entries,
    )
    candidates, audit = memory_semantic_index.query_hybrid_topk(
        query_text=f'{task_type} {current_text}',
        user_id=uid,
        group_id=gid,
        top_k=limit,
        min_score=MEMORY_SEMANTIC_CANDIDATE_MIN_SCORE,
        exclude_text=current_text,
    )
    audit['index_status'] = index_status
    current_norm = _memory_text_norm(current_text)
    filtered_candidates: list[dict[str, Any]] = []
    skipped_current = int(audit.get('skipped_current_turn', 0) or 0)
    for item in candidates:
        if isinstance(item, dict):
            item['text'] = _sanitize_prompt_reserved_labels(str(item.get('text') or ''))[:160]
            if current_norm and _memory_text_norm(str(item.get('text') or '')) == current_norm:
                skipped_current += 1
                continue
            filtered_candidates.append(item)
    audit['skipped_current_turn'] = skipped_current
    audit['injected_candidates'] = len(filtered_candidates)
    return filtered_candidates, audit


def _build_memory_reconstruction(
    *,
    uid: str,
    gid: str,
    current_text: str,
    task_type: str,
    user_profile_ctx: dict[str, Any],
    user_recent_ctx: dict[str, Any],
    group_recent_ctx: dict[str, Any],
    group_memory_ctx: dict[str, Any],
    affinity_ctx: dict[str, Any],
    recent_user_memory_count: int,
) -> dict[str, Any]:
    profile_items = user_profile_ctx.get('profile_items') if isinstance(user_profile_ctx.get('profile_items'), list) else []
    selected_items = [
        _profile_item_memory_contract(item)
        for item in profile_items[:MEMORY_RECONSTRUCTION_ITEM_LIMIT]
        if isinstance(item, dict)
    ]
    affinity_status = affinity_ctx.get('status') if isinstance(affinity_ctx.get('status'), dict) else affinity_ctx
    semantic_candidates = []
    semantic_recall_audit: dict[str, Any] = {
        'owner': 'MemoryCoordinator',
        'source_layer': 'L2',
        'engine': memory_semantic_index.EMBEDDING_BACKEND,
        'backend': 'sqlite',
        'status': 'not_run',
        'resource_policy': 'hot_path_sqlite_hybrid_topk_bounded',
    }
    try:
        semantic_candidates, semantic_recall_audit = _build_semantic_candidates(
            current_text=current_text,
            task_type=task_type,
            user_recent_ctx=user_recent_ctx,
            group_recent_ctx=group_recent_ctx,
            gid=gid,
            uid=uid,
        )
    except Exception as exc:
        semantic_recall_audit = {
            'owner': 'MemoryCoordinator',
            'source_layer': 'L2',
            'engine': memory_semantic_index.EMBEDDING_BACKEND,
            'backend': 'sqlite',
            'status': 'error',
            'resource_policy': 'hot_path_sqlite_hybrid_topk_bounded',
            'error_type': exc.__class__.__name__,
            'error': str(exc)[:200],
            'scanned_entries': 0,
            'eligible_candidates': 0,
            'injected_candidates': 0,
        }
    try:
        dream_offline_status = memory_offline_organizer.read_status()
    except Exception as exc:
        dream_offline_status = {
            'owner': 'DreamOfflineOrganizer',
            'source_layer': 'L3-prep',
            'status': 'error',
            'resource_policy': 'single_worker_rss_bounded_not_hot_path',
            'inject_policy': 'not_prompt_fact_source',
            'error_type': exc.__class__.__name__,
            'error': str(exc)[:200],
        }
    try:
        l3_graph_candidates, l3_graph_status = memory_offline_organizer.query_l3_candidates(
            f'{task_type} {current_text}',
            limit=MEMORY_SEMANTIC_CANDIDATE_LIMIT,
        )
    except Exception as exc:
        l3_graph_candidates = []
        l3_graph_status = {
            'owner': 'MemoryCoordinator',
            'source_layer': 'L3',
            'status': 'error',
            'inject_policy': 'candidate_evidence_only_not_profile_override',
            'error_type': exc.__class__.__name__,
            'error': str(exc)[:200],
        }
    return {
        'short_term': {
            'scope': 'group' if gid else 'private',
            'current_user_id': uid,
            'group_id': gid,
            'task_type': task_type,
            'current_text_preview': ' '.join(str(current_text or '').split())[:120],
            'user_recent': _compact_recent_entries(user_recent_ctx, limit=MEMORY_RECONSTRUCTION_USER_RECENT_LIMIT),
            'group_recent': _compact_recent_entries(group_recent_ctx) if gid else [],
        },
        'mid_term': {
            'user_recent_context_path': str(user_profile_ctx.get('recent_context_path') or user_recent_ctx.get('path') or ''),
            'group_recent_context_path': str(group_recent_ctx.get('path') or ''),
            'recent_user_memory_count': recent_user_memory_count,
            'semantic_candidates_owner': 'MemoryCoordinator',
            'semantic_candidates_policy': 'candidate_only',
            'semantic_candidates': semantic_candidates,
            'semantic_recall_audit': semantic_recall_audit,
            'dream_offline_status': dream_offline_status,
            'l3_graph_status': l3_graph_status,
            'l3_graph_candidates': l3_graph_candidates,
            'groups_seen': list(user_profile_ctx.get('groups_seen') or [])[:8],
            'group_memory_status': str(group_memory_ctx.get('status') or ''),
        },
        'long_term': {
            'profile_path': str(user_profile_ctx.get('profile_path') or ''),
            'profile_items_owner': 'profile_items[]',
            'profile_items_audit': user_profile_ctx.get('profile_items_audit') if isinstance(user_profile_ctx.get('profile_items_audit'), dict) else {},
            'selected_profile_items': selected_items,
            'affinity_level': str(affinity_status.get('level') or affinity_status.get('stage') or affinity_ctx.get('level') or ''),
            'trust_score': affinity_status.get('trust_score', affinity_ctx.get('trust_score', '')),
            'key_memories': list(affinity_status.get('key_memories') or [])[:3] if isinstance(affinity_status.get('key_memories'), list) else [],
        },
    }


def build_memory_packet(
    *,
    user_id: str | None,
    group_id: str | None,
    current_text: str,
    task_type: str,
) -> dict[str, Any]:
    """Build the single prompt-facing memory packet for a QQMA turn."""
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip()
    effective_task_type = str(task_type or 'chat')
    audit_events: list[dict[str, Any]] = []
    source_statuses: list[dict[str, Any]] = []
    degradations: list[dict[str, Any]] = []

    try:
        user_profile = load_user_profile(uid)
        loaded_profile_user_id = str(user_profile.get('user_id') or '') if isinstance(user_profile, dict) else ''
        profile_match = bool(loaded_profile_user_id and loaded_profile_user_id == uid)
        audit_events.append({'event_type': 'user_profile_context_user_id_selected', 'payload': {
            'sender_user_id': uid,
            'profile_user_id_loaded': loaded_profile_user_id,
            'match': profile_match,
        }})
        if not profile_match:
            audit_events.append({'event_type': 'identity_context_mismatch_detected', 'payload': {'sender_user_id': uid, 'loaded_profile_user_id': loaded_profile_user_id, 'decision': 'minimal_profile_context'}})
            audit_events.append({'event_type': 'stale_identity_memory_ignored', 'payload': {'sender_user_id': uid, 'loaded_profile_user_id': loaded_profile_user_id}})
            degradations.append({'source': 'user_profile', 'reason': 'profile_user_id_mismatch', 'profile_user_id_loaded': loaded_profile_user_id})
            user_profile = {'user_id': uid}
            loaded_profile_user_id = uid
        profile_summary = summarize_user_profile(
            user_profile,
            include_private=True,
            current_text=current_text,
            task_type=effective_task_type,
            group_id=gid,
        )
        profile_items_for_prompt = select_profile_items_for_prompt(
            user_profile,
            current_text=current_text,
            task_type=effective_task_type,
            group_id=gid,
        )
        profile_items_audit = profile_items_audit_summary(user_profile if isinstance(user_profile, dict) else {'user_id': uid})
        recent_user_memory_count = int(((user_profile.get('consolidation') or {}) if isinstance(user_profile, dict) else {}).get('source_memory_count', 0) or 0)
        affinity_ctx = get_affinity_context(user_profile if isinstance(user_profile, dict) else {'user_id': uid})
        groups_seen = list((user_profile.get('groups_seen') or {}).keys()) if isinstance(user_profile.get('groups_seen'), dict) else []
        user_profile_ctx = {
            'enabled': True,
            'user_id': uid,
            'profile_path': str(user_profile_path(uid)),
            'profile_impression_path': str(user_profile_impression_path(uid)),
            'profile_items': profile_items_for_prompt,
            'profile_items_audit': profile_items_audit,
            'profile_consolidation_model': PROFILE_CONSOLIDATION_LIGHTWEIGHT_MODEL,
            'profile_summary': profile_summary,
            'recent_context_path': '',
            'recent_context_entries': [],
            'recent_user_memory_count': recent_user_memory_count,
            'groups_seen': groups_seen,
            'wotb': user_profile.get('wotb', {}) if isinstance(user_profile.get('wotb'), dict) else {},
            'roles': user_profile.get('roles', {}) if isinstance(user_profile.get('roles'), dict) else {},
            'affinity': affinity_ctx,
        }
        source_statuses.append({
            'source': 'user_profile',
            'enabled': True,
            'status': 'ok',
            'path': str(user_profile_path(uid)),
            'profile_user_id_loaded': loaded_profile_user_id,
            'match': profile_match,
            'profile_item_count': len(profile_items_for_prompt),
            'profile_item_conflict_count': int(profile_items_audit.get('conflict_count', 0) or 0),
            'profile_item_duplicate_semantic_count': int(profile_items_audit.get('duplicate_semantic_count', 0) or 0),
        })
    except Exception as exc:
        loaded_profile_user_id = ''
        profile_match = False
        profile_summary = ''
        recent_user_memory_count = 0
        affinity_ctx = {'score': 50, 'level': 'neutral'}
        user_profile_ctx = _minimal_profile_context(uid, reason=exc.__class__.__name__)
        source_statuses.append(_error_source('user_profile', exc))
        degradations.append({'source': 'user_profile', 'reason': 'read_failed', 'error_type': exc.__class__.__name__})

    try:
        user_recent_ctx = get_user_recent_context(uid, limit=MEMORY_SEMANTIC_CONTEXT_SCAN_LIMIT)
        user_profile_ctx['recent_context_path'] = str(user_recent_ctx.get('path') or '')
        user_profile_ctx['recent_context_entries'] = list(user_recent_ctx.get('entries') or [])
        source_statuses.append(_source_status(user_recent_ctx, source='user_recent_context', enabled=bool(uid)))
    except Exception as exc:
        user_recent_ctx = {'enabled': False, 'user_id': uid, 'path': '', 'entries': [], 'status': 'error'}
        source_statuses.append(_error_source('user_recent_context', exc))
        degradations.append({'source': 'user_recent_context', 'reason': 'read_failed', 'error_type': exc.__class__.__name__})

    try:
        group_recent_ctx = get_group_recent_context(gid, limit=MEMORY_SEMANTIC_CONTEXT_SCAN_LIMIT)
        source_statuses.append(_source_status(group_recent_ctx, source='group_recent_context', enabled=bool(gid)))
    except Exception as exc:
        group_recent_ctx = {'enabled': False, 'group_id': gid, 'path': '', 'entries': [], 'status': 'error'}
        source_statuses.append(_error_source('group_recent_context', exc))
        degradations.append({'source': 'group_recent_context', 'reason': 'read_failed', 'error_type': exc.__class__.__name__})

    group_memory_ctx = {
        'enabled': bool(gid),
        'group_id': gid,
        'path': str(group_memory_path(gid)) if gid else '',
        'address': str(group_memory_path(gid)) if gid else '',
        'status': 'available' if gid else 'absent_for_private_turn',
    }
    source_statuses.append(_source_status(group_memory_ctx, source='group_memory', enabled=bool(gid)))
    session = _turn_memory_key(uid, gid)
    memory_reconstruction = _build_memory_reconstruction(
        uid=uid,
        gid=gid,
        current_text=current_text,
        task_type=effective_task_type,
        user_profile_ctx=user_profile_ctx,
        user_recent_ctx=user_recent_ctx,
        group_recent_ctx=group_recent_ctx,
        group_memory_ctx=group_memory_ctx,
        affinity_ctx=affinity_ctx,
        recent_user_memory_count=recent_user_memory_count,
    )
    mid_term_audit = memory_reconstruction.get('mid_term') if isinstance(memory_reconstruction.get('mid_term'), dict) else {}
    semantic_recall_audit = mid_term_audit.get('semantic_recall_audit') if isinstance(mid_term_audit.get('semantic_recall_audit'), dict) else {}
    if str(semantic_recall_audit.get('status') or '') == 'error':
        degradations.append({'source': 'l2_semantic_index', 'reason': 'query_failed', 'error_type': str(semantic_recall_audit.get('error_type') or '')})
        source_statuses.append({
            'source': 'l2_semantic_index',
            'enabled': True,
            'status': 'error',
            'path': str(semantic_recall_audit.get('index_path') or ''),
            'error_type': str(semantic_recall_audit.get('error_type') or ''),
        })
    else:
        source_statuses.append({
            'source': 'l2_semantic_index',
            'enabled': True,
            'status': str(semantic_recall_audit.get('status') or 'ok'),
            'path': str(semantic_recall_audit.get('index_path') or ''),
            'engine': str(semantic_recall_audit.get('engine') or ''),
            'injected_candidates': int(semantic_recall_audit.get('injected_candidates', 0) or 0),
        })
    dream_status = mid_term_audit.get('dream_offline_status') if isinstance(mid_term_audit.get('dream_offline_status'), dict) else {}
    l3_status = mid_term_audit.get('l3_graph_status') if isinstance(mid_term_audit.get('l3_graph_status'), dict) else {}
    if str(dream_status.get('status') or '') not in {'complete', 'candidate_limit_reached'}:
        degradations.append({'source': 'dream_offline_organizer', 'reason': str(dream_status.get('status') or 'not_run')})
    if str(l3_status.get('status') or '') != 'ready':
        degradations.append({'source': 'l3_graph', 'reason': str(l3_status.get('status') or 'not_ready')})
    source_statuses.extend([
        {
            'source': 'dream_offline_organizer',
            'enabled': True,
            'status': str(dream_status.get('status') or 'not_run'),
            'path': str(dream_status.get('report_path') or ''),
            'inject_policy': str(dream_status.get('inject_policy') or 'not_prompt_fact_source'),
            'review_pending': int(dream_status.get('review_pending', 0) or 0),
        },
        {
            'source': 'l3_graph',
            'enabled': True,
            'status': str(l3_status.get('status') or 'not_ready'),
            'path': str(l3_status.get('path') or ''),
            'inject_policy': str(l3_status.get('inject_policy') or 'candidate_evidence_only_not_profile_override'),
            'injected_candidates': int(l3_status.get('injected_candidates', 0) or 0),
        },
    ])

    return {
        'schema_version': MEMORY_PACKET_SCHEMA_VERSION,
        'created_at_ms': int(time.time() * 1000),
        'session': session,
        'current_user_id': uid,
        'group_id': gid,
        'contexts': {
            'user_profile_context': user_profile_ctx,
            'user_recent_context': user_recent_ctx,
            'group_recent_context': group_recent_ctx,
            'group_memory_context': group_memory_ctx,
        },
        'sources': source_statuses,
        'degradations': degradations,
        'injection_summary': {
            'owner': 'MemoryCoordinator',
            'reconstruction_owner': 'memory_reconstruction',
            'profile_items_count': len(user_profile_ctx.get('profile_items') or []),
            'profile_items_audit': user_profile_ctx.get('profile_items_audit') if isinstance(user_profile_ctx.get('profile_items_audit'), dict) else {},
            'selected_profile_item_ids': [
                str(item.get('id') or '')
                for item in memory_reconstruction.get('long_term', {}).get('selected_profile_items', [])
                if isinstance(item, dict) and str(item.get('id') or '')
            ],
            'user_recent_entries': len(user_recent_ctx.get('entries') or []),
            'group_recent_entries': len(group_recent_ctx.get('entries') or []),
            'semantic_candidate_count': len(memory_reconstruction.get('mid_term', {}).get('semantic_candidates') or []),
            'group_memory_status': str(group_memory_ctx.get('status') or ''),
            'degraded_sources': [str(item.get('source') or '') for item in degradations],
        },
        'memory_reconstruction': memory_reconstruction,
        'audit_events': audit_events + [
            {'event_type': 'memory_packet_built', 'payload': {
                'schema_version': MEMORY_PACKET_SCHEMA_VERSION,
                'session_scope': session['scope'],
                'session_key': session['key'],
                'sources': source_statuses,
                'degraded_sources': [str(item.get('source') or '') for item in degradations],
            }},
        ],
        'profile_summary': profile_summary,
        'recent_user_memory_count': recent_user_memory_count,
        'affinity_ctx': affinity_ctx,
        'loaded_profile_user_id': loaded_profile_user_id,
        'profile_match': profile_match,
    }
