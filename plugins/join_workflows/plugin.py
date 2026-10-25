from __future__ import annotations

from typing import Any
from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices


JOIN_WORKFLOWS_GROUP_ADD_REQUEST_OPERATION = 'join_workflows.group_add_request.v1'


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
        operation = str(context.extras.get('_qqa_internal_operation') or '')
        payload = context.extras.get('_qqa_internal_payload')
        payload = payload if isinstance(payload, dict) else {}
        if operation == JOIN_WORKFLOWS_GROUP_ADD_REQUEST_OPERATION:
            event = payload.get('event')
            if not isinstance(event, dict):
                return PluginResult.pass_(plugin=self.name, reason='invalid_group_add_request_event')

            def review_audit(event_type: str, details: dict[str, Any]) -> None:
                self.services.audit(str(event_type), **(dict(details) if isinstance(details, dict) else {}))

            try:
                result = self.handle_group_add_request(dict(event), audit=review_audit)
            except Exception as exc:
                self.services.audit(
                    'join_workflows_group_add_request_failed',
                    error_type=exc.__class__.__name__,
                )
                return PluginResult.pass_(plugin=self.name, reason='group_add_request_failed')
            if not isinstance(result, dict):
                return PluginResult.pass_(plugin=self.name, reason='invalid_group_add_request_result')
            return PluginResult.reply_('', plugin=self.name, payload={
                'join_workflows_operation': operation,
                'decision': {'result': dict(result)},
            })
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
