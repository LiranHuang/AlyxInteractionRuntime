#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REQ_RE = re.compile(r'qqagent-(\d{10,13})')
ISO_KEYS = ('timestamp', 'started_at', 'last_tick_at', 'submitted_at', 'created_at', 'last_invite_at')
RUDE_KEYWORDS = (
    '臭杂鱼', '关你屁事', '哈你一脸', '蠢问题', '废物', '傻逼', '弱智', '滚', '去死', '你妈',
)


@dataclass
class Event:
    line: int
    event_type: str
    payload: dict[str, Any]
    ts_ms: int | None


def _parse_iso_ms(value: str) -> int | None:
    try:
        return int(datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp() * 1000)
    except Exception:
        return None


def _extract_ts_ms(payload: dict[str, Any]) -> int | None:
    ts = payload.get('timestamp_ms')
    if isinstance(ts, (int, float)):
        return int(ts)
    rid = str(payload.get('request_id') or '')
    m = REQ_RE.search(rid)
    if m:
        return int(m.group(1))
    for k in ISO_KEYS:
        v = payload.get(k)
        if isinstance(v, str) and v:
            parsed = _parse_iso_ms(v)
            if parsed is not None:
                return parsed
    return None


def load_events(path: Path, since_ms: int) -> list[Event]:
    out: list[Event] = []
    last_ts: int | None = None
    with path.open('r', encoding='utf-8', errors='ignore') as f:
        for idx, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            et = str(obj.get('event_type') or '').strip()
            payload = obj.get('payload') if isinstance(obj.get('payload'), dict) else {}
            ts = _extract_ts_ms(payload)
            if ts is not None:
                last_ts = ts
            if (ts if ts is not None else last_ts) and (ts if ts is not None else last_ts) >= since_ms:
                out.append(Event(idx, et, payload, ts if ts is not None else last_ts))
    return out


def p95(values: list[float]) -> float:
    if not values:
        return 0.0
    arr = sorted(values)
    i = int(round(0.95 * (len(arr) - 1)))
    return arr[i]


def bucket_seconds(sec: float) -> str:
    if sec < 10:
        return '<10s'
    if sec < 30:
        return '10-30s'
    if sec < 60:
        return '30-60s'
    if sec < 120:
        return '1-2m'
    if sec < 300:
        return '2-5m'
    return '>=5m'


def diagnostics(events: list[Event]) -> dict[str, Any]:
    submitted = [e for e in events if e.event_type == 'observed_non_at_qqma_submitted']
    replies = [e for e in events if e.event_type == 'qqma_mirror_output_handled']
    silences = [e for e in events if e.event_type == 'qqma_mirror_silence_suppressed']
    low_value = [e for e in events if e.event_type in {'observed_non_at_qqma_suppressed_low_value_game_troubleshooting', 'non_at_qqma_skipped_short'}]
    mention_events = [e for e in events if e.event_type == 'qqma_mirror_reply_mentions_resolved']

    group_submit = Counter(str(e.payload.get('group_id') or '') for e in submitted)
    group_reply = Counter(str(e.payload.get('group_id') or '').split(':')[-1] if str(e.payload.get('group_id') or '').startswith('group:') else str(e.payload.get('group_id') or '') for e in replies)

    intervals_by_group: dict[str, list[float]] = defaultdict(list)
    for g in set(str(e.payload.get('route_key') or '') for e in replies):
        arr = sorted(e.ts_ms for e in replies if str(e.payload.get('route_key') or '') == g and e.ts_ms)
        for a, b in zip(arr, arr[1:]):
            intervals_by_group[g].append((b - a) / 1000.0)

    all_intervals = [v for arr in intervals_by_group.values() for v in arr]
    dist = Counter(bucket_seconds(v) for v in all_intervals)

    rude_hits = []
    for e in replies:
        text = str(e.payload.get('reply_preview') or '')
        kw = [k for k in RUDE_KEYWORDS if k in text]
        if kw:
            rude_hits.append({'line': e.line, 'ts_ms': e.ts_ms, 'group': str(e.payload.get('group_id') or ''), 'keywords': kw, 'preview': text[:180]})

    mention_sender_true = sum(1 for e in mention_events if bool(e.payload.get('mention_sender')))

    per_group_rows = []
    for rk, arr in sorted(intervals_by_group.items(), key=lambda kv: len(kv[1]), reverse=True):
        if not arr:
            continue
        under60 = sum(1 for x in arr if x < 60)
        per_group_rows.append({
            'route_key': rk,
            'interval_count': len(arr),
            'avg_sec': round(sum(arr) / len(arr), 1),
            'p95_sec': round(p95(arr), 1),
            'under_60s_rate': round(under60 / len(arr), 3),
        })

    return {
        'window': {
            'submitted': len(submitted),
            'replies': len(replies),
            'silences': len(silences),
        },
        'rates': {
            'reply_rate': round((len(replies) / len(submitted)) if submitted else 0.0, 3),
            'low_value_rate': round((len(low_value) / len(submitted)) if submitted else 0.0, 3),
            'mention_hit_rate': round((mention_sender_true / len(replies)) if replies else 0.0, 3),
            'rude_hit_rate': round((len(rude_hits) / len(replies)) if replies else 0.0, 3),
        },
        'interval_distribution': dict(dist),
        'per_group_interval': per_group_rows,
        'top_groups': {
            'submitted': group_submit.most_common(10),
            'replied': group_reply.most_common(10),
        },
        'rude_samples': rude_hits[:20],
    }


def print_human(board: dict[str, Any]) -> None:
    w = board['window']
    r = board['rates']
    print('=== QQMA旁听诊断看板 ===')
    print(f"submitted={w['submitted']} replies={w['replies']} silences={w['silences']}")
    print(f"reply_rate={r['reply_rate']:.3f} low_value_rate={r['low_value_rate']:.3f} mention_hit_rate={r['mention_hit_rate']:.3f} rude_hit_rate={r['rude_hit_rate']:.3f}")
    print('\n[每群回复间隔分布]')
    for k in ['<10s', '10-30s', '30-60s', '1-2m', '2-5m', '>=5m']:
        print(f'- {k}: {board["interval_distribution"].get(k, 0)}')
    print('\n[每群间隔统计 Top]')
    for row in board['per_group_interval'][:10]:
        print(f"- {row['route_key']}: n={row['interval_count']} avg={row['avg_sec']}s p95={row['p95_sec']}s <60s={row['under_60s_rate']:.1%}")
    if board['rude_samples']:
        print('\n[攻击性命中样本]')
        for it in board['rude_samples'][:8]:
            ts = datetime.fromtimestamp((it['ts_ms'] or 0) / 1000, timezone.utc).isoformat() if it.get('ts_ms') else 'unknown'
            print(f"- {ts} g={it['group']} kw={','.join(it['keywords'])} :: {it['preview']}")


def main() -> int:
    ap = argparse.ArgumentParser(description='QQMA observed-lane diagnostics dashboard')
    ap.add_argument('--audit', default='logs/audit.jsonl', help='path to audit jsonl')
    ap.add_argument('--hours', type=float, default=5.0, help='lookback hours')
    ap.add_argument('--json', action='store_true', help='json output')
    args = ap.parse_args()

    audit = Path(args.audit)
    if not audit.exists():
        print(f'ERROR: audit file not found: {audit}', file=sys.stderr)
        return 2
    since_ms = int(time.time() * 1000 - args.hours * 3600 * 1000)
    ev = load_events(audit, since_ms)
    board = diagnostics(ev)
    board['lookback_hours'] = args.hours
    board['generated_at_utc'] = datetime.now(timezone.utc).isoformat()
    if args.json:
        print(json.dumps(board, ensure_ascii=False, indent=2))
    else:
        print_human(board)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
