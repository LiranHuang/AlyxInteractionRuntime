"""L3 user and group profile recall owned by the Memory plugin."""
from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from qq_agent_service.app.qqma_memory_v2.build_l2_memory import EMBEDDING_BACKEND, embed_text, embed_texts
from plugins.memory.recall_query_guard import should_skip_recall_query
from plugins.memory.recall_hybrid import lexical_relevance, rerank_and_admit
from qq_agent_service.app.qqma_memory_v2.build_l3_user_profile import (
    GROUP_SECTIONS,
    connect_l3_kg,
    SECTIONS,
    group_profile_path,
    group_profile_root,
    l3_kg_db_path,
    l3_kg_status,
    user_profile_path,
    user_profile_root,
)

DEFAULT_TOP_K = 6
DEFAULT_MIN_SCORE = 0.20
DEFAULT_PROMPT_BUDGET_CHARS = 1000
SEMANTIC_ONLY_MIN_SCORE = 0.45
KG_BFS_MAX_DEPTH = 2
KG_BFS_TIMEOUT_MS = 35
KG_BFS_MAX_SEED_NODES = 24
KG_BFS_MAX_NODES = 48
KG_BFS_MAX_EDGES = 96
KG_GRAPH_MIN_SCORE = 0.46
WEAK_RECALL_ANCHOR_TERMS = {
    'alyx', 'leonyellow', '主人', '群内', '功能', '服务', '系统', '记录',
    '这个', '那个', '什么', '怎么', '如何', '是否', '有没有', '一下',
    '问题', '相关', '资料', '知识', '内容', '不同', '回复', '当前',
}
INFORMATIVE_CJK_BIGRAM_ALLOW_TERMS = {
    '铁血', '信条', '通行', '赞助', '战团', '分团', '军团', '干部',
    '帕佬', '口袋', '训练', '训练家', '名单', '绑定', '权限', '规则',
    '禁言', '相册', '周报', '上传', '图片', '长图', '年龄', '中考',
}
KNOWLEDGE_RECALL_MARKERS = {
    '知识库', '资料库', '资料', '文档', '档案', '手册', '制度', '群规',
    '规则', '信条', '编年史', '教程', '攻略', '检索', '问答', '来源',
}
KNOWLEDGE_DOMAIN_TERMS = {
    '铁血', '信条', '通行', '赞助', '战团', '分团', '军团', '干部',
    '权限', '规则', '禁言', '相册', '周报', '训练家', '帕佬',
}
KNOWLEDGE_RUNTIME_DEBUG_TERMS = {
    '修好', '好了', '报错', '错误', '重启', 'reload', 'compact', 'session',
    'prompt', '注入', '召回', '逻辑', '方案', '代码', '测试', '继续',
    '现在', '当前', '上一轮', '为什么',
}
KNOWLEDGE_QUERY_STOP_TERMS = {
    'alyx', '问题', '无关', '完全', '这个', '那个', '什么', '怎么', '如何',
    '是否', '有没有', '没有', '相关', '资料', '知识', '记录', '当前',
    '一下', '关于', 'wotb',
}
NOISY_CJK_BIGRAM_CHARS = set('的了是在有没无不为问吗呢吧啊呀哦喵我你他她它这那哪什么和与及就都把被给从到里中上下个')
L3_DOCUMENT_EMBEDDING_CACHE_LIMIT = 2048
# Small semantic tie-breakers; L3 remains Nomic-only and cross-user candidates
# are retained. Group profiles carry subject_user_ids for this purpose.
CURRENT_SUBJECT_PROFILE_BONUS = 0.080
RESOLVED_SUBJECT_PROFILE_BONUS = 0.055
GROUP_RULE_PROFILE_BONUS = 0.015
_L3_DOCUMENT_EMBEDDING_CACHE: dict[str, list[float]] = {}


def recall_l3_user_profile(
    *,
    user_id: str | None,
    query: str,
    top_k: int = DEFAULT_TOP_K,
    min_score: float = DEFAULT_MIN_SCORE,
    prompt_budget_chars: int = DEFAULT_PROMPT_BUDGET_CHARS,
    profile_root: Path | None = None,
    seed_l2_items: list[dict[str, Any]] | None = None,
    kg_db_path: Path | None = None,
    resolved_subject_user_ids: list[str] | None = None,
    diagnostics: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    uid = _safe_id(user_id)
    q = ' '.join(str(query or '').split())
    if not uid or not q or should_skip_recall_query(q):
        return []
    profile_root_path = profile_root or user_profile_root()
    kg_path = kg_db_path if kg_db_path is not None else (None if profile_root is not None else l3_kg_db_path())
    path = user_profile_path(uid, root=profile_root_path)
    profile = _read_profile(path, user_id=uid) if path.exists() else {}
    items = _flatten_profile_items(profile) if profile else []
    try:
        query_vec = embed_text(q)
        item_vectors = _document_vectors(items)
    except Exception:
        query_vec = []
        item_vectors = [[] for _ in items]
    del seed_l2_items, kg_path
    scored: list[dict[str, Any]] = []
    for item, item_vec in zip(items, item_vectors):
        score, recall_path = _score_item(item, query=q, query_vec=query_vec, document_vec=item_vec)
        item['score'] = round(score, 4)
        item['rank_score'] = round(min(1.0, score + _profile_scope_priority(item, current_user_id=uid, resolved_subject_user_ids=resolved_subject_user_ids)), 4)
        item['source'] = 'recall_l3_user_profile'
        item['recall_path'] = recall_path
        scored.append(item)
    scored = _hybrid_profile_admission(q, scored, min_score=min_score, diagnostics=diagnostics, anchor_subjects=[uid])
    returned = _trim_budget(_dedupe(scored), top_k=max(1, int(top_k or DEFAULT_TOP_K)), prompt_budget_chars=max(200, int(prompt_budget_chars or DEFAULT_PROMPT_BUDGET_CHARS)))
    return returned


def debug_recall_l3_profile(
    *,
    user_id: str | None = None,
    group_id: str | None = None,
    query: str,
    top_k: int = DEFAULT_TOP_K,
    min_score: float = DEFAULT_MIN_SCORE,
    prompt_budget_chars: int = DEFAULT_PROMPT_BUDGET_CHARS,
    profile_root: Path | None = None,
    kg_db_path: Path | None = None,
) -> dict[str, Any]:
    started = time.time()
    decisions: list[dict[str, Any]] = []
    if group_id:
        items = recall_l3_group_profile(
            group_id=group_id,
            query=query,
            top_k=top_k,
            min_score=min_score,
            prompt_budget_chars=prompt_budget_chars,
            profile_root=profile_root,
            kg_db_path=kg_db_path,
            diagnostics=decisions,
        )
        profile = _read_group_profile(group_profile_path(_safe_id(group_id), root=profile_root or group_profile_root()), group_id=_safe_id(group_id))
        layer = 'L3_group_profile'
    else:
        if not _safe_id(user_id):
            return {'ok': False, 'error': 'user_id_or_group_id_required'}
        items = recall_l3_user_profile(
            user_id=user_id,
            query=query,
            top_k=top_k,
            min_score=min_score,
            prompt_budget_chars=prompt_budget_chars,
            profile_root=profile_root,
            kg_db_path=kg_db_path,
            diagnostics=decisions,
        )
        profile = _read_profile(user_profile_path(_safe_id(user_id), root=profile_root or user_profile_root()), user_id=_safe_id(user_id))
        layer = 'L3_user_profile'
    return {
        'ok': True,
        'layer': layer,
        'query': ' '.join(str(query or '').split()),
        'user_id': _safe_id(user_id),
        'group_id': _safe_id(group_id),
        'profile_counts': _profile_counts(profile),
        'embedding_backend': EMBEDDING_BACKEND,
        'l3_kg': l3_kg_status(kg_path=kg_db_path),
        'returned_count': len(items),
        'admission_decisions': decisions,
        'top_k': max(1, int(top_k or DEFAULT_TOP_K)),
        'min_score': float(min_score),
        'prompt_budget_chars': int(prompt_budget_chars),
        'elapsed_ms': int((time.time() - started) * 1000),
        'items': items,
    }


def recall_l3_group_profile(
    *,
    group_id: str | None,
    query: str,
    top_k: int = 4,
    min_score: float = DEFAULT_MIN_SCORE,
    prompt_budget_chars: int = 800,
    profile_root: Path | None = None,
    seed_l2_items: list[dict[str, Any]] | None = None,
    kg_db_path: Path | None = None,
    current_user_id: str | None = None,
    resolved_subject_user_ids: list[str] | None = None,
    diagnostics: list[dict[str, Any]] | None = None,
    subject_match_mode: str = '',
) -> list[dict[str, Any]]:
    gid = _safe_id(group_id)
    q = ' '.join(str(query or '').split())
    if not gid or not q or should_skip_recall_query(q):
        return []
    profile_root_path = profile_root or group_profile_root()
    kg_path = kg_db_path if kg_db_path is not None else (None if profile_root is not None else l3_kg_db_path())
    path = group_profile_path(gid, root=profile_root_path)
    profile = _read_group_profile(path, group_id=gid) if path.exists() else {}
    items = _flatten_group_profile_items(profile) if profile else []
    resolved = {_safe_id(value) for value in resolved_subject_user_ids or [] if _safe_id(value)}
    if resolved:
        retained = []
        for item in items:
            endpoints = {str(value) for value in item.get('subject_user_ids') or []}
            matches = endpoints.issubset(resolved) if subject_match_mode == 'tick_batch' else resolved.issubset(endpoints)
            if str(item.get('type') or '') == 'relationships' and (not endpoints or not matches):
                if diagnostics is not None:
                    diagnostics.append({'id': str(item.get('id') or ''), 'decision': 'rejected', 'reason': 'relation_subject_mismatch', 'score': None})
                continue
            retained.append(item)
        items = retained
    try:
        query_vec = embed_text(q)
        item_vectors = _document_vectors(items)
    except Exception:
        query_vec = []
        item_vectors = [[] for _ in items]
    del seed_l2_items, kg_path
    scored: list[dict[str, Any]] = []
    for item, item_vec in zip(items, item_vectors):
        score, recall_path = _score_item(item, query=q, query_vec=query_vec, document_vec=item_vec)
        item['score'] = round(score, 4)
        item['rank_score'] = round(min(1.0, score + _profile_scope_priority(item, current_user_id=current_user_id, resolved_subject_user_ids=resolved_subject_user_ids)), 4)
        item['source'] = 'recall_l3_group_profile'
        item['recall_path'] = recall_path
        scored.append(item)
    scored = _hybrid_profile_admission(q, scored, min_score=min_score, diagnostics=diagnostics, anchor_subjects=list(resolved))
    returned = _trim_budget(_dedupe(scored), top_k=max(1, int(top_k or 4)), prompt_budget_chars=max(200, int(prompt_budget_chars or 800)))
    return returned


def _hybrid_profile_admission(query: str, items: list[dict[str, Any]], *, min_score: float, diagnostics: list[dict[str, Any]] | None = None, anchor_subjects: list[str] | None = None) -> list[dict[str, Any]]:
    """Union semantic and lexical profile candidates before shared admission."""
    semantic = sorted(items, key=lambda x: float(x.get('score') or 0.0), reverse=True)[:24]
    lexical = sorted(items, key=lambda x: lexical_relevance(query, str(x.get('text') or '')), reverse=True)[:24]
    candidates: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in [*semantic, *lexical]:
        marker = id(item)
        if marker not in seen:
            seen.add(marker)
            candidates.append(item)
    return rerank_and_admit(query, candidates, min_score=min_score, diagnostics=diagnostics, anchor_subjects=anchor_subjects)


def inspect_l3_profile(
    *,
    user_id: str | None = None,
    group_id: str | None = None,
    profile_root: Path | None = None,
) -> dict[str, Any]:
    gid = _safe_id(group_id)
    uid = _safe_id(user_id)
    if gid:
        path = group_profile_path(gid, root=profile_root or group_profile_root())
        profile = _read_group_profile(path, group_id=gid)
        sections = GROUP_SECTIONS
    elif uid:
        path = user_profile_path(uid, root=profile_root or user_profile_root())
        profile = _read_profile(path, user_id=uid)
        sections = SECTIONS
    else:
        return {'ok': False, 'error': 'user_id_or_group_id_required'}
    return {
        'ok': bool(profile),
        'path': str(path),
        'schema_version': str(profile.get('schema_version') or ''),
        'user_id': str(profile.get('user_id') or ''),
        'group_id': str(profile.get('group_id') or ''),
        'status': str(profile.get('status') or ''),
        'confidence': _safe_float(profile.get('confidence')),
        'counts': {section: len(profile.get(section) or []) if isinstance(profile.get(section), list) else 0 for section in sections},
        'evidence': profile.get('evidence') if isinstance(profile.get('evidence'), dict) else {},
        'updated_at': str(profile.get('updated_at') or ''),
    }


def render_l3_prompt(items: list[dict[str, Any]]) -> str:
    lines = ['【L3候选调试】']
    if not items:
        lines.append('- 无')
        return '\n'.join(lines)
    for item in items:
        meta = '; '.join(part for part in (
            f"user_name={item.get('user_name')}" if item.get('user_name') else '',
            f"type={item.get('type')}" if item.get('type') else '',
            f"confidence={float(item.get('confidence') or 0.0):.2f}",
            f"score={float(item.get('score') or 0.0):.2f}",
        ) if part)
        lines.append(f"- {meta}: {str(item.get('text') or '').strip()}")
    return '\n'.join(lines)


def _read_profile(path: Path, *, user_id: str) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    if str(data.get('user_id') or '') != user_id:
        return {}
    return data


def _read_group_profile(path: Path, *, group_id: str) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    if str(data.get('group_id') or '') != group_id:
        return {}
    return data


def _flatten_profile_items(profile: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    profile_user_id = _safe_id(profile.get('user_id'))
    for section in SECTIONS:
        raw_items = profile.get(section)
        if not isinstance(raw_items, list):
            continue
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            if str(raw.get('status') or 'active') != 'active':
                continue
            text = ' '.join(str(raw.get('text') or '').split())
            if not text:
                continue
            evidence_l2_ids = _json_list(raw.get('evidence_l2_ids'))
            if not evidence_l2_ids:
                continue
            confidence = max(0.0, min(1.0, _safe_float(raw.get('confidence'))))
            out.append({
                'id': str(raw.get('id') or ''),
                'type': section,
                'text': text[:220],
                'confidence': confidence,
                'updated_at': str(raw.get('updated_at') or ''),
                'evidence_l2_ids': evidence_l2_ids[:12],
                'entity_terms': _anchor_terms(text),
                'migration_source': str(raw.get('migration_source') or ''),
                'subject_type': 'user',
                'subject_user_id': profile_user_id,
                'profile_user_id': profile_user_id,
                'source_schema_version': str(profile.get('schema_version') or ''),
            })
    return out


def _flatten_group_profile_items(profile: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for section in GROUP_SECTIONS:
        raw_items = profile.get(section)
        if not isinstance(raw_items, list):
            continue
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            if str(raw.get('status') or 'active') != 'active':
                continue
            text = ' '.join(str(raw.get('text') or '').split())
            if not text:
                continue
            evidence_l2_ids = _json_list(raw.get('evidence_l2_ids'))
            if not evidence_l2_ids:
                continue
            confidence = max(0.0, min(1.0, _safe_float(raw.get('confidence'))))
            out.append({
                'id': str(raw.get('id') or ''),
                'type': section,
                'text': text[:220],
                'confidence': confidence,
                'updated_at': str(raw.get('updated_at') or ''),
                'evidence_l2_ids': evidence_l2_ids[:12],
                'entity_terms': _anchor_terms(text),
                'subject_user_ids': _json_list(raw.get('subject_user_ids'))[:12],
                'subject_type': 'group',
                'profile_group_id': str(profile.get('group_id') or ''),
                'group_id': str(profile.get('group_id') or ''),
                'source_schema_version': str(profile.get('schema_version') or ''),
            })
    return out


def _profile_counts(profile: dict[str, Any]) -> dict[str, int]:
    sections = GROUP_SECTIONS if profile.get('group_id') else SECTIONS
    return {section: len(profile.get(section) or []) if isinstance(profile.get(section), list) else 0 for section in sections}


def _document_vectors(items: list[dict[str, Any]]) -> list[list[float]]:
    texts = [str(item.get('text') or '') for item in items]
    missing = [text for text in dict.fromkeys(texts) if text and text not in _L3_DOCUMENT_EMBEDDING_CACHE]
    if missing:
        vectors = embed_texts(missing)
        for text, vector in zip(missing, vectors):
            if len(_L3_DOCUMENT_EMBEDDING_CACHE) >= L3_DOCUMENT_EMBEDDING_CACHE_LIMIT:
                _L3_DOCUMENT_EMBEDDING_CACHE.pop(next(iter(_L3_DOCUMENT_EMBEDDING_CACHE)))
            _L3_DOCUMENT_EMBEDDING_CACHE[text] = list(vector)
    return [list(_L3_DOCUMENT_EMBEDDING_CACHE.get(text) or []) for text in texts]


def _profile_scope_priority(item: dict[str, Any], *, current_user_id: str | None, resolved_subject_user_ids: list[str] | None) -> float:
    subjects = {str(value).strip() for value in (item.get('subject_user_ids') or []) if str(value).strip()}
    current = str(current_user_id or '').strip()
    resolved = {str(value).strip() for value in (resolved_subject_user_ids or []) if str(value).strip()}
    if current and current in subjects:
        return CURRENT_SUBJECT_PROFILE_BONUS
    if subjects & resolved:
        return RESOLVED_SUBJECT_PROFILE_BONUS
    if str(item.get('type') or '') == 'rules':
        return GROUP_RULE_PROFILE_BONUS
    return 0.0


def _score_item(item: dict[str, Any], *, query: str, query_vec: list[float], document_vec: list[float], expansion: dict[str, Any] | None = None) -> tuple[float, str]:
    """L3 ranking is cosine similarity from the same configured L2 model."""
    del item, query, expansion
    return _cosine(query_vec, document_vec), 'profile_direct'


def _has_recall_anchor(
    query: str,
    content: str,
    *,
    score: float,
    item: dict[str, Any] | None = None,
    expansion: dict[str, Any] | None = None,
) -> bool:
    if score >= SEMANTIC_ONLY_MIN_SCORE:
        return True
    if bool(_informative_anchor_terms(query) & _informative_anchor_terms(content)):
        return True
    if not item or not expansion:
        return False
    if set(_json_list(item.get('evidence_l2_ids'))) & set(expansion.get('l2_ids') or []):
        return True
    # A KG entity may link to many profile items for the same subject. That link
    # can boost a score, but it must not be the only content anchor; otherwise a
    # broad entity/person expansion drags unrelated profile facts into L3.
    return bool(_informative_terms(_json_list(item.get('entity_terms'))) & _informative_terms(expansion.get('terms') or []))


def _l2_seed_expansion(seed_l2_items: list[dict[str, Any]] | None) -> dict[str, Any]:
    if not isinstance(seed_l2_items, list):
        return {'l2_ids': [], 'terms': []}
    l2_ids: list[str] = []
    terms: list[str] = []
    for item in seed_l2_items[:12]:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get('id') or '').strip()
        if item_id:
            l2_ids.append(item_id)
        terms.extend(
            term for term in _anchor_terms(str(item.get('content') or item.get('text') or ''))
            if not str(term or '').strip().isdigit()
        )
    return {'l2_ids': _dedupe_strings(l2_ids)[:24], 'terms': _dedupe_strings(terms)[:120], 'profile_item_ids': [], 'kg_node_ids': []}


def _kg_expansion(
    *,
    subject_type: str,
    subject_id: str,
    query: str,
    seed_l2_items: list[dict[str, Any]] | None,
    kg_db_path: Path | None,
) -> dict[str, Any]:
    path = kg_db_path
    if path is None or not path.exists():
        return _empty_kg_expansion('sqlite_kg_missing')
    con = connect_l3_kg(path)
    try:
        profile_item_ids: list[str] = []
        terms: list[str] = []
        l2_ids = _dedupe_strings([str(item.get('id') or '') for item in (seed_l2_items or []) if isinstance(item, dict)])[:24]
        seed_node_ids: list[str] = []
        for l2_id in l2_ids:
            item_rows = con.execute(
                '''
                SELECT item.profile_item_id AS profile_item_id, item.id AS item_node_id
                FROM edges AS e
                JOIN nodes AS item ON item.id = e.source_id
                WHERE e.target_id = ? AND e.edge_type = 'profile_item_evidence_l2'
                  AND item.node_type = 'profile_item'
                  AND item.subject_type = ?
                  AND (? = '' OR item.user_id = ? OR item.group_id = ?)
                LIMIT 24
                ''',
                (_kg_l2_node_id(l2_id), subject_type, subject_id, subject_id, subject_id),
            ).fetchall()
            for row in item_rows:
                profile_item_ids.append(str(row['profile_item_id'] or ''))
                seed_node_ids.append(str(row['item_node_id'] or ''))
            seed_rows = con.execute(
                '''
                SELECT id, name, text, terms_json
                FROM nodes
                WHERE status = 'active'
                  AND evidence_l2_json LIKE ?
                  AND subject_type = ?
                  AND (? = '' OR user_id = ? OR group_id = ?)
                LIMIT 16
                ''',
                (f'%"{l2_id}"%', subject_type, subject_id, subject_id, subject_id),
            ).fetchall()
            for row in seed_rows:
                seed_node_ids.append(str(row['id'] or ''))
                terms.append(str(row['name'] or ''))
                terms.append(str(row['text'] or ''))
                terms.extend(_json_list(row['terms_json']))
        for term in sorted(_informative_anchor_terms(query))[:40]:
            if len(term) < 2:
                continue
            entity_rows = con.execute(
                '''
                SELECT id, name, terms_json
                FROM nodes
                WHERE node_type NOT IN (
                    'profile_item', 'l2_item', 'l2_evidence', 'subject_user', 'subject_group',
                    'knowledge_doc', 'knowledge_chunk'
                )
                  AND status = 'active'
                  AND subject_type = ?
                  AND (? = '' OR user_id = ? OR group_id = ?)
                  AND (name = ? OR name LIKE ? OR terms_json LIKE ?)
                LIMIT 16
                ''',
                (subject_type, subject_id, subject_id, subject_id, term, f'%{term}%', f'%"{term}"%'),
            ).fetchall()
            for entity in entity_rows:
                entity_id = str(entity['id'] or '')
                seed_node_ids.append(entity_id)
                terms.append(str(entity['name'] or ''))
                terms.extend(_json_list(entity['terms_json']))
                linked = con.execute(
                    '''
                    SELECT item.profile_item_id AS profile_item_id, item.id AS item_node_id
                    FROM edges AS e
                    JOIN nodes AS item ON item.id = e.target_id
                    WHERE e.source_id = ? AND e.edge_type = 'entity_mentions_profile_item'
                      AND item.node_type = 'profile_item'
                    LIMIT 24
                    ''',
                    (entity_id,),
                ).fetchall()
                for row in linked:
                    profile_item_ids.append(str(row['profile_item_id'] or ''))
                    seed_node_ids.append(str(row['item_node_id'] or ''))
        query_anchor_terms = set(sorted(_informative_anchor_terms(query))[:80])
        bfs = _kg_bfs_expand(
            con,
            subject_type=subject_type,
            subject_id=subject_id,
            seed_node_ids=_dedupe_strings(seed_node_ids)[:KG_BFS_MAX_SEED_NODES],
            query_terms=query_anchor_terms,
        )
        node_scores = bfs.get('node_scores') if isinstance(bfs.get('node_scores'), dict) else {}
        for row in bfs.get('nodes') or []:
            node_id = str(row.get('id') or '')
            path_score = float(node_scores.get(node_id) or 0.0)
            row_terms = set(_anchor_terms(' '.join((
                str(row.get('name') or ''),
                str(row.get('text') or ''),
                ' '.join(_json_list(row.get('terms_json'))),
            ))))
            evidence_overlap = bool(set(_json_list(row.get('evidence_l2_json'))) & set(l2_ids))
            # A shared L2 evidence id or BFS path proves provenance, not query
            # relevance. Only query-overlapping graph rows may expand recall.
            if query_anchor_terms and not (row_terms & query_anchor_terms):
                continue
            terms.append(str(row.get('name') or ''))
            terms.append(str(row.get('text') or ''))
            terms.extend(_json_list(row.get('terms_json')))
            profile_item_id = str(row.get('profile_item_id') or '')
            if profile_item_id:
                profile_item_ids.append(profile_item_id)
        return {
            'l2_ids': l2_ids,
            'terms': _dedupe_strings(terms)[:120],
            'profile_item_ids': _dedupe_strings(profile_item_ids)[:80],
            'kg_node_ids': _dedupe_strings([str(row.get('id') or '') for row in bfs.get('nodes') or []])[:120],
            'kg_node_scores': {str(key): float(value) for key, value in node_scores.items()},
            'kg_edges': bfs.get('edges') or [],
            'kg_bfs': bfs.get('debug') or {},
            'source': 'sqlite_kg',
        }
    except Exception:
        return _empty_kg_expansion('sqlite_kg_error')
    finally:
        con.close()


def _empty_kg_expansion(source: str) -> dict[str, Any]:
    return {
        'l2_ids': [],
        'terms': [],
        'profile_item_ids': [],
        'kg_node_ids': [],
        'kg_node_scores': {},
        'kg_edges': [],
        'kg_bfs': {'source': source, 'depth': 0, 'nodes_seen': 0, 'edges_seen': 0},
        'source': source,
    }


def _kg_bfs_expand(
    con: sqlite3.Connection,
    *,
    subject_type: str,
    subject_id: str,
    seed_node_ids: list[str],
    query_terms: set[str],
) -> dict[str, Any]:
    started = time.monotonic()
    queue: list[tuple[str, int, float]] = [(node_id, 0, 1.0) for node_id in seed_node_ids if node_id]
    seen: set[str] = set()
    node_rows: dict[str, dict[str, Any]] = {}
    node_scores: dict[str, float] = {}
    edges: list[dict[str, str]] = []
    timeout = False
    while queue and len(seen) < KG_BFS_MAX_NODES:
        if (time.monotonic() - started) * 1000 > KG_BFS_TIMEOUT_MS:
            timeout = True
            break
        node_id, depth, path_score = queue.pop(0)
        if not node_id or node_id in seen:
            continue
        row = con.execute(
            '''
            SELECT id, node_type, name, text, confidence, updated_at, evidence_l2_json,
                   terms_json, aliases_json, properties_json, profile_item_id
            FROM nodes
            WHERE id = ? AND status = 'active'
              AND subject_type = ?
              AND (? = '' OR user_id = ? OR group_id = ?)
            ''',
            (node_id, subject_type, subject_id, subject_id, subject_id),
        ).fetchone()
        if row is None:
            continue
        seen.add(node_id)
        node_rows[node_id] = {key: row[key] for key in row.keys()}
        node_scores[node_id] = max(float(node_scores.get(node_id) or 0.0), float(path_score))
        if depth >= KG_BFS_MAX_DEPTH:
            continue
        edge_rows = con.execute(
            '''
            SELECT source_id, target_id, edge_type, confidence, evidence_l2_json
            FROM edges
            WHERE source_id = ? OR target_id = ?
            LIMIT 64
            ''',
            (node_id, node_id),
        ).fetchall()
        for edge in edge_rows:
            if len(edges) >= KG_BFS_MAX_EDGES:
                break
            source_id = str(edge['source_id'] or '')
            target_id = str(edge['target_id'] or '')
            neighbor = target_id if source_id == node_id else source_id
            if not neighbor or neighbor in seen:
                continue
            edge_type = str(edge['edge_type'] or '')
            if not _kg_bfs_edge_allowed(edge_type):
                continue
            edges.append({
                'source_id': source_id,
                'target_id': target_id,
                'edge_type': edge_type,
                'confidence': str(edge['confidence'] or ''),
                'evidence_l2_json': str(edge['evidence_l2_json'] or '[]'),
            })
            if _kg_bfs_neighbor_allowed(con, node_id=neighbor, subject_type=subject_type, subject_id=subject_id, query_terms=query_terms):
                edge_confidence = max(0.0, min(1.0, _safe_float(edge['confidence'])))
                next_score = float(path_score) * _kg_bfs_edge_weight(edge_type) * (edge_confidence or 0.5)
                queue.append((neighbor, depth + 1, next_score))
    return {
        'nodes': list(node_rows.values()),
        'node_scores': node_scores,
        'edges': edges,
        'debug': {
            'source': 'bounded_bfs',
            'depth': KG_BFS_MAX_DEPTH,
            'timeout_ms': KG_BFS_TIMEOUT_MS,
            'timed_out': timeout,
            'nodes_seen': len(node_rows),
            'edges_seen': len(edges),
            'max_nodes': KG_BFS_MAX_NODES,
            'max_edges': KG_BFS_MAX_EDGES,
        },
    }


def _kg_bfs_edge_weight(edge_type: str) -> float:
    return {
        'LEADS_TO': 0.70,
        'SUPPORTS': 0.68,
        'CONTRADICTS': 0.66,
        'HAS_GOAL': 0.64,
        'HAS_PREFERENCE': 0.62,
        'HAS_BELIEF': 0.60,
        'HAS_SKILL': 0.58,
        'HAS_TRAIT': 0.56,
        'PART_OF': 0.54,
        'KNOWS': 0.52,
        'RELATED_TO': 0.50,
        'PARTICIPATED_IN': 0.48,
        'LOCATED_AT': 0.46,
        'HAPPENED_AT': 0.46,
        'entity_mentions_profile_item': 0.40,
        'profile_item_evidence_l2': 0.36,
        'l2_item_seeds_graph_node': 0.34,
    }.get(str(edge_type or ''), 0.30)


def _kg_bfs_edge_allowed(edge_type: str) -> bool:
    blocked_prefixes = ('l2_item_',)
    if any(edge_type.startswith(prefix) for prefix in blocked_prefixes):
        return edge_type in {'l2_item_evidence_l2', 'l2_item_seeds_graph_node'}
    return edge_type in {
        'entity_mentions_profile_item',
        'profile_item_evidence_l2',
        'l2_item_seeds_graph_node',
        'HAS_PREFERENCE',
        'HAS_SKILL',
        'HAS_TRAIT',
        'HAS_GOAL',
        'HAS_BELIEF',
        'KNOWS',
        'PARTICIPATED_IN',
        'LOCATED_AT',
        'HAPPENED_AT',
        'PART_OF',
        'LEADS_TO',
        'CONTRADICTS',
        'SUPPORTS',
        'RELATED_TO',
    }


def _kg_bfs_neighbor_allowed(
    con: sqlite3.Connection,
    *,
    node_id: str,
    subject_type: str,
    subject_id: str,
    query_terms: set[str],
) -> bool:
    row = con.execute(
        '''
        SELECT node_type, name, text, terms_json
        FROM nodes
        WHERE id = ? AND status = 'active'
          AND subject_type = ?
          AND (? = '' OR user_id = ? OR group_id = ?)
        ''',
        (node_id, subject_type, subject_id, subject_id, subject_id),
    ).fetchone()
    if row is None:
        return False
    node_type = str(row['node_type'] or '')
    if node_type in {'l2_evidence', 'legacy_evidence'}:
        return False
    if node_type in {'profile_item', 'entity', 'l2_item'}:
        return True
    if node_type in {'Person', 'Preference', 'Skill', 'Trait', 'Goal', 'Belief', 'Event', 'Concept', 'Location', 'Item', 'Topic', 'Group'}:
        return True
    if not query_terms:
        return True
    content_terms = set(_anchor_terms(' '.join((str(row['name'] or ''), str(row['text'] or ''), ' '.join(_json_list(row['terms_json']))))))
    return bool(content_terms & query_terms)


def _kg_graph_items(
    *,
    subject_type: str,
    subject_id: str,
    query: str,
    expansion: dict[str, Any],
    kg_db_path: Path | None,
) -> list[dict[str, Any]]:
    path = kg_db_path
    if path is None or not path.exists():
        return []
    l2_ids = set(_json_list((expansion or {}).get('l2_ids')))
    query_terms = set(_informative_anchor_terms(query))
    expansion_terms = set(_informative_terms(_json_list((expansion or {}).get('terms'))))
    terms = query_terms | expansion_terms
    bfs_node_ids = _json_list((expansion or {}).get('kg_node_ids'))[:80]
    bfs_node_scores = (expansion or {}).get('kg_node_scores') if isinstance((expansion or {}).get('kg_node_scores'), dict) else {}
    if not l2_ids and not terms and not bfs_node_ids:
        return []
    con = connect_l3_kg(path)
    try:
        rows: list[sqlite3.Row] = []
        for node_id in bfs_node_ids:
            rows.extend(con.execute(
                '''
                SELECT id, node_type, name, text, confidence, updated_at, evidence_l2_json, terms_json, aliases_json, properties_json
                FROM nodes
                WHERE id = ?
                  AND status = 'active'
                  AND node_type IN ('Person','Preference','Skill','Trait','Goal','Belief','Event','Concept','Location','Item','Topic','Group','profile_item')
                  AND subject_type = ?
                  AND (? = '' OR user_id = ? OR group_id = ?)
                LIMIT 1
                ''',
                (node_id, subject_type, subject_id, subject_id, subject_id),
            ).fetchall())
        for l2_id in list(l2_ids)[:12]:
            rows.extend(con.execute(
                '''
                SELECT id, node_type, name, text, confidence, updated_at, evidence_l2_json, terms_json, aliases_json, properties_json
                FROM nodes
                WHERE status = 'active'
                  AND node_type IN ('Person','Preference','Skill','Trait','Goal','Belief','Event','Concept','Location','Item','Topic','Group')
                  AND evidence_l2_json LIKE ?
                  AND subject_type = ?
                  AND (? = '' OR user_id = ? OR group_id = ?)
                LIMIT 16
                ''',
                (f'%"{l2_id}"%', subject_type, subject_id, subject_id, subject_id),
            ).fetchall())
        for term in list(terms)[:30]:
            if len(term) < 2:
                continue
            rows.extend(con.execute(
                '''
                SELECT id, node_type, name, text, confidence, updated_at, evidence_l2_json, terms_json, aliases_json, properties_json
                FROM nodes
                WHERE status = 'active'
                  AND node_type IN ('Person','Preference','Skill','Trait','Goal','Belief','Event','Concept','Location','Item','Topic','Group')
                  AND subject_type = ?
                  AND (? = '' OR user_id = ? OR group_id = ?)
                  AND (name LIKE ? OR text LIKE ? OR terms_json LIKE ?)
                LIMIT 8
                ''',
                (subject_type, subject_id, subject_id, subject_id, f'%{term}%', f'%{term}%', f'%"{term}"%'),
            ).fetchall())
    except Exception:
        return []
    finally:
        con.close()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        node_id = str(row['id'] or '')
        if not node_id or node_id in seen:
            continue
        seen.add(node_id)
        text = ' '.join(str(row['text'] or row['name'] or '').split())
        if not text:
            continue
        evidence = _json_list(row['evidence_l2_json'])[:12]
        if str(row['node_type'] or '') == 'profile_item' and not evidence:
            continue
        node_terms = set(_informative_anchor_terms(' '.join((text, str(row['name'] or ''), ' '.join(_json_list(row['terms_json']))))))
        term_overlap = bool(node_terms & terms)
        direct_query_overlap = bool(node_terms & query_terms)
        l2_overlap = bool(set(evidence) & l2_ids)
        bfs_overlap = node_id in set(bfs_node_ids)
        bfs_path_score = max(0.0, min(1.0, _safe_float(bfs_node_scores.get(node_id))))
        strong_bfs_path = bool(bfs_overlap and bfs_path_score >= 0.25)
        # Topology is only a tie-breaker for textually/semantically relevant
        # candidates. A subject-wide graph path must not manufacture recall.
        if not direct_query_overlap and not term_overlap:
            continue
        score = (
            (0.58 if direct_query_overlap else 0.46)
            + (0.05 if l2_overlap else 0.0)
            + (0.03 if strong_bfs_path else 0.0)
        )
        if score < KG_GRAPH_MIN_SCORE:
            continue
        out.append({
            'id': node_id,
            'type': f"kg_{str(row['node_type'] or '').lower()}",
            'text': text[:220],
            'user_name': _display_name_from_kg_row(row),
            'confidence': max(0.0, min(1.0, _safe_float(row['confidence']))),
            'score': round(min(1.0, score), 4),
            'updated_at': str(row['updated_at'] or ''),
            'evidence_l2_ids': evidence,
            'entity_terms': _json_list(row['terms_json'])[:80],
            'source': 'recall_l3_sqlite_kg_graph',
            'recall_path': 'sqlite_kg_bounded_bfs' if bfs_overlap else 'sqlite_kg_graph_expansion',
            'kg_node_ids': [node_id],
            'kg_bfs': (expansion or {}).get('kg_bfs') or {},
        })
    return out[:12]


def _kg_knowledge_items(*, query: str, expansion: dict[str, Any], kg_db_path: Path | None) -> list[dict[str, Any]]:
    path = kg_db_path
    if path is None or not path.exists():
        return []
    terms = _knowledge_query_terms(query=query, expansion=expansion)
    if not terms:
        return []
    con = connect_l3_kg(path)
    try:
        rows: list[sqlite3.Row] = []
        for term in list(terms)[:40]:
            if len(term) < 2:
                continue
            rows.extend(con.execute(
                '''
                SELECT id, node_type, name, text, confidence, updated_at, evidence_l2_json,
                       terms_json, aliases_json, properties_json
                FROM nodes
                WHERE status = 'active'
                  AND subject_type = 'knowledge'
                  AND node_type IN ('knowledge_chunk','Topic','Concept','Event','Group','Item','Location')
                  AND (name LIKE ? OR text LIKE ? OR terms_json LIKE ? OR properties_json LIKE ?)
                LIMIT 8
                ''',
                (f'%{term}%', f'%{term}%', f'%"{term}"%', f'%{term}%'),
            ).fetchall())
    except Exception:
        return []
    finally:
        con.close()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        node_id = str(row['id'] or '')
        if not node_id or node_id in seen:
            continue
        seen.add(node_id)
        properties = _json_dict(row['properties_json'])
        if str(properties.get('source_kind') or '') != 'knowledge_base':
            continue
        text = ' '.join(str(row['text'] or row['name'] or '').split())
        if not text:
            continue
        node_terms = _informative_anchor_terms(' '.join((text, str(row['name'] or ''), ' '.join(_json_list(row['terms_json'])))))
        matched_terms = node_terms & terms
        overlap = len(matched_terms)
        if overlap < 2:
            continue
        source_ref = str(properties.get('source_ref') or '')
        source_path = str(properties.get('source_path') or '')
        source_label = source_ref if source_ref.startswith('kb:') else f'kb:{source_path}'
        out.append({
            'id': node_id,
            'type': 'kg_knowledge_base',
            'text': f'{text[:200]}（来源：{source_label}）',
            'source_hash': str(properties.get('source_hash') or ''),
            'confidence': max(0.0, min(1.0, _safe_float(row['confidence']) or 0.82)),
            'score': round(min(1.0, 0.38 + min(0.32, overlap * 0.04)), 4),
            'updated_at': str(row['updated_at'] or ''),
            'evidence_l2_ids': [],
            'evidence_kb_ids': [source_label] if source_label else [],
            'entity_terms': _json_list(row['terms_json'])[:80],
            'source': 'recall_l3_knowledge_base',
            'recall_path': 'sqlite_kg_knowledge_source',
            'kg_node_ids': [node_id],
            'kg_bfs': (expansion or {}).get('kg_bfs') or {},
        })
    out.sort(key=lambda item: (float(item.get('score') or 0.0), float(item.get('confidence') or 0.0)), reverse=True)
    return out[:8]


def _knowledge_query_terms(*, query: str, expansion: dict[str, Any]) -> set[str]:
    if not _knowledge_recall_allowed(query):
        return set()
    # Knowledge-base recall is global. Subject-scoped KG/profile expansions can
    # contain broad local terms from the current user/group and must not become
    # KB search anchors, or a weak addressee such as "Alyx" can bridge into
    # unrelated corpus chunks through generic overlaps like "内容/不同".
    raw_terms = _informative_anchor_terms(query)
    out: set[str] = set()
    for term in raw_terms:
        text = str(term or '').strip().lower()
        if len(text) < 2 or text in KNOWLEDGE_QUERY_STOP_TERMS:
            continue
        out.add(text)
    return out


def _knowledge_recall_allowed(query: str) -> bool:
    text = str(query or '').lower()
    terms = _informative_anchor_terms(text)
    if not terms:
        return False
    marker_hit = bool(terms & KNOWLEDGE_RECALL_MARKERS) or any(marker in text for marker in KNOWLEDGE_RECALL_MARKERS)
    runtime_debug_hit = bool(terms & KNOWLEDGE_RUNTIME_DEBUG_TERMS) or any(marker in text for marker in KNOWLEDGE_RUNTIME_DEBUG_TERMS)
    domain_hits = terms & KNOWLEDGE_DOMAIN_TERMS
    if runtime_debug_hit and not marker_hit:
        return False
    if marker_hit:
        return True
    return len(domain_hits) >= 2


def _informative_anchor_terms(text: str) -> set[str]:
    return _informative_terms(_anchor_terms(text))


def _informative_terms(values: Any) -> set[str]:
    out: set[str] = set()
    for value in values if isinstance(values, list | tuple | set) else []:
        term = str(value or '').strip().lower()
        if _is_informative_anchor_term(term):
            out.add(term)
    return out


def _is_informative_anchor_term(term: str) -> bool:
    if len(term) < 2 or term in WEAK_RECALL_ANCHOR_TERMS:
        return False
    if re.fullmatch(r'[\u4e00-\u9fff]{2}', term):
        if term in INFORMATIVE_CJK_BIGRAM_ALLOW_TERMS:
            return True
        if any(ch in NOISY_CJK_BIGRAM_CHARS for ch in term):
            return False
    return True


def _display_name_from_kg_row(row: sqlite3.Row) -> str:
    aliases = _json_list(row['aliases_json'])
    properties = _json_dict(row['properties_json'])
    candidates: list[Any] = [
        properties.get('display_name'),
        properties.get('nickname'),
        properties.get('user_name'),
        properties.get('sender_card'),
        *aliases,
    ]
    name = str(row['name'] or '')
    for candidate in candidates:
        text = ' '.join(str(candidate or '').split())[:80]
        if text and text != name:
            return text
    return ''


def _touch_kg_nodes(node_ids: list[str], *, kg_db_path: Path | None) -> None:
    ids = _dedupe_strings([node_id for node_id in node_ids if node_id])[:80]
    if not ids:
        return
    path = kg_db_path
    if path is None or not path.exists():
        return
    con = connect_l3_kg(path)
    try:
        now = time.strftime('%Y-%m-%dT%H:%M:%S%z')
        con.executemany('UPDATE nodes SET access_count = access_count + 1, last_access_at = ? WHERE id = ?', [(now, node_id) for node_id in ids])
        con.commit()
    except Exception:
        pass
    finally:
        con.close()


def _merged_expansion(*parts: dict[str, Any]) -> dict[str, Any]:
    kg_bfs = next((part.get('kg_bfs') for part in parts if isinstance(part.get('kg_bfs'), dict)), {})
    kg_node_scores: dict[str, float] = {}
    for part in parts:
        raw_scores = part.get('kg_node_scores') if isinstance(part.get('kg_node_scores'), dict) else {}
        for key, value in raw_scores.items():
            node_id = str(key or '')
            if not node_id:
                continue
            kg_node_scores[node_id] = max(float(kg_node_scores.get(node_id) or 0.0), _safe_float(value))
    return {
        'l2_ids': _dedupe_strings([value for part in parts for value in (part.get('l2_ids') or [])])[:48],
        'terms': _dedupe_strings([value for part in parts for value in (part.get('terms') or [])])[:160],
        'profile_item_ids': _dedupe_strings([value for part in parts for value in (part.get('profile_item_ids') or [])])[:120],
        'kg_node_ids': _dedupe_strings([value for part in parts for value in (part.get('kg_node_ids') or [])])[:160],
        'kg_node_scores': kg_node_scores,
        'kg_edges': [edge for part in parts for edge in (part.get('kg_edges') or [])][:KG_BFS_MAX_EDGES],
        'kg_bfs': kg_bfs,
        'sources': _dedupe_strings([str(part.get('source') or '') for part in parts if part.get('source')])[:8],
    }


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


def _dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        key = _dedupe_key(item)
        if not key.strip(':') or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _dedupe_key(item: dict[str, Any]) -> str:
    item_type = str(item.get('type') or '')
    if item_type == 'kg_knowledge_base':
        source_hash = str(item.get('source_hash') or '').strip()
        if source_hash:
            return f'{item_type}:hash:{source_hash}'
        text = str(item.get('text') or '')
        text = text.split('（来源：', 1)[0]
        return f"{item_type}:text:{' '.join(text.lower().split())}"
    subjects = ','.join(sorted(str(x) for x in item.get('subject_user_ids') or []))
    return f"{item_type}:{item.get('subject_user_id') or ''}:{item.get('group_id') or ''}:{subjects}:{' '.join(str(item.get('text') or '').lower().split())}"


def _trim_budget(items: list[dict[str, Any]], *, top_k: int, prompt_budget_chars: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    used = 0
    for item in items:
        text = str(item.get('text') or '').strip()
        projected = used + len(text)
        if out and projected > prompt_budget_chars:
            break
        out.append(item)
        used = projected
        if len(out) >= top_k:
            break
    return out


def _json_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item or '').strip()]
    try:
        raw = json.loads(str(value or '[]'))
    except Exception:
        return []
    if isinstance(raw, list):
        return [str(item) for item in raw if str(item or '').strip()]
    return []


def _json_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    try:
        raw = json.loads(str(value or '{}'))
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def _kg_l2_node_id(l2_id: str) -> str:
    return 'l2:' + str(l2_id)


def _dedupe_strings(values: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = ' '.join(str(value or '').split()).lower()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def _safe_id(value: Any) -> str:
    return ''.join(ch for ch in str(value or '').strip() if ch.isalnum() or ch in {'_', '-'})[:64]


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except Exception:
        return 0.0


def main() -> int:
    parser = argparse.ArgumentParser(description='Recall QQMA memory v2 L3 profile memory.')
    parser.add_argument('--user-id', default='')
    parser.add_argument('--group-id', default='')
    parser.add_argument('--query', default='')
    parser.add_argument('--top-k', type=int, default=DEFAULT_TOP_K)
    parser.add_argument('--min-score', type=float, default=DEFAULT_MIN_SCORE)
    parser.add_argument('--prompt-budget-chars', type=int, default=DEFAULT_PROMPT_BUDGET_CHARS)
    parser.add_argument('--profile-root', default='')
    parser.add_argument('--kg-path', default='')
    parser.add_argument('--inspect', action='store_true')
    parser.add_argument('--debug', action='store_true')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    started = time.time()
    if args.inspect:
        result = inspect_l3_profile(
            user_id=args.user_id,
            group_id=args.group_id,
            profile_root=Path(args.profile_root) if args.profile_root else None,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get('ok') else 1
    if args.debug:
        print(json.dumps(debug_recall_l3_profile(
            user_id=args.user_id,
            group_id=args.group_id,
            query=args.query,
            top_k=args.top_k,
            min_score=args.min_score,
            prompt_budget_chars=args.prompt_budget_chars,
            profile_root=Path(args.profile_root) if args.profile_root else None,
            kg_db_path=Path(args.kg_path) if args.kg_path else None,
        ), ensure_ascii=False, indent=2))
        return 0
    if args.group_id:
        items = recall_l3_group_profile(
            group_id=args.group_id,
            query=args.query,
            top_k=args.top_k,
            min_score=args.min_score,
            prompt_budget_chars=args.prompt_budget_chars,
            profile_root=Path(args.profile_root) if args.profile_root else None,
            kg_db_path=Path(args.kg_path) if args.kg_path else None,
        )
    elif args.user_id:
        items = recall_l3_user_profile(
            user_id=args.user_id,
            query=args.query,
            top_k=args.top_k,
            min_score=args.min_score,
            prompt_budget_chars=args.prompt_budget_chars,
            profile_root=Path(args.profile_root) if args.profile_root else None,
            kg_db_path=Path(args.kg_path) if args.kg_path else None,
        )
    else:
        parser.error('--user-id or --group-id required')
    if args.json:
        print(json.dumps({'ok': True, 'items': items, 'elapsed_ms': int((time.time() - started) * 1000)}, ensure_ascii=False, indent=2))
    else:
        print(render_l3_prompt(items))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
