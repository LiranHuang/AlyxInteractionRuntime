from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices


ACL_ADMIN_ADMITTED_COMMAND_TERMINAL_OPERATION = 'acl_admin.admitted_command_terminal.v1'
ACL_ADMIN_NON_AT_HANDLE_OPERATION = 'acl_admin.non_at_handle.v1'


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
    return match.group(1) if match else None


def _parse_acl_command(content: str) -> tuple[str | None, str | None]:
    text = str(content or '').strip()
    parts = text.split()
    if parts and parts[0] in {'干部列表', '干部天团'}:
        return 'list', (parts[1] if len(parts) > 1 else None)
    for prefix, action in (
        ('授权团长', 'grant_leader'), ('授权副团长', 'grant_deputy'),
        ('撤销团长', 'revoke_leader'), ('撤销副团长', 'revoke_deputy'),
    ):
        if text == prefix:
            return action, None
        # SnowLuma preserves an @ segment separately, while normalized text is
        # commonly rendered as ``授权团长@123456`` without an intervening
        # space.  The command owner must accept both representations; target
        # authorization still comes from the structured actor identity.
        if text.startswith(prefix + ' ') or text.startswith(prefix + '@'):
            return action, _extract_acl_target(text, prefix)
    return None, None


def _extract_target_from_segments(message_segments: list[dict], self_id: str) -> str | None:
    for segment in message_segments:
        if not isinstance(segment, dict) or segment.get('type') != 'at':
            continue
        user_id = str((segment.get('data') or {}).get('qq') or '').strip()
        if user_id and user_id != str(self_id or '').strip():
            return user_id
    return None


def _command_target(payload: dict[str, Any], parsed_target: str | None) -> str | None:
    if parsed_target:
        return str(parsed_target)
    return _extract_target_from_segments(
        payload.get('message_segments') if isinstance(payload.get('message_segments'), list) else [],
        self_id=str(payload.get('bot_self_id') or ''),
    )


def _allowed_action(payload: dict[str, Any], action: str) -> bool:
    allowed = payload.get('allowed_actions')
    if allowed is None:
        return True
    return isinstance(allowed, list) and action in {str(value) for value in allowed}


def _event(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {'event_type': event_type, 'payload': payload}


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


def _clan_from_binding(row: Mapping[str, Any] | None) -> str:
    if not isinstance(row, Mapping):
        return ''
    clan = row.get('clan') if isinstance(row.get('clan'), Mapping) else {}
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


def _display_name(row: Mapping[str, Any] | None, user_id: str) -> str:
    if isinstance(row, Mapping):
        for key in ('nickname', 'game_id', 'account_name', 'name'):
            value = str(row.get(key) or '').strip()
            if value:
                return value
    return f'未绑定｜QQ {user_id}'


class AclAdminPlugin:
    """Expose user-facing role commands without duplicating canonical ACL state."""

    name = 'acl_admin'
    priority = 62

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def _classify(self, payload: dict[str, Any]) -> dict[str, str]:
        action, _target = _parse_acl_command(str(payload.get('content') or ''))
        return {'outcome': 'recognized' if action else 'pass'}

    def _wotb_binding_for_user(self, user_id: str) -> dict[str, Any] | None:
        """Use the enabled WoTB plugin only to enrich ACL-list presentation."""
        try:
            service = self.services.plugin_service('wotb')
            lookup = getattr(service, 'binding_for_user', None)
            value = lookup(str(user_id)) if callable(lookup) else None
            return dict(value) if isinstance(value, Mapping) else None
        except Exception:
            return None

    def _acl_list(self, framework, filter_key: str | None) -> str:
        wanted_clan = _division_alias(filter_key)

        def _fmt(values: list[str]) -> tuple[str, int]:
            rows: list[str] = []
            seen_accounts: set[str] = set()
            for value in values:
                row = self._wotb_binding_for_user(value)
                clan = _clan_from_binding(row)
                if wanted_clan and clan != wanted_clan:
                    continue
                if isinstance(row, Mapping):
                    server = str(row.get('region') or row.get('server') or '').strip().lower()
                    account_id = str(row.get('account_id') or '').strip()
                    account_key = f'{server}:{account_id}' if server and account_id else ''
                    if account_key and account_key in seen_accounts:
                        continue
                    if account_key:
                        seen_accounts.add(account_key)
                rows.append(f'• {_display_name(row, value)}｜{clan}' if isinstance(row, Mapping) else f'• 未绑定｜QQ {value}')
            if not rows:
                return '无', 0
            return '\n'.join(rows), len(rows)

        masters = framework.acl_role_members('system_master')
        master = masters[0] if masters else ''
        leader_text, leader_count = _fmt(framework.acl_role_members('leader'))
        deputy_text, deputy_count = _fmt(framework.acl_role_members('deputy'))
        suffix = f'｜{wanted_clan}' if wanted_clan else ''
        if filter_key and not wanted_clan:
            suffix = f'｜筛选未识别:{str(filter_key).strip()}'

        sections: list[str] = []
        if not wanted_clan:
            master_text, master_count = _fmt([master] if master else [])
            sections.append(f'【System Master｜{master_count}】\n{master_text}')
        sections.extend([
            f'【团长｜{leader_count}】\n{leader_text}',
            f'【副团长｜{deputy_count}】\n{deputy_text}',
        ])
        return (f'Alyx 权限列表喵{suffix}：\n\n' + '\n\n'.join(sections))[:1400]

    def _handle(self, payload: dict[str, Any]) -> dict[str, Any]:
        action, parsed_target = _parse_acl_command(str(payload.get('content') or ''))
        if not action or not _allowed_action(payload, action):
            return {'outcome': 'pass'}

        framework = self.services.framework_bridge()
        target = _command_target(payload, parsed_target)
        if action == 'list':
            return {'outcome': 'handled', 'reply': self._acl_list(framework, target), 'audit_events': []}

        role = 'leader' if action in {'grant_leader', 'revoke_leader'} else 'deputy'
        auth_action = 'grant' if action.startswith('grant') else 'revoke'
        actor = str(payload.get('actor_user_id') or '')
        actor_is_master = framework.is_system_master(actor)
        events = [_event('role_auth_command_received', {
            'actor_user_id': actor,
            'target_user_id': str(target or ''),
            'role': role,
            'action': auth_action,
            'actor_is_system_master': actor_is_master,
        })]
        if not target:
            events.append(_event('role_auth_denied', {
                'actor_user_id': actor,
                'target_user_id': '',
                'role': role,
                'action': auth_action,
                'actor_is_system_master': actor_is_master,
                'reason': 'target_missing',
            }))
            return {'outcome': 'handled', 'reply': '请指定要授权的用户喵。', 'audit_events': events}
        if not actor_is_master:
            events.append(_event('role_auth_denied', {
                'actor_user_id': actor,
                'target_user_id': str(target),
                'role': role,
                'action': auth_action,
                'actor_is_system_master': False,
                'reason': 'system_master_required',
            }))
            return {'outcome': 'handled', 'reply': '授权/撤销角色只能由系统维护者执行喵。', 'audit_events': events}
        if auth_action == 'grant':
            if str(target) in framework.acl_role_members(role):
                label = '团长' if role == 'leader' else '副团长'
                return {'outcome': 'handled', 'reply': f'该用户已经是{label}喵。', 'audit_events': events}
            framework.grant_acl_role(str(target), role)
            events.append(_event('role_auth_target_updated', {
                'actor_user_id': actor,
                'target_user_id': str(target),
                'role': role,
                'action': 'grant',
                'actor_is_system_master': actor_is_master,
            }))
            label = '团长' if role == 'leader' else '副团长'
            return {'outcome': 'handled', 'reply': f'授权{label}成功喵。', 'audit_events': events}
        if framework.is_system_master(str(target)):
            return {'outcome': 'handled', 'reply': '不能撤销系统维护者喵。', 'audit_events': events}
        if str(target) not in framework.acl_role_members(role):
            label = '团长' if role == 'leader' else '副团长'
            return {'outcome': 'handled', 'reply': f'该用户不是{label}喵。', 'audit_events': events}
        framework.revoke_acl_role(str(target), role)
        events.append(_event('role_auth_target_removed', {
            'actor_user_id': actor,
            'target_user_id': str(target),
            'role': role,
            'action': 'revoke',
            'actor_is_system_master': actor_is_master,
        }))
        label = '团长' if role == 'leader' else '副团长'
        return {'outcome': 'handled', 'reply': f'已撤销该用户的{label}权限喵。', 'audit_events': events}

    def _non_at_handle(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Own every ACL command before observation/model routing."""
        if self._classify(payload) != {'outcome': 'recognized'}:
            return {'outcome': 'pass'}
        try:
            decision = self._handle(payload)
        except Exception:
            decision = None
        if (
            isinstance(decision, dict)
            and set(decision) == {'outcome', 'reply', 'audit_events'}
            and decision.get('outcome') == 'handled'
            and isinstance(decision.get('reply'), str)
            and isinstance(decision.get('audit_events'), list)
        ):
            return {'outcome': 'handled', 'result': {
                'handled': True,
                'reply': str(decision['reply']),
                'action': f'acl_{_parse_acl_command(str(payload.get("content") or ""))[0]}',
                'audit_events': list(decision['audit_events']),
            }}
        return {'outcome': 'handled', 'result': {
            'handled': True,
            'reply': '权限管理功能暂不可用，请稍后再试喵。',
            'action': 'acl_command_unavailable',
        }}

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_alyx_internal_operation') or '')
        payload = context.extras.get('_alyx_internal_payload')
        request = dict(payload) if isinstance(payload, dict) else {}
        if operation == ACL_ADMIN_ADMITTED_COMMAND_TERMINAL_OPERATION:
            if self._classify(request) == {'outcome': 'pass'}:
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'pass'}})
            return PluginResult.reply_('', plugin=self.name, payload={'decision': self._handle(request)})
        if operation == ACL_ADMIN_NON_AT_HANDLE_OPERATION:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': self._non_at_handle(request)})
        return PluginResult.pass_(plugin=self.name)


def create_plugin(config=None, services=None):
    return AclAdminPlugin(config=config, services=services)
