from __future__ import annotations

import hmac
import os
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from alyx_interaction_runtime.app.air_task_runtime import get_air_task_runtime
from alyx_interaction_runtime.app.snowluma_account_runtime import read_snowluma_account_state


ASGIApp = Callable[[dict[str, Any], Callable[[], Awaitable[dict[str, Any]]], Callable[[dict[str, Any]], Awaitable[None]]], Awaitable[None]]

mcp = MCPServer(
    "alyx-interaction-runtime",
    version="0.1.0",
    instructions="Canonical AIR bidirectional message, session, and delivery interface for external model adapters.",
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
        "message_contract": "air-message.v1",
        "claim_exclusions": True,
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
    from alyx_interaction_runtime.app.framework_bridge import submit_air_model_task

    return submit_air_model_task(
        payload, scene, user_id, group_id, message_id, session_id,
        account_id=account,
    )


@mcp.tool(name='air.task.claim')
def task_claim(account_id: str, adapter_id: str, lease_ms: int = 120_000) -> dict[str, Any]:
    """Claim one prioritized task with a renewable lease and fencing epoch."""
    account = _require_account(account_id)
    return {'task': get_air_task_runtime().claim(account, adapter_id, lease_ms=lease_ms)}


@mcp.tool(name='air.task.wait_claim')
def task_wait_claim(
    account_id: str,
    adapter_id: str,
    lease_ms: int = 120_000,
    wait_ms: int = 20_000,
) -> dict[str, Any]:
    """Long-poll one task without adding a worker or a second listener."""
    account = _require_account(account_id)
    bounded_wait_ms = max(0, min(int(wait_ms), 30_000))
    return {
        'task': get_air_task_runtime().wait_and_claim(
            account, adapter_id, lease_ms=lease_ms,
            wait_seconds=bounded_wait_ms / 1000,
        )
    }


@mcp.tool(name='air.message.receive')
def message_receive(
    account_id: str,
    adapter_id: str,
    lease_ms: int = 120_000,
    wait_ms: int = 20_000,
    active_task_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Long-poll one AIR message and refresh AIR-owned session bindings."""
    account = _require_account(account_id)
    bounded_wait_ms = max(0, min(int(wait_ms), 30_000))
    return get_air_task_runtime().receive_message(
        account,
        adapter_id,
        lease_ms=lease_ms,
        wait_seconds=bounded_wait_ms / 1000,
        excluded_task_ids=tuple(active_task_ids or ()),
    )


@mcp.tool(name='air.message.send')
def message_send(
    account_id: str,
    adapter_id: str,
    message_id: str,
    session_ref: str,
    backend_session_id: str,
    output: str,
    media: list[dict[str, Any]] | None = None,
    cursor: int = 0,
    reply_to: str = '',
    claim_epoch: int = 0,
    sent_media_calls: list[str] | None = None,
) -> dict[str, Any]:
    """Send a correlated reply or an unsolicited bound-session output to AIR.

    `media` optionally carries validated image bytes as base64 because the
    adapter host filesystem is not shared with this container. AIR stores them
    under its media root and appends MEDIA directives at delivery time.
    """
    account = _require_account(account_id)
    return get_air_task_runtime().send_message(
        account=account,
        owner=adapter_id,
        message_id=message_id,
        session_ref=session_ref,
        backend_session_id=backend_session_id,
        output=output,
        media=media,
        cursor=cursor,
        reply_to=reply_to,
        claim_epoch=claim_epoch,
        sent_media_calls=sent_media_calls,
    )


@mcp.tool(name='air.message.send_media')
def message_send_media(task_id: str, account_id: str, adapter_id: str, claim_epoch: int,
                       call_id: str, media: list[dict[str, Any]]) -> dict[str, Any]:
    """Queue one idempotent media delivery for an active claimed model turn."""
    account = _require_account(account_id)
    return get_air_task_runtime().send_claimed_media(task_id, account, adapter_id, claim_epoch, call_id, media)


@mcp.tool(name='air.message.send_tool')
def message_send_tool(task_id: str, account_id: str, adapter_id: str, claim_epoch: int,
                      call_id: str, tool_kind: str, value: dict[str, Any]) -> dict[str, Any]:
    """Queue one idempotent message or moderation call for the claimed turn."""
    account = _require_account(account_id)
    return get_air_task_runtime().send_claimed_tool(task_id, account, adapter_id, claim_epoch,
                                                    call_id, tool_kind, value)


@mcp.tool(name='air.message.ack')
def message_ack(
    account_id: str,
    adapter_id: str,
    session_ref: str,
    backend_session_id: str,
    cursor: int,
) -> dict[str, Any]:
    """Advance the cursor for an observed backend turn with no AIR output."""
    account = _require_account(account_id)
    return get_air_task_runtime().acknowledge_backend_cursor(
        account=account,
        owner=adapter_id,
        session_ref=session_ref,
        backend_session_id=backend_session_id,
        cursor=cursor,
    )


@mcp.tool(name='air.message.reconcile_cursor')
def message_reconcile_cursor(
    account_id: str,
    adapter_id: str,
    session_ref: str,
    backend_session_id: str,
    expected_cursor: int,
    observed_latest_cursor: int,
) -> dict[str, Any]:
    """CAS-reset a stale cursor after the bound backend event stream restarted."""
    account = _require_account(account_id)
    return get_air_task_runtime().reconcile_backend_cursor(
        account=account,
        owner=adapter_id,
        session_ref=session_ref,
        backend_session_id=backend_session_id,
        expected_cursor=expected_cursor,
        observed_latest_cursor=observed_latest_cursor,
    )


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
def task_complete(task_id: str, account_id: str, adapter_id: str, claim_epoch: int, output: str, media: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Idempotently return raw model text and optional image bytes for canonical AIR parsing."""
    account = _require_account(account_id)
    return get_air_task_runtime().complete(task_id, account, adapter_id, claim_epoch, output, media=media)


@mcp.tool(name='air.task.fail')
def task_fail(task_id: str, account_id: str, adapter_id: str, claim_epoch: int, reason: str) -> dict[str, Any]:
    """Terminally release one owned task whose model contract cannot be satisfied."""
    account = _require_account(account_id)
    return get_air_task_runtime().fail(task_id, account, adapter_id, claim_epoch, reason)


@mcp.tool(name='air.task.validate')
def task_validate(task_id: str, account_id: str, adapter_id: str, claim_epoch: int, output: str) -> dict[str, Any]:
    """Validate raw model text against this task's exact dynamic schema."""
    account = _require_account(account_id)
    return get_air_task_runtime().validate_completion(task_id, account, adapter_id, claim_epoch, output)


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
        max_request_body_size=24 * 1024 * 1024,
        transport_security=security,
    )
    return BearerTokenASGI(app, token)
