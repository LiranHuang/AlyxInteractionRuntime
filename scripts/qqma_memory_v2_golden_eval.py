"""Evaluate QQMA's Nomic-only vector recall corpus without altering an index."""
from __future__ import annotations

import argparse
import json
import math
import os
import urllib.request
from pathlib import Path
from typing import Callable
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qq_agent_service.app.qqma_memory_v2.build_l2_memory import EMBEDDING_MODEL


def cosine(a: list[float], b: list[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b)) / ((sum(x * x for x in a) ** .5 or 1.0) * (sum(x * x for x in b) ** .5 or 1.0))


def nomic(texts: list[str]) -> list[list[float]]:
    url = os.environ.get('QQMA_NOMIC_OLLAMA_URL', 'http://127.0.0.1:11434') + '/api/embed'
    request = urllib.request.Request(url, data=json.dumps({'model': 'nomic-embed-text', 'input': texts}).encode(), headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.loads(response.read())
    return [list(map(float, vector)) for vector in data['embeddings']]


def evaluate(cases: list[dict], embed: Callable[[list[str]], list[list[float]]], *, threshold: float, top_k: int, budget: int) -> dict:
    rows = []
    for case in cases:
        query = str(case['query'])
        documents = [str(item['text']) for item in case['documents']]
        vectors = embed([query, *documents])
        ranked = sorted(zip(case['documents'], (cosine(vectors[0], vector) for vector in vectors[1:])), key=lambda item: item[1], reverse=True)
        out, used = [], 0
        for item, score in ranked:
            text = str(item['text'])
            if score < threshold or (out and used + len(text) > budget):
                continue
            if text not in {entry['text'] for entry in out}:
                out.append({'id': item.get('id', ''), 'text': text, 'score': round(score, 4)})
                used += len(text)
            if len(out) >= top_k:
                break
        expected = set(case.get('expected_ids', []))
        returned_ids = {item['id'] for item in out}
        rows.append({'case_id': case.get('id', ''), 'returned_ids': [item['id'] for item in out], 'scores': [item['score'] for item in out], 'hit': bool(expected & returned_ids), 'precision_at_k': len(expected & returned_ids) / max(1, len(out))})
    return {'hit_at_k': sum(row['hit'] for row in rows) / max(1, len(rows)), 'mean_precision_at_k': sum(row['precision_at_k'] for row in rows) / max(1, len(rows)), 'cases': rows}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--cases', required=True, help='JSON list of {id,query,documents:[{id,text}],expected_ids}.')
    parser.add_argument('--threshold', type=float, default=.45)
    parser.add_argument('--top-k', type=int, default=6)
    parser.add_argument('--budget', type=int, default=1200)
    args = parser.parse_args()
    cases = json.loads(Path(args.cases).read_text(encoding='utf-8'))
    common = {'threshold': args.threshold, 'top_k': args.top_k, 'budget': args.budget, 'case_count': len(cases), 'policy': 'cosine_only_same_scope_threshold_dedupe_topk_budget'}
    policy_args = {'threshold': args.threshold, 'top_k': args.top_k, 'budget': args.budget}
    try:
        result = {'nomic': {'status': 'ok', **evaluate(cases, nomic, **policy_args)}, **common, 'embedding_model': 'nomic-embed-text'}
    except Exception as exc:
        result = {'nomic': {'status': 'unavailable', 'error_type': type(exc).__name__, 'error': str(exc)[:240]}, **common, 'embedding_model': 'nomic-embed-text'}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['nomic']['status'] == 'ok' else 1


if __name__ == '__main__':
    raise SystemExit(main())
