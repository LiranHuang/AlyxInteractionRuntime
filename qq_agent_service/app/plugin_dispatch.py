from __future__ import annotations

from typing import Any, Callable

from qqa_core import PluginRuntime
from qqa_plugin_sdk import PluginServices

from qq_agent_service.app.audit_logger import audit as plugin_audit
from qq_agent_service.app.multimodal_service_adapter import build_multimodal_service
from qq_agent_service.app.plugin_service_adapters import EconomyServiceAdapter, MemoryServiceAdapter


def _audit_plugin_event(event_type: str, payload: dict[str, Any]) -> None:
    plugin_audit(event_type, **payload)


_PLUGIN_RUNTIME = PluginRuntime(services=PluginServices(
    logger=_audit_plugin_event,
    economy=EconomyServiceAdapter(),
    memory=MemoryServiceAdapter(),
    multimodal=build_multimodal_service(),
))


def plugin_runtime() -> PluginRuntime:
    """Return the one framework-neutral runtime instance for this process."""
    return _PLUGIN_RUNTIME


def dispatch_named_plugin_legacy(
    name: str,
    content: str,
    context: dict[str, Any] | None = None,
) -> str | dict[str, Any] | None:
    return _PLUGIN_RUNTIME.dispatch_named_legacy(name, content, context)


def request_plugin_decision(
    plugin: str,
    operation: str,
    payload: dict[str, Any],
    *,
    dispatch: Callable[[str, str, dict[str, Any] | None], str | dict[str, Any] | None] | None = None,
) -> dict[str, Any] | None:
    """Invoke exactly one named internal operation and return a copied decision.

    Missing, PASS, and malformed routes deliberately collapse to ``None``.  The
    target plugin owns receipt validation; dispatch failures retain their native
    exception semantics for the caller to handle.
    """
    target_dispatch = dispatch or dispatch_named_plugin_legacy
    routed = target_dispatch(plugin, '', {
        '_qqa_internal_operation': str(operation),
        '_qqa_internal_payload': dict(payload),
    })
    if not isinstance(routed, dict):
        return None
    decision = routed.get('decision')
    return dict(decision) if isinstance(decision, dict) else None


def emit_plugin_event(event_type: str, payload: dict[str, Any]):
    """Broadcast a framework-neutral event and return listener outcomes."""
    return _PLUGIN_RUNTIME.emit_event({'event_type': str(event_type), 'payload': dict(payload)})
