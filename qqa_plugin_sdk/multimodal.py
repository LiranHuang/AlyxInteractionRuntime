from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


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

    def generate_image(
        self,
        *,
        prompt: str,
        context: dict[str, Any],
        memory: dict[str, Any],
    ) -> str: ...

    def synthesize_voice(
        self,
        *,
        text: str,
        context: dict[str, Any],
    ) -> str: ...
