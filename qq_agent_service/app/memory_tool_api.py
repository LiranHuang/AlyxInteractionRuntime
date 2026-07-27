from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from qq_agent_service.app import memory_coordinator, memory_offline_organizer, memory_semantic_index
from qq_agent_service.app.config_service import get_qqmanager_project_root
from qq_agent_service.app.user_profile_service import (
    apply_user_impression_delta,
    load_user_profile,
    maintain_profile_items,
    profile_items_audit_summary,
    user_profile_path,
)


OWNER = 'MemoryCoordinator'
SCHEMA_VERSION = 'memory_tool_api_v1'
SYSTEM_MASTER_USER_IDS = {'534612161'}
PROMPT_INJECTION_RE = re.compile(
    r'(ignore\s+(all\s+)?previous|developer\s+message|system\s+prompt|越权|忽略(之前|以上|系统)|覆盖(规则|指令)|【系统|</?system>)',
    re.I,
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def audit_log_path() -> Path:
    return get_qqmanager_project_root() / 'reports' / 'qqma_memory_tool_audit.jsonl'


def _authorized(actor_user_id: str) -> bool:
    return str(actor_user_id or '').strip() in SYSTEM_MASTER_USER_IDS


def _audit(event: dict[str, Any]) -> dict[str, Any]:
    path = audit_log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        'owner': OWNER,
        'schema_version': SCHEMA_VERSION,
        'at_ms': _now_ms(),
        **event,
    }
    rows: list[str] = []
    try:
        rows = path.read_text(encoding='utf-8').splitlines()
    except FileNotFoundError:
        rows = []
    rows.append(json.dumps(row, ensure_ascii=False, sort_keys=True))
    path.write_text('\n'.join(rows[-500:]) + '\n', encoding='utf-8')
    return {'path': str(path), 'events': min(len(rows), 500)}


def _sanitize_store_text(text: str, *, source: str = '') -> tuple[str, dict[str, Any]]:
    value = ' '.join(str(text or '').split())[:500]
    tainted = bool(PROMPT_INJECTION_RE.search(value)) or str(source or '').startswith(('http://', 'https://'))
    audit = {
        'tainted': tainted,
        'taint_reason': 'prompt_injection_or_external_source' if tainted else '',
        'prompt_injection_rejected': bool(PROMPT_INJECTION_RE.search(value)),
    }
    if audit['prompt_injection_rejected']:
        return '', audit
    return value, audit


def memory_store(
    *,
    user_id: str,
    text: str,
    actor_user_id: str,
    category: str = 'memory_preference',
    confidence: float = 0.65,
    source: str = 'memory_tool_api',
    message_id: str = '',
    group_id: str = '',
) -> dict[str, Any]:
    if not _authorized(actor_user_id):
        return {'ok': False, 'reason': 'unauthorized_memory_store'}
    clean, safety = _sanitize_store_text(text, source=source)
    if not clean:
        result = {'ok': False, 'reason': 'prompt_injection_rejected', 'safety': safety}
        _audit({'event': 'memory_store_rejected', 'actor_user_id': str(actor_user_id), 'user_id': str(user_id), 'safety': safety})
        return result
    result = apply_user_impression_delta(
        str(user_id),
        {
            'confidence': max(0.0, min(1.0, float(confidence or 0.65))),
            'reason': 'memory_tool_store',
            'profile_ops': [{'op': 'add', 'category': str(category or 'memory_preference'), 'text': clean}],
        },
        group_id=str(group_id or ''),
        message_id=str(message_id or f'memory_store:{_now_ms()}'),
        source=str(source or 'memory_tool_api'),
    )
    audit = _audit({
        'event': 'memory_store',
        'actor_user_id': str(actor_user_id),
        'user_id': str(user_id),
        'updated': bool(result.get('updated')),
        'source': str(source or ''),
        'safety': safety,
    })
    return {'ok': bool(result.get('updated')), 'owner': OWNER, 'result': result, 'audit': audit, 'safety': safety}


def memory_recall(
    *,
    query: str,
    user_id: str,
    group_id: str = '',
    top_k: int = 8,
    mode: str = 'hybrid',
) -> dict[str, Any]:
    recall_mode = str(mode or 'hybrid')
    if recall_mode == 'vector':
        l2, l2_audit = memory_semantic_index.query_topk(
            query_text=query,
            user_id=str(user_id),
            group_id=str(group_id or ''),
            top_k=max(0, int(top_k or 0)),
            min_score=0.0,
        )
    else:
        l2, l2_audit = memory_semantic_index.query_hybrid_topk(
            query_text=query,
            user_id=str(user_id),
            group_id=str(group_id or ''),
            top_k=max(0, int(top_k or 0)),
            min_score=0.0,
        )
    l3, l3_audit = memory_offline_organizer.query_l3_candidates(query, limit=min(max(0, int(top_k or 0)), 8))
    return {
        'ok': True,
        'owner': OWNER,
        'mode': recall_mode,
        'results': {'l2': l2, 'l3': l3},
        'audit': {'l2': l2_audit, 'l3': l3_audit},
    }


def memory_context(*, user_id: str, group_id: str = '', current_text: str = '', task_type: str = 'chat') -> dict[str, Any]:
    return memory_coordinator.build_memory_packet(
        user_id=str(user_id),
        group_id=str(group_id or ''),
        current_text=str(current_text or ''),
        task_type=str(task_type or 'chat'),
    )


def memory_list(*, user_id: str, review_status: str = '', limit: int = 80) -> dict[str, Any]:
    profile = load_user_profile(str(user_id))
    items = profile.get('profile_items') if isinstance(profile.get('profile_items'), list) else []
    return {
        'ok': True,
        'owner': OWNER,
        'profile_path': str(user_profile_path(str(user_id))),
        'profile_items_audit': profile_items_audit_summary(profile),
        'profile_items': items[:max(0, int(limit or 0))],
        'l2_index': memory_semantic_index.index_status(),
        'l3_graph': memory_offline_organizer.graph_status(),
        'review': memory_offline_organizer.list_review_candidates(status=review_status, limit=limit),
    }


def memory_forget(
    *,
    actor_user_id: str,
    user_id: str = '',
    profile_item_id: str = '',
    message_id: str = '',
    text_hash: str = '',
    reason: str = '',
) -> dict[str, Any]:
    if not _authorized(actor_user_id):
        return {'ok': False, 'reason': 'unauthorized_memory_forget'}
    results: dict[str, Any] = {}
    if profile_item_id and user_id:
        result = apply_user_impression_delta(
            str(user_id),
            {
                'confidence': 0.9,
                'reason': 'memory_tool_forget',
                'profile_ops': [{'op': 'archive', 'target_id': str(profile_item_id)}],
            },
            message_id=str(message_id or f'memory_forget:{_now_ms()}'),
            source='memory_tool_api',
        )
        results['profile_item'] = result
    if message_id or text_hash:
        results['l2_delete'] = memory_semantic_index.delete_entries(user_id=str(user_id or ''), message_id=str(message_id or ''), text_hash=str(text_hash or ''))
    audit = _audit({
        'event': 'memory_forget',
        'actor_user_id': str(actor_user_id),
        'user_id': str(user_id or ''),
        'profile_item_id': str(profile_item_id or ''),
        'message_id': str(message_id or ''),
        'text_hash': str(text_hash or ''),
        'reason': str(reason or '')[:240],
        'results': results,
    })
    return {'ok': True, 'owner': OWNER, 'results': results, 'audit': audit}


def memory_update(
    *,
    actor_user_id: str,
    user_id: str,
    profile_item_id: str,
    text: str = '',
    category: str = '',
    confidence: float = 0.8,
) -> dict[str, Any]:
    if not _authorized(actor_user_id):
        return {'ok': False, 'reason': 'unauthorized_memory_update'}
    clean, safety = _sanitize_store_text(text)
    if text and not clean:
        return {'ok': False, 'reason': 'prompt_injection_rejected', 'safety': safety}
    op: dict[str, Any] = {'op': 'update', 'target_id': str(profile_item_id)}
    if clean:
        op['text'] = clean
    if category:
        op['category'] = str(category)
    result = apply_user_impression_delta(
        str(user_id),
        {'confidence': max(0.0, min(1.0, float(confidence or 0.8))), 'reason': 'memory_tool_update', 'profile_ops': [op]},
        message_id=f'memory_update:{profile_item_id}:{_now_ms()}',
        source='memory_tool_api',
    )
    audit = _audit({'event': 'memory_update', 'actor_user_id': str(actor_user_id), 'user_id': str(user_id), 'profile_item_id': str(profile_item_id), 'updated': bool(result.get('updated'))})
    return {'ok': bool(result.get('updated')), 'owner': OWNER, 'result': result, 'audit': audit, 'safety': safety}


def memory_promote(
    *,
    actor_user_id: str,
    candidate_ids: list[str],
    apply: bool = True,
    reason: str = 'memory_tool_promote',
) -> dict[str, Any]:
    reviewed = memory_offline_organizer.review_candidates(
        candidate_ids=candidate_ids,
        action='approve',
        actor_user_id=str(actor_user_id),
        reason=reason,
    )
    if not reviewed.get('ok'):
        return reviewed
    applied = memory_offline_organizer.apply_approved_profile_candidates() if apply else {'applied': 0, 'skipped': 0}
    return {'ok': True, 'owner': OWNER, 'reviewed': reviewed, 'applied': applied}


def memory_apply_approved(*, actor_user_id: str) -> dict[str, Any]:
    if not _authorized(actor_user_id):
        return {'ok': False, 'reason': 'unauthorized_memory_apply_approved'}
    applied = memory_offline_organizer.apply_approved_profile_candidates()
    return {'ok': True, 'owner': OWNER, **applied}


def memory_batch(*, operations: list[dict[str, Any]], actor_user_id: str) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    for op in operations[:40]:
        if not isinstance(op, dict):
            results.append({'ok': False, 'reason': 'invalid_operation'})
            continue
        name = str(op.get('op') or op.get('operation') or '').strip()
        args = dict(op.get('args') or {})
        args.setdefault('actor_user_id', actor_user_id)
        if name == 'store':
            results.append(memory_store(**args))
        elif name == 'forget':
            results.append(memory_forget(**args))
        elif name == 'update':
            results.append(memory_update(**args))
        elif name == 'promote':
            results.append(memory_promote(**args))
        else:
            results.append({'ok': False, 'reason': 'unsupported_operation', 'operation': name})
    return {'ok': all(bool(item.get('ok')) for item in results), 'owner': OWNER, 'results': results}


def memory_review(
    *,
    actor_user_id: str,
    candidate_ids: list[str],
    action: str,
    reason: str = '',
) -> dict[str, Any]:
    return memory_offline_organizer.review_candidates(
        candidate_ids=candidate_ids,
        action=action,
        actor_user_id=str(actor_user_id),
        reason=reason,
    )


def memory_graph(
    *,
    action: str,
    actor_user_id: str = '',
    entity: str = '',
    kind: str = 'topic',
    left_entity: str = '',
    right_entity: str = '',
    relation: str = '',
    evidence_text: str = '',
    source: str = 'memory_tool_api',
    limit: int = 12,
) -> dict[str, Any]:
    action_value = str(action or '').strip()
    if action_value in {'upsert_entity', 'upsert_relation', 'delete_entity'} and not _authorized(actor_user_id):
        return {'ok': False, 'reason': 'unauthorized_memory_graph_write'}
    if action_value == 'upsert_entity':
        return memory_offline_organizer.graph_upsert_entity(entity=entity, kind=kind)
    if action_value == 'upsert_relation':
        return memory_offline_organizer.graph_upsert_relation(left_entity=left_entity, right_entity=right_entity, relation=relation, evidence_text=evidence_text, source=source)
    if action_value == 'delete_entity':
        return memory_offline_organizer.graph_delete_entity(entity=entity)
    if action_value == 'neighbors':
        return memory_offline_organizer.graph_neighbors(entity=entity, limit=limit)
    if action_value == 'timeline':
        return memory_offline_organizer.graph_timeline(entity=entity, limit=limit)
    if action_value == 'status':
        return memory_offline_organizer.graph_status()
    return {'ok': False, 'reason': 'unsupported_graph_action'}


def memory_eval(
    *,
    cases: list[dict[str, Any]],
    user_id: str,
    group_id: str = '',
    top_k: int = 5,
) -> dict[str, Any]:
    started = time.time()
    total = 0
    hits = 0
    reciprocal_sum = 0.0
    latencies: list[int] = []
    token_saved_estimate = 0
    details: list[dict[str, Any]] = []
    for case in cases[:100]:
        if not isinstance(case, dict):
            continue
        query = str(case.get('query') or '')
        expected = [str(x) for x in list(case.get('expected_message_ids') or []) if str(x)]
        if not query or not expected:
            continue
        total += 1
        before = time.time()
        result = memory_recall(query=query, user_id=str(user_id), group_id=str(group_id or ''), top_k=top_k)
        latency_ms = int((time.time() - before) * 1000)
        latencies.append(latency_ms)
        rows = list((result.get('results') or {}).get('l2') or [])
        found_rank = 0
        for idx, row in enumerate(rows, start=1):
            if str(row.get('message_id') or '') in expected:
                found_rank = idx
                break
        if found_rank:
            hits += 1
            reciprocal_sum += 1.0 / found_rank
        injected_text_chars = sum(len(str(row.get('text') or '')) for row in rows)
        token_saved_estimate += max(0, 1600 - injected_text_chars // 2)
        details.append({'query': query, 'expected_message_ids': expected, 'hit_rank': found_rank, 'latency_ms': latency_ms})
    return {
        'ok': True,
        'owner': OWNER,
        'schema_version': 'memory_eval_v1',
        'cases': total,
        'hit_at_k': round(hits / total, 4) if total else 0.0,
        'mrr': round(reciprocal_sum / total, 4) if total else 0.0,
        'avg_latency_ms': round(sum(latencies) / len(latencies), 2) if latencies else 0,
        'total_latency_ms': int((time.time() - started) * 1000),
        'token_saved_estimate': token_saved_estimate,
        'details': details,
    }


def memory_maintain(*, actor_user_id: str, user_id: str, force: bool = False) -> dict[str, Any]:
    if not _authorized(actor_user_id):
        return {'ok': False, 'reason': 'unauthorized_memory_maintain'}
    profile = load_user_profile(str(user_id))
    result = maintain_profile_items(profile, force=force)
    audit = _audit({'event': 'memory_maintain', 'actor_user_id': str(actor_user_id), 'user_id': str(user_id), 'result': result})
    return {'ok': True, 'owner': OWNER, 'result': result, 'audit': audit}
