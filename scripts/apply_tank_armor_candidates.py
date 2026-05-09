#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/state/tank_stats/local_db')
CAND_PATH = BASE / 'armor_override_candidates.json'
MANUAL_PATH = BASE / 'manual_armor_overrides.json'
REPORT_PATH = BASE / 'armor_completion_report.json'
CHANGELOG_PATH = BASE / 'change_log.jsonl'


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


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


def _append_log(item: dict[str, Any]) -> None:
    CHANGELOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with CHANGELOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps(item, ensure_ascii=False) + '\n')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--tank', type=str, default='')
    ap.add_argument('--overwrite', action='store_true')
    ap.add_argument('--min-confidence', type=float, default=0.8)
    args = ap.parse_args()

    candidates = _load(CAND_PATH, {})
    manual = _load(MANUAL_PATH, {})
    if not isinstance(manual, dict):
        manual = {}
    if 'tanks' in manual and isinstance(manual['tanks'], dict):
        tanks = manual['tanks']
        root_mode = True
    else:
        tanks = manual
        root_mode = False

    applied = 0
    fields_applied = 0
    skipped_existing = []
    skipped_conf = []

    for tank, data in (candidates.items() if isinstance(candidates, dict) else []):
        if args.tank and args.tank.lower().strip() != tank.lower().strip():
            continue
        if tank in tanks and not args.overwrite:
            skipped_existing.append(tank)
            _append_log({'timestamp': _now(), 'action': 'tank_armor_override_skipped_existing', 'tank': tank})
            continue
        armor = (((data or {}).get('armor') or {})) if isinstance(data, dict) else {}
        h = (armor.get('hull') or {}) if isinstance(armor.get('hull'), dict) else {}
        t = (armor.get('turret') or {}) if isinstance(armor.get('turret'), dict) else {}

        def pick(node: dict[str, Any], key: str) -> tuple[int | None, dict[str, Any] | None]:
            x = node.get(key) if isinstance(node.get(key), dict) else None
            if not x:
                return None, None
            conf = float(x.get('confidence') or 0.0)
            if conf < args.min_confidence:
                return None, x
            try:
                v = int(x.get('value'))
            except Exception:
                return None, x
            if v < 0 or v > 1000:
                return None, x
            return v, x

        hf, hfm = pick(h, 'front')
        hs, hsm = pick(h, 'side')
        hr, hrm = pick(h, 'rear')
        tf, tfm = pick(t, 'front')
        ts, tsm = pick(t, 'side')
        tr, trm = pick(t, 'rear')

        metas = [x for x in [hfm, hsm, hrm, tfm, tsm, trm] if isinstance(x, dict)]
        if not (hf is not None or hs is not None or hr is not None or tf is not None or ts is not None or tr is not None):
            skipped_conf.append(tank)
            _append_log({'timestamp': _now(), 'action': 'tank_armor_candidate_rejected', 'tank': tank, 'reason': 'confidence_or_value_invalid'})
            continue

        meta0 = metas[0] if metas else {}
        entry = {
            'hull': {'front': hf, 'side': hs, 'rear': hr},
            'turret': {'front': tf, 'side': ts, 'rear': tr},
            'source': str(meta0.get('source') or 'manual_verified'),
            'reference': str(meta0.get('reference') or ''),
            'confidence': float(meta0.get('confidence') or 0.0),
            'updated_at': str(meta0.get('updated_at') or _now()),
        }

        if not args.dry_run:
            tanks[tank] = entry
        applied += 1
        fields_applied += sum(v is not None for v in [hf, hs, hr, tf, ts, tr])
        _append_log({'timestamp': _now(), 'action': 'tank_armor_override_applied', 'tank': tank, 'fields_applied': sum(v is not None for v in [hf, hs, hr, tf, ts, tr]), 'source': entry['source'], 'confidence': entry['confidence']})

    if not args.dry_run:
        out = {'tanks': tanks} if root_mode else tanks
        _save(MANUAL_PATH, out)

    report = _load(REPORT_PATH, {})
    if isinstance(report, dict):
        report['vehicles_applied'] = applied
        report['fields_applied'] = fields_applied
        report['still_missing'] = sorted(list(set((report.get('still_missing') or []) + skipped_conf + skipped_existing)))
        if not args.dry_run:
            _save(REPORT_PATH, report)

    print(json.dumps({
        'applied': applied,
        'fields_applied': fields_applied,
        'skipped_existing': skipped_existing,
        'skipped_confidence_or_invalid': skipped_conf,
        'dry_run': args.dry_run,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
