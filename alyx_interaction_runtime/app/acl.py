from __future__ import annotations

import json
from pathlib import Path

from alyx_interaction_runtime.app.runtime_paths import state_root
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]
ACL_PATH = state_root() / 'acl.json'
ROLE_SYSTEM_MASTER = 'system_master'
ROLE_LEADER = 'leader'
ROLE_DEPUTY = 'deputy'
ROLE_NORMAL_MEMBER = 'normal_member'


def _unique_ids(values: list[Any] | None) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values or []:
        uid = str(value or '').strip()
        if not uid or uid in seen:
            continue
        seen.add(uid)
        result.append(uid)
    return result


def normalize_acl(data: dict | None) -> dict:
    raw = data if isinstance(data, dict) else {}
    masters = _unique_ids(list(raw.get('masters', []) or []))
    master = str(raw.get('master') or '').strip() or (masters[0] if masters else '')
    if master:
        masters = [master, *(uid for uid in masters if uid != master)]
    roles = raw.get('roles', {}) if isinstance(raw.get('roles'), dict) else {}
    leaders = _unique_ids(list(roles.get('leaders', []) or []))
    deputies = _unique_ids(list(roles.get('deputies', []) or []))

    leaders = [uid for uid in leaders if uid not in masters]
    deputies = [uid for uid in deputies if uid not in masters and uid not in leaders]

    return {
        'master': master,
        'masters': masters,
        'roles': {
            'leaders': leaders,
            'deputies': deputies,
        },
    }


def load_acl() -> dict:
    if not ACL_PATH.exists():
        return normalize_acl(None)
    try:
        return normalize_acl(json.loads(ACL_PATH.read_text(encoding='utf-8')))
    except Exception:
        return normalize_acl(None)


def save_acl(data: dict) -> None:
    ACL_PATH.write_text(json.dumps(normalize_acl(data), ensure_ascii=False, indent=2), encoding='utf-8')


def _role_sets(acl: dict | None = None) -> tuple[set[str], set[str], set[str]]:
    current = normalize_acl(acl or load_acl())
    masters = {str(x) for x in current.get('masters', []) or []}
    roles = current.get('roles', {}) if isinstance(current.get('roles'), dict) else {}
    leaders = {str(x) for x in roles.get('leaders', []) or []}
    deputies = {str(x) for x in roles.get('deputies', []) or []}
    return masters, leaders, deputies


def system_masters() -> set[str]:
    """The configured owner ids; empty means ACL could not be read."""
    masters, _, _ = _role_sets()
    return masters


def is_system_master(user_id: str | None) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    masters, _, _ = _role_sets()
    return uid in masters


def is_master(user_id: str | None) -> bool:
    return is_system_master(user_id)


def is_leader_or_above(user_id: str | None) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    masters, leaders, _ = _role_sets()
    return uid in masters or uid in leaders


def is_deputy_or_above(user_id: str | None) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    masters, leaders, deputies = _role_sets()
    return uid in masters or uid in leaders or uid in deputies


def has_role(user_id: str | None, role: str | None) -> bool:
    key = str(role or '').strip().lower()
    if key in {ROLE_SYSTEM_MASTER, 'master'}:
        return is_system_master(user_id)
    if key == ROLE_LEADER:
        return is_leader_or_above(user_id)
    if key == ROLE_DEPUTY:
        return is_deputy_or_above(user_id)
    if key in {ROLE_NORMAL_MEMBER, 'member'}:
        uid = str(user_id or '').strip()
        if not uid:
            return False
        masters, leaders, deputies = _role_sets()
        return uid in masters or uid in leaders or uid in deputies
    return False


def user_role(user_id: str | None) -> str:
    uid = str(user_id or '').strip()
    if not uid:
        return ROLE_NORMAL_MEMBER
    if is_system_master(uid):
        return ROLE_SYSTEM_MASTER
    masters, leaders, deputies = _role_sets()
    if uid in leaders:
        return ROLE_LEADER
    if uid in deputies:
        return ROLE_DEPUTY
    return ROLE_NORMAL_MEMBER


def visible_role_name(user_id: str | None) -> str:
    role = user_role(user_id)
    if role == ROLE_LEADER:
        return '团长'
    if role == ROLE_DEPUTY:
        return '副团长'
    if role == ROLE_SYSTEM_MASTER:
        return '团长'
    return '普通团员'


def has_access(user_id: str | None) -> bool:
    return is_deputy_or_above(user_id)


def grant(user_id: str, role: str = ROLE_DEPUTY) -> None:
    acl = load_acl()
    uid = str(user_id or '').strip()
    if not uid:
        return
    acl = normalize_acl(acl)
    masters, leaders, deputies = _role_sets(acl)
    if uid in masters:
        save_acl(acl)
        return
    leaders.discard(uid)
    deputies.discard(uid)
    role_key = str(role or ROLE_DEPUTY).strip().lower()
    if role_key in {'admin', ROLE_LEADER}:
        leaders.add(uid)
    elif role_key == ROLE_DEPUTY:
        deputies.add(uid)
    elif role_key in {ROLE_NORMAL_MEMBER, 'member', 'user'}:
        return
    acl['roles']['leaders'] = sorted(leaders)
    acl['roles']['deputies'] = sorted(deputies)
    save_acl(acl)

def revoke(user_id: str) -> None:
    acl = load_acl()
    uid = str(user_id or '').strip()
    acl = normalize_acl(acl)
    acl['roles']['leaders'] = [str(x) for x in acl.get('roles', {}).get('leaders', []) if str(x) != uid]
    acl['roles']['deputies'] = [str(x) for x in acl.get('roles', {}).get('deputies', []) if str(x) != uid]
    save_acl(acl)


def extract_acl_target_from_segments(message_segments: list[dict] | None, self_id: str | None = None) -> str | None:
    self_text = str(self_id or '').strip()
    for seg in message_segments or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        qq = str((seg.get('data') or {}).get('qq', '') or '').strip()
        if not qq:
            continue
        if self_text and qq == self_text:
            continue
        return qq
    return None


def role_members(role: str) -> list[str]:
    acl = load_acl()
    roles = acl.get('roles', {}) if isinstance(acl.get('roles'), dict) else {}
    if role in {ROLE_SYSTEM_MASTER, 'master'}:
        return [str(x) for x in acl.get('masters', []) or []]
    if role == 'leader':
        return [str(x) for x in roles.get('leaders', []) or []]
    if role == 'deputy':
        return [str(x) for x in roles.get('deputies', []) or []]
    return []


def revoke_role(user_id: str, role: str) -> None:
    uid = str(user_id or '').strip()
    if not uid:
        return
    acl = load_acl()
    roles = acl.get('roles', {}) if isinstance(acl.get('roles'), dict) else {}
    if role == 'leader':
        roles['leaders'] = [str(x) for x in roles.get('leaders', []) if str(x) != uid]
    elif role == 'deputy':
        roles['deputies'] = [str(x) for x in roles.get('deputies', []) if str(x) != uid]
    acl['roles'] = roles
    save_acl(acl)
