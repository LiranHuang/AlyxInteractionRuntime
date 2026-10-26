from __future__ import annotations

from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from qq_agent_service.app.acl import (
    acl_summary,
    extract_acl_target_from_segments,
    grant,
    is_system_master,
    parse_acl_command,
    revoke_role,
    role_members,
)


ACL_ADMIN_CLASSIFY_OPERATION = 'acl_admin.classify_command.v1'
ACL_ADMIN_HANDLE_OPERATION = 'acl_admin.handle_command.v1'


def _command_target(payload: dict[str, Any], parsed_target: str | None) -> str | None:
    if parsed_target:
        return str(parsed_target)
    return extract_acl_target_from_segments(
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
        action, _target = parse_acl_command(str(payload.get('content') or ''))
        return {'outcome': 'recognized' if action else 'pass'}

    def _handle(self, payload: dict[str, Any]) -> dict[str, Any]:
        action, parsed_target = parse_acl_command(str(payload.get('content') or ''))
        if not action or not _allowed_action(payload, action):
            return {'outcome': 'pass'}

        target = _command_target(payload, parsed_target)
        if action == 'list':
            return {'outcome': 'handled', 'reply': acl_summary(target), 'audit_events': []}

        role = 'leader' if action in {'grant_leader', 'revoke_leader'} else 'deputy'
        auth_action = 'grant' if action.startswith('grant') else 'revoke'
        actor = str(payload.get('actor_user_id') or '')
        actor_is_master = bool(is_system_master(actor))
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
            if str(target) in role_members(role):
                label = '团长' if role == 'leader' else '副团长'
                return {'outcome': 'handled', 'reply': f'该用户已经是{label}喵。', 'audit_events': events}
            grant(str(target), role=role)
            events.append(_event('role_auth_target_updated', {
                'actor_user_id': actor,
                'target_user_id': str(target),
                'role': role,
                'action': 'grant',
                'actor_is_system_master': actor_is_master,
            }))
            label = '团长' if role == 'leader' else '副团长'
            return {'outcome': 'handled', 'reply': f'授权{label}成功喵。', 'audit_events': events}
        if is_system_master(str(target)):
            return {'outcome': 'handled', 'reply': '不能撤销系统维护者喵。', 'audit_events': events}
        if str(target) not in role_members(role):
            label = '团长' if role == 'leader' else '副团长'
            return {'outcome': 'handled', 'reply': f'该用户不是{label}喵。', 'audit_events': events}
        revoke_role(str(target), role)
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
            return PluginResult.reply_('', plugin=self.name, payload={'decision': self._handle(request)})
        return PluginResult.pass_(plugin=self.name)


def create_plugin(config=None, services=None):
    return AclAdminPlugin(config=config, services=services)
