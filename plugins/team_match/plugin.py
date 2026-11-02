from __future__ import annotations

from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.team_match import runtime as team_match


TEAM_MATCH_HANDLER_KEY = 'plugins.team_match.runtime.try_handle'
TEAM_MATCH_KEYWORD_CLASSIFICATION_OPERATION = 'team_match.keyword_classification.v1'
TEAM_MATCH_DUE_TASK_PROCESSING_OPERATION = 'team_match.due_task_processing.v1'


class TeamMatchRouteService:
    def is_keyword_message(self, text: str, context: dict[str, Any] | None = None) -> bool:
        return bool(team_match.is_team_match_keyword_message(text, context or {}))

    def process_due_tasks(self, context: dict[str, Any]) -> Any:
        return team_match.maybe_process_team_match_due_tasks(context)


class TeamMatchPlugin:
    name = 'team_match'
    priority = 43

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        self.service = TeamMatchRouteService()

    def setup(self, services: PluginServices) -> None:
        self.services = services
        team_match.configure_framework_bridge(services.framework_bridge())

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_alyx_internal_operation') or '')
        if operation == TEAM_MATCH_DUE_TASK_PROCESSING_OPERATION:
            payload = context.extras.get('_alyx_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            due_context = payload.get('context')
            if not isinstance(due_context, dict):
                return PluginResult.reply_('', plugin=self.name, payload={
                    'team_match_operation': operation,
                    'decision': {'outcome': 'failed'},
                })
            try:
                self.service.process_due_tasks(dict(due_context))
            except Exception as exc:
                self.services.audit('team_match_due_task_failed', error_type=exc.__class__.__name__)
                return PluginResult.reply_('', plugin=self.name, payload={
                    'team_match_operation': operation,
                    'decision': {'outcome': 'failed'},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'team_match_operation': operation,
                'decision': {'processed': True},
            })
        if operation == TEAM_MATCH_KEYWORD_CLASSIFICATION_OPERATION:
            payload = context.extras.get('_alyx_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            decision = {'keyword_hit': self.service.is_keyword_message(
                str(payload.get('text') or ''),
                payload.get('context') if isinstance(payload.get('context'), dict) else {},
            )}
            return PluginResult.reply_('', plugin=self.name, payload={
                'team_match_operation': TEAM_MATCH_KEYWORD_CLASSIFICATION_OPERATION,
                'decision': decision,
            })
        legacy_context = context.to_legacy()
        text = str(context.content or '').strip()
        if not text:
            return PluginResult.pass_(plugin=self.name, reason='empty')
        result = team_match.try_handle(text, legacy_context)
        if isinstance(result, dict) and result.get('handled'):
            self._audit_claim(context, text)
            return PluginResult.from_legacy(result, plugin=self.name)
        if isinstance(result, str) and result.strip():
            self._audit_claim(context, text)
            return PluginResult.from_legacy(result, plugin=self.name)
        return PluginResult.pass_(plugin=self.name, reason='not_team_match')

    def _audit_claim(self, context: PluginContext, text: str) -> None:
        self.services.audit(
            'team_match_plugin_claimed',
            message_id=context.message_id,
            group_id=context.group_id,
            user_id=context.user_id,
            command=text[:80],
        )

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        return PluginResult.pass_(plugin=self.name)

    def on_tick(self) -> None:
        return None

    def shutdown(self) -> None:
        return None

    def admin_schema(self) -> dict[str, Any]:
        scope = self.config.get('scope') or {}
        matching = self.config.get('matching') or {}
        tick = self.config.get('tick') or {}
        return {
            'name': self.name,
            'title': 'Team Matching',
            'description': 'Team matching requests, confirmations, active joins, passive candidate pairing, cancellation, status, and tick controls.',
            'settings': [
                {
                    'key': 'scope.enabled_groups',
                    'type': 'group_list',
                    'label': 'Enabled groups',
                    'default': list(scope.get('enabled_groups') or []),
                },
                {
                    'key': 'scope.disabled_groups',
                    'type': 'group_list',
                    'label': 'Disabled groups',
                    'default': list(scope.get('disabled_groups') or []),
                },
                {
                    'key': 'matching.mode',
                    'type': 'select',
                    'label': 'Matching mode',
                    'options': ['legacy', 'conservative', 'eager'],
                    'default': str(matching.get('mode') or 'legacy'),
                },
                {
                    'key': 'tick.enabled',
                    'type': 'boolean',
                    'label': 'Enable passive matching tick',
                    'default': bool(tick.get('enabled', True)),
                },
            ],
            'actions': [
                {'key': 'inspect_team_match_state', 'label': 'Inspect matching state', 'danger': False},
                {'key': 'run_team_match_tick', 'label': 'Run matching tick', 'danger': False},
                {'key': 'clear_team_match_state', 'label': 'Clear matching state', 'danger': True},
            ],
            'status': {
                'handler': TEAM_MATCH_HANDLER_KEY,
                'state_dir': str(self.services.state_dir or ''),
                'matching_mode': str(matching.get('mode') or 'legacy'),
                'tick_enabled': bool(tick.get('enabled', True)),
            },
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> TeamMatchPlugin:
    return TeamMatchPlugin(config=config, services=services)
