from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics
import sys
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app.qqma_memory_v2 import recall_l2_memory_hybrid as hybrid
from qq_agent_service.app.qqma_memory_v2.assemble_qqma_memory_prompt import build_memory_recall_query_plan

MEMORY_ROOT = WORKSPACE / 'QQManagerAgent' / 'memory'
REPORT_ROOT = WORKSPACE / 'QQManagerAgent' / 'reports'

SENSITIVE_RE = re.compile(
    r'(?i)(password|passwd|token|secret|api[_-]?key|邮箱|付款|收款码|qq\.com|订单|凭据|登录)'
)
AT_RE = re.compile(r'@\d{5,12}')
MEDIA_RE = re.compile(r'(?:图片:\[media_ref=[^\]]+\]|MEDIA:\S+|\[CQ:[^\]]+\])')


@dataclass(frozen=True)
class HistoryCase:
    case_id: str
    source: str
    query: str
    user_id: str
    group_id: str
    message_id: str
    kind: str
    ts: str


def main() -> int:
    parser = argparse.ArgumentParser(description='Offline QQMA old-vs-hybrid recall simulation from bounded history samples.')
    parser.add_argument('--group-id', default='111840729')
    parser.add_argument('--private-user-id', default='534612161')
    parser.add_argument('--max-group', type=int, default=30)
    parser.add_argument('--max-private', type=int, default=30)
    parser.add_argument('--group-memory-days', type=int, default=3)
    parser.add_argument('--sample-mode', choices=('latest', 'spread'), default='latest')
    parser.add_argument('--top-k', type=int, default=5)
    parser.add_argument('--min-score', type=float, default=0.1)
    parser.add_argument('--judge-model', default='')
    parser.add_argument('--judge-url', default='http://127.0.0.1:11434')
    parser.add_argument('--judge-batch-size', type=int, default=4)
    parser.add_argument('--judge-cache', default=str(REPORT_ROOT / 'qqma_memory_v2_relevance_judge_cache_v1.json'))
    parser.add_argument('--out', default='')
    args = parser.parse_args()

    cases = _build_cases(
        args.group_id,
        args.private_user_id,
        args.max_group,
        args.max_private,
        args.group_memory_days,
        sample_mode=args.sample_mode,
    )
    rows = []
    for case in cases:
        rows.append(_run_case(case, top_k=args.top_k, min_score=args.min_score))
    if args.judge_model:
        _apply_independent_judgments(
            rows,
            model=args.judge_model,
            base_url=args.judge_url,
            batch_size=max(1, args.judge_batch_size),
            cache_path=Path(args.judge_cache),
        )

    report = _summarize(rows, args=args)
    REPORT_ROOT.mkdir(parents=True, exist_ok=True)
    out_path = Path(args.out) if args.out else REPORT_ROOT / f"qqma_memory_v2_hybrid_history_sim_{_stamp()}.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'ok': True, 'report_path': str(out_path), **report['summary']}, ensure_ascii=False, indent=2))
    return 0


def _build_cases(
    group_id: str,
    private_user_id: str,
    max_group: int,
    max_private: int,
    group_memory_days: int,
    *,
    sample_mode: str,
) -> list[HistoryCase]:
    group_entries = _read_recent_jsonl(MEMORY_ROOT / 'group_recent_context' / f'{group_id}.md')
    group_memory_entries = _read_group_memory(group_id, days=group_memory_days)
    private_entries = _read_recent_jsonl(MEMORY_ROOT / 'user_recent_context' / f'{private_user_id}.md')
    user_memory_entries = [
        entry for entry in _read_user_memory(private_user_id)
        if str(entry.get('group_id') or '').lower() in {'', 'private'}
    ]
    group_cases = _pick_cases(
        _dedupe_entries(group_memory_entries + group_entries),
        source='group_history',
        group_id=group_id,
        default_user_id='',
        limit=max_group,
        sample_mode=sample_mode,
    )
    private_pool = [
        entry for entry in private_entries
        if str(entry.get('user_id') or '') == private_user_id and str(entry.get('group_id') or '') == ''
    ]
    private_cases = _pick_cases(
        _dedupe_entries(user_memory_entries + private_pool),
        source='private_history',
        group_id='',
        default_user_id=private_user_id,
        limit=max_private,
        sample_mode=sample_mode,
    )
    return group_cases + private_cases


def _pick_cases(
    entries: list[dict[str, Any]],
    *,
    source: str,
    group_id: str,
    default_user_id: str,
    limit: int,
    sample_mode: str,
) -> list[HistoryCase]:
    positive: list[HistoryCase] = []
    negative: list[HistoryCase] = []
    for entry in entries:
        if entry.get('role') != 'user':
            continue
        text = _clean_query(str(entry.get('text') or ''))
        if not text:
            continue
        user_id = str(entry.get('user_id') or default_user_id or '')
        message_id = str(entry.get('message_id') or '')
        kind = _classify_query(text)
        case = HistoryCase(
            case_id=f"{source}:{message_id or len(positive) + len(negative)}",
            source=source,
            query=text,
            user_id=user_id,
            group_id=group_id,
            message_id=message_id,
            kind=kind,
            ts=str(entry.get('ts') or ''),
        )
        if kind == 'negative':
            negative.append(case)
        else:
            positive.append(case)

    max_neg = max(4, min(limit // 3, 20))
    max_pos = max(0, limit - max_neg)
    if sample_mode == 'spread':
        selected = _select_spread_by_kind(positive, max_pos) + _select_evenly(negative, max_neg)
    else:
        selected = positive[-max_pos:] + negative[-max_neg:]
    selected.sort(key=lambda case: case.ts)
    return selected[:limit]


def _run_case(case: HistoryCase, *, top_k: int, min_score: float) -> dict[str, Any]:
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
        top_k=top_k,
        min_score=min_score,
        query_plan=query_plan,
    )
    old_debug = compare.get('old_debug') if isinstance(compare.get('old_debug'), dict) else {}
    new_debug = compare.get('new_debug') if isinstance(compare.get('new_debug'), dict) else {}
    old_items = old_debug.get('items') if isinstance(old_debug.get('items'), list) else []
    new_items = new_debug.get('items') if isinstance(new_debug.get('items'), list) else []
    eval_gate = hybrid.build_l2_recall_gate({
        'raw_query': case.query,
        'query': case.query,
        'query_plan': query_plan,
        'target_user_ids': [],
        'resolved_subject_user_ids': [],
    })
    eval_expectation = _eval_expectation(case.kind, eval_gate=eval_gate)
    return {
        'case_id': case.case_id,
        'source': case.source,
        'message_id': case.message_id,
        'user_id': case.user_id,
        'group_id': case.group_id,
        'kind': case.kind,
        'eval_expectation': eval_expectation,
        'eval_gate_allowed': bool(eval_gate.get('allowed')),
        'eval_gate_reason': str(eval_gate.get('reason') or ''),
        'ts': case.ts,
        'query_preview': _preview(case.query),
        'recall_query_preview': _preview(recall_query),
        'old_ok': bool(old_debug.get('ok')),
        'new_ok': bool(new_debug.get('ok')),
        'old_returned_count': len(old_items),
        'new_returned_count': len(new_items),
        'old_elapsed_ms': int(old_debug.get('elapsed_ms') or 0),
        'new_elapsed_ms': int(new_debug.get('elapsed_ms') or 0),
        'overlap_ids': compare.get('overlap_ids') or [],
        'old_only_ids': compare.get('old_only_ids') or [],
        'new_only_ids': compare.get('new_only_ids') or [],
        'old_top': _item_digest(old_items[:top_k], case=case),
        'new_top': _item_digest(new_items[:top_k], case=case),
        'old_top1_overlap': _top_overlap(case.query, old_items),
        'new_top1_overlap': _top_overlap(case.query, new_items),
        'old_scope_warnings': _scope_warnings(old_items, case),
        'new_scope_warnings': _scope_warnings(new_items, case),
        'old_low_signal_fp': case.kind == 'negative' and bool(old_items),
        'new_low_signal_fp': case.kind == 'negative' and bool(new_items),
        'old_drop_reasons': old_debug.get('dropped_reasons') or {},
        'new_drop_reasons': new_debug.get('dropped_reasons') or {},
    }


def _summarize(rows: list[dict[str, Any]], *, args: argparse.Namespace) -> dict[str, Any]:
    old_lat = [int(row['old_elapsed_ms']) for row in rows]
    new_lat = [int(row['new_elapsed_ms']) for row in rows]
    negative_rows = [row for row in rows if row['kind'] == 'negative']
    positive_rows = [row for row in rows if row['kind'] != 'negative']
    recall_eligible_rows = [row for row in rows if row.get('eval_expectation') == 'recall_eligible']
    non_recall_rows = [row for row in rows if row.get('eval_expectation') == 'non_recall_chat']
    summary = {
        'case_count': len(rows),
        'group_case_count': sum(1 for row in rows if row['source'] == 'group_history'),
        'private_case_count': sum(1 for row in rows if row['source'] == 'private_history'),
        'positive_like_count': len(positive_rows),
        'negative_low_signal_count': len(negative_rows),
        'recall_eligible_count': len(recall_eligible_rows),
        'non_recall_chat_count': len(non_recall_rows),
        'old_returned_any_rate': _rate(row['old_returned_count'] > 0 for row in rows),
        'new_returned_any_rate': _rate(row['new_returned_count'] > 0 for row in rows),
        'old_top1_overlap_rate': _rate(row['old_top1_overlap'] for row in positive_rows),
        'new_top1_overlap_rate': _rate(row['new_top1_overlap'] for row in positive_rows),
        'old_recall_eligible_top1_overlap_rate': _rate(row['old_top1_overlap'] for row in recall_eligible_rows),
        'new_recall_eligible_top1_overlap_rate': _rate(row['new_top1_overlap'] for row in recall_eligible_rows),
        'old_non_recall_false_positive_rate': _rate(row['old_returned_count'] > 0 for row in non_recall_rows),
        'new_non_recall_false_positive_rate': _rate(row['new_returned_count'] > 0 for row in non_recall_rows),
        'old_low_signal_false_positive_rate': _rate(row['old_low_signal_fp'] for row in negative_rows),
        'new_low_signal_false_positive_rate': _rate(row['new_low_signal_fp'] for row in negative_rows),
        'old_scope_warning_count': sum(len(row['old_scope_warnings']) for row in rows),
        'new_scope_warning_count': sum(len(row['new_scope_warnings']) for row in rows),
        'old_p50_ms': _percentile(old_lat, 50),
        'new_p50_ms': _percentile(new_lat, 50),
        'old_p95_ms': _percentile(old_lat, 95),
        'new_p95_ms': _percentile(new_lat, 95),
        'old_total_returned': sum(int(row['old_returned_count']) for row in rows),
        'new_total_returned': sum(int(row['new_returned_count']) for row in rows),
        'new_only_case_count': sum(bool(row['new_only_ids']) for row in rows),
        'old_only_case_count': sum(bool(row['old_only_ids']) for row in rows),
    }
    judged = _independent_judge_summary(rows)
    if judged:
        summary['independent_judge'] = judged
    return {
        'schema_version': 'qqma_history_sim_eval_v1',
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'data_sources': {
            'group_recent_context': str(MEMORY_ROOT / 'group_recent_context' / f'{args.group_id}.md'),
            'group_memory_glob': str(MEMORY_ROOT / 'group_memory' / f'group_memory_{args.group_id}_*.md'),
            'user_recent_context': str(MEMORY_ROOT / 'user_recent_context' / f'{args.private_user_id}.md'),
            'user_memory': str(MEMORY_ROOT / 'user_memory' / f'{args.private_user_id}.md'),
        },
        'scope': {
            'group_id': args.group_id,
            'private_user_id': args.private_user_id,
            'max_group': args.max_group,
            'max_private': args.max_private,
            'group_memory_days': args.group_memory_days,
            'sample_mode': args.sample_mode,
            'date_range': _date_range(rows),
        },
        'backends': {
            'old': 'local_faiss',
            'new': 'qqma_hybrid_v2',
        },
        'top_k': args.top_k,
        'min_score': args.min_score,
        'quality_method': 'silver proxy: historical user utterances as queries; low-signal commands/emojis as negative probes; top1 lexical/entity overlap as approximate relevance, not human labels.',
        'promotion_metric_owner': 'independent semantic judge only; silver overlap and hybrid-gate-derived labels are diagnostics and must not promote a backend.',
        'summary': summary,
        'cases': rows,
    }


def _read_recent_jsonl(path: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not path.exists():
        return out
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line.startswith('- {'):
            continue
        try:
            value = json.loads(line[2:])
        except Exception:
            continue
        if isinstance(value, dict):
            out.append(value)
    return out


def _read_group_memory(group_id: str, *, days: int) -> list[dict[str, Any]]:
    paths = sorted((MEMORY_ROOT / 'group_memory').glob(f'group_memory_{group_id}_*.md'))[-max(1, days):]
    out: list[dict[str, Any]] = []
    for path in paths:
        for entry in _read_block_memory(path):
            if entry.get('source') != 'group_observed_chat':
                continue
            entry['group_id'] = group_id
            entry['role'] = 'user'
            out.append(entry)
    return out


def _read_user_memory(user_id: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for entry in _read_block_memory(MEMORY_ROOT / 'user_memory' / f'{user_id}.md'):
        if entry.get('source') not in {'live_user_turn', 'private_user_turn'}:
            continue
        entry['role'] = 'user'
        entry['user_id'] = str(entry.get('user_id') or user_id)
        out.append(entry)
    return out


def _read_block_memory(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    body: list[str] = []
    header_re = re.compile(r'^###\s+(.+)$')
    field_re = re.compile(r'^\[([^:\]]+):\s*(.*?)\]$')
    for raw in path.read_text(encoding='utf-8').splitlines():
        line = raw.rstrip('\n')
        header = header_re.match(line)
        if header:
            _finish_block(entries, current, body)
            current = {'ts': header.group(1).strip()}
            body = []
            continue
        if current is None:
            continue
        field = field_re.match(line.strip())
        if field:
            current[field.group(1).strip()] = field.group(2).strip()
            continue
        if line.strip() == '---':
            _finish_block(entries, current, body)
            current = None
            body = []
            continue
        if line.strip():
            body.append(line.strip())
    _finish_block(entries, current, body)
    return entries


def _finish_block(entries: list[dict[str, Any]], current: dict[str, Any] | None, body: list[str]) -> None:
    if not current:
        return
    text = '\n'.join(body).strip()
    if text:
        current['text'] = text
        entries.append(dict(current))


def _dedupe_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        key = str(entry.get('message_id') or '') or f"{entry.get('ts')}:{entry.get('text')}"
        if key in seen:
            continue
        seen.add(key)
        out.append(entry)
    return out


def _select_spread_by_kind(cases: list[HistoryCase], limit: int) -> list[HistoryCase]:
    if limit <= 0:
        return []
    by_kind: dict[str, list[HistoryCase]] = {'direct': [], 'recall_like': [], 'ambient': []}
    for case in cases:
        by_kind.setdefault(case.kind, []).append(case)
    selected: list[HistoryCase] = []
    selected.extend(_select_evenly(by_kind.get('direct', []), min(len(by_kind.get('direct', [])), max(1, limit // 5))))
    selected.extend(_select_evenly(by_kind.get('recall_like', []), min(len(by_kind.get('recall_like', [])), max(1, limit // 3))))
    remaining = limit - len(_dedupe_cases(selected))
    selected = _dedupe_cases(selected)
    if remaining > 0:
        selected.extend(_select_evenly(by_kind.get('ambient', []), remaining))
    remaining = limit - len(_dedupe_cases(selected))
    selected = _dedupe_cases(selected)
    if remaining > 0:
        already = {case.case_id for case in selected}
        leftovers = [case for case in cases if case.case_id not in already]
        selected.extend(_select_evenly(leftovers, remaining))
    return _dedupe_cases(selected)[:limit]


def _select_evenly(cases: list[HistoryCase], limit: int) -> list[HistoryCase]:
    if limit <= 0 or not cases:
        return []
    ordered = sorted(cases, key=lambda case: (_parse_ts(case.ts) or datetime.min.replace(tzinfo=timezone.utc), case.case_id))
    if len(ordered) <= limit:
        return ordered
    if limit == 1:
        return [ordered[-1]]
    indexes = [round(i * (len(ordered) - 1) / (limit - 1)) for i in range(limit)]
    out: list[HistoryCase] = []
    seen: set[int] = set()
    for index in indexes:
        index = max(0, min(len(ordered) - 1, index))
        if index in seen:
            continue
        seen.add(index)
        out.append(ordered[index])
    cursor = len(ordered) - 1
    while len(out) < limit and cursor >= 0:
        if cursor not in seen:
            out.append(ordered[cursor])
            seen.add(cursor)
        cursor -= 1
    return out[:limit]


def _dedupe_cases(cases: list[HistoryCase]) -> list[HistoryCase]:
    out: list[HistoryCase] = []
    seen: set[str] = set()
    for case in cases:
        if case.case_id in seen:
            continue
        seen.add(case.case_id)
        out.append(case)
    return out


def _clean_query(text: str) -> str:
    text = MEDIA_RE.sub(' ', text)
    text = re.sub(r'\s+', ' ', text).strip()
    if not text or len(text) > 120:
        return ''
    if SENSITIVE_RE.search(text):
        return ''
    return text


def _classify_query(text: str) -> str:
    compact = re.sub(r'\s+', '', text)
    if len(compact) <= 2 or _independent_non_recall_probe(text):
        return 'negative'
    if '@Alyx' in text or 'Alyx' in text:
        return 'direct'
    if re.search(r'(记得|还|刚刚|刚才|上条|主群|私聊|规则|为什么|怎么|什么|谁|哪里|工作|上班|军火库|sticker|图片|回复)', text):
        return 'recall_like'
    return 'ambient'


def _independent_non_recall_probe(text: str) -> bool:
    """Sampling stratum only. This deliberately does not call the hybrid gate."""
    compact = re.sub(r'\s+', '', AT_RE.sub('', MEDIA_RE.sub('', text))).lower()
    if not compact:
        return True
    if re.fullmatch(r'[\d#?？!！.,，。~～]+', compact):
        return True
    if re.fullmatch(r'(?:🦌|😂|🤣|😭|😅|😋|🥺|👍|👎|❤️|❤|喵|嗯|哦|好|行|确认|返回|取消)', compact):
        return True
    if re.fullmatch(r'(?:看鹿|鹿榜|签到|全体出动|挑战道馆|购买秘药\d*|使用秘药)', compact):
        return True
    return False


def _eval_expectation(kind: str, *, eval_gate: dict[str, Any]) -> str:
    if kind == 'negative':
        return 'non_recall_chat'
    return 'recall_eligible' if bool(eval_gate.get('allowed')) else 'non_recall_chat'


def _item_digest(items: list[dict[str, Any]], *, case: HistoryCase) -> list[dict[str, Any]]:
    return [
        {
            'id': str(item.get('id') or ''),
            'score': item.get('score'),
            'vector_score': item.get('vector_score'),
            'text_score': item.get('text_score'),
            'scope': item.get('scope'),
            'subject_user_id': item.get('subject_user_id'),
            'group_id': item.get('group_id'),
            'content_preview': _preview(str(item.get('content') or ''), limit=240),
            'source_ids': item.get('source_ids') or [],
            'query_overlap': _text_overlap(case.query, str(item.get('content') or '')),
        }
        for item in items
    ]


def _apply_independent_judgments(
    rows: list[dict[str, Any]],
    *,
    model: str,
    base_url: str,
    batch_size: int,
    cache_path: Path,
) -> None:
    cache = _load_judge_cache(cache_path)
    pending: list[tuple[dict[str, Any], str, dict[str, Any]]] = []
    for row in rows:
        case = _judge_case_payload(row)
        cache_key = _judge_cache_key(case, model=model)
        cached = cache.get(cache_key)
        if isinstance(cached, dict):
            row['independent_judgment'] = cached
        else:
            pending.append((row, cache_key, case))
    for offset in range(0, len(pending), batch_size):
        batch = pending[offset:offset + batch_size]
        results = _judge_batch([case for _, _, case in batch], model=model, base_url=base_url)
        by_case = {str(value.get('case_id') or ''): value for value in results if isinstance(value, dict)}
        for row, cache_key, case in batch:
            judgment = _normalize_judgment(by_case.get(case['case_id']), case=case, model=model)
            row['independent_judgment'] = judgment
            cache[cache_key] = judgment
        _write_judge_cache(cache_path, cache)


def _judge_case_payload(row: dict[str, Any]) -> dict[str, Any]:
    candidates: dict[str, str] = {}
    for key in ('old_top', 'new_top'):
        for item in row.get(key) or []:
            item_id = str(item.get('id') or '')
            content = str(item.get('content_preview') or '')
            if item_id and content:
                candidates[item_id] = content
    return {
        'case_id': str(row.get('case_id') or ''),
        'query': str(row.get('query_preview') or ''),
        'source': str(row.get('source') or ''),
        'candidates': [
            {'id': item_id, 'content': candidates[item_id]}
            for item_id in sorted(candidates)
        ],
    }


def _judge_cache_key(case: dict[str, Any], *, model: str) -> str:
    payload = json.dumps({'rubric': 'qqma_relevance_v1', 'model': model, **case}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def _judge_batch(cases: list[dict[str, Any]], *, model: str, base_url: str) -> list[dict[str, Any]]:
    system = (
        '你是独立的QQ聊天稳定记忆检索评审员。不要使用词面重合当作相关性，也不要猜测检索器分数。'
        '逐例判断：当前消息是否需要调用跨轮稳定记忆才能更好回答；若只是即时闲聊、命令、表情、菜单或无需历史事实，should_recall=false。'
        'relevant_ids只能选择真正能帮助回答当前消息、且主体/群作用域没有明显错位的候选；共享“之前/还是/数据/直接/Alyx”等泛词不算相关。'
        '若应该召回但候选中没有相关项，should_recall=true且relevant_ids=[]。只输出JSON。'
    )
    user = {
        'task': 'return judgments for every case',
        'output_schema': {
            'judgments': [{
                'case_id': 'string',
                'should_recall': 'boolean',
                'relevant_ids': ['candidate id'],
                'confidence': '0..1',
                'reason': 'brief Chinese reason',
            }],
        },
        'cases': cases,
    }
    body = json.dumps({
        'model': model,
        'stream': False,
        'format': 'json',
        'think': False,
        'options': {'temperature': 0, 'seed': 17},
        'messages': [
            {'role': 'system', 'content': system},
            {'role': 'user', 'content': json.dumps(user, ensure_ascii=False)},
        ],
    }, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(
        base_url.rstrip('/') + '/api/chat',
        data=body,
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=180) as response:
        payload = json.loads(response.read().decode('utf-8'))
    content = str(((payload.get('message') or {}).get('content')) or '{}')
    decoded = json.loads(content)
    values = decoded.get('judgments') if isinstance(decoded, dict) else []
    return values if isinstance(values, list) else []


def _normalize_judgment(value: Any, *, case: dict[str, Any], model: str) -> dict[str, Any]:
    value = value if isinstance(value, dict) else {}
    candidate_ids = {str(item.get('id') or '') for item in case.get('candidates') or []}
    relevant_ids = []
    for item_id in value.get('relevant_ids') or []:
        item_id = str(item_id or '')
        if item_id in candidate_ids and item_id not in relevant_ids:
            relevant_ids.append(item_id)
    try:
        confidence = max(0.0, min(1.0, float(value.get('confidence') or 0.0)))
    except (TypeError, ValueError):
        confidence = 0.0
    return {
        'label_source': f'ollama:{model}:qqma_relevance_v1',
        'should_recall': bool(value.get('should_recall')),
        'relevant_ids': relevant_ids,
        'confidence': round(confidence, 4),
        'reason': _preview(str(value.get('reason') or ''), limit=160),
    }


def _independent_judge_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    judged = [row for row in rows if isinstance(row.get('independent_judgment'), dict)]
    if not judged:
        return {}
    eligible = [row for row in judged if row['independent_judgment'].get('should_recall')]
    resolvable = [row for row in eligible if row['independent_judgment'].get('relevant_ids')]
    non_recall = [row for row in judged if not row['independent_judgment'].get('should_recall')]
    out: dict[str, Any] = {
        'case_count': len(judged),
        'group_case_count': sum(row.get('source') == 'group_history' for row in judged),
        'private_case_count': sum(row.get('source') == 'private_history' for row in judged),
        'should_recall_count': len(eligible),
        'resolvable_case_count': len(resolvable),
        'unresolved_should_recall_count': len(eligible) - len(resolvable),
        'non_recall_count': len(non_recall),
        'mean_judge_confidence': round(statistics.mean(float(row['independent_judgment'].get('confidence') or 0.0) for row in judged), 4),
    }
    for backend in ('old', 'new'):
        out[backend] = _backend_judge_metrics(resolvable, non_recall, backend=backend)
    return out


def _backend_judge_metrics(resolvable: list[dict[str, Any]], non_recall: list[dict[str, Any]], *, backend: str) -> dict[str, Any]:
    p1: list[bool] = []
    recalls: list[float] = []
    reciprocal_ranks: list[float] = []
    for row in resolvable:
        relevant = set(str(value) for value in row['independent_judgment'].get('relevant_ids') or [])
        ranked = [str(item.get('id') or '') for item in row.get(f'{backend}_top') or []]
        p1.append(bool(ranked) and ranked[0] in relevant)
        recalls.append(len(set(ranked[:5]) & relevant) / len(relevant))
        rank = next((index for index, item_id in enumerate(ranked[:5], start=1) if item_id in relevant), 0)
        reciprocal_ranks.append(1.0 / rank if rank else 0.0)
    return {
        'precision_at_1': round(sum(p1) / len(p1), 4) if p1 else 0.0,
        'recall_at_5': round(statistics.mean(recalls), 4) if recalls else 0.0,
        'mrr_at_5': round(statistics.mean(reciprocal_ranks), 4) if reciprocal_ranks else 0.0,
        'non_recall_false_positive_rate': _rate(row.get(f'{backend}_returned_count', 0) > 0 for row in non_recall),
    }


def _load_judge_cache(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def _write_judge_cache(path: Path, cache: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding='utf-8')


def _top_overlap(query: str, items: list[dict[str, Any]]) -> bool:
    if not items:
        return False
    return bool(_strong_text_overlap(query, str(items[0].get('content') or '')))


def _text_overlap(query: str, content: str) -> list[str]:
    terms = _terms(query)
    matched: list[str] = []
    for term in terms:
        if term and term in content and term not in matched:
            matched.append(term)
    return matched[:8]


def _strong_text_overlap(query: str, content: str) -> list[str]:
    return [term for term in _text_overlap(query, content) if term.lower() not in hybrid.WEAK_ANCHOR_TERMS]


def _terms(text: str) -> list[str]:
    cleaned = AT_RE.sub(' ', MEDIA_RE.sub(' ', text))
    cleaned = re.sub(r'[^\w\u4e00-\u9fff]+', ' ', cleaned)
    words = [w for w in cleaned.split() if len(w) >= 2 and not w.isdigit()]
    cjk = ''.join(re.findall(r'[\u4e00-\u9fff]', cleaned))
    grams = [cjk[i:i + 2] for i in range(max(0, len(cjk) - 1))]
    stop = {'什么', '怎么', '为什么', '有没有', '一下', '这个', '那个', '你们', '我们', '他们'}
    out: list[str] = []
    for term in words + grams:
        if term in stop or len(term) < 2:
            continue
        if term not in out:
            out.append(term)
    return out[:24]


def _scope_warnings(items: list[dict[str, Any]], case: HistoryCase) -> list[str]:
    warnings: list[str] = []
    for item in items:
        item_group = str(item.get('group_id') or '')
        item_subject = str(item.get('subject_user_id') or '')
        scope = str(item.get('scope') or '')
        item_id = str(item.get('id') or '')
        if case.group_id and item_group and item_group != case.group_id:
            warnings.append(f'{item_id}:group_mismatch:{item_group}')
        if not case.group_id and item_group:
            warnings.append(f'{item_id}:private_query_group_item:{item_group}')
        if not case.group_id and item_subject and item_subject != case.user_id and scope != 'global':
            warnings.append(f'{item_id}:private_subject_mismatch:{item_subject}')
    return warnings


def _date_range(rows: list[dict[str, Any]]) -> dict[str, str]:
    parsed = [_parse_ts(str(row.get('ts') or '')) for row in rows]
    parsed = [value for value in parsed if value is not None]
    if not parsed:
        return {'from': '', 'to': ''}
    return {'from': min(parsed).date().isoformat(), 'to': max(parsed).date().isoformat()}


def _parse_ts(value: str) -> datetime | None:
    value = value.strip()
    if not value:
        return None
    for candidate in (value, value.replace('Z', '+00:00')):
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    match = re.search(r'(\d{4}-\d{2}-\d{2})', value)
    if match:
        try:
            return datetime.fromisoformat(match.group(1)).replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _preview(text: str, limit: int = 80) -> str:
    text = SENSITIVE_RE.sub('[REDACTED]', text)
    text = re.sub(r'\s+', ' ', text).strip()
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _rate(values: Any) -> float:
    items = list(values)
    if not items:
        return 0.0
    return round(sum(1 for value in items if value) / len(items), 4)


def _percentile(values: list[int], pct: int) -> int:
    if not values:
        return 0
    if len(values) == 1:
        return values[0]
    if pct == 50:
        return int(statistics.median(values))
    values = sorted(values)
    index = min(len(values) - 1, max(0, round((pct / 100) * (len(values) - 1))))
    return int(values[index])


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')


if __name__ == '__main__':
    raise SystemExit(main())
