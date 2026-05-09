#!/usr/bin/env python3
from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

ROOT = Path('/home/leon/OpenClawWorkspaces')
MEM = ROOT / 'QQManagerAgent/memory'
OLD_MEM = MEM / 'user_memories'
OLD_PROF = MEM / 'user_profiles'
NEW_MEM = MEM / 'user_memories'
NEW_PROF = MEM / 'user_profiles'


def now_stamp() -> str:
    return datetime.now().astimezone().strftime('%Y%m%d_%H%M%S')


def run() -> dict:
    ts = now_stamp()
    backup = MEM / f'archive/user_memory_migration_{ts}'
    backup.mkdir(parents=True, exist_ok=True)

    users = set()
    archived = 0
    new_mem_files = []
    new_prof_files = []

    for path in OLD_MEM.rglob('*.md'):
        rel = path.relative_to(OLD_MEM)
        if len(rel.parts) < 2:
            continue
        group_id, fname = rel.parts[0], rel.parts[-1]
        user_id = fname.replace('.md', '')
        users.add(user_id)
        dst = NEW_MEM / f'{user_id}.md'
        dst.parent.mkdir(parents=True, exist_ok=True)
        text = path.read_text(encoding='utf-8', errors='ignore')
        block = f"\n\n[migrated_from: {str(path)}]\n[origin_group_id: {group_id}]\n\n{text}\n"
        with dst.open('a', encoding='utf-8') as f:
            f.write(block)
        new_mem_files.append(str(dst))
        bdst = backup / 'user_memories' / rel
        bdst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, bdst)
        archived += 1

    for path in OLD_PROF.rglob('*.json'):
        rel = path.relative_to(OLD_PROF)
        if len(rel.parts) < 2:
            continue
        group_id, fname = rel.parts[0], rel.parts[-1]
        user_id = fname.replace('.json', '')
        users.add(user_id)
        dst = NEW_PROF / f'{user_id}.json'
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            incoming = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(incoming, dict):
                incoming = {}
        except Exception:
            incoming = {}
        if dst.exists():
            try:
                base = json.loads(dst.read_text(encoding='utf-8'))
                if not isinstance(base, dict):
                    base = {}
            except Exception:
                base = {}
        else:
            base = {'version': 1, 'user_id': user_id, 'groups_seen': {}}
        gs = base.get('groups_seen') if isinstance(base.get('groups_seen'), dict) else {}
        igs = incoming.get('groups_seen') if isinstance(incoming.get('groups_seen'), dict) else {}
        if group_id not in gs:
            gs[group_id] = {}
        if isinstance(igs.get(group_id), dict):
            gs[group_id].update(igs[group_id])
        if 'group_id' in incoming and str(incoming.get('group_id')) == group_id:
            gs[group_id].update({'last_seen_at': str(incoming.get('interaction', {}).get('last_seen_at', ''))})
        base['groups_seen'] = gs
        base['migrated_from'] = list(dict.fromkeys(list(base.get('migrated_from', []) or []) + [str(path)]))[-30:]
        base['origin_group_ids'] = list(dict.fromkeys(list(base.get('origin_group_ids', []) or []) + [group_id]))[-30:]
        dst.write_text(json.dumps(base, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        new_prof_files.append(str(dst))
        bdst = backup / 'user_profiles' / rel
        bdst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, bdst)
        archived += 1

    return {
        'migration_done': True,
        'users_migrated': len(users),
        'old_files_archived': archived,
        'new_user_memory_files': sorted(list(dict.fromkeys(new_mem_files)))[:200],
        'new_user_profile_files': sorted(list(dict.fromkeys(new_prof_files)))[:200],
        'backup_dir': str(backup),
    }


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
