from __future__ import annotations

from typing import Any

from qqa_core import PluginRuntime
from qqa_plugin_sdk import PluginServices
from qq_agent_service.app.audit_logger import audit


def _audit_plugin_event(event_type: str, payload: dict[str, Any]) -> None:
    audit(event_type, **payload)


_RUNTIME = PluginRuntime(services=PluginServices(logger=_audit_plugin_event))


def reset_plugin_host_for_tests() -> None:
    """Temporary compatibility hook; production callers use qqa_core directly."""
    _RUNTIME.reset()


def route(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    """Temporary compatibility shim for external imports.

    Owner: qqa_core.PluginRuntime. Remove after external import evidence is zero.
    """
    return _RUNTIME.dispatch_legacy(content, context)
