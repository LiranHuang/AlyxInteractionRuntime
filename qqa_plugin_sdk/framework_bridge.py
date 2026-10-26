from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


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

    def audit(self, event_type: str, **payload: Any) -> None:
        self.audit_event(event_type, dict(payload))
