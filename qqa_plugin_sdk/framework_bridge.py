from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol


class InboundImageSourcePreparer(Protocol):
    def __call__(self, media: dict | None, message_segments: list[dict] | None, message_id: str, *, image_context: str = 'current_user_message') -> tuple[list[dict], list[dict]]: ...


@dataclass(frozen=True, slots=True)
class FrameworkBridge:
    """Typed, fail-closed framework capabilities made available to plugins."""

    feature_config: Callable[[str], dict[str, Any]]
    project_root: Path
    service_root: Path
    session_key: Callable[[str], str]
    audit_event: Callable[[str, dict[str, Any]], None]
    preview_text: Callable[[str, int], str]
    safe_group_id: Callable[[str], str]
    worker_post_json: Callable[[str, dict[str, Any], int, str], dict[str, Any]]
    send_group_text: Callable[..., dict[str, Any]]
    mark_group_essence: Callable[[str], dict[str, Any]]
    inbound_image_source_preparer: InboundImageSourcePreparer | None = None

    def audit(self, event_type: str, **payload: Any) -> None:
        self.audit_event(event_type, dict(payload))

    def prepare_inbound_image_sources(self, media: dict | None, message_segments: list[dict] | None, message_id: str, *, image_context: str = 'current_user_message') -> tuple[list[dict], list[dict]]:
        if self.inbound_image_source_preparer is None:
            raise RuntimeError('inbound image source preparer is not configured')
        return self.inbound_image_source_preparer(media, message_segments, message_id, image_context=image_context)
