#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/state/tank_stats/client_data')
RAW_DIR = BASE / 'raw'
EXTRACTED = BASE / 'extracted' / 'armor_dataset.json'
REPORT = BASE / 'reports' / 'armor_extract_report.json'
META = BASE / 'metadata.json'
LOG = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/logs/qqagent.log')


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def log(event: str, payload: dict[str, Any]) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event, 'payload': payload}, ensure_ascii=False) + '\n')


def load_any(path: Path) -> Any:
    txt = path.read_text(encoding='utf-8', errors='ignore')
    if path.suffix.lower() in {'.json'}:
        return json.loads(txt)
    if path.suffix.lower() in {'.yml', '.yaml'}:
        return yaml.safe_load(txt)
    if path.suffix.lower() in {'.csv'}:
        with path.open(encoding='utf-8', errors='ignore') as f:
            return list(csv.DictReader(f))
    return txt


def _to_int_or_none(v: Any) -> int | None:
    if v is None or v == '':
        return None
    try:
        iv = int(v)
        if iv < 0 or iv > 1000:
            return None
        return iv
    except Exception:
        return None


def parse_triplet(v: Any) -> dict[str, int | None] | None:
    if isinstance(v, dict):
        return {k: _to_int_or_none(v.get(k)) for k in ['front', 'side', 'rear']}
    if isinstance(v, list) and len(v) >= 3:
        return {'front': _to_int_or_none(v[0]), 'side': _to_int_or_none(v[1]), 'rear': _to_int_or_none(v[2])}
    return None


def all_null_triplet(x: dict[str, int | None] | None) -> bool:
    if not isinstance(x, dict):
        return True
    return all(x.get(k) is None for k in ['front', 'side', 'rear'])


def merge_triplet(old: dict[str, int | None], new: dict[str, int | None]) -> dict[str, int | None]:
    out = dict(old)
    for k in ['front', 'side', 'rear']:
        if out.get(k) is None and new.get(k) is not None:
            out[k] = new.get(k)
    return out


def confidence_for(h: dict[str, int | None], t: dict[str, int | None], reference: str) -> float:
    h_full = not all_null_triplet(h)
    t_full = not all_null_triplet(t)
    if h_full and t_full and all(h.get(k) is not None for k in ['front', 'side', 'rear']) and all(t.get(k) is not None for k in ['front', 'side', 'rear']):
        base = 0.95
    else:
        base = 0.8
    if not str(reference or '').strip():
        base = min(base, 0.8)
    return base


def put_tank(out: dict[str, Any], name: str, hull: dict[str, int | None], turret: dict[str, int | None], raw_file: str, client_version: str, source_label: str, reference: str, notes: str, warnings: list[str], skipped_all_null: list[str]) -> None:
    if all_null_triplet(hull) and all_null_triplet(turret):
        skipped_all_null.append(name)
        return

    conf = confidence_for(hull, turret, reference)
    if conf <= 0.8 and not str(reference or '').strip():
        warnings.append(f'{name}: reference empty, confidence capped at 0.8')

    prev = out.get(name)
    if isinstance(prev, dict):
        ph = prev.get('armor', {}).get('hull', {'front': None, 'side': None, 'rear': None})
        pt = prev.get('armor', {}).get('turret', {'front': None, 'side': None, 'rear': None})
        hull = merge_triplet(ph, hull)
        turret = merge_triplet(pt, turret)

    out[name] = {
        'canonical_name': name,
        'armor': {'hull': hull, 'turret': turret},
        'source': {
            'type': 'client_data',
            'raw_file': raw_file,
            'extractor': 'extract_client_armor_data.py',
            'confidence': conf,
            'reference': reference,
            'notes': notes,
            'source_label': source_label,
        },
        'client_version': client_version,
    }


def walk(obj: Any, raw_file: str, out: dict[str, Any], client_version_ref: dict[str, str], source_ref: dict[str, str], warnings: list[str], skipped_all_null: list[str]) -> None:
    if isinstance(obj, dict):
        if obj.get('client_version'):
            client_version_ref['value'] = str(obj.get('client_version') or '')
        if obj.get('source') and isinstance(obj.get('source'), str):
            source_ref['value'] = str(obj.get('source'))

        # template format: tanks: {"IS-7": {armor..., reference...}}
        tanks_obj = obj.get('tanks')
        if isinstance(tanks_obj, dict):
            for k, v in tanks_obj.items():
                if not isinstance(v, dict):
                    continue
                armor = v.get('armor') if isinstance(v.get('armor'), dict) else {}
                h = parse_triplet(armor.get('hull')) or {'front': None, 'side': None, 'rear': None}
                t = parse_triplet(armor.get('turret')) or {'front': None, 'side': None, 'rear': None}
                put_tank(
                    out,
                    str(v.get('canonical_name') or k),
                    h,
                    t,
                    raw_file,
                    client_version_ref.get('value', ''),
                    source_ref.get('value', ''),
                    str(v.get('reference') or ''),
                    str(v.get('notes') or ''),
                    warnings,
                    skipped_all_null,
                )

        name = obj.get('canonical_name') or obj.get('name') or obj.get('tank') or obj.get('id') or obj.get('slug')
        armor = obj.get('armor')
        if isinstance(name, str) and isinstance(armor, dict):
            h = parse_triplet(armor.get('hull')) or {'front': None, 'side': None, 'rear': None}
            t = parse_triplet(armor.get('turret')) or {'front': None, 'side': None, 'rear': None}
            put_tank(out, name, h, t, raw_file, client_version_ref.get('value', ''), source_ref.get('value', ''), str(obj.get('reference') or ''), str(obj.get('notes') or ''), warnings, skipped_all_null)

        if isinstance(obj.get('hull'), (dict, list)) or isinstance(obj.get('turret'), (dict, list)):
            if isinstance(name, str):
                h = parse_triplet(obj.get('hull')) or {'front': None, 'side': None, 'rear': None}
                t = parse_triplet(obj.get('turret')) or {'front': None, 'side': None, 'rear': None}
                put_tank(out, name, h, t, raw_file, client_version_ref.get('value', ''), source_ref.get('value', ''), str(obj.get('reference') or ''), str(obj.get('notes') or ''), warnings, skipped_all_null)

        for v in obj.values():
            walk(v, raw_file, out, client_version_ref, source_ref, warnings, skipped_all_null)
    elif isinstance(obj, list):
        for x in obj:
            walk(x, raw_file, out, client_version_ref, source_ref, warnings, skipped_all_null)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--tank', type=str, default='')
    ap.add_argument('--input', type=str, default='')
    args = ap.parse_args()

    log('client_armor_extract_started', {'dry_run': args.dry_run, 'tank': args.tank})
    paths: list[Path] = []
    if args.input:
        p = Path(args.input)
        if p.exists():
            paths = [p]
    else:
        if RAW_DIR.exists():
            for ext in ['*.json', '*.yml', '*.yaml', '*.csv', '*.xml', '*.txt']:
                paths.extend(RAW_DIR.rglob(ext))

    if not paths:
        msg = '未找到 client_data raw 文件，请先放入解包后的客户端静态数据。'
        log('client_armor_extract_no_input', {'message': msg})
        print(json.dumps({'status': 'no_input', 'message': msg}, ensure_ascii=False, indent=2))
        return 2

    tanks: dict[str, Any] = {}
    failed = []
    warnings: list[str] = []
    skipped_all_null: list[str] = []
    client_version_ref = {'value': ''}
    source_ref = {'value': 'manual_client_data_input'}

    for p in paths:
        try:
            data = load_any(p)
            walk(data, str(p), tanks, client_version_ref, source_ref, warnings, skipped_all_null)
        except Exception as e:
            failed.append({'file': str(p), 'error': str(e)[:200]})
            log('client_armor_extract_failed', {'file': str(p), 'error': str(e)[:200]})

    if args.tank:
        q = args.tank.lower().strip()
        tanks = {k: v for k, v in tanks.items() if q in k.lower()}

    out = {
        'version': 1,
        'source': 'client_data',
        'extracted_at': now(),
        'client_version': client_version_ref.get('value', ''),
        'tank_count': len(tanks),
        'tanks': tanks,
    }
    rep = {
        'generated_at': now(),
        'raw_files_processed': len(paths),
        'input_files': [str(p) for p in paths],
        'parsed_files': len(paths) - len(failed),
        'failed_files': failed,
        'tanks_extracted': len(tanks),
        'tanks_skipped_all_null': sorted(list(set(skipped_all_null))),
        'warnings': warnings,
    }

    if not args.dry_run:
        EXTRACTED.parent.mkdir(parents=True, exist_ok=True)
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        EXTRACTED.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
        REPORT.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding='utf-8')
        META.write_text(json.dumps({'source': 'client_data', 'updated_at': now(), 'raw_files': [str(p) for p in paths], 'client_version': client_version_ref.get('value', '')}, ensure_ascii=False, indent=2), encoding='utf-8')
        log('client_armor_extract_success', {'tank_count': len(tanks), 'parsed_files': rep['parsed_files']})

    print(json.dumps({'status': 'ok', 'tank_count': len(tanks), 'report': rep}, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
