"""Canonical durable AIR task runtime shared by ingress and MCP tools."""
from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

from qq_agent_service.app.air_task_store import AirTaskStore


def default_task_database_path() -> Path:
    root = Path(os.environ.get('QQAGENT_REPO_ROOT') or Path(__file__).resolve().parents[2])
    return root / 'qq_agent_service' / 'state' / 'air_tasks.sqlite3'


class AirTaskRuntime:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_task_database_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        self._db.execute('PRAGMA busy_timeout=10000')
        self._db.execute('PRAGMA journal_mode=WAL')
        self._store = AirTaskStore(self._db)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def submit(
        self,
        task_id: str,
        account: str,
        session_id: str,
        payload: dict[str, Any],
        *,
        activate: bool,
        delivery_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._store.submit(
                task_id, account, session_id, payload,
                delivery_context=delivery_context,
            )
            if activate:
                self._store.activate(task_id, account, session_id)
            status = self._store.status(task_id, account)
            if status is None:
                raise RuntimeError('AIR task disappeared after submission')
            return status

    def activate(self, task_id: str, account: str, session_id: str) -> dict[str, Any]:
        with self._lock:
            self._store.activate(task_id, account, session_id)
            status = self._store.status(task_id, account)
            if status is None:
                raise RuntimeError('AIR task disappeared after activation')
            return status

    def staged(self, account: str, *, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            return self._store.staged(account, limit=limit)

    def claim(self, account: str, owner: str) -> dict[str, Any] | None:
        with self._lock:
            return self._store.claim(account, owner)

    def bind_session(self, task_id: str, account: str, owner: str, backend_session_id: str) -> dict[str, str]:
        with self._lock:
            return self._store.bind_session(task_id, account, owner, backend_session_id)

    def complete(self, task_id: str, account: str, owner: str, reply: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._store.complete(task_id, account, owner, reply)
            status = self._store.status(task_id, account)
            if status is None:
                raise RuntimeError('AIR task disappeared after completion')
            return status

    def result(self, task_id: str, account: str) -> dict[str, Any] | None:
        with self._lock:
            return self._store.result(task_id, account)

    def status(self, task_id: str, account: str) -> dict[str, Any] | None:
        with self._lock:
            return self._store.status(task_id, account)

    def claim_delivery(self, account: str, owner: str) -> dict[str, Any] | None:
        with self._lock:
            return self._store.claim_delivery(account, owner)

    def release_delivery(self, task_id: str, account: str, owner: str, error: str) -> None:
        with self._lock:
            self._store.release_delivery(task_id, account, owner, error)

    def mark_delivered(
        self,
        task_id: str,
        account: str,
        owner: str,
        receipt: dict[str, Any],
    ) -> dict[str, Any]:
        with self._lock:
            self._store.mark_delivered(task_id, account, owner, receipt)
            status = self._store.status(task_id, account)
            if status is None:
                raise RuntimeError('AIR task disappeared after delivery')
            return status


_RUNTIME: AirTaskRuntime | None = None
_RUNTIME_LOCK = threading.Lock()


def get_air_task_runtime() -> AirTaskRuntime:
    global _RUNTIME
    if _RUNTIME is None:
        with _RUNTIME_LOCK:
            if _RUNTIME is None:
                _RUNTIME = AirTaskRuntime()
    return _RUNTIME
