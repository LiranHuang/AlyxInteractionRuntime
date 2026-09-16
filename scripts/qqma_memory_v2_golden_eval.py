"""Compare Nomic and MiniLM fairly for the vector-only QQMA recall corpus.

Both models receive identical scoped documents and queries; this script applies only
cosine similarity, the same threshold, dedupe, top-k, and character budget. It
never calls the production recall path and cannot alter an index.
"""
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


_MINILM_RUNTIME: tuple[object, object] | None = None


def minilm(texts: list[str]) -> list[list[float]]:
    """Use production embedding when available, or explicit local model weights for evaluation."""
    model_path = os.environ.get('QQMA_MINILM_PATH', '').strip()
    if not model_path:
        from qq_agent_service.app.qqma_memory_v2.build_l2_memory import embed_text
        return [embed_text(text) for text in texts]
    global _MINILM_RUNTIME
    import torch
    from transformers import AutoModel, AutoTokenizer
    if _MINILM_RUNTIME is None:
        _MINILM_RUNTIME = (AutoTokenizer.from_pretrained(model_path, local_files_only=True), AutoModel.from_pretrained(model_path, local_files_only=True))
    tokenizer, model = _MINILM_RUNTIME
    encoded = tokenizer(texts, padding=True, truncation=True, max_length=128, return_tensors='pt')
    with torch.no_grad():
        output = model(**encoded).last_hidden_state
    mask = encoded['attention_mask'].unsqueeze(-1).expand(output.size()).float()
    pooled = (output * mask).sum(1) / mask.sum(1).clamp(min=1e-9)
    return torch.nn.functional.normalize(pooled, p=2, dim=1).tolist()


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
    results = {}
    for name, embedder in (('minilm', minilm), ('nomic', nomic)):
        try:
            results[name] = {'status': 'ok', **evaluate(cases, embedder, **policy_args)}
        except Exception as exc:
            results[name] = {'status': 'unavailable', 'error_type': type(exc).__name__, 'error': str(exc)[:240]}
    result = {**results, **common}
    available = [name for name, value in results.items() if value.get('status') == 'ok']
    if len(available) == 2 and result[available[0]]['hit_at_k'] == result[available[1]]['hit_at_k'] and result[available[0]]['mean_precision_at_k'] == result[available[1]]['mean_precision_at_k']:
        result['recommendation'] = 'tie'
    else:
        result['recommendation'] = max(available, key=lambda name: (result[name]['hit_at_k'], result[name]['mean_precision_at_k'])) if available else ''
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
