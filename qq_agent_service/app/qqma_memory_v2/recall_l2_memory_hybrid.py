from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app.qqma_memory_v2.build_l2_memory import connect_l2, l2_db_path
from qq_agent_service.app.qqma_memory_v2.recall_l2_memory import (
    DEFAULT_MIN_SCORE,
    DEFAULT_PROMPT_BUDGET_CHARS,
    DEFAULT_TOP_K,
    debug_recall_l2_memory,
)

HYBRID_INDEX_VERSION = 'qqma_l2_hybrid_index_v4'
HYBRID_BACKEND = 'ollama_nomic_embed_text_plus_sqlite_fts5_bm25'
NOMIC_MODEL = os.environ.get('QQMA_L2_HYBRID_NOMIC_MODEL', 'nomic-embed-text')
OLLAMA_URL = os.environ.get('QQMA_L2_HYBRID_OLLAMA_URL', 'http://127.0.0.1:11434')
NOMIC_DOCUMENT_PREFIX = 'search_document: '
NOMIC_QUERY_PREFIX = 'search_query: '
DEFAULT_INDEX_CANDIDATE_LIMIT = 48
QUERY_EMBEDDING_CACHE_LIMIT = 256
DUAL_DEBUG_OBSERVATION_LIMIT = 5000
DUAL_DEBUG_REQUEST_LIMIT = 2000
DUAL_DEBUG_CONSUMER_BATCH_SIZE = 1
DUAL_DEBUG_MIN_SCORE = float(os.environ.get('QQMA_L2_SHADOW_MIN_SCORE', '0.48'))
WEAK_ANCHOR_TERMS = {
    'alyx',
    '一个',
    '不是',
    '还是',
    '这样',
    '这个',
    '那个',
    '已经',
    '正常',
    '没有',
    '有点',
    '都是',
    '其实',
    '感觉',
    '什么',
    '怎么',
    '为什么',
    '谁',
    '哪里',
    '是否',
    '有没有',
    '多少',
    '主人',
    '宝宝',
    '喜欢',
    '偏好',
    '进行',
    '私聊',
    '后续',
    '要求',
    '当前',
    '用户',
    '关系',
}
LOW_SIGNAL_COMMAND_RE = re.compile(
    r'^(?:'
    r'全体出动|挑战道馆|购买秘药\d*|使用秘药|看鹿|鹿榜|确认|返回|'
    r'取消订单(?:\S+)?|帕佬币提现\d+|解绑账号@?\d{5,12}|'
    r'(?:查战绩|战绩查询|对比战绩)(?:@?\d{5,12}(?:和|,|，)?)+|'
    r'(?:牛牛)?(?:对决|决斗|捕捉|打工|贴贴|牛牛贴贴)@?\d{5,12}|'
    r'(?:🦌)?@?\d{5,12}'
    r')$'
)
QUESTION_MARKERS = ('什么', '怎么', '为什么', '谁', '哪', '吗', '是不是', '是否', '有没有', '多少', '几', '?', '？')
MEMORY_MARKERS = ('记得', '上次', '之前', '我说过', '你说过', '翻翻', '查查', '刚才', '刚刚', '上条', '还记得')
FOLLOWUP_MARKERS = ('刚才', '刚刚', '上条', '你说', '刚说', '之前', '那个', '这个', '还')
PROFILE_STATEMENT_MARKERS = (
    '上班', '工作', '职业', '岗位', '硕士', '论文', '毕业', '学校', '博世', 'kit', 'bosch',
)
DOMAIN_ENTITY_MARKERS = (
    '军火库', '鹿榜', '规则', '订单', '下架', '集装箱', '商品',
    '印象', '关系', '好感', '傲娇', '别扭', '生气',
    '军团', '群聊', '历史', '记忆', '做什么', '身份', '工作',
    '知识', '问答', '绑定', '禁言', '礼包', '账号',
)
GENERIC_SHORT_QUERIES = {'军火库', '确认', '返回', '菜单', '帮助', 'alyx', '@alyx'}
GENERIC_ENTITY_TERMS = {
    '这个',
    '那个',
    '一下',
    '看看',
    '来看',
    '表情包',
    '图片',
    '消息',
    '回复',
    '确认',
    '军火库',
    'alyx',
    '主人',
}

_QUERY_EMBEDDING_CACHE: dict[tuple[str, str], list[float]] = {}


def l2_hybrid_index_path(db_path: Path | None = None) -> Path:
    path = db_path or l2_db_path()
    return path.with_name(f'{path.stem}_hybrid_nomic_fts.sqlite3')


def rebuild_l2_hybrid_index(*, db_path: Path | None = None, index_path: Path | None = None) -> dict[str, Any]:
    source_path = db_path or l2_db_path()
    target_path = index_path or l2_hybrid_index_path(source_path)
    if not source_path.exists():
        return {'ok': False, 'reason': 'db_missing', 'db_path': str(source_path), 'index_path': str(target_path)}
    source_con = connect_l2(source_path)
    try:
        rows = source_con.execute(
            '''
            SELECT id, content, subject_user_id, group_id, scope, confidence,
                   source_type, source_ids_json, created_at, last_seen_at,
                   quality_flags_json, metadata_json
            FROM l2_items
            WHERE status = 'active'
            ORDER BY id ASC
            '''
        ).fetchall()
        active_signature = _active_signature(source_con)
    finally:
        source_con.close()

    target_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(target_path))
    con.row_factory = sqlite3.Row
    started = time.time()
    indexed = 0
    reused_embeddings = 0
    skipped_bad_embedding = 0
    vector_dimensions = 0
    try:
        _ensure_hybrid_schema(con)
        reusable_vectors: dict[str, tuple[str, list[float]]] = {}
        existing_meta = {
            str(row['key']): json.loads(str(row['value']))
            for row in con.execute('SELECT key, value FROM meta').fetchall()
        }
        if (
            existing_meta.get('version') == HYBRID_INDEX_VERSION
            and existing_meta.get('backend') == HYBRID_BACKEND
            and existing_meta.get('embedding_backend') == f'ollama:{NOMIC_MODEL}'
        ):
            for existing in con.execute('SELECT id, content, vector_json FROM l2_hybrid_items').fetchall():
                vector = _json_float_list(existing['vector_json'])
                if vector:
                    reusable_vectors[str(existing['id'] or '')] = (str(existing['content'] or ''), vector)
        con.execute('DELETE FROM l2_hybrid_items')
        con.execute('DELETE FROM l2_hybrid_fts')
        con.execute('DELETE FROM meta')
        for row in rows:
            item_id = str(row['id'] or '')
            content = str(row['content'] or '')
            reusable = reusable_vectors.get(item_id)
            if reusable is not None and reusable[0] == content:
                vector = reusable[1]
                reused_embeddings += 1
            else:
                vector = embed_retrieval_text(content, task_type='document')
            if not vector:
                skipped_bad_embedding += 1
                continue
            if vector_dimensions == 0:
                vector_dimensions = len(vector)
            if len(vector) != vector_dimensions:
                skipped_bad_embedding += 1
                continue
            con.execute(
                '''
                INSERT INTO l2_hybrid_items (
                    id, content, subject_user_id, group_id, scope, confidence,
                    source_type, source_ids_json, created_at, last_seen_at,
                    quality_flags_json, metadata_json, vector_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    item_id,
                    content,
                    str(row['subject_user_id'] or ''),
                    str(row['group_id'] or ''),
                    str(row['scope'] or ''),
                    float(row['confidence'] or 0.0),
                    str(row['source_type'] or ''),
                    str(row['source_ids_json'] or '[]'),
                    str(row['created_at'] or ''),
                    str(row['last_seen_at'] or ''),
                    str(row['quality_flags_json'] or '[]'),
                    str(row['metadata_json'] or '{}'),
                    json.dumps(vector, ensure_ascii=False, separators=(',', ':')),
                ),
            )
            con.execute(
                'INSERT INTO l2_hybrid_fts(rowid, content) VALUES ((SELECT rowid FROM l2_hybrid_items WHERE id = ?), ?)',
                (str(row['id'] or ''), _fts_text(row)),
            )
            indexed += 1
        meta = {
            'version': HYBRID_INDEX_VERSION,
            'backend': HYBRID_BACKEND,
            'embedding_backend': f'ollama:{NOMIC_MODEL}',
            'vector_dimensions': vector_dimensions,
            'source_db_path': str(source_path),
            'source_db_mtime_ns': source_path.stat().st_mtime_ns,
            'active_signature': active_signature,
            'active_rows': len(rows),
            'indexed_rows': indexed,
            'reused_embeddings': reused_embeddings,
            'skipped_bad_embedding': skipped_bad_embedding,
            'updated_at': datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
        }
        for key, value in meta.items():
            con.execute('INSERT INTO meta(key, value) VALUES (?, ?)', (str(key), json.dumps(value, ensure_ascii=False)))
        con.commit()
        return {'ok': True, **meta, 'index_path': str(target_path), 'elapsed_ms': int((time.time() - started) * 1000)}
    except Exception as exc:
        con.rollback()
        return {
            'ok': False,
            'reason': 'rebuild_failed',
            'error_type': exc.__class__.__name__,
            'error': str(exc)[:500],
            'db_path': str(source_path),
            'index_path': str(target_path),
        }
    finally:
        con.close()


def l2_hybrid_index_status(*, db_path: Path | None = None, index_path: Path | None = None) -> dict[str, Any]:
    source_path = db_path or l2_db_path()
    target_path = index_path or l2_hybrid_index_path(source_path)
    if not target_path.exists():
        return {'ok': False, 'status': 'missing', 'backend': HYBRID_BACKEND, 'index_path': str(target_path)}
    try:
        con = sqlite3.connect(str(target_path))
        con.row_factory = sqlite3.Row
        meta = {str(row['key']): json.loads(str(row['value'])) for row in con.execute('SELECT key, value FROM meta').fetchall()}
        indexed_rows = int(con.execute('SELECT COUNT(*) FROM l2_hybrid_items').fetchone()[0])
        con.close()
    except Exception as exc:
        return {
            'ok': False,
            'status': 'unreadable',
            'backend': HYBRID_BACKEND,
            'index_path': str(target_path),
            'error_type': exc.__class__.__name__,
            'error': str(exc)[:200],
        }
    active_rows = 0
    active_signature = ''
    source_mtime_ns = source_path.stat().st_mtime_ns if source_path.exists() else 0
    if source_path.exists():
        source_con = connect_l2(source_path)
        try:
            active_rows = int(source_con.execute("SELECT COUNT(*) FROM l2_items WHERE status = 'active'").fetchone()[0])
            active_signature = _active_signature(source_con)
        finally:
            source_con.close()
    fresh = (
        meta.get('version') == HYBRID_INDEX_VERSION
        and meta.get('backend') == HYBRID_BACKEND
        and meta.get('embedding_backend') == f'ollama:{NOMIC_MODEL}'
        and int(meta.get('active_rows') or -1) == active_rows
        and str(meta.get('active_signature') or '') == active_signature
        and int(meta.get('indexed_rows') or -1) == indexed_rows
    )
    return {
        'ok': True,
        'status': 'fresh' if fresh else 'stale',
        'fresh': fresh,
        'backend': HYBRID_BACKEND,
        'index_path': str(target_path),
        'db_path': str(source_path),
        **meta,
        'current_active_rows': active_rows,
        'current_active_signature': active_signature,
        'current_source_db_mtime_ns': source_mtime_ns,
    }


def recall_l2_memory_hybrid(
    *,
    user_id: str | None,
    group_id: str | None,
    query: str,
    top_k: int = DEFAULT_TOP_K,
    min_score: float = DEFAULT_MIN_SCORE,
    prompt_budget_chars: int = DEFAULT_PROMPT_BUDGET_CHARS,
    db_path: Path | None = None,
    index_path: Path | None = None,
    query_plan: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    return debug_recall_l2_memory_hybrid(
        user_id=user_id,
        group_id=group_id,
        query=query,
        top_k=top_k,
        min_score=min_score,
        prompt_budget_chars=prompt_budget_chars,
        db_path=db_path,
        index_path=index_path,
        query_plan=query_plan,
    ).get('items', [])


def debug_recall_l2_memory_hybrid(
    *,
    user_id: str | None,
    group_id: str | None,
    query: str,
    top_k: int = DEFAULT_TOP_K,
    min_score: float = DEFAULT_MIN_SCORE,
    prompt_budget_chars: int = DEFAULT_PROMPT_BUDGET_CHARS,
    db_path: Path | None = None,
    index_path: Path | None = None,
    query_plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    started = time.time()
    source_path = db_path or l2_db_path()
    target_path = index_path or l2_hybrid_index_path(source_path)
    context = _recall_context(user_id=user_id, group_id=group_id, query=query, query_plan=query_plan)
    status = l2_hybrid_index_status(db_path=source_path, index_path=target_path)
    if not context['query']:
        return _debug_empty(context=context, status=status, reason='empty_query', started=started, top_k=top_k, min_score=min_score, prompt_budget_chars=prompt_budget_chars)
    recall_gate = build_l2_recall_gate(context)
    if not recall_gate.get('allowed'):
        return _debug_empty(
            context=context,
            status=status,
            reason=str(recall_gate.get('reason') or 'l2_recall_gate_denied'),
            started=started,
            top_k=top_k,
            min_score=min_score,
            prompt_budget_chars=prompt_budget_chars,
            recall_gate=recall_gate,
        )
    if not status.get('fresh'):
        return _debug_empty(context=context, status=status, reason='index_not_fresh', started=started, top_k=top_k, min_score=min_score, prompt_budget_chars=prompt_budget_chars, recall_gate=recall_gate)
    retrieval_query = _candidate_retrieval_query(context)
    query_vec = _embed_query_text(retrieval_query)
    con = sqlite3.connect(str(target_path))
    con.row_factory = sqlite3.Row
    try:
        rows = _hybrid_candidate_rows(con, context=context, query=retrieval_query, query_vec=query_vec)
    finally:
        con.close()
    scored: list[dict[str, Any]] = []
    drop_reasons: dict[str, int] = {}
    for row in rows:
        item = _row_to_item(row)
        score_parts = _score_hybrid_item(item, query=context['query'], query_vec=query_vec, text_rank=float(row['_text_rank'] or 0.0), context=context)
        score = float(score_parts['score'])
        if score < float(min_score):
            drop_reasons['below_min_score'] = drop_reasons.get('below_min_score', 0) + 1
            continue
        anchor_drop_reason = _hybrid_anchor_drop_reason(
            str(context.get('query') or context['raw_query'] or ''),
            str(item.get('content') or ''),
            item=item,
            score_parts=score_parts,
            context=context,
            recall_gate=recall_gate,
        )
        if anchor_drop_reason:
            drop_reasons[anchor_drop_reason] = drop_reasons.get(anchor_drop_reason, 0) + 1
            continue
        item.update(score_parts)
        item['source'] = 'recall_l2_memory_hybrid'
        item['embedding_backend'] = f'ollama:{NOMIC_MODEL}'
        item['candidate_source'] = 'nomic_vector_plus_fts5_bm25'
        scored.append(item)
    scored.sort(key=lambda item: (float(item.get('score') or 0.0), float(item.get('confidence') or 0.0), str(item.get('last_seen_at') or '')), reverse=True)
    items = _trim_budget(_dedupe(scored), top_k=max(1, int(top_k or DEFAULT_TOP_K)), prompt_budget_chars=max(200, int(prompt_budget_chars or DEFAULT_PROMPT_BUDGET_CHARS)))
    if not rows:
        drop_reasons['no_scoped_candidates'] = 1
    return {
        'ok': True,
        'layer': 'L2',
        'backend': 'qqma_hybrid_v2',
        'query': context['query'],
        'user_id': context['uid'],
        'group_id': context['gid'],
        'index_status': status,
        'l2_recall_gate': recall_gate,
        'candidate_count': len(rows),
        'dropped_reasons': drop_reasons,
        'returned_count': len(items),
        'top_k': max(1, int(top_k or DEFAULT_TOP_K)),
        'min_score': float(min_score),
        'prompt_budget_chars': int(prompt_budget_chars),
        'elapsed_ms': int((time.time() - started) * 1000),
        'items': items,
    }


def debug_compare_l2_recall(
    *,
    user_id: str | None,
    group_id: str | None,
    query: str,
    top_k: int = DEFAULT_TOP_K,
    min_score: float = DEFAULT_MIN_SCORE,
    prompt_budget_chars: int = DEFAULT_PROMPT_BUDGET_CHARS,
    db_path: Path | None = None,
    index_path: Path | None = None,
    query_plan: dict[str, Any] | None = None,
    persist_observation: bool = False,
) -> dict[str, Any]:
    old_debug = debug_recall_l2_memory(
        user_id=user_id,
        group_id=group_id,
        query=query,
        top_k=top_k,
        min_score=min_score,
        prompt_budget_chars=prompt_budget_chars,
        db_path=db_path,
        query_plan=query_plan,
    )
    new_debug = debug_recall_l2_memory_hybrid(
        user_id=user_id,
        group_id=group_id,
        query=query,
        top_k=top_k,
        min_score=min_score,
        prompt_budget_chars=prompt_budget_chars,
        db_path=db_path,
        index_path=index_path,
        query_plan=query_plan,
    )
    old_ids = [str(item.get('id') or '') for item in old_debug.get('items', [])]
    new_ids = [str(item.get('id') or '') for item in new_debug.get('items', [])]
    result = {
        'ok': bool(old_debug.get('ok')) and bool(new_debug.get('ok')),
        'mode': 'dual_debug',
        'query': query,
        'old_backend': 'local_faiss',
        'new_backend': 'qqma_hybrid_v2',
        'old_returned_count': len(old_ids),
        'new_returned_count': len(new_ids),
        'overlap_ids': [item_id for item_id in new_ids if item_id in set(old_ids)],
        'new_only_ids': [item_id for item_id in new_ids if item_id not in set(old_ids)],
        'old_only_ids': [item_id for item_id in old_ids if item_id not in set(new_ids)],
        'old_debug': old_debug,
        'new_debug': new_debug,
    }
    if persist_observation:
        result['observation'] = _persist_dual_debug_observation(
            result,
            user_id=user_id,
            group_id=group_id,
            top_k=top_k,
            min_score=min_score,
            db_path=db_path,
            index_path=index_path,
        )
    return result


def enqueue_dual_debug_request(
    *,
    user_id: str | None,
    group_id: str | None,
    query: str,
    query_plan: dict[str, Any] | None = None,
    db_path: Path | None = None,
    index_path: Path | None = None,
) -> dict[str, Any]:
    """Persist a bounded shadow-evaluation request without running recall inline."""
    source_path = db_path or l2_db_path()
    target_path = index_path or l2_hybrid_index_path(source_path)
    if not target_path.exists():
        return {'queued': False, 'reason': 'index_missing'}
    payload = {
        'user_id': str(user_id or ''),
        'group_id': str(group_id or ''),
        'query': ' '.join(str(query or '').split())[:1000],
        'query_plan': query_plan if isinstance(query_plan, dict) else {},
    }
    if not payload['query']:
        return {'queued': False, 'reason': 'empty_query'}
    request_key = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
    con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(str(target_path), timeout=0.25)
        con.execute('PRAGMA busy_timeout = 250')
        _ensure_hybrid_schema(con)
        now = datetime.now(timezone.utc).astimezone().isoformat(timespec='milliseconds')
        cursor = con.execute(
            '''
            INSERT OR IGNORE INTO l2_dual_debug_requests (
                request_key, requested_at, query_text, user_id, group_id, query_plan_json, status
            ) VALUES (?, ?, ?, ?, ?, ?, 'pending')
            ''',
            (
                request_key,
                now,
                payload['query'],
                payload['user_id'],
                payload['group_id'],
                json.dumps(payload['query_plan'], ensure_ascii=False, separators=(',', ':')),
            ),
        )
        con.execute(
            '''
            DELETE FROM l2_dual_debug_requests
            WHERE id NOT IN (
                SELECT id FROM l2_dual_debug_requests
                ORDER BY id DESC
                LIMIT ?
            )
            ''',
            (DUAL_DEBUG_REQUEST_LIMIT,),
        )
        con.commit()
        return {
            'queued': True,
            'created': bool(cursor.rowcount),
            'request_key': request_key[:16],
            'mode': 'shadow_only',
        }
    except sqlite3.Error as exc:
        if con is not None:
            con.rollback()
        return {'queued': False, 'reason': 'sqlite_write_failed', 'error': str(exc)[:200]}
    finally:
        if con is not None:
            con.close()


def process_dual_debug_requests(
    *,
    max_requests: int = DUAL_DEBUG_CONSUMER_BATCH_SIZE,
    db_path: Path | None = None,
    index_path: Path | None = None,
) -> dict[str, Any]:
    """Consume bounded shadow work without ever injecting L2 into a prompt.

    The legacy local encoder is no longer eligible for runtime comparison: it
    exceeded the request budget in production. Each observation records that
    baseline as unavailable while preserving the hybrid result for offline
    precision/recall review.
    """
    source_path = db_path or l2_db_path()
    target_path = index_path or l2_hybrid_index_path(source_path)
    if not target_path.exists():
        return {'ok': False, 'reason': 'index_missing', 'processed': 0, 'failed': 0}
    limit = max(1, min(int(max_requests or DUAL_DEBUG_CONSUMER_BATCH_SIZE), DUAL_DEBUG_CONSUMER_BATCH_SIZE))
    con = sqlite3.connect(str(target_path), timeout=0.25)
    con.row_factory = sqlite3.Row
    try:
        con.execute('PRAGMA busy_timeout = 250')
        _ensure_hybrid_schema(con)
        requests = [dict(row) for row in con.execute(
            '''
            SELECT id, query_text, user_id, group_id, query_plan_json, attempts
            FROM l2_dual_debug_requests
            WHERE status = 'pending'
            ORDER BY id ASC
            LIMIT ?
            ''',
            (limit,),
        ).fetchall()]
    finally:
        con.close()
    processed = 0
    failed = 0
    observation_ids: list[int] = []
    for request in requests:
        request_id = int(request['id'])
        try:
            raw_plan = json.loads(str(request.get('query_plan_json') or '{}'))
            query_plan = raw_plan if isinstance(raw_plan, dict) else {}
            new_debug = debug_recall_l2_memory_hybrid(
                user_id=str(request.get('user_id') or ''),
                group_id=str(request.get('group_id') or ''),
                query=str(request.get('query_text') or ''),
                top_k=DEFAULT_TOP_K,
                min_score=DUAL_DEBUG_MIN_SCORE,
                prompt_budget_chars=DEFAULT_PROMPT_BUDGET_CHARS,
                db_path=source_path,
                index_path=target_path,
                query_plan=query_plan,
            )
            compare = {
                'ok': bool(new_debug.get('ok')),
                'query': str(request.get('query_text') or ''),
                'old_returned_count': 0,
                'new_returned_count': int(new_debug.get('returned_count') or 0),
                'overlap_ids': [],
                'old_only_ids': [],
                'new_only_ids': [str(item.get('id') or '') for item in new_debug.get('items', []) if isinstance(item, dict)],
                'old_debug': {
                    'backend': 'legacy_local_unavailable',
                    'elapsed_ms': 0,
                    'reason': 'legacy_local_embedding_exceeds_shadow_budget',
                    'items': [],
                },
                'new_debug': new_debug,
            }
            observation = _persist_dual_debug_observation(
                compare,
                user_id=str(request.get('user_id') or ''),
                group_id=str(request.get('group_id') or ''),
                top_k=DEFAULT_TOP_K,
                min_score=DUAL_DEBUG_MIN_SCORE,
                db_path=source_path,
                index_path=target_path,
            )
            if not observation.get('persisted'):
                raise RuntimeError(str(observation.get('reason') or 'observation_persist_failed'))
            con = sqlite3.connect(str(target_path), timeout=0.25)
            try:
                con.execute('PRAGMA busy_timeout = 250')
                con.execute(
                    '''
                    UPDATE l2_dual_debug_requests
                    SET status = 'processed', attempts = attempts + 1, last_error = '', processed_at = ?
                    WHERE id = ? AND status = 'pending'
                    ''',
                    (datetime.now(timezone.utc).astimezone().isoformat(timespec='milliseconds'), request_id),
                )
                con.commit()
            finally:
                con.close()
            processed += 1
            observation_ids.append(int(observation.get('observation_id') or 0))
        except Exception as exc:
            con = sqlite3.connect(str(target_path), timeout=0.25)
            try:
                con.execute('PRAGMA busy_timeout = 250')
                con.execute(
                    '''
                    UPDATE l2_dual_debug_requests
                    SET status = 'failed', attempts = attempts + 1, last_error = ?, processed_at = ?
                    WHERE id = ? AND status = 'pending'
                    ''',
                    (f'{exc.__class__.__name__}: {str(exc)[:180]}', datetime.now(timezone.utc).astimezone().isoformat(timespec='milliseconds'), request_id),
                )
                con.commit()
            finally:
                con.close()
            failed += 1
    return {
        'ok': failed == 0,
        'requested': len(requests),
        'processed': processed,
        'failed': failed,
        'observation_ids': [item_id for item_id in observation_ids if item_id],
        'legacy_baseline': 'unavailable_offline_only',
        'min_score': DUAL_DEBUG_MIN_SCORE,
    }


def _persist_dual_debug_observation(
    compare: dict[str, Any],
    *,
    user_id: str | None,
    group_id: str | None,
    top_k: int,
    min_score: float,
    db_path: Path | None,
    index_path: Path | None,
) -> dict[str, Any]:
    source_path = db_path or l2_db_path()
    target_path = index_path or l2_hybrid_index_path(source_path)
    if not target_path.exists():
        return {'persisted': False, 'reason': 'index_missing'}
    old_debug = compare.get('old_debug') if isinstance(compare.get('old_debug'), dict) else {}
    new_debug = compare.get('new_debug') if isinstance(compare.get('new_debug'), dict) else {}
    old_ids = [str(item.get('id') or '') for item in old_debug.get('items', []) if isinstance(item, dict) and item.get('id')]
    new_ids = [str(item.get('id') or '') for item in new_debug.get('items', []) if isinstance(item, dict) and item.get('id')]
    con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(str(target_path), timeout=0.25)
        con.execute('PRAGMA busy_timeout = 250')
        _ensure_hybrid_schema(con)
        cursor = con.execute(
            '''
            INSERT INTO l2_dual_debug_observations (
                observed_at, query_text, user_id, group_id, top_k, min_score,
                old_returned_count, new_returned_count, overlap_ids_json,
                old_only_ids_json, new_only_ids_json, old_top_ids_json,
                new_top_ids_json, old_elapsed_ms, new_elapsed_ms,
                old_reason, new_reason, new_index_status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (
                datetime.now(timezone.utc).astimezone().isoformat(timespec='milliseconds'),
                str(compare.get('query') or '')[:1000],
                str(user_id or ''),
                str(group_id or ''),
                int(top_k),
                float(min_score),
                int(compare.get('old_returned_count') or 0),
                int(compare.get('new_returned_count') or 0),
                json.dumps(compare.get('overlap_ids') or [], ensure_ascii=False, separators=(',', ':')),
                json.dumps(compare.get('old_only_ids') or [], ensure_ascii=False, separators=(',', ':')),
                json.dumps(compare.get('new_only_ids') or [], ensure_ascii=False, separators=(',', ':')),
                json.dumps(old_ids, ensure_ascii=False, separators=(',', ':')),
                json.dumps(new_ids, ensure_ascii=False, separators=(',', ':')),
                int(old_debug.get('elapsed_ms') or 0),
                int(new_debug.get('elapsed_ms') or 0),
                str(old_debug.get('reason') or ''),
                str(new_debug.get('reason') or ''),
                str((new_debug.get('index_status') or {}).get('status') or ''),
            ),
        )
        con.execute(
            '''
            DELETE FROM l2_dual_debug_observations
            WHERE id NOT IN (
                SELECT id FROM l2_dual_debug_observations
                ORDER BY id DESC
                LIMIT ?
            )
            ''',
            (DUAL_DEBUG_OBSERVATION_LIMIT,),
        )
        con.commit()
        return {'persisted': True, 'observation_id': int(cursor.lastrowid), 'limit': DUAL_DEBUG_OBSERVATION_LIMIT}
    except sqlite3.Error as exc:
        if con is not None:
            con.rollback()
        return {'persisted': False, 'reason': 'sqlite_write_failed', 'error': str(exc)[:200]}
    finally:
        if con is not None:
            con.close()


def embed_retrieval_texts(texts: list[str], *, task_type: str) -> list[list[float]]:
    values = [' '.join(str(text or '').split()) for text in texts]
    if not values:
        return []
    if task_type == 'document':
        prefix = NOMIC_DOCUMENT_PREFIX
    elif task_type == 'query':
        prefix = NOMIC_QUERY_PREFIX
    else:
        raise ValueError(f'unsupported Nomic embedding task type: {task_type}')
    prefixed_values = [prefix + value for value in values]
    raw = _ollama_json('/api/embed', {'model': NOMIC_MODEL, 'input': prefixed_values})
    vectors = raw.get('embeddings') or raw.get('embedding') or []
    if vectors and isinstance(vectors[0], (int, float)):
        vectors = [vectors]
    if not isinstance(vectors, list) or len(vectors) != len(values):
        raise RuntimeError(f'Nomic embedding count mismatch: expected {len(values)}, got {len(vectors) if isinstance(vectors, list) else 0}')
    return [[float(x) for x in vector] for vector in vectors]


def embed_retrieval_text(text: str, *, task_type: str) -> list[float]:
    value = ' '.join(str(text or '').split())
    if not value:
        return []
    return embed_retrieval_texts([value], task_type=task_type)[0]


def _ollama_json(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    request = urllib.request.Request(
        f"{OLLAMA_URL.rstrip('/')}{path}",
        data=body,
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    timeout = float(os.environ.get('QQMA_L2_HYBRID_OLLAMA_TIMEOUT', '30'))
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8') or '{}')


def _ensure_hybrid_schema(con: sqlite3.Connection) -> None:
    con.execute(
        '''
        CREATE TABLE IF NOT EXISTS l2_hybrid_items (
            id TEXT PRIMARY KEY,
            content TEXT NOT NULL,
            subject_user_id TEXT NOT NULL,
            group_id TEXT NOT NULL,
            scope TEXT NOT NULL,
            confidence REAL NOT NULL,
            source_type TEXT NOT NULL,
            source_ids_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            quality_flags_json TEXT NOT NULL,
            metadata_json TEXT NOT NULL,
            vector_json TEXT NOT NULL
        )
        '''
    )
    con.execute('CREATE INDEX IF NOT EXISTS idx_l2_hybrid_user ON l2_hybrid_items(subject_user_id)')
    con.execute('CREATE INDEX IF NOT EXISTS idx_l2_hybrid_group ON l2_hybrid_items(group_id)')
    con.execute('CREATE INDEX IF NOT EXISTS idx_l2_hybrid_seen ON l2_hybrid_items(last_seen_at)')
    fts_schema = con.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'l2_hybrid_fts'").fetchone()
    if fts_schema and 'content=' in str(fts_schema[0] or '').lower():
        con.execute('DROP TABLE l2_hybrid_fts')
    con.execute('CREATE VIRTUAL TABLE IF NOT EXISTS l2_hybrid_fts USING fts5(content)')
    con.execute('CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
    con.execute(
        '''
        CREATE TABLE IF NOT EXISTS l2_dual_debug_observations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            observed_at TEXT NOT NULL,
            query_text TEXT NOT NULL,
            user_id TEXT NOT NULL,
            group_id TEXT NOT NULL,
            top_k INTEGER NOT NULL,
            min_score REAL NOT NULL,
            old_returned_count INTEGER NOT NULL,
            new_returned_count INTEGER NOT NULL,
            overlap_ids_json TEXT NOT NULL,
            old_only_ids_json TEXT NOT NULL,
            new_only_ids_json TEXT NOT NULL,
            old_top_ids_json TEXT NOT NULL,
            new_top_ids_json TEXT NOT NULL,
            old_elapsed_ms INTEGER NOT NULL,
            new_elapsed_ms INTEGER NOT NULL,
            old_reason TEXT NOT NULL,
            new_reason TEXT NOT NULL,
            new_index_status TEXT NOT NULL
        )
        '''
    )
    con.execute('CREATE INDEX IF NOT EXISTS idx_l2_dual_debug_observed ON l2_dual_debug_observations(observed_at)')
    con.execute(
        '''
        CREATE TABLE IF NOT EXISTS l2_dual_debug_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_key TEXT NOT NULL UNIQUE,
            requested_at TEXT NOT NULL,
            query_text TEXT NOT NULL,
            user_id TEXT NOT NULL,
            group_id TEXT NOT NULL,
            query_plan_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending', 'processed', 'failed')),
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT '',
            processed_at TEXT NOT NULL DEFAULT ''
        )
        '''
    )
    con.execute('CREATE INDEX IF NOT EXISTS idx_l2_dual_debug_request_status ON l2_dual_debug_requests(status, id)')
    con.commit()


def _hybrid_candidate_rows(con: sqlite3.Connection, *, context: dict[str, Any], query: str, query_vec: list[float]) -> list[dict[str, Any]]:
    scoped_rows = _scoped_rows(con, context=context)
    by_id: dict[str, dict[str, Any]] = {str(row['id']): dict(row) | {'_text_rank': 0.0} for row in scoped_rows}
    # Candidate retrieval consumes the canonical deterministic query plan
    # after removing subject bindings. Bindings select scope; they must not
    # make every memory owned by that subject look relevant.
    fts_query = str(query or context.get('raw_query') or '')
    fts_matches = _fts_matches(con, query=fts_query, context=context)
    missing_ids = [item_id for item_id in fts_matches if item_id not in by_id]
    if missing_ids:
        placeholders = ','.join('?' for _ in missing_ids)
        for row in con.execute(f'SELECT * FROM l2_hybrid_items WHERE id IN ({placeholders})', (*missing_ids,)).fetchall():
            by_id[str(row['id'])] = dict(row) | {'_text_rank': 0.0}
    for item_id, rank in fts_matches.items():
        by_id[item_id]['_text_rank'] = max(float(by_id[item_id].get('_text_rank') or 0.0), rank)
    for item in by_id.values():
        item['_vector_score'] = _cosine(query_vec, _json_float_list(item.get('vector_json')))
        item['_candidate_rank'] = (
            (float(item.get('_vector_score') or 0.0) * 0.62)
            + (float(item.get('_text_rank') or 0.0) * 0.38)
        )
    ranked = sorted(
        by_id.values(),
        key=lambda item: (
            float(item.get('_candidate_rank') or 0.0),
            float(item.get('_text_rank') or 0.0),
            float(item.get('_vector_score') or 0.0),
            str(item.get('last_seen_at') or ''),
        ),
        reverse=True,
    )
    return ranked[:DEFAULT_INDEX_CANDIDATE_LIMIT]


def _scoped_rows(con: sqlite3.Connection, *, context: dict[str, Any]) -> list[sqlite3.Row]:
    where_sql, params, limit = _scope_filter(context)
    return con.execute(
        f'SELECT * FROM l2_hybrid_items WHERE {where_sql} ORDER BY last_seen_at DESC LIMIT ?',
        (*params, limit),
    ).fetchall()


def _scope_filter(context: dict[str, Any]) -> tuple[str, tuple[str, ...], int]:
    gid = str(context.get('gid') or '')
    target_user_ids = tuple(str(value) for value in context.get('target_user_ids') or [] if str(value))
    # Scope is an access boundary, not a rank feature. A group query may inspect
    # that group only. A private query may inspect only facts owned by its
    # resolved subject, including that subject's group-scoped personal facts;
    # it must never fall back to other users or subject-less group facts.
    if gid:
        return 'group_id = ?', (gid,), 320
    if target_user_ids:
        placeholders = ','.join('?' for _ in target_user_ids)
        return (
            f"subject_user_id IN ({placeholders})",
            target_user_ids,
            240,
        )
    return '1 = 0', (), 0


def _fts_matches(con: sqlite3.Connection, *, query: str, context: dict[str, Any]) -> dict[str, float]:
    fts_query = _fts_query(query)
    if not fts_query:
        return {}
    where_sql, params, _ = _scope_filter(context)
    rows = con.execute(
        f'''
        SELECT l2_hybrid_items.id AS id, bm25(l2_hybrid_fts) AS rank
        FROM l2_hybrid_fts
        JOIN l2_hybrid_items ON l2_hybrid_items.rowid = l2_hybrid_fts.rowid
        WHERE l2_hybrid_fts MATCH ? AND {where_sql}
        ORDER BY rank ASC
        LIMIT 80
        ''',
        (fts_query, *params),
    ).fetchall()
    ranks: dict[str, float] = {}
    for scoped_rank, row in enumerate(rows):
        item_id = str(row['id'] or '')
        ranks[item_id] = 1.0 / (1.0 + scoped_rank)
    return ranks


def _score_hybrid_item(item: dict[str, Any], *, query: str, query_vec: list[float], text_rank: float, context: dict[str, Any]) -> dict[str, float]:
    vector_score = max(0.0, min(1.0, _cosine(query_vec, _json_float_list(item.get('vector_json')))))
    # Rank against the rewritten semantic query. The raw utterance remains in
    # the plan for provenance, but cannot veto a valid synonym expansion.
    scoring_query = str(context.get('query') or query or '')
    lexical_score = _lexical_overlap(scoring_query, str(item.get('content') or ''), exclude_terms=_subject_binding_anchor_terms(context))
    text_score = lexical_score
    scope_boost = _scope_boost(item, context=context)
    confidence_boost = max(0.0, min(0.04, (float(item.get('confidence') or 0.0) - 0.55) * 0.08))
    anchor_overlap = 0.0
    if _query_anchor_overlap(scoring_query, str(item.get('content') or ''), recall_gate=build_l2_recall_gate(context), context=context):
        anchor_overlap = 0.05
    score = (
        (vector_score * 0.46)
        + (text_score * 0.24)
        + (max(0.0, min(1.0, float(text_rank or 0.0))) * 0.16)
        + scope_boost
        + confidence_boost
        + anchor_overlap
    )
    return {
        'score': round(max(0.0, min(1.0, score)), 4),
        'vector_score': round(vector_score, 4),
        'text_score': round(text_score, 4),
        'fts_rank_score': round(float(text_rank or 0.0), 4),
        'scope_boost': round(scope_boost, 4),
        'confidence_boost': round(confidence_boost, 4),
        'anchor_boost': round(anchor_overlap, 4),
    }


def _scope_boost(item: dict[str, Any], *, context: dict[str, Any]) -> float:
    boost = 0.0
    subject = _safe_id(item.get('subject_user_id'))
    group = _safe_id(item.get('group_id'))
    uid = context.get('uid') or ''
    gid = context.get('gid') or ''
    resolved_subjects = set(context.get('resolved_subject_user_ids') or [])
    if subject and subject in resolved_subjects:
        boost += 0.04
    elif uid and subject == uid:
        boost += 0.025
    if gid and group == gid:
        boost += 0.02
    if str(item.get('scope') or '') == 'private' and subject in set(context.get('target_user_ids') or []):
        boost += 0.02
    return boost


def build_l2_recall_gate(context: dict[str, Any]) -> dict[str, Any]:
    query = _normalized_query(str(context.get('raw_query') or context.get('query') or ''))
    plan = context.get('query_plan') if isinstance(context.get('query_plan'), dict) else {}
    intent_terms = _clean_terms([
        *(plan.get('intent_terms') or []),
        *(plan.get('llm_intent_terms') or []),
        *(plan.get('llm_recall_terms') or []),
    ])
    context_terms = _clean_terms([
        *(plan.get('context_terms') or []),
        *(plan.get('llm_context_terms') or []),
    ])
    entity_anchors = _entity_anchors(query, intent_terms=intent_terms, context_terms=context_terms)
    compact = _compact_query(query)
    is_exact_generic = compact in GENERIC_SHORT_QUERIES
    is_low_signal = (
        not compact
        or is_exact_generic
        or LOW_SIGNAL_COMMAND_RE.fullmatch(compact) is not None
        or _is_pure_numeric_or_menu(compact)
        or _is_pure_symbol_or_deer(compact)
        or _is_short_wakeup(compact)
    )
    has_question_intent = _has_any(query, QUESTION_MARKERS)
    has_memory_intent = _has_any(query, MEMORY_MARKERS)
    has_l1_followup_anchor = bool(context_terms) and _has_any(query, FOLLOWUP_MARKERS)
    has_entity_anchor = bool(entity_anchors)
    has_domain_entity_anchor = _has_domain_entity_anchor(entity_anchors)
    has_profile_statement_anchor = _has_any(query, PROFILE_STATEMENT_MARKERS)
    has_rich_question_probe = _has_rich_question_probe(query)
    # A successful LLM rewrite is itself the semantic retrieval plan. Do not
    # require the raw utterance to also match deterministic concept clusters.
    has_llm_recall_terms = bool(plan.get('llm_recall_terms'))
    allowed = bool(
        has_llm_recall_terms
        or has_memory_intent
        or has_l1_followup_anchor
        or (has_profile_statement_anchor and not is_low_signal)
        or (has_question_intent and has_domain_entity_anchor and not is_low_signal)
        or (has_question_intent and has_rich_question_probe and not is_low_signal)
    )
    reason = 'low_signal_no_anchor'
    if allowed:
        if has_llm_recall_terms:
            reason = 'llm_recall_terms'
        elif has_memory_intent:
            reason = 'memory_intent'
        elif has_l1_followup_anchor:
            reason = 'l1_followup_anchor'
        elif has_profile_statement_anchor:
            reason = 'profile_statement_anchor'
        elif has_domain_entity_anchor:
            reason = 'entity_anchor'
        elif has_rich_question_probe:
            reason = 'rich_question_probe'
        else:
            reason = 'question_intent'
    return {
        'allowed': allowed,
        'reason': reason,
        'is_low_signal': is_low_signal,
        'has_question_intent': has_question_intent,
        'has_memory_intent': has_memory_intent,
        'has_entity_anchor': has_entity_anchor,
        'has_domain_entity_anchor': has_domain_entity_anchor,
        'has_profile_statement_anchor': has_profile_statement_anchor,
        'has_rich_question_probe': has_rich_question_probe,
        'has_llm_recall_terms': has_llm_recall_terms,
        'has_l1_followup_anchor': has_l1_followup_anchor,
        'entity_anchors': entity_anchors[:16],
        'intent_terms': intent_terms[:32],
        'context_terms': context_terms[:32],
        'requires_result_anchor': True,
    }


def should_recall_l2(context: dict[str, Any]) -> bool:
    return bool(build_l2_recall_gate(context).get('allowed'))


def _hybrid_anchor_drop_reason(query: str, content: str, *, item: dict[str, Any], score_parts: dict[str, float], context: dict[str, Any], recall_gate: dict[str, Any]) -> str | None:
    if _has_hybrid_anchor(query, content, item=item, score_parts=score_parts, context=context, recall_gate=recall_gate):
        return None
    if _weak_anchor_overlap(query, content, context=context):
        return 'weak_anchor_drop'
    return 'no_result_anchor'


def _has_hybrid_anchor(query: str, content: str, *, item: dict[str, Any], score_parts: dict[str, float], context: dict[str, Any], recall_gate: dict[str, Any]) -> bool:
    source_ids = {str(value) for value in item.get('source_ids') or [] if str(value or '').strip()}
    plan_source_ids = _plan_source_ids(context)
    if source_ids and plan_source_ids and source_ids & plan_source_ids:
        return True
    strong_overlap = _strong_anchor_overlap_terms(query, content, context=context)
    if str(recall_gate.get('reason') or '') == 'rich_question_probe':
        return len(strong_overlap) >= 3
    if float(score_parts.get('text_score') or 0.0) >= 0.08 and _query_anchor_overlap(query, content, recall_gate=recall_gate, context=context):
        return True
    if float(score_parts.get('fts_rank_score') or 0.0) > 0.0 and _query_anchor_overlap(query, content, recall_gate=recall_gate, context=context):
        return True
    if strong_overlap:
        return True
    return _query_anchor_overlap(query, content, recall_gate=recall_gate, context=context)


def _row_to_item(row: dict[str, Any]) -> dict[str, Any]:
    return {
        'id': str(row.get('id') or ''),
        'content': str(row.get('content') or ''),
        'subject_user_id': str(row.get('subject_user_id') or ''),
        'group_id': str(row.get('group_id') or ''),
        'scope': str(row.get('scope') or ''),
        'confidence': float(row.get('confidence') or 0.0),
        'source_type': str(row.get('source_type') or ''),
        'source_ids': _json_list(row.get('source_ids_json')),
        'created_at': str(row.get('created_at') or ''),
        'last_seen_at': str(row.get('last_seen_at') or ''),
        'quality_flags': _json_list(row.get('quality_flags_json')),
        'metadata': _json_dict(row.get('metadata_json')),
        'type': 'l2_stable_memory',
        'vector_json': str(row.get('vector_json') or '[]'),
    }


def _recall_context(*, user_id: str | None, group_id: str | None, query: str, query_plan: dict[str, Any] | None) -> dict[str, Any]:
    uid = _safe_id(user_id)
    gid = _safe_id(group_id)
    plan = query_plan if isinstance(query_plan, dict) else {}
    plan_query = str(plan.get('query') or '').strip()
    raw_query = str(plan.get('raw_text') or query or '').strip()
    q = ' '.join((plan_query or str(query or '')).split())
    resolved = [_safe_id(value) for value in (plan.get('resolved_subject_user_ids') or [])]
    target_user_ids = _dedupe_ids([uid, *resolved])
    return {
        'uid': uid,
        'gid': gid,
        'query': q,
        'raw_query': ' '.join(raw_query.split()),
        'query_plan': plan,
        'target_user_ids': target_user_ids,
        'resolved_subject_user_ids': _dedupe_ids(resolved),
    }


def _debug_empty(*, context: dict[str, Any], status: dict[str, Any], reason: str, started: float, top_k: int, min_score: float, prompt_budget_chars: int, recall_gate: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        'ok': reason not in {'index_not_fresh'},
        'layer': 'L2',
        'backend': 'qqma_hybrid_v2',
        'reason': reason,
        'query': context.get('query') or '',
        'user_id': context.get('uid') or '',
        'group_id': context.get('gid') or '',
        'index_status': status,
        'l2_recall_gate': recall_gate or build_l2_recall_gate(context),
        'candidate_count': 0,
        'dropped_reasons': {reason: 1},
        'returned_count': 0,
        'top_k': max(1, int(top_k or DEFAULT_TOP_K)),
        'min_score': float(min_score),
        'prompt_budget_chars': int(prompt_budget_chars),
        'elapsed_ms': int((time.time() - started) * 1000),
        'items': [],
    }


def _active_signature(con: sqlite3.Connection) -> str:
    rows = con.execute(
        '''
        SELECT id, source_hash, last_seen_at
        FROM l2_items
        WHERE status = 'active'
        ORDER BY id ASC
        '''
    ).fetchall()
    import hashlib
    h = hashlib.sha256()
    for row in rows:
        h.update(str(row['id'] or '').encode())
        h.update(b'\0')
        h.update(str(row['source_hash'] or '').encode())
        h.update(b'\0')
        h.update(str(row['last_seen_at'] or '').encode())
        h.update(b'\n')
    return h.hexdigest()


def _fts_text(row: Any) -> str:
    metadata = _json_dict(row['metadata_json'])
    parts = [
        str(row['content'] or ''),
        str(row['subject_user_id'] or ''),
        str(row['group_id'] or ''),
        str(row['scope'] or ''),
        str(metadata.get('user_name') or ''),
        str(metadata.get('display_name') or ''),
        str(metadata.get('sender_card') or ''),
        ' '.join(str(item) for item in metadata.get('aliases') or []),
    ]
    raw = ' '.join(part for part in parts if part)
    lexical_terms = ' '.join(_fts_anchor_terms(raw))
    return f'{raw} {lexical_terms}'.strip()


def _fts_query(text: str) -> str:
    terms = _fts_anchor_terms(text)
    return ' OR '.join(f'"{term}"' for term in terms[:48])


def _fts_anchor_terms(text: str) -> list[str]:
    terms: list[str] = []
    for term in _anchor_terms(text):
        cleaned = term.replace('"', '').strip().lower()
        if len(cleaned) < 2 or cleaned in WEAK_ANCHOR_TERMS or cleaned in GENERIC_ENTITY_TERMS:
            continue
        terms.append(cleaned)
    return _dedupe_text(terms)


def _normalized_query(text: str) -> str:
    value = re.sub(r'\[CQ:[^\]]+\]', ' ', str(text or ''))
    value = re.sub(r'图片:\[media_ref=[^\]]+\]', ' ', value)
    value = re.sub(r'MEDIA:\S+', ' ', value)
    value = value.replace('@Alyx', ' ').replace('@alyx', ' ')
    return ' '.join(value.split())


def _compact_query(text: str) -> str:
    return re.sub(r'\s+', '', str(text or '')).lower()


def _has_any(text: str, markers: tuple[str, ...]) -> bool:
    value = str(text or '').lower()
    return any(marker.lower() in value for marker in markers)


def _is_pure_numeric_or_menu(compact: str) -> bool:
    return bool(re.fullmatch(r'\d{1,3}', compact or ''))


def _is_pure_symbol_or_deer(compact: str) -> bool:
    return bool(re.fullmatch(r'[🦌鹿?？!！。,.，、…~～-]+', compact or ''))


def _is_short_wakeup(compact: str) -> bool:
    return compact in {'', '?', '？', '干嘛', '在吗', '喂', 'hello', 'hi'}


def _has_rich_question_probe(query: str) -> bool:
    compact = re.sub(r'[^a-z0-9\u4e00-\u9fff]+', '', str(query or '').lower())
    return len(compact) >= 18 and len(_fts_anchor_terms(query)) >= 8


def _entity_anchors(query: str, *, intent_terms: list[str], context_terms: list[str]) -> list[str]:
    out: list[str] = []
    for value in re.findall(r'\d{5,12}', query):
        out.append(value)
    for value in re.findall(r'[A-Za-z][A-Za-z0-9_-]{2,}', query):
        if value.lower() != 'alyx':
            out.append(value)
    for chunk in re.findall(r'[A-Za-z0-9_\-\u4e00-\u9fff]{3,}', query):
        lowered = chunk.lower()
        if lowered in GENERIC_ENTITY_TERMS:
            continue
        if any(marker in chunk for marker in DOMAIN_ENTITY_MARKERS):
            out.append(chunk)
    for term in [*intent_terms, *context_terms]:
        if len(term) >= 3 and term not in GENERIC_ENTITY_TERMS:
            out.append(term)
    return _dedupe_text(out)


def _has_domain_entity_anchor(entity_anchors: list[str]) -> bool:
    for value in entity_anchors:
        text = str(value or '')
        if not text or re.fullmatch(r'\d{5,12}', text):
            continue
        if any(marker in text for marker in DOMAIN_ENTITY_MARKERS):
            return True
    return False


def _clean_terms(values: list[Any]) -> list[str]:
    return _dedupe_text([str(value).strip() for value in values if str(value or '').strip()])


def _dedupe_text(values: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        key = value.lower()
        if not value or key in seen:
            continue
        seen.add(key)
        out.append(value)
    return out


def _query_anchor_overlap(query: str, content: str, *, recall_gate: dict[str, Any], context: dict[str, Any]) -> bool:
    anchors = set(str(value).lower() for value in recall_gate.get('entity_anchors') or [])
    anchors.update(str(value).lower() for value in recall_gate.get('intent_terms') or [])
    anchors.update(str(value).lower() for value in recall_gate.get('context_terms') or [])
    plan = context.get('query_plan') if isinstance(context.get('query_plan'), dict) else {}
    anchors.update(_strong_plan_anchor_terms(plan))
    anchors -= set(GENERIC_ENTITY_TERMS)
    anchors -= WEAK_ANCHOR_TERMS
    anchors -= _subject_binding_anchor_terms(context)
    haystack = str(content or '').lower()
    if any(anchor and anchor in haystack for anchor in anchors):
        return True
    overlap = set(_anchor_terms(query)) & set(_anchor_terms(content))
    overlap -= _subject_binding_anchor_terms(context)
    overlap -= WEAK_ANCHOR_TERMS
    return bool(overlap)


def _strong_anchor_overlap_terms(query: str, content: str, *, context: dict[str, Any]) -> set[str]:
    overlap = set(_fts_anchor_terms(query)) & set(_fts_anchor_terms(content))
    overlap -= _subject_binding_anchor_terms(context)
    overlap -= WEAK_ANCHOR_TERMS
    overlap -= set(GENERIC_ENTITY_TERMS)
    return overlap


def _strong_plan_anchor_terms(plan: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for key in ('expanded_terms', 'llm_recall_terms', 'llm_context_terms', 'llm_intent_terms'):
        for value in plan.get(key) or []:
            term = str(value or '').strip().lower()
            if len(term) < 3:
                continue
            if term in GENERIC_ENTITY_TERMS or term in WEAK_ANCHOR_TERMS:
                continue
            out.add(term)
    for packet in plan.get('subject_identity_packets') or []:
        if not isinstance(packet, dict):
            continue
        for key in ('names', 'bindings', 'facts'):
            for value in packet.get(key) or []:
                term = str(value or '').strip().lower()
                if len(term) >= 3:
                    out.add(term)
    return out


def _candidate_retrieval_query(context: dict[str, Any]) -> str:
    plan = context.get('query_plan') if isinstance(context.get('query_plan'), dict) else {}
    values: list[str] = [str(context.get('raw_query') or '')]
    for key in ('intent_terms', 'context_terms', 'expanded_terms', 'llm_recall_terms', 'llm_context_terms', 'llm_intent_terms'):
        values.extend(str(value or '') for value in plan.get(key) or [])
    excluded = _subject_binding_anchor_terms(context)
    terms = [term for term in _fts_anchor_terms(' '.join(values)) if term not in excluded]
    return ' '.join(_dedupe_text(terms)[:80])


def _weak_anchor_overlap(query: str, content: str, *, context: dict[str, Any]) -> bool:
    overlap = set(_anchor_terms(query)) & set(_anchor_terms(content))
    overlap -= _subject_binding_anchor_terms(context)
    return bool(overlap) and not bool(overlap - WEAK_ANCHOR_TERMS)


def _plan_source_ids(context: dict[str, Any]) -> set[str]:
    plan = context.get('query_plan') if isinstance(context.get('query_plan'), dict) else {}
    out: set[str] = set()
    for key in ('message_id', 'source_id', 'source_message_id'):
        value = str(plan.get(key) or '').strip()
        if value:
            out.add(value)
    for item in plan.get('l1_followup_source_ids') or []:
        value = str(item or '').strip()
        if value:
            out.add(value)
    return out


def _embed_query_text(text: str) -> list[float]:
    q = ' '.join(str(text or '').split())
    if not q:
        return []
    cache_key = (NOMIC_MODEL, q)
    cached = _QUERY_EMBEDDING_CACHE.get(cache_key)
    if cached is not None:
        return list(cached)
    vector = embed_retrieval_text(q, task_type='query')
    if len(_QUERY_EMBEDDING_CACHE) >= QUERY_EMBEDDING_CACHE_LIMIT:
        _QUERY_EMBEDDING_CACHE.pop(next(iter(_QUERY_EMBEDDING_CACHE)))
    _QUERY_EMBEDDING_CACHE[cache_key] = list(vector)
    return vector


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(x * x for x in b)) or 1.0
    return max(0.0, min(1.0, dot / (na * nb)))


def _lexical_overlap(query: str, content: str, *, exclude_terms: set[str] | None = None) -> float:
    excluded = exclude_terms or set()
    q = set(_tokens(query)) - excluded
    c = set(_tokens(content)) - excluded
    if not q or not c:
        return 0.0
    return len(q & c) / max(1, len(q | c))


def _tokens(text: str) -> list[str]:
    import re
    return re.findall(r'[a-z0-9_]+|[\u4e00-\u9fff]', str(text or '').lower())[:200]


def _anchor_terms(text: str) -> list[str]:
    import re
    terms: list[str] = []
    for chunk in re.findall(r'[a-z0-9_]+|[\u4e00-\u9fff]+', str(text or '').lower()):
        if re.fullmatch(r'[a-z0-9_]+', chunk):
            if len(chunk) >= 2:
                terms.append(chunk)
            continue
        if len(chunk) <= 2:
            terms.append(chunk)
            continue
        for idx in range(len(chunk) - 1):
            terms.append(chunk[idx:idx + 2])
    return terms[:200]


def _subject_binding_anchor_terms(context: dict[str, Any]) -> set[str]:
    plan = context.get('query_plan') if isinstance(context.get('query_plan'), dict) else {}
    terms: list[str] = []
    terms.extend(str(item) for item in context.get('target_user_ids') or [])
    terms.extend(str(item) for item in context.get('resolved_subject_user_ids') or [])
    for packet in plan.get('subject_identity_packets') or []:
        if not isinstance(packet, dict):
            continue
        terms.append(str(packet.get('user_id') or ''))
        terms.extend(str(item) for item in packet.get('names') or [])
        terms.extend(str(item) for item in packet.get('bindings') or [])
    return {term for value in terms for term in _anchor_terms(value)}


def _dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        key = ' '.join(str(item.get('content') or '').lower().split())
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _trim_budget(items: list[dict[str, Any]], *, top_k: int, prompt_budget_chars: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    used = 0
    for item in items:
        content = str(item.get('content') or '').strip()
        projected = used + len(content)
        if out and projected > prompt_budget_chars:
            break
        cleaned = {k: v for k, v in item.items() if k != 'vector_json'}
        out.append(cleaned)
        used = projected
        if len(out) >= top_k:
            break
    return out


def _json_float_list(value: Any) -> list[float]:
    try:
        raw = json.loads(str(value or '[]'))
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    out: list[float] = []
    for item in raw:
        try:
            out.append(float(item))
        except Exception:
            return []
    return out


def _json_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    try:
        raw = json.loads(str(value or '[]'))
    except Exception:
        return []
    return raw if isinstance(raw, list) else []


def _json_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    try:
        raw = json.loads(str(value or '{}'))
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def _safe_id(value: Any) -> str:
    return ''.join(ch for ch in str(value or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64]


def _dedupe_ids(values: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values or []:
        safe = _safe_id(value)
        if not safe or safe in seen:
            continue
        seen.add(safe)
        out.append(safe)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description='Debug QQMA L2 hybrid recall without changing prompt-facing recall.')
    parser.add_argument('--user-id', default='')
    parser.add_argument('--group-id', default='')
    parser.add_argument('--query', default='')
    parser.add_argument('--top-k', type=int, default=DEFAULT_TOP_K)
    parser.add_argument('--min-score', type=float, default=DEFAULT_MIN_SCORE)
    parser.add_argument('--prompt-budget-chars', type=int, default=DEFAULT_PROMPT_BUDGET_CHARS)
    parser.add_argument('--db-path', default='')
    parser.add_argument('--index-path', default='')
    parser.add_argument('--rebuild-index', action='store_true')
    parser.add_argument('--status', action='store_true')
    parser.add_argument('--debug', action='store_true')
    parser.add_argument('--compare-old', action='store_true')
    args = parser.parse_args()
    db_path = Path(args.db_path) if args.db_path else None
    index_path = Path(args.index_path) if args.index_path else None
    if args.rebuild_index:
        print(json.dumps(rebuild_l2_hybrid_index(db_path=db_path, index_path=index_path), ensure_ascii=False, indent=2))
        return 0
    if args.status:
        print(json.dumps(l2_hybrid_index_status(db_path=db_path, index_path=index_path), ensure_ascii=False, indent=2))
        return 0
    if not args.query:
        parser.error('--query is required unless --rebuild-index or --status is used')
    if args.compare_old:
        payload = debug_compare_l2_recall(
            user_id=args.user_id,
            group_id=args.group_id,
            query=args.query,
            top_k=args.top_k,
            min_score=args.min_score,
            prompt_budget_chars=args.prompt_budget_chars,
            db_path=db_path,
            index_path=index_path,
        )
    else:
        payload = debug_recall_l2_memory_hybrid(
            user_id=args.user_id,
            group_id=args.group_id,
            query=args.query,
            top_k=args.top_k,
            min_score=args.min_score,
            prompt_budget_chars=args.prompt_budget_chars,
            db_path=db_path,
            index_path=index_path,
        )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
