from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

IMAGE_TOOL_SOURCE_LIMIT = 10


@runtime_checkable
class MultimodalService(Protocol):
    """Transport-neutral generation contract used by multimodal plugins."""

    def generate_text(
        self,
        *,
        prompt: str,
        context: dict[str, Any],
        memory: dict[str, Any],
    ) -> str: ...
