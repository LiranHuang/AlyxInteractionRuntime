"""Offline QQMA recall benchmark over the frozen 259-case corpus.

Each case is loaded into a disposable L2 database and disposable L3 profiles,
then queried through the same Nomic-backed recall and combined-layer allocation
used by production.  No production state is read or modified.
"""
from __future__ import annotations

import argparse
import json
import tempfile
import time
import sys
from pathlib import Path
from typing import Any, Callable

# Keep the documented file entry point equivalent to ``python -m scripts...``.
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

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
    started = time.perf_counter()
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
    # Positive cases may intentionally contain hard distractors; abstention
    # labels are evaluated as leaks only when the case has no expected hit.
    abstention_negatives = {str(x) for x in case.get('abstention_negative_ids') or []}
    if not expected:
        abstention_negatives |= negatives
    cross_group = any(str(item.get('group_id') or '') not in ('', str(case.get('group_id') or '')) for item in selected_l2)
    rank = next((i + 1 for i, item_id in enumerate(returned_ids) if item_id in expected), None)
    competing_users = {str(item.get('subject_user_id') or '') for item in [*selected_l2, *selected_l3]
                       if str(item.get('id') or '') not in expected}
    target_user_ids = {str(x) for x in case.get('expected_subject_user_ids') or []}
    if not target_user_ids:
        target_user_ids = {str(doc.get('subject_user_id') or '') for doc in case.get('documents') or []
                           if str(doc.get('id') or '') in expected}
    first_target = next((i for i, item in enumerate([*selected_l2, *selected_l3])
                         if str(item.get('id') or '') in expected), None)
    ordering_ok = first_target is not None and not any(
        str(item.get('subject_user_id') or '') not in target_user_ids
        for item in [*selected_l2, *selected_l3][:first_target])
    return {'id': str(case.get('id') or ''), 'category': str(case.get('category') or ''),
            'returned_ids': returned_ids, 'l2_ids': [str(x.get('id') or '') for x in selected_l2],
            'l3_ids': [str(x.get('id') or '') for x in selected_l3],
            'hit': rank is not None, 'rank': rank, 'mrr': round(1 / rank, 4) if rank else 0.0,
            'negative_leak': bool(abstention_negatives & set(returned_ids)), 'cross_group_leak': cross_group,
            'abstained': not returned_ids, 'unrelated_false_recall': (not expected and bool(returned_ids)),
            'latency_ms': round((time.perf_counter() - started) * 1000, 2),
            'cross_user_ordering_ok': ordering_ok, 'competing_user_ids': sorted(competing_users)}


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
    def metrics(group: list[dict[str, Any]]) -> dict[str, Any]:
        denom = max(1, len(group)); positive = [r for r in group if r['rank']]
        return {'cases': len(group), 'hit_at_1': round(sum(r['rank'] == 1 for r in group) / denom, 4),
                'hit_at_6': round(sum(r['rank'] is not None and r['rank'] <= 6 for r in group) / denom, 4),
                'mrr': round(sum(r['mrr'] for r in group) / denom, 4),
                'cross_user_ordering_rate': round(sum(r['cross_user_ordering_ok'] for r in positive) / max(1, len(positive)), 4),
                'cross_group_leaks': sum(r['cross_group_leak'] for r in group),
                'negative_leaks': sum(r['negative_leak'] for r in group),
                'abstentions': sum(r['abstained'] for r in group),
                'unrelated_false_recalls': sum(r['unrelated_false_recall'] for r in group),
                'latency_ms_avg': round(sum(r['latency_ms'] for r in group) / denom, 2),
                'latency_ms_p95': round(sorted(r['latency_ms'] for r in group)[min(len(group) - 1, int(len(group) * .95))], 2)}
    return {'case_count': len(rows), 'embedding_backend': l2_builder.EMBEDDING_BACKEND,
            'embedding_model': l2_builder.EMBEDDING_MODEL, 'hit_at_1': metrics(rows)['hit_at_1'],
            'hit_at_6': metrics(rows)['hit_at_6'], 'mrr': metrics(rows)['mrr'],
            'cross_user_ordering_rate': metrics(rows)['cross_user_ordering_rate'],
            'abstention_or_negative_safety': round(1 - leaks / n, 4), 'negative_leaks': leaks,
            'cross_group_leaks': sum(r['cross_group_leak'] for r in rows),
            'abstentions': sum(r['abstained'] for r in rows),
            'unrelated_false_recalls': sum(r['unrelated_false_recall'] for r in rows),
            'latency_ms_avg': metrics(rows)['latency_ms_avg'], 'latency_ms_p95': metrics(rows)['latency_ms_p95'],
            'by_category': {k: metrics(v) for k, v in sorted(by.items())}, 'cases': rows}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--fixture', default=str(Path(__file__).parent / 'fixtures/qqma_memory_v2_recall_verification_v2.json'))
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
