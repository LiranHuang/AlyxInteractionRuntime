from __future__ import annotations

from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from qq_agent_service.skills import wotb_stats


def _starts_with_any(text: str, prefixes: tuple[str, ...]) -> bool:
    return any(text.startswith(prefix) for prefix in prefixes)


def _is_binding_or_account_mutation(text: str) -> bool:
    return (
        text in wotb_stats.UNBIND_COMMANDS
        or _starts_with_any(text, wotb_stats.BIND_PREFIXES)
        or _starts_with_any(text, wotb_stats.ADMIN_BIND_PREFIXES)
        or _starts_with_any(text, wotb_stats.DELEGATE_BIND_PREFIXES)
        or _starts_with_any(text, wotb_stats.ADMIN_REBIND_PREFIXES)
        or _starts_with_any(text, wotb_stats.ADMIN_UNBIND_PREFIXES)
        or _starts_with_any(text, wotb_stats.DELETE_BIND_PREFIXES)
    )


def _looks_like_query(text: str, context: dict[str, Any]) -> bool:
    if not text or _is_binding_or_account_mutation(text):
        return False
    if text in wotb_stats.MY_STATS_COMMANDS or text in wotb_stats.MY_CLAN_COMMANDS:
        return True
    if text in wotb_stats.LIST_BOUND_COMMANDS or text in wotb_stats.INACTIVE_COMMANDS:
        return True
    if text in wotb_stats.CLAN_CHANGE_COMMANDS or text in wotb_stats.SUMMARY_COMMANDS:
        return True
    if _starts_with_any(text, wotb_stats.QUERY_PREFIXES):
        return True
    if _starts_with_any(text, wotb_stats.CLAN_QUERY_PREFIXES):
        return True
    if _starts_with_any(text, wotb_stats.PLAYER_REFRESH_PREFIXES):
        return True
    if _starts_with_any(text, wotb_stats.PLAYER_FORCE_REFRESH_PREFIXES):
        return True
    if _starts_with_any(text, wotb_stats.COMPARE_REFRESH_PREFIXES):
        return True
    if wotb_stats._looks_like_compare_command(text, context):  # noqa: SLF001
        return True
    if wotb_stats._looks_like_mention_query(text, context):  # noqa: SLF001
        return True
    if wotb_stats._parse_detail_command(text)[0]:  # noqa: SLF001
        return True
    if wotb_stats._parse_player_refresh_command(text):  # noqa: SLF001
        return True
    if wotb_stats._parse_generic_query_command(text):  # noqa: SLF001
        return True
    return False


class WotbQueryPlugin:
    name = 'wotb_query'
    priority = 30

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        legacy_context = context.to_legacy()
        text = str(context.content or '').strip()
        if not _looks_like_query(text, legacy_context):
            return PluginResult.pass_(plugin=self.name, reason='not_wotb_query')
        result = wotb_stats.try_handle(text, legacy_context)
        return PluginResult.from_legacy(result, plugin=self.name)

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        return PluginResult.pass_(plugin=self.name)

    def on_tick(self) -> None:
        return None

    def shutdown(self) -> None:
        return None


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> WotbQueryPlugin:
    return WotbQueryPlugin(config=config, services=services)
