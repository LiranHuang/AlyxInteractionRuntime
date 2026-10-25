from __future__ import annotations

from typing import Any
from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.proactive import runtime as proactive_runtime


class ProactivePlugin:
    """Canonical owner for proactive scheduling and maintenance lifecycle."""

    name = 'proactive'
    priority = 59

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services
        proactive_runtime.configure(self.config)

    def on_message(self, context: PluginContext) -> PluginResult:
        return PluginResult.pass_(plugin=self.name, reason='lifecycle_only')

    def start(self) -> None:
        proactive_runtime.start()

    def stop(self, timeout_seconds: float = 3.0) -> None:
        proactive_runtime.stop(timeout_seconds=timeout_seconds)

    def record_group_batch_message(self, **kwargs: Any) -> dict[str, Any]:
        return proactive_runtime.record_group_batch_message(**kwargs)

    def record_inbound_activity(self, **kwargs: Any) -> None:
        proactive_runtime.record_inbound_activity(**kwargs)

    def evaluate_memory_build_trigger(self, payload: dict[str, Any]) -> dict[str, Any]:
        return proactive_runtime.evaluate_memory_build_trigger(payload)


def create_plugin(config=None, services=None):
    return ProactivePlugin(config=config, services=services)
