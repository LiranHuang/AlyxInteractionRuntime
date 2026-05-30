from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app import blitzkit_definitions_loader as defs_loader

SERVICE_ROOT = Path(__file__).resolve().parents[1]
DB_DIR = SERVICE_ROOT / 'state' / 'tank_stats' / 'local_db'
DB_PATH = DB_DIR / 'local_tank_database.json'
DB_META_PATH = DB_DIR / 'local_tank_database.meta.json'
MANUAL_TANK_PATH = DB_DIR / 'manual_tank_overrides.json'
MANUAL_ARMOR_PATH = DB_DIR / 'manual_armor_overrides.json'
MANUAL_ALIAS_PATH = DB_DIR / 'manual_aliases.json'
FIELD_SOURCES_PATH = DB_DIR / 'field_sources.json'
VALIDATION_PATH = DB_DIR / 'validation_report.json'
MISSING_PATH = DB_DIR / 'missing_fields_report.json'
CHANGELOG_PATH = DB_DIR / 'change_log.jsonl'
BACKUP_DIR = DB_DIR / 'backups'
SCHEMA_VERSION = 1


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def _append_changelog(event: str, payload: dict[str, Any]) -> None:
    CHANGELOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with CHANGELOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'timestamp': _now_iso(), 'action': event, **payload}, ensure_ascii=False) + '\n')


def _nation_label(raw: str) -> str:
    m = {
        'usa': '美国', 'ussr': '苏联', 'germany': '德国', 'uk': '英国', 'britain': '英国',
        'china': '中国', 'france': '法国', 'japan': '日本', 'european': '欧洲', 'europe': '欧洲',
    }
    return m.get((raw or '').lower(), raw or '未知')


def _type_label(raw: str) -> str:
    key = ''.join(ch for ch in (raw or '').lower() if ch.isalnum())
    m = {'0': '轻坦', '1': '中坦', '2': '重坦', '3': '坦歼', 'lighttank': '轻坦', 'mediumtank': '中坦', 'heavytank': '重坦', 'tankdestroyer': '坦歼'}
    return m.get(key, raw or '未知')


def _norm_alias(s: str) -> str:
    x = str(s or '').lower().strip()
    x = re.sub(r'[\s\-_.()/（）]+', '', x)
    x = re.sub(r'[^a-z0-9]', '', x)
    return x


def _auto_aliases(name: str) -> set[str]:
    n = str(name or '').strip()
    low = n.lower()
    out = {low, _norm_alias(low)}
    nob = re.sub(r'\([^\)]*\)', ' ', low)
    out.add(_norm_alias(nob))
    out.add(re.sub(r'\s+', ' ', nob).strip())
    m = re.search(r'\((\d{2,4})\)', low)
    if m:
        num = m.group(1)
        out.add(num)
        if 'fv215b' in _norm_alias(low) and num == '183':
            out.update({'fv183', 'fv215b183', 'fv215b 183', 'fv215b(183)'})
    if low.startswith('object '):
        num = re.sub(r'\D', '', low)
        if num:
            out.update({f'object{num}', f'obj{num}', num})
    if low.startswith('obj. ') or low.startswith('obj '):
        num = re.sub(r'\D', '', low)
        if num:
            out.update({f'object{num}', f'obj{num}', num})
    if low.startswith('t-'):
        out.add(_norm_alias(low))
    return {x for x in out if x}


def _merge_overrides(base: dict[str, Any], manual: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in manual.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge_overrides(out[k], v)
        else:
            out[k] = v
    return out


def _ensure_manual_templates() -> None:
    DB_DIR.mkdir(parents=True, exist_ok=True)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    for p in [MANUAL_TANK_PATH, MANUAL_ARMOR_PATH, MANUAL_ALIAS_PATH]:
        if not p.exists():
            _save_json(p, {})


def _is_bad_num(v: Any) -> bool:
    if isinstance(v, float):
        return math.isnan(v) or math.isinf(v)
    if isinstance(v, str):
        return v.strip().lower() in {'nan', 'undefined', 'null'}
    return False


def _flatten_missing(t: dict[str, Any]) -> list[str]:
    miss = []
    fire = t.get('firepower') if isinstance(t.get('firepower'), dict) else {}
    armor = t.get('armor') if isinstance(t.get('armor'), dict) else {}
    hull = armor.get('hull') if isinstance(armor.get('hull'), dict) else {}
    turret = armor.get('turret') if isinstance(armor.get('turret'), dict) else {}
    for f in ['alpha', 'penetration', 'shells', 'reload', 'aim_time']:
        if fire.get(f) in (None, '', []):
            miss.append(f'firepower.{f}')
    for part, obj in [('hull', hull), ('turret', turret)]:
        for k in ['front', 'side', 'rear']:
            if obj.get(k) in (None, '', 0):
                miss.append(f'armor.{part}.{k}')
    return miss


def validate_local_tank_database(db: dict[str, Any]) -> dict[str, Any]:
    fatal_errors: list[str] = []
    warnings: list[str] = []
    top_required = ['version', 'generated_at', 'tank_count', 'tanks', 'source_priority']
    for k in top_required:
        if k not in db:
            fatal_errors.append(f'missing_top_field:{k}')
    if db.get('version') != SCHEMA_VERSION:
        fatal_errors.append(f'version_mismatch:{db.get("version")}')
    tanks = db.get('tanks')
    if not isinstance(tanks, dict):
        fatal_errors.append('tanks_not_dict')
        tanks = {}
    tc = int(db.get('tank_count') or 0)
    if tc != len(tanks):
        warnings.append(f'tank_count_mismatch:{tc}!={len(tanks)}')

    for tid, t in tanks.items():
        if not isinstance(t, dict):
            fatal_errors.append(f'tank_not_object:{tid}')
            continue
        req = ['tank_id', 'canonical_name', 'tier', 'nation', 'type', 'firepower', 'mobility', 'armor', 'vision', 'field_sources', 'quality']
        for k in req:
            if k not in t:
                fatal_errors.append(f'{tid}:missing:{k}')
        aliases = t.get('aliases', [])
        if not isinstance(aliases, list):
            warnings.append(f'{tid}:aliases_not_list')
        elif any(not str(x).strip() for x in aliases):
            warnings.append(f'{tid}:aliases_has_empty')
        tier = t.get('tier')
        if not isinstance(tier, int) or not (1 <= tier <= 10):
            warnings.append(f'{tid}:tier_out_of_range:{tier}')
        hp = ((t.get('hp') if t.get('hp') is not None else (t.get('survivability') or {}).get('hp')))
        if hp in (None, 0):
            warnings.append(f'{tid}:hp_missing')
        for path, val in [
            ('firepower.alpha', ((t.get('firepower') or {}).get('alpha'))),
            ('mobility.top_speed', ((t.get('mobility') or {}).get('top_speed'))),
            ('armor.hull.front', (((t.get('armor') or {}).get('hull') or {}).get('front'))),
            ('armor.turret.front', (((t.get('armor') or {}).get('turret') or {}).get('front'))),
        ]:
            if _is_bad_num(val):
                fatal_errors.append(f'{tid}:bad_num:{path}')
            if path == 'mobility.top_speed' and isinstance(val, (int, float)) and val < 0:
                warnings.append(f'{tid}:negative_speed')
            if path.startswith('armor.') and isinstance(val, (int, float)) and val < 0:
                warnings.append(f'{tid}:negative_armor')

    return {'valid': len(fatal_errors) == 0, 'fatal_errors': fatal_errors, 'warnings': warnings}


def _manual_entry_meta(meta: dict[str, Any]) -> tuple[bool, str]:
    src = str(meta.get('source') or '').strip()
    raw_conf = meta.get('confidence', 0.0)
    if isinstance(raw_conf, str):
        lm = {'low': 0.5, 'medium': 0.8, 'high': 0.95}
        conf = lm.get(raw_conf.strip().lower(), 0.0)
    else:
        conf = float(raw_conf or 0.0)
    if not src:
        return False, 'manual_missing_source'
    if conf < 0.7:
        return False, 'manual_low_confidence'
    return True, ''


def build_local_db(force_refresh_defs: bool = False, *, dry_run: bool = False, force: bool = False, only_tank: str = '', report_missing: bool = False) -> dict[str, Any]:
    _ensure_manual_templates()
    loaded = defs_loader.load_definitions(force_refresh=force_refresh_defs)
    if not loaded.get('ok'):
        raise RuntimeError(f"load definitions failed: {loaded.get('error')}")

    tdefs = loaded.get('tank_definitions') if isinstance(loaded.get('tank_definitions'), dict) else {}
    tanks = tdefs.get('tanks') if isinstance(tdefs.get('tanks'), dict) else {}

    manual_tank_raw = _load_json(MANUAL_TANK_PATH, {})
    manual_armor_raw = _load_json(MANUAL_ARMOR_PATH, {})
    manual_alias_raw = _load_json(MANUAL_ALIAS_PATH, {})
    manual_tank = manual_tank_raw.get('tanks', {}) if isinstance(manual_tank_raw, dict) and 'tanks' in manual_tank_raw else (manual_tank_raw if isinstance(manual_tank_raw, dict) else {})
    manual_armor = manual_armor_raw.get('tanks', {}) if isinstance(manual_armor_raw, dict) and 'tanks' in manual_armor_raw else (manual_armor_raw if isinstance(manual_armor_raw, dict) else {})
    manual_aliases = manual_alias_raw.get('aliases', {}) if isinstance(manual_alias_raw, dict) and 'aliases' in manual_alias_raw else (manual_alias_raw if isinstance(manual_alias_raw, dict) else {})

    output: dict[str, Any] = {
        'version': SCHEMA_VERSION,
        'generated_at': _now_iso(),
        'source_priority': ['manual_verified', 'BlitzKit definitions', 'WotInspector armor', 'manual_override', 'HTML fallback'],
        'tank_count': 0,
        'tanks': {},
        'auto_aliases': {},
        'ambiguous_aliases': {},
    }
    fs_map: dict[str, Any] = {}
    missing_by_tank: dict[str, list[str]] = {}
    missing_by_field: dict[str, list[str]] = {}
    manual_fields_applied = 0
    armor_fields_applied = 0
    alias_conflicts: dict[str, set[str]] = {}

    for tid, t in tanks.items():
        if not isinstance(t, dict):
            continue
        name = str(t.get('canonical_name') or t.get('slug') or tid)
        if only_tank and only_tank.lower() not in {name.lower(), str(t.get('slug') or '').lower()}:
            continue

        fire = t.get('firepower') if isinstance(t.get('firepower'), dict) else {}
        armor = t.get('armor') if isinstance(t.get('armor'), dict) else {}
        shells = fire.get('shells') if isinstance(fire.get('shells'), list) else []

        item = {
            'tank_id': t.get('tank_id') or tid,
            'slug': t.get('slug') or '',
            'canonical_name': name,
            'aliases': [],
            'nation': {'raw': t.get('nation') or '', 'label': _nation_label(str(t.get('nation') or ''))},
            'tier': int(t.get('tier') or 0),
            'type': {'raw': str(t.get('tank_class') or t.get('type') or ''), 'label': _type_label(str(t.get('tank_class') or t.get('type') or ''))},
            'hp': t.get('hp'),
            'armor': armor,
            'firepower': fire,
            'mobility': t.get('mobility') or {},
            'vision': t.get('vision') or {},
            'field_sources': {},
            'quality': {'completion_score': 0.0, 'missing_count': 0},
            'provenance': {'primary': 'BlitzKit definitions', 'updated_at': _now_iso()},
        }

        mt = manual_tank.get(name) if isinstance(manual_tank.get(name), dict) else None
        if mt:
            ok, reason = _manual_entry_meta(mt)
            if ok:
                before = json.dumps(item, ensure_ascii=False, sort_keys=True)
                item = _merge_overrides(item, mt.get('value', {})) if isinstance(mt.get('value'), dict) else item
                after = json.dumps(item, ensure_ascii=False, sort_keys=True)
                if before != after:
                    manual_fields_applied += 1
                item['provenance']['manual_override'] = True
                _append_changelog('manual_field_applied', {'tank': name, 'source': mt.get('source'), 'confidence': mt.get('confidence')})
            else:
                _append_changelog('manual_field_skipped', {'tank': name, 'reason': reason})

        ma = manual_armor.get(name) if isinstance(manual_armor.get(name), dict) else None
        if ma:
            ok, reason = _manual_entry_meta(ma)
            if ok:
                hull_from = ma.get('hull') if isinstance(ma.get('hull'), dict) else {}
                turret_from = ma.get('turret') if isinstance(ma.get('turret'), dict) else {}
                # support candidate-style nested structure: front: {value, source,...}
                def _unwrap_triplet(node: dict[str, Any]) -> dict[str, Any]:
                    out: dict[str, Any] = {}
                    for kk in ['front', 'side', 'rear']:
                        v = node.get(kk)
                        if isinstance(v, dict) and 'value' in v:
                            out[kk] = v.get('value')
                        else:
                            out[kk] = v
                    return out
                hull_clean = _unwrap_triplet(hull_from)
                turret_clean = _unwrap_triplet(turret_from)
                a = item.get('armor') if isinstance(item.get('armor'), dict) else {}
                a['hull'] = a.get('hull') if isinstance(a.get('hull'), dict) and any((a.get('hull') or {}).values()) else (hull_clean or a.get('hull') or {})
                a['turret'] = a.get('turret') if isinstance(a.get('turret'), dict) and any((a.get('turret') or {}).values()) else (turret_clean or a.get('turret') or {})
                item['armor'] = a
                armor_fields_applied += 1
                item['provenance']['manual_armor_override'] = True
                _append_changelog('manual_armor_applied', {'tank': name, 'source': ma.get('source'), 'confidence': ma.get('confidence')})
            else:
                _append_changelog('manual_armor_skipped', {'tank': name, 'reason': reason})

        miss = _flatten_missing(item)
        missing_by_tank[name] = miss
        for f in miss:
            missing_by_field.setdefault(f, []).append(name)

        total_probe = 10
        item['quality']['missing_count'] = len(miss)
        item['quality']['completion_score'] = max(0.0, round((total_probe - min(len(miss), total_probe)) / total_probe, 3))

        fs: dict[str, Any] = {
            'firepower.alpha': {'source': 'BlitzKit definitions', 'confidence': 0.9, 'updated_at': output['generated_at']},
            'armor.hull.front': {'source': 'manual_verified' if item.get('provenance', {}).get('manual_armor_override') else 'BlitzKit definitions', 'reference': '', 'confidence': 0.95 if item.get('provenance', {}).get('manual_armor_override') else 0.8, 'updated_at': output['generated_at']},
        }
        item['field_sources'] = {k: v.get('source') for k, v in fs.items()}
        fs_map[name] = fs
        output['tanks'][str(item['tank_id'])] = item

        generated_aliases = _auto_aliases(name)
        generated_aliases.update({_norm_alias(k) for k, v in manual_aliases.items() if str(v) == name})
        item['aliases'] = sorted([a for a in generated_aliases if a])
        for a in item['aliases']:
            alias_conflicts.setdefault(a, set()).add(name)

    output['tank_count'] = len(output['tanks'])

    auto_aliases: dict[str, str] = {}
    ambiguous_aliases: dict[str, list[str]] = {}
    for a, cands in alias_conflicts.items():
        if len(cands) == 1:
            auto_aliases[a] = list(cands)[0]
        else:
            ambiguous_aliases[a] = sorted(list(cands))
    for mk, mv in manual_aliases.items():
        mk2 = _norm_alias(str(mk))
        if not mk2:
            continue
        auto_aliases[mk2] = str(mv)
        ambiguous_aliases.pop(mk2, None)
    output['auto_aliases'] = auto_aliases
    output['ambiguous_aliases'] = ambiguous_aliases

    vr = validate_local_tank_database(output)
    average_completion = 0.0
    if output['tank_count'] > 0:
        average_completion = round(sum((t.get('quality') or {}).get('completion_score', 0.0) for t in output['tanks'].values()) / output['tank_count'], 4)

    by_tier: dict[str, float] = {}
    by_type: dict[str, float] = {}
    tier_buckets: dict[str, list[float]] = {}
    type_buckets: dict[str, list[float]] = {}
    for t in output['tanks'].values():
        tier = str(t.get('tier'))
        typ = str(((t.get('type') or {}).get('label') or '未知'))
        sc = float((t.get('quality') or {}).get('completion_score', 0.0) or 0.0)
        tier_buckets.setdefault(tier, []).append(sc)
        type_buckets.setdefault(typ, []).append(sc)
    for k, arr in tier_buckets.items():
        by_tier[k] = round(sum(arr) / max(1, len(arr)), 4)
    for k, arr in type_buckets.items():
        by_type[k] = round(sum(arr) / max(1, len(arr)), 4)

    worst = sorted([
        {'tank': t.get('canonical_name'), 'tier': t.get('tier'), 'missing_count': (t.get('quality') or {}).get('missing_count', 0)}
        for t in output['tanks'].values()
    ], key=lambda x: (-int(x.get('tier') or 0), -int(x.get('missing_count') or 0)))[:50]

    missing_report = {
        'generated_at': output['generated_at'],
        'missing_by_tank': missing_by_tank,
        'missing_by_field': missing_by_field,
        'priority_suggestions': [
            {'tank': x['tank'], 'tier': x['tier'], 'missing_count': x['missing_count'], 'suggested_file': 'manual_armor_overrides.json'}
            for x in worst if x.get('missing_count', 0) > 0
        ][:50],
    }

    validation_report = {
        'generated_at': output['generated_at'],
        'valid': vr['valid'],
        'tank_count': output['tank_count'],
        'fatal_errors': vr['fatal_errors'],
        'warnings': vr['warnings'],
        'completion': {'average_completion_score': average_completion, 'by_tier': by_tier, 'by_type': by_type},
        'worst_missing_tanks': worst,
    }

    summary = {
        'tank_count': output['tank_count'],
        'valid': vr['valid'],
        'fatal_errors': len(vr['fatal_errors']),
        'warnings': len(vr['warnings']),
        'manual_fields_applied': manual_fields_applied,
        'armor_fields_applied': armor_fields_applied,
        'alias_count': len(manual_aliases),
    }

    if report_missing or dry_run:
        print(json.dumps({'summary': summary, 'validation_report': validation_report}, ensure_ascii=False, indent=2)[:4000])

    if dry_run:
        return output

    if (not vr['valid']) and (not force):
        _save_json(VALIDATION_PATH, validation_report)
        _append_changelog('build_local_tank_database', {'tank_count': output['tank_count'], 'manual_fields_applied': manual_fields_applied, 'armor_fields_applied': armor_fields_applied, 'alias_count': len(manual_aliases), 'valid': False, 'git_commit': '', 'operator': 'script'})
        raise RuntimeError('local_db invalid (fatal errors), use --force to override')

    if DB_PATH.exists():
        backup_name = f"local_tank_database.{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
        (BACKUP_DIR / backup_name).write_text(DB_PATH.read_text(encoding='utf-8'), encoding='utf-8')

    _save_json(DB_PATH, output)
    _save_json(DB_META_PATH, {
        'version': SCHEMA_VERSION,
        'generated_at': output['generated_at'],
        'tank_count': output['tank_count'],
        'definitions_source': loaded.get('metadata', {}),
    })
    _save_json(FIELD_SOURCES_PATH, fs_map)
    _save_json(MISSING_PATH, missing_report)
    _save_json(VALIDATION_PATH, validation_report)
    _append_changelog('build_local_tank_database', {
        'tank_count': output['tank_count'],
        'manual_fields_applied': manual_fields_applied,
        'armor_fields_applied': armor_fields_applied,
        'alias_count': len(manual_aliases),
        'valid': vr['valid'],
        'git_commit': '',
        'operator': 'script',
        'force': force,
    })
    return output


def load_local_db() -> dict[str, Any]:
    return _load_json(DB_PATH, {})


def load_local_db_status() -> dict[str, Any]:
    if not DB_PATH.exists():
        return {'ok': False, 'reason': 'missing', 'db': {}}
    try:
        data = json.loads(DB_PATH.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            return {'ok': False, 'reason': 'parse_failed', 'db': {}}
        return {'ok': True, 'reason': 'ok', 'db': data}
    except Exception:
        return {'ok': False, 'reason': 'parse_failed', 'db': {}}
