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

ALYX_ROOT = Path('/home/leon/OpenClawWorkspaces/AlyxInteractionRuntime')
if str(ALYX_ROOT) not in sys.path:
    sys.path.insert(0, str(ALYX_ROOT))

from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client  # noqa: E402

GROUP_ID = '111840729'
OPERATOR_USER_ID = '534612161'
SOURCE_LIST_PATH = ALYX_ROOT / 'artifacts' / 'main_group_hhc_audit' / '111840729_unbound_skipped_87_plus_8_list_20260621.txt'
WHITELIST_PATH = ALYX_ROOT / 'alyx_interaction_runtime' / 'state' / 'group_card_audit' / 'cleanup_whitelist.json'
LOG_PATH = ALYX_ROOT / 'alyx_interaction_runtime' / 'state' / 'group_card_audit' / 'cleanup_unbound_skipped_87_20260622.jsonl'
NOTICE_SOURCE = 'cleanup_unbound_skipped_87_20260622'

NOTICE_TEXT = (
    '你好，这里是 HHC 主群管理通知喵。\n\n'
    '你的主群群名片或 WOTB 绑定信息目前无法安全确认有效账号/分团身份，'
    '本轮按主群清理规则暂时从 111840729 主群移出。\n\n'
    '如果需要回主群，请先在外部交流群 894271601 或私聊 Alyx 补充正确 WOTB ID、分团信息并完成绑定；'
    '确认后可以重新申请。'
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _append_log(record: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps(record, ensure_ascii=False) + '\n')


def _load_source_rows() -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    pattern = re.compile(r'^(\d+)\.\s+(\d+)\s+\|\s+(.*?)\s+\|\s+query=(.*?)\s+\|\s+reason=(.*?)\s*$')
    for line in SOURCE_LIST_PATH.read_text(encoding='utf-8').splitlines():
        match = pattern.match(line)
        if not match:
            continue
        rows.append({
            'idx': match.group(1),
            'user_id': match.group(2),
            'source_card': match.group(3).strip(),
            'query': match.group(4).strip(),
            'reason': match.group(5).strip(),
        })
    return rows


def _load_whitelist() -> tuple[set[str], list[str]]:
    data = json.loads(WHITELIST_PATH.read_text(encoding='utf-8'))
    entries = data.get('entries') if isinstance(data, dict) else []
    prefixes = data.get('prefix_rules') if isinstance(data, dict) else []
    user_ids = {str(item.get('user_id') or '').strip() for item in entries if isinstance(item, dict)}
    prefix_values = [str(item.get('prefix') or '').strip() for item in prefixes if isinstance(item, dict) and str(item.get('prefix') or '').strip()]
    return {uid for uid in user_ids if uid}, [prefix for prefix in prefix_values if prefix]


def _member_data(response: dict[str, Any]) -> dict[str, Any]:
    body = response.get('body') if isinstance(response, dict) else {}
    data = body.get('data') if isinstance(body, dict) else {}
    return data if isinstance(data, dict) else {}


def _should_skip(uid: str, card: str, whitelist_ids: set[str], whitelist_prefixes: list[str]) -> str:
    if uid in whitelist_ids:
        return 'whitelisted_user_id'
    clean_card = str(card or '').strip()
    if any(clean_card.startswith(prefix) for prefix in whitelist_prefixes):
        return 'whitelisted_prefix'
    return ''


def _send_master(text: str, *, dry_run: bool) -> None:
    if dry_run:
        print(text)
        return
    get_snowluma_client().send_private_msg(OPERATOR_USER_ID, text)


def _send_notice(client: Any, uid: str) -> tuple[bool, str, dict[str, Any]]:
    temp_res = client.call_api(
        'send_private_msg',
        {'user_id': int(uid), 'group_id': int(GROUP_ID), 'message': NOTICE_TEXT},
        timeout=12,
    )
    if temp_res.get('ok'):
        return True, 'group_temporary_private', temp_res
    direct_res = client.send_private_msg(uid, NOTICE_TEXT)
    if direct_res.get('ok'):
        return True, 'direct_private', direct_res
    return False, 'notice_failed', {'temporary': temp_res, 'direct': direct_res}


def _target_rows(client: Any, rows: list[dict[str, str]], whitelist_ids: set[str], whitelist_prefixes: list[str]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    targets: list[dict[str, Any]] = []
    counts = {'source_rows': len(rows), 'whitelisted_user_id': 0, 'whitelisted_prefix': 0, 'not_in_group': 0, 'target': 0}
    for row in rows:
        uid = row['user_id']
        info_res = client.get_group_member_info(GROUP_ID, uid, no_cache=True)
        member = _member_data(info_res)
        if not info_res.get('ok') or not member:
            counts['not_in_group'] += 1
            _append_log({'ts': _now(), 'event': 'skip', 'reason': 'not_in_group_or_member_info_unavailable', **row, 'response': info_res})
            continue
        card = str(member.get('card') or row.get('source_card') or member.get('nickname') or '').strip()
        skip_reason = _should_skip(uid, card, whitelist_ids, whitelist_prefixes)
        if skip_reason:
            counts[skip_reason] += 1
            _append_log({'ts': _now(), 'event': 'skip', 'reason': skip_reason, **row, 'card': card, 'title': str(member.get('title') or '')})
            continue
        targets.append({**row, 'card': card, 'nickname': str(member.get('nickname') or ''), 'title': str(member.get('title') or ''), 'role': str(member.get('role') or '')})
    counts['target'] = len(targets)
    return targets, counts


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--limit', type=int, default=0)
    args = parser.parse_args()

    client = get_snowluma_client()
    whitelist_ids, whitelist_prefixes = _load_whitelist()
    rows = _load_source_rows()
    targets, counts = _target_rows(client, rows, whitelist_ids, whitelist_prefixes)
    if args.limit and args.limit > 0:
        targets = targets[:args.limit]

    summary = {
        'dry_run': bool(args.dry_run),
        'source_rows': counts['source_rows'],
        'whitelisted_user_id': counts['whitelisted_user_id'],
        'whitelisted_prefix': counts['whitelisted_prefix'],
        'not_in_group': counts['not_in_group'],
        'target_count': len(targets),
        'notice_sent': 0,
        'removed': 0,
        'skipped_notice_failed': 0,
        'failed_kick': 0,
    }
    _append_log({'ts': _now(), 'event': 'start', 'source': NOTICE_SOURCE, 'group_id': GROUP_ID, 'counts': counts, 'dry_run': bool(args.dry_run), 'limit': int(args.limit or 0)})
    _send_master(
        f"HHC 主群 87 跳过名单清理开始：目标 {len(targets)} 人，白名单 user_id 跳过 {counts['whitelisted_user_id']}，前缀跳过 {counts['whitelisted_prefix']}。",
        dry_run=bool(args.dry_run),
    )

    for target in targets:
        uid = target['user_id']
        if args.dry_run:
            _append_log({'ts': _now(), 'event': 'dry_run_target', **target})
            continue
        notice_ok, notice_method, notice_response = _send_notice(client, uid)
        _append_log({'ts': _now(), 'event': 'notice', 'user_id': uid, 'method': notice_method, 'ok': notice_ok, 'response': notice_response, **target})
        if not notice_ok:
            summary['skipped_notice_failed'] += 1
            continue
        summary['notice_sent'] += 1
        kick_res = client.call_api('set_group_kick', {'group_id': int(GROUP_ID), 'user_id': int(uid), 'reject_add_request': False}, timeout=12)
        if kick_res.get('ok'):
            summary['removed'] += 1
            event = 'removed'
        else:
            summary['failed_kick'] += 1
            event = 'failed_kick'
        _append_log({'ts': _now(), 'event': event, 'user_id': uid, 'response': kick_res, **target})
        time.sleep(0.35)

    _append_log({'ts': _now(), 'event': 'summary', **summary})
    _send_master(
        f"HHC 主群 87 跳过名单清理完成：通知 {summary['notice_sent']}，移出 {summary['removed']}，通知失败跳过 {summary['skipped_notice_failed']}，移出失败 {summary['failed_kick']}。日志：{LOG_PATH}",
        dry_run=bool(args.dry_run),
    )
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary['failed_kick'] == 0 and summary['skipped_notice_failed'] == 0 else 1


if __name__ == '__main__':
    raise SystemExit(main())
