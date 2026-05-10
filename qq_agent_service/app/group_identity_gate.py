from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from qq_agent_service.app.config_service import get_wotb_bindings_path
from qq_agent_service.skills.group_card_audit import _list_group_members, parse_group_card

SERVICE_ROOT = Path(__file__).resolve().parents[1]
STATE_DIR = SERVICE_ROOT / 'state' / 'group_identity_index'
BINDINGS_PATH = get_wotb_bindings_path()
LOG_PATH = SERVICE_ROOT / 'logs/qqagent.log'
CACHE_TTL_SECONDS = 600
GLOBAL_BINDINGS_KEY = 'global'


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def normalize_game_id_for_uniqueness(game_id: str) -> str:
    text = str(game_id or '').strip().lower()
    text = re.sub(r'[_./\-\s]+', '', text)
    text = re.sub(r'[^a-z0-9]', '', text)
    return text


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
    parsed = parse_group_card(card)
    game_id = str(parsed.get('game_id') or '').strip() if isinstance(parsed, dict) and parsed.get('valid') else ''
    norm = normalize_game_id_for_uniqueness(game_id)
    if not norm:
        return None, ''
    b = bindings.get(uid) if isinstance(bindings.get(uid), dict) else None
    bound_game_id = str((b or {}).get('nickname') or '').strip()
    bound_server = str((b or {}).get('server') or '').strip() or None
    bound_norm = normalize_game_id_for_uniqueness(bound_game_id)
    bound_match = (bound_norm == norm) if bound_norm else None
    return {
        'user_id': uid,
        'card': card,
        'nickname': nick,
        'game_id_from_card': game_id,
        'bound_game_id': bound_game_id or None,
        'bound_server': bound_server,
        'bound_match_card': bound_match,
    }, norm


def build_group_card_identity_index(group_id: str, *, force_refresh: bool = False) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    now = time.time()
    cp = _cache_path(gid)
    if not force_refresh:
        cached = _load_json(cp, {})
        if isinstance(cached, dict):
            fetched_at = float(cached.get('fetched_at_ts', 0) or 0)
            if fetched_at and (now - fetched_at <= CACHE_TTL_SECONDS):
                _log('group_identity_index_cache_hit', {'group_id': gid, 'age_seconds': int(now - fetched_at)})
                return cached
    _log('group_identity_index_cache_miss', {'group_id': gid, 'force_refresh': bool(force_refresh)})
    _log('group_identity_index_build_started', {'group_id': gid})
    members, err = _list_group_members(gid, refresh=force_refresh)
    if err:
        out = {'group_id': gid, 'fetched_at_ts': now, 'error': err, 'index': {}}
        cp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
        _log('group_identity_index_build_finished', {'group_id': gid, 'member_count': 0, 'error': err})
        return out
    bindings = _load_bindings_bucket()
    idx: dict[str, Any] = {}
    for m in members:
        row, norm = _entry_from_member(m, bindings)
        if not row or not norm:
            continue
        bucket = idx.setdefault(norm, {'members': [], 'duplicate': False})
        bucket['members'].append(row)
    for norm, bucket in idx.items():
        dup = len(bucket.get('members', [])) > 1
        bucket['duplicate'] = dup
        if dup:
            _log('group_identity_duplicate_found', {'group_id': gid, 'normalized_id': norm, 'duplicate_count': len(bucket.get('members', []))})
    out = {'group_id': gid, 'fetched_at_ts': now, 'index': idx}
    cp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
    _log('group_identity_index_build_finished', {'group_id': gid, 'member_count': len(members), 'identity_keys': len(idx)})
    return out


def _find_user_record(index_payload: dict[str, Any], user_id: str) -> tuple[str, dict[str, Any] | None, list[dict[str, Any]]]:
    idx = index_payload.get('index') if isinstance(index_payload.get('index'), dict) else {}
    uid = str(user_id or '').strip()
    for norm, bucket in idx.items():
        members = bucket.get('members') if isinstance(bucket.get('members'), list) else []
        for m in members:
            if str((m or {}).get('user_id') or '') == uid:
                return str(norm), m, members
    return '', None, []



def _game_id_from_sender_card(sender_card: str) -> str:
    raw = str(sender_card or '').strip()
    if not raw:
        return ''
    candidates = [raw]
    for sep in ('｜', '|'):
        if sep in raw:
            candidates.append(raw.rsplit(sep, 1)[-1].strip())
    for cand in candidates:
        parsed = parse_group_card(cand)
        if isinstance(parsed, dict) and parsed.get('valid'):
            gid = str(parsed.get('game_id') or '').strip()
            if gid:
                return gid
        # Some QQ cards carry badges/title prefixes and emoji suffixes, e.g.
        # "LV100 总缝补师｜M团动员兵 LeonYellow 🔥".  Only use the relaxed
        # token fallback when the candidate still looks like a regiment card.
        if '团' in cand:
            tokens = re.findall(r'[A-Za-z][A-Za-z0-9_.-]{2,31}|[0-9]{5,12}', cand)
            if tokens:
                return str(tokens[-1]).strip()
    return ''


def _is_identity_related_text(text: str) -> bool:
    s = str(text or '').strip()
    keys = ('我的战绩', '我的WOTB', '我的坦闪', '我的闪击战', '我的账号', '查看我的账号', '查看我的战绩', '对比我', '比较我', '和我')
    return any(k in s for k in keys)


def identity_gate_check(group_id: str, user_id: str, text: str, *, force_refresh: bool = False, explicit_query: bool = False, sender_card: str = '') -> dict[str, Any]:
    if explicit_query:
        return {'allowed': True, 'action': 'allow', 'reason': 'explicit_query'}
    if not _is_identity_related_text(text):
        return {'allowed': True, 'action': 'allow', 'reason': 'non_identity_feature'}

    uid = str(user_id or '').strip()
    bound = (_load_bindings_bucket().get(uid) if uid else None)
    if isinstance(bound, dict):
        card_game_id = _game_id_from_sender_card(sender_card)
        if card_game_id:
            card_norm = normalize_game_id_for_uniqueness(card_game_id)
            bound_nickname = str(bound.get('nickname') or '').strip()
            bound_norm = normalize_game_id_for_uniqueness(bound_nickname)
            if card_norm and bound_norm:
                if card_norm == bound_norm:
                    _log('group_identity_gate_bound_card_match_fast_path', {'group_id': group_id, 'user_id': uid, 'card_game_id': card_game_id, 'bound_game_id': bound_nickname, 'action': 'allow', 'reason': 'bound_card_match'})
                    return {'allowed': True, 'action': 'allow', 'reason': 'bound_card_match', 'identity_source': 'bound_account'}
                msg = '你的群名片游戏ID和已绑定账号不一致喵，请先修改群名片或重新绑定账号。'
                _log('group_identity_binding_mismatch', {'group_id': group_id, 'user_id': uid, 'normalized_id': card_norm, 'duplicate_count': 0, 'bound_match': False, 'action': 'deny', 'reason': 'bound_card_mismatch_fast_path'})
                _log('group_identity_gate_denied', {'group_id': group_id, 'user_id': uid, 'normalized_id': card_norm, 'duplicate_count': 0, 'bound_match': False, 'action': 'deny', 'reason': 'bound_card_mismatch_fast_path'})
                return {'allowed': False, 'action': 'deny', 'reason': 'binding_card_mismatch', 'reply': msg}

    payload = build_group_card_identity_index(group_id, force_refresh=force_refresh)
    norm, me, dup_members = _find_user_record(payload, user_id)
    if not me:
        _log('group_identity_gate_allowed', {'group_id': group_id, 'user_id': user_id, 'normalized_id': '', 'duplicate_count': 0, 'bound_match': None, 'action': 'allow', 'reason': 'no_parsed_card_id'})
        return {'allowed': True, 'action': 'allow', 'reason': 'no_parsed_card_id'}

    bound = str(me.get('bound_game_id') or '').strip()
    bound_match = me.get('bound_match_card')
    duplicate_count = len(dup_members)
    duplicate = duplicate_count > 1

    if bound and bound_match is False:
        msg = '你的群名片游戏ID和已绑定账号不一致喵，请先修改群名片或重新绑定账号。'
        _log('group_identity_binding_mismatch', {'group_id': group_id, 'user_id': user_id, 'normalized_id': norm, 'duplicate_count': duplicate_count, 'bound_match': False, 'action': 'deny', 'reason': 'binding_card_mismatch'})
        _log('group_identity_gate_denied', {'group_id': group_id, 'user_id': user_id, 'normalized_id': norm, 'duplicate_count': duplicate_count, 'bound_match': False, 'action': 'deny', 'reason': 'binding_card_mismatch'})
        return {'allowed': False, 'action': 'deny', 'reason': 'binding_card_mismatch', 'reply': msg}

    if duplicate:
        matched_bound = [m for m in dup_members if str(m.get('bound_game_id') or '').strip() and bool(m.get('bound_match_card') is True)]
        if len(matched_bound) > 1:
            msg = '这个游戏ID在群里存在多个绑定冲突喵，请联系团长处理。'
            _log('group_identity_gate_denied', {'group_id': group_id, 'user_id': user_id, 'normalized_id': norm, 'duplicate_count': duplicate_count, 'bound_match': bound_match, 'action': 'deny', 'reason': 'multiple_binding_conflicts'})
            return {'allowed': False, 'action': 'deny', 'reason': 'multiple_binding_conflicts', 'reply': msg}
        if bound:
            _log('group_identity_binding_match', {'group_id': group_id, 'user_id': user_id, 'normalized_id': norm, 'duplicate_count': duplicate_count, 'bound_match': bool(bound_match), 'action': 'allow', 'reason': 'bound_account_priority'})
            _log('group_identity_gate_allowed', {'group_id': group_id, 'user_id': user_id, 'normalized_id': norm, 'duplicate_count': duplicate_count, 'bound_match': bool(bound_match), 'action': 'allow', 'reason': 'bound_account_priority'})
            return {'allowed': True, 'action': 'allow', 'reason': 'bound_account_priority', 'identity_source': 'bound_account'}
        if matched_bound:
            msg = '这个游戏ID在群里存在重复，且已有成员完成绑定喵。请先绑定你的 WOTB 账号后再使用身份相关功能。'
            _log('group_identity_gate_denied', {'group_id': group_id, 'user_id': user_id, 'normalized_id': norm, 'duplicate_count': duplicate_count, 'bound_match': None, 'action': 'deny', 'reason': 'duplicate_with_bound_owner'})
            return {'allowed': False, 'action': 'deny', 'reason': 'duplicate_with_bound_owner', 'reply': msg}
        warn = '这个游戏ID在群里存在重复，建议先绑定账号以避免识别错误喵。'
        _log('group_identity_gate_allowed', {'group_id': group_id, 'user_id': user_id, 'normalized_id': norm, 'duplicate_count': duplicate_count, 'bound_match': None, 'action': 'warn', 'reason': 'duplicate_unbound'})
        return {'allowed': True, 'action': 'warn', 'reason': 'duplicate_unbound', 'warn': warn}

    _log('group_identity_gate_allowed', {'group_id': group_id, 'user_id': user_id, 'normalized_id': norm, 'duplicate_count': duplicate_count, 'bound_match': bound_match, 'action': 'allow', 'reason': 'unique_or_no_conflict'})
    return {'allowed': True, 'action': 'allow', 'reason': 'unique_or_no_conflict', 'identity_source': 'bound_account' if bound else 'card_game_id'}
