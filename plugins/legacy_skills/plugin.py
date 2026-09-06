from __future__ import annotations

from typing import Any, Callable

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices

from qq_agent_service.skills import (
    all_members_counter,
    deer_checkin,
    group_card_audit,
    group_level,
    image_source_test,
    ironblood_arsenal,
    ironblood_farm,
    join_request_admin,
    merit_system,
    niuniu_duel,
    pocket_palou,
    pdf_reader,
    ping,
    summarize,
    team_match,
    title_customization,
    weekly_legion_report,
    wotb_stats,
    zombie_base,
)


DEFAULT_HANDLERS: list[Callable[[str, dict[str, Any] | None], Any]] = [
    image_source_test.try_handle,
    all_members_counter.try_handle,
    team_match.try_handle,
    join_request_admin.try_handle,
    group_card_audit.try_handle,
    group_level.try_handle,
    deer_checkin.try_handle,
    title_customization.try_handle,
    ironblood_arsenal.try_handle,
    merit_system.try_handle,
    pocket_palou.try_handle,
    niuniu_duel.try_handle,
    zombie_base.try_handle,
    ironblood_farm.try_handle,
    wotb_stats.try_handle,
    weekly_legion_report.try_handle,
    pdf_reader.try_handle,
    ping.try_handle,
    summarize.try_handle,
]


def _handler_key(handler: Callable[[str, dict[str, Any] | None], Any]) -> str:
    return f'{handler.__module__}.{handler.__name__}'


class LegacySkillsPlugin:
    name = 'legacy_skills'
    priority = 50

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        excluded = {str(item) for item in self.config.get('exclude_handlers', [])}
        self.handlers = [handler for handler in DEFAULT_HANDLERS if _handler_key(handler) not in excluded]

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        legacy_context = context.to_legacy()
        for handler in self.handlers:
            result = handler(context.content, legacy_context)
            if isinstance(result, dict) and result.get('handled'):
                return PluginResult.from_legacy(result, plugin=self.name)
            if result:
                return PluginResult.from_legacy(result, plugin=self.name)
        return PluginResult.pass_(plugin=self.name)

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        return PluginResult.pass_(plugin=self.name)

    def on_tick(self) -> None:
        return None

    def shutdown(self) -> None:
        return None


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> LegacySkillsPlugin:
    return LegacySkillsPlugin(config=config, services=services)
