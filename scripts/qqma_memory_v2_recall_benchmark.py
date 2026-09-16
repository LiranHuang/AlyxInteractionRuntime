"""Offline QQMA recall benchmark over the frozen 55-case corpus.

Each case is loaded into a disposable L2 database and disposable L3 profiles,
then queried through the same Nomic-backed recall and combined-layer allocation
used by production.  No production state is read or modified.
"""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any, Callable

from qq_agent_service.app.qqma_memory_v2 import assemble_qqma_memory_prompt as assembly
from qq_agent_service.app.qqma_memory_v2 import build_l2_memory as l2_builder
from qq_agent_service.app.qqma_memory_v2 import recall_l2_memory as l2_recall
from qq_agent_service.app.qqma_memory_v2 import recall_l3_user_profile as l3_recall
from qq_agent_service.app.qqma_memory_v2.build_l2_memory import VECTOR_DIMENSIONS, connect_l2

Embedder = Callable[[str], list[float]]
PROFILE_SECTIONS = {
    'identity': 'identity', 'owner-preference': 'preferences',
    'owner-background': 'stable_facts', 'profile-work': 'stable_facts',
    'group-rule': 'rules', 'group-topic': 'topics',
    'group-boundary': 'boundaries', 'relationship': 'relationships',
}


def _insert_case(db: Path, documents: list[dict[str, Any]], embedder: Embedder) -> None:
    con = connect_l2(db)
    try:
        for doc in documents:
            text = str(doc.get('text') or '')
            con.execute(
                '''INSERT INTO l2_items (id, content, subject_user_id, group_id, scope,
                confidence, source_type, source_ids_json, metadata_json, created_at,
                last_seen_at, quality_flags_json, embedding_json, source_hash, status)
                VALUES (?, ?, ?, ?, ?, .9, 'benchmark_fixture', '[]', '{}',
                '2026-01-01', '2026-01-01', '[]', ?, ?, 'active')''',
                (str(doc['id']), text, str(doc.get('subject_user_id') or 'u1'),
                 str(doc.get('group_id') or ''), str(doc.get('scope') or 'group'),
                 json.dumps(embedder(text)), str(doc['id'])),
            )
        con.commit()
    finally:
        con.close()


def _write_profiles(root: Path, documents: list[dict[str, Any]]) -> None:
    user: dict[str, Any] = {'user_id': 'u1', 'schema_version': 'benchmark', **{s: [] for s in ('identity', 'preferences', 'boundaries', 'relationships', 'stable_facts')}}
    group: dict[str, Any] = {'group_id': 'g1', 'schema_version': 'benchmark', **{s: [] for s in ('rules', 'atmosphere', 'topics', 'boundaries', 'relationships', 'stable_facts')}}
    for doc in documents:
        item_id = str(doc['id'])
        # Only canonical fixture facts represent durable L3 material; distractor
        # rows remain available to the real L2 path.
        section = PROFILE_SECTIONS.get(item_id)
        if not section:
            continue
        item = {'id': item_id, 'text': str(doc['text']), 'confidence': .9,
                'status': 'active', 'evidence_l2_ids': [item_id], 'updated_at': '2026-01-01'}
        target = group if section in {'rules', 'topics', 'boundaries', 'relationships'} else user
        target[section].append(item)
    (root / 'u1.json').write_text(json.dumps(user, ensure_ascii=False), encoding='utf-8')
    (root / 'g1.json').write_text(json.dumps(group, ensure_ascii=False), encoding='utf-8')


def _evaluate_case(case: dict[str, Any], *, top_k: int, root: Path, embedder: Embedder) -> dict[str, Any]:
    db = root / 'l2.sqlite3'
    profiles = root / 'profiles'
    profiles.mkdir(parents=True)
    _insert_case(db, list(case.get('documents') or []), embedder)
    _write_profiles(profiles, list(case.get('documents') or []))
    gid = str(case.get('group_id') or '') or None
    l2_items = l2_recall.recall_l2_memory(user_id='u1', group_id=gid, query=str(case.get('query') or ''), top_k=top_k, min_score=.45, db_path=db, use_vector_index=False)
    l3_items = []
    if gid:
        l3_items.extend(l3_recall.recall_l3_group_profile(group_id=gid, query=str(case.get('query') or ''), top_k=top_k, min_score=.45, profile_root=profiles))
    l3_items.extend(l3_recall.recall_l3_user_profile(user_id='u1', query=str(case.get('query') or ''), top_k=top_k, min_score=.45, profile_root=profiles))
    selected_l2, selected_l3 = assembly._fair_allocate_recall_candidates(l2_items, l3_items, total=top_k)
    returned_items = [*selected_l2, *selected_l3]
    returned_ids = [str(item.get('id') or '') for item in returned_items]
    expected = {str(x) for x in case.get('expected_ids') or []}
    negatives = {str(x) for x in case.get('negative_ids') or []}
    cross_group = any(str(item.get('group_id') or '') not in ('', str(case.get('group_id') or '')) for item in selected_l2)
    return {'id': str(case.get('id') or ''), 'category': str(case.get('category') or ''),
            'returned_ids': returned_ids, 'l2_ids': [str(x.get('id') or '') for x in selected_l2],
            'l3_ids': [str(x.get('id') or '') for x in selected_l3],
            'hit': bool(expected & set(returned_ids)), 'negative_leak': bool(negatives & set(returned_ids)),
            'cross_group_leak': cross_group, 'abstained': not returned_ids}


def evaluate(cases: list[dict[str, Any]], *, top_k: int = 3, embedder: Embedder | None = None) -> dict[str, Any]:
    """Run real recall against disposable fixture state using Nomic by default."""
    embedder = embedder or l2_builder.embed_text
    old_l2, old_l3, old_l3_many = l2_recall.embed_text, l3_recall.embed_text, l3_recall.embed_texts
    l2_recall.embed_text = embedder  # type: ignore[assignment]
    l3_recall.embed_text = embedder  # type: ignore[assignment]
    l3_recall.embed_texts = lambda texts: [embedder(text) for text in texts]  # type: ignore[assignment]
    try:
        with tempfile.TemporaryDirectory(prefix='qqma-recall-benchmark-') as tmp:
            rows = [_evaluate_case(case, top_k=top_k, root=Path(tmp) / str(case.get('id')), embedder=embedder) for case in cases]
    finally:
        l2_recall.embed_text, l3_recall.embed_text, l3_recall.embed_texts = old_l2, old_l3, old_l3_many
    n = max(1, len(rows)); leaks = sum(r['negative_leak'] or r['cross_group_leak'] for r in rows)
    by: dict[str, list[dict[str, Any]]] = {}
    for row in rows: by.setdefault(row['category'], []).append(row)
    return {'case_count': len(rows), 'embedding_backend': l2_builder.EMBEDDING_BACKEND,
            'embedding_model': l2_builder.EMBEDDING_MODEL, 'hit_at_k': round(sum(r['hit'] for r in rows) / n, 4),
            'abstention_or_negative_safety': round(1 - leaks / n, 4), 'negative_leaks': leaks,
            'abstentions': sum(r['abstained'] for r in rows),
            'by_category': {k: {'cases': len(v), 'hit_at_k': round(sum(x['hit'] for x in v) / len(v), 4),
                               'negative_leaks': sum(x['negative_leak'] or x['cross_group_leak'] for x in v),
                               'abstentions': sum(x['abstained'] for x in v)} for k, v in sorted(by.items())},
            'cases': rows}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--fixture', default=str(Path(__file__).parent / 'fixtures/qqma_memory_v2_recall_verification_55.json'))
    parser.add_argument('--top-k', type=int, default=3)
    parser.add_argument('--output')
    args = parser.parse_args()
    data = json.loads(Path(args.fixture).read_text(encoding='utf-8'))
    cases = data['cases'] if isinstance(data, dict) else data
    result = evaluate(cases, top_k=args.top_k)
    result['fixture'] = str(args.fixture)
    result['fixture_version'] = data.get('version', '') if isinstance(data, dict) else ''
    text = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    print(text, end='')
    if args.output: Path(args.output).write_text(text, encoding='utf-8')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
