from __future__ import annotations

import json
import re
import difflib
import urllib.error
import urllib.request
import yaml
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app import blitzkit_definitions_loader as defs_loader
from qq_agent_service.app import local_tank_db
from qq_agent_service.app import wotinspector_armor_client

SERVICE_ROOT = Path(__file__).resolve().parents[1]
LOG_PATH = SERVICE_ROOT / 'logs' / 'qqagent.log'
STATE_DIR = SERVICE_ROOT / 'state' / 'tank_stats'
CACHE_PATH = STATE_DIR / 'blitzkit_tank_cache.json'
ALIASES_PATH = STATE_DIR / 'tank_aliases.json'
PENDING_PATH = STATE_DIR / 'pending_tank_queries.json'
ARMOR_OVERRIDE_PATH = STATE_DIR / 'tank_armor_overrides.json'

BLITZKIT_TANK_URL = 'https://blitzkit.app/tanks/{slug}/'
CACHE_TTL = timedelta(days=7)
PENDING_TTL = timedelta(minutes=10)
CFG_PATH = SERVICE_ROOT / 'config' / 'config.yaml'

DEFAULT_ALIASES = {
    't62a': 'T-62A',
    'obj140': 'Obj. 140',
    'object140': 'Obj. 140',
    '140': 'Obj. 140',
    'wz113': 'WZ-113',
    '113': 'WZ-113',
    'fv215b183': 'FV215b 183',
    '183': 'FV215b 183',
    '121b': '121B',
    '121 b': '121B',
    'is7': 'IS-7',
    'e100': 'E 100',
    't57': 'T57 Heavy',
    't57heavy': 'T57 Heavy',
    't57-heavy': 'T57 Heavy',
    't57 heavy': 'T57 Heavy',
    'fv183': 'FV215b (183)',
    'fv215b183': 'FV215b (183)',
    'fv215b(183)': 'FV215b (183)',
    'fv215b 183': 'FV215b (183)',
    '183': 'FV215b (183)',
    'fv4005': 'FV4005',
    '4005': 'FV4005',
    'object140': 'Object 140',
    'obj268': 'Object 268',
    '268': 'Object 268',
    'obj263': 'Object 263',
    '263': 'Object 263',
    'obj704': 'Object 704',
    '704': 'Object 704',
    't-62a': 'T-62A',
    'is-7': 'IS-7',
    'is4': 'IS-4',
    'is-4': 'IS-4',
    'e 100': 'E 100',
    'grille15': 'Grille 15',
    'grille': 'Grille 15',
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _armor_fallback_enabled() -> bool:
    try:
        cfg = yaml.safe_load(CFG_PATH.read_text(encoding='utf-8')) or {}
        af = ((cfg.get('tank_stats') or {}).get('armor_fallback') or {}) if isinstance(cfg, dict) else {}
        return bool(af.get('enabled', True))
    except Exception:
        return True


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


def _ensure_armor_overrides() -> dict[str, Any]:
    data = _load_json(ARMOR_OVERRIDE_PATH, {})
    if not isinstance(data, dict):
        data = {}
    changed = False
    if 'T49' not in data:
        data['T49'] = {
            'hull': {'front': 25, 'side': 25, 'rear': 19},
            'turret': {'front': 25, 'side': 25, 'rear': 25},
            'source': 'manual_override',
            'note': 'verified static fallback'
        }
        changed = True
    if changed:
        _save_json(ARMOR_OVERRIDE_PATH, data)
    return data


def _normalize_token(text: str) -> str:
    return re.sub(r'[^a-z0-9]', '', str(text or '').lower())


def normalize_tank_query(text: str) -> dict[str, Any]:
    raw = str(text or '')
    s = raw.lower().strip()
    trans = str.maketrans({
        '（': '(', '）': ')', '－': '-', '—': '-', '–': '-', '＿': '_', '／': '/', '．': '.',
        '０': '0', '１': '1', '２': '2', '３': '3', '４': '4', '５': '5', '６': '6', '７': '7', '８': '8', '９': '9',
    })
    s = s.translate(trans)
    s = re.sub(r'\s+', ' ', s).strip()
    compact = re.sub(r'[\s\-_.()/（）]+', '', s)
    compact = re.sub(r'[^a-z0-9]', '', compact)
    variants = {compact, _normalize_token(raw)}
    if compact.startswith('obj'):
        variants.add('object' + compact[3:])
    if compact.startswith('object'):
        variants.add('obj' + compact[6:])
    m = re.match(r'^fv215b\(?183\)?$', compact)
    if m:
        variants.update({'fv215b183', 'fv183', '183'})
    if compact == 'fv183':
        variants.update({'fv215b183', '183'})
    if compact == 't62a':
        variants.add('t-62a')
    out = {'raw': raw, 'normalized': compact, 'variants': [v for v in variants if v]}
    _log('tank_stats_query_normalized', {'raw_query': raw, 'normalized_query': compact, 'variant_count': len(out['variants'])})
    return out


def _to_slug(text: str) -> str:
    s = str(text or '').strip().lower().replace('object', 'obj.')
    s = s.replace('_', ' ').replace('/', ' ').replace('.', ' ')
    s = re.sub(r'\s+', ' ', s).strip()
    if re.fullmatch(r't\s*\d{2,3}[a-z]?', s):
        m = re.findall(r'[a-z0-9]+', s)
        t = m[0]
        return f"t-{t[1:]}"
    if re.fullmatch(r'obj\s*\d{2,4}', s):
        num = re.sub(r'\D', '', s)
        return f"obj-{num}"
    if re.fullmatch(r'is\s*\d{1,3}', s):
        num = re.sub(r'\D', '', s)
        return f"is-{num}"
    if re.fullmatch(r'e\s*\d{2,3}', s):
        num = re.sub(r'\D', '', s)
        return f"e-{num}"
    if re.fullmatch(r'wz\s*\d{2,3}', s):
        num = re.sub(r'\D', '', s)
        return f"wz-{num}"
    if re.fullmatch(r'\d{2,3}\s*b', s):
        num = re.sub(r'\D', '', s)
        return f"{num}-b"
    if re.fullmatch(r'fv\s*215b\s*183', s):
        return 'fv215b-183'
    return re.sub(r'-+', '-', s.replace(' ', '-')).strip('-')


def _roman(n: int | None) -> str:
    if not n:
        return ''
    val = int(n)
    numerals = [(10, 'X'), (9, 'IX'), (5, 'V'), (4, 'IV'), (1, 'I')]
    out = ''
    for v, sym in numerals:
        while val >= v:
            out += sym
            val -= v
    return out


def _normalize_from_def(t: dict[str, Any]) -> dict[str, Any]:
    armor = t.get('armor') if isinstance(t.get('armor'), dict) else {}
    hull = armor.get('hull') if isinstance(armor.get('hull'), dict) else {}
    turret = armor.get('turret') if isinstance(armor.get('turret'), dict) else {}
    fire = t.get('firepower') if isinstance(t.get('firepower'), dict) else {}
    mob = t.get('mobility') if isinstance(t.get('mobility'), dict) else {}
    vis = t.get('vision') if isinstance(t.get('vision'), dict) else {}

    def trip(d: dict[str, Any]) -> str:
        a, b, c = d.get('front'), d.get('side'), d.get('rear')
        if a is None or b is None or c is None:
            return ''
        return f'{a} / {b} / {c}'

    nation_obj = t.get('nation')
    nation_raw = str((nation_obj.get('raw') if isinstance(nation_obj, dict) else nation_obj) or '')
    class_obj = t.get('tank_class') if t.get('tank_class') is not None else t.get('type')
    class_raw = str((class_obj.get('raw') if isinstance(class_obj, dict) else class_obj) or '')
    nation_map = {
        'usa': '美国', 'ussr': '苏联', 'germany': '德国', 'uk': '英国', 'britain': '英国',
        'china': '中国', 'france': '法国', 'japan': '日本', 'european': '欧洲', 'europe': '欧洲',
    }
    class_map = {
        '0': '轻坦', '1': '中坦', '2': '重坦', '3': '坦歼',
        'lighttank': '轻坦', 'light': '轻坦', 'mediumtank': '中坦', 'medium': '中坦',
        'heavytank': '重坦', 'heavy': '重坦', 'tankdestroyer': '坦歼', 'td': '坦歼',
    }
    nation_label = str((nation_obj.get('label') if isinstance(nation_obj, dict) else '') or nation_map.get(nation_raw.lower(), nation_raw or '未知'))
    type_label = str((class_obj.get('label') if isinstance(class_obj, dict) else '') or class_map.get(re.sub(r'[^a-z0-9]', '', class_raw.lower()), class_map.get(class_raw, class_raw or '未知')))
    _log('tank_stats_enum_mapped', {'field': 'nation', 'raw': nation_raw, 'label': nation_label})
    _log('tank_stats_enum_mapped', {'field': 'type', 'raw': class_raw, 'label': type_label})

    out = {
        'source': 'BlitzKit',
        'slug': str(t.get('slug') or ''),
        'tank_id': str(t.get('tank_id') or ''),
        'canonical_name': str(t.get('canonical_name') or t.get('slug') or ''),
        'nation': nation_raw,
        'nation_label': nation_label,
        'tier': _roman(int(t.get('tier') or 0)) or str(t.get('tier') or ''),
        'tank_type': class_raw,
        'tank_type_label': type_label,
        'schema': 'blitzkit-definitions-v1',
        'normalized': t,
        'stats': {
            'hp': t.get('hp'),
            'hull_armor_raw': hull,
            'turret_armor_raw': turret,
            'hull_armor': trip(hull),
            'turret_armor': trip(turret),
            'spaced_armor': armor.get('spaced') if isinstance(armor.get('spaced'), list) else [],
            'alpha': fire.get('alpha'),
            'penetration': fire.get('penetration') or [],
            'reload_s': fire.get('reload'),
            'clip_reload_s': fire.get('clip_reload'),
            'intraclip_s': fire.get('intraclip'),
            'dpm': fire.get('dpm'),
            'accuracy': fire.get('dispersion'),
            'dispersion_move': fire.get('dispersion_move'),
            'dispersion_shot': fire.get('dispersion_shot'),
            'aim_time_s': fire.get('aim_time'),
            'gun_depression_deg': fire.get('gun_depression'),
            'gun_elevation_deg': fire.get('gun_elevation'),
            'top_speed_kmh': mob.get('top_speed'),
            'reverse_speed_kmh': mob.get('reverse_speed'),
            'engine_power_hp': mob.get('engine_power'),
            'power_to_weight': mob.get('power_to_weight'),
            'hull_traverse_deg_s': mob.get('hull_traverse'),
            'turret_traverse_deg_s': mob.get('turret_traverse'),
            'terrain_resistance': mob.get('terrain_resistance') if isinstance(mob.get('terrain_resistance'), dict) else {},
            'view_range_m': vis.get('view_range'),
            'camo_still': vis.get('camouflage_stationary'),
            'camo_move': vis.get('camouflage_moving'),
            'shell_velocity': fire.get('shell_velocity') or [],
            'shells': fire.get('shells') if isinstance(fire.get('shells'), list) else [],
        },
        'field_sources': {
            'shells': 'BlitzKit definitions' if (fire.get('shells') if isinstance(fire.get('shells'), list) else []) else 'missing',
            'gun_depression': 'BlitzKit definitions' if fire.get('gun_depression') not in (None, '') else 'missing',
            'armor': 'BlitzKit' if (trip(hull) or trip(turret)) else 'missing',
        },
        'armor_fallback_used': False,
        'armor_fallback_source': '',
        'fetched_at': _utc_now().isoformat(),
    }
    _log('tank_stats_normalized_field_summary', {
        'tank': out['canonical_name'],
        'shells_count': len(out['stats'].get('shells') or []),
        'gun_depression': out['stats'].get('gun_depression_deg'),
        'hull_armor': out['stats'].get('hull_armor'),
        'turret_armor': out['stats'].get('turret_armor'),
    })
    _log('blitzkit_tank_schema_normalized', {'tank_name': out['canonical_name'], 'tank_id': out['tank_id']})
    return out


def _armor_missing(stats: dict[str, Any]) -> bool:
    def bad_triplet(v: Any) -> bool:
        s = str(v or '').strip()
        if not s:
            return True
        parts = [x.strip() for x in s.split('/')]
        if len(parts) != 3:
            return True
        try:
            vals = [int(float(x)) for x in parts]
            return all(v <= 0 for v in vals)
        except Exception:
            return True
    return bad_triplet(stats.get('hull_armor')) or bad_triplet(stats.get('turret_armor'))


def _missing_triplet_fields(v: Any) -> list[str]:
    s = str(v or '').strip()
    if not s:
        return ['front', 'side', 'rear']
    parts = [x.strip() for x in s.split('/')]
    if len(parts) != 3:
        return ['front', 'side', 'rear']
    names = ['front', 'side', 'rear']
    missing = []
    for i, p in enumerate(parts):
        try:
            if int(float(p)) <= 0:
                missing.append(names[i])
        except Exception:
            missing.append(names[i])
    return missing


def _merge_armor_if_needed(parsed: dict[str, Any], debug: bool = False) -> dict[str, Any]:
    if not _armor_fallback_enabled():
        return parsed
    stats = parsed.get('stats') if isinstance(parsed.get('stats'), dict) else {}
    if not _armor_missing(stats):
        return parsed
    missing_hull = _missing_triplet_fields(stats.get('hull_armor'))
    missing_turret = _missing_triplet_fields(stats.get('turret_armor'))
    _log('tank_stats_armor_missing_detected', {'tank': parsed.get('canonical_name') or parsed.get('slug'), 'missing_hull_fields': missing_hull, 'missing_turret_fields': missing_turret, 'field': 'armor', 'primary_source': 'BlitzKit'})
    _log('tank_stats_armor_fallback_started', {'tank': parsed.get('canonical_name') or parsed.get('slug'), 'field': 'armor', 'primary_source': 'BlitzKit', 'fallback_source': 'WotInspector', 'cache_hit': False})
    armor = wotinspector_armor_client.fetch_armor(
        str(parsed.get('canonical_name') or ''),
        str(parsed.get('slug') or ''),
        str(parsed.get('tank_id') or ''),
    )
    fallback_source = 'WotInspector'
    if not armor:
        overrides = _ensure_armor_overrides()
        key = str(parsed.get('canonical_name') or '').strip()
        ov = overrides.get(key) if isinstance(overrides.get(key), dict) else None
        if ov:
            armor = {'hull': ov.get('hull') or {}, 'turret': ov.get('turret') or {}, 'source': 'manual_override', 'url': ''}
            fallback_source = 'manual_override'
            _log('tank_stats_armor_manual_override_used', {'tank': key, 'field': 'armor', 'primary_source': 'BlitzKit', 'fallback_source': 'manual_override', 'cache_hit': False})
        else:
            _log('tank_stats_armor_fallback_failed', {'tank': parsed.get('canonical_name') or parsed.get('slug'), 'field': 'armor', 'primary_source': 'BlitzKit', 'fallback_source': 'WotInspector', 'cache_hit': False})
            return parsed
    hull = armor.get('hull') if isinstance(armor.get('hull'), dict) else {}
    turret = armor.get('turret') if isinstance(armor.get('turret'), dict) else {}
    def trip(d: dict[str, Any]) -> str:
        a,b,c=d.get('front'),d.get('side'),d.get('rear')
        if a is None or b is None or c is None:
            return ''
        return f'{a} / {b} / {c}'
    if not str(stats.get('hull_armor') or '').strip():
        stats['hull_armor'] = trip(hull)
    if not str(stats.get('turret_armor') or '').strip():
        stats['turret_armor'] = trip(turret)
    parsed['stats'] = stats
    parsed['armor_fallback_used'] = True
    parsed['armor_fallback_source'] = fallback_source
    fs = parsed.get('field_sources') if isinstance(parsed.get('field_sources'), dict) else {}
    fs['armor'] = 'WotInspector'
    parsed['field_sources'] = fs
    _log('tank_stats_armor_fallback_success', {'tank': parsed.get('canonical_name') or parsed.get('slug'), 'field': 'armor', 'primary_source': 'BlitzKit', 'fallback_source': fallback_source, 'cache_hit': False})
    if debug:
        parsed['armor_probe'] = {
            'armor_missing_detected': True,
            'wotinspector_fallback_called': True,
            'wotinspector_armor': armor,
            'normalized_armor_after_merge': {'hull_armor': stats.get('hull_armor'), 'turret_armor': stats.get('turret_armor')},
        }
    return parsed


def _fetch_text(url: str) -> str:
    req = urllib.request.Request(url, headers={'User-Agent': 'QQAgent/1.0'})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read().decode('utf-8', errors='replace')


def _parse_html_fallback(html: str, slug: str) -> dict[str, Any]:
    text = re.sub(r'<script[\s\S]*?</script>', ' ', html, flags=re.I)
    text = re.sub(r'<style[\s\S]*?</style>', ' ', text, flags=re.I)
    text = re.sub(r'<[^>]+>', ' ', text)
    text = re.sub(r'\s+', ' ', text)
    title = ''
    m = re.search(r'<title>(.*?)</title>', html, re.S | re.I)
    if m:
        title = re.sub(r'\s+', ' ', m.group(1)).strip()
    name = slug
    tier = ''
    nation = ''
    ttype = ''
    mm = re.match(r'^(.*?)\s*-\s*Tier\s*([IVX]+)\s+(.+?)\s+(Light|Medium|Heavy|TD)', title, re.I)
    if mm:
        name, tier, nation, ttype = mm.group(1).strip(), mm.group(2).strip(), mm.group(3).strip(), mm.group(4).strip()

    def pick(label: str):
        x = re.search(rf'{re.escape(label)}\s+(-?[0-9]+(?:\.[0-9]+)?)', text, re.I)
        return float(x.group(1)) if x else None

    return {
        'source': 'BlitzKit', 'slug': slug, 'canonical_name': name, 'nation': nation, 'tier': tier, 'tank_type': ttype,
        'stats': {
            'hp': int(pick('Health') or 0) or None,
            'hull_armor': '', 'turret_armor': '',
            'alpha': int(pick('Damage') or 0) or None,
            'penetration': [int(float(m.group(1))) for m in re.finditer(r'Penetration\s+([0-9]+(?:\.[0-9]+)?)', text, re.I)][:3],
            'reload_s': pick('Reload'), 'dpm': int(pick('DPM') or 0) or None,
            'accuracy': pick('Dispersion still') or pick('Accuracy'), 'aim_time_s': pick('Aim time'),
            'gun_depression_deg': None, 'top_speed_kmh': int(pick('Speed forwards') or pick('Top speed') or 0) or None,
            'reverse_speed_kmh': int(pick('Backwards') or pick('Reverse speed') or 0) or None,
            'engine_power_hp': int(pick('Engine power') or 0) or None, 'turret_traverse_deg_s': pick('Turret traverse speed'),
            'view_range_m': int(pick('View range') or 0) or None, 'camo_still': pick('Camouflage still'), 'camo_move': pick('Moving'),
        },
        'fetched_at': _utc_now().isoformat(),
    }


def _load_cache() -> dict[str, Any]:
    data = _load_json(CACHE_PATH, {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault('fetched_at', '')
    data.setdefault('data_version', '')
    data.setdefault('tanks', {})
    data.setdefault('query_index', {})
    return data


def _save_cache(data: dict[str, Any]) -> None:
    _save_json(CACHE_PATH, data)


def _cache_is_fresh(fetched_at: str) -> bool:
    try:
        dt = datetime.fromisoformat(str(fetched_at or ''))
    except Exception:
        return False
    return (_utc_now() - dt) <= CACHE_TTL


def _definitions_index(force_refresh: bool = False) -> tuple[dict[str, dict[str, Any]], dict[str, str], dict[str, Any]]:
    local_status = local_tank_db.load_local_db_status()
    local = local_status.get('db') if isinstance(local_status.get('db'), dict) else {}
    if not local_status.get('ok'):
        if local_status.get('reason') == 'parse_failed':
            _log('tank_stats_local_db_parse_failed', {'fallback': True})
        else:
            _log('tank_stats_local_db_missing', {'fallback': True})
    else:
        vr = local_tank_db.validate_local_tank_database(local)
        _log('tank_stats_local_db_validated', {
            'db_version': local.get('version'),
            'tank_count': int(local.get('tank_count') or 0),
            'fatal_errors_count': len(vr.get('fatal_errors') or []),
            'warnings_count': len(vr.get('warnings') or []),
        })
        if not vr.get('valid'):
            _log('tank_stats_local_db_validation_failed', {'fallback': True, 'fatal_errors_count': len(vr.get('fatal_errors') or [])})
            local = {}

    if isinstance(local, dict) and isinstance(local.get('tanks'), dict) and local.get('tanks'):
        tanks_local: dict[str, dict[str, Any]] = {}
        aliases_local: dict[str, str] = {}
        auto_aliases = local.get('auto_aliases') if isinstance(local.get('auto_aliases'), dict) else {}
        ambiguous = local.get('ambiguous_aliases') if isinstance(local.get('ambiguous_aliases'), dict) else {}
        for _, t in local.get('tanks', {}).items():
            if not isinstance(t, dict):
                continue
            slug = str(t.get('slug') or _to_slug(t.get('canonical_name')) or '')
            if slug:
                tanks_local[slug] = t
                aliases_local[_normalize_token(t.get('canonical_name'))] = slug
                aliases_local[_normalize_token(slug)] = slug
            for a in list(t.get('aliases') or []):
                aliases_local[_normalize_token(a)] = slug
        for ak, av in auto_aliases.items():
            s = _to_slug(str(av))
            if s:
                aliases_local[_normalize_token(ak)] = s
        _log('tank_stats_auto_alias_generated', {'count': len(auto_aliases)})
        for ak, vals in ambiguous.items():
            if isinstance(vals, list) and vals:
                _log('tank_stats_alias_conflict_detected', {'alias': ak, 'candidate_count': len(vals)})
        _log('tank_stats_local_db_loaded', {'db_version': local.get('version'), 'tank_count': len(tanks_local), 'fallback': False})
        return tanks_local, aliases_local, {'version': local.get('version', 'local-v1'), 'source': 'local_tank_database'}

    _log('tank_stats_local_db_fallback_to_definitions', {'fallback': True})

    loaded = defs_loader.load_definitions(force_refresh=force_refresh)
    tanks: dict[str, dict[str, Any]] = {}
    aliases: dict[str, str] = {}
    meta = loaded.get('metadata') if isinstance(loaded.get('metadata'), dict) else {}
    if loaded.get('ok'):
        tdefs = loaded.get('tank_definitions') if isinstance(loaded.get('tank_definitions'), dict) else {}
        tt = tdefs.get('tanks') if isinstance(tdefs.get('tanks'), dict) else {}
        for _, t in tt.items():
            if not isinstance(t, dict):
                continue
            slug = str(t.get('slug') or '')
            if slug:
                tanks[slug] = t
                aliases[_normalize_token(t.get('canonical_name'))] = slug
                aliases[_normalize_token(slug)] = slug
        la = loaded.get('aliases') if isinstance(loaded.get('aliases'), dict) else {}
        for k, v in la.items():
            slug = _to_slug(v)
            if slug in tanks:
                aliases[_normalize_token(k)] = slug
        _log('tank_alias_auto_generated', {'count': len(aliases)})
    return tanks, aliases, meta


def ensure_aliases() -> dict[str, str]:
    aliases = _load_json(ALIASES_PATH, {})
    if not isinstance(aliases, dict):
        aliases = {}
    merged = {**DEFAULT_ALIASES, **{str(k): str(v) for k, v in aliases.items() if str(k).strip() and str(v).strip()}}
    if aliases != merged:
        _save_json(ALIASES_PATH, merged)
    return merged


def fetch_tank_by_slug(slug: str, force_refresh: bool = False, debug: bool = False) -> dict[str, Any] | None:
    cache = _load_cache()
    tank_map = cache.get('tanks') if isinstance(cache.get('tanks'), dict) else {}
    cached = tank_map.get(slug) if isinstance(tank_map, dict) else None
    if isinstance(cached, dict) and not force_refresh and _cache_is_fresh(str(cached.get('fetched_at') or cache.get('fetched_at') or '')):
        stats = cached.get('stats') if isinstance(cached.get('stats'), dict) else {}
        if 'clip_reload_s' in stats and 'engine_power_hp' in stats and 'shells' in stats and str(cached.get('nation_label') or '') and str(cached.get('tank_type_label') or ''):
            _log('tank_stats_cache_loaded', {'slug': slug, 'cache_hit': True})
            return cached

    tanks, _, meta = _definitions_index(force_refresh=force_refresh)
    if slug not in tanks:
        alt = _normalize_token(slug)
        if alt in tanks:
            slug = alt
    if slug in tanks:
        parsed = _normalize_from_def(tanks[slug])
        if debug:
            parsed['armor_probe'] = {
                'blitzkit_armor_raw': {'hull': parsed.get('stats', {}).get('hull_armor_raw'), 'turret': parsed.get('stats', {}).get('turret_armor_raw')},
                'normalized_armor_before_fallback': {'hull_armor': parsed.get('stats', {}).get('hull_armor'), 'turret_armor': parsed.get('stats', {}).get('turret_armor')},
            }
        parsed = _merge_armor_if_needed(parsed, debug=debug)
        tank_map[slug] = parsed
        cache['tanks'] = tank_map
        cache['fetched_at'] = _utc_now().isoformat()
        cache['data_version'] = str(meta.get('version') or 'blitzkit-definitions-v1')
        _save_cache(cache)
        _log('tank_stats_cache_refreshed', {'slug': slug, 'cache_hit': False, 'source': 'BlitzKitDefinitions'})
        return parsed

    # fallback: HTML parser only when definitions unavailable or no tank match
    _log('tank_stats_html_fallback_used', {'slug': slug})
    _log('tank_stats_field_mapping_fallback', {'tank': slug, 'field': 'all', 'source_path': 'html_fallback', 'value': 'fallback_used'})
    url = BLITZKIT_TANK_URL.format(slug=slug)
    try:
        html = _fetch_text(url)
        if '404' in html[:6000] and '<title>404' in html[:12000].lower():
            return None
        parsed = _parse_html_fallback(html, slug)
        tank_map[slug] = parsed
        cache['tanks'] = tank_map
        cache['fetched_at'] = _utc_now().isoformat()
        cache['data_version'] = 'blitzkit_html_fallback_v1'
        _save_cache(cache)
        _log('tank_stats_cache_refreshed', {'slug': slug, 'cache_hit': False, 'source': 'BlitzKitHTMLFallback'})
        return parsed
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError) as exc:
        _log('tank_stats_data_source_failed', {'slug': slug, 'source': 'BlitzKit', 'error': str(exc)[:200]})
        return None


def _candidate_slugs(query: str) -> list[str]:
    raw = str(query or '').strip()
    nq = normalize_tank_query(raw)
    nkey = str(nq.get('normalized') or '')
    nvariants = list(nq.get('variants') or [])

    tanks, auto_alias, _ = _definitions_index(force_refresh=False)
    manual_alias = ensure_aliases()
    local = local_tank_db.load_local_db()
    ambiguous_aliases = local.get('ambiguous_aliases') if isinstance(local, dict) and isinstance(local.get('ambiguous_aliases'), dict) else {}

    out: list[str] = []
    seen: set[str] = set()

    alias_hit = False
    for v in nvariants + [raw.lower(), nkey]:
        slug = auto_alias.get(v)
        if slug and slug not in seen:
            seen.add(slug)
            out.append(slug)
            alias_hit = True

    for v in nvariants + [raw.lower(), nkey]:
        a = manual_alias.get(v)
        if a:
            slug = _to_slug(a)
            if slug and slug not in seen:
                seen.add(slug)
                out.append(slug)
                alias_hit = True

    for v in nvariants:
        arr = ambiguous_aliases.get(v) if isinstance(ambiguous_aliases.get(v), list) else []
        for cand in arr[:5]:
            s = _to_slug(cand)
            if s and s not in seen:
                seen.add(s)
                out.append(s)

    slug0 = _to_slug(raw)
    if slug0 and slug0 not in seen:
        seen.add(slug0)
        out.append(slug0)

    if alias_hit:
        _log('tank_stats_alias_hit', {'raw_query': raw, 'normalized_query': nkey, 'alias_hit': True, 'candidate_count': len(out)})
    else:
        _log('tank_stats_alias_miss', {'raw_query': raw, 'normalized_query': nkey, 'alias_hit': False})

    # fuzzy candidates from definitions names/slugs + difflib
    fuzzy: list[str] = []
    for slug, t in list(tanks.items()):
        nm = _normalize_token(t.get('canonical_name'))
        if nkey and (nkey in nm or nkey in _normalize_token(slug)):
            fuzzy.append(slug)
        if len(fuzzy) >= 30:
            break
    pool = {_normalize_token(k): k for k in list(tanks.keys())}
    for _, t in list(tanks.items())[:1000]:
        if isinstance(t, dict):
            pool[_normalize_token(t.get('canonical_name'))] = str(t.get('slug') or '')
    close = difflib.get_close_matches(nkey, list(pool.keys()), n=8, cutoff=0.6)
    for ck in close:
        s = pool.get(ck)
        if s:
            fuzzy.append(s)

    for s in fuzzy:
        if s and s not in seen:
            seen.add(s)
            out.append(s)
        if len(out) >= 8:
            break

    if fuzzy:
        _log('tank_stats_fuzzy_candidates_found', {'raw_query': raw, 'normalized_query': nkey, 'candidate_count': len(out)})

    return out


def resolve_tank(query: str, *, force_refresh: bool = False, debug: bool = False) -> dict[str, Any]:
    text = str(query or '').strip()
    if not text:
        return {'status': 'not_found', 'query': text, 'candidates': []}
    cache = _load_cache()
    qidx = cache.get('query_index') if isinstance(cache.get('query_index'), dict) else {}
    nkey = _normalize_token(text)
    if isinstance(qidx, dict) and qidx.get(nkey):
        slug = str(qidx.get(nkey) or '')
        tank = fetch_tank_by_slug(slug, force_refresh=force_refresh, debug=debug)
        if tank:
            _log('tank_stats_local_db_tank_found', {'tank': str(tank.get('canonical_name') or slug), 'fallback': False})
            out = {'status': 'found', 'query': text, 'canonical_name': str(tank.get('canonical_name') or ''), 'tank_id': slug, 'slug': slug, 'tank': tank, 'candidates': []}
            if debug:
                out['debug_probe'] = {
                    'tank': str(tank.get('canonical_name') or slug),
                    'canonical_name': str(tank.get('canonical_name') or slug),
                    'tank_id': slug,
                    'blitzkit_armor_raw': (tank.get('armor_probe') or {}).get('blitzkit_armor_raw'),
                    'normalized_armor_before_fallback': (tank.get('armor_probe') or {}).get('normalized_armor_before_fallback'),
                    'armor_missing_detected': bool(tank.get('armor_fallback_used')) or bool((tank.get('armor_probe') or {}).get('normalized_armor_before_fallback')),
                    'wotinspector_fallback_called': bool(tank.get('armor_fallback_used')),
                    'wotinspector_url': ((tank.get('armor_probe') or {}).get('wotinspector_armor') or {}).get('url', ''),
                    'wotinspector_parse_success': bool(tank.get('armor_fallback_used')),
                    'wotinspector_armor': (tank.get('armor_probe') or {}).get('wotinspector_armor'),
                    'normalized_armor_after_merge': (tank.get('armor_probe') or {}).get('normalized_armor_after_merge'),
                    'formatter_armor_input': {'hull_armor': (tank.get('stats') or {}).get('hull_armor'), 'turret_armor': (tank.get('stats') or {}).get('turret_armor')},
                }
            return out

    candidates: list[dict[str, str]] = []
    for slug in _candidate_slugs(text):
        tank = fetch_tank_by_slug(slug, force_refresh=force_refresh, debug=debug)
        if tank:
            name = str(tank.get('canonical_name') or slug)
            _log('tank_stats_local_db_tank_found', {'tank': name, 'fallback': False})
            qidx[nkey] = slug
            qidx[_normalize_token(name)] = slug
            cache['query_index'] = qidx
            _save_cache(cache)
            _log('tank_stats_resolve_success', {'query': text, 'canonical_name': name, 'tank_id': slug, 'source': 'BlitzKit'})
            out = {'status': 'found', 'query': text, 'canonical_name': name, 'tank_id': slug, 'slug': slug, 'tank': tank, 'candidates': []}
            if debug:
                out['debug_probe'] = {
                    'tank': name,
                    'canonical_name': name,
                    'tank_id': slug,
                    'blitzkit_armor_raw': (tank.get('armor_probe') or {}).get('blitzkit_armor_raw'),
                    'normalized_armor_before_fallback': (tank.get('armor_probe') or {}).get('normalized_armor_before_fallback'),
                    'armor_missing_detected': bool(tank.get('armor_fallback_used')) or bool((tank.get('armor_probe') or {}).get('normalized_armor_before_fallback')),
                    'wotinspector_fallback_called': bool(tank.get('armor_fallback_used')),
                    'wotinspector_parse_success': bool(tank.get('armor_fallback_used')),
                    'normalized_armor_after_merge': (tank.get('armor_probe') or {}).get('normalized_armor_after_merge'),
                    'formatter_armor_input': {
                        'hull_armor': (tank.get('stats') or {}).get('hull_armor'),
                        'turret_armor': (tank.get('stats') or {}).get('turret_armor'),
                    }
                }
            return out
        candidates.append({'slug': slug, 'name': slug.replace('-', ' ').title()})

    if candidates and not (len(candidates) == 1 and candidates[0].get('slug') == _to_slug(text)):
        cands = candidates[:5]
        _log('tank_stats_resolve_candidates', {'query': text, 'candidate_count': len(cands)})
        return {'status': 'candidates', 'query': text, 'candidates': cands}

    _log('tank_stats_resolve_not_found', {'query': text})
    _log('tank_stats_local_db_tank_missing', {'tank': text, 'fallback': True})
    return {'status': 'not_found', 'query': text, 'candidates': []}


def store_pending_query(group_id: str, user_id: str, query: str, candidates: list[dict[str, str]]) -> None:
    data = _load_json(PENDING_PATH, {})
    if not isinstance(data, dict):
        data = {}
    key = f'{group_id}:{user_id}'
    now = _utc_now()
    data[key] = {
        'group_id': group_id,
        'user_id': user_id,
        'query': query,
        'candidates': candidates,
        'created_at': now.isoformat(),
        'expires_at': (now + PENDING_TTL).isoformat(),
    }
    _save_json(PENDING_PATH, data)


def load_pending_query(group_id: str, user_id: str) -> dict[str, Any] | None:
    data = _load_json(PENDING_PATH, {})
    if not isinstance(data, dict):
        return None
    key = f'{group_id}:{user_id}'
    item = data.get(key)
    if not isinstance(item, dict):
        return None
    try:
        exp = datetime.fromisoformat(str(item.get('expires_at') or ''))
        if _utc_now() > exp:
            data.pop(key, None)
            _save_json(PENDING_PATH, data)
            return None
    except Exception:
        data.pop(key, None)
        _save_json(PENDING_PATH, data)
        return None
    return item


def clear_pending_query(group_id: str, user_id: str) -> None:
    data = _load_json(PENDING_PATH, {})
    if not isinstance(data, dict):
        return
    key = f'{group_id}:{user_id}'
    if key in data:
        data.pop(key, None)
        _save_json(PENDING_PATH, data)


def parse_selection_index(text: str) -> int | None:
    m = re.search(r'第\s*(\d+)\s*个', str(text or ''))
    if not m:
        m = re.search(r'选\s*(\d+)', str(text or ''))
    if not m:
        return None
    try:
        idx = int(m.group(1))
        return idx if idx > 0 else None
    except Exception:
        return None
