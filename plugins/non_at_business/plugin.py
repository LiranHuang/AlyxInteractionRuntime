from __future__ import annotations

from typing import Any
from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices


class NonAtBusinessPlugin:
    """Canonical owner for the observed non-at business lane."""

    name = 'non_at_business'
    priority = 58

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        return PluginResult.pass_(plugin=self.name, reason='dedicated_non_at_lane')


def create_plugin(config=None, services=None):
    return NonAtBusinessPlugin(config=config, services=services)
