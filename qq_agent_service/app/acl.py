from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any
import yaml

SERVICE_ROOT = Path(__file__).resolve().parents[1]
ACL_PATH = SERVICE_ROOT / 'state/acl.json'
CONFIG_PATH = SERVICE_ROOT / 'config' / 'config.yaml'
DEFAULT_MASTER = '534612161'
ROLE_SYSTEM_MASTER = 'system_master'
ROLE_LEADER = 'leader'
ROLE_DEPUTY = 'deputy'
ROLE_USER = 'user'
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
    master = str(raw.get('master', DEFAULT_MASTER) or DEFAULT_MASTER).strip() or DEFAULT_MASTER
    masters = _unique_ids(list(raw.get('masters', []) or []))
    if master not in masters:
        masters.insert(0, master)
    roles = raw.get('roles', {}) if isinstance(raw.get('roles'), dict) else {}
    legacy_admins = _unique_ids(list(raw.get('admins', []) or []))
    leaders = _unique_ids(list(roles.get('leaders', []) or []) + legacy_admins)
    deputies = _unique_ids(list(roles.get('deputies', []) or []))
    users = _unique_ids(list(raw.get('users', []) or []))

    leaders = [uid for uid in leaders if uid not in masters]
    deputies = [uid for uid in deputies if uid not in masters and uid not in leaders]
    users = [uid for uid in users if uid not in masters and uid not in leaders and uid not in deputies]

    return {
        'master': master,
        'masters': masters,
        'roles': {
            'leaders': leaders,
            'deputies': deputies,
        },
        'admins': list(leaders),
        'users': users,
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


def _role_sets(acl: dict | None = None) -> tuple[set[str], set[str], set[str], set[str]]:
    current = normalize_acl(acl or load_acl())
    masters = {str(x) for x in current.get('masters', []) or []}
    roles = current.get('roles', {}) if isinstance(current.get('roles'), dict) else {}
    leaders = {str(x) for x in roles.get('leaders', []) or []}
    deputies = {str(x) for x in roles.get('deputies', []) or []}
    users = {str(x) for x in current.get('users', []) or []}
    return masters, leaders, deputies, users


def is_system_master(user_id: str | None) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    masters, _, _, _ = _role_sets()
    return uid in masters


def is_master(user_id: str | None) -> bool:
    return is_system_master(user_id)


def is_leader_or_above(user_id: str | None) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    masters, leaders, _, _ = _role_sets()
    return uid in masters or uid in leaders


def is_deputy_or_above(user_id: str | None) -> bool:
    uid = str(user_id or '').strip()
    if not uid:
        return False
    masters, leaders, deputies, _ = _role_sets()
    return uid in masters or uid in leaders or uid in deputies


def has_role(user_id: str | None, role: str | None) -> bool:
    key = str(role or '').strip().lower()
    if key in {ROLE_SYSTEM_MASTER, 'master'}:
        return is_system_master(user_id)
    if key == ROLE_LEADER:
        return is_leader_or_above(user_id)
    if key == ROLE_DEPUTY:
        return is_deputy_or_above(user_id)
    if key in {ROLE_USER, ROLE_NORMAL_MEMBER, 'member'}:
        uid = str(user_id or '').strip()
        if not uid:
            return False
        masters, leaders, deputies, users = _role_sets()
        return uid in masters or uid in leaders or uid in deputies or uid in users
    return False


def user_role(user_id: str | None) -> str:
    uid = str(user_id or '').strip()
    if not uid:
        return ROLE_NORMAL_MEMBER
    if is_system_master(uid):
        return ROLE_SYSTEM_MASTER
    masters, leaders, deputies, users = _role_sets()
    if uid in leaders:
        return ROLE_LEADER
    if uid in deputies:
        return ROLE_DEPUTY
    if uid in users:
        return ROLE_USER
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
    return has_role(user_id, ROLE_USER)


def grant(user_id: str, role: str = ROLE_USER) -> None:
    acl = load_acl()
    uid = str(user_id or '').strip()
    if not uid:
        return
    acl = normalize_acl(acl)
    masters, leaders, deputies, users = _role_sets(acl)
    if uid in masters:
        save_acl(acl)
        return
    leaders.discard(uid)
    deputies.discard(uid)
    users.discard(uid)
    role_key = str(role or ROLE_USER).strip().lower()
    if role_key in {'admin', ROLE_LEADER}:
        leaders.add(uid)
    elif role_key == ROLE_DEPUTY:
        deputies.add(uid)
    else:
        users.add(uid)
    acl['roles']['leaders'] = sorted(leaders)
    acl['roles']['deputies'] = sorted(deputies)
    acl['admins'] = sorted(leaders)
    acl['users'] = sorted(users)
    save_acl(acl)


def revoke(user_id: str) -> None:
    acl = load_acl()
    uid = str(user_id or '').strip()
    acl = normalize_acl(acl)
    acl['roles']['leaders'] = [str(x) for x in acl.get('roles', {}).get('leaders', []) if str(x) != uid]
    acl['roles']['deputies'] = [str(x) for x in acl.get('roles', {}).get('deputies', []) if str(x) != uid]
    acl['admins'] = [str(x) for x in acl.get('admins', []) if str(x) != uid]
    acl['users'] = [str(x) for x in acl.get('users', []) if str(x) != uid]
    save_acl(acl)


def _extract_acl_target(text: str, prefix: str) -> str | None:
    remainder = str(text or '').strip()[len(prefix):].strip()
    if not remainder:
        return None
    direct = remainder.split()[0].strip()
    if direct.isdigit():
        return direct
    at_match = re.match(r'^@?(\d{5,})$', direct)
    if at_match:
        return at_match.group(1)
    match = re.search(r'[\(（](\d{5,})[\)）]', remainder)
    if match:
        return match.group(1)
    return None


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


def parse_acl_command(content: str) -> tuple[str | None, str | None, str | None]:
    text = (content or '').strip()
    parts = text.split()
    if parts and parts[0] in {'干部列表', '干部天团'}:
        return 'list', (parts[1] if len(parts) > 1 else None), None
    if text == '授权团长':
        return 'grant_leader', None, None
    if text.startswith('授权团长 '):
        return 'grant_leader', _extract_acl_target(text, '授权团长 '), None
    if text == '授权副团长':
        return 'grant_deputy', None, None
    if text.startswith('授权副团长 '):
        return 'grant_deputy', _extract_acl_target(text, '授权副团长 '), None
    if text == '撤销团长':
        return 'revoke_leader', None, None
    if text.startswith('撤销团长 '):
        return 'revoke_leader', _extract_acl_target(text, '撤销团长 '), None
    if text == '撤销副团长':
        return 'revoke_deputy', None, None
    if text.startswith('撤销副团长 '):
        return 'revoke_deputy', _extract_acl_target(text, '撤销副团长 '), None
    if text == '授权admin':
        return 'grant_leader', None, None
    if text.startswith('授权admin '):
        return 'grant_leader', _extract_acl_target(text, '授权admin '), None
    if text == '授权':
        return 'grant', None, None
    if text.startswith('授权 '):
        return 'grant', _extract_acl_target(text, '授权 '), None
    if text == '撤销':
        return 'revoke', None, None
    if text.startswith('撤销 '):
        return 'revoke', _extract_acl_target(text, '撤销 '), None
    return None, None, None


def validate_command_permission(user_id: str | None, action: str, code: str | None) -> bool:
    ok, _ = validate_command_permission_detail(user_id, action, code)
    return ok


def _load_roles_cfg() -> dict[str, Any]:
    try:
        data = yaml.safe_load(CONFIG_PATH.read_text(encoding='utf-8')) or {}
        roles = data.get('roles') if isinstance(data, dict) else {}
        return roles if isinstance(roles, dict) else {}
    except Exception:
        return {}


def _invite_codes() -> tuple[str, str]:
    roles = _load_roles_cfg()
    leader = str(os.getenv('QQAGENT_LEADER_INVITE_CODE') or roles.get('leader_invite_code') or '').strip()
    deputy = str(os.getenv('QQAGENT_DEPUTY_INVITE_CODE') or roles.get('deputy_invite_code') or '').strip()
    return leader, deputy


def validate_command_permission_detail(user_id: str | None, action: str, code: str | None) -> tuple[bool, str]:
    if is_system_master(user_id):
        return True, 'system_master'

    leader_code, deputy_code = _invite_codes()
    action_key = str(action or '').strip().lower()
    provided = str(code or '').strip()

    leader_ops = {'grant_leader', 'revoke_leader'}
    deputy_ops = {'grant_deputy', 'revoke_deputy'}
    if action_key not in leader_ops and action_key not in deputy_ops:
        return False, 'permission_denied'
    if not provided:
        return False, 'code_missing'

    if action_key in leader_ops:
        if not leader_code:
            return False, 'code_not_configured'
        return (provided == leader_code, 'ok' if provided == leader_code else 'code_invalid')

    # deputy ops: deputy_code OR leader_code
    candidates = [x for x in (deputy_code, leader_code) if x]
    if not candidates:
        return False, 'code_not_configured'
    return (provided in candidates, 'ok' if provided in candidates else 'code_invalid')


def extract_acl_code(content: str, action: str, target: str | None) -> str | None:
    text = str(content or '').strip()
    if not text:
        return None
    prefixes = {
        'grant_leader': '授权团长',
        'grant_deputy': '授权副团长',
        'revoke_leader': '撤销团长',
        'revoke_deputy': '撤销副团长',
        'grant': '授权',
        'revoke': '撤销',
    }
    prefix = prefixes.get(str(action or '').strip().lower())
    if not prefix or not text.startswith(prefix):
        return None
    remainder = text[len(prefix):].strip()
    if not remainder:
        return None
    parts = remainder.split()
    if not parts:
        return None
    # Remove first token if it looks like target id / @id
    first = parts[0].strip()
    if target and (target == first or first == f'@{target}'):
        parts = parts[1:]
    elif re.fullmatch(r'@?\d{5,}', first):
        parts = parts[1:]
    if not parts:
        return None
    return parts[-1].strip() or None


def role_members(role: str) -> list[str]:
    acl = load_acl()
    roles = acl.get('roles', {}) if isinstance(acl.get('roles'), dict) else {}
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
    acl['admins'] = [str(x) for x in roles.get('leaders', [])]
    save_acl(acl)


def _load_global_wotb_bindings() -> dict[str, Any]:
    try:
        from qq_agent_service.app.config_service import get_wotb_bindings_path
        data = json.loads(get_wotb_bindings_path().read_text(encoding='utf-8'))
        global_bucket = data.get('global') if isinstance(data, dict) else {}
        return global_bucket if isinstance(global_bucket, dict) else {}
    except Exception:
        return {}


def _binding_for_user(bindings: dict[str, Any], user_id: str) -> dict[str, Any] | None:
    row = bindings.get(str(user_id))
    return row if isinstance(row, dict) else None


def _division_alias(value: str | None) -> str | None:
    key = str(value or '').strip().upper()
    if not key:
        return None
    aliases = {
        '总部': 'HHC',
        'HHC': 'HHC',
        'A团': 'HHC-A', 'A': 'HHC-A', 'HHC-A': 'HHC-A',
        'B团': 'HHC-B', 'B': 'HHC-B', 'HHC-B': 'HHC-B',
        'C团': 'HHC-C', 'C': 'HHC-C', 'HHC-C': 'HHC-C',
        'K团': 'HHC-K', 'K': 'HHC-K', 'HHC-K': 'HHC-K',
        'L团': 'HHC-L', 'L': 'HHC-L', 'HHC-L': 'HHC-L',
        'M团': 'HHC-M', 'M': 'HHC-M', 'HHC-M': 'HHC-M',
        'R团': 'HHC-R', 'R': 'HHC-R', 'HHC-R': 'HHC-R',
        'S团': 'HHC-S', 'S': 'HHC-S', 'HHC-S': 'HHC-S',
        'U团': 'HHC-U', 'U': 'HHC-U', 'HHC-U': 'HHC-U',
        'V团': 'HHC-V', 'V': 'HHC-V', 'HHC-V': 'HHC-V',
        'HCSR': 'HCSR',
    }
    return aliases.get(key)


def _clan_from_binding(row: dict[str, Any] | None) -> str:
    if not isinstance(row, dict):
        return ''
    clan = row.get('clan') if isinstance(row.get('clan'), dict) else {}
    for value in (clan.get('clan_tag'), row.get('clan_tag'), row.get('division'), row.get('qq_display_name')):
        text = str(value or '').strip()
        if not text:
            continue
        if text.upper().startswith(('HHC', 'HCSR')):
            return text.upper().split()[0]
        mapped = _division_alias(text.split()[0])
        if mapped:
            return mapped
    return '暂无分团'


def _display_name(row: dict[str, Any] | None, user_id: str) -> str:
    if isinstance(row, dict):
        for key in ('nickname', 'game_id', 'account_name', 'name'):
            value = str(row.get(key) or '').strip()
            if value:
                return value
    return f'未绑定｜QQ {user_id}'


def acl_summary(filter_key: str | None = None) -> str:
    acl = load_acl()
    master = str(acl.get('master', '') or '未设置')
    roles = acl.get('roles', {}) if isinstance(acl.get('roles'), dict) else {}
    leaders = [str(x) for x in roles.get('leaders', []) or []]
    deputies = [str(x) for x in roles.get('deputies', []) or []]
    users = [str(x) for x in acl.get('users', []) or []]
    bindings = _load_global_wotb_bindings()
    wanted_clan = _division_alias(filter_key)

    def _fmt(values: list[str]) -> tuple[str, int]:
        rows: list[str] = []
        seen_accounts: set[str] = set()
        for value in values:
            row = _binding_for_user(bindings, value)
            clan = _clan_from_binding(row)
            if wanted_clan and clan != wanted_clan:
                continue
            if isinstance(row, dict):
                server = str(row.get('region') or row.get('server') or '').strip().lower()
                account_id = str(row.get('account_id') or '').strip()
                account_key = f'{server}:{account_id}' if server and account_id else ''
                if account_key and account_key in seen_accounts:
                    continue
                if account_key:
                    seen_accounts.add(account_key)
            rows.append(f'• {_display_name(row, value)}｜{clan}' if isinstance(row, dict) else f'• 未绑定｜QQ {value}')
        if not rows:
            return '无', 0
        return '\n'.join(rows), len(rows)

    master_text, master_count = _fmt([master] if master else [])
    leader_text, leader_count = _fmt(leaders)
    deputy_text, deputy_count = _fmt(deputies)
    user_text, user_count = _fmt(users)
    suffix = f'｜{wanted_clan}' if wanted_clan else ''
    if filter_key and not wanted_clan:
        suffix = f'｜筛选未识别:{str(filter_key).strip()}'

    return (
        f'QQA 权限列表喵{suffix}：\n\n'
        f'【System Master｜{master_count}】\n{master_text}\n\n'
        f'【团长｜{leader_count}】\n{leader_text}\n\n'
        f'【副团长｜{deputy_count}】\n{deputy_text}\n\n'
        f'【群员｜{user_count}】\n{user_text}'
    )[:1400]
