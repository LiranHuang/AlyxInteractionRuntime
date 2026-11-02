#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from plugins.acl_admin import plugin as acl_plugin_module
from plugins.acl_admin.plugin import (
    ACL_ADMIN_ADMITTED_COMMAND_TERMINAL_OPERATION,
    ACL_ADMIN_NON_AT_HANDLE_OPERATION,
    AclAdminPlugin,
)
from alyx_interaction_runtime.app import router
from alyx_plugin_sdk import PluginContext
from alyx_plugin_runtime import PluginRuntime


ROOT = Path(__file__).resolve().parents[1]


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


def _decision(plugin: AclAdminPlugin, operation: str, payload: dict) -> dict:
    result = plugin.on_message(PluginContext(content='', extras={
        '_alyx_internal_operation': operation,
        '_alyx_internal_payload': payload,
    })).to_legacy()
    assert isinstance(result, dict) and isinstance(result.get('decision'), dict)
    return result['decision']


def test_admitted_terminal_command_is_plugin_owned_and_strict() -> None:
    plugin = AclAdminPlugin()
    assert _decision(plugin, ACL_ADMIN_ADMITTED_COMMAND_TERMINAL_OPERATION, {'content': '你好'}) == {'outcome': 'pass'}
    with Patch(plugin, '_handle', lambda _payload: {'outcome': 'handled', 'reply': '列表', 'audit_events': []}):
        assert _decision(plugin, ACL_ADMIN_ADMITTED_COMMAND_TERMINAL_OPERATION, {'content': '干部列表'}) == {
            'outcome': 'handled', 'reply': '列表', 'audit_events': [],
        }
    source = Path(acl_plugin_module.__file__).read_text(encoding='utf-8')
    assert 'alyx_interaction_runtime.app.acl' not in source
    assert 'def _parse_acl_command(' in source
    assert 'acl_admin.classify_command.v1' not in source
    assert 'acl_admin.handle_command.v1' not in source


def test_router_uses_only_the_generic_pre_gate_contract() -> None:
    source = Path(router.__file__).read_text(encoding='utf-8')
    assert '_acl_admin_command_' not in source
    assert 'acl_admin.classify_command.v1' not in source
    assert 'acl_admin.handle_command.v1' not in source
    session_index = source.index('session_control = handle_qqma_session_control(')
    terminal_index = source.index('pre_gate_terminal = _dispatch_fail_closed_terminal_commands(')
    forward_index = source.index('cfg = load_config()', terminal_index)
    assert session_index < terminal_index < forward_index
    original = router.shared_dispatch_configured_fail_closed_terminal_commands
    try:
        router.shared_dispatch_configured_fail_closed_terminal_commands = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('unavailable'))
        assert router._dispatch_fail_closed_terminal_commands({'content': 'ordinary'}, phase='pre_gate') == {
            'plugin': 'air', 'reply': '当前命令处理配置不可用，请稍后再试。',
        }
    finally:
        router.shared_dispatch_configured_fail_closed_terminal_commands = original


def test_router_pre_gate_terminal_preserves_authorized_actor_identity() -> None:
    captured: list[dict] = []
    original_session = router.handle_qqma_session_control
    original_dispatch = router.shared_dispatch_configured_fail_closed_terminal_commands
    try:
        router.handle_qqma_session_control = lambda **_kwargs: None
        router.shared_dispatch_configured_fail_closed_terminal_commands = lambda payload, *, phase: (
            captured.append(dict(payload)) or {
                'plugin': 'acl_admin', 'reply': '授权团长成功喵。',
                'audit_events': [{'event_type': 'role_auth_target_updated', 'payload': {'actor_user_id': payload['actor_user_id']}}],
            }
        ) if phase == 'pre_gate' else None
        reply, events = router.handle_message('private', 'master-1', None, '授权团长 123456', message_id='acl-router-actor')
    finally:
        router.handle_qqma_session_control = original_session
        router.shared_dispatch_configured_fail_closed_terminal_commands = original_dispatch
    assert reply == '授权团长成功喵。'
    assert captured == [{
        'scene': 'private', 'user_id': 'master-1', 'actor_user_id': 'master-1', 'group_id': '',
        'content': '授权团长 123456', 'message_segments': [], 'bot_self_id': router._bot_self_id(),
        'message_id': 'acl-router-actor',
    }]
    assert any(event.get('event_type') == 'role_auth_target_updated' for event in events)
    assert any(event.get('event_type') == 'fail_closed_terminal_command_handled' for event in events)


def test_router_projects_structured_bot_and_target_mentions_only_for_terminal_commands() -> None:
    segments = [
        {'type': 'at', 'data': {'qq': 'bot-1', 'name': 'Alyx'}},
        {'type': 'text', 'data': {'text': '授权团长'}},
        {'type': 'at', 'data': {'qq': '1239258344'}},
    ]
    assert router._terminal_command_content('@Alyx授权团长@1239258344', segments, 'bot-1') == '授权团长 @1239258344'
    assert router._terminal_command_content('@Alyx 普通聊天', segments[:2], 'bot-1') == '授权团长'
    assert router._terminal_command_content('授权团长@1239258344', segments[1:], 'bot-1') == '授权团长@1239258344'


def test_structured_bot_mention_reaches_the_acl_terminal_candidate() -> None:
    bot_id = router._bot_self_id()
    captured: list[dict] = []
    segments = [
        {'type': 'at', 'data': {'qq': bot_id, 'name': 'Alyx'}},
        {'type': 'text', 'data': {'text': '授权团长'}},
        {'type': 'at', 'data': {'qq': '1239258344'}},
    ]
    original_session = router.handle_qqma_session_control
    original_dispatch = router.shared_dispatch_configured_fail_closed_terminal_commands
    try:
        router.handle_qqma_session_control = lambda **_kwargs: None
        router.shared_dispatch_configured_fail_closed_terminal_commands = lambda payload, *, phase: (
            captured.append(dict(payload)) or {'plugin': 'acl_admin', 'reply': '授权团长成功喵。'}
        ) if phase == 'pre_gate' else None
        reply, _events = router.handle_message(
            'group', 'owner', 'group-1', '@Alyx授权团长@1239258344',
            message_id='acl-structured-at', message_segments=segments,
        )
    finally:
        router.handle_qqma_session_control = original_session
        router.shared_dispatch_configured_fail_closed_terminal_commands = original_dispatch
    assert reply == '授权团长成功喵。'
    assert captured and captured[0]['content'] == '授权团长 @1239258344'
    assert captured[0]['message_segments'] == segments


def test_acl_plugin_owns_every_non_at_acl_command_and_preserves_audit() -> None:
    plugin = AclAdminPlugin()
    with Patch(plugin, '_handle', lambda payload: (
        {'outcome': 'handled', 'reply': '已处理', 'audit_events': [{'event_type': 'acl-test', 'payload': {}}]}
    )):
        assert _decision(plugin, ACL_ADMIN_NON_AT_HANDLE_OPERATION, {'content': '授权团长@1239258344'}) == {
            'outcome': 'handled',
            'result': {
                'handled': True,
                'reply': '已处理',
                'action': 'acl_grant_leader',
                'audit_events': [{'event_type': 'acl-test', 'payload': {}}],
            },
        }
    with Patch(plugin, '_handle', lambda _payload: {'outcome': 'pass'}):
        assert _decision(plugin, ACL_ADMIN_NON_AT_HANDLE_OPERATION, {'content': '干部列表'}) == {
            'outcome': 'handled',
            'result': {'handled': True, 'reply': '权限管理功能暂不可用，请稍后再试喵。', 'action': 'acl_command_unavailable'},
        }
    assert _decision(plugin, ACL_ADMIN_NON_AT_HANDLE_OPERATION, {'content': '普通聊天'}) == {'outcome': 'pass'}


def test_configured_acl_admin_target_load_has_no_wotb_dependency() -> None:
    runtime = PluginRuntime(config_path=ROOT / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml')
    host = runtime.host()
    manifest = next(item for item in host.manifests if item.name == 'acl_admin')
    assert manifest.depends_on == []
    assert host.get_plugin('acl_admin') is not None
    assert all(item.name != 'wotb' for item in host.plugins)
    assert manifest.config['fail_closed_terminal_command'] == {
        'name': 'acl-administration',
        'operation': ACL_ADMIN_ADMITTED_COMMAND_TERMINAL_OPERATION,
        'order': 10,
        'phase': 'pre_gate',
        'candidate_prefixes': ['干部列表', '干部天团', '授权团长', '授权副团长', '撤销团长', '撤销副团长'],
        'unavailable_reply': '权限管理功能暂不可用，请稍后再试喵。',
        'unavailable_event_type': 'acl_admin_command_unavailable',
    }


if __name__ == '__main__':
    test_admitted_terminal_command_is_plugin_owned_and_strict()
    test_router_uses_only_the_generic_pre_gate_contract()
    test_router_pre_gate_terminal_preserves_authorized_actor_identity()
    test_router_projects_structured_bot_and_target_mentions_only_for_terminal_commands()
    test_structured_bot_mention_reaches_the_acl_terminal_candidate()
    test_acl_plugin_owns_every_non_at_acl_command_and_preserves_audit()
    test_configured_acl_admin_target_load_has_no_wotb_dependency()
    print('OK: ACL administration plugin boundary')
