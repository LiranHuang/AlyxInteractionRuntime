#!/usr/bin/env python3
from __future__ import annotations

from plugins.acl_admin import plugin as acl_admin
from qq_agent_service.app import acl
from qqa_plugin_sdk import PluginContext


class Patch:
    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)

    def __exit__(self, *_):
        setattr(self.obj, self.name, self.old)


def _handle(plugin: acl_admin.AclAdminPlugin, payload: dict) -> dict:
    result = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': acl_admin.ACL_ADMIN_HANDLE_OPERATION,
        '_qqa_internal_payload': payload,
    })).to_legacy()
    assert isinstance(result, dict) and isinstance(result.get('decision'), dict)
    return result['decision']


def test_legacy_self_service_acl_commands_are_not_parsed() -> None:
    assert acl.parse_acl_command('授权 123456 old-code') == (None, None)
    assert acl.parse_acl_command('撤销 123456 old-code') == (None, None)
    assert acl.parse_acl_command('授权' + 'admin 123456 old-code') == (None, None)
    assert acl.parse_acl_command('干部列表') == ('list', None)


def test_non_master_cannot_use_invite_code_to_grant_role() -> None:
    plugin = acl_admin.AclAdminPlugin()
    grants: list[tuple[str, str]] = []
    with Patch(acl_admin, 'is_system_master', lambda _user_id: False), Patch(acl_admin, 'grant', lambda target, role='deputy': grants.append((str(target), str(role)))):
        decision = _handle(plugin, {'content': '授权副团长 222222 old-secret', 'actor_user_id': '111111'})
    assert decision['reply'] == '授权/撤销角色只能由系统维护者执行喵。'
    assert grants == []
    assert any(event.get('event_type') == 'role_auth_denied' and event.get('payload', {}).get('reason') == 'system_master_required' for event in decision['audit_events'])
    assert not any('secret' in str(event.get('payload', {})).lower() for event in decision['audit_events'])


def test_missing_duplicate_and_system_master_target_are_denied_without_writes() -> None:
    plugin = acl_admin.AclAdminPlugin()
    writes: list[tuple[str, str]] = []
    with Patch(acl_admin, 'is_system_master', lambda user_id: str(user_id) in {'owner', '534612161'}), Patch(acl_admin, 'role_members', lambda role: ['123456'] if role == 'leader' else []), Patch(acl_admin, 'grant', lambda target, role='deputy': writes.append((str(target), str(role)))), Patch(acl_admin, 'revoke_role', lambda target, role: writes.append((str(target), str(role)))):
        missing = _handle(plugin, {'content': '授权团长', 'actor_user_id': 'owner'})
        duplicate = _handle(plugin, {'content': '授权团长 123456', 'actor_user_id': 'owner'})
        protected = _handle(plugin, {'content': '撤销团长 534612161', 'actor_user_id': 'owner'})
    assert missing['reply'] == '请指定要授权的用户喵。'
    assert duplicate['reply'] == '该用户已经是团长喵。'
    assert protected['reply'] == '不能撤销系统维护者喵。'
    assert writes == []


if __name__ == '__main__':
    test_legacy_self_service_acl_commands_are_not_parsed()
    test_non_master_cannot_use_invite_code_to_grant_role()
    test_missing_duplicate_and_system_master_target_are_denied_without_writes()
    print('OK: ACL role commands are system-master only')
