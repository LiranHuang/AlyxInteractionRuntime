"""Shared, local relevance admission for AIR memory retrieval.

The model is a pinned, separately managed asset; no memory text is sent to a
remote service.  Scores from different retrieval lanes are not interchangeable.
"""
from __future__ import annotations

import hashlib
import math
import re
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path
from typing import Any
from alyx_interaction_runtime.app.config_service import get_state_root

_MODEL_DIR = get_state_root() / 'models' / 'air-reranker-small'
_MODEL_LOCK = threading.Lock()
_MODEL: tuple[Any, Any] | None = None
_MODEL_FAILED = False
_INFERENCE_SLOT = threading.Lock()
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix='air-memory-rerank')
_STOP = frozenset({'什么', '怎么', '如何', '这个', '那个', '有没有', '用户', '记得', '知道', '喜欢', '现在', '主人', 'alyx'})


def informative_terms(text: str) -> set[str]:
    """Extract bounded lexical anchors; generic fragments are not evidence."""
    terms: set[str] = set()
    for part in re.findall(r'[a-z0-9_]+|[\u4e00-\u9fff]+', str(text or '').lower()):
        if re.fullmatch(r'[a-z0-9_]+', part):
            if len(part) >= 2 and part not in _STOP and not part.isdigit():
                terms.add(part)
        else:
            for n in (2, 3, 4):
                terms.update(part[i:i+n] for i in range(len(part)-n+1) if part[i:i+n] not in _STOP)
    return terms


def lexical_relevance(query: str, content: str) -> float:
    anchor_query = re.sub(r'是什么意思|是什么|怎么样|有什么|有没有|怎么|如何|是否|什么|吗|呢|呀|啊', ' ', str(query or ''))
    query_terms = informative_terms(anchor_query)
    if not query_terms:
        return 0.0
    matched = query_terms & informative_terms(content)
    return len(matched) / len(query_terms)


def _local_model() -> tuple[Any, Any] | None:
    global _MODEL, _MODEL_FAILED
    if _MODEL is not None or _MODEL_FAILED:
        return _MODEL
    with _MODEL_LOCK:
        if _MODEL is not None or _MODEL_FAILED:
            return _MODEL
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
            expected = {
                'tokenizer.json': '7925f638b5444897efe3b4608eed56c1652f0ed39c2662c8302de1bc264c6088',
                'model_quantized.onnx': 'f913154682468bfe92d6a7e02ed4e994e548c112fddc74452b573b17c949046e',
            }
            for name, digest in expected.items():
                actual = hashlib.sha256()
                with (_MODEL_DIR / name).open('rb') as source:
                    for chunk in iter(lambda: source.read(1024 * 1024), b''):
                        actual.update(chunk)
                if actual.hexdigest() != digest:
                    raise ValueError('reranker_asset_hash_mismatch')
            tokenizer = Tokenizer.from_file(str(_MODEL_DIR / 'tokenizer.json'))
            tokenizer.enable_truncation(max_length=256)
            tokenizer.enable_padding()
            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            options.inter_op_num_threads = 1
            session = ort.InferenceSession(str(_MODEL_DIR / 'model_quantized.onnx'), sess_options=options, providers=['CPUExecutionProvider'])
            _MODEL = (tokenizer, session)
        except Exception:
            _MODEL_FAILED = True
        return _MODEL


def _score_candidates(query: str, candidates: list[dict[str, Any]]) -> list[float]:
    model = _local_model()
    scores: list[float] = []
    if model is None:
        return scores
    import numpy as np
    tokenizer, session = model
    model_query = query
    if query.startswith('那') and query.endswith('呢') and len(query) <= 12:
        model_query = '用户的' + query[1:-1] + '是什么？'
    for start in range(0, len(candidates), 16):
        batch = candidates[start:start + 16]
        encoded = tokenizer.encode_batch([(model_query, str(x.get('content') or x.get('text') or '')) for x in batch])
        feeds = {'input_ids': np.asarray([e.ids for e in encoded], dtype=np.int64),
                 'attention_mask': np.asarray([e.attention_mask for e in encoded], dtype=np.int64)}
        logits = np.asarray(session.run(None, feeds)[0]).reshape(-1)
        if len(logits) != len(batch) or not np.isfinite(logits).all():
            raise ValueError('invalid_reranker_result')
        scores.extend(1.0 / (1.0 + math.exp(-max(-40.0, min(40.0, float(x))))) for x in logits)
    return scores


def rerank_and_admit(query: str, items: list[dict[str, Any]], *, limit: int = 48, min_score: float = 0.20, diagnostics: list[dict[str, Any]] | None = None, anchor_subjects: list[str] | None = None) -> list[dict[str, Any]]:
    """Score and admit individual candidates, with a conservative offline fallback."""
    candidates = items[:max(0, limit)]
    if not candidates:
        return []
    scores: list[float] = []
    fallback_reason = 'reranker_busy'
    if _INFERENCE_SLOT.acquire(blocking=False):
        try:
            future = _POOL.submit(_score_candidates, query, candidates)
            future.add_done_callback(lambda _future: _INFERENCE_SLOT.release())
            try:
                scores = future.result(timeout=3.0)
                fallback_reason = 'reranker_unavailable' if not scores else ''
            except TimeoutError:
                scores = []
                fallback_reason = 'reranker_timeout'
            except Exception:
                scores = []
                fallback_reason = 'reranker_error'
        except Exception:
            _INFERENCE_SLOT.release()
            fallback_reason = 'reranker_unavailable'
    # A short follow-up can have a low absolute relevance score despite a
    # clear, subject-bound winner. Admit only that one item, not the batch.
    margin_index = -1
    anchors = {str(value) for value in anchor_subjects or [] if value}
    if len(scores) == len(candidates) and len(scores) >= 2 and anchors and query.startswith('那') and len(query) <= 40 and float(min_score) <= 0.20:
        order = sorted(range(len(scores)), key=lambda index: scores[index], reverse=True)
        best, second = order[0], order[1]
        subject = str(candidates[best].get('subject_user_id') or candidates[best].get('profile_user_id') or '')
        subjects = {str(value) for value in candidates[best].get('subject_user_ids') or []}
        if 0.015 <= scores[best] < 0.20 and scores[second] > 0 and scores[best] >= 5.0 * scores[second] and (subject in anchors or bool(subjects & anchors)):
            margin_index = best
    result: list[dict[str, Any]] = []
    for index, item in enumerate(candidates):
        content = str(item.get('content') or item.get('text') or '')
        def record(decision: str, reason: str, score: float | None = None) -> None:
            if diagnostics is not None:
                diagnostics.append({'id': str(item.get('id') or ''), 'decision': decision, 'reason': reason, 'score': round(score, 4) if score is not None else None, 'fallback_reason': fallback_reason if not scores else ''})
        if any(word in query for word in ('禁言', '封禁')) and not any(word in content for word in ('禁言', '封禁', '处罚', '群规', '群管', '管理员', '违规')):
            record('rejected', 'moderation_topic_mismatch')
            continue
        if any(word in query for word in ('群规', '规定', '规则')) and str(item.get('type') or '') not in ('rules', 'group_rule', 'rule') and not any(word in content for word in ('群规', '规定', '规则', '禁止', '必须', '应当')):
            record('rejected', 'rule_evidence_missing')
            continue
        lexical = lexical_relevance(query, content)
        relevance = scores[index] if len(scores) == len(candidates) else None
        # The offline path never trusts a high vector score on its own.
        if relevance is None:
            if lexical < 0.2:
                record('rejected', 'fallback_insufficient_anchor')
                continue
            relevance = min(0.40, 0.20 + lexical / 5)
            path = 'lexical_fallback'
        else:
            if relevance < 0.20 and lexical < 0.20 and index != margin_index:
                record('rejected', 'low_relevance', relevance)
                continue
            path = 'local_cross_encoder_margin' if index == margin_index else 'local_cross_encoder'
        if relevance < float(min_score) and index != margin_index:
            record('rejected', 'below_min_score', relevance)
            continue
        row = dict(item)
        row['vector_score'] = float(row.get('score') or 0.0)
        row['score'] = round(relevance, 4)
        row['rank_score'] = round(relevance, 4)
        row['lexical_score'] = round(lexical, 4)
        row['relevance_path'] = path
        if path == 'lexical_fallback':
            row['relevance_fallback_reason'] = fallback_reason
        result.append(row)
        record('accepted', path, relevance)
    result.sort(key=lambda x: (float(x['score']), float(x.get('lexical_score') or 0), str(x.get('id') or '')), reverse=True)
    return result
