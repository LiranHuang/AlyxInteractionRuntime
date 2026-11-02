from __future__ import annotations

from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.title import runtime as title_customization


TITLE_HANDLER_KEY = 'plugins.title.runtime.try_handle'


class TitlePlugin:
    name = 'title'
    priority = 44

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services
        title_customization.configure_framework_bridge(services.framework_bridge())

    def on_message(self, context: PluginContext) -> PluginResult:
        if str(context.extras.get('_alyx_internal_operation') or '') == 'title.product_catalog.v1':
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'products': self.product_catalog()}})
        legacy_context = context.to_legacy()
        text = str(context.content or '').strip()
        if not text:
            return PluginResult.pass_(plugin=self.name, reason='empty')
        result = title_customization.try_handle(text, legacy_context)
        if isinstance(result, dict) and result.get('handled'):
            self._audit_claim(context, text)
            return PluginResult.from_legacy(result, plugin=self.name)
        if isinstance(result, str) and result.strip():
            self._audit_claim(context, text)
            return PluginResult.from_legacy(result, plugin=self.name)
        return PluginResult.pass_(plugin=self.name, reason='not_title_customization')

    def _audit_claim(self, context: PluginContext, text: str) -> None:
        self.services.audit(
            'title_plugin_claimed',
            message_id=context.message_id,
            group_id=context.group_id,
            user_id=context.user_id,
            command=text[:80],
        )

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def product_catalog(self) -> list[dict[str, Any]]:
        return [dict(item) for item in title_customization.TITLE_CARD_PRODUCTS.values()]

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        return PluginResult.pass_(plugin=self.name)

    def on_tick(self) -> None:
        title_customization.check_expirations()

    def shutdown(self) -> None:
        return None

    def admin_schema(self) -> dict[str, Any]:
        scope = self.config.get('scope') or {}
        title_rules = self.config.get('title_rules') or {}
        expiry = self.config.get('expiry') or {}
        return {
            'name': self.name,
            'title': 'Title Customization',
            'description': 'Group title card confirmation, title-setting permission fallback, expiry checks, and title customization controls.',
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
                    'key': 'title_rules.max_chars',
                    'type': 'number',
                    'label': 'Max title characters',
                    'default': int(title_rules.get('max_chars') or title_customization.MAX_TITLE_CHARS),
                },
                {
                    'key': 'expiry.check_interval_seconds',
                    'type': 'number',
                    'label': 'Expiry check interval seconds',
                    'default': int(expiry.get('check_interval_seconds') or title_customization.EXPIRE_CHECK_INTERVAL_SECONDS),
                },
            ],
            'actions': [
                {'key': 'inspect_title_state', 'label': 'Inspect title state', 'danger': False},
                {'key': 'run_title_expiry_check', 'label': 'Run expiry check', 'danger': False},
                {'key': 'clear_expired_title_records', 'label': 'Clear expired records', 'danger': True},
            ],
            'status': {
                'handler': TITLE_HANDLER_KEY,
                'state_dir': str(self.services.state_dir or ''),
                'max_chars': int(title_rules.get('max_chars') or title_customization.MAX_TITLE_CHARS),
                'expiry_check_interval_seconds': int(expiry.get('check_interval_seconds') or title_customization.EXPIRE_CHECK_INTERVAL_SECONDS),
            },
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> TitlePlugin:
    return TitlePlugin(config=config, services=services)
