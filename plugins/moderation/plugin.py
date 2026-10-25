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

    def moderation_capability(self) -> dict[str, Any]:
        from plugins.moderation.actions import QQMA_GROUP_MODERATION_CAPABILITY
        return dict(QQMA_GROUP_MODERATION_CAPABILITY)

    def normalize_actions(self, value: Any) -> list[dict[str, Any]]:
        from plugins.moderation.actions import normalize_moderation_actions
        return normalize_moderation_actions(value)

    def apply_actions(self, actions: Any, **kwargs: Any) -> list[dict[str, Any]]:
        from plugins.moderation.actions import apply_qqma_moderation_actions
        return apply_qqma_moderation_actions(actions, **kwargs)


def create_plugin(config=None, services=None):
    return ModerationPlugin(config=config, services=services)
