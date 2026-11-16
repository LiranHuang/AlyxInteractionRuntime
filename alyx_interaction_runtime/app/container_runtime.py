from __future__ import annotations

import asyncio
import contextlib
import os
import socket
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

import uvicorn
from starlette.applications import Starlette

from app.main import app as ingress_app, deliver_completed_air_task, replay_pending_inbound
from alyx_interaction_runtime.app.air_mcp import build_mcp_app, mcp
from alyx_interaction_runtime.app.air_outbound_runtime import run_air_outbound_delivery
from alyx_interaction_runtime.app.snowluma_account_lifecycle import run_account_lifecycle
from alyx_interaction_runtime.app.inbound_recovery import run_pending_inbound


ASGIApp = Callable[[dict[str, Any], Callable[[], Awaitable[dict[str, Any]]], Callable[[dict[str, Any]], Awaitable[None]]], Awaitable[None]]


def _port(name: str, default: int) -> int:
    value = int(os.environ.get(name, default))
    if not 1 <= value <= 65535:
        raise RuntimeError(f"{name} must be a valid TCP port")
    return value


INGRESS_PORT = _port("ALYX_INGRESS_PORT", 18910)
MCP_PORT = _port("ALYX_MCP_PORT", 18911)
if INGRESS_PORT == MCP_PORT:
    raise RuntimeError("ALYX_INGRESS_PORT and ALYX_MCP_PORT must differ")

mcp_app = build_mcp_app()


@asynccontextmanager
async def _runtime_lifespan(_: Starlette):
    stop = asyncio.Event()
    account_task: asyncio.Task[None] | None = None
    outbound_task: asyncio.Task[None] | None = None
    media_task: asyncio.Task[None] | None = None
    pending_task: asyncio.Task[None] | None = None
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(ingress_app.router.lifespan_context(ingress_app))
        await stack.enter_async_context(mcp.session_manager.run())
        account_task = asyncio.create_task(run_account_lifecycle(stop), name="snowluma-account-lifecycle")
        pending_task = asyncio.create_task(run_pending_inbound(stop, replay_pending_inbound), name='air-inbound-recovery')
        outbound_task = asyncio.create_task(
            run_air_outbound_delivery(stop, deliver_completed_air_task, lane='regular'),
            name="air-outbound-delivery",
        )
        media_task = asyncio.create_task(
            run_air_outbound_delivery(stop, deliver_completed_air_task, lane='media', delivery_owner='air-outbound-media'),
            name='air-outbound-media',
        )
        try:
            yield
        finally:
            stop.set()
            if pending_task is not None:
                try:
                    await asyncio.wait_for(pending_task, timeout=60)
                except TimeoutError:
                    print('inbound recovery shutdown timed out; durable pending entries retained', flush=True)
            if account_task is not None:
                account_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await account_task
            if outbound_task is not None:
                outbound_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await outbound_task
            if media_task is not None:
                media_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await media_task


_lifespan_app = Starlette(lifespan=_runtime_lifespan)


class PortDispatchApp:
    def __init__(self, ingress: ASGIApp, backend: ASGIApp) -> None:
        self._ingress = ingress
        self._backend = backend

    async def __call__(self, scope: dict[str, Any], receive: Callable[[], Awaitable[dict[str, Any]]], send: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
        if scope.get("type") == "lifespan":
            await _lifespan_app(scope, receive, send)
            return
        server = scope.get("server") or ("", 0)
        port = int(server[1] or 0)
        if port == INGRESS_PORT:
            await self._ingress(scope, receive, send)
            return
        if port == MCP_PORT:
            await self._backend(scope, receive, send)
            return
        await send({"type": "http.response.start", "status": 404, "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
        await send({"type": "http.response.body", "body": b"unknown AIR listener"})


app = PortDispatchApp(ingress_app, mcp_app)


def _listener(host: str, port: int) -> socket.socket:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((host, port))
    listener.listen(socket.SOMAXCONN)
    listener.set_inheritable(True)
    return listener


def main() -> None:
    host = os.environ.get("ALYX_LISTEN_HOST", "0.0.0.0").strip() or "0.0.0.0"
    listeners = [_listener(host, INGRESS_PORT), _listener(host, MCP_PORT)]
    config = uvicorn.Config(app, log_level=os.environ.get("ALYX_LOG_LEVEL", "info"), lifespan="on")
    try:
        uvicorn.Server(config).run(sockets=listeners)
    finally:
        for listener in listeners:
            listener.close()


if __name__ == "__main__":
    main()
