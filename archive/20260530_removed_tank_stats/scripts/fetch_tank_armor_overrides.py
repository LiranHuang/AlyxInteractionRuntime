#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app import wotinspector_armor_client

LOCAL_DB = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/state/tank_stats/local_db')
CLIENT_DB = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/state/tank_stats/client_data')
DB_PATH = LOCAL_DB / 'local_tank_database.json'
HF_PATH = LOCAL_DB / 'high_frequency_tanks.json'
CAND_PATH = LOCAL_DB / 'armor_override_candidates.json'
REPORT_PATH = LOCAL_DB / 'armor_completion_report.json'
CLIENT_ARMOR_DATASET = CLIENT_DB / 'extracted' / 'armor_dataset.json'
LOG_PATH = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/logs/qqagent.log')


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _log(event: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event, 'payload': payload}, ensure_ascii=False) + '\n')


def _load(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def _save(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _triplet_ok(x: dict[str, Any]) -> bool:
    try:
        return all(int(x.get(k)) >= 0 and int(x.get(k)) <= 1000 for k in ['front', 'side', 'rear'])
    except Exception:
        return False


def _norm(s: str) -> str:
    x = ''.join(ch for ch in str(s or '').lower() if ch.isalnum())
    if x.startswith('object'):
        x = 'obj' + x[6:]
    return x


def _hf_names(name: str) -> set[str]:
    p = _load(HF_PATH, {})
    if isinstance(p, dict) and isinstance(p.get(name), list):
        return set(str(x) for x in p.get(name))
    return set()


def _source_assessment(tanks: list[dict[str, Any]], source: str) -> dict[str, Any]:
    checked = []
    failures = []
    parseable = 0
    sample = tanks[: min(20, len(tanks))]

    client = _load(CLIENT_ARMOR_DATASET, {})
    client_tanks = client.get('tanks') if isinstance(client, dict) and isinstance(client.get('tanks'), dict) else {}
    client_ok = 0
    for t in sample:
        n = str(t.get('canonical_name') or '')
        c = client_tanks.get(n) if isinstance(client_tanks.get(n), dict) else None
        if c:
            armor = c.get('armor') if isinstance(c.get('armor'), dict) else {}
            if _triplet_ok(armor.get('hull') or {}) and _triplet_ok(armor.get('turret') or {}):
                client_ok += 1
            else:
                failures.append({'tank': n, 'source': 'client_data', 'reason': 'source_parse_failed'})
        else:
            failures.append({'tank': n, 'source': 'client_data', 'reason': 'source_parse_failed'})
    checked.append({'source': 'client_data', 'sample': len(sample), 'parseable': client_ok, 'dataset_exists': CLIENT_ARMOR_DATASET.exists()})
    parseable += client_ok

    # helper-only sources for calibration
    wi_ok = 0
    for t in sample:
        n = str(t.get('canonical_name') or '')
        s = str(t.get('slug') or '')
        tid = str(t.get('tank_id') or '')
        try:
            a = wotinspector_armor_client.fetch_armor(n, s, tid)
            if isinstance(a, dict) and _triplet_ok(a.get('hull') or {}) and _triplet_ok(a.get('turret') or {}):
                wi_ok += 1
        except Exception:
            pass
    checked.append({'source': 'wotinspector_check_only', 'sample': len(sample), 'parseable': wi_ok})

    best = 'client_data' if client_ok > 0 else ('wotinspector_check_only' if wi_ok > 0 else 'manual_verified_pipeline')
    rec = 'client_data(extracted)->candidate->apply->build->validate; wotinspector/blitzhangar only for conflict checks'
    return {
        'sources_checked': checked,
        'best_source': best,
        'vehicles_parseable_count': parseable,
        'known_failures': failures[:50],
        'recommended_pipeline': rec,
    }


def _emit_candidate(name: str, armor: dict[str, Any], source: str, ref: str, conf: float) -> dict[str, Any]:
    return {
        'armor': {
            'hull': {
                'front': {'value': int(armor['hull']['front']), 'source': source, 'reference': ref, 'confidence': conf, 'updated_at': _now()},
                'side': {'value': int(armor['hull']['side']), 'source': source, 'reference': ref, 'confidence': conf, 'updated_at': _now()},
                'rear': {'value': int(armor['hull']['rear']), 'source': source, 'reference': ref, 'confidence': conf, 'updated_at': _now()},
            },
            'turret': {
                'front': {'value': int(armor['turret']['front']), 'source': source, 'reference': ref, 'confidence': conf, 'updated_at': _now()},
                'side': {'value': int(armor['turret']['side']), 'source': source, 'reference': ref, 'confidence': conf, 'updated_at': _now()},
                'rear': {'value': int(armor['turret']['rear']), 'source': source, 'reference': ref, 'confidence': conf, 'updated_at': _now()},
            },
        }
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--tank', type=str, default='')
    ap.add_argument('--tier', type=int, default=0)
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--source', type=str, default='client_data', choices=['auto', 'client_data', 'wotinspector'])
    ap.add_argument('--min-confidence', type=float, default=0.8)
    ap.add_argument('--priority-list', type=str, default='')
    args = ap.parse_args()

    db = _load(DB_PATH, {})
    tanks = list((db.get('tanks') or {}).values()) if isinstance(db, dict) else []

    if args.tank:
        q = args.tank.lower().strip()
        tanks = [t for t in tanks if q in str(t.get('canonical_name') or '').lower() or q == str(t.get('slug') or '').lower()]
    elif args.tier > 0:
        tanks = [t for t in tanks if int(t.get('tier') or 0) == int(args.tier)]
    elif args.priority_list:
        names = _hf_names(args.priority_list)
        tanks = [t for t in tanks if str(t.get('canonical_name') or '') in names]

    if args.limit > 0:
        tanks = tanks[: args.limit]

    source_mode = 'client_data' if args.source in {'auto', 'client_data'} else 'wotinspector'
    assess = _source_assessment(tanks, source_mode)
    _log('tank_armor_bulk_fetch_started', {'source': source_mode, 'vehicles_attempted': len(tanks)})

    client = _load(CLIENT_ARMOR_DATASET, {})
    client_tanks = client.get('tanks') if isinstance(client, dict) and isinstance(client.get('tanks'), dict) else {}

    out: dict[str, Any] = {}
    failed = []
    for t in tanks:
        name = str(t.get('canonical_name') or '')
        slug = str(t.get('slug') or '')
        tid = str(t.get('tank_id') or '')
        armor = None
        source = source_mode
        ref = ''
        conf = 0.0

        if source_mode == 'client_data':
            c = client_tanks.get(name) if isinstance(client_tanks.get(name), dict) else None
            if c is None:
                nk = _norm(name)
                for ck, cv in client_tanks.items():
                    if _norm(str(ck)) == nk and isinstance(cv, dict):
                        c = cv
                        break
            if c:
                a = c.get('armor') if isinstance(c.get('armor'), dict) else {}
                h = a.get('hull') if isinstance(a.get('hull'), dict) else {}
                tr = a.get('turret') if isinstance(a.get('turret'), dict) else {}
                if _triplet_ok(h) and _triplet_ok(tr):
                    armor = {'hull': h, 'turret': tr}
                    meta = c.get('source') if isinstance(c.get('source'), dict) else {}
                    ref = str(meta.get('raw_file') or str(CLIENT_ARMOR_DATASET))
                    conf = float(meta.get('confidence') or 0.95)
        else:
            try:
                a = wotinspector_armor_client.fetch_armor(name, slug, tid)
                if isinstance(a, dict):
                    h = a.get('hull') or {}
                    tr = a.get('turret') or {}
                    if _triplet_ok(h) and _triplet_ok(tr):
                        armor = {'hull': h, 'turret': tr}
                        ref = str(a.get('url') or f'https://armor.wotinspector.com/en/blitz/{tid}-{slug}/')
                        conf = 0.85
            except Exception:
                armor = None

        if armor is None:
            failed.append({'tank': name, 'reason': 'source_parse_failed', 'source': source})
            _log('client_armor_candidate_missing', {'tank': name, 'source': source})
            _log('tank_armor_bulk_fetch_failed', {'tank': name, 'source': source, 'reason': 'source_parse_failed'})
            continue

        if conf < args.min_confidence:
            _log('tank_armor_candidate_rejected', {'tank': name, 'source': source, 'confidence': conf, 'min_confidence': args.min_confidence})
            continue

        out[name] = _emit_candidate(name, armor, source, ref, conf)
        _log('client_armor_candidate_generated', {'tank': name, 'source': source, 'reference': ref, 'confidence': conf})
        _log('tank_armor_candidate_written', {'tank': name, 'source': source, 'reference': ref, 'confidence': conf})

    report = {
        'generated_at': _now(),
        'source': source_mode,
        'source_assessment': assess,
        'vehicles_attempted': len(tanks),
        'vehicles_candidate_found': len(out),
        'vehicles_applied': 0,
        'fields_applied': 0,
        'failed': failed,
        'still_missing': [x.get('tank') for x in failed],
    }

    if not args.dry_run:
        _save(CAND_PATH, out)
        _save(REPORT_PATH, report)
        _log('tank_armor_completion_report_written', {'vehicles_attempted': len(tanks), 'vehicles_candidate_found': len(out)})

    _log('tank_armor_bulk_fetch_success', {'vehicles_attempted': len(tanks), 'vehicles_candidate_found': len(out)})
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
