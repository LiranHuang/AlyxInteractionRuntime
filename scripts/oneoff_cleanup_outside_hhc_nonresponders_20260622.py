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
REPORT_PATH = ALYX_ROOT / 'artifacts' / 'main_group_hhc_audit' / '111840729_outside_hhc_family_private_replies_20260622.json'
LOG_PATH = ALYX_ROOT / 'artifacts' / 'main_group_hhc_audit' / '111840729_outside_hhc_family_cleanup_nonresponders_20260622.jsonl'
SOLD_ACCOUNT_USER_ID = '768571962'

NOTICE_TEXT_DEFAULT = (
    '你好，这里是 HHC 主群管理通知喵。\n\n'
    '昨天已私聊询问是否有回 HHC 的意愿，但截至今天仍未收到你的私聊回复。'
    '本轮先按外团成员清理规则暂时从 111840729 主群移出。\n\n'
    '如果后续想回 HHC，请在外部交流群 894271601 或私聊 Alyx 补充当前 WOTB ID、活跃情况和想去的分团；'
    '确认后可以重新申请。'
)

NOTICE_TEXT_SOLD_ACCOUNT = (
    '你好，这里是 HHC 主群管理通知喵。\n\n'
    '你已说明群名片对应账号现在不是本人在玩。'
    '本轮先按主群身份清理规则暂时从 111840729 主群移出。\n\n'
    '如果后续使用自己的账号回 HHC，请在外部交流群 894271601 或私聊 Alyx 补充当前 WOTB ID、活跃情况和想去的分团；'
    '确认后可以重新申请。'
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _append_log(record: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps(record, ensure_ascii=False) + '\n')


def _load_targets() -> list[dict[str, Any]]:
    report = json.loads(REPORT_PATH.read_text(encoding='utf-8'))
    targets: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in report.get('not_responded') or []:
        if not isinstance(item, dict):
            continue
        uid = str(item.get('user_id') or '').strip()
        if not uid or uid in seen:
            continue
        seen.add(uid)
        targets.append({**item, 'cleanup_reason': 'no_private_reply'})
    for item in report.get('responded') or []:
        if not isinstance(item, dict):
            continue
        uid = str(item.get('user_id') or '').strip()
        if uid == SOLD_ACCOUNT_USER_ID and uid not in seen:
            seen.add(uid)
            targets.append({**item, 'cleanup_reason': 'sold_account'})
    return targets


def _member_data(response: dict[str, Any]) -> dict[str, Any]:
    body = response.get('body') if isinstance(response, dict) else {}
    data = body.get('data') if isinstance(body, dict) else {}
    return data if isinstance(data, dict) else {}


def _send_notice(client: Any, uid: str, text: str) -> tuple[bool, str, dict[str, Any]]:
    temp_res = client.call_api(
        'send_private_msg',
        {'user_id': int(uid), 'group_id': int(GROUP_ID), 'message': text},
        timeout=12,
    )
    if temp_res.get('ok'):
        return True, 'group_temporary_private', temp_res
    direct_res = client.send_private_msg(uid, text)
    if direct_res.get('ok'):
        return True, 'direct_private', direct_res
    return False, 'notice_failed', {'temporary': temp_res, 'direct': direct_res}


def _send_master(text: str, *, dry_run: bool) -> None:
    if dry_run:
        print(text)
        return
    get_snowluma_client().send_private_msg(OPERATOR_USER_ID, text)


def _notice_text(target: dict[str, Any]) -> str:
    if target.get('cleanup_reason') == 'sold_account':
        return NOTICE_TEXT_SOLD_ACCOUNT
    return NOTICE_TEXT_DEFAULT


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--limit', type=int, default=0)
    args = parser.parse_args()

    targets = _load_targets()
    if args.limit and args.limit > 0:
        targets = targets[:args.limit]

    client = get_snowluma_client()
    summary = {
        'dry_run': bool(args.dry_run),
        'target_count': len(targets),
        'notice_sent': 0,
        'removed': 0,
        'not_in_group': 0,
        'skipped_notice_failed': 0,
        'failed_kick': 0,
        'verify_remaining': 0,
    }
    _append_log({'ts': _now(), 'event': 'start', 'group_id': GROUP_ID, 'report': str(REPORT_PATH), 'target_count': len(targets), 'dry_run': bool(args.dry_run)})
    _send_master(f'HHC 主群外团未回复清理开始：目标 {len(targets)} 人。', dry_run=bool(args.dry_run))

    for target in targets:
        uid = str(target.get('user_id') or '').strip()
        if not uid:
            continue
        info_res = client.get_group_member_info(GROUP_ID, uid, no_cache=True)
        member = _member_data(info_res)
        if not info_res.get('ok') or not member:
            summary['not_in_group'] += 1
            _append_log({'ts': _now(), 'event': 'skip_not_in_group', 'user_id': uid, 'response': info_res, **target})
            continue

        target_info = {
            **target,
            'user_id': uid,
            'live_card': str(member.get('card') or ''),
            'live_nickname': str(member.get('nickname') or ''),
            'live_role': str(member.get('role') or ''),
            'live_title': str(member.get('title') or ''),
        }
        if args.dry_run:
            _append_log({'ts': _now(), 'event': 'dry_run_target', **target_info})
            continue

        notice_ok, notice_method, notice_response = _send_notice(client, uid, _notice_text(target_info))
        _append_log({'ts': _now(), 'event': 'notice', 'ok': notice_ok, 'method': notice_method, 'response': notice_response, **target_info})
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
        _append_log({'ts': _now(), 'event': event, 'response': kick_res, **target_info})
        time.sleep(0.35)

    if not args.dry_run:
        remaining = 0
        for target in targets:
            uid = str(target.get('user_id') or '').strip()
            if not uid:
                continue
            info_res = client.get_group_member_info(GROUP_ID, uid, no_cache=True)
            member = _member_data(info_res)
            if info_res.get('ok') and member:
                remaining += 1
                _append_log({'ts': _now(), 'event': 'verify_remaining', 'user_id': uid, 'response': info_res})
        summary['verify_remaining'] = remaining

    _append_log({'ts': _now(), 'event': 'summary', **summary})
    _send_master(
        f"HHC 主群外团未回复清理完成：通知 {summary['notice_sent']}，移出 {summary['removed']}，"
        f"已不在群 {summary['not_in_group']}，通知失败跳过 {summary['skipped_notice_failed']}，"
        f"移出失败 {summary['failed_kick']}，复核剩余 {summary['verify_remaining']}。日志：{LOG_PATH}",
        dry_run=bool(args.dry_run),
    )
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary['skipped_notice_failed'] == 0 and summary['failed_kick'] == 0 and summary['verify_remaining'] == 0 else 1


if __name__ == '__main__':
    raise SystemExit(main())
