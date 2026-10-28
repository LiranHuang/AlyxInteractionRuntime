"""L2 recall owned by the Memory plugin."""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import time
from pathlib import Path
from typing import Any

from qq_agent_service.app.qqma_memory_v2.build_l2_memory import EMBEDDING_BACKEND, L2_VECTOR_INDEX_BACKEND, L2_VECTOR_INDEX_NUMPY_BACKEND, connect_l2, embed_text, l2_db_path, l2_faiss_index_path, l2_vector_index_path, l2_vector_index_status
from plugins.memory.recall_query_guard import should_skip_recall_query
from plugins.memory.recall_hybrid import informative_terms, lexical_relevance, rerank_and_admit

DEFAULT_TOP_K = 6
DEFAULT_MIN_SCORE = 0.20
DEFAULT_PROMPT_BUDGET_CHARS = 1200
SEMANTIC_ONLY_MIN_SCORE = 0.45
# Ranking preferences are deliberately small additions to cosine similarity: all
# candidates that passed scope and the semantic threshold remain eligible.
CURRENT_SUBJECT_SCOPE_BONUS = 0.080
RESOLVED_SUBJECT_SCOPE_BONUS = 0.055
SAME_GROUP_RULE_SCOPE_BONUS = 0.015
GROUP_LEXICON_EXACT_TERM_BONUS = 0.180
DEFAULT_INDEX_CANDIDATE_LIMIT = 24
WEAK_ANCHOR_TERMS = {'alyx', '主人', '宝宝', '喜欢', '偏好'}
QUERY_EMBEDDING_CACHE_LIMIT = 256

_VECTOR_INDEX_ARRAY_CACHE: dict[tuple[str, int, str], dict[str, Any]] = {}
_FAISS_INDEX_CACHE: dict[tuple[str, int], Any] = {}
_VECTOR_INDEX_STATUS_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_QUERY_EMBEDDING_CACHE: dict[tuple[str, str], list[float]] = {}


def recall_l2_memory(
    *,
    user_id: str | None,
    group_id: str | None,
    query: str,
    top_k: int = DEFAULT_TOP_K,
    min_score: float = DEFAULT_MIN_SCORE,
    prompt_budget_chars: int = DEFAULT_PROMPT_BUDGET_CHARS,
    db_path: Path | None = None,
    query_plan: dict[str, Any] | None = None,
    use_vector_index: bool = True,
    diagnostics: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    context = _recall_context(user_id=user_id, group_id=group_id, query=query, query_plan=query_plan)
    if not context['query'] or should_skip_recall_query(context['query']):
        return []
    path = db_path or l2_db_path()
    if not path.exists():
        return []
    raw_query = str(context['query_plan'].get('relevance_query') or context['query_plan'].get('raw_text') or context['query'])
    try:
        query_vec = _embed_query_text(raw_query)
    except Exception:
        query_vec = []
    con = connect_l2(path)
    try:
        if query_vec:
            rows, candidate_source = _candidate_rows_for_context(
                con,
                path=path,
                context=context,
                query_vec=query_vec,
                use_vector_index=use_vector_index,
                candidate_limit=max(DEFAULT_INDEX_CANDIDATE_LIMIT, int(top_k or DEFAULT_TOP_K) * 4),
            )
        else:
            rows, candidate_source = [], 'lexical_embedding_unavailable'
        lexical_rows = _candidate_rows(con, uid=context['uid'], gid=context['gid'], target_user_ids=context['target_user_ids'], query=raw_query)
        relation_rows = _relation_rows(con, gid=context['gid'], target_user_ids=context['target_user_ids'])
    finally:
        con.close()
    if candidate_source == 'sql_tail':
        # A missing index must not let the first 240 chronological rows crowd
        # the lexical lane out of the bounded cross-encoder candidate set.
        def stored_similarity(row: sqlite3.Row) -> float:
            try:
                return _cosine(query_vec, [float(x) for x in _json_list(row['embedding_json'])])
            except (TypeError, ValueError):
                return 0.0
        rows.sort(key=stored_similarity, reverse=True)
        rows = rows[:max(DEFAULT_INDEX_CANDIDATE_LIMIT, int(top_k or DEFAULT_TOP_K) * 4)]
    scored: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    vector_ids = {str(row['id']) for row in rows}
    lexical_rows.sort(key=lambda row: lexical_relevance(raw_query, str(row['content'] or '')), reverse=True)
    relation_rows.sort(key=lambda row: lexical_relevance(raw_query, str(row['content'] or '')), reverse=True)
    for row in [*rows[:24], *lexical_rows[:12], *relation_rows[:12]]:
        item = _row_to_item(row)
        if item['id'] in seen_ids:
            continue
        seen_ids.add(item['id'])
        if not item.get('metadata_valid'):
            if diagnostics is not None:
                diagnostics.append({'id': item['id'], 'decision': 'rejected', 'reason': 'invalid_metadata', 'score': None})
            continue
        speaker_query = str(context['query_plan'].get('raw_text') or raw_query)
        resolved = context['resolved_subject_user_ids']
        required_subjects = (context['target_user_ids'] if '我' in speaker_query else resolved) if resolved or '我' in speaker_query else []
        relation_subjects = item.get('subject_user_ids') or []
        if item.get('type') == 'user_relation' and not item.get('relation_valid'):
            if diagnostics is not None:
                diagnostics.append({'id': item['id'], 'decision': 'rejected', 'reason': 'invalid_relation_scope_or_endpoints', 'score': None})
            continue
        if context['query_plan'].get('subject_match_mode') == 'tick_batch':
            relation_matches = not required_subjects or set(relation_subjects).issubset(required_subjects)
        else:
            relation_matches = not required_subjects or set(required_subjects).issubset(relation_subjects)
        if item.get('type') == 'user_relation' and (len(relation_subjects) != 2 or not relation_matches):
            if diagnostics is not None:
                diagnostics.append({'id': item['id'], 'decision': 'rejected', 'reason': 'relation_subject_mismatch', 'score': None})
            continue
        if required_subjects and item['subject_user_id'] and item['subject_user_id'] not in required_subjects:
            if diagnostics is not None:
                diagnostics.append({'id': item['id'], 'decision': 'rejected', 'reason': 'subject_mismatch', 'score': None})
            continue
        score = _score_item(item, query=raw_query, query_vec=query_vec, context=context) if query_vec else 0.0
        item['score'] = round(score, 4)
        item['source'] = 'recall_l2_memory'
        item['embedding_backend'] = EMBEDDING_BACKEND
        item['candidate_source'] = candidate_source if item['id'] in vector_ids else ('relation' if item.get('type') == 'user_relation' else 'lexical')
        scored.append(item)
    anchors = context['resolved_subject_user_ids'] or ([context['uid']] if context['uid'] else [])
    scored = rerank_and_admit(raw_query, scored, min_score=min_score, diagnostics=diagnostics, anchor_subjects=anchors)
    return _trim_budget(_dedupe(scored), top_k=max(1, int(top_k or DEFAULT_TOP_K)), prompt_budget_chars=max(200, int(prompt_budget_chars or DEFAULT_PROMPT_BUDGET_CHARS)))


def debug_recall_l2_memory(
    *,
    user_id: str | None,
    group_id: str | None,
    query: str,
    top_k: int = DEFAULT_TOP_K,
    min_score: float = DEFAULT_MIN_SCORE,
    prompt_budget_chars: int = DEFAULT_PROMPT_BUDGET_CHARS,
    db_path: Path | None = None,
    query_plan: dict[str, Any] | None = None,
    use_vector_index: bool = True,
) -> dict[str, Any]:
    context = _recall_context(user_id=user_id, group_id=group_id, query=query, query_plan=query_plan)
    q = context['query']
    started = time.time()
    path = db_path or l2_db_path()
    decisions: list[dict[str, Any]] = []
    items = recall_l2_memory(
        user_id=context['uid'],
        group_id=context['gid'],
        query=q,
        top_k=top_k,
        min_score=min_score,
        prompt_budget_chars=prompt_budget_chars,
        db_path=path,
        query_plan=context['query_plan'],
        use_vector_index=use_vector_index,
        diagnostics=decisions,
    )
    candidate_count = 0
    candidate_source = 'none'
    dropped_reasons: dict[str, int] = {}
    index_status = l2_vector_index_status(db_path=path)
    if path.exists() and q and not should_skip_recall_query(q):
        con = connect_l2(path)
        try:
            try:
                query_vec = _embed_query_text(q)
            except Exception:
                query_vec = []
            if not query_vec:
                rows = _candidate_rows(con, uid=context['uid'], gid=context['gid'], target_user_ids=context['target_user_ids'], query=q)
                candidate_source = 'lexical_embedding_unavailable'
            else:
                rows, candidate_source = _candidate_rows_for_context(
                    con,
                    path=path,
                    context=context,
                    query_vec=query_vec,
                    use_vector_index=use_vector_index,
                    candidate_limit=max(DEFAULT_INDEX_CANDIDATE_LIMIT, int(top_k or DEFAULT_TOP_K) * 4),
                )
            lexical_rows = _candidate_rows(con, uid=context['uid'], gid=context['gid'], target_user_ids=context['target_user_ids'], query=str(context['query_plan'].get('raw_text') or q))
            candidate_count = len({str(row['id']) for row in [*rows, *lexical_rows]})
            if query_vec:
                candidate_source += '+lexical'
        finally:
            con.close()
    return {
        'ok': True,
        'layer': 'L2',
        'query': q,
        'user_id': context['uid'],
        'group_id': context['gid'],
        'db_path': str(path),
        'embedding_backend': EMBEDDING_BACKEND,
        'query_plan': _public_query_plan(context['query_plan']),
        'candidate_source': candidate_source,
        'candidate_count': candidate_count,
        'dropped_reasons': dropped_reasons,
        'admission_decisions': decisions,
        'l2_vector_index': index_status,
        'returned_count': len(items),
        'top_k': max(1, int(top_k or DEFAULT_TOP_K)),
        'min_score': float(min_score),
        'prompt_budget_chars': int(prompt_budget_chars),
        'elapsed_ms': int((time.time() - started) * 1000),
        'items': items,
    }


def render_l2_prompt(items: list[dict[str, Any]], *, current_user_id: str | None = None, current_group_id: str | None = None) -> str:
    uid = _safe_id(current_user_id)
    gid = _safe_id(current_group_id)
    lines = ['【L2候选调试】']
    if not items:
        lines.append('- 无')
        return '\n'.join(lines)
    for item in items:
        display_name = _display_name(item)
        subject_user_id = str(item.get('subject_user_id') or '')
        meta = '; '.join(part for part in (
            f"user_name={display_name}({subject_user_id[:32]})" if display_name and subject_user_id else (f"user_name={display_name}" if display_name else ''),
            f"subject_user_id={item.get('subject_user_id')}" if item.get('subject_user_id') and str(item.get('subject_user_id') or '') != uid else '',
            f"group_id={item.get('group_id')}" if item.get('group_id') and str(item.get('group_id') or '') != gid else '',
            f"confidence={float(item.get('confidence') or 0.0):.2f}",
            f"score={float(item.get('score') or 0.0):.2f}",
        ) if part)
        lines.append(f"- {meta}: {str(item.get('content') or '').strip()}")
    return '\n'.join(lines)


def _display_name(item: dict[str, Any]) -> str:
    metadata = item.get('metadata') if isinstance(item.get('metadata'), dict) else {}
    candidates: list[Any] = [
        item.get('display_name'),
        item.get('nickname'),
        item.get('user_name'),
        item.get('sender_card'),
        metadata.get('display_name'),
        metadata.get('nickname'),
        metadata.get('user_name'),
        metadata.get('sender_card'),
    ]
    aliases = item.get('aliases') if isinstance(item.get('aliases'), list) else metadata.get('aliases')
    if isinstance(aliases, list):
        candidates.extend(aliases)
    subject_id = str(item.get('subject_user_id') or item.get('user_id') or '').strip()
    for candidate in candidates:
        text = ' '.join(str(candidate or '').split())[:80]
        if text and text != subject_id:
            return text
    return ''


def _recall_context(*, user_id: str | None, group_id: str | None, query: str, query_plan: dict[str, Any] | None) -> dict[str, Any]:
    uid = _safe_id(user_id)
    gid = _safe_id(group_id)
    plan = query_plan if isinstance(query_plan, dict) else {}
    plan_query = str(plan.get('query') or '').strip()
    q = ' '.join((plan_query or str(query or '')).split())
    resolved = [_safe_id(value) for value in (plan.get('resolved_subject_user_ids') or [])]
    target_user_ids = _dedupe_ids([uid, *resolved])
    return {
        'uid': uid,
        'gid': gid,
        'query': q,
        'query_plan': plan,
        'target_user_ids': target_user_ids,
        'resolved_subject_user_ids': _dedupe_ids(resolved),
    }


def _candidate_rows_for_context(
    con: sqlite3.Connection,
    *,
    path: Path,
    context: dict[str, Any],
    query_vec: list[float],
    use_vector_index: bool,
    candidate_limit: int = DEFAULT_INDEX_CANDIDATE_LIMIT,
) -> tuple[list[sqlite3.Row], str]:
    if use_vector_index:
        rows, source = _candidate_rows_from_vector_index(con, path=path, context=context, query_vec=query_vec, candidate_limit=candidate_limit)
        if rows is not None:
            return rows, source
    return _candidate_rows(con, uid=context['uid'], gid=context['gid'], target_user_ids=context['target_user_ids']), 'sql_tail'


def _candidate_rows_from_vector_index(
    con: sqlite3.Connection,
    *,
    path: Path,
    context: dict[str, Any],
    query_vec: list[float],
    candidate_limit: int = DEFAULT_INDEX_CANDIDATE_LIMIT,
) -> tuple[list[sqlite3.Row] | None, str]:
    status = _cached_l2_vector_index_status(path)
    if not status.get('fresh'):
        return None, 'index_unavailable'
    try:
        import numpy as np
    except Exception:
        return None, 'index_unreadable'
    payload = _load_vector_index_arrays(path=path, status=status)
    if payload is None:
        return None, 'index_unreadable'
    ids = payload['ids']
    subject_user_ids = payload['subject_user_ids']
    group_ids = payload['group_ids']
    scopes = payload['scopes']
    if len(ids) == 0:
        return [], _candidate_source_for_backend(str(status.get('backend') or ''))
    query_np = np.array(query_vec, dtype=np.float32)
    mask = _index_scope_mask(subject_user_ids=subject_user_ids, group_ids=group_ids, scopes=scopes, context=context, con=con)
    if not mask.any():
        return [], _candidate_source_for_backend(str(status.get('backend') or ''))
    backend = str(status.get('backend') or '')
    limit = min(len(ids), max(int(candidate_limit), 1))
    if backend == L2_VECTOR_INDEX_BACKEND:
        selected = _faiss_selected(query_np=query_np, ids=ids, mask=mask, path=path, limit=limit)
        if selected is None:
            return None, 'faiss_index_unreadable'
        if not selected:
            return [], _candidate_source_for_backend(backend)
        return _rows_by_ids(con, [item_id for item_id, _score in selected], vector_scores=dict(selected)), _candidate_source_for_backend(backend)
    else:
        vectors = payload.get('vectors')
        if vectors is None:
            return None, 'index_unreadable'
        if vectors.shape[1] != len(query_np):
            return None, 'index_dimension_mismatch'
        scores = vectors @ query_np
        scores = np.where(mask, scores, -1.0)
    ranked_positions = np.argpartition(scores, -limit)[-limit:]
    ranked_positions = ranked_positions[np.argsort(scores[ranked_positions])[::-1]]
    selected_ids = [str(ids[pos]) for pos in ranked_positions if float(scores[pos]) >= 0.0]
    if not selected_ids:
        return [], _candidate_source_for_backend(backend)
    return _rows_by_ids(con, selected_ids), _candidate_source_for_backend(backend)


def _load_vector_index_arrays(*, path: Path, status: dict[str, Any]) -> dict[str, Any] | None:
    try:
        import numpy as np
        index_path = l2_vector_index_path(path)
        cache_key = (
            str(index_path),
            int(status.get('db_mtime_ns') or status.get('current_db_mtime_ns') or 0),
            str(status.get('active_signature') or ''),
        )
        cached = _VECTOR_INDEX_ARRAY_CACHE.get(cache_key)
        if cached is not None:
            return cached
        with np.load(str(index_path), allow_pickle=False) as data:
            payload = {
                'ids': data['ids'],
                'subject_user_ids': data['subject_user_ids'],
                'group_ids': data['group_ids'],
                'scopes': data['scopes'],
                'vectors': data['vectors'] if 'vectors' in data.files else None,
            }
        _VECTOR_INDEX_ARRAY_CACHE.clear()
        _VECTOR_INDEX_ARRAY_CACHE[cache_key] = payload
        return payload
    except Exception:
        return None


def _cached_l2_vector_index_status(path: Path) -> dict[str, Any]:
    try:
        index_path = l2_vector_index_path(path)
        db_mtime_ns = path.stat().st_mtime_ns if path.exists() else 0
        index_mtime_ns = index_path.stat().st_mtime_ns if index_path.exists() else 0
        cache_key = (str(index_path), int(db_mtime_ns), int(index_mtime_ns))
        cached = _VECTOR_INDEX_STATUS_CACHE.get(cache_key)
        if cached is not None:
            return cached
        status = l2_vector_index_status(db_path=path)
        _VECTOR_INDEX_STATUS_CACHE.clear()
        _VECTOR_INDEX_STATUS_CACHE[cache_key] = status
        return status
    except Exception:
        return l2_vector_index_status(db_path=path)


def _embed_query_text(text: str) -> list[float]:
    q = ' '.join(str(text or '').split())
    if not q:
        return []
    cache_key = (EMBEDDING_BACKEND, q)
    cached = _QUERY_EMBEDDING_CACHE.get(cache_key)
    if cached is not None:
        return list(cached)
    vector = embed_text(q)
    if len(_QUERY_EMBEDDING_CACHE) >= QUERY_EMBEDDING_CACHE_LIMIT:
        _QUERY_EMBEDDING_CACHE.pop(next(iter(_QUERY_EMBEDDING_CACHE)))
    _QUERY_EMBEDDING_CACHE[cache_key] = list(vector)
    return vector


def _faiss_selected(*, query_np: Any, ids: Any, mask: Any, path: Path, limit: int) -> list[tuple[str, float]] | None:
    try:
        import faiss  # type: ignore
        index_path = l2_faiss_index_path(path)
        index_mtime_ns = index_path.stat().st_mtime_ns
        cache_key = (str(index_path), int(index_mtime_ns))
        index = _FAISS_INDEX_CACHE.get(cache_key)
        if index is None:
            index = faiss.read_index(str(index_path))
            _FAISS_INDEX_CACHE.clear()
            _FAISS_INDEX_CACHE[cache_key] = index
        ids_len = len(ids)
        if int(index.ntotal) != int(ids_len):
            return None
        mask_count = int(mask.sum())
        if mask_count <= 0:
            return []
        search_limit = min(ids_len, limit if mask_count == ids_len else max(limit, min(ids_len, limit * 8)))
        selected: list[tuple[str, float]] = []
        while True:
            scores, positions = index.search(query_np.reshape(1, -1), search_limit)
            selected = [
                (str(ids[int(pos)]), float(score))
                for score, pos in zip(scores[0], positions[0])
                if 0 <= int(pos) < ids_len and bool(mask[int(pos)]) and float(score) >= 0.0
            ][:limit]
            if selected or search_limit >= ids_len:
                return selected
            search_limit = min(ids_len, max(search_limit * 4, limit * 32))
    except Exception:
        return None


def _candidate_source_for_backend(backend: str) -> str:
    if backend == L2_VECTOR_INDEX_BACKEND:
        return 'faiss_vector_index'
    if backend == L2_VECTOR_INDEX_NUMPY_BACKEND:
        return 'numpy_vector_index'
    return 'vector_index'


def _index_scope_mask(*, subject_user_ids: Any, group_ids: Any, scopes: Any, context: dict[str, Any], con: sqlite3.Connection) -> Any:
    """Apply the exact caller scope before vector ranking; never infer other groups."""
    del con
    import numpy as np
    gid = context['gid']
    target_user_ids = list(context['target_user_ids'])
    private_for_targets = np.isin(subject_user_ids, target_user_ids) & ((scopes == 'private') | (group_ids == ''))
    if gid:
        return (group_ids == gid) | private_for_targets
    if target_user_ids:
        return np.isin(subject_user_ids, target_user_ids)
    return np.zeros(len(subject_user_ids), dtype=bool)
def _rows_by_ids(con: sqlite3.Connection, ids: list[str], *, vector_scores: dict[str, float] | None = None) -> list[Any]:
    if not ids:
        return []
    placeholders = ','.join('?' for _ in ids)
    if vector_scores is None:
        rows = list(con.execute(f'SELECT * FROM l2_items WHERE status = ? AND id IN ({placeholders})', ('active', *ids)))
    else:
        rows = list(con.execute(
            f'''
            SELECT id, content, subject_user_id, group_id, scope, confidence, source_type,
                   source_ids_json, created_at, last_seen_at, quality_flags_json, metadata_json,
                   '' AS embedding_json
            FROM l2_items
            WHERE status = ? AND id IN ({placeholders})
            ''',
            ('active', *ids),
        ))
    by_id = {str(row['id'] or ''): row for row in rows}
    ordered: list[Any] = []
    for item_id in ids:
        row = by_id.get(item_id)
        if row is None:
            continue
        if vector_scores is None:
            ordered.append(row)
        else:
            item = dict(row)
            item['_vector_score'] = float(vector_scores.get(item_id) or 0.0)
            ordered.append(item)
    return ordered


def _candidate_rows(con: sqlite3.Connection, *, uid: str, gid: str, target_user_ids: list[str] | None = None, query: str = '') -> list[sqlite3.Row]:
    scoped_user_ids = _dedupe_ids([uid, *(target_user_ids or [])])
    private_clause = ''
    parameters: list[str] = []
    if scoped_user_ids:
        placeholders = ','.join('?' for _ in scoped_user_ids)
        private_clause = f"(subject_user_id IN ({placeholders}) AND (scope = 'private' OR group_id = ''))"
        parameters.extend(scoped_user_ids)
    if gid:
        where = "group_id = ?" + (f" OR {private_clause}" if private_clause else '')
        parameters.insert(0, gid)
    elif scoped_user_ids:
        placeholders = ','.join('?' for _ in scoped_user_ids)
        where = f'subject_user_id IN ({placeholders})'
        parameters = list(scoped_user_ids)
    else:
        return []
    terms = sorted(informative_terms(query), key=lambda term: (-len(term), term))[:24]
    lexical_clause = ''
    ordering = 'last_seen_at DESC'
    if query:
        if not terms:
            return []
        lexical_clause = ' AND (' + ' OR '.join('instr(lower(content), ?) > 0' for _ in terms) + ')'
        parameters.extend(terms)
        ordering = '(' + ' + '.join('(instr(lower(content), ?) > 0)' for _ in terms) + ') DESC, last_seen_at DESC'
        parameters.extend(terms)
    return list(con.execute(
        f"SELECT * FROM l2_items WHERE status = 'active' AND ({where}){lexical_clause} ORDER BY {ordering} LIMIT 240",
        parameters,
    ))


def _relation_rows(con: sqlite3.Connection, *, gid: str, target_user_ids: list[str]) -> list[sqlite3.Row]:
    """Fetch only group-owned relationships involving an authorised subject."""
    subjects = _dedupe_ids(target_user_ids)
    if not subjects:
        return []
    placeholders = ','.join('?' for _ in subjects)
    params: list[str] = list(subjects)
    group_clause = ''
    if gid:
        group_clause = ' AND group_id = ?'
        params.append(gid)
    return list(con.execute(
        f"""SELECT * FROM l2_items WHERE status = 'active' AND scope = 'group' AND group_id != '' AND json_valid(metadata_json)
        AND json_extract(CASE WHEN json_valid(metadata_json) THEN metadata_json ELSE '{{}}' END, '$.memory_kind') = 'user_relation'
        AND EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(l2_items.metadata_json) THEN l2_items.metadata_json ELSE '{{}}' END, '$.related_user_ids') WHERE value IN ({placeholders}))
        {group_clause} ORDER BY last_seen_at DESC LIMIT 96""", params,
    ))
def _active_group_ids_for_user(con: sqlite3.Connection, *, uid: str) -> list[str]:
    return _active_group_ids_for_users(con, user_ids={uid})


def _active_group_ids_for_users(con: sqlite3.Connection, *, user_ids: set[str]) -> list[str]:
    safe_ids = _dedupe_ids(user_ids)
    if not safe_ids:
        return []
    placeholders = ','.join('?' for _ in safe_ids)
    rows = con.execute(
        f'''
        SELECT DISTINCT group_id
        FROM l2_items
        WHERE status = 'active'
          AND subject_user_id IN ({placeholders})
          AND group_id != ''
        ORDER BY group_id ASC
        LIMIT 64
        ''',
        (*safe_ids,),
    ).fetchall()
    return [str(row['group_id'] or '') for row in rows if str(row['group_id'] or '').strip()]


def _row_to_item(row: Any) -> dict[str, Any]:
    is_mapping = isinstance(row, dict)
    keys = set(row.keys())
    def value(key: str) -> Any:
        return row.get(key) if is_mapping else row[key]

    try:
        metadata = json.loads(str(value('metadata_json') or '{}')) if 'metadata_json' in keys else {}
        metadata_valid = isinstance(metadata, dict)
    except (TypeError, ValueError):
        metadata, metadata_valid = {}, False
    if not metadata_valid:
        metadata = {}
    memory_kind = str(metadata.get('memory_kind') or 'user_fact').strip().lower()
    related = metadata.get('related_user_ids')
    relation_subjects = _dedupe_ids(related) if memory_kind == 'user_relation' and isinstance(related, list) else []
    relation_valid = memory_kind == 'user_relation' and str(value('scope') or '') == 'group' and bool(str(value('group_id') or '')) and isinstance(related, list) and len(related) == 2 and len(relation_subjects) == 2 and all(_safe_id(x) == str(x).strip() for x in related)
    return {
        'id': str(value('id') or ''),
        'content': str(value('content') or ''),
        'subject_user_id': str(value('subject_user_id') or ''),
        'subject_user_ids': relation_subjects,
        'relation_valid': relation_valid,
        'group_id': str(value('group_id') or ''),
        'scope': str(value('scope') or ''),
        'confidence': float(value('confidence') or 0.0),
        'source_type': str(value('source_type') or ''),
        'source_ids': _json_list(value('source_ids_json')),
        'created_at': str(value('created_at') or ''),
        'last_seen_at': str(value('last_seen_at') or ''),
        'quality_flags': _json_list(value('quality_flags_json')),
        'metadata': metadata,
        'metadata_valid': metadata_valid,
        'embedding': [] if '_vector_score' in keys else _json_list(value('embedding_json')),
        'vector_score': float(value('_vector_score')) if '_vector_score' in keys else None,
        'type': (
            'user_relation'
            if memory_kind == 'user_relation'
            else 'group_lexicon'
            if memory_kind == 'group_lexicon'
            else 'l2_salient_event'
            if memory_kind == 'salient_event'
            else 'l2_stable_memory'
        ),
    }


def _score_item(item: dict[str, Any], *, query: str, query_vec: list[float], context: dict[str, Any] | None = None) -> float:
    """Use embedding relevance plus narrow, typed scope/lexicon tie-breakers."""
    if isinstance(item.get('vector_score'), (int, float)):
        semantic = max(0.0, min(1.0, float(item.get('vector_score') or 0.0)))
    else:
        stored_vec = [float(x) for x in (item.get('embedding') if isinstance(item.get('embedding'), list) else [])]
        item_vec = stored_vec if len(stored_vec) == len(query_vec) else embed_text(str(item.get('content') or ''))
        semantic = _cosine(query_vec, item_vec)
    priority = _scope_priority(item, context or {})
    lexicon_bonus = _group_lexicon_query_bonus(item, query=query)
    item['scope_score'] = round(priority, 4)
    item['lexicon_match_score'] = round(lexicon_bonus, 4)
    item['rank_score'] = round(min(1.0, semantic + priority + lexicon_bonus), 4)
    return semantic


def _group_lexicon_query_bonus(item: dict[str, Any], *, query: str) -> float:
    if str(item.get('type') or '') != 'group_lexicon':
        return 0.0
    metadata = item.get('metadata') if isinstance(item.get('metadata'), dict) else {}
    terms = metadata.get('lexicon_terms') if isinstance(metadata.get('lexicon_terms'), list) else []
    normalized_query = ''.join(str(query or '').split()).lower()
    if any(str(term or '').strip().lower() in normalized_query for term in terms if str(term or '').strip()):
        return GROUP_LEXICON_EXACT_TERM_BONUS
    return 0.0

def _scope_priority(item: dict[str, Any], context: dict[str, Any]) -> float:
    """Small calibrated tie-breaker; unlike scope filtering it preserves peers."""
    subject = str(item.get('subject_user_id') or '')
    current = str(context.get('uid') or '')
    resolved = {str(value) for value in context.get('resolved_subject_user_ids') or []}
    if current and subject == current:
        return CURRENT_SUBJECT_SCOPE_BONUS
    if subject and subject in resolved:
        return RESOLVED_SUBJECT_SCOPE_BONUS
    # Group-scoped rules are useful to every member, but must not outrank an
    # explicitly addressed/current speaker solely because they are rules.
    metadata = item.get('metadata') if isinstance(item.get('metadata'), dict) else {}
    item_type = str(item.get('type') or '')
    if str(item.get('scope') or '') == 'group' and (item_type in {'group_rule', 'rule'} or str(metadata.get('section') or '') == 'rules'):
        return SAME_GROUP_RULE_SCOPE_BONUS
    return 0.0

def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(x * x for x in b)) or 1.0
    return max(0.0, min(1.0, dot / (na * nb)))


def _lexical_overlap(query: str, content: str) -> float:
    q = set(_tokens(query))
    c = set(_tokens(content))
    if not q or not c:
        return 0.0
    return len(q & c) / max(1, len(q | c))


def _tokens(text: str) -> list[str]:
    import re
    return re.findall(r'[a-z0-9_]+|[\u4e00-\u9fff]', str(text or '').lower())[:160]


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
    return terms[:160]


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
    seen: set[tuple[str, str, str, str, tuple[str, ...]]] = set()
    for item in items:
        content = ' '.join(str(item.get('content') or '').lower().split())
        key = (content, str(item.get('subject_user_id') or ''), str(item.get('group_id') or ''), str(item.get('scope') or ''), tuple(sorted(item.get('subject_user_ids') or [])))
        if not content or key in seen:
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
        out.append({k: v for k, v in item.items() if k != 'embedding'})
        used = projected
        if len(out) >= top_k:
            break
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


def _public_query_plan(plan: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(plan, dict):
        return {}
    return {
        'schema_version': str(plan.get('schema_version') or ''),
        'rewrite_backend': str(plan.get('rewrite_backend') or ''),
        'llm_query_rewrite': dict(plan.get('llm_query_rewrite') or {}),
        'resolved_subject_user_ids': list(plan.get('resolved_subject_user_ids') or [])[:6],
        'subject_resolution_reasons': list(plan.get('subject_resolution_reasons') or [])[:8],
        'intent_terms': list(plan.get('intent_terms') or [])[:24],
        'context_terms': list(plan.get('context_terms') or [])[:24],
        'llm_intent_terms': list(plan.get('llm_intent_terms') or [])[:16],
        'llm_context_terms': list(plan.get('llm_context_terms') or [])[:16],
        'llm_recall_terms': list(plan.get('llm_recall_terms') or [])[:24],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description='Recall QQMA memory v2 L2 stable memory.')
    parser.add_argument('--user-id', default='')
    parser.add_argument('--group-id', default='')
    parser.add_argument('--query', required=True)
    parser.add_argument('--top-k', type=int, default=DEFAULT_TOP_K)
    parser.add_argument('--min-score', type=float, default=DEFAULT_MIN_SCORE)
    parser.add_argument('--prompt-budget-chars', type=int, default=DEFAULT_PROMPT_BUDGET_CHARS)
    parser.add_argument('--db-path', default='')
    parser.add_argument('--debug', action='store_true')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    started = time.time()
    if args.debug:
        print(json.dumps(debug_recall_l2_memory(
            user_id=args.user_id,
            group_id=args.group_id,
            query=args.query,
            top_k=args.top_k,
            min_score=args.min_score,
            prompt_budget_chars=args.prompt_budget_chars,
            db_path=Path(args.db_path) if args.db_path else None,
        ), ensure_ascii=False, indent=2))
        return 0
    items = recall_l2_memory(
        user_id=args.user_id,
        group_id=args.group_id,
        query=args.query,
        top_k=args.top_k,
        min_score=args.min_score,
        prompt_budget_chars=args.prompt_budget_chars,
        db_path=Path(args.db_path) if args.db_path else None,
    )
    if args.json:
        print(json.dumps({'ok': True, 'items': items, 'elapsed_ms': int((time.time() - started) * 1000)}, ensure_ascii=False, indent=2))
    else:
        print(render_l2_prompt(items, current_user_id=args.user_id, current_group_id=args.group_id))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
