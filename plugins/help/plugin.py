from __future__ import annotations

from typing import Any, Callable

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.help import policy, runtime

HELP_COMMAND_CLASSIFICATION_OPERATION = 'help.command_classification.v1'
PRE_QQMA_TERMINAL_COMMAND_OPERATION = 'help.pre_qqma_terminal_command.v1'


class HelpRouteService:
    def __init__(self, services: Callable[[], PluginServices]) -> None:
        self._services = services

    def is_help_command(self, text: str) -> bool:
        return bool(policy.parse_help_command(str(text or '').strip(), services=self._services()).get('is_help'))


class HelpPlugin:
    name = 'help'
    priority = 56

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        self.service = HelpRouteService(lambda: self.services)

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_alyx_internal_operation') or '')
        if operation == HELP_COMMAND_CLASSIFICATION_OPERATION:
            payload = context.extras.get('_alyx_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            return PluginResult.reply_('', plugin=self.name, payload={
                'help_operation': HELP_COMMAND_CLASSIFICATION_OPERATION,
                'decision': {'is_help': self.service.is_help_command(str(payload.get('text') or ''))},
            })
        if operation == PRE_QQMA_TERMINAL_COMMAND_OPERATION:
            payload = context.extras.get('_alyx_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            result = runtime.try_handle(
                str(payload.get('content') or ''),
                dict(payload),
                services=self.services,
            )
            reply = str(result.get('reply') or '') if isinstance(result, dict) and result.get('handled') else ''
            decision = {'outcome': 'handled', 'reply': reply} if reply.strip() else {'outcome': 'pass'}
            return PluginResult.reply_('', plugin=self.name, payload={'decision': decision})
        result = runtime.try_handle(
            context.content,
            context.to_legacy(),
            services=self.services,
        )
        return PluginResult.from_legacy(result, plugin=self.name)


def create_plugin(config=None, services=None):
    return HelpPlugin(config=config, services=services)
