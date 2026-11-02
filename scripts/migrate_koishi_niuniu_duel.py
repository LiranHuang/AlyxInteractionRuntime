#!/usr/bin/env python3
from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import sqlite3
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
STATE_PATH = REPO_ROOT / 'alyx_interaction_runtime' / 'state' / 'niuniu_duel.json'
LOCK_PATH = REPO_ROOT / 'alyx_interaction_runtime' / 'state' / 'niuniu_duel.lock'
DEFAULT_DB = Path('/mnt/d/koishi_backup/koishi/koishi/data/koishi.db')
BOT_QQ_IDS = {'2267236706'}


def _empty_state() -> dict[str, Any]:
    return {'version': 1, 'groups': {}}


def _load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return _empty_state()
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError(f'invalid state root: {path}')
    data.setdefault('version', 1)
    data.setdefault('groups', {})
    if not isinstance(data['groups'], dict):
        raise ValueError(f'invalid groups in state: {path}')
    return data


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'{path.name}.', suffix='.tmp', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write('\n')
        os.replace(tmp_name, path)
    finally:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except Exception:
            pass


def _backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    backup = path.with_name(f'{path.name}.bak-koishi-import-{stamp}')
    backup.write_bytes(path.read_bytes())
    return backup


def _split_groups(channel_id: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for part in str(channel_id or '').split(','):
        gid = part.strip()
        if not gid or gid in seen:
            continue
        seen.add(gid)
        out.append(gid)
    return out


def _safe_int_from_length(value: Any) -> int:
    try:
        f = float(value)
        if math.isnan(f) or math.isinf(f):
            return 1
        return max(1, int(round(f)))
    except Exception:
        return 1


def _iso_or_empty(value: Any) -> str:
    s = str(value or '').strip()
    return s


def _read_impartpro(db_path: Path) -> list[dict[str, Any]]:
    con = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            'select userid, username, channelId, length, injectml, growthFactor, lastGrowthTime, lastDuelTime, locked from impartpro'
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()


def _merge_user(existing: dict[str, Any] | None, *, group_id: str, row: dict[str, Any], source_db: Path, imported_at: str) -> dict[str, Any]:
    uid = str(row.get('userid') or '').strip()
    username = str(row.get('username') or '').strip() or uid
    legacy_length = row.get('length')
    power = _safe_int_from_length(legacy_length)
    base = dict(existing or {})
    base.setdefault('created_at', imported_at)
    base['last_seen_at'] = imported_at
    base['name'] = username[:40]
    base['power'] = power
    base.setdefault('wins', int(base.get('wins') or 0))
    base.setdefault('losses', int(base.get('losses') or 0))
    base.setdefault('draws', int(base.get('draws') or 0))
    base.setdefault('streak', int(base.get('streak') or 0))
    base.setdefault('best_streak', int(base.get('best_streak') or 0))
    base.setdefault('daily_duels', {})
    base.setdefault('daily_targets', {})
    base['legacy_koishi'] = {
        'source_table': 'impartpro',
        'source_db': str(source_db),
        'userid': uid,
        'username': username,
        'channelId': str(row.get('channelId') or ''),
        'imported_group_id': group_id,
        'length': legacy_length,
        'injectml': str(row.get('injectml') or ''),
        'growthFactor': row.get('growthFactor'),
        'lastGrowthTime': _iso_or_empty(row.get('lastGrowthTime')),
        'lastDuelTime': _iso_or_empty(row.get('lastDuelTime')),
        'locked': int(row.get('locked') or 0),
        'imported_at': imported_at,
        'power_mapping': 'power=max(1, round(length)); exact old length preserved in legacy_koishi.length',
    }
    return base


class _StateLock:
    def __init__(self, lock_path: Path):
        self.lock_path = lock_path
        self._fh = None

    def __enter__(self):
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.lock_path.open('a+', encoding='utf-8')
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._fh is not None:
            try:
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            finally:
                self._fh.close()


def migrate(db_path: Path, state_path: Path, *, apply: bool) -> dict[str, Any]:
    rows = _read_impartpro(db_path)
    imported_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    stats: dict[str, Any] = {
        'source_db': str(db_path),
        'state_path': str(state_path),
        'source_rows': len(rows),
        'imported_user_group_records': 0,
        'skipped_rows': [],
        'groups': Counter(),
        'backup_path': None,
        'applied': False,
    }

    with _StateLock(state_path.with_suffix('.lock')):
        state = _load_state(state_path)
        groups = state.setdefault('groups', {})
        for row in rows:
            uid = str(row.get('userid') or '').strip()
            if not uid or uid in BOT_QQ_IDS:
                stats['skipped_rows'].append({'userid': uid, 'reason': 'empty_or_bot_userid'})
                continue
            target_groups = _split_groups(str(row.get('channelId') or ''))
            if not target_groups:
                stats['skipped_rows'].append({'userid': uid, 'reason': 'empty_channelId'})
                continue
            for gid in target_groups:
                group = groups.setdefault(gid, {'users': {}, 'duels': []})
                group.setdefault('users', {})
                group.setdefault('duels', [])
                existing = group['users'].get(uid)
                group['users'][uid] = _merge_user(existing, group_id=gid, row=row, source_db=db_path, imported_at=imported_at)
                stats['groups'][gid] += 1
                stats['imported_user_group_records'] += 1

        state['version'] = max(int(state.get('version') or 1), 1)
        state['legacy_import'] = {
            'source': 'koishi.impartpro',
            'source_db': str(db_path),
            'source_rows': len(rows),
            'imported_user_group_records': stats['imported_user_group_records'],
            'imported_at': imported_at,
            'mode': 'merge_existing_users_by_group_and_user_id',
        }

        if apply:
            backup = _backup(state_path)
            stats['backup_path'] = str(backup) if backup else None
            _atomic_write_json(state_path, state)
            stats['applied'] = True

    stats['groups'] = dict(sorted(stats['groups'].items()))
    stats['skipped_rows'] = stats['skipped_rows'][:20]
    return stats


def main() -> int:
    ap = argparse.ArgumentParser(description='Migrate Koishi impartpro old 牛牛 data into AlyxInteractionRuntime niuniu_duel JSON state.')
    ap.add_argument('--db', type=Path, default=DEFAULT_DB)
    ap.add_argument('--state', type=Path, default=STATE_PATH)
    ap.add_argument('--apply', action='store_true', help='write state; default is dry-run')
    args = ap.parse_args()
    if not args.db.exists():
        print(json.dumps({'error': 'db_not_found', 'db': str(args.db)}, ensure_ascii=False), file=sys.stderr)
        return 2
    stats = migrate(args.db, args.state, apply=bool(args.apply))
    print(json.dumps(stats, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
