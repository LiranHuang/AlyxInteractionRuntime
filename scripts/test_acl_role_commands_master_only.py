#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from plugins.acl_admin import plugin as acl_admin
from alyx_interaction_runtime.app import acl
from alyx_plugin_sdk import FrameworkBridge, PluginContext, PluginServices


def _plugin(*, is_master=lambda _user_id: False, members=lambda _role: [], grant=lambda _user_id, _role: None, revoke=lambda _user_id, _role: None, service_lookup=None) -> acl_admin.AclAdminPlugin:
    bridge = FrameworkBridge(
        feature_config=lambda _feature: {}, project_root=Path('.'), service_root=Path('.'),
        session_key=lambda value: value, audit_event=lambda _event, _payload: None,
        preview_text=lambda value, _limit: value, safe_group_id=lambda value: value,
        worker_post_json=lambda *_args: {}, send_group_text=lambda *_args, **_kwargs: {}, mark_group_essence=lambda _message_id: {},
        system_master_lookup=is_master, acl_role_members_lookup=members,
        acl_role_granter=grant, acl_role_revoker=revoke,
    )
    return acl_admin.AclAdminPlugin(services=PluginServices(framework=bridge, service_lookup=service_lookup))


def _handle(plugin: acl_admin.AclAdminPlugin, payload: dict) -> dict:
    result = plugin.on_message(PluginContext(content='', extras={
        '_alyx_internal_operation': acl_admin.ACL_ADMIN_ADMITTED_COMMAND_TERMINAL_OPERATION,
        '_alyx_internal_payload': payload,
    })).to_legacy()
    assert isinstance(result, dict) and isinstance(result.get('decision'), dict)
    return result['decision']


def _handle_non_at(plugin: acl_admin.AclAdminPlugin, payload: dict) -> dict:
    result = plugin.on_message(PluginContext(content='', extras={
        '_alyx_internal_operation': acl_admin.ACL_ADMIN_NON_AT_HANDLE_OPERATION,
        '_alyx_internal_payload': payload,
    })).to_legacy()
    assert isinstance(result, dict) and isinstance(result.get('decision'), dict)
    return result['decision']


def test_legacy_self_service_acl_commands_are_not_parsed() -> None:
    assert acl_admin._parse_acl_command('授权 123456 old-code') == (None, None)
    assert acl_admin._parse_acl_command('撤销 123456 old-code') == (None, None)
    assert acl_admin._parse_acl_command('授权' + 'admin 123456 old-code') == (None, None)
    assert acl_admin._parse_acl_command('干部列表') == ('list', None)


def test_snowluma_normalized_adjacent_at_targets_are_parsed() -> None:
    assert acl_admin._parse_acl_command('授权团长@1239258344') == ('grant_leader', '1239258344')
    assert acl_admin._parse_acl_command('授权副团长@1239258344') == ('grant_deputy', '1239258344')
    assert acl_admin._parse_acl_command('撤销团长@1239258344') == ('revoke_leader', '1239258344')
    assert acl_admin._parse_acl_command('撤销副团长@1239258344') == ('revoke_deputy', '1239258344')


def test_non_at_master_command_matrix_uses_the_canonical_acl_writer() -> None:
    members = {'system_master': {'owner'}, 'leader': set(), 'deputy': set()}
    writes: list[tuple[str, str, str]] = []

    def grant(target: str, role: str) -> None:
        members[role].add(str(target))
        writes.append(('grant', str(target), str(role)))

    def revoke(target: str, role: str) -> None:
        members[role].discard(str(target))
        writes.append(('revoke', str(target), str(role)))

    plugin = _plugin(
        is_master=lambda user_id: str(user_id) == 'owner',
        members=lambda role: sorted(members.get(role, set())),
        grant=grant,
        revoke=revoke,
    )
    cases = (
        ('授权团长@111111', 'grant', '111111', 'leader'),
        ('授权副团长', 'grant', '222222', 'deputy'),
        ('撤销团长@111111', 'revoke', '111111', 'leader'),
        ('撤销副团长', 'revoke', '222222', 'deputy'),
    )
    for command, verb, target, role in cases:
        payload = {'content': command, 'actor_user_id': 'owner'}
        if '@' not in command:
            payload['message_segments'] = [{'type': 'at', 'data': {'qq': target}}]
        decision = _handle_non_at(plugin, payload)
        assert decision['outcome'] == 'handled'
        assert decision['result']['handled'] is True
        assert decision['result']['action'] == f'acl_{verb}_{role}'
        assert decision['result']['audit_events']
    assert writes == [
        ('grant', '111111', 'leader'),
        ('grant', '222222', 'deputy'),
        ('revoke', '111111', 'leader'),
        ('revoke', '222222', 'deputy'),
    ]
    listing = _handle_non_at(plugin, {'content': '干部列表', 'actor_user_id': 'owner'})
    assert listing['outcome'] == 'handled' and listing['result']['action'] == 'acl_list'


def test_non_master_cannot_use_invite_code_to_grant_role() -> None:
    grants: list[tuple[str, str]] = []
    plugin = _plugin(is_master=lambda _user_id: False, grant=lambda target, role: grants.append((str(target), str(role))))
    decision = _handle(plugin, {'content': '授权副团长 222222 old-secret', 'actor_user_id': '111111'})
    assert decision['reply'] == '授权/撤销角色只能由系统维护者执行喵。'
    assert grants == []
    assert any(event.get('event_type') == 'role_auth_denied' and event.get('payload', {}).get('reason') == 'system_master_required' for event in decision['audit_events'])
    assert not any('secret' in str(event.get('payload', {})).lower() for event in decision['audit_events'])


def test_missing_duplicate_and_system_master_target_are_denied_without_writes() -> None:
    writes: list[tuple[str, str]] = []
    plugin = _plugin(
        is_master=lambda user_id: str(user_id) in {'owner', '534612161'},
        members=lambda role: ['123456'] if role == 'leader' else [],
        grant=lambda target, role: writes.append((str(target), str(role))),
        revoke=lambda target, role: writes.append((str(target), str(role))),
    )
    missing = _handle(plugin, {'content': '授权团长', 'actor_user_id': 'owner'})
    duplicate = _handle(plugin, {'content': '授权团长 123456', 'actor_user_id': 'owner'})
    protected = _handle(plugin, {'content': '撤销团长 534612161', 'actor_user_id': 'owner'})
    assert missing['reply'] == '请指定要授权的用户喵。'
    assert duplicate['reply'] == '该用户已经是团长喵。'
    assert protected['reply'] == '不能撤销系统维护者喵。'
    assert writes == []


def test_role_members_exposes_normalized_masters_in_primary_order() -> None:
    previous_path = acl.ACL_PATH
    with tempfile.TemporaryDirectory() as temp_dir:
        acl.ACL_PATH = Path(temp_dir) / 'acl.json'
        try:
            acl.ACL_PATH.write_text(json.dumps({
                'master': 'primary',
                'masters': ['secondary', 'primary', 'secondary'],
                'roles': {'leaders': ['leader'], 'deputies': ['deputy']},
            }), encoding='utf-8')
            assert acl.role_members('system_master') == ['primary', 'secondary']
            assert acl.role_members('master') == ['primary', 'secondary']
            assert acl.role_members('leader') == ['leader']
            assert acl.role_members('deputy') == ['deputy']
        finally:
            acl.ACL_PATH = previous_path


def test_acl_list_uses_optional_wotb_presentation_without_expanding_masters() -> None:
    class WotbService:
        def __init__(self) -> None:
            self.rows = {
                'primary': {'nickname': 'Primary', 'division': 'HHC-A'},
                'secondary': {'nickname': 'Secondary', 'division': 'HHC-B'},
                'leader-a': {'nickname': 'Leader A', 'division': 'HHC-A', 'region': 'asia', 'account_id': 'same'},
                'leader-duplicate': {'nickname': 'Leader duplicate', 'division': 'HHC-A', 'region': 'asia', 'account_id': 'same'},
                'leader-b': {'nickname': 'Leader B', 'division': 'HHC-B'},
                'deputy-a': {'nickname': 'Deputy A', 'division': 'HHC-A'},
            }

        def binding_for_user(self, user_id: str):
            return self.rows.get(str(user_id))

    members = {
        'system_master': ['primary', 'secondary'],
        'leader': ['leader-a', 'leader-duplicate', 'leader-b'],
        'deputy': ['deputy-a', 'unbound'],
    }
    plugin = _plugin(members=lambda role: list(members.get(role, [])), service_lookup=lambda name: WotbService() if name == 'wotb' else None)
    reply = _handle(plugin, {'content': '干部列表'})['reply']
    assert '【System Master｜1】\n• Primary｜HHC-A' in reply
    assert 'Secondary' not in reply
    assert '【团长｜2】\n• Leader A｜HHC-A\n• Leader B｜HHC-B' in reply
    assert 'Leader duplicate' not in reply
    assert '【副团长｜2】\n• Deputy A｜HHC-A\n• 未绑定｜QQ unbound' in reply

    filtered = _handle(plugin, {'content': '干部列表 A'})['reply']
    assert 'System Master' not in filtered
    assert '【团长｜1】\n• Leader A｜HHC-A' in filtered
    assert 'Leader B' not in filtered
    assert '【副团长｜1】\n• Deputy A｜HHC-A' in filtered


def test_acl_list_and_mutation_degrade_safely_when_wotb_is_unavailable_or_malformed() -> None:
    members = {'system_master': ['primary'], 'leader': ['leader'], 'deputy': []}
    for lookup in (
        None,
        lambda _name: None,
        lambda _name: object(),
        lambda _name: type('BrokenWotb', (), {'binding_for_user': lambda _self, _user_id: ['not-a-mapping']})(),
        lambda _name: type('FailingWotb', (), {'binding_for_user': lambda _self, _user_id: (_ for _ in ()).throw(RuntimeError('unavailable'))})(),
    ):
        plugin = _plugin(members=lambda role: list(members.get(role, [])), service_lookup=lookup)
        decision = _handle(plugin, {'content': '干部列表'})
        assert decision['outcome'] == 'handled'
        assert '• 未绑定｜QQ primary' in decision['reply']
        assert '• 未绑定｜QQ leader' in decision['reply']

    writes: list[tuple[str, str]] = []
    plugin = _plugin(
        is_master=lambda user_id: str(user_id) == 'primary',
        members=lambda _role: [],
        grant=lambda target, role: writes.append((str(target), str(role))),
        service_lookup=lambda _name: None,
    )
    decision = _handle(plugin, {'content': '授权团长 123456', 'actor_user_id': 'primary'})
    assert decision['reply'] == '授权团长成功喵。'
    assert writes == [('123456', 'leader')]


if __name__ == '__main__':
    test_legacy_self_service_acl_commands_are_not_parsed()
    test_snowluma_normalized_adjacent_at_targets_are_parsed()
    test_non_at_master_command_matrix_uses_the_canonical_acl_writer()
    test_non_master_cannot_use_invite_code_to_grant_role()
    test_missing_duplicate_and_system_master_target_are_denied_without_writes()
    test_role_members_exposes_normalized_masters_in_primary_order()
    test_acl_list_uses_optional_wotb_presentation_without_expanding_masters()
    test_acl_list_and_mutation_degrade_safely_when_wotb_is_unavailable_or_malformed()
    print('OK: ACL role commands are system-master only')


def test_acl_uses_only_explicit_master_and_fails_closed(tmp_path, monkeypatch):
    import json
    from alyx_interaction_runtime.app import acl

    acl_path = tmp_path / 'acl.json'
    monkeypatch.setattr(acl, 'ACL_PATH', acl_path)
    assert acl.normalize_acl(None)['masters'] == []
    assert not acl.is_system_master('534612161')
    acl_path.write_text('{invalid', encoding='utf-8')
    assert not acl.is_system_master('534612161')
    acl_path.write_text(json.dumps({'master': '10001', 'masters': ['10002']}), encoding='utf-8')
    assert acl.is_system_master('10001') and acl.is_system_master('10002')
    assert not acl.is_system_master('534612161')
    assert acl.normalize_acl({'masters': ['10002']})['master'] == '10002'
