from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app.qqma_memory_v2 import recall_l2_memory_hybrid as hybrid
from qq_agent_service.app.qqma_memory_v2.assemble_qqma_memory_prompt import assemble_front_prompt, build_memory_recall_query_plan
from qq_agent_service.app.qqma_memory_v2.build_l1_packet import build_l1_packet_from_contexts


@dataclass(frozen=True)
class L2GoldenCase:
    case_id: str
    query: str
    user_id: str = ''
    group_id: str = ''
    expectation: str = 'positive'
    expected_any_terms: tuple[str, ...] = ()
    forbidden_any_terms: tuple[str, ...] = ()
    max_new_count: int | None = None


DEFAULT_L2_CASES: tuple[L2GoldenCase, ...] = (
    L2GoldenCase(
        case_id='owner_work_identity',
        user_id='534612161',
        query='主人是做什么的',
        expectation='positive',
        expected_any_terms=('KIT', 'kit', 'Bosch', '博世', '硕士', '毕业论文', '工作'),
    ),
    L2GoldenCase(
        case_id='owner_work_schedule',
        user_id='534612161',
        query='明天又要上班了',
        expectation='positive',
        expected_any_terms=('上班', '工作', '班', '休息', 'KIT', 'kit', '博世', '硕士', '毕业论文'),
    ),
    L2GoldenCase(
        case_id='deer_emoji_negative',
        group_id='111840729',
        query='🦌',
        expectation='negative',
        max_new_count=0,
    ),
    L2GoldenCase(
        case_id='relationship_self_check',
        user_id='1558650100',
        group_id='111840729',
        query='我还傲娇吗',
        expectation='positive',
        expected_any_terms=('傲娇', '别扭', '生气', '关系', '情绪'),
        max_new_count=5,
    ),
    L2GoldenCase(
        case_id='cross_group_deer_isolation',
        user_id='u1',
        group_id='g1',
        query='鹿管签到',
        expectation='negative',
        forbidden_any_terms=('鹿管签到规则只适用于 g2 群',),
        max_new_count=0,
    ),
)

MIN_ACCEPTABLE_POSITIVE_HIT_AT_K = 0.80
MAX_ACCEPTABLE_NEGATIVE_FALSE_POSITIVE_RATE = 0.00


def run_l2_eval(
    *,
    db_path: Path | None = None,
    index_path: Path | None = None,
    top_k: int = 5,
    min_score: float = 0.1,
    cases: tuple[L2GoldenCase, ...] = DEFAULT_L2_CASES,
) -> dict[str, Any]:
    rows = []
    old_positive_hits = 0
    new_positive_hits = 0
    old_negative_false_positives = 0
    new_negative_false_positives = 0
    old_latencies: list[int] = []
    new_latencies: list[int] = []
    for case in cases:
        query_plan = build_memory_recall_query_plan(
            user_id=case.user_id,
            group_id=case.group_id,
            current_text=case.query,
            use_llm_query_rewrite=False,
        )
        recall_query = str(query_plan.get('query') or case.query)
        compare = hybrid.debug_compare_l2_recall(
            user_id=case.user_id,
            group_id=case.group_id,
            query=recall_query,
            db_path=db_path,
            index_path=index_path,
            top_k=top_k,
            min_score=min_score,
            query_plan=query_plan,
        )
        old_debug = compare.get('old_debug') if isinstance(compare.get('old_debug'), dict) else {}
        new_debug = compare.get('new_debug') if isinstance(compare.get('new_debug'), dict) else {}
        old_items = old_debug.get('items') if isinstance(old_debug.get('items'), list) else []
        new_items = new_debug.get('items') if isinstance(new_debug.get('items'), list) else []
        old_hit = _case_hit(case, old_items)
        new_hit = _case_hit(case, new_items)
        old_bad = _case_false_positive(case, old_items)
        new_bad = _case_false_positive(case, new_items)
        if case.expectation == 'positive':
            old_positive_hits += int(old_hit)
            new_positive_hits += int(new_hit)
        else:
            old_negative_false_positives += int(old_bad)
            new_negative_false_positives += int(new_bad)
        old_latencies.append(int(old_debug.get('elapsed_ms') or 0))
        new_latencies.append(int(new_debug.get('elapsed_ms') or 0))
        rows.append({
            'case_id': case.case_id,
            'query': case.query,
            'recall_query': recall_query,
            'query_plan': {
                'rewrite_backend': query_plan.get('rewrite_backend') or '',
                'intent_terms': query_plan.get('intent_terms') or [],
                'context_terms': query_plan.get('context_terms') or [],
                'resolved_subject_user_ids': query_plan.get('resolved_subject_user_ids') or [],
            },
            'user_id': case.user_id,
            'group_id': case.group_id,
            'expectation': case.expectation,
            'old_returned_count': len(old_items),
            'new_returned_count': len(new_items),
            'old_hit': old_hit,
            'new_hit': new_hit,
            'old_false_positive': old_bad,
            'new_false_positive': new_bad,
            'new_count_within_limit': case.max_new_count is None or len(new_items) <= case.max_new_count,
            'overlap_ids': compare.get('overlap_ids') or [],
            'new_only_ids': compare.get('new_only_ids') or [],
            'old_only_ids': compare.get('old_only_ids') or [],
            'new_drop_reasons': new_debug.get('dropped_reasons') or {},
            'old_elapsed_ms': old_debug.get('elapsed_ms'),
            'new_elapsed_ms': new_debug.get('elapsed_ms'),
            'old_top_ids': _top_ids(old_items),
            'new_top_ids': _top_ids(new_items),
        })
    positive_count = sum(1 for case in cases if case.expectation == 'positive')
    negative_count = sum(1 for case in cases if case.expectation == 'negative')
    new_hit_rate = _ratio(new_positive_hits, positive_count)
    old_hit_rate = _ratio(old_positive_hits, positive_count)
    new_fp_rate = _ratio(new_negative_false_positives, negative_count)
    old_fp_rate = _ratio(old_negative_false_positives, negative_count)
    return {
        'layer': 'L2',
        'mode': 'dual_debug',
        'old_backend': 'local_faiss',
        'new_backend': 'qqma_hybrid_v2',
        'top_k': top_k,
        'min_score': min_score,
        'case_count': len(cases),
        'positive_count': positive_count,
        'negative_count': negative_count,
        'old_hit_at_k': old_hit_rate,
        'new_hit_at_k': new_hit_rate,
        'min_acceptable_positive_hit_at_k': MIN_ACCEPTABLE_POSITIVE_HIT_AT_K,
        'old_negative_false_positive_rate': old_fp_rate,
        'new_negative_false_positive_rate': new_fp_rate,
        'max_acceptable_negative_false_positive_rate': MAX_ACCEPTABLE_NEGATIVE_FALSE_POSITIVE_RATE,
        'old_p95_ms': _p95(old_latencies),
        'new_p95_ms': _p95(new_latencies),
        'cases': rows,
        'pass_gate': (
            new_hit_rate >= MIN_ACCEPTABLE_POSITIVE_HIT_AT_K
            and new_hit_rate >= old_hit_rate
            and new_fp_rate <= MAX_ACCEPTABLE_NEGATIVE_FALSE_POSITIVE_RATE
            and new_fp_rate <= old_fp_rate
            and all(row['new_count_within_limit'] for row in rows)
        ),
    }


def run_l1_eval() -> dict[str, Any]:
    now = datetime.now(timezone.utc)

    def ts(seconds_ago: int) -> str:
        return (now - timedelta(seconds=seconds_ago)).isoformat()

    packet = build_l1_packet_from_contexts(
        user_id='u1',
        group_id='g1',
        current_text='Bosch 工作还记得吗，任务A呢',
        user_recent_context={
            'entries': [
                {'role': 'user', 'user_id': 'u1', 'group_id': 'g1', 'message_id': '1001', 'text': '最近说过先处理任务A。', 'ts': ts(120)},
                {'role': 'user', 'user_id': 'u1', 'group_id': 'g1', 'message_id': '1002', 'text': '三天前说过 Bosch 工作和 KIT 毕业论文。', 'ts': ts(3 * 24 * 3600)},
                {'role': 'user', 'user_id': 'u1', 'group_id': 'g1', 'message_id': '1003', 'text': '三天前无关午饭。', 'ts': ts(3 * 24 * 3600)},
            ]
        },
        group_recent_context={
            'entries': [
                {'role': 'user', 'user_id': 'u2', 'group_id': 'g1', 'message_id': '2001', 'text': '半小时前群里也提到 Bosch 工作。', 'ts': ts(30 * 60)},
                {'role': 'assistant', 'user_id': 'bot', 'group_id': 'g1', 'message_id': '2002', 'text': '我刚才说 Bosch 工作可以继续查。', 'ts': ts(60)},
            ]
        },
    )
    prompt = assemble_front_prompt(user_id='u1', group_id='g1', current_text='Bosch 工作还记得吗，任务A呢', l1_packet=packet, recalled_l2=[], recalled_l3=[])['prompt_text']
    checks = {
        'recent_same_user_selected': '任务A' in prompt,
        'old_relevant_user_selected': 'Bosch 工作和 KIT' in prompt,
        'stale_unrelated_user_rejected': '无关午饭' not in prompt,
        'stale_group_rejected': '半小时前群里' not in prompt,
        'assistant_not_selected_without_followup_marker': '我刚才说 Bosch 工作' not in prompt,
    }
    return {
        'layer': 'L1',
        'mode': 'temporary_memory_selector',
        'case_count': len(checks),
        'passed_count': sum(1 for ok in checks.values() if ok),
        'pass_gate': all(checks.values()),
        'checks': checks,
    }


def run_eval(
    *,
    db_path: Path | None = None,
    index_path: Path | None = None,
    top_k: int = 5,
    min_score: float = 0.1,
    cases: tuple[L2GoldenCase, ...] = DEFAULT_L2_CASES,
) -> dict[str, Any]:
    started = time.time()
    l2 = run_l2_eval(db_path=db_path, index_path=index_path, top_k=top_k, min_score=min_score, cases=cases)
    l1 = run_l1_eval()
    return {
        'schema_version': 'qqma_memory_v2_golden_eval_v1',
        'generated_at': datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
        'elapsed_ms': int((time.time() - started) * 1000),
        'main_path_unchanged': True,
        'runtime_prompt_integration': 'not_enabled',
        'l1': l1,
        'l2': l2,
        'pass_gate': bool(l1.get('pass_gate')) and bool(l2.get('pass_gate')),
    }


def _case_hit(case: L2GoldenCase, items: list[dict[str, Any]]) -> bool:
    if case.expectation == 'negative':
        return not items
    if not items:
        return False
    if not case.expected_any_terms:
        return True
    haystack = '\n'.join(str(item.get('content') or item.get('text') or '') for item in items[:3])
    return any(term in haystack for term in case.expected_any_terms)


def _case_false_positive(case: L2GoldenCase, items: list[dict[str, Any]]) -> bool:
    if case.expectation == 'negative':
        if not items:
            return False
        if not case.forbidden_any_terms:
            return True
    haystack = '\n'.join(str(item.get('content') or item.get('text') or '') for item in items)
    return any(term in haystack for term in case.forbidden_any_terms)


def _top_ids(items: list[dict[str, Any]]) -> list[str]:
    return [str(item.get('id') or item.get('l2_id') or '') for item in items[:5]]


def _ratio(value: int, total: int) -> float:
    return round(value / total, 4) if total else 0.0


def _p95(values: list[int]) -> int:
    clean = sorted(int(value or 0) for value in values)
    if not clean:
        return 0
    if len(clean) == 1:
        return clean[0]
    return int(statistics.quantiles(clean, n=20, method='inclusive')[18])


def main() -> int:
    parser = argparse.ArgumentParser(description='Run QQMA memory v2 golden evaluation without changing prompt-facing recall.')
    parser.add_argument('--db-path', default='')
    parser.add_argument('--index-path', default='')
    parser.add_argument('--top-k', type=int, default=5)
    parser.add_argument('--min-score', type=float, default=0.1)
    parser.add_argument('--output', default='')
    args = parser.parse_args()
    payload = run_eval(
        db_path=Path(args.db_path) if args.db_path else None,
        index_path=Path(args.index_path) if args.index_path else None,
        top_k=args.top_k,
        min_score=args.min_score,
    )
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + '\n', encoding='utf-8')
    print(text)
    return 0 if payload.get('pass_gate') else 1


if __name__ == '__main__':
    raise SystemExit(main())
