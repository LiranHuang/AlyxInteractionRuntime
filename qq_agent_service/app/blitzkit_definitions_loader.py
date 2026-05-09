from __future__ import annotations

import importlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]
STATE_DIR = SERVICE_ROOT / 'state' / 'tank_stats'
ASSETS_DIR = STATE_DIR / 'blitzkit_assets'
PROTO_DIR = ASSETS_DIR / 'proto'
RUNTIME_PB2_DIR = ASSETS_DIR / 'py_proto'
LOCAL_PB2_DIR = SERVICE_ROOT / 'app' / 'blitzkit_proto'
LOG_PATH = SERVICE_ROOT / 'logs' / 'qqagent.log'

TANK_PB_URL = 'https://assets.blitzkit.app/definitions/tanks.pb'
MODEL_PB_URL = 'https://assets.blitzkit.app/definitions/models.pb'
EQUIP_PB_URL = 'https://assets.blitzkit.app/definitions/equipment.pb'
PROVISION_PB_URL = 'https://assets.blitzkit.app/definitions/provisions.pb'
SKILL_PB_URL = 'https://assets.blitzkit.app/definitions/skills.pb'
CONSUMABLE_PB_URL = 'https://assets.blitzkit.app/definitions/consumables.pb'
CACHE_TTL = timedelta(days=7)

TANK_DEFINITIONS_JSON = ASSETS_DIR / 'tank_definitions.json'
MODEL_DEFINITIONS_JSON = ASSETS_DIR / 'model_definitions.json'
ALIASES_JSON = ASSETS_DIR / 'aliases.json'
METADATA_JSON = ASSETS_DIR / 'metadata.json'


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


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


def _download(url: str, path: Path) -> None:
    req = urllib.request.Request(url, headers={'User-Agent': 'QQAgent/1.0'})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _fetch_proto_files() -> None:
    base = 'https://raw.githubusercontent.com/blitzkit/blitzkit/main/packages/core/src/protos/'
    names = [
        'tank_definitions.proto', 'model_definitions.proto', 'equipment_definitions.proto',
        'provision_definitions.proto', 'consumable_definitions.proto', 'skill_definitions.proto', 'i18n.proto'
    ]
    PROTO_DIR.mkdir(parents=True, exist_ok=True)
    for n in names:
        _download(base + n, PROTO_DIR / n)


def _has_module(name: str) -> bool:
    try:
        importlib.import_module(name)
        return True
    except Exception:
        return False


def _local_pb2_available() -> bool:
    return (LOCAL_PB2_DIR / 'tank_definitions_pb2.py').exists() and (LOCAL_PB2_DIR / 'i18n_pb2.py').exists()


def _capability_check() -> dict[str, Any]:
    cap = {
        'protobuf_available': _has_module('google.protobuf'),
        'grpcio_tools_available': _has_module('grpc_tools.protoc'),
        'local_pb2_available': _local_pb2_available(),
        'predecoded_json_available': TANK_DEFINITIONS_JSON.exists(),
    }
    _log('blitzkit_definitions_capability_checked', cap)
    return cap


def _compile_runtime_pb2() -> bool:
    if not _has_module('grpc_tools.protoc'):
        return False
    if not PROTO_DIR.exists():
        _fetch_proto_files()
    if RUNTIME_PB2_DIR.exists():
        shutil.rmtree(RUNTIME_PB2_DIR)
    RUNTIME_PB2_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable, '-m', 'grpc_tools.protoc', f'-I{PROTO_DIR}', f'--python_out={RUNTIME_PB2_DIR}',
        str(PROTO_DIR / 'i18n.proto'),
        str(PROTO_DIR / 'tank_definitions.proto'),
        str(PROTO_DIR / 'model_definitions.proto'),
        str(PROTO_DIR / 'equipment_definitions.proto'),
        str(PROTO_DIR / 'provision_definitions.proto'),
        str(PROTO_DIR / 'consumable_definitions.proto'),
        str(PROTO_DIR / 'skill_definitions.proto'),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    return res.returncode == 0


def _load_pb2_module(from_dir: Path):
    mod_path = from_dir / 'tank_definitions_pb2.py'
    if not mod_path.exists():
        return None
    sys.path.insert(0, str(from_dir))
    spec = importlib.util.spec_from_file_location('tank_definitions_pb2', str(mod_path))
    if not spec or not spec.loader:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _normalize_tank_dict(t: dict[str, Any], tid: int) -> dict[str, Any]:
    name = str(t.get('canonical_name') or t.get('slug') or '')
    return {
        'tank_id': tid,
        'slug': str(t.get('slug') or ''),
        'canonical_name': name,
        'short_name': re.sub(r'[^A-Za-z0-9]', '', name),
        'nation': str(t.get('nation') or ''),
        'tier': int(t.get('tier') or 0),
        'type': str(t.get('type') or ''),
        'tank_class': str(t.get('tank_class') or ''),
        'is_collectible': bool(t.get('is_collectible', False)),
        'is_premium': bool(t.get('is_premium', False)),
        'hp': t.get('hp'),
        'armor': t.get('armor') or {'hull': {'front': None, 'side': None, 'rear': None}, 'turret': {'front': None, 'side': None, 'rear': None}},
        'firepower': t.get('firepower') or {},
        'mobility': t.get('mobility') or {},
        'vision': t.get('vision') or {},
        'equipment': t.get('equipment') or [],
        'provisions': t.get('provisions') or [],
        'consumables': t.get('consumables') or [],
        'crew_skills': t.get('crew_skills') or [],
    }


def _parse_tank_pb(pb_path: Path, pb2_dir: Path) -> dict[str, Any]:
    mod = _load_pb2_module(pb2_dir)
    if mod is None:
        raise RuntimeError('pb2 module load failed')
    msg = mod.TankDefinitions()
    msg.ParseFromString(pb_path.read_bytes())
    out: dict[str, Any] = {'tanks': {}}
    for tid, t in msg.tanks.items():
        name_en = ''
        try:
            name_en = t.name.locales.get('en', '')
        except Exception:
            pass
        base = {
            'slug': getattr(t, 'slug', ''),
            'canonical_name': name_en or getattr(t, 'slug', ''),
            'nation': getattr(t, 'nation', ''),
            'tier': int(getattr(t, 'tier', 0) or 0),
            'type': str(getattr(t, 'type', '')),
            'tank_class': str(getattr(t, 'class', '')),
            'is_collectible': bool(getattr(t, 'collectible', False) if hasattr(t, 'collectible') else False),
            'is_premium': bool(getattr(t, 'premium', False) if hasattr(t, 'premium') else False),
            'hp': int(getattr(t, 'health', 0) or 0),
        }

        armor = {'hull': {'front': None, 'side': None, 'rear': None}, 'turret': {'front': None, 'side': None, 'rear': None}, 'spaced': []}
        firepower = {
            'alpha': None, 'penetration': [], 'reload': None, 'clip_reload': None, 'intraclip': None,
            'dpm': None, 'aim_time': None, 'dispersion': None, 'dispersion_move': None, 'dispersion_shot': None,
            'gun_depression': None, 'gun_elevation': None, 'shell_velocity': [], 'shells': [],
        }
        mobility = {'top_speed': None, 'reverse_speed': None, 'engine_power': None, 'power_to_weight': None, 'hull_traverse': None, 'turret_traverse': None, 'terrain_resistance': {}}
        vision = {'view_range': None, 'camouflage_stationary': None, 'camouflage_moving': None}

        if getattr(t, 'turrets', None):
            tr = t.turrets[0]
            if hasattr(tr, 'armor'):
                aa = list(getattr(tr, 'armor'))
                if len(aa) >= 3:
                    armor['turret'] = {'front': int(aa[0]), 'side': int(aa[1]), 'rear': int(aa[2])}
            if hasattr(tr, 'traverse_speed'):
                mobility['turret_traverse'] = float(tr.traverse_speed)
            if hasattr(tr, 'view_range'):
                vision['view_range'] = int(tr.view_range)
            if getattr(tr, 'guns', None):
                g = tr.guns[0]
                if hasattr(g, 'aim_time'):
                    firepower['aim_time'] = float(g.aim_time)
                if hasattr(g, 'dispersion_base'):
                    firepower['dispersion'] = float(g.dispersion_base)
                if hasattr(g, 'dispersion_traverse'):
                    firepower['dispersion_move'] = float(g.dispersion_traverse)
                if hasattr(g, 'dispersion_shot'):
                    firepower['dispersion_shot'] = float(g.dispersion_shot)
                if hasattr(g, 'assault_ranges'):
                    ar = g.assault_ranges
                    if hasattr(ar, 'pitch_down'):
                        firepower['gun_depression'] = float(ar.pitch_down)
                    if hasattr(ar, 'pitch_up'):
                        firepower['gun_elevation'] = float(ar.pitch_up)

                if getattr(g, 'shells', None):
                    shells = list(g.shells)
                    if shells:
                        firepower['alpha'] = int(getattr(shells[0], 'armor_damage', 0) or 0) or None
                        pens: list[int] = []
                        vels: list[int] = []
                        for i, s in enumerate(shells[:3]):
                            try:
                                pens.append(int(getattr(s.penetration, 'near', 0) or 0))
                            except Exception:
                                pass
                            try:
                                vels.append(int(getattr(s, 'velocity', 0) or 0))
                            except Exception:
                                pass
                            shell_type_map = {0: 'AP', 1: 'HEAT', 2: 'APCR', 3: 'HE'}
                            shell_type = shell_type_map.get(int(getattr(s, 'type', -1) or -1), 'SHELL')
                            if shell_type == 'SHELL':
                                shell_type = ['AP', 'APCR', 'HE'][i] if i < 3 else 'SHELL'
                            firepower['shells'].append({
                                'type': shell_type,
                                'name': shell_type,
                                'damage': int(getattr(s, 'armor_damage', 0) or 0) or None,
                                'penetration': int(getattr(s.penetration, 'near', 0) or 0) or None,
                                'velocity': int(getattr(s, 'velocity', 0) or 0) or None,
                            })
                        firepower['penetration'] = [x for x in pens if x > 0]
                        firepower['shell_velocity'] = [x for x in vels if x > 0]
                        _log('tank_stats_shell_fields_mapped', {'tank': base['canonical_name'], 'field': 'shells', 'source_path': 'turret.gun.shells', 'value': firepower['shells'][:3]})

                if hasattr(g, 'regular') and g.HasField('regular') and getattr(g.regular, 'reload', 0):
                    firepower['reload'] = float(g.regular.reload)
                if hasattr(g, 'auto_loader') and g.HasField('auto_loader'):
                    if getattr(g.auto_loader, 'clip_reload', 0):
                        firepower['clip_reload'] = float(g.auto_loader.clip_reload)
                    if getattr(g.auto_loader, 'intra_clip', 0):
                        firepower['intraclip'] = float(g.auto_loader.intra_clip)
                    if firepower['reload'] is None and firepower['intraclip']:
                        firepower['reload'] = float(firepower['intraclip'])

                if firepower['alpha'] and firepower['reload']:
                    try:
                        firepower['dpm'] = int(float(firepower['alpha']) * 60.0 / float(firepower['reload']))
                    except Exception:
                        pass

        if getattr(t, 'armor', None):
            aa = list(getattr(t, 'armor'))
            if len(aa) >= 3:
                armor['hull'] = {'front': int(aa[0]), 'side': int(aa[1]), 'rear': int(aa[2])}

        if getattr(t, 'engines', None):
            e = t.engines[0]
            if hasattr(e, 'power'):
                power = float(e.power)
                mobility['engine_power'] = power
                weight = float(getattr(t, 'weight', 0.0) or 0.0)
                if weight > 1000:
                    weight = weight / 1000.0
                mobility['power_to_weight'] = (power / weight) if weight > 0 else None
        if hasattr(t, 'speed_forwards'):
            mobility['top_speed'] = int(float(getattr(t, 'speed_forwards') or 0) or 0) or None
        if hasattr(t, 'speed_backwards'):
            mobility['reverse_speed'] = int(float(getattr(t, 'speed_backwards') or 0) or 0) or None
        if getattr(t, 'tracks', None):
            tk = t.tracks[0]
            if hasattr(tk, 'traverse_speed'):
                mobility['hull_traverse'] = float(tk.traverse_speed)
            mobility['terrain_resistance'] = {
                'hard': float(getattr(tk, 'resistance_hard', 0) or 0) or None,
                'medium': float(getattr(tk, 'resistance_medium', 0) or 0) or None,
                'soft': float(getattr(tk, 'resistance_soft', 0) or 0) or None,
            }

        if hasattr(t, 'camouflage_still'):
            vision['camouflage_stationary'] = float(getattr(t, 'camouflage_still') or 0) or None
        if hasattr(t, 'camouflage_moving'):
            vision['camouflage_moving'] = float(getattr(t, 'camouflage_moving') or 0) or None

        tank_name = base['canonical_name']
        fields_to_probe = {
            'alpha': firepower.get('alpha'),
            'penetration': firepower.get('penetration'),
            'shell_velocity': firepower.get('shell_velocity'),
            'reload': firepower.get('reload'),
            'clip_reload': firepower.get('clip_reload'),
            'intraclip': firepower.get('intraclip'),
            'dpm': firepower.get('dpm'),
            'aim_time': firepower.get('aim_time'),
            'dispersion': firepower.get('dispersion'),
            'dispersion_on_move': firepower.get('dispersion_move'),
            'gun_depression': firepower.get('gun_depression'),
            'gun_elevation': firepower.get('gun_elevation'),
            'hull_armor': armor.get('hull'),
            'turret_armor': armor.get('turret'),
            'top_speed': mobility.get('top_speed'),
            'reverse_speed': mobility.get('reverse_speed'),
            'engine_power': mobility.get('engine_power'),
            'power_to_weight': mobility.get('power_to_weight'),
            'terrain_resistance': mobility.get('terrain_resistance'),
            'traverse': mobility.get('hull_traverse'),
            'view_range': vision.get('view_range'),
            'camouflage_stationary': vision.get('camouflage_stationary'),
            'camouflage_moving': vision.get('camouflage_moving'),
        }
        for field_name, value in fields_to_probe.items():
            if value in (None, '', []):
                _log('tank_stats_field_mapping_missing', {'tank': tank_name, 'field': field_name, 'reason': 'missing_in_definitions'})
            else:
                _log('tank_stats_field_mapping_found', {'tank': tank_name, 'field': field_name, 'source_path': 'definitions', 'value': value})

        base.update({'armor': armor, 'firepower': firepower, 'mobility': mobility, 'vision': vision, 'equipment': [], 'provisions': [], 'consumables': [], 'crew_skills': []})
        out['tanks'][str(tid)] = _normalize_tank_dict(base, int(tid))
    return out


def _auto_aliases(tanks: dict[str, Any]) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for t in tanks.values():
        if not isinstance(t, dict):
            continue
        name = str(t.get('canonical_name') or '').strip()
        if not name:
            continue
        key1 = re.sub(r'[^a-z0-9]', '', name.lower())
        if key1:
            aliases[key1] = name
        slug = str(t.get('slug') or '')
        key2 = re.sub(r'[^a-z0-9]', '', slug.lower())
        if key2:
            aliases[key2] = name
        if key2.startswith('obj'):
            aliases[key2.replace('obj', 'object', 1)] = name
    aliases.update({'183': 'FV215b 183'})
    return aliases


def _load_json_cache_result() -> dict[str, Any]:
    return {
        'ok': True,
        'cache_hit': True,
        'tank_definitions': _load_json(TANK_DEFINITIONS_JSON, {}),
        'model_definitions': _load_json(MODEL_DEFINITIONS_JSON, {}),
        'aliases': _load_json(ALIASES_JSON, {}),
        'metadata': _load_json(METADATA_JSON, {}),
    }


def load_definitions(force_refresh: bool = False) -> dict[str, Any]:
    cap = _capability_check()
    meta = _load_json(METADATA_JSON, {})
    fetched_at = str(meta.get('fetched_at') or '')
    fresh = False
    try:
        if fetched_at:
            fresh = (_utc_now() - datetime.fromisoformat(fetched_at)) <= CACHE_TTL
    except Exception:
        fresh = False

    if not force_refresh and fresh and TANK_DEFINITIONS_JSON.exists():
        _log('blitzkit_definitions_decode_mode_selected', {'decode_mode': 'json_cache', **cap})
        _log('blitzkit_definitions_cache_loaded', {'cache_hit': True, 'source_url': TANK_PB_URL})
        return _load_json_cache_result()

    if not force_refresh:
        _log('blitzkit_definitions_cache_stale', {'source_url': TANK_PB_URL, 'fetched_at': fetched_at})

    decode_mode = 'html_fallback'
    if cap['protobuf_available'] and cap['local_pb2_available']:
        decode_mode = 'local_pb2'
    elif cap['protobuf_available'] and cap['grpcio_tools_available']:
        decode_mode = 'live_proto'
    elif cap['predecoded_json_available']:
        decode_mode = 'json_cache'

    _log('blitzkit_definitions_decode_mode_selected', {'decode_mode': decode_mode, **cap})

    if decode_mode == 'json_cache':
        return _load_json_cache_result()

    if decode_mode not in {'local_pb2', 'live_proto'}:
        return {'ok': False, 'error': 'no decode capability'}

    _log('blitzkit_definitions_fetch_started', {'source_url': TANK_PB_URL})
    try:
        ASSETS_DIR.mkdir(parents=True, exist_ok=True)
        _download(TANK_PB_URL, ASSETS_DIR / 'tanks.pb')
        _download(MODEL_PB_URL, ASSETS_DIR / 'models.pb')
        for u, fn in [(EQUIP_PB_URL, 'equipment.pb'), (PROVISION_PB_URL, 'provisions.pb'), (SKILL_PB_URL, 'skills.pb')]:
            try:
                _download(u, ASSETS_DIR / fn)
            except Exception:
                pass
        try:
            _download(CONSUMABLE_PB_URL, ASSETS_DIR / 'consumables.pb')
        except Exception:
            pass

        pb2_dir = LOCAL_PB2_DIR
        if decode_mode == 'live_proto':
            _fetch_proto_files()
            if not _compile_runtime_pb2():
                raise RuntimeError('runtime proto compile failed')
            pb2_dir = RUNTIME_PB2_DIR

        tdefs = _parse_tank_pb(ASSETS_DIR / 'tanks.pb', pb2_dir)
        aliases = _auto_aliases(tdefs.get('tanks', {}))
        _save_json(TANK_DEFINITIONS_JSON, tdefs)
        _save_json(MODEL_DEFINITIONS_JSON, {'source': MODEL_PB_URL})
        _save_json(ALIASES_JSON, aliases)
        metadata = {
            'fetched_at': _utc_now().isoformat(),
            'source_url': TANK_PB_URL,
            'version': 'blitzkit-definitions-v1',
            'etag': '',
            'schema': 'blitzkit-definitions-v1',
            'requires_decode': True,
            'tank_definitions_url': TANK_PB_URL,
            'model_definitions_url': MODEL_PB_URL,
            'other_assets': [EQUIP_PB_URL, PROVISION_PB_URL, SKILL_PB_URL, CONSUMABLE_PB_URL],
            'source_type': 'protobuf',
            'decode_mode': decode_mode,
        }
        _save_json(METADATA_JSON, metadata)
        _log('blitzkit_definitions_fetch_success', {
            'source_url': TANK_PB_URL,
            'tank_count': len(tdefs.get('tanks', {})),
            'definitions_version': metadata['version'],
            'cache_hit': False,
        })
        _log('tank_alias_auto_generated', {'count': len(aliases)})
        return {'ok': True, 'cache_hit': False, 'tank_definitions': tdefs, 'model_definitions': {}, 'aliases': aliases, 'metadata': metadata}
    except Exception as exc:
        _log('blitzkit_definitions_fetch_failed', {'source_url': TANK_PB_URL, 'error': str(exc)[:300]})
        if TANK_DEFINITIONS_JSON.exists():
            return _load_json_cache_result()
        return {'ok': False, 'error': str(exc)}
