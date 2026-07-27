from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Any

import numpy as np

from qq_agent_service.app.config_service import get_qqmanager_memory_root


SCHEMA_VERSION = 'memory_semantic_index_v2'
EMBEDDING_BACKEND = 'sqlite_numpy_tfidf_vector_v1'
VECTOR_MODEL = 'bounded_tfidf_dense_v1'
VECTOR_MAX_TERMS = 512
MAX_VECTOR_REBUILD_ENTRIES = 2000
MAX_INDEXED_ENTRIES_PER_SOURCE = 40
QUERY_SCAN_LIMIT = 160
HYBRID_RRF_K = 60
RERANK_MODEL = 'bounded_cross_feature_rerank_v1'
RERANK_CANDIDATE_MULTIPLIER = 4


def semantic_index_path() -> Path:
    return get_qqmanager_memory_root() / 'indexes' / 'memory_l2.sqlite3'


def _norm(text: str) -> str:
    return ' '.join(str(text or '').split()).lower()


def _tokens(text: str) -> list[str]:
    raw = _norm(text)
    tokens: list[str] = []
    current = ''
    for ch in raw:
        if '\u4e00' <= ch <= '\u9fff':
            if current:
                tokens.append(current)
                current = ''
            tokens.append(ch)
        elif ch.isalnum():
            current += ch
        else:
            if current:
                tokens.append(current)
                current = ''
    if current:
        tokens.append(current)
    merged = set(token for token in tokens if len(token) >= 2)
    compact = ''.join(token for token in tokens if len(token) == 1)
    for size in (2, 3, 4):
        for idx in range(0, max(0, len(compact) - size + 1)):
            merged.add(compact[idx:idx + size])
    return sorted(merged)


def _term_counts(text: str) -> Counter[str]:
    return Counter(_tokens(text))


def _dense_tfidf_vector(text: str, vocab: list[str], idf: dict[str, float]) -> list[float]:
    counts = _term_counts(text)
    if not counts or not vocab:
        return []
    values = np.array([float(counts.get(token, 0)) * float(idf.get(token, 1.0)) for token in vocab], dtype=np.float32)
    norm = float(np.linalg.norm(values))
    if norm <= 0.0:
        return [0.0] * len(vocab)
    values /= norm
    return values.round(6).astype(float).tolist()


def _cosine(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    return float(np.dot(np.asarray(left, dtype=np.float32), np.asarray(right, dtype=np.float32)))


def _lexical_score(query_tokens: list[str], text: str) -> float:
    if not query_tokens:
        return 0.0
    text_tokens = set(_tokens(text))
    if not text_tokens:
        return 0.0
    hits = sum(1 for token in query_tokens if token in text_tokens)
    return hits / max(1, len(set(query_tokens)))


def _rrf(rank: int) -> float:
    return 1.0 / (HYBRID_RRF_K + max(1, int(rank)))


def _coverage_score(query_tokens: list[str], text: str) -> float:
    unique_query = set(query_tokens)
    if not unique_query:
        return 0.0
    text_tokens = set(_tokens(text))
    if not text_tokens:
        return 0.0
    return len(unique_query & text_tokens) / max(1, len(unique_query))


def _density_score(query_tokens: list[str], text: str) -> float:
    if not query_tokens:
        return 0.0
    text_tokens = _tokens(text)
    if not text_tokens:
        return 0.0
    unique_query = set(query_tokens)
    hits = sum(1 for token in text_tokens if token in unique_query)
    return min(1.0, hits / max(1, min(len(text_tokens), len(unique_query))))


def _rerank_candidates(
    *,
    query_text: str,
    query_tokens: list[str],
    fused: dict[str, float],
    contracts: dict[str, dict[str, Any]],
    raw_scores: dict[str, dict[str, float]],
    top_k: int,
) -> list[dict[str, Any]]:
    """Second-stage bounded rerank over the first-stage hybrid shortlist."""
    first_stage_keys = sorted(fused, key=lambda key: fused[key], reverse=True)
    shortlist = first_stage_keys[:max(top_k, 1) * RERANK_CANDIDATE_MULTIPLIER]
    ranked: list[tuple[float, int, dict[str, Any]]] = []
    query_norm = _norm(query_text)
    for rank, key in enumerate(shortlist, start=1):
        item = dict(contracts[key])
        text = str(item.get('text') or '')
        vector_score = float(raw_scores.get(key, {}).get('vector', 0.0) or 0.0)
        lexical_score = float(raw_scores.get(key, {}).get('lexical', 0.0) or 0.0)
        coverage = _coverage_score(query_tokens, text)
        density = _density_score(query_tokens, text)
        exact_bonus = 0.08 if query_norm and query_norm in _norm(text) else 0.0
        brevity_penalty = min(0.06, max(0, len(text) - 180) / 3000.0)
        first_stage_score = float(fused.get(key, 0.0) or 0.0)
        rerank_score = (
            first_stage_score * 0.45
            + vector_score * 0.30
            + lexical_score * 0.14
            + coverage * 0.07
            + density * 0.04
            + exact_bonus
            - brevity_penalty
        )
        item['score'] = round(rerank_score, 4)
        item['first_stage_score'] = round(first_stage_score, 4)
        item['vector_score'] = round(vector_score, 4)
        item['lexical_score'] = round(lexical_score, 4)
        item['coverage_score'] = round(coverage, 4)
        item['density_score'] = round(density, 4)
        item['rerank_model'] = RERANK_MODEL
        item['rerank_reason'] = 'bounded_vector_lexical_cross_features'
        ranked.append((rerank_score, -rank, item))
    ranked.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [item for _, _, item in ranked[:max(0, int(top_k or 0))]]


def _meta_value(con: sqlite3.Connection, key: str) -> str:
    row = con.execute('SELECT value FROM meta WHERE key = ?', (key,)).fetchone()
    return str(row['value'] if row else '')


def _set_meta_value(con: sqlite3.Connection, key: str, value: Any) -> None:
    con.execute(
        'INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)',
        (key, json.dumps(value, ensure_ascii=False, separators=(',', ':')) if not isinstance(value, str) else value),
    )


def _meta_json(con: sqlite3.Connection, key: str, default: Any) -> Any:
    raw = _meta_value(con, key)
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _fit_vector_model(texts: list[str]) -> tuple[list[str], dict[str, float]]:
    docs = [_term_counts(text) for text in texts if _tokens(text)]
    if not docs:
        return [], {}
    doc_frequency: Counter[str] = Counter()
    corpus_frequency: Counter[str] = Counter()
    for counts in docs:
        doc_frequency.update(counts.keys())
        corpus_frequency.update(counts)
    terms = sorted(
        doc_frequency,
        key=lambda token: (-doc_frequency[token], -corpus_frequency[token], token),
    )[:VECTOR_MAX_TERMS]
    doc_count = len(docs)
    idf = {
        token: float(np.log((1.0 + doc_count) / (1.0 + doc_frequency[token])) + 1.0)
        for token in terms
    }
    return terms, idf


def _rebuild_vectors(con: sqlite3.Connection) -> dict[str, Any]:
    rows = con.execute(
        '''
        SELECT rowid, text
        FROM memory_entries
        ORDER BY updated_at_ms DESC
        LIMIT ?
        ''',
        (MAX_VECTOR_REBUILD_ENTRIES,),
    ).fetchall()
    texts = [str(row['text'] or '') for row in rows]
    vocab, idf = _fit_vector_model(texts)
    updated = 0
    for row in rows:
        vector = _dense_tfidf_vector(str(row['text'] or ''), vocab, idf)
        if not vector:
            continue
        con.execute(
            'UPDATE memory_entries SET vector_json = ? WHERE rowid = ?',
            (json.dumps(vector, separators=(',', ':')), int(row['rowid'])),
        )
        updated += 1
    _set_meta_value(con, 'schema_version', SCHEMA_VERSION)
    _set_meta_value(con, 'embedding_backend', EMBEDDING_BACKEND)
    _set_meta_value(con, 'vector_model', VECTOR_MODEL)
    _set_meta_value(con, 'vector_vocab', vocab)
    _set_meta_value(con, 'vector_idf', idf)
    _set_meta_value(con, 'vector_dims', str(len(vocab)))
    _set_meta_value(con, 'vector_rebuilt_at_ms', str(int(time.time() * 1000)))
    con.commit()
    return {'rebuilt_entries': updated, 'vector_dims': len(vocab), 'vocab_terms': len(vocab)}


def _ensure_vector_model(con: sqlite3.Connection) -> dict[str, Any]:
    model = _meta_value(con, 'vector_model')
    backend = _meta_value(con, 'embedding_backend')
    vocab = _meta_json(con, 'vector_vocab', [])
    if model != VECTOR_MODEL or backend != EMBEDDING_BACKEND or not isinstance(vocab, list):
        return _rebuild_vectors(con)
    empty_row = con.execute("SELECT 1 FROM memory_entries WHERE vector_json = '' LIMIT 1").fetchone()
    if empty_row:
        return _rebuild_vectors(con)
    return {'rebuilt_entries': 0, 'vector_dims': len(vocab), 'vocab_terms': len(vocab)}


def _connect(path: Path | None = None) -> sqlite3.Connection:
    db_path = path or semantic_index_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    con.execute(
        'CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)'
    )
    con.execute(
        '''
        CREATE TABLE IF NOT EXISTS memory_entries (
            source TEXT NOT NULL,
            scope_key TEXT NOT NULL,
            message_id TEXT NOT NULL,
            role TEXT NOT NULL,
            user_id TEXT NOT NULL,
            group_id TEXT NOT NULL,
            text TEXT NOT NULL,
            text_hash TEXT NOT NULL,
            vector_json TEXT NOT NULL,
            updated_at_ms INTEGER NOT NULL,
            PRIMARY KEY (source, scope_key, message_id, text_hash)
        )
        '''
    )
    _set_meta_value(con, 'schema_version', SCHEMA_VERSION)
    _set_meta_value(con, 'embedding_backend', EMBEDDING_BACKEND)
    return con


def _entry_id(source: str, entry: dict[str, Any]) -> str:
    text_hash = sha256(str(entry.get('text') or '').encode('utf-8')).hexdigest()[:16]
    return str(entry.get('message_id') or entry.get('inbound_message_id') or f'{source}:{text_hash}')


def _scope_key(source: str, user_id: str, group_id: str) -> str:
    return str(group_id or '') if source == 'group_recent_context' else f'private:{user_id}'


def upsert_recent_entries(
    *,
    user_id: str,
    group_id: str,
    user_recent_entries: list[dict[str, Any]],
    group_recent_entries: list[dict[str, Any]],
    path: Path | None = None,
) -> dict[str, Any]:
    con = _connect(path)
    indexed = 0
    skipped = 0
    now_ms = int(time.time() * 1000)
    try:
        sources = [
            ('user_recent_context', user_recent_entries[-MAX_INDEXED_ENTRIES_PER_SOURCE:]),
            ('group_recent_context', group_recent_entries[-MAX_INDEXED_ENTRIES_PER_SOURCE:] if str(group_id or '').strip() else []),
        ]
        for source, rows in sources:
            for raw in rows:
                if not isinstance(raw, dict):
                    skipped += 1
                    continue
                text = _norm(str(raw.get('text') or ''))
                if not text:
                    skipped += 1
                    continue
                source_user_id = str(raw.get('user_id') or user_id or '')[:64]
                source_group_id = str(raw.get('group_id') or group_id or '')[:64]
                if not _tokens(text):
                    skipped += 1
                    continue
                con.execute(
                    '''
                    INSERT OR REPLACE INTO memory_entries
                    (source, scope_key, message_id, role, user_id, group_id, text, text_hash, vector_json, updated_at_ms)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''',
                    (
                        source,
                        _scope_key(source, str(user_id or ''), str(group_id or '')),
                        _entry_id(source, raw),
                        str(raw.get('role') or '')[:20],
                        source_user_id,
                        source_group_id,
                        text[:320],
                        sha256(text.encode('utf-8')).hexdigest(),
                        '',
                        now_ms,
                    ),
                )
                indexed += 1
        con.commit()
        vector_rebuild = _rebuild_vectors(con)
        row = con.execute('SELECT COUNT(*) AS count FROM memory_entries').fetchone()
        return {
            'ok': True,
            'path': str(path or semantic_index_path()),
            'schema_version': SCHEMA_VERSION,
            'embedding_backend': EMBEDDING_BACKEND,
            'vector_model': VECTOR_MODEL,
            'indexed_entries': indexed,
            'skipped_entries': skipped,
            'stored_entries': int(row['count'] if row else 0),
            **vector_rebuild,
        }
    finally:
        con.close()


def query_topk(
    *,
    query_text: str,
    user_id: str,
    group_id: str,
    top_k: int,
    min_score: float,
    exclude_text: str = '',
    path: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    started = time.time()
    audit = {
        'owner': 'MemoryCoordinator',
        'source_layer': 'L2',
        'engine': EMBEDDING_BACKEND,
        'backend': 'sqlite_numpy_vector',
        'vector_model': VECTOR_MODEL,
        'index_path': str(path or semantic_index_path()),
        'top_k': max(0, int(top_k or 0)),
        'min_score': float(min_score),
        'query_token_count': len(_tokens(query_text)),
        'scanned_entries': 0,
        'eligible_candidates': 0,
        'injected_candidates': 0,
        'skipped_current_turn': 0,
        'resource_policy': 'hot_path_sqlite_topk_bounded',
    }
    con = _connect(path)
    try:
        model_status = _ensure_vector_model(con)
        vocab = _meta_json(con, 'vector_vocab', [])
        idf = _meta_json(con, 'vector_idf', {})
        query_vec = _dense_tfidf_vector(query_text, vocab if isinstance(vocab, list) else [], idf if isinstance(idf, dict) else {})
        audit.update(model_status)
        if not any(query_vec):
            audit['status'] = 'empty_query'
            return [], audit
        scope_keys = [f'private:{str(user_id or "")}']
        if str(group_id or '').strip():
            scope_keys.append(str(group_id))
        placeholders = ','.join('?' for _ in scope_keys)
        rows = con.execute(
            f'''
            SELECT source, message_id, role, user_id, group_id, text, vector_json
            FROM memory_entries
            WHERE scope_key IN ({placeholders})
            ORDER BY updated_at_ms DESC
            LIMIT ?
            ''',
            [*scope_keys, min(QUERY_SCAN_LIMIT, 120)],
        ).fetchall()
        current_norm = _norm(exclude_text)
        ranked: list[tuple[float, int, dict[str, Any]]] = []
        for idx, row in enumerate(rows):
            audit['scanned_entries'] += 1
            text = str(row['text'] or '')
            if current_norm and _norm(text) == current_norm:
                audit['skipped_current_turn'] += 1
                continue
            try:
                vec = json.loads(str(row['vector_json'] or '[]'))
            except Exception:
                continue
            score = _cosine(query_vec, [float(x) for x in vec])
            if score < min_score:
                continue
            audit['eligible_candidates'] += 1
            ranked.append((score, idx, {
                'source_layer': 'L2',
                'source': str(row['source'] or ''),
                'role': str(row['role'] or '')[:20],
                'user_id': str(row['user_id'] or '')[:40],
                'group_id': str(row['group_id'] or '')[:40],
                'message_id': str(row['message_id'] or '')[:80],
                'score': round(score, 4),
                'inject_policy': 'candidate_only',
                'inject_reason': 'sqlite_numpy_vector_topk',
                'text': text[:160],
            }))
        ranked.sort(key=lambda item: (item[0], -item[1]), reverse=True)
        results = [item for _, _, item in ranked[:max(0, int(top_k or 0))]]
        audit['injected_candidates'] = len(results)
        audit['status'] = 'ok'
        audit['latency_ms'] = int((time.time() - started) * 1000)
        return results, audit
    finally:
        con.close()


def query_hybrid_topk(
    *,
    query_text: str,
    user_id: str,
    group_id: str,
    top_k: int,
    min_score: float = 0.0,
    exclude_text: str = '',
    path: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    started = time.time()
    audit = {
        'owner': 'MemoryCoordinator',
        'source_layer': 'L2',
        'engine': EMBEDDING_BACKEND,
        'backend': 'sqlite_numpy_vector',
        'vector_model': VECTOR_MODEL,
        'retrieval_mode': 'hybrid_rrf',
        'rerank_model': RERANK_MODEL,
        'rerank_candidate_multiplier': RERANK_CANDIDATE_MULTIPLIER,
        'index_path': str(path or semantic_index_path()),
        'top_k': max(0, int(top_k or 0)),
        'min_score': float(min_score),
        'rrf_k': HYBRID_RRF_K,
        'query_token_count': len(_tokens(query_text)),
        'scanned_entries': 0,
        'eligible_candidates': 0,
        'injected_candidates': 0,
        'skipped_current_turn': 0,
        'resource_policy': 'hot_path_sqlite_hybrid_topk_bounded',
    }
    query_tokens = _tokens(query_text)
    con = _connect(path)
    try:
        model_status = _ensure_vector_model(con)
        vocab = _meta_json(con, 'vector_vocab', [])
        idf = _meta_json(con, 'vector_idf', {})
        query_vec = _dense_tfidf_vector(query_text, vocab if isinstance(vocab, list) else [], idf if isinstance(idf, dict) else {})
        audit.update(model_status)
        if not any(query_vec) and not query_tokens:
            audit['status'] = 'empty_query'
            return [], audit
        scope_keys = [f'private:{str(user_id or "")}']
        if str(group_id or '').strip():
            scope_keys.append(str(group_id))
        placeholders = ','.join('?' for _ in scope_keys)
        rows = con.execute(
            f'''
            SELECT source, message_id, role, user_id, group_id, text, vector_json
            FROM memory_entries
            WHERE scope_key IN ({placeholders})
            ORDER BY updated_at_ms DESC
            LIMIT ?
            ''',
            [*scope_keys, QUERY_SCAN_LIMIT],
        ).fetchall()
        current_norm = _norm(exclude_text)
        vector_ranked: list[tuple[str, float]] = []
        lexical_ranked: list[tuple[str, float]] = []
        contracts: dict[str, dict[str, Any]] = {}
        raw_scores: dict[str, dict[str, float]] = {}
        for idx, row in enumerate(rows):
            audit['scanned_entries'] += 1
            text = str(row['text'] or '')
            if current_norm and _norm(text) == current_norm:
                audit['skipped_current_turn'] += 1
                continue
            key = f'{row["source"]}:{row["message_id"]}:{sha256(text.encode("utf-8")).hexdigest()[:12]}'
            try:
                vec = json.loads(str(row['vector_json'] or '[]'))
            except Exception:
                vec = []
            vector_score = _cosine(query_vec, [float(x) for x in vec]) if vec else 0.0
            lexical_score = _lexical_score(query_tokens, text)
            if max(vector_score, lexical_score) < min_score:
                continue
            audit['eligible_candidates'] += 1
            raw_scores[key] = {'vector': vector_score, 'lexical': lexical_score}
            vector_ranked.append((key, vector_score))
            lexical_ranked.append((key, lexical_score))
            contracts[key] = {
                'source_layer': 'L2',
                'source': str(row['source'] or ''),
                'role': str(row['role'] or '')[:20],
                'user_id': str(row['user_id'] or '')[:40],
                'group_id': str(row['group_id'] or '')[:40],
                'message_id': str(row['message_id'] or '')[:80],
                'inject_policy': 'candidate_only',
                'inject_reason': 'sqlite_hybrid_rrf',
                'text': text[:160],
            }
        vector_ranked.sort(key=lambda item: item[1], reverse=True)
        lexical_ranked.sort(key=lambda item: item[1], reverse=True)
        fused: dict[str, float] = {}
        for ranking in (vector_ranked, lexical_ranked):
            for rank, (key, score) in enumerate(ranking, start=1):
                if score <= 0:
                    continue
                fused[key] = fused.get(key, 0.0) + _rrf(rank)
        results = _rerank_candidates(
            query_text=query_text,
            query_tokens=query_tokens,
            fused=fused,
            contracts=contracts,
            raw_scores=raw_scores,
            top_k=max(0, int(top_k or 0)),
        )
        audit['injected_candidates'] = len(results)
        audit['status'] = 'ok'
        audit['latency_ms'] = int((time.time() - started) * 1000)
        return results, audit
    finally:
        con.close()


def delete_entries(
    *,
    user_id: str = '',
    group_id: str = '',
    message_id: str = '',
    text_hash: str = '',
    path: Path | None = None,
) -> dict[str, Any]:
    con = _connect(path)
    clauses: list[str] = []
    params: list[str] = []
    if message_id:
        clauses.append('message_id = ?')
        params.append(str(message_id))
    if text_hash:
        clauses.append('text_hash = ?')
        params.append(str(text_hash))
    if user_id:
        clauses.append('user_id = ?')
        params.append(str(user_id))
    if group_id:
        clauses.append('group_id = ?')
        params.append(str(group_id))
    if not clauses:
        con.close()
        return {'ok': False, 'reason': 'missing_delete_selector', 'deleted': 0}
    try:
        cur = con.execute(f'DELETE FROM memory_entries WHERE {" AND ".join(clauses)}', params)
        con.commit()
        return {'ok': True, 'path': str(path or semantic_index_path()), 'deleted': int(cur.rowcount or 0)}
    finally:
        con.close()


def index_status(path: Path | None = None) -> dict[str, Any]:
    db_path = path or semantic_index_path()
    if not db_path.exists():
        return {'owner': 'MemoryCoordinator', 'source_layer': 'L2', 'status': 'not_ready', 'path': '', 'stored_entries': 0}
    con = _connect(path)
    try:
        row = con.execute('SELECT COUNT(*) AS count FROM memory_entries').fetchone()
        _ensure_vector_model(con)
        vocab = _meta_json(con, 'vector_vocab', [])
        return {
            'owner': 'MemoryCoordinator',
            'source_layer': 'L2',
            'status': 'ready',
            'path': str(db_path),
            'schema_version': SCHEMA_VERSION,
            'embedding_backend': EMBEDDING_BACKEND,
            'vector_model': VECTOR_MODEL,
            'vector_dims': len(vocab) if isinstance(vocab, list) else 0,
            'stored_entries': int(row['count'] if row else 0),
            'retrieval_modes': ['vector', 'hybrid_rrf', 'hybrid_rrf_rerank'],
            'rerank_model': RERANK_MODEL,
        }
    finally:
        con.close()
