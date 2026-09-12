from __future__ import annotations

from typing import Any
from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices


class ModerationPlugin:
    """Canonical owner for pre-dispatch spam policy and QQMA moderation actions."""

    name = 'moderation'
    priority = 60

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        return PluginResult.pass_(plugin=self.name, reason='pre_dispatch_and_action_only')


def create_plugin(config=None, services=None):
    return ModerationPlugin(config=config, services=services)
