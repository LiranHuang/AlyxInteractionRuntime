from __future__ import annotations

import threading

from plugins.arsenal.plugin import (
    ARSENAL_PRIVATE_ENTRY_TERMINAL_OPERATION,
    ArsenalPlugin,
    _PRIVATE_MENU_PROACTIVE_QQMA_LOCK,
    _PRIVATE_MENU_PROACTIVE_QQMA_PENDING,
)
from alyx_plugin_runtime.plugin_host import LoadedPlugin, PluginHost
from alyx_plugin_sdk import PluginContext, PluginManifest, PluginResult, PluginServices
from alyx_interaction_runtime.app import router


class _Framework:
    def __init__(self) -> None:
        self.model_started = threading.Event()
        self.submitted_tasks: list[dict] = []

    def build_qqma_request(self, content, **kwargs):
        return {'content': content, 'task_type': 'chat', 'context': {'recent': kwargs['recent']}}

    def prepare_qqma_turn_context(self, **_kwargs):
        return {'allowed': True, 'reply': '', 'prompt_context': {}, 'delivery_effect': None, 'audit_events': []}

    def build_qqma_prompt_payload(self, **kwargs):
        return dict(kwargs['base_payload']), {}

    def submit_air_model_task(self, payload, **kwargs):
        self.submitted_tasks.append({'payload': dict(payload), **kwargs})
        self.model_started.set()
        return {'task_id': 'air-private-menu-1', 'session_id': 'p:10001'}


def _private_entry_context(message_id: str) -> PluginContext:
    payload = {
        'content': '你好', 'scene': 'private', 'user_id': '10001', 'group_id': '',
        'message_id': message_id, 'raw_text': '你好', 'display_name': 'Alice',
        'sender_card': 'card', 'nickname': 'nick', 'sender_title': '',
        'sender_role': '', 'recent': [], 'dry_run': False,
    }
    return PluginContext.from_legacy('', {
        **payload,
        '_alyx_internal_operation': ARSENAL_PRIVATE_ENTRY_TERMINAL_OPERATION,
        '_alyx_internal_payload': dict(payload),
    })


def _plugin() -> tuple[ArsenalPlugin, _Framework, list[tuple[str, dict]]]:
    framework = _Framework()
    audits: list[tuple[str, dict]] = []
    plugin = ArsenalPlugin(services=PluginServices(
        framework=framework,
        logger=lambda event, payload: audits.append((str(event), dict(payload))),
    ))
    plugin.service.is_passthrough_chat = lambda _user_id: False
    plugin.service.private_main_menu = lambda _user_id, _text: {'reply': '军团服务主菜单', 'auto_chat': {'activated': True}}
    return plugin, framework, audits


def _receipt(result) -> dict:
    routed = result.to_legacy()
    assert isinstance(routed, dict)
    decision = routed.get('decision')
    assert isinstance(decision, dict) and decision.get('outcome') == 'handled'
    receipt = decision.get('post_primary_delivery')
    assert isinstance(receipt, dict)
    return receipt


def test_plugin_owned_followup_starts_only_after_primary_delivery() -> None:
    plugin, framework, audits = _plugin()
    with _PRIVATE_MENU_PROACTIVE_QQMA_LOCK:
        _PRIVATE_MENU_PROACTIVE_QQMA_PENDING.clear()
    try:
        first = _receipt(plugin.on_message(_private_entry_context('m-not-delivered')))
        plugin.on_event({'event_type': 'air.primary_delivery_completed.v1', 'payload': {
            'plugin': 'arsenal', **first, 'primary_delivered': False,
        }})
        assert not framework.model_started.is_set()

        second = _receipt(plugin.on_message(_private_entry_context('m-delivered')))
        plugin.on_event({'event_type': 'air.primary_delivery_completed.v1', 'payload': {
            'plugin': 'arsenal', **second, 'primary_delivered': True,
        }})
        assert framework.model_started.wait(5), 'plugin follow-up did not start after delivery'
        assert len(framework.submitted_tasks) == 1
        submitted = framework.submitted_tasks[0]
        assert submitted['scene'] == 'private'
        assert submitted['user_id'] == '10001'
        assert submitted['message_id'] == 'm-delivered'
        assert submitted['payload']['private_main_menu_auto_greeting']['menu_already_sent'] is True
    finally:
        with _PRIVATE_MENU_PROACTIVE_QQMA_LOCK:
            _PRIVATE_MENU_PROACTIVE_QQMA_PENDING.clear()


def test_router_projects_only_valid_generic_plugin_receipts() -> None:
    events: list[dict] = []
    router._append_post_primary_delivery_receipt(
        events,
        plugin='arsenal',
        receipt={'job_id': 'private-menu:10001:message', 'owns_job': True},
    )
    router._append_post_primary_delivery_receipt(
        events,
        plugin='arsenal',
        receipt={'job_id': 'invalid job id', 'owns_job': True},
    )
    assert events == [{'event_type': 'post_primary_delivery_deferred', 'payload': {
        'plugin': 'arsenal', 'job_id': 'private-menu:10001:message', 'owns_job': True,
    }}]


def test_plugin_host_validates_post_primary_delivery_receipts() -> None:
    manifest = PluginManifest(
        name='example_plugin', module='example.module', enabled=True, priority=1,
        config={'admitted_message_terminal_handler': {
            'name': 'example-post-plugin', 'operation': 'example_plugin.terminal.v1',
            'order': 1, 'phase': 'post_plugin',
        }},
    )

    class _TerminalPlugin:
        name = 'example_plugin'
        priority = 1

        def on_message(self, _context):
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'handled', 'reply': 'plugin reply',
                'post_primary_delivery': {'job_id': 'job-1', 'owns_job': True},
            }})

    host = PluginHost([manifest])
    host.plugins = [LoadedPlugin(manifest=manifest, instance=_TerminalPlugin())]
    receipt = host.dispatch_configured_admitted_message_terminal_handlers(
        {'content': 'hello', 'scene': 'private', 'user_id': 'u1'}, phase='post_plugin',
    )
    assert receipt == {
        'plugin': 'example_plugin', 'reply': 'plugin reply',
        'post_primary_delivery': {'job_id': 'job-1', 'owns_job': True},
    }


if __name__ == '__main__':
    test_plugin_owned_followup_starts_only_after_primary_delivery()
    test_router_projects_only_valid_generic_plugin_receipts()
    test_plugin_host_validates_post_primary_delivery_receipts()
    print('OK: plugin-owned post-primary delivery lifecycle verified')
