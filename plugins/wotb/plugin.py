from __future__ import annotations

from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.wotb import runtime as wotb_runtime


WOTB_HANDLER_KEY = 'plugins.wotb.runtime.try_handle'
_WOTB_CACHE_TTL_DEFAULT = int(wotb_runtime.CACHE_TTL_SECONDS)


def _starts_with_any(text: str, prefixes: tuple[str, ...]) -> bool:
    return any(text.startswith(prefix) for prefix in prefixes)


def _looks_like_wotb(text: str, context: dict[str, Any]) -> bool:
    if not text:
        return False
    return bool(wotb_runtime._looks_like_wotb_command(text, context))  # noqa: SLF001


class WotbPlugin:
    name = 'wotb'
    priority = 30

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        self._apply_runtime_config()

    def setup(self, services: PluginServices) -> None:
        self.services = services
        self._apply_runtime_config()

    def _apply_runtime_config(self) -> None:
        raw_provider = str(self.config.get('query_provider') or 'api_only')
        provider = {
            'frontend_then_blitzstars': 'api_plus_frontend',
            'frontend_only': 'api_plus_frontend',
            'blitzstars_only': 'api_only',
        }.get(raw_provider, raw_provider)
        if provider not in {'api_only', 'api_plus_frontend'}:
            provider = 'api_only'
        wotb_runtime.QUERY_PROVIDER = provider
        try:
            ttl = int(self.config.get('player_cache_ttl_seconds') or _WOTB_CACHE_TTL_DEFAULT)
        except (TypeError, ValueError):
            ttl = _WOTB_CACHE_TTL_DEFAULT
        wotb_runtime.CACHE_TTL_SECONDS = max(60, ttl)

    @staticmethod
    def _binding_health() -> dict[str, int]:
        try:
            bindings = wotb_runtime._load_bindings()  # noqa: SLF001
        except Exception:
            return {'scopes': 0, 'bindings': 0}
        scopes = [bucket for bucket in bindings.values() if isinstance(bucket, dict)] if isinstance(bindings, dict) else []
        return {'scopes': len(scopes), 'bindings': sum(len(bucket) for bucket in scopes)}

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
        result = wotb_runtime.try_handle(text, legacy_context)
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
            'page': {
                'featured': True,
                'order': 10,
                'icon': '◎',
                'nav_label': 'WOTB',
                'eyebrow': 'WOTB OPERATIONS',
            },
            'settings': [
                {
                    'key': 'query_provider',
                    'type': 'select',
                    'label': 'Query provider',
                    'options': ['api_only', 'api_plus_frontend'],
                    'default': str(wotb_runtime.QUERY_PROVIDER),
                },
                {
                    'key': 'player_cache_ttl_seconds',
                    'type': 'number',
                    'label': 'Player cache TTL seconds',
                    'min': 60,
                    'default': int(self.config.get('player_cache_ttl_seconds') or _WOTB_CACHE_TTL_DEFAULT),
                },
            ],
            'actions': [
                {'key': 'inspect_binding_health', 'label': '检查绑定健康度', 'danger': False},
            ],
            'status': {
                'handler': WOTB_HANDLER_KEY,
                'state_dir': str(self.services.state_dir or ''),
                'query_provider': str(wotb_runtime.QUERY_PROVIDER),
                'player_cache_ttl_seconds': int(wotb_runtime.CACHE_TTL_SECONDS),
                **self._binding_health(),
            },
        }

    def admin_action(self, action: str) -> dict[str, int]:
        if action != 'inspect_binding_health':
            raise ValueError('unknown_action')
        return self._binding_health()


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> WotbPlugin:
    return WotbPlugin(config=config, services=services)
