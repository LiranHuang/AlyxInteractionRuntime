#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ACTIVE_PATHS = [
    ROOT / 'alyx_interaction_runtime',
    ROOT / 'scripts',
]
FORBIDDEN = [
    'alyx_interaction_runtime.app.user_memory_service',
    'append_user_memory',
    "USER_MEMORY_ROOT = MEMORY_ROOT / 'user_memories'",
    'QQManagerAgent/memory/user_memories',
]
ALLOWED_PARTS = {
    'scripts/test_wotb_user_memory_retired.py',
}


def iter_active_files():
    for base in ACTIVE_PATHS:
        if not base.exists():
            continue
        for path in base.rglob('*'):
            if not path.is_file():
                continue
            rel = path.relative_to(ROOT).as_posix()
            if '/archive/' in rel or rel.startswith('scripts/archive/') or rel in ALLOWED_PARTS:
                continue
            if path.suffix not in {'.py', '.js', '.ts', '.sh', '.service', '.timer'}:
                continue
            yield rel, path


def main() -> None:
    offenders: list[str] = []
    for rel, path in iter_active_files():
        text = path.read_text(encoding='utf-8', errors='ignore')
        for needle in FORBIDDEN:
            if needle in text:
                offenders.append(f'{rel}: {needle}')
    assert not (ROOT / 'alyx_interaction_runtime/app/user_memory_service.py').exists(), 'obsolete runtime service still active'
    assert not offenders, '\n'.join(offenders)
    print('ok')


if __name__ == '__main__':
    main()
