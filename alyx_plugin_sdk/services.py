from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .economy import EconomyService
from .framework_bridge import FrameworkBridge
from .memory import MemoryService
from .multimodal import MultimodalService
from .profile import ProfileService


@dataclass(slots=True)
class PluginServices:
    """Runtime services exposed to plugins through a narrow boundary."""

    config: dict[str, Any] = field(default_factory=dict)
    state_dir: Path | None = None
    logger: Callable[[str, dict[str, Any]], None] | None = None
    framework: FrameworkBridge | None = None
    transport: Any = None
    backend: Any = None
    storage: Any = None
    scheduler: Any = None
    media: Any = None
    economy: EconomyService | None = None
    memory: MemoryService | None = None
    profile: ProfileService | None = None
    multimodal: MultimodalService | None = None
    qqma_prompt_fragment_collector: Callable[[dict[str, Any]], list[dict[str, Any]]] | None = None
    non_at_handler_selector: Callable[[str, dict[str, Any]], dict[str, Any] | None] | None = None
    service_lookup: Callable[[str], Any | None] | None = None

    def audit(self, event_type: str, **payload: Any) -> None:
        if self.logger is not None:
            self.logger(event_type, payload)

    def economy_service(self) -> EconomyService:
        """Resolve the one configured economy provider.

        A legacy explicit provider is retained for isolated embeddings and
        tests.  Normal plugin-runtime composition deliberately resolves the
        economy plugin through the host service registry, so the framework
        never needs to own or import economy-domain implementation code.
        """
        if self.economy is not None:
            return self.economy
        if self.service_lookup is None:
            raise RuntimeError('economy service is not configured')
        service = self.plugin_service('economy')
        if not isinstance(service, EconomyService):
            raise RuntimeError('economy_plugin_service_invalid')
        return service

    def framework_bridge(self) -> FrameworkBridge:
        if self.framework is None:
            raise RuntimeError('framework bridge is not configured')
        return self.framework

    def memory_service(self) -> MemoryService:
        """Resolve the memory plugin's typed service without importing its implementation."""
        service = self.optional_memory_service()
        if service is None:
            raise RuntimeError('plugin service is not configured: memory')
        return service

    def optional_memory_service(self) -> MemoryService | None:
        """Return None only when no Memory provider is configured or enabled."""
        if self.memory is not None:
            return self.memory
        if self.service_lookup is None:
            return None
        service = self.service_lookup('memory')
        if service is None:
            return None
        if not isinstance(service, MemoryService):
            raise RuntimeError('memory_plugin_service_invalid')
        return service

    def profile_service(self) -> ProfileService:
        if self.profile is None:
            raise RuntimeError('profile service is not configured')
        return self.profile

    def multimodal_service(self) -> MultimodalService:
        if self.multimodal is None:
            raise RuntimeError('multimodal service is not configured')
        return self.multimodal

    def plugin_service(self, name: str) -> Any:
        """Resolve a service owned by another enabled AIR plugin."""
        if self.service_lookup is None:
            raise RuntimeError('plugin service lookup is not configured')
        service = self.service_lookup(str(name or '').strip())
        if service is None:
            raise RuntimeError(f'plugin service is not configured: {name}')
        return service

    def dispatch_non_at_handlers(self, content: str, context: dict[str, Any]) -> dict[str, Any] | None:
        """Run the host-owned, manifest-configured local command selector."""
        if self.non_at_handler_selector is None:
            raise RuntimeError('non-at handler selector is not configured')
        result = self.non_at_handler_selector(str(content or ''), dict(context or {}))
        return dict(result) if isinstance(result, dict) else None
