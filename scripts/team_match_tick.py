#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, '/home/leon/OpenClawWorkspaces/AlyxInteractionRuntime')

from plugins.team_match import runtime as team_match  # noqa: E402


def _acquire_lock(lock_path: Path):
    import fcntl

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open('w', encoding='utf-8')
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    handle.write(str(team_match._iso()) + '\n')
    handle.flush()
    return handle


def main() -> int:
    lock_handle = _acquire_lock(team_match.TICK_LOCK_PATH)
    if lock_handle is None:
        payload = {'lock_path': str(team_match.TICK_LOCK_PATH)}
        team_match._log('team_match_tick_locked', payload)
        team_match._log('team_match_tick_skipped_locked', payload)
        print(json.dumps({'status': 'skipped_locked', **payload}, ensure_ascii=False))
        return 0
    try:
        summary = team_match.team_match_tick(dry_run=False)
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    except Exception as exc:
        team_match._log('team_match_tick_failed', {'error': str(exc)[:400]})
        print(json.dumps({'status': 'error', 'error': str(exc)}, ensure_ascii=False))
        return 1
    finally:
        try:
            lock_handle.close()
        finally:
            try:
                team_match.TICK_LOCK_PATH.unlink(missing_ok=True)
            except Exception:
                pass


if __name__ == '__main__':
    raise SystemExit(main())
