from __future__ import annotations

import re
from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices


ACL_ADMIN_CLASSIFY_OPERATION = 'acl_admin.classify_command.v1'
ACL_ADMIN_HANDLE_OPERATION = 'acl_admin.handle_command.v1'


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
        if text.startswith(prefix + ' '):
            return action, _extract_acl_target(text, prefix + ' ')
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

    def _handle(self, payload: dict[str, Any]) -> dict[str, Any]:
        action, parsed_target = _parse_acl_command(str(payload.get('content') or ''))
        if not action or not _allowed_action(payload, action):
            return {'outcome': 'pass'}

        framework = self.services.framework_bridge()
        target = _command_target(payload, parsed_target)
        if action == 'list':
            return {'outcome': 'handled', 'reply': framework.acl_role_summary(target), 'audit_events': []}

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

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_qqa_internal_operation') or '')
        payload = context.extras.get('_qqa_internal_payload')
        request = dict(payload) if isinstance(payload, dict) else {}
        if operation == ACL_ADMIN_CLASSIFY_OPERATION:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': self._classify(request)})
        if operation == ACL_ADMIN_HANDLE_OPERATION:
            try:
                decision = self._handle(request)
            except Exception as exc:
                decision = {'outcome': 'failed', 'error': exc.__class__.__name__}
            return PluginResult.reply_('', plugin=self.name, payload={'decision': decision})
        return PluginResult.pass_(plugin=self.name)


def create_plugin(config=None, services=None):
    return AclAdminPlugin(config=config, services=services)
