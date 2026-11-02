#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ALYX_ROOT = Path('/home/leon/OpenClawWorkspaces/AlyxInteractionRuntime')
if str(ALYX_ROOT) not in sys.path:
    sys.path.insert(0, str(ALYX_ROOT))

from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client  # noqa: E402

GROUP_ID = '111840729'
OPERATOR_USER_ID = '534612161'
WHITELIST_PATH = ALYX_ROOT / 'alyx_interaction_runtime' / 'state' / 'group_card_audit' / 'cleanup_whitelist.json'
LOG_PATH = ALYX_ROOT / 'alyx_interaction_runtime' / 'state' / 'group_card_audit' / 'cleanup_execute_20260616_0000.jsonl'
NOTICE_SOURCE = 'main_group_cleanup_execute_20260616_0000'

TARGETS = [
    '3847806368',
    '3585677445',
    '3493745393',
    '3424039254',
    '3147251097',
    '3142313445',
    '3080387121',
    '2795508710',
    '2748169601',
    '1939746301',
    '2453363153',
    '2369017221',
    '2237083904',
    '2227548952',
    '3607119164',
    '3412098968',
    '2065792248',
    '1761587745',
    '1455592853',
    '499262879',
    '1377144043',
    '859696914',
    '918107154',
    '1214217199',
    '982887396',
    '2186538776',
    '1784533881',
    '771890312',
    '2061831266',
    '1955581326',
    '257453379',
    '364663845',
    '527741492',
    '51695135',
    '2094007311',
    '907253694',
    '337668337',
    '58971388',
    '1686723730',
    '1491803380',
    '280049107',
    '570919048',
    '1262563006',
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_whitelist() -> tuple[set[str], list[str]]:
    try:
        data = json.loads(WHITELIST_PATH.read_text(encoding='utf-8'))
    except Exception:
        return set(), []
    entries = data.get('entries') if isinstance(data, dict) else []
    prefixes = data.get('prefix_rules') if isinstance(data, dict) else []
    user_ids = {str(item.get('user_id') or '').strip() for item in entries if isinstance(item, dict)}
    prefix_values = [str(item.get('prefix') or '').strip() for item in prefixes if isinstance(item, dict) and str(item.get('prefix') or '').strip()]
    return {uid for uid in user_ids if uid}, prefix_values


def _append_log(record: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps(record, ensure_ascii=False) + '\n')


def _member_data(response: dict[str, Any]) -> dict[str, Any]:
    body = response.get('body') if isinstance(response, dict) else {}
    data = body.get('data') if isinstance(body, dict) else {}
    return data if isinstance(data, dict) else {}


def _send_master(text: str, *, dry_run: bool) -> None:
    if dry_run:
        print(text)
        return
    get_snowluma_client().send_private_msg(OPERATOR_USER_ID, text)


def _should_skip(uid: str, card: str, whitelist_ids: set[str], whitelist_prefixes: list[str]) -> str:
    if uid in whitelist_ids:
        return 'whitelisted_user_id'
    clean_card = str(card or '').strip()
    if any(clean_card.startswith(prefix) for prefix in whitelist_prefixes):
        return 'whitelisted_prefix'
    return ''


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()

    client = get_snowluma_client()
    whitelist_ids, whitelist_prefixes = _load_whitelist()
    summary = {'target_count': len(TARGETS), 'removed': 0, 'skipped': 0, 'failed': 0, 'dry_run': bool(args.dry_run)}
    _append_log({'ts': _now(), 'event': 'start', 'source': NOTICE_SOURCE, 'group_id': GROUP_ID, 'target_count': len(TARGETS), 'dry_run': bool(args.dry_run)})
    _send_master(f'HHC 主群 24:00 清理开始执行：目标 {len(TARGETS)} 人。', dry_run=bool(args.dry_run))

    for uid in TARGETS:
        info_res = client.get_group_member_info(GROUP_ID, uid, no_cache=True)
        member = _member_data(info_res)
        card = str(member.get('card') or member.get('nickname') or '')
        skip_reason = _should_skip(uid, card, whitelist_ids, whitelist_prefixes)
        if skip_reason:
            summary['skipped'] += 1
            _append_log({'ts': _now(), 'event': 'skip', 'user_id': uid, 'reason': skip_reason, 'card': card})
            continue
        if not info_res.get('ok') or not member:
            summary['skipped'] += 1
            _append_log({'ts': _now(), 'event': 'skip', 'user_id': uid, 'reason': 'not_in_group_or_member_info_unavailable', 'response': info_res})
            continue
        if args.dry_run:
            summary['skipped'] += 1
            _append_log({'ts': _now(), 'event': 'dry_run_would_kick', 'user_id': uid, 'card': card})
            continue
        res = client.call_api('set_group_kick', {'group_id': int(GROUP_ID), 'user_id': int(uid), 'reject_add_request': False}, timeout=12)
        if res.get('ok'):
            summary['removed'] += 1
            event = 'removed'
        else:
            summary['failed'] += 1
            event = 'failed'
        _append_log({'ts': _now(), 'event': event, 'user_id': uid, 'card': card, 'response': res})
        time.sleep(0.35)

    _append_log({'ts': _now(), 'event': 'summary', **summary})
    _send_master(
        f"HHC 主群 24:00 清理执行完成：移出 {summary['removed']}，跳过 {summary['skipped']}，失败 {summary['failed']}。日志：{LOG_PATH}",
        dry_run=bool(args.dry_run),
    )
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary['failed'] == 0 else 1


if __name__ == '__main__':
    raise SystemExit(main())
