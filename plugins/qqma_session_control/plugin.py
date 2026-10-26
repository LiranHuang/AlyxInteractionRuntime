from __future__ import annotations

from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices

from plugins.qqma_session_control import runtime


QQMA_SESSION_CONTROL_OPERATION = 'qqma_session_control.handle_command.v1'


class QQMASessionControlPlugin:
    """The sole owner of privileged QQMA session-control command semantics."""

    name = 'qqma_session_control'
    priority = 57

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_qqa_internal_operation') or '')
        if operation != QQMA_SESSION_CONTROL_OPERATION:
            return PluginResult.pass_(plugin=self.name, reason='session_control_operation_not_requested')
        payload = context.extras.get('_qqa_internal_payload')
        payload = payload if isinstance(payload, dict) else {}
        content = str(payload.get('content') or '')
        try:
            handled, reply, reason, reservation = runtime.handle_command(
                scene=str(payload.get('scene') or ''),
                user_id=str(payload.get('user_id') or ''),
                group_id=str(payload.get('group_id') or ''),
                content=content,
                message_id=str(payload.get('message_id') or ''),
            )
        except Exception as exc:
            self.services.audit(
                'qqma_session_control_failed',
                error_type=exc.__class__.__name__,
                message_id=str(payload.get('message_id') or ''),
            )
            return PluginResult.reply_('', plugin=self.name, payload={
                'decision': {'outcome': 'failed', 'error': 'session_control_execution_failed'},
            })
        if not handled:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'pass'}})
        if not isinstance(reply, str) or not reply.strip() or not isinstance(reason, str) or not reason:
            return PluginResult.reply_('', plugin=self.name, payload={
                'decision': {'outcome': 'failed', 'error': 'session_control_result_invalid'},
            })
        decision: dict[str, Any] = {'outcome': 'handled', 'reply': reply, 'reason': reason}
        if reservation is not None:
            decision['reservation'] = reservation
        return PluginResult.reply_('', plugin=self.name, payload={'decision': decision})

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        return PluginResult.pass_(plugin=self.name, reason='event_not_owned')

    def on_tick(self) -> None:
        return None

    def shutdown(self) -> None:
        return None


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> QQMASessionControlPlugin:
    return QQMASessionControlPlugin(config=config, services=services)
