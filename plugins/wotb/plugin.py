from __future__ import annotations

from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from qq_agent_service.skills import wotb_stats


WOTB_HANDLER_KEY = 'qq_agent_service.skills.wotb_stats.try_handle'


def _starts_with_any(text: str, prefixes: tuple[str, ...]) -> bool:
    return any(text.startswith(prefix) for prefix in prefixes)


def _looks_like_wotb(text: str, context: dict[str, Any]) -> bool:
    if not text:
        return False
    # Reuse the current mature classifier during the first unified-plugin stage.
    # This keeps query, binding, pending choice, and identity commands behind one boundary.
    return bool(wotb_stats._looks_like_wotb_command(text, context))  # noqa: SLF001


class WotbPlugin:
    name = 'wotb'
    priority = 30

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        legacy_context = context.to_legacy()
        text = str(context.content or '').strip()
        if not _looks_like_wotb(text, legacy_context):
            return PluginResult.pass_(plugin=self.name, reason='not_wotb')
        self.services.audit(
            'wotb_plugin_claimed',
            message_id=context.message_id,
            group_id=context.group_id,
            user_id=context.user_id,
            command=text[:80],
        )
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

    def admin_schema(self) -> dict[str, Any]:
        return {
            'name': self.name,
            'title': 'WOTB',
            'description': 'World of Tanks Blitz query, binding, and identity-gate management.',
            'settings': [
                {
                    'key': 'query_provider',
                    'type': 'select',
                    'label': 'Query provider',
                    'options': ['frontend_then_blitzstars', 'blitzstars_only', 'frontend_only'],
                    'default': self.config.get('query_provider', 'frontend_then_blitzstars'),
                },
                {
                    'key': 'player_cache_ttl_seconds',
                    'type': 'number',
                    'label': 'Player cache TTL seconds',
                    'min': 60,
                    'default': int(self.config.get('player_cache_ttl_seconds') or 21600),
                },
                {
                    'key': 'identity_cache_ttl_seconds',
                    'type': 'number',
                    'label': 'Identity cache TTL seconds',
                    'min': 60,
                    'default': int(self.config.get('identity_cache_ttl_seconds') or 86400),
                },
                {
                    'key': 'bound_account_fast_path',
                    'type': 'boolean',
                    'label': 'Allow bound-account fast path',
                    'default': bool(self.config.get('bound_account_fast_path', True)),
                },
            ],
            'actions': [
                {'key': 'refresh_identity_index', 'label': 'Refresh group identity index', 'danger': False},
                {'key': 'inspect_binding', 'label': 'Inspect user binding', 'danger': False},
                {'key': 'repair_binding', 'label': 'Repair user binding', 'danger': True},
            ],
            'status': {
                'handler': WOTB_HANDLER_KEY,
                'state_dir': str(self.services.state_dir or ''),
                'bound_account_fast_path': bool(self.config.get('bound_account_fast_path', True)),
            },
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> WotbPlugin:
    return WotbPlugin(config=config, services=services)
