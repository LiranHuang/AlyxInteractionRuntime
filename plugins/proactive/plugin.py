from __future__ import annotations

from typing import Any
from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.proactive import runtime as proactive_runtime


class ProactivePlugin:
    """Canonical owner for proactive scheduling and maintenance lifecycle."""

    name = 'proactive'
    priority = 59

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services
        proactive_runtime.configure(self.config)

    def on_message(self, context: PluginContext) -> PluginResult:
        return PluginResult.pass_(plugin=self.name, reason='lifecycle_only')


def create_plugin(config=None, services=None):
    return ProactivePlugin(config=config, services=services)
