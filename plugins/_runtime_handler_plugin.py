from __future__ import annotations

from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices


class RuntimeHandlerPlugin:
    name = 'runtime_handler'
    priority = 0
    title = 'Runtime Handler'
    handler_key = ''
    runtime_module: Any

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        text = str(context.content or '').strip()
        result = self.runtime_module.try_handle(text, context.to_legacy())
        if isinstance(result, dict) and result.get('handled'):
            self._audit_claim(context, text)
            return PluginResult.from_legacy(result, plugin=self.name)
        if isinstance(result, str) and result.strip():
            self._audit_claim(context, text)
            return PluginResult.reply_(result, plugin=self.name, payload={'handled': True, 'reply': result})
        if result:
            self._audit_claim(context, text)
            return PluginResult.from_legacy(result, plugin=self.name)
        return PluginResult.pass_(plugin=self.name, reason=f'not_{self.name}')

    def _audit_claim(self, context: PluginContext, text: str) -> None:
        self.services.audit(
            f'{self.name}_plugin_claimed',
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
        return {
            'name': self.name,
            'title': self.title,
            'description': f'Canonical plugin runtime for {self.title}.',
            'settings': [],
            'actions': [],
            'status': {'handler': self.handler_key, 'state_dir': str(self.services.state_dir or '')},
        }
