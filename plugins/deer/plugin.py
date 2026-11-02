from __future__ import annotations

from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.deer import runtime as deer_checkin


DEER_HANDLER_KEY = 'plugins.deer.runtime.try_handle'


def _looks_like_deer(text: str, context: dict[str, Any]) -> bool:
    if not text:
        return False
    return bool(deer_checkin._parse(text, context))  # noqa: SLF001


class DeerPlugin:
    name = 'deer'
    priority = 36

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services
        deer_checkin.configure_state_dir(services.state_dir)
        deer_checkin.configure_framework_bridge(services.framework_bridge())

    def on_message(self, context: PluginContext) -> PluginResult:
        legacy_context = context.to_legacy()
        text = str(context.content or '').strip()
        if not _looks_like_deer(text, legacy_context):
            return PluginResult.pass_(plugin=self.name, reason='not_deer')
        try:
            wotb_service = self.services.plugin_service('wotb')
        except Exception:
            wotb_service = None
        deer_checkin.configure_wotb_service(wotb_service)
        try:
            economy = self.services.service_lookup('economy') if self.services.service_lookup else None
            economy_enabled = bool(economy.group_enabled(context.group_id)) if economy is not None and context.scene == 'group' else economy is not None and context.scene == 'private'
        except Exception:
            economy = None
            economy_enabled = None
        deer_checkin.configure_economy_service(economy)
        legacy_context['_deer_economy_enabled'] = economy_enabled
        self.services.audit(
            'deer_plugin_claimed',
            message_id=context.message_id,
            group_id=context.group_id,
            user_id=context.user_id,
            command=text[:80],
        )
        result = deer_checkin.try_handle(text, legacy_context)
        return PluginResult.from_legacy(result, plugin=self.name)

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
        calendar = self.config.get('calendar') or {}
        return {
            'name': self.name,
            'title': 'Deer Check-in',
            'description': 'Deer daily check-in, helper check-in, calendar rendering, rankings, makeup, cancel, and help-lock controls.',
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
                    'key': 'calendar.render_mode',
                    'type': 'select',
                    'label': 'Calendar render mode',
                    'options': ['legacy', 'fast_preview', 'disabled'],
                    'default': str(calendar.get('render_mode') or 'legacy'),
                },
                {
                    'key': 'calendar.allow_makeup',
                    'type': 'boolean',
                    'label': 'Allow makeup check-ins',
                    'default': bool(calendar.get('allow_makeup', True)),
                },
            ],
            'actions': [
                {'key': 'inspect_deer_state', 'label': 'Inspect deer state', 'danger': False},
                {'key': 'recalculate_deer_leaderboard', 'label': 'Recalculate leaderboard', 'danger': False},
                {'key': 'repair_deer_calendar', 'label': 'Repair calendar state', 'danger': True},
            ],
            'status': {
                'handler': DEER_HANDLER_KEY,
                'state_dir': str(self.services.state_dir or ''),
                'calendar_render_mode': str(calendar.get('render_mode') or 'legacy'),
                'allow_makeup': bool(calendar.get('allow_makeup', True)),
            },
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> DeerPlugin:
    return DeerPlugin(config=config, services=services)
