#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

QQAGENT_ROOT = Path('/home/leon/OpenClawWorkspaces/QQAgent')
QQMA_ROOT = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent')
if str(QQAGENT_ROOT) not in sys.path:
    sys.path.insert(0, str(QQAGENT_ROOT))

from qq_agent_service.app.outbound_service import send_group_reply  # noqa: E402
from qq_agent_service.app.wotb_blitzstars_client import BlitzStarsClient  # noqa: E402
from qq_agent_service.skills.group_card_audit import _list_group_members  # noqa: E402

DEFAULT_GROUP_ID = '111840729'
BOT_USER_ID = '2267236706'
OUT_DIR = QQAGENT_ROOT / 'artifacts' / 'main_group_hhc_audit'


def _load_managed_tags() -> set[str]:
    cfg_path = QQAGENT_ROOT / 'qq_agent_service' / 'config' / 'config.yaml'
    cfg = yaml.safe_load(cfg_path.read_text(encoding='utf-8')) or {}
    wotb_cfg = cfg.get('wotb_identity', {}) if isinstance(cfg, dict) else {}
    tags = {str(x).strip().upper() for x in (wotb_cfg.get('managed_clan_tags') or []) if str(x).strip()}
    return tags


def _is_hhc_family(tag: str) -> bool:
    value = str(tag or '').strip().upper()
    return value == 'HHC' or value.startswith('HHC-')


def _load_bindings() -> dict[str, Any]:
    path = QQMA_ROOT / 'memory' / 'wotb' / 'bindings.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    bucket = data.get('global') if isinstance(data.get('global'), dict) else data
    return bucket if isinstance(bucket, dict) else {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def run_scan(group_id: str, *, delay_seconds: float = 0.08) -> dict[str, Any]:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    raw_path = OUT_DIR / f'{group_id}_hhc_binding_audit_{stamp}.jsonl'
    summary_path = OUT_DIR / f'{group_id}_hhc_binding_audit_{stamp}_summary.json'
    family_summary_path = OUT_DIR / f'{group_id}_hhc_binding_audit_{stamp}_hhc_family_summary.json'
    latest_summary_path = OUT_DIR / f'{group_id}_hhc_binding_audit_latest_summary.json'
    latest_family_path = OUT_DIR / f'{group_id}_hhc_binding_audit_latest_hhc_family_summary.json'

    members, error = _list_group_members(group_id, refresh=True)
    if error:
        raise RuntimeError(error)
    bindings = _load_bindings()
    managed_tags = _load_managed_tags()

    summary = {
        'group_id': group_id,
        'started_at': datetime.now(timezone.utc).isoformat(),
        'managed_tags': sorted(managed_tags),
        'total_members': len(members),
        'bound_records': 0,
        'live_queried': 0,
        'in_config_managed_tags': 0,
        'not_in_config_managed_tags': 0,
        'not_in_clan': 0,
        'unbound': 0,
        'query_failed': 0,
        'skipped_bot': 0,
        'output_jsonl': str(raw_path),
    }
    family = {
        'group_id': group_id,
        'started_at': summary['started_at'],
        'total_members': len(members),
        'bound_records': 0,
        'live_queried': 0,
        'in_hhc_family': 0,
        'outside_hhc_family': 0,
        'not_in_clan': 0,
        'unbound': 0,
        'query_failed': 0,
        'skipped_bot': 0,
        'source_jsonl': str(raw_path),
    }

    with BlitzStarsClient() as client, raw_path.open('w', encoding='utf-8') as f:
        for member in members:
            uid = str(member.get('user_id') or '').strip()
            card = str(member.get('card') or '').strip()
            nickname = str(member.get('nickname') or '').strip()
            if uid == BOT_USER_ID:
                summary['skipped_bot'] += 1
                family['skipped_bot'] += 1
                f.write(json.dumps({'status': 'skipped_bot', 'user_id': uid, 'card': card, 'nickname': nickname}, ensure_ascii=False) + '\n')
                continue
            binding = bindings.get(uid)
            if not isinstance(binding, dict):
                summary['unbound'] += 1
                family['unbound'] += 1
                f.write(json.dumps({'status': 'unbound', 'user_id': uid, 'card': card, 'nickname': nickname}, ensure_ascii=False) + '\n')
                continue
            summary['bound_records'] += 1
            family['bound_records'] += 1
            account_id = str(binding.get('account_id') or binding.get('player_id') or '').strip()
            server = str(binding.get('region') or binding.get('server') or 'asia').strip().lower() or 'asia'
            row = {
                'user_id': uid,
                'card': card,
                'nickname': nickname,
                'account_nickname': str(binding.get('nickname') or ''),
                'account_id': account_id,
                'server': server,
            }
            if not account_id:
                summary['query_failed'] += 1
                family['query_failed'] += 1
                row.update({'status': 'query_failed', 'error': 'binding_missing_account_id'})
                f.write(json.dumps(row, ensure_ascii=False) + '\n')
                continue
            try:
                info = client.fetch_clan_member_role(server, None, account_id)
            except Exception as exc:
                info = {'ok': False, 'error': f'{exc.__class__.__name__}: {exc}'}
            summary['live_queried'] += 1
            family['live_queried'] += 1
            if info.get('ok'):
                tag = str(info.get('clan_tag') or '').strip().upper()
                row.update({
                    'clan_tag': tag,
                    'clan_name': str(info.get('clan_name') or ''),
                    'role': str(info.get('role') or ''),
                    'joined_at': info.get('joined_at'),
                })
                if tag in managed_tags:
                    summary['in_config_managed_tags'] += 1
                    row['status'] = 'in_hhc'
                else:
                    summary['not_in_config_managed_tags'] += 1
                    row['status'] = 'not_in_hhc'
                if _is_hhc_family(tag):
                    family['in_hhc_family'] += 1
                else:
                    family['outside_hhc_family'] += 1
            else:
                err = str(info.get('error') or 'unknown')
                row['error'] = err
                if err == 'player_not_in_clan':
                    summary['not_in_clan'] += 1
                    family['not_in_clan'] += 1
                    row['status'] = 'not_in_clan'
                else:
                    summary['query_failed'] += 1
                    family['query_failed'] += 1
                    row['status'] = 'query_failed'
            f.write(json.dumps(row, ensure_ascii=False) + '\n')
            time.sleep(max(0.0, delay_seconds))

    finished_at = datetime.now(timezone.utc).isoformat()
    summary['finished_at'] = finished_at
    family['finished_at'] = finished_at
    family['raw_config_managed_summary'] = str(summary_path)
    _write_json(summary_path, summary)
    _write_json(family_summary_path, family)
    _write_json(latest_summary_path, summary)
    _write_json(latest_family_path, family)
    return {'summary_path': str(summary_path), 'family_summary_path': str(family_summary_path), **family}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--group-id', default=DEFAULT_GROUP_ID)
    parser.add_argument('--delay-seconds', type=float, default=0.08)
    parser.add_argument('--notify-group', default='')
    args = parser.parse_args()

    result = run_scan(str(args.group_id), delay_seconds=float(args.delay_seconds))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if str(args.notify_group or '').strip():
        text = (
            'HHC 主群绑定复扫完成喵。\n'
            f"总人数：{result['total_members']}\n"
            f"绑定记录：{result['bound_records']}；live 查询：{result['live_queried']}\n"
            f"HHC 家族：{result['in_hhc_family']}；外团：{result['outside_hhc_family']}；无军团：{result['not_in_clan']}\n"
            f"未绑定：{result['unbound']}；查询失败：{result['query_failed']}\n"
            f"报告：{result['family_summary_path']}"
        )
        send_group_reply(str(args.notify_group), text, source='scheduled_main_group_hhc_binding_scan')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
