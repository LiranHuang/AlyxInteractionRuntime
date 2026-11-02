#!/usr/bin/env python3
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

ROOT = Path('/home/leon/OpenClawWorkspaces/AlyxInteractionRuntime/alyx_interaction_runtime/state/wotb')
OLD = ROOT / 'player_cache.json'
NEW = ROOT / 'player_id_cache.json'
BACKUP_DIR = ROOT / 'backups'

DYNAMIC_FIELDS = [
    'battles', 'winrate', 'avg_damage', 'wn8', 'last_battle', 'clan_tag',
    'clan_name', 'clan_role', 'joined_at', 'activity_status', 'period_stats',
    'top_tanks', 'profile', 'recent_activity', 'clan_info'
]


def _load(path: Path):
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}


def main() -> int:
    ROOT.mkdir(parents=True, exist_ok=True)
    old = _load(OLD)
    old_entries = old if isinstance(old, dict) else {}

    identity: dict[str, dict] = {}
    dropped = set()

    for key, row in old_entries.items():
        if not isinstance(row, dict):
            continue
        try:
            account_id = int(row.get('account_id') or ((row.get('profile') or {}).get('_id') or 0))
        except Exception:
            account_id = 0
        server = str(row.get('server') or ((row.get('profile') or {}).get('region') or '')).strip().lower()
        canonical = str(row.get('canonical_nickname') or row.get('nickname') or ((row.get('profile') or {}).get('nickname') or '')).strip()
        if not account_id or not server:
            continue
        idx = f"{server}:{canonical.lower()}" if canonical else f"{server}:{account_id}"
        identity[idx] = {
            'account_id': account_id,
            'player_id': str(row.get('player_id') or account_id),
            'server': server,
            'canonical_nickname': canonical,
            'resolved_at': str(row.get('resolved_at') or row.get('fetched_at') or datetime.utcnow().isoformat()),
            'cache_type': 'identity_only',
        }
        for f in DYNAMIC_FIELDS:
            if f in row:
                dropped.add(f)

    backup_path = ''
    if OLD.exists():
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.utcnow().strftime('%Y%m%d-%H%M%S')
        backup = BACKUP_DIR / f'player_cache.{ts}.json'
        backup.write_text(OLD.read_text(encoding='utf-8'), encoding='utf-8')
        backup_path = str(backup)

    NEW.write_text(json.dumps(identity, ensure_ascii=False, indent=2), encoding='utf-8')

    report = {
        'old_cache_entries': len(old_entries),
        'identity_entries_written': len(identity),
        'dynamic_fields_dropped': sorted(set(DYNAMIC_FIELDS[:6]).union(dropped)),
        'backup_path': backup_path,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
