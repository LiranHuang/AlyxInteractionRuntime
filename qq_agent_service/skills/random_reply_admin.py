from __future__ import annotations

from typing import Any

from qq_agent_service.app.random_reply import handle_admin_command


def try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    return handle_admin_command(content, context or {})
