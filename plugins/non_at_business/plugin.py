from __future__ import annotations

from typing import Any
from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices


NON_AT_BUSINESS_HANDLE_OPERATION = 'non_at_business.handle_non_at.v1'
NON_AT_BUSINESS_INGRESS_OPERATION = 'non_at_business.orchestrate_ingress.v1'


class NonAtBusinessPlugin:
    """Canonical owner for the observed non-at business lane."""

    name = 'non_at_business'
    priority = 58

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_qqa_internal_operation') or '')
        payload = context.extras.get('_qqa_internal_payload')
        payload = payload if isinstance(payload, dict) else {}
        if operation == NON_AT_BUSINESS_INGRESS_OPERATION:
            try:
                from plugins.non_at_business.runtime import orchestrate_ingress
                result = orchestrate_ingress(
                    str(payload.get('content') or context.content or ''),
                    context.to_legacy(),
                    chat_gate_enabled=payload.get('chat_gate_enabled') is True,
                )
            except Exception as exc:
                self.services.audit('non_at_business_ingress_orchestration_failed', error_type=exc.__class__.__name__)
                return PluginResult.pass_(plugin=self.name, reason='non_at_business_ingress_orchestration_failed')
            if not (isinstance(result, dict) and result.get('kind') in {'priority', 'gate', 'local'} and isinstance(result.get('result'), dict) and result['result'].get('handled') is True):
                return PluginResult.pass_(plugin=self.name, reason='non_at_business_ingress_unhandled')
            return PluginResult.reply_('', plugin=self.name, payload={
                'non_at_business_operation': operation,
                'decision': {'outcome': 'handled', 'kind': str(result['kind']), 'result': dict(result['result'])},
            })
        if operation == NON_AT_BUSINESS_HANDLE_OPERATION:
            try:
                result = self.handle_non_at(context.content, context.to_legacy())
            except Exception as exc:
                self.services.audit('non_at_business_handle_failed', error_type=exc.__class__.__name__)
                return PluginResult.pass_(plugin=self.name, reason='non_at_business_handle_failed')
            if not isinstance(result, dict):
                return PluginResult.pass_(plugin=self.name, reason='non_at_business_not_handled')
            return PluginResult.reply_('', plugin=self.name, payload={
                'non_at_business_operation': operation,
                'decision': {'result': dict(result)},
            })
        return PluginResult.pass_(plugin=self.name, reason='dedicated_non_at_lane')

    def handle_non_at(self, content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Run the plugin-owned ordered non-@ command lane.

        The framework supplies its configured named-dispatch callback in the
        legacy context.  This module owns the selector; it never imports or
        constructs another plugin runtime itself.
        """
        from plugins.non_at_business.runtime import route

        return route(content, context)


def create_plugin(config=None, services=None):
    return NonAtBusinessPlugin(config=config, services=services)
