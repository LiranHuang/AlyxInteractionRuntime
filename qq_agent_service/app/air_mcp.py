from __future__ import annotations

import hmac
import os
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from qq_agent_service.app.air_task_runtime import get_air_task_runtime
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


def _active_account_id() -> str:
    account = read_snowluma_account_state()
    active = str(account.get('active_self_id') or '').strip()
    configured = os.environ.get('ALYX_ACCOUNT_ID', '').strip()
    if active and configured and active != configured:
        raise RuntimeError('AIR account identity mismatch')
    account_id = active or configured
    if not account_id:
        raise RuntimeError('AIR account identity is not ready')
    return account_id


def _require_account(account_id: str) -> str:
    requested = str(account_id or '').strip()
    active = _active_account_id()
    if requested != active:
        raise ValueError('AIR account mismatch')
    return active


@mcp.tool(name='air.task.submit')
def task_submit(
    account_id: str,
    session_id: str,
    scene: str,
    user_id: str,
    message_id: str,
    payload: dict[str, Any],
    group_id: str = '',
) -> dict[str, Any]:
    """Idempotently submit one fully routed model task to this AIR instance."""
    account = _require_account(account_id)
    from qq_agent_service.app.framework_bridge import submit_air_model_task

    return submit_air_model_task(
        payload, scene, user_id, group_id, message_id, session_id,
        account_id=account,
    )


@mcp.tool(name='air.task.claim')
def task_claim(account_id: str, adapter_id: str, lease_ms: int = 120_000) -> dict[str, Any]:
    """Claim one prioritized task with a renewable lease and fencing epoch."""
    account = _require_account(account_id)
    return {'task': get_air_task_runtime().claim(account, adapter_id, lease_ms=lease_ms)}


@mcp.tool(name='air.task.heartbeat')
def task_heartbeat(task_id: str, account_id: str, adapter_id: str, claim_epoch: int, lease_ms: int = 120_000) -> dict[str, int]:
    """Renew an active task lease; stale fencing epochs are rejected."""
    account = _require_account(account_id)
    return get_air_task_runtime().heartbeat(task_id, account, adapter_id, claim_epoch, lease_ms=lease_ms)


@mcp.tool(name='air.session.bind')
def session_bind(task_id: str, account_id: str, adapter_id: str, backend_session_id: str, claim_epoch: int) -> dict[str, str]:
    """Bind an AIR session to the backend session used by the claiming adapter."""
    account = _require_account(account_id)
    return get_air_task_runtime().bind_session(task_id, account, adapter_id, backend_session_id, claim_epoch)


@mcp.tool(name='air.session.rebind_archived')
def session_rebind_archived(task_id: str, account_id: str, adapter_id: str, expected_backend_session_id: str, backend_session_id: str, claim_epoch: int) -> dict[str, str]:
    """Atomically replace a claimed task's expected binding; the adapter verifies archival and no prior admission."""
    account = _require_account(account_id)
    return get_air_task_runtime().rebind_archived_session(task_id, account, adapter_id, expected_backend_session_id, backend_session_id, claim_epoch)


@mcp.tool(name='air.task.complete')
def task_complete(task_id: str, account_id: str, adapter_id: str, claim_epoch: int, reply: dict[str, Any]) -> dict[str, Any]:
    """Idempotently return one final backend reply to AIR."""
    account = _require_account(account_id)
    return get_air_task_runtime().complete(task_id, account, adapter_id, claim_epoch, reply)


@mcp.tool(name='air.task.fail')
def task_fail(task_id: str, account_id: str, adapter_id: str, claim_epoch: int, reason: str) -> dict[str, Any]:
    """Terminally release one owned task whose model contract cannot be satisfied."""
    account = _require_account(account_id)
    return get_air_task_runtime().fail(task_id, account, adapter_id, claim_epoch, reason)


@mcp.tool(name='air.task.validate')
def task_validate(task_id: str, account_id: str, adapter_id: str, claim_epoch: int, reply: dict[str, Any]) -> dict[str, Any]:
    """Validate a candidate reply against this task's exact dynamic schema."""
    account = _require_account(account_id)
    return get_air_task_runtime().validate_completion(task_id, account, adapter_id, claim_epoch, reply)


@mcp.tool(name='air.task.result')
def task_result(task_id: str, account_id: str) -> dict[str, Any]:
    """Read the durable result for an AIR-owned task without consuming it."""
    account = _require_account(account_id)
    return {'reply': get_air_task_runtime().result(task_id, account)}


@mcp.tool(name='air.task.status')
def task_status(task_id: str, account_id: str) -> dict[str, Any]:
    """Read durable task state for restart recovery and delivery correlation."""
    account = _require_account(account_id)
    return {'task': get_air_task_runtime().status(task_id, account)}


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
