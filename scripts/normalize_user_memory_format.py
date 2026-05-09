#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path('/home/leon/OpenClawWorkspaces')
QQAGENT_ROOT = ROOT / 'QQAgent'
if str(QQAGENT_ROOT) not in sys.path:
    sys.path.insert(0, str(QQAGENT_ROOT))

from qq_agent_service.app.user_memory_service import parse_user_memory_entries  # type: ignore

MEM_DIR = ROOT / 'QQManagerAgent/memory/user_memories'
ARCHIVE_BASE = ROOT / 'QQManagerAgent/memory/archive'
LOG = ROOT / 'QQAgent/qq_agent_service/logs/qqagent.log'


def now_stamp() -> str:
    return datetime.now().astimezone().strftime('%Y%m%d_%H%M%S')


def log(event_type: str, payload: dict[str, Any]) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def render(user_id: str, entries: list[dict[str, Any]]) -> str:
    groups: dict[str, list[dict[str, Any]]] = {}
    order: list[str] = []
    for e in entries:
        gid = str(e.get('group_id') or 'unknown').strip() or 'unknown'
        if gid not in groups:
            groups[gid] = []
            order.append(gid)
        groups[gid].append(e)

    out = ['# user_memory', f'[user_id: {user_id}]', '']
    for gid in order:
        out.append(f'## group: {gid}')
        out.append('')
        for e in groups[gid]:
            out.extend([
                f"### {str(e.get('timestamp') or '').strip()}",
                f"[message_id: {str(e.get('message_id') or '').strip()}]",
                f"[source: {str(e.get('source') or '')[:40]}]",
                f"[confidence: {max(0.0, min(1.0, float(e.get('confidence', 0.0) or 0.0))):.2f}]",
                f"[visibility: {str(e.get('visibility') or 'self/system').strip() or 'self/system'}]",
                '',
                str(e.get('text') or '').strip(),
                '',
                '---',
                '',
            ])
    return '\n'.join(out).strip() + '\n'


def summarize_groups(entries: list[dict[str, Any]]) -> dict[str, int]:
    stats: dict[str, int] = {}
    for e in entries:
        gid = str(e.get('group_id') or 'unknown').strip() or 'unknown'
        stats[gid] = int(stats.get(gid, 0)) + 1
    return stats


def run_one(path: Path, dry_run: bool, backup_dir: Path | None) -> dict[str, Any]:
    uid = path.stem
    src = path.read_text(encoding='utf-8', errors='ignore')
    entries = parse_user_memory_entries(src, default_user_id=uid)
    new_text = render(uid, entries)
    changed = (src != new_text)
    if changed and not dry_run:
        if backup_dir is None:
            raise RuntimeError('backup dir missing')
        backup_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup_dir / path.name)
        path.write_text(new_text, encoding='utf-8')
    stats = summarize_groups(entries)
    return {
        'user_id': uid,
        'entries': len(entries),
        'groups': sorted(stats.keys()),
        'group_counts': stats,
        'changed': changed,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--user-id', default='')
    ap.add_argument('--all', action='store_true')
    args = ap.parse_args()

    if not args.all and not args.user_id:
        raise SystemExit('use --user-id <id> or --all')

    targets = [MEM_DIR / f"{str(args.user_id).strip()}.md"] if args.user_id else sorted(MEM_DIR.glob('*.md'))
    targets = [p for p in targets if p.exists()]

    log('user_memory_format_normalize_started', {'dry_run': bool(args.dry_run), 'targets': len(targets), 'user_id': str(args.user_id or '')})

    backup_dir = None
    if not args.dry_run:
        backup_dir = ARCHIVE_BASE / f'user_memory_format_normalize_{now_stamp()}'

    results = []
    users_changed = 0
    entries_rewritten = 0
    groups_found: set[str] = set()
    for path in targets:
        item = run_one(path, bool(args.dry_run), backup_dir)
        results.append(item)
        groups_found.update(item.get('groups') or [])
        if bool(item.get('changed')):
            users_changed += 1
            entries_rewritten += int(item.get('entries') or 0)

    if args.dry_run:
        log('user_memory_format_normalize_dry_run', {'users_processed': len(results), 'entries_rewritten': entries_rewritten, 'groups': sorted(groups_found), 'changed': users_changed > 0})
    else:
        if users_changed > 0:
            log('user_memory_format_normalize_backup_created', {'backup_dir': str(backup_dir or ''), 'users_changed': users_changed})
            log('user_memory_format_normalize_success', {'users_processed': len(results), 'entries_rewritten': entries_rewritten, 'groups': sorted(groups_found), 'changed': True})
        else:
            log('user_memory_format_normalize_noop', {'users_processed': len(results), 'groups': sorted(groups_found), 'changed': False})

    print(json.dumps({
        'dry_run': bool(args.dry_run),
        'users_processed': len(results),
        'entries_rewritten': entries_rewritten,
        'groups_found': sorted(groups_found),
        'backup_created': bool((not args.dry_run) and users_changed > 0),
        'changed': users_changed > 0,
        'results': results,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
