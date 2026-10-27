#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from plugins.acl_admin import plugin as acl_plugin_module
from plugins.acl_admin.plugin import (
    ACL_ADMIN_CLASSIFY_OPERATION,
    ACL_ADMIN_HANDLE_OPERATION,
    AclAdminPlugin,
)
from plugins.non_at_business import runtime as non_at
from qq_agent_service.app import router
from qqa_plugin_sdk import PluginContext
from qqa_core import PluginRuntime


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
        '_qqa_internal_operation': operation,
        '_qqa_internal_payload': payload,
    })).to_legacy()
    assert isinstance(result, dict) and isinstance(result.get('decision'), dict)
    return result['decision']


def test_classifier_is_side_effect_free_and_strict() -> None:
    plugin = AclAdminPlugin()
    assert _decision(plugin, ACL_ADMIN_CLASSIFY_OPERATION, {'content': '干部列表'}) == {'outcome': 'recognized'}
    assert _decision(plugin, ACL_ADMIN_CLASSIFY_OPERATION, {'content': '你好'}) == {'outcome': 'pass'}
    assert _decision(plugin, ACL_ADMIN_HANDLE_OPERATION, {'content': '你好'}) == {'outcome': 'pass'}
    source = Path(acl_plugin_module.__file__).read_text(encoding='utf-8')
    assert 'qq_agent_service.app.acl' not in source
    assert 'def _parse_acl_command(' in source


def test_router_classifier_controls_the_wotb_gate_and_unavailable_stays_closed() -> None:
    received: list[dict] = []

    def decision(plugin: str, operation: str, payload: dict):
        if plugin == 'acl_admin' and operation == ACL_ADMIN_CLASSIFY_OPERATION:
            return {'outcome': 'recognized'} if payload['content'] == '干部列表' else {'outcome': 'pass'}
        if plugin == 'wotb' and operation == 'wotb.chat_gate_bypass_decision.v1':
            received.append(dict(payload))
            return {'outcome': 'bypass'} if payload['acl_command'] else {'outcome': 'pass'}
        return None

    with Patch(router, '_request_plugin_decision', decision):
        assert router._chat_gate_bypass_decision('干部列表', []) is True
        assert router._chat_gate_bypass_decision('普通聊天', []) is False
    assert [entry['acl_command'] for entry in received] == [True, False]
    with Patch(router, '_request_plugin_decision', lambda *_args: None):
        assert router._chat_gate_bypass_decision('干部列表', []) is False
        assert router._acl_admin_command_result(content='干部列表', user_id='u1', message_segments=[], bot_self_id='bot') == (
            '权限管理功能暂不可用，请稍后再试喵。',
            [{'event_type': 'acl_admin_command_unavailable', 'payload': {'actor_user_id': 'u1'}}],
        )
        assert router._acl_admin_command_result(content='普通聊天', user_id='u1', message_segments=[], bot_self_id='bot') is None
    with Patch(router, '_request_plugin_decision', lambda *_args: {'outcome': 'failed', 'error': 'unavailable'}):
        assert router._acl_admin_command_result(content='干部列表', user_id='u1', message_segments=[], bot_self_id='bot') is not None
    with Patch(router, '_request_plugin_decision', lambda *_args: {'outcome': 'unknown'}):
        assert router._acl_admin_command_result(content='干部列表', user_id='u1', message_segments=[], bot_self_id='bot') is not None


def test_router_command_receipt_is_typed_and_unavailable_is_terminal() -> None:
    handled = {'outcome': 'handled', 'reply': '列表', 'audit_events': []}
    with Patch(router, '_request_plugin_decision', lambda plugin, operation, payload: handled if operation == ACL_ADMIN_HANDLE_OPERATION else {'outcome': 'recognized'}):
        assert router._acl_admin_command_result(content='干部列表', user_id='u1', message_segments=[], bot_self_id='bot') == ('列表', [])
    with Patch(router, '_request_plugin_decision', lambda plugin, operation, payload: None if operation == ACL_ADMIN_HANDLE_OPERATION else {'outcome': 'recognized'}):
        reply, events = router._acl_admin_command_result(content='干部列表', user_id='u1', message_segments=[], bot_self_id='bot') or ('', [])
    assert reply == '权限管理功能暂不可用，请稍后再试喵。'
    assert events[0]['event_type'] == 'acl_admin_command_unavailable'


def test_non_at_reuses_named_acl_operation_for_list_only() -> None:
    calls: list[tuple[str, str]] = []

    def dispatch(name: str, _content: str, context: dict):
        operation = str(context.get('_qqa_internal_operation') or '')
        calls.append((name, operation))
        if operation == ACL_ADMIN_CLASSIFY_OPERATION:
            return {'decision': {'outcome': 'recognized'}}
        if operation == ACL_ADMIN_HANDLE_OPERATION:
            assert context['_qqa_internal_payload']['allowed_actions'] == ['list']
            return {'decision': {'outcome': 'handled', 'reply': '列表', 'audit_events': []}}
        return None

    result = non_at._acl_admin_try_handle('干部列表', {'user_id': 'u1', 'scene': 'group', '_plugin_dispatch_named': dispatch})
    assert result == {'handled': True, 'reply': '列表', 'action': 'acl_list'}
    assert calls == [('acl_admin', ACL_ADMIN_CLASSIFY_OPERATION), ('acl_admin', ACL_ADMIN_HANDLE_OPERATION)]
    unavailable = non_at._acl_admin_try_handle('干部列表', {'user_id': 'u1', 'scene': 'group', '_plugin_dispatch_named': lambda *_args: None})
    assert unavailable == {'handled': True, 'reply': '权限管理功能暂不可用，请稍后再试喵。', 'action': 'acl_list_unavailable'}
    assert non_at._acl_admin_try_handle('普通聊天', {'user_id': 'u1', 'scene': 'group', '_plugin_dispatch_named': lambda *_args: {'decision': {'outcome': 'failed', 'error': 'unavailable'}}}) is None


def test_configured_acl_admin_target_load_has_no_wotb_dependency() -> None:
    runtime = PluginRuntime(config_path=ROOT / 'qq_agent_service' / 'config' / 'plugins.yaml')
    host = runtime.host()
    manifest = next(item for item in host.manifests if item.name == 'acl_admin')
    assert manifest.depends_on == []
    assert host.get_plugin('acl_admin') is not None
    assert all(item.name != 'wotb' for item in host.plugins)


if __name__ == '__main__':
    test_classifier_is_side_effect_free_and_strict()
    test_router_classifier_controls_the_wotb_gate_and_unavailable_stays_closed()
    test_router_command_receipt_is_typed_and_unavailable_is_terminal()
    test_non_at_reuses_named_acl_operation_for_list_only()
    test_configured_acl_admin_target_load_has_no_wotb_dependency()
    print('OK: ACL administration plugin boundary')
