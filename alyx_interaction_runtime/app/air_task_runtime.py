"""Canonical durable AIR task runtime shared by ingress and MCP tools."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.air_media import store_outbound_media
from alyx_interaction_runtime.app.air_model_request import (
    MODEL_RESPONSE_CONTRACT,
    build_model_request,
    model_response_contract,
    validate_model_response,
)
from alyx_interaction_runtime.app.air_task_store import AirTaskStore, TaskConflict
from alyx_interaction_runtime.app.runtime_paths import hot_state_root


def _validated_model_result(account: str, output: Any, contract: dict[str, Any], media: Any) -> dict[str, Any]:
    """Validate visible text or, for image-only turns, accept stored media alone."""
    text = str(output or '').strip()
    if text:
        result = validate_model_response(output, contract)
        stored = store_outbound_media(account, media)
    else:
        stored = store_outbound_media(account, media)
        if not stored:
            raise ValueError('AIR model response is empty')
        result = {
            'contract': MODEL_RESPONSE_CONTRACT,
            'safety': 'ok',
            'reason': '',
            'metadata': {},
            'text': '',
        }
    if stored:
        result['media'] = stored
    return result


def configured_model_output_fields() -> list[dict[str, Any]]:
    from alyx_interaction_runtime.app.plugin_dispatch import declared_qqma_model_output_fields
    return declared_qqma_model_output_fields()


def default_task_database_path() -> Path:
    configured = str(os.environ.get('ALYX_TASK_DB_PATH') or '').strip()
    if configured:
        return Path(configured)
    return hot_state_root() / 'air_tasks.sqlite3'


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
        self._task_available = threading.Condition(self._lock)
        self._delivery_available = threading.Condition(self._lock)
        self._db = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        self._db.execute('PRAGMA busy_timeout=10000')
        self._db.execute('PRAGMA journal_mode=WAL')
        self._store = AirTaskStore(self._db)
        self._model_output_fields_provider = model_output_fields_provider or configured_model_output_fields

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def open_admission(self, account: str, admission_id: str) -> dict[str, Any]:
        with self._lock:
            return self._store.open_admission(account, admission_id)

    def admission_task(self, account: str, admission_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._store.admission_task(account, admission_id)

    def cancel_admission(self, account: str, admission_id: str) -> dict[str, Any]:
        with self._lock:
            return self._store.cancel_admission(account, admission_id)

    def recover_admission(self, account: str, admission_id: str) -> dict[str, Any]:
        """Fence an uncommitted admission or recover its durable staged task."""
        with self._task_available:
            receipt = self._store.cancel_admission(account, admission_id)
            if receipt['state'] == 'committed':
                task = self._store.status(receipt['task_id'], account)
                if task is None:
                    raise RuntimeError('committed admission task is missing')
                if task['state'] == 'staged':
                    self._store.activate(receipt['task_id'], account, task['session_id'])
                    self._task_available.notify_all()
            return receipt

    def submit(
        self,
        task_id: str,
        account: str,
        session_id: str,
        payload: dict[str, Any],
        *,
        activate: bool,
        delivery_context: dict[str, Any] | None = None,
        admission_id: str | None = None,
    ) -> dict[str, Any]:
        with self._task_available:
            self._store.submit(
                task_id, account, session_id, payload,
                delivery_context=delivery_context, admission_id=admission_id, activate=activate,
            )
            status = self._store.status(task_id, account)
            if status is None:
                raise RuntimeError('AIR task disappeared after submission')
            self._task_available.notify_all()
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

    def claim(self, account: str, owner: str, *, lease_ms: int = 120_000, max_attempts: int = 3, excluded_task_ids: tuple[str, ...] = ()) -> dict[str, Any] | None:
        with self._lock:
            return self._store.claim(account, owner, lease_ms=lease_ms, max_attempts=max_attempts, excluded_task_ids=excluded_task_ids)

    def wait_and_claim(
        self,
        account: str,
        owner: str,
        *,
        lease_ms: int = 120_000,
        max_attempts: int = 3,
        wait_seconds: float = 20.0,
        excluded_task_ids: tuple[str, ...] = (),
    ) -> dict[str, Any] | None:
        """Claim immediately or wait for the next local durable submission.

        The task store remains the sole task/lease owner.  This condition only
        removes an idle client polling delay; callers must still reissue a
        bounded request after timeout for restart recovery.
        """
        deadline = time.monotonic() + max(0.0, min(float(wait_seconds), 30.0))
        with self._task_available:
            while True:
                claimed = self._store.claim(
                    account, owner, lease_ms=lease_ms, max_attempts=max_attempts,
                    excluded_task_ids=excluded_task_ids,
                )
                if claimed is not None:
                    return claimed
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._task_available.wait(remaining)

    @staticmethod
    def _message_envelope(account: str, task: dict[str, Any]) -> dict[str, Any]:
        return {
            'contract': 'air-message.v1',
            'message_id': str(task.get('task_id') or ''),
            'account_id': account,
            'session_ref': str(task.get('session_id') or ''),
            'kind': 'turn',
            'reply_to': None,
            'payload': dict(task.get('payload') or {}),
            'backend_session_id': str(task.get('backend_session_id') or ''),
            'claim_epoch': int(task.get('claim_epoch') or 0),
            'claim_attempt': int(task.get('claim_attempt') or 0),
            'claim_lease_expires_at_ms': int(task.get('claim_lease_expires_at_ms') or 0),
        }

    def receive_message(
        self,
        account: str,
        owner: str,
        *,
        lease_ms: int = 120_000,
        wait_seconds: float = 20.0,
        excluded_task_ids: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Receive one AIR turn and refresh the adapter's authoritative bindings."""
        task = self.wait_and_claim(
            account, owner, lease_ms=lease_ms, wait_seconds=wait_seconds,
            excluded_task_ids=excluded_task_ids,
        )
        with self._lock:
            bindings = self._store.list_bindings(account, owner)
        return {
            'message': self._message_envelope(account, task) if task is not None else None,
            'bindings': bindings,
        }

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

    def complete(self, task_id: str, account: str, owner: str, claim_epoch: int, output: str, media: Any = None,
                 sent_media_calls: Any = None) -> dict[str, Any]:
        with self._delivery_available:
            response_contract = self._store.completion_response_contract(task_id, account, owner, claim_epoch)
            if not str(output or '').strip() and not media and sent_media_calls:
                self._store.verify_claimed_media_calls(task_id, account, owner, sent_media_calls)
                result = {'contract': MODEL_RESPONSE_CONTRACT, 'safety': 'ok', 'reason': '',
                          'metadata': {}, 'text': '', 'media_already_queued': True}
            else:
                result = _validated_model_result(account, output, response_contract, media)
            result['backend_used'] = str(owner or '').partition(':')[0] or 'external'
            self._store.complete(task_id, account, owner, claim_epoch, result)
            status = self._store.status(task_id, account)
            if status is None:
                raise RuntimeError('AIR task disappeared after completion')
            self._delivery_available.notify_all()
            return status

    def send_message(
        self,
        *,
        account: str,
        owner: str,
        message_id: str,
        session_ref: str,
        backend_session_id: str,
        output: str,
        media: Any = None,
        cursor: int = 0,
        reply_to: str = '',
        claim_epoch: int = 0,
        sent_media_calls: Any = None,
    ) -> dict[str, Any]:
        """Accept a correlated reply or an unsolicited output through one contract."""
        if not isinstance(message_id, str) or not message_id.strip():
            raise ValueError('AIR message identity is missing')
        if reply_to:
            if claim_epoch < 1:
                raise ValueError('AIR reply has no claim epoch')
            with self._lock:
                claimed = self._store.status(reply_to, account)
                if (
                    claimed is None
                    or claimed.get('owner') != owner
                    or claimed.get('session_id') != session_ref
                    or claimed.get('backend_session_id') != backend_session_id
                    or int(claimed.get('claim_epoch') or 0) != claim_epoch
                ):
                    raise ValueError('AIR reply binding mismatch')
                return self.complete(reply_to, account, owner, claim_epoch, output, media=media,
                                     sent_media_calls=sent_media_calls)
        with self._delivery_available:
            contract = model_response_contract(self._model_output_fields_provider())
            result = _validated_model_result(account, output, contract, media)
            result['backend_used'] = str(owner or '').partition(':')[0] or 'external'
            status = self._store.publish_backend_output(
                account=account,
                owner=owner,
                event_id=message_id,
                session_ref=session_ref,
                backend_session_id=backend_session_id,
                cursor=cursor,
                reply=result,
            )
            self._delivery_available.notify_all()
            return status

    def send_claimed_media(self, task_id: str, account: str, owner: str, claim_epoch: int,
                           call_id: str, media: Any) -> dict[str, Any]:
        with self._delivery_available:
            self._store.completion_response_contract(task_id, account, owner, claim_epoch)
            result = _validated_model_result(account, '', None, media)
            result['backend_used'] = str(owner or '').partition(':')[0] or 'external'
            status = self._store.publish_claimed_media(task_id, account, owner, claim_epoch, call_id, result)
            self._delivery_available.notify_all()
            return status

    def send_claimed_tool(self, task_id: str, account: str, owner: str, claim_epoch: int,
                          call_id: str, tool_kind: str, value: Any) -> dict[str, Any]:
        """Durably enqueue an individual message or moderation tool call."""
        if tool_kind == 'message':
            if not isinstance(value, dict) or not isinstance(value.get('text'), str):
                raise ValueError('message text must be a string')
            result = {'text': value['text'], 'uid': str(value.get('uid') or ''),
                      'message_id': str(value.get('message_id') or '')}
        elif tool_kind == 'moderation':
            if not isinstance(value, dict):
                raise ValueError('moderation action must be an object')
            result = {'text': 'NO_REPLY', 'metadata': {'moderation_actions': [value]}}
        else:
            raise ValueError('unknown in-turn tool')
        with self._delivery_available:
            self._store.completion_response_contract(task_id, account, owner, claim_epoch)
            status = self._store.publish_claimed_media(task_id, account, owner, claim_epoch,
                                                       call_id, result, tool_kind=tool_kind)
            self._delivery_available.notify_all()
            return status

    def acknowledge_backend_cursor(
        self,
        *,
        account: str,
        owner: str,
        session_ref: str,
        backend_session_id: str,
        cursor: int,
    ) -> dict[str, Any]:
        with self._lock:
            return self._store.advance_output_cursor(
                account, owner, session_ref, backend_session_id, cursor,
            )

    def reconcile_backend_cursor(
        self,
        *,
        account: str,
        owner: str,
        session_ref: str,
        backend_session_id: str,
        expected_cursor: int,
        observed_latest_cursor: int,
    ) -> dict[str, Any]:
        with self._lock:
            return self._store.reconcile_output_cursor(
                account, owner, session_ref, backend_session_id,
                expected_cursor, observed_latest_cursor,
            )

    def fail(self, task_id: str, account: str, owner: str, claim_epoch: int, reason: str) -> dict[str, Any]:
        with self._lock:
            self._store.fail(task_id, account, owner, claim_epoch, reason)
            status = self._store.status(task_id, account)
            if status is None:
                raise RuntimeError('AIR task disappeared after failure')
            return status

    def validate_completion(self, task_id: str, account: str, owner: str, claim_epoch: int, output: str) -> dict[str, Any]:
        """Validate against the immutable task schema without changing task state."""
        with self._lock:
            try:
                response_contract = self._store.completion_response_contract(
                    task_id, account, owner, claim_epoch,
                )
            except TaskConflict:
                # The claim was taken over, dead-lettered or expired by the
                # queue age gate while the adapter was working.  Report it as a
                # plain validation outcome instead of breaking the MCP call.
                return {'valid': False, 'reason': 'task_not_active'}
            try:
                validate_model_response(output, response_contract)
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

    def wait_and_claim_delivery(
        self, account: str, owner: str, *, wait_seconds: float = 20.0, lane: str = 'all',
    ) -> dict[str, Any] | None:
        """Claim a completed task immediately after its durable transition."""
        deadline = time.monotonic() + max(0.0, min(float(wait_seconds), 30.0))
        with self._delivery_available:
            while True:
                claimed = self._store.claim_delivery(account, owner, lane=lane)
                if claimed is not None:
                    return claimed
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._delivery_available.wait(remaining)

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
        *,
        admission_id: str | None = None,
    ) -> dict[str, Any]:
        """Create the one durable AIR-owned task represented by a routed turn."""
        if not isinstance(payload, dict) or not isinstance(delivery_context, dict):
            raise ValueError('invalid AIR model task')
        adapter_payload = dict(payload)
        session_id = str(adapter_payload.pop('_air_session_id', '') or '').strip()
        adapter_payload.pop('_air_delivery_context', None)
        adapter_payload.pop('_air_admission_id', None)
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
            activate=True, delivery_context=delivery_context, admission_id=admission_id,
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

