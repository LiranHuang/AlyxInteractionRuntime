from __future__ import annotations

from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.help import runtime


class HelpPlugin:
    name = 'help'
    priority = 56

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        result = runtime.try_handle(context.content, context.to_legacy())
        return PluginResult.from_legacy(result, plugin=self.name)


def create_plugin(config=None, services=None):
    return HelpPlugin(config=config, services=services)
