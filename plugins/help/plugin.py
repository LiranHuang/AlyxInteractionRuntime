from __future__ import annotations

from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.help import runtime

HELP_COMMAND_CLASSIFICATION_OPERATION = 'help.command_classification.v1'


class HelpRouteService:
    def is_help_command(self, text: str) -> bool:
        from qq_agent_service.app.manager_core import parse_help_command
        return bool(parse_help_command(str(text or '').strip()).get('is_help'))


class HelpPlugin:
    name = 'help'
    priority = 56

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        self.service = HelpRouteService()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        if str(context.extras.get('_qqa_internal_operation') or '') == HELP_COMMAND_CLASSIFICATION_OPERATION:
            payload = context.extras.get('_qqa_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            return PluginResult.reply_('', plugin=self.name, payload={
                'help_operation': HELP_COMMAND_CLASSIFICATION_OPERATION,
                'decision': {'is_help': self.service.is_help_command(str(payload.get('text') or ''))},
            })
        result = runtime.try_handle(context.content, context.to_legacy())
        return PluginResult.from_legacy(result, plugin=self.name)


def create_plugin(config=None, services=None):
    return HelpPlugin(config=config, services=services)
