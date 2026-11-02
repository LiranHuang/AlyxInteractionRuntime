#!/usr/bin/env python3
from __future__ import annotations

import json
from pathlib import Path

CANONICAL = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/wotb/bindings.json')
LEGACY = Path('/home/leon/OpenClawWorkspaces/AlyxInteractionRuntime/alyx_interaction_runtime/state/wotb/bindings.json')


def _load(p: Path):
    try:
        return json.loads(p.read_text(encoding='utf-8'))
    except Exception:
        return {}


def _bucket(d):
    if isinstance(d, dict) and isinstance(d.get('global'), dict):
        return d.get('global')
    return {}


def main() -> int:
    canonical_exists = CANONICAL.exists()
    legacy_exists = LEGACY.exists() or LEGACY.is_symlink()
    legacy_is_symlink = LEGACY.is_symlink()
    same_file = False
    if canonical_exists and legacy_exists:
        try:
            same_file = CANONICAL.resolve() == LEGACY.resolve()
        except Exception:
            same_file = False

    cd = _load(CANONICAL) if canonical_exists else {}
    ld = _load(LEGACY.resolve() if LEGACY.is_symlink() else LEGACY) if legacy_exists else {}
    cb = _bucket(cd)
    lb = _bucket(ld)

    conflicts = []
    for uid in sorted(set(cb.keys()) | set(lb.keys())):
        if uid not in cb or uid not in lb:
            conflicts.append({'user_id': uid, 'kind': 'missing_on_one_side'})
            continue
        if cb.get(uid) != lb.get(uid):
            conflicts.append({'user_id': uid, 'kind': 'record_diff'})

    out = {
        'canonical_path': str(CANONICAL),
        'legacy_path': str(LEGACY),
        'legacy_is_symlink': legacy_is_symlink,
        'same_file': same_file,
        'canonical_count': len(cb),
        'legacy_count': len(lb),
        'consistent': bool(canonical_exists and legacy_exists and (same_file or not conflicts) and isinstance(cd.get('global'), dict)),
        'conflicts': conflicts,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
