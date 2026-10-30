"""Canonical durable AIR task runtime shared by ingress and MCP tools."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from qq_agent_service.app.air_model_request import build_model_request, validate_model_response
from qq_agent_service.app.air_task_store import AirTaskStore


def configured_model_output_fields() -> list[dict[str, Any]]:
    from qq_agent_service.app.plugin_dispatch import declared_qqma_model_output_fields
    return declared_qqma_model_output_fields()


def default_task_database_path() -> Path:
    configured = str(os.environ.get('ALYX_TASK_DB_PATH') or '').strip()
    if configured:
        return Path(configured)
    root = Path(os.environ.get('QQAGENT_REPO_ROOT') or Path(__file__).resolve().parents[2])
    return root / 'qq_agent_service' / 'state' / 'air_tasks.sqlite3'


class AirTaskRuntime:
    def __init__(
        self,
        path: str | Path | None = None,
        *,
        model_output_fields_provider: Callable[[], list[dict[str, Any]]] | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else default_task_database_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        self._db.execute('PRAGMA busy_timeout=10000')
        self._db.execute('PRAGMA journal_mode=WAL')
        self._store = AirTaskStore(self._db)
        self._model_output_fields_provider = model_output_fields_provider or configured_model_output_fields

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

    def claim(self, account: str, owner: str, *, lease_ms: int = 120_000, max_attempts: int = 3) -> dict[str, Any] | None:
        with self._lock:
            return self._store.claim(account, owner, lease_ms=lease_ms, max_attempts=max_attempts)

    def heartbeat(self, task_id: str, account: str, owner: str, claim_epoch: int, *, lease_ms: int = 120_000) -> dict[str, int]:
        with self._lock:
            return self._store.heartbeat(task_id, account, owner, claim_epoch, lease_ms=lease_ms)

    def bind_session(self, task_id: str, account: str, owner: str, backend_session_id: str, claim_epoch: int) -> dict[str, str]:
        with self._lock:
            return self._store.bind_session(task_id, account, owner, backend_session_id, claim_epoch)

    def rebind_archived_session(self, task_id: str, account: str, owner: str, expected_backend_session_id: str, backend_session_id: str, claim_epoch: int) -> dict[str, str]:
        with self._lock:
            return self._store.rebind_archived_session(task_id, account, owner, expected_backend_session_id, backend_session_id, claim_epoch)

    def resolve_conversation(self, account: str, conversation_id: str) -> dict[str, Any]:
        with self._lock:
            return self._store.resolve_conversation(account, conversation_id)

    def rotate_conversation(self, account: str, conversation_id: str) -> dict[str, Any]:
        with self._lock:
            return self._store.rotate_conversation(account, conversation_id)

    def reset_conversation(self, account: str, conversation_id: str) -> dict[str, Any]:
        with self._lock:
            return self._store.reset_conversation(account, conversation_id)

    def stop_conversation(self, account: str, conversation_id: str) -> dict[str, Any]:
        with self._lock:
            return self._store.stop_conversation(account, conversation_id)

    def set_conversation_model(self, account: str, conversation_id: str, model_id: str) -> dict[str, Any]:
        with self._lock:
            return self._store.set_conversation_model(account, conversation_id, model_id)

    def conversation_status(self, account: str, conversation_id: str) -> dict[str, Any]:
        with self._lock:
            return self._store.conversation_status(account, conversation_id)

    def complete(self, task_id: str, account: str, owner: str, claim_epoch: int, reply: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            response_contract = self._store.completion_response_contract(task_id, account, owner, claim_epoch)
            validate_model_response(reply, response_contract)
            self._store.complete(task_id, account, owner, claim_epoch, reply)
            status = self._store.status(task_id, account)
            if status is None:
                raise RuntimeError('AIR task disappeared after completion')
            return status

    def fail(self, task_id: str, account: str, owner: str, claim_epoch: int, reason: str) -> dict[str, Any]:
        with self._lock:
            self._store.fail(task_id, account, owner, claim_epoch, reason)
            status = self._store.status(task_id, account)
            if status is None:
                raise RuntimeError('AIR task disappeared after failure')
            return status

    def validate_completion(self, task_id: str, account: str, owner: str, claim_epoch: int, reply: dict[str, Any]) -> dict[str, Any]:
        """Validate against the immutable task schema without changing task state."""
        with self._lock:
            response_contract = self._store.completion_response_contract(task_id, account, owner, claim_epoch)
            try:
                validate_model_response(reply, response_contract)
            except ValueError:
                return {'valid': False, 'reason': 'model_response_contract_mismatch'}
            return {'valid': True, 'reason': ''}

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

    def prepare_delivery(
        self,
        task_id: str,
        account: str,
        owner: str,
        delivery: dict[str, Any],
    ) -> dict[str, Any]:
        with self._lock:
            return self._store.prepare_delivery(task_id, account, owner, delivery)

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

    def submit_model_task(
        self,
        payload: dict[str, Any],
        delivery_context: dict[str, Any],
    ) -> dict[str, Any]:
        """Create the one durable AIR-owned task represented by a routed turn."""
        if not isinstance(payload, dict) or not isinstance(delivery_context, dict):
            raise ValueError('invalid AIR model task')
        adapter_payload = dict(payload)
        session_id = str(adapter_payload.pop('_air_session_id', '') or '').strip()
        adapter_payload.pop('_air_delivery_context', None)
        ingress = adapter_payload.get('_openclaw_ingress')
        ingress = ingress if isinstance(ingress, dict) else {}
        account = str(ingress.get('account_id') or '').strip()
        message_id = str(adapter_payload.get('message_id') or adapter_payload.get('_trace_id') or '').strip()
        if not account or not session_id or not message_id:
            raise ValueError('AIR task identity is incomplete')
        adapter_payload['model_request'] = build_model_request(
            adapter_payload,
            plugin_output_fields=self._model_output_fields_provider(),
        )
        digest = hashlib.sha256(
            f'{account}\0{session_id}\0{message_id}'.encode('utf-8'),
        ).hexdigest()
        task_id = f'air-{digest[:48]}'
        status = self.submit(
            task_id, account, session_id, adapter_payload,
            activate=True, delivery_context=delivery_context,
        )
        return {
            'task_id': task_id, 'session_id': session_id,
            'account_id': account, 'status': status,
        }


_RUNTIME: AirTaskRuntime | None = None
_RUNTIME_LOCK = threading.Lock()


def get_air_task_runtime() -> AirTaskRuntime:
    global _RUNTIME
    if _RUNTIME is None:
        with _RUNTIME_LOCK:
            if _RUNTIME is None:
                _RUNTIME = AirTaskRuntime()
    return _RUNTIME
