from __future__ import annotations

import hmac
import os
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from qq_agent_service.app.snowluma_account_runtime import read_snowluma_account_state


ASGIApp = Callable[[dict[str, Any], Callable[[], Awaitable[dict[str, Any]]], Callable[[dict[str, Any]], Awaitable[None]]], Awaitable[None]]

mcp = MCPServer(
    "alyx-interaction-runtime",
    version="0.1.0",
    instructions="Canonical AIR task, session, and reply interface for external model adapters.",
)


@mcp.tool(name="air.runtime_status")
def runtime_status() -> dict[str, Any]:
    """Return non-secret identity and readiness for this AIR instance."""
    account = read_snowluma_account_state()
    return {
        "service": "alyx-interaction-runtime",
        "instance": os.environ.get("ALYX_INSTANCE", "").strip(),
        "account_id": str(account.get("active_self_id") or ""),
        "account_ready": bool(account.get("api_ready")),
        "account_generation": int(account.get("generation") or 0),
        "mcp_contract": "air-mcp.v1",
    }


class BearerTokenASGI:
    def __init__(self, app: ASGIApp, token: str) -> None:
        self._app = app
        self._expected = f"Bearer {token}".encode("utf-8")

    async def __call__(self, scope: dict[str, Any], receive: Callable[[], Awaitable[dict[str, Any]]], send: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return
        headers = {bytes(key).lower(): bytes(value) for key, value in scope.get("headers", [])}
        supplied = headers.get(b"authorization", b"")
        if not hmac.compare_digest(supplied, self._expected):
            await send({
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"text/plain; charset=utf-8"),
                    (b"www-authenticate", b"Bearer"),
                ],
            })
            await send({"type": "http.response.body", "body": b"AIR MCP authorization required"})
            return
        await self._app(scope, receive, send)


def _csv_env(name: str, default: tuple[str, ...]) -> list[str]:
    raw = os.environ.get(name, "")
    values = [item.strip() for item in raw.split(",") if item.strip()]
    return values or list(default)


def build_mcp_app() -> ASGIApp:
    token = os.environ.get("ALYX_MCP_TOKEN", "").strip()
    if len(token) < 24:
        raise RuntimeError("ALYX_MCP_TOKEN must contain at least 24 characters")
    security = TransportSecuritySettings(
        allowed_hosts=_csv_env(
            "ALYX_MCP_ALLOWED_HOSTS",
            ("127.0.0.1:*", "localhost:*", "[::1]:*"),
        ),
        allowed_origins=_csv_env(
            "ALYX_MCP_ALLOWED_ORIGINS",
            ("http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"),
        ),
    )
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        max_request_body_size=1024 * 1024,
        transport_security=security,
    )
    return BearerTokenASGI(app, token)
