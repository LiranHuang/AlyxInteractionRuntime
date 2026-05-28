#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.app import acl, router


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


def test_legacy_self_service_acl_commands_are_not_parsed() -> None:
    assert acl.parse_acl_command('授权 123456 old-code') == (None, None)
    assert acl.parse_acl_command('撤销 123456 old-code') == (None, None)
    assert acl.parse_acl_command('授权' + 'admin 123456 old-code') == (None, None)
    assert acl.parse_acl_command('干部列表') == ('list', None)


def test_non_master_cannot_use_invite_code_to_grant_role() -> None:
    grants: list[tuple[str, str]] = []
    with Patch(router, 'is_system_master', lambda _user_id: False), Patch(router, 'grant', lambda target, role='deputy': grants.append((str(target), str(role)))):
        reply, events = router.handle_message('group', '111111', 'g1', '授权副团长 222222 old-secret', message_id='acl-non-master')
    assert reply == '授权/撤销角色只能由系统维护者执行喵。'
    assert grants == []
    assert any(e.get('event_type') == 'role_auth_denied' and e.get('payload', {}).get('reason') == 'system_master_required' for e in events)
    assert not any('code' in str(e.get('payload', {})).lower() for e in events if str(e.get('event_type', '')).startswith('role_auth'))


def test_acl_list_remains_available_without_role_mutation_permission() -> None:
    with Patch(router, 'is_system_master', lambda _user_id: False), Patch(router, 'acl_summary', lambda target=None: f'列表:{target or "all"}'):
        reply, events = router.handle_message('group', '111111', 'g1', '干部列表', message_id='acl-list')
    assert reply == '列表:all'
    assert not any(e.get('event_type') == 'role_auth_denied' for e in events)


def test_system_master_grants_role_without_invite_code() -> None:
    grants: list[tuple[str, str]] = []
    with Patch(router, 'is_system_master', lambda _user_id: True), Patch(router, 'role_members', lambda _role: []), Patch(router, 'grant', lambda target, role='deputy': grants.append((str(target), str(role)))):
        reply, events = router.handle_message('group', '534612161', 'g1', '授权副团长 222222', message_id='acl-master-grant')
    assert reply == '授权副团长成功喵。'
    assert grants == [('222222', 'deputy')]
    assert any(e.get('event_type') == 'role_auth_target_updated' for e in events)
    assert not any('code' in str(e.get('payload', {})).lower() for e in events if str(e.get('event_type', '')).startswith('role_auth'))


if __name__ == '__main__':
    test_legacy_self_service_acl_commands_are_not_parsed()
    test_non_master_cannot_use_invite_code_to_grant_role()
    test_acl_list_remains_available_without_role_mutation_permission()
    test_system_master_grants_role_without_invite_code()
    print('OK: ACL role commands are system-master only')
