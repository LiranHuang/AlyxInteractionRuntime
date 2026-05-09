#!/usr/bin/env python3
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LOCAL_DB = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/state/tank_stats/local_db')
CLIENT_DB = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/state/tank_stats/client_data')
CLIENT_ARMOR = CLIENT_DB / 'extracted' / 'armor_dataset.json'
MANUAL = LOCAL_DB / 'manual_armor_overrides.json'
OUT = CLIENT_DB / 'reports' / 'armor_conflict_report.json'
LOG = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/logs/qqagent.log')


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def log(event: str, payload: dict[str, Any]) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event, 'payload': payload}, ensure_ascii=False) + '\n')


def get_triplet(d: dict[str, Any], part: str) -> dict[str, int | None]:
    p = d.get(part) if isinstance(d.get(part), dict) else {}
    return {k: (int(p.get(k)) if p.get(k) is not None else None) for k in ['front', 'side', 'rear']}


def main() -> int:
    c = load(CLIENT_ARMOR, {})
    ct = c.get('tanks') if isinstance(c, dict) and isinstance(c.get('tanks'), dict) else {}
    m = load(MANUAL, {})
    mt = m.get('tanks') if isinstance(m, dict) and isinstance(m.get('tanks'), dict) else (m if isinstance(m, dict) else {})

    conflicts = []
    for name, md in mt.items():
        if not isinstance(md, dict):
            continue
        cd = ct.get(name) if isinstance(ct.get(name), dict) else None
        if not cd:
            continue
        ma = md.get('armor') if isinstance(md.get('armor'), dict) else md
        ca = cd.get('armor') if isinstance(cd.get('armor'), dict) else {}
        for part in ['hull', 'turret']:
            mv = get_triplet(ma, part)
            cv = get_triplet(ca, part)
            for k in ['front', 'side', 'rear']:
                if mv[k] is None or cv[k] is None:
                    continue
                diff = abs(int(cv[k]) - int(mv[k]))
                if diff <= 5:
                    sev = 'warning'
                else:
                    sev = 'conflict'
                if diff > 0:
                    rec = {
                        'tank': name,
                        'field': f'{part}.{k}',
                        'client_data': int(cv[k]),
                        'manual': int(mv[k]),
                        'difference': diff,
                        'severity': sev,
                    }
                    conflicts.append(rec)
                    if sev == 'conflict':
                        log('client_armor_conflict_detected', rec)

    out = {'generated_at': now(), 'conflicts': conflicts}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
    log('client_armor_conflict_report_written', {'conflict_count': len(conflicts), 'path': str(OUT)})
    print(json.dumps({'conflict_count': len(conflicts), 'path': str(OUT)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
