from __future__ import annotations

from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices


DEFAULT_HANDLERS: list = []


class LegacySkillsPlugin:
    """Temporary empty compatibility plugin.

    Canonical business handlers live under plugins/*.
    Remove this plugin in Stage 10 after external compatibility imports are retired.
    """

    name = 'legacy_skills'
    priority = 90

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        self.handlers: list = []

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        return PluginResult.pass_(plugin=self.name, reason='no_legacy_handlers')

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
