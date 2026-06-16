#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

QQAGENT_ROOT = Path('/home/leon/OpenClawWorkspaces/QQAgent')
if str(QQAGENT_ROOT) not in sys.path:
    sys.path.insert(0, str(QQAGENT_ROOT))

from qq_agent_service.app.config_service import get_wotb_bindings_path  # noqa: E402
from qq_agent_service.skills import wotb_stats  # noqa: E402
from qq_agent_service.skills.group_card_audit import _list_group_members, parse_group_card  # noqa: E402

GROUP_ID = '111840729'
OPERATOR_USER_ID = '534612161'
BOT_USER_ID = '2267236706'
LOG_PATH = QQAGENT_ROOT / 'qq_agent_service' / 'state' / 'group_card_audit' / 'wotb_bind_unbound_20260616.jsonl'
GAME_ID_PATTERN = re.compile(r'^[A-Za-z0-9_-]{3,32}$')
DIVISION_PATTERN = re.compile(r'^(?:HHC总部|总部|HHC|[A-Z]团)')
MARKER_PREFIX = '【未按正确格式命名】'


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _append_log(record: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps(record, ensure_ascii=False) + '\n')


def _load_bindings() -> dict[str, Any]:
    try:
        data = json.loads(get_wotb_bindings_path().read_text(encoding='utf-8'))
    except Exception:
        return {}
    bucket = data.get('global') if isinstance(data.get('global'), dict) else {}
    return bucket if isinstance(bucket, dict) else {}


def _has_binding(bucket: dict[str, Any], user_id: str) -> bool:
    return isinstance(bucket.get(str(user_id)), dict)


def _normalize_identity(value: str) -> str:
    normalizer = getattr(wotb_stats, '_normalize_identity_token', None)
    if callable(normalizer):
        return str(normalizer(value))
    return re.sub(r'[^a-z0-9]', '', str(value or '').lower())


def _candidate_names(candidate: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for key in ('canonical_nickname', 'display_nickname', 'nickname', 'name', 'query_variant'):
        value = str(candidate.get(key) or '').strip()
        if value:
            names.append(value)
    profile = candidate.get('_profile_bundle', {}).get('profile') if isinstance(candidate.get('_profile_bundle'), dict) else {}
    if isinstance(profile, dict):
        value = str(profile.get('nickname') or '').strip()
        if value:
            names.append(value)
    return names


def _pick_unique_exact(query: str, candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    qnorm = _normalize_identity(query)
    exact = []
    for candidate in candidates:
        if any(_normalize_identity(name) == qnorm for name in _candidate_names(candidate)):
            exact.append(candidate)
    if len(exact) == 1:
        return exact[0]
    return None


def _clean_card_for_tokens(card: str) -> str:
    text = str(card or '').strip()
    if text.startswith(MARKER_PREFIX):
        text = text[len(MARKER_PREFIX):].strip()
    for prefix in ('缺少游戏ID', '缺少合法ID', '非军团成员', '非军团'):
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
    text = (
        text.replace('＿', '_')
        .replace('—', '-')
        .replace('–', '-')
        .replace('－', '-')
        .replace('／', '/')
        .replace('｜', ' ')
    )
    text = re.sub(r'[（(【\\[].*?[）)】\\]]', ' ', text)
    text = DIVISION_PATTERN.sub('', text).strip()
    text = re.sub(r'^(?:团长|团副|副团|军团长|副军团长|军团副)', '', text).strip()
    return text


def _candidate_queries(card: str) -> list[str]:
    parsed = parse_group_card(str(card or ''))
    values: list[str] = []
    parsed_gid = str(parsed.get('game_id') or '').strip()
    clean = _clean_card_for_tokens(card)
    tokens = re.findall(r'[A-Za-z0-9_-]{3,32}', clean)
    for token in reversed(tokens):
        if GAME_ID_PATTERN.fullmatch(token) and token.upper() not in {'WOTB', 'HHC'}:
            values.append(token)
    if parsed_gid and parsed_gid.upper() not in {'WOTB', 'HHC'}:
        values.append(parsed_gid)
    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        norm = _normalize_identity(value)
        if norm and norm not in seen:
            seen.add(norm)
            deduped.append(value)
    return deduped


def _resolve_bind_candidate(user_id: str, queries: list[str]) -> tuple[str, dict[str, Any] | None, str]:
    for query in queries:
        try:
            candidates = list(wotb_stats.resolve_wotb_account_candidates(
                query,
                context='proxy_bind',
                requester_id=OPERATOR_USER_ID,
                target_user_id=user_id,
                preferred_region='asia',
            ) or [])
        except Exception as exc:
            return query, None, f'resolve_error:{exc.__class__.__name__}'
        if not candidates:
            continue
        chosen = _pick_unique_exact(query, candidates)
        if chosen:
            return query, chosen, ''
        if len(candidates) > 1:
            return query, None, 'ambiguous_candidates'
        return query, None, 'no_exact_candidate'
    return '', None, 'not_found'


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--limit', type=int, default=0)
    args = parser.parse_args()

    members, error = _list_group_members(GROUP_ID, refresh=True)
    if error:
        raise SystemExit(error)
    bindings = _load_bindings()
    rows = [m for m in members if not _has_binding(bindings, str(m.get('user_id') or ''))]
    if args.limit > 0:
        rows = rows[: args.limit]

    summary = {
        'total_members': len(members),
        'unbound_seen': len(rows),
        'dry_run': bool(args.dry_run),
        'bound': 0,
        'would_bind': 0,
        'skipped_no_query': 0,
        'skipped_unresolved': 0,
        'failed': 0,
    }
    _append_log({'ts': _now(), 'event': 'start', **summary})

    for member in rows:
        uid = str(member.get('user_id') or '').strip()
        card = str(member.get('card') or member.get('nickname') or '').strip()
        queries = _candidate_queries(card)
        if uid == BOT_USER_ID or not queries:
            summary['skipped_no_query'] += 1
            _append_log({'ts': _now(), 'event': 'skip_no_query', 'user_id': uid, 'card': card, 'queries': queries})
            continue
        query, chosen, reason = _resolve_bind_candidate(uid, queries)
        if not chosen:
            summary['skipped_unresolved'] += 1
            _append_log({'ts': _now(), 'event': 'skip_unresolved', 'user_id': uid, 'card': card, 'queries': queries, 'query': query, 'reason': reason})
            continue
        if args.dry_run:
            summary['would_bind'] += 1
            _append_log({'ts': _now(), 'event': 'dry_run_would_bind', 'user_id': uid, 'card': card, 'query': query, 'nickname': str(chosen.get('nickname') or chosen.get('canonical_nickname') or '')})
            continue
        context = {
            'scene': 'group',
            'group_id': GROUP_ID,
            'user_id': OPERATOR_USER_ID,
            'sender_card': 'M团 LeonYellow',
            'display_name': 'LeonYellow',
            'nickname': 'LeonYellow',
        }
        try:
            reply = wotb_stats._finalize_bind_candidate(
                context,
                uid,
                chosen,
                target_display_name=card or str(member.get('nickname') or uid),
                allow_replace=False,
                bypass_daily_limit=True,
            )
        except Exception as exc:
            summary['failed'] += 1
            _append_log({'ts': _now(), 'event': 'failed', 'user_id': uid, 'card': card, 'query': query, 'error': f'{exc.__class__.__name__}: {exc}'})
            continue
        summary['bound'] += 1
        _append_log({'ts': _now(), 'event': 'bound', 'user_id': uid, 'card': card, 'query': query, 'reply_preview': str(reply)[:240]})
        time.sleep(0.25)

    _append_log({'ts': _now(), 'event': 'summary', **summary})
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary['failed'] == 0 else 1


if __name__ == '__main__':
    raise SystemExit(main())
