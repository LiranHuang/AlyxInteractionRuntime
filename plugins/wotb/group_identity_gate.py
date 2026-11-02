from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from plugins.wotb.binding import get_wotb_bindings_path
from alyx_interaction_runtime.app.config_service import get_service_log_root, get_state_root

# This is a WoTB policy module, but its persisted cache and audit stream retain
# their existing service-owned locations across the source relocation.
SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
STATE_DIR = get_state_root() / 'group_identity_index'
BINDINGS_PATH = get_wotb_bindings_path()
LOG_PATH = get_service_log_root() / 'alyx.log'
CACHE_TTL_SECONDS = 600
GLOBAL_BINDINGS_KEY = 'global'


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as handle:
        handle.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def normalize_game_id_for_uniqueness(game_id: str) -> str:
    text = str(game_id or '').strip().lower()
    text = re.sub(r'[_./\-\s]+', '', text)
    return re.sub(r'[^a-z0-9]', '', text)


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def _cache_path(group_id: str) -> Path:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    return STATE_DIR / f'group_identity_index_{group_id}.json'


def _load_bindings_bucket() -> dict[str, Any]:
    data = _load_json(BINDINGS_PATH, {})
    if not isinstance(data, dict):
        return {}
    bucket = data.get(GLOBAL_BINDINGS_KEY) if isinstance(data.get(GLOBAL_BINDINGS_KEY), dict) else {}
    return bucket if isinstance(bucket, dict) else {}


def _entry_from_member(member: dict[str, Any], bindings: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    uid = str(member.get('user_id') or '').strip()
    card = str(member.get('card') or '').strip()
    nick = str(member.get('nickname') or '').strip()
    from alyx_interaction_runtime.app.plugin_dispatch import request_plugin_decision
    decision = request_plugin_decision('group_card_audit', 'group_card_audit.parse_card.v1', {'card': card, 'expected_game_id': ''})
    parsed = decision.get('parsed') if isinstance(decision, dict) else {}
    game_id = str(parsed.get('game_id') or '').strip() if isinstance(parsed, dict) and parsed.get('valid') is True else ''
    norm = normalize_game_id_for_uniqueness(game_id)
    if not norm:
        return None, ''
    binding = bindings.get(uid) if isinstance(bindings.get(uid), dict) else None
    bound_game_id = str((binding or {}).get('nickname') or '').strip()
    bound_server = str((binding or {}).get('server') or '').strip() or None
    bound_norm = normalize_game_id_for_uniqueness(bound_game_id)
    return {
        'user_id': uid, 'card': card, 'nickname': nick, 'game_id_from_card': game_id,
        'bound_game_id': bound_game_id or None, 'bound_server': bound_server,
        'bound_match_card': (bound_norm == norm) if bound_norm else None,
    }, norm


def build_group_card_identity_index(group_id: str, *, force_refresh: bool = False) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    now = time.time()
    cache_path = _cache_path(gid)
    if not force_refresh:
        cached = _load_json(cache_path, {})
        if isinstance(cached, dict):
            fetched_at = float(cached.get('fetched_at_ts', 0) or 0)
            if fetched_at and now - fetched_at <= CACHE_TTL_SECONDS:
                _log('group_identity_index_cache_hit', {'group_id': gid, 'age_seconds': int(now - fetched_at)})
                return cached
    _log('group_identity_index_cache_miss', {'group_id': gid, 'force_refresh': bool(force_refresh)})
    _log('group_identity_index_build_started', {'group_id': gid})
    from alyx_interaction_runtime.app.plugin_dispatch import request_plugin_decision
    decision = request_plugin_decision('group_card_audit', 'group_card_audit.list_members.v1', {'group_id': gid, 'refresh': bool(force_refresh)})
    members = decision.get('members') if isinstance(decision, dict) else None
    error = decision.get('error') if isinstance(decision, dict) else None
    if not isinstance(members, list) or not isinstance(error, str):
        return {'group_id': gid, 'fetched_at_ts': now, 'error': 'group_card_audit_plugin_unavailable', 'index': {}}
    if error:
        output = {'group_id': gid, 'fetched_at_ts': now, 'error': error, 'index': {}}
        cache_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding='utf-8')
        _log('group_identity_index_build_finished', {'group_id': gid, 'member_count': 0, 'error': error})
        return output
    bindings = _load_bindings_bucket()
    index: dict[str, Any] = {}
    for member in members:
        row, norm = _entry_from_member(member, bindings)
        if not row or not norm:
            continue
        bucket = index.setdefault(norm, {'members': [], 'duplicate': False})
        bucket['members'].append(row)
    for norm, bucket in index.items():
        duplicate = len(bucket.get('members', [])) > 1
        bucket['duplicate'] = duplicate
        if duplicate:
            _log('group_identity_duplicate_found', {'group_id': gid, 'normalized_id': norm, 'duplicate_count': len(bucket.get('members', []))})
    output = {'group_id': gid, 'fetched_at_ts': now, 'index': index}
    cache_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding='utf-8')
    _log('group_identity_index_build_finished', {'group_id': gid, 'member_count': len(members), 'identity_keys': len(index)})
    return output


def _is_identity_related_text(text: str) -> bool:
    keys = ('我的战绩', '我的WOTB', '我的坦闪', '我的闪击战', '我的账号', '查看我的账号', '查看我的战绩', '对比我', '比较我', '和我')
    return any(key in str(text or '').strip() for key in keys)


def identity_gate_check(group_id: str, user_id: str, text: str, *, explicit_query: bool = False) -> dict[str, Any]:
    if explicit_query:
        return {'allowed': True, 'action': 'allow', 'reason': 'explicit_query'}
    if not _is_identity_related_text(text):
        return {'allowed': True, 'action': 'allow', 'reason': 'non_identity_feature'}
    binding = _load_bindings_bucket().get(str(user_id or '').strip())
    if isinstance(binding, dict) and str(binding.get('nickname') or '').strip():
        _log('group_identity_gate_allowed', {'group_id': group_id, 'user_id': user_id, 'action': 'allow', 'reason': 'bound_account_query', 'bound_game_id': str(binding.get('nickname') or '')})
        return {'allowed': True, 'action': 'allow', 'reason': 'bound_account_query', 'identity_source': 'bound_account'}
    _log('group_identity_gate_allowed', {'group_id': group_id, 'user_id': user_id, 'action': 'allow', 'reason': 'no_bound_account'})
    return {'allowed': True, 'action': 'allow', 'reason': 'no_bound_account'}
