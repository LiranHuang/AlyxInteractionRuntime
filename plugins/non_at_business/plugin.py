from __future__ import annotations

from typing import Any
from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices


NON_AT_BUSINESS_HANDLE_OPERATION = 'non_at_business.handle_non_at.v1'
NON_AT_BUSINESS_ADMITTED_INGRESS_OPERATION = 'non_at_business.admitted_ingress.v1'


class NonAtBusinessPlugin:
    """Canonical owner for the observed non-at business lane."""

    name = 'non_at_business'
    priority = 58

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def _legacy_context(self, context: PluginContext) -> dict[str, Any]:
        legacy = context.to_legacy()
        try:
            legacy['_framework_audit'] = self.services.framework_bridge().audit
        except RuntimeError:
            # Direct selector use remains valid without a configured host; the
            # runtime treats missing audit delivery as a best-effort no-op.
            pass
        return legacy

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_alyx_internal_operation') or '')
        payload = context.extras.get('_alyx_internal_payload')
        payload = payload if isinstance(payload, dict) else {}
        if operation == NON_AT_BUSINESS_ADMITTED_INGRESS_OPERATION:
            try:
                from plugins.non_at_business.runtime import orchestrate_ingress
                legacy_context = self._legacy_context(context)
                result = orchestrate_ingress(
                    str(payload.get('content') or context.content or ''),
                    legacy_context,
                    selector=self.services.dispatch_non_at_handlers,
                )
            except Exception as exc:
                self.services.audit('non_at_business_ingress_orchestration_failed', error_type=exc.__class__.__name__)
                return PluginResult.pass_(plugin=self.name, reason='non_at_business_ingress_orchestration_failed')
            if not (isinstance(result, dict) and result.get('kind') in {'priority', 'gate', 'local'} and isinstance(result.get('result'), dict) and result['result'].get('handled') is True):
                return PluginResult.pass_(plugin=self.name, reason='non_at_business_ingress_unhandled')
            kind = str(result['kind'])
            local = dict(result['result'])
            reply = local.get('reply')
            if not isinstance(reply, str):
                return PluginResult.pass_(plugin=self.name, reason='non_at_business_ingress_reply_invalid')
            source = str(local.get('source') or (f'non_at_{kind}' if kind in {'priority', 'gate'} else 'non_at_group_command')).strip()
            if kind in {'priority', 'gate'}:
                delivery = {'mode': 'group_text', 'source': source}
            else:
                delivery = {
                    'mode': 'group_reply',
                    'source': source,
                    'media_first': local.get('media_first') is True,
                }
            audit_events = local.get('audit_events')
            decision = {
                'outcome': 'handled',
                'reply': reply,
                'delivery': delivery,
            }
            if isinstance(audit_events, list) and all(isinstance(event, dict) for event in audit_events):
                decision['audit_events'] = [dict(event) for event in audit_events]
            return PluginResult.reply_('', plugin=self.name, payload={
                'decision': decision,
            })
        if operation == NON_AT_BUSINESS_HANDLE_OPERATION:
            try:
                result = self.handle_non_at(context.content, self._legacy_context(context))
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

        return route(content, context, selector=self.services.dispatch_non_at_handlers)


def create_plugin(config=None, services=None):
    return NonAtBusinessPlugin(config=config, services=services)
