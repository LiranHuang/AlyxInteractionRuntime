from __future__ import annotations

from typing import Any
from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices


class JoinWorkflowsPlugin:
    """Canonical owner for join-request and group-increase workflows."""

    name = 'join_workflows'
    priority = 57

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        return PluginResult.pass_(plugin=self.name, reason='event_workflow_only')


def create_plugin(config=None, services=None):
    return JoinWorkflowsPlugin(config=config, services=services)
