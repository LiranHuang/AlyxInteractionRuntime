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

    def handle_group_add_request(self, event: dict[str, Any], *, audit) -> dict[str, Any]:
        from plugins.join_workflows import review
        return review.handle_group_add_request(event, audit=audit)

    def handle_group_increase(self, event: dict[str, Any], *, audit) -> dict[str, Any]:
        from plugins.join_workflows import card_rename, welcome
        rename_result = card_rename.handle_group_increase(event, audit=audit)
        welcome_result = welcome.handle_group_increase(event, rename_result=rename_result, audit=audit)
        return {'rename_result': rename_result, 'welcome_result': welcome_result}


def create_plugin(config=None, services=None):
    return JoinWorkflowsPlugin(config=config, services=services)
