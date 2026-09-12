from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from .context import PluginContext
from .result import PluginResult
from .services import PluginServices


@runtime_checkable
class QQAPlugin(Protocol):
    name: str
    priority: int

    def setup(self, services: PluginServices) -> None: ...
    def on_message(self, context: PluginContext) -> PluginResult: ...
    def on_command(self, context: PluginContext) -> PluginResult: ...
    def on_event(self, event: dict[str, Any]) -> PluginResult: ...
    def on_tick(self) -> None: ...
    def shutdown(self) -> None: ...
