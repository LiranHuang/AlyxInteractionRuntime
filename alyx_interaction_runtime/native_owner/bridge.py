from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Mapping

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError

from plugins.arsenal import arsenal_session_lifecycle

from .contracts import TERMINAL_STATES, NativeTaskSpec, canonical_json
from .desktop import run_catalog_native_action, run_recharge_native_action
from .enqueue import native_owner_db_path, validate_payload_identity
from .evidence import terminal_evidence
from .invocations import DurableToolInvoker
from .store import NativeTaskConflict, NativeTaskStore

_ACTION_SCHEMAS = json.loads(Path(__file__).with_name("action_schemas.json").read_text(encoding="utf-8"))
for _schema in _ACTION_SCHEMAS.values():
    Draft202012Validator.check_schema(_schema)
_VALIDATORS = {name: Draft202012Validator(schema) for name, schema in _ACTION_SCHEMAS.items()}
_HANDLERS = {
    "arsenal_catalog_update_dispatch": run_catalog_native_action,
    "qqma_recharge_dispatch": run_recharge_native_action,
}
DEFAULT_NATIVE_BRIDGE_LEASE_MS = 3_600_000
NATIVE_IDLE_TIMEOUT_MS = 15 * 60 * 1000


def _configure_utf8_stdio() -> None:
    """Keep the command bridge JSON-safe on Windows regardless of ACP/console."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="strict")


def _schema_validation_detail(task_type: str, arguments: Mapping[str, Any], error: ValidationError) -> str:
    """Return the selected action branch error without echoing the full payload."""
    schema = _ACTION_SCHEMAS.get(task_type) or {}

    def iter_object_branches(node: Any):
        if isinstance(node, dict):
            properties = node.get("properties")
            action_rule = properties.get("action") if isinstance(properties, dict) else None
            if isinstance(action_rule, dict) and "const" in action_rule:
                yield node
            for key in ("allOf", "anyOf", "oneOf"):
                children = node.get(key)
                if isinstance(children, list):
                    for child in children:
                        yield from iter_object_branches(child)

    candidates: list[dict[str, Any]] = []
    for branch in iter_object_branches(schema):
        properties = branch.get("properties")
        matched = True
        for key in ("action", "recording_structure"):
            rule = properties.get(key)
            if isinstance(rule, dict) and "const" in rule and arguments.get(key) != rule["const"]:
                matched = False
                break
        if matched:
            candidates.append(branch)
    messages: list[str] = []
    for branch in candidates:
        for item in Draft202012Validator(branch).iter_errors(dict(arguments)):
            message = str(item.message)
            if message not in messages:
                messages.append(message)
    if not messages:
        return "arguments do not match the selected action branch"
    return "; ".join(messages[:4])


class NativeBridge:
    """Command-only facade over the durable native task owner.

    A random bearer token is stored only as a SHA-256 digest. The durable session
    row binds it to the exact task, generated internal owner, and claim epoch.
    """

    def __init__(self, store: NativeTaskStore, *, lease_ms: int = DEFAULT_NATIVE_BRIDGE_LEASE_MS) -> None:
        if lease_ms < 1:
            raise ValueError("valid_lease_required")
        self.store = store
        self.lease_ms = lease_ms
        self.store.db.executescript("""
            CREATE TABLE IF NOT EXISTS native_bridge_sessions (
                token_sha256 TEXT PRIMARY KEY,
                session_id TEXT NOT NULL UNIQUE,
                task_id TEXT NOT NULL REFERENCES native_tasks(task_id),
                claim_owner TEXT NOT NULL,
                claim_epoch INTEGER NOT NULL,
                created_at_ms INTEGER NOT NULL
            );
        """)
        self.store.db.commit()

    @staticmethod
    def _token_digest(token: str) -> str:
        value = str(token).strip()
        if not value:
            raise NativeTaskConflict("native_bridge_token_required")
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def recover_idle(self, *, now_ms: int | None = None) -> dict[str, Any]:
        """One recovery owner for both the Windows timer and task admission."""
        from .processes import recovery_guard
        database = str(self.store.db.execute('PRAGMA database_list').fetchone()[2])
        with recovery_guard(database):
            return self._recover_idle(now_ms=now_ms)

    def _recover_idle(self, *, now_ms: int | None = None) -> dict[str, Any]:
        from .processes import quiesce
        from plugins.arsenal import qqma_recharge_session_lifecycle
        now = self.store._now_ms() if now_ms is None else int(now_ms)
        result: dict[str, Any] = {'released': [], 'errors': []}
        for candidate in self.store.recovery_candidates():
            task_id, epoch = candidate['task_id'], candidate['claim_epoch']
            terminal = candidate.get('terminal_receipt') or {}
            finished_recharge = (
                candidate['task_type'] == 'qqma_recharge_dispatch'
                and candidate['state'] == 'HELD_AMBIGUOUS'
                and bool((terminal.get('evidence') or {}).get('bridge_session_id'))
            )
            try:
                release = self.store.get_operator_release(task_id, epoch)
                if release and release.get('reason') not in {'native_idle_timeout', 'native_recharge_turn_failed'}:
                    continue
                if not release:
                    # A finish receipt has already fenced this exact claim.
                    task = candidate if finished_recharge else self.store.quarantine_idle(
                        task_id, claim_epoch=epoch, cutoff_ms=now - NATIVE_IDLE_TIMEOUT_MS)
                    if task is None:
                        continue
                    invocations = self.store.tool_invocations(task_id, epoch)
                    evidence = quiesce(task, invocations)
                    payload = task.get('payload') or {}
                    operator = str(payload.get('operator_user_id') or '534612161')
                    if task['task_type'] == 'arsenal_catalog_update_dispatch':
                        record = arsenal_session_lifecycle.load_record(task['business_id'])
                        operator = str(record.get('operator_user_id') or operator)
                    self.operator_release(task_id, expected_claim_epoch=epoch, operator=operator,
                                          reason='native_recharge_turn_failed' if finished_recharge else 'native_idle_timeout',
                                          quiescence_evidence=canonical_json(evidence))
                    release = self.store.get_operator_release(task_id, epoch)
                    result['released'].append(task_id)
                if candidate['task_type'] == 'arsenal_catalog_update_dispatch':
                    record = arsenal_session_lifecycle.load_record(candidate['business_id'])
                    if record and not (record.get('lease') or {}).get('released_at'):
                        arsenal_session_lifecycle.reconcile_native_operator_release(
                            candidate['business_id'], operator_user_id=release['operator'],
                            expected_lifecycle_epoch=int(record['lifecycle_epoch']),
                            expected_claim_epoch=epoch, reason='native_idle_timeout')
                else:
                    qqma_recharge_session_lifecycle.reconcile_native_timeout_release(task_id, epoch)
            except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
                result['errors'].append({'task_id': task_id, 'error': type(exc).__name__ + ':' + str(exc)})
        return result

    def open(self, task_id: str, task: Mapping[str, Any] | None = None) -> dict[str, Any]:
        import os
        if os.name == 'nt' and self.recover_idle()['errors']:
            raise NativeTaskConflict('native_timeout_recovery_incomplete')
        normalized_task_id = str(task_id).strip()
        if task is not None:
            if not isinstance(task, Mapping):
                raise ValueError("native_task_object_required")
            task_type = str(task.get("task_type") or "").strip()
            business_id = str(task.get("business_id") or "").strip()
            dispatch_id = str(task.get("dispatch_id") or normalized_task_id).strip()
            payload = task.get("payload")
            if not isinstance(payload, Mapping):
                raise ValueError("native_task_payload_object_required")
            if str(task.get("task_id") or "").strip() != normalized_task_id:
                raise ValueError("native_task_identity_mismatch")
            validate_payload_identity(payload, task_type, normalized_task_id, business_id)
            self.store.enqueue(NativeTaskSpec(
                task_id=normalized_task_id,
                task_type=task_type,
                business_id=business_id,
                dispatch_id=dispatch_id,
                payload=payload,
            ))
        session_id = str(uuid.uuid4())
        owner = f"native-bridge:{session_id}"
        claim = self.store.claim_task(normalized_task_id, owner, lease_ms=self.lease_ms)
        if claim is None:
            status = self.store.status(str(task_id))
            if status is None:
                raise NativeTaskConflict("native_task_not_found")
            raise NativeTaskConflict(f"native_task_not_claimable:{status['state']}")
        epoch = int(claim["claim_epoch"])
        payload = claim["payload"]
        if not isinstance(payload, Mapping):
            raise NativeTaskConflict("native_task_payload_object_required")
        validate_payload_identity(payload, claim["task_type"], claim["task_id"], claim["business_id"])
        if claim["task_type"] == "arsenal_catalog_update_dispatch" and payload.get("_catalog_lifecycle_managed") is True:
            from plugins.arsenal import arsenal_session_lifecycle
            arsenal_session_lifecycle.mark_native_owner_started(normalized_task_id, normalized_task_id)
        token = secrets.token_urlsafe(32)
        self.store.db.execute(
            "INSERT INTO native_bridge_sessions(token_sha256,session_id,task_id,claim_owner,claim_epoch,created_at_ms) VALUES(?,?,?,?,?,?)",
            (self._token_digest(token), session_id, claim["task_id"], owner, epoch, self.store._now_ms()),
        )
        self.store.db.commit()
        # No desktop effects are possible before RUNNING; failures during
        # identity and session setup remain safely reclaimable as LEASED.
        self.store.start(claim["task_id"], owner, epoch, lease_ms=self.lease_ms)
        return {
            "token": token,
            "task_id": claim["task_id"],
            "task_type": claim["task_type"],
            "claim_epoch": epoch,
            "payload": payload,
            "state": "RUNNING",
        }

    def _session(self, token: str, *, require_live: bool = True) -> tuple[dict[str, Any], dict[str, Any]]:
        row = self.store.db.execute(
            "SELECT * FROM native_bridge_sessions WHERE token_sha256=?", (self._token_digest(token),),
        ).fetchone()
        if row is None:
            raise NativeTaskConflict("native_bridge_token_invalid")
        session = dict(row)
        task = self.store.status(session["task_id"])
        if task is None:
            raise NativeTaskConflict("native_task_not_found")
        if int(task["claim_epoch"]) != int(session["claim_epoch"]):
            raise NativeTaskConflict("stale_or_invalid_native_task_claim")
        if require_live:
            self.store.assert_live_claim(task["task_id"], session["claim_owner"], int(session["claim_epoch"]))
        return session, task

    def action(self, token: str, action_id: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        if not str(action_id).strip():
            raise ValueError("action_id_required")
        if not isinstance(arguments, Mapping):
            raise ValueError("action_arguments_object_required")
        session, task = self._session(token)
        task_type = task["task_type"]
        validator = _VALIDATORS.get(task_type)
        handler = _HANDLERS.get(task_type)
        if validator is None or handler is None:
            raise NativeTaskConflict(f"unsupported_native_task_type:{task_type}")
        try:
            validator.validate(dict(arguments))
        except ValidationError as exc:
            detail = _schema_validation_detail(task_type, arguments, exc)
            raise ValueError(f"native_action_schema_invalid:{detail}") from exc
        action_lease_ms = self.lease_ms
        if task_type == "arsenal_catalog_update_dispatch" and str(arguments.get("action") or "") == "initialize":
            action_lease_ms = max(action_lease_ms, 600_000)
        self.store.heartbeat(task["task_id"], session["claim_owner"], int(session["claim_epoch"]), lease_ms=action_lease_ms)
        handler_arguments = dict(arguments)
        if handler is run_catalog_native_action:
            payload = task.get("payload")
            if not isinstance(payload, Mapping):
                raise NativeTaskConflict("native_task_payload_object_required")
            handler_arguments["_native_task_id"] = str(task["task_id"])
            handler_arguments["_native_business_id"] = str(task["business_id"])
            handler_arguments["_native_run_id"] = str(payload.get("run_id") or "").strip()
        elif handler is run_recharge_native_action:
            payload = task.get("payload")
            if not isinstance(payload, Mapping):
                raise NativeTaskConflict("native_task_payload_object_required")
            handler_arguments["_native_task_id"] = str(task["task_id"])
            handler_arguments["_native_business_id"] = str(task["business_id"])
            handler_arguments["_native_order_id"] = str(payload.get("source_order_id") or "").strip()
            handler_arguments["_native_operator_id"] = str(payload.get("operator_user_id") or "").strip()
            handler_arguments["_native_initialize_required"] = payload.get("native_initialize") is True
        try:
            result = DurableToolInvoker(
                self.store, task["task_id"], session["claim_owner"], int(session["claim_epoch"]),
            )(str(action_id), "desktop_action", dict(arguments), lambda: handler(handler_arguments))
        except RuntimeError as exc:
            if str(exc) == "tool_invocation_outcome_unknown":
                raise NativeTaskConflict("native_desktop_action_unresolved") from exc
            raise
        self.store.heartbeat(task["task_id"], session["claim_owner"], int(session["claim_epoch"]), lease_ms=self.lease_ms)
        return dict(result)

    def finish(self, token: str, terminal_state: str, result: Mapping[str, Any] | None = None) -> dict[str, Any]:
        session, task = self._session(token)
        state = str(terminal_state).upper()
        if state not in TERMINAL_STATES:
            raise ValueError("invalid_terminal_state")
        unresolved = self.store.unresolved_tool_invocations(task["task_id"], int(session["claim_epoch"]))
        # Failure and cancellation do not prove that a logged-in desktop is
        # safe to hand to another order; only verified success releases it.
        if unresolved or state in {"FAILED", "CANCELLED"}:
            state = "HELD_AMBIGUOUS"
        evidence: dict[str, Any] = {
            "bridge_session_id": session["session_id"],
            "unresolved_tool_invocations": [item["invocation_id"] for item in unresolved],
        }
        output = dict(result or {})
        terminal_invocation_id = None
        if state == "SUCCEEDED":
            row = self.store.db.execute(
                "SELECT invocation_id,state,result_json FROM native_tool_invocations WHERE task_id=? AND claim_epoch=? ORDER BY rowid DESC LIMIT 1",
                (task["task_id"], int(session["claim_epoch"])),
            ).fetchone()
            if row is None or row['state'] != 'SUCCEEDED' or row["result_json"] is None:
                raise NativeTaskConflict("native_task_terminal_evidence_required")
            terminal_invocation_id = str(row['invocation_id'])
            terminal_result = json.loads(row["result_json"])
            evidence["terminal_result"] = terminal_result
            evidence["release"] = terminal_evidence(task["task_type"], task["task_id"], terminal_result)
        return self.store.terminal(
            task["task_id"], session["claim_owner"], int(session["claim_epoch"]), state, output, evidence,
            expected_terminal_invocation_id=terminal_invocation_id,
        )

    def operator_finalize_success(
        self,
        task_id: str,
        *,
        expected_claim_owner: str,
        expected_claim_epoch: int,
        operator: str,
        reason: str,
        quiescence_evidence: str,
    ) -> dict[str, Any]:
        """Finalize an exact successful task after its bridge token was lost.

        This never invokes a desktop handler.  It accepts only the latest
        durable SUCCEEDED invocation, rejects unresolved effects, re-runs the
        canonical business-release evidence gate, and lets the store enforce
        the live owner/epoch/lease fence atomically.
        """
        normalized_task_id = str(task_id or "").strip()
        owner = str(expected_claim_owner or "").strip()
        actor = str(operator or "").strip()
        explanation = str(reason or "").strip()
        quiescence = str(quiescence_evidence or "").strip()
        if not normalized_task_id or not owner or not actor or not explanation or not quiescence:
            raise ValueError("operator_success_identity_and_evidence_required")
        if isinstance(expected_claim_epoch, bool) or not isinstance(expected_claim_epoch, int) or expected_claim_epoch < 1:
            raise ValueError("operator_success_valid_claim_epoch_required")
        task = self.store.status(normalized_task_id)
        if not isinstance(task, dict):
            raise NativeTaskConflict("native_task_not_found")
        unresolved = self.store.unresolved_tool_invocations(normalized_task_id, expected_claim_epoch)
        if unresolved:
            raise NativeTaskConflict("operator_success_has_unresolved_tool_invocation")
        row = self.store.db.execute(
            "SELECT invocation_id,state,result_json FROM native_tool_invocations "
            "WHERE task_id=? AND claim_epoch=? ORDER BY rowid DESC LIMIT 1",
            (normalized_task_id, expected_claim_epoch),
        ).fetchone()
        if row is None or row["state"] != "SUCCEEDED" or row["result_json"] is None:
            raise NativeTaskConflict("operator_success_terminal_invocation_required")
        terminal_result = json.loads(row["result_json"])
        release = terminal_evidence(str(task["task_type"]), normalized_task_id, terminal_result)
        result = {
            "ok": True,
            "status": "operator_finalized_success_after_token_loss",
            "action": str(terminal_result.get("action") or ""),
            "terminal": True,
            "reason": explanation,
        }
        evidence = {
            "source": "native_operator_success_after_token_loss",
            "operator": actor,
            "reason": explanation,
            "quiescence_evidence": quiescence,
            "expected_claim_owner": owner,
            "terminal_result": terminal_result,
            "release": release,
            "unresolved_tool_invocations": [],
        }
        return self.store.terminal(
            normalized_task_id,
            owner,
            expected_claim_epoch,
            "SUCCEEDED",
            result,
            evidence,
            expected_terminal_invocation_id=str(row["invocation_id"]),
        )

    def authorize_session_archive(self, task_id: str, session_id: str) -> dict[str, Any]:
        """Return exact read-only proof for manual DSH session archival."""
        normalized_task_id = str(task_id or "").strip()
        normalized_session_id = str(session_id or "").strip()
        if not normalized_task_id or not normalized_session_id:
            raise ValueError("session_archive_identity_required")
        task = self.store.status(normalized_task_id)
        if not isinstance(task, dict) or task.get("state") != "SUCCEEDED":
            raise NativeTaskConflict("session_archive_requires_succeeded_native_task")
        receipt = task.get("terminal_receipt") if isinstance(task.get("terminal_receipt"), dict) else {}
        if (
            task.get("task_type") != "arsenal_catalog_update_dispatch"
            or task.get("business_id") != normalized_task_id
            or receipt.get("task_id") != normalized_task_id
            or receipt.get("terminal_state") != "SUCCEEDED"
            or receipt.get("payload_sha256") != task.get("payload_sha256")
            or task.get("claim_owner")
            or task.get("lease_expires_at_ms") is not None
            or self.store.unresolved_tool_invocations(normalized_task_id, int(task.get("claim_epoch") or 0))
        ):
            raise NativeTaskConflict("session_archive_native_terminal_evidence_mismatch")
        record = arsenal_session_lifecycle.load_record(normalized_task_id)
        turn = record.get("turn") if isinstance(record.get("turn"), dict) else {}
        lease = arsenal_session_lifecycle.load_lease()
        lease_released = not str(lease.get("owner_run_id") or "").strip() or bool(lease.get("released_at"))
        if (
            record.get("state") != "COMPLETE"
            or record.get("session_backend") != "windows_native_owner"
            or str(record.get("expected_session_id") or "") != normalized_session_id
            or str(turn.get("dsh_session_id") or "") != normalized_session_id
            or not lease_released
        ):
            raise NativeTaskConflict("session_archive_lifecycle_evidence_mismatch")
        return {
            "authorized": True,
            "task_id": normalized_task_id,
            "session_id": normalized_session_id,
            "claim_epoch": int(task["claim_epoch"]),
            "native_terminal_state": "SUCCEEDED",
            "lifecycle_state": "COMPLETE",
            "lease_released": True,
        }

    def operator_hold(
        self,
        task_id: str,
        *,
        expected_claim_owner: str,
        expected_claim_epoch: int,
        operator: str,
        reason: str,
        quiescence_evidence: str,
    ) -> dict[str, Any]:
        """Manually terminalize one exact live claim after its token holder is gone.

        This is the sole token-loss recovery path.  It never invokes a task
        handler or desktop action.  ``NativeTaskStore.terminal`` remains the
        single state writer and enforces the live lease, owner and epoch fence.
        The operator supplies external evidence that the former model/tool
        process is quiescent; this method records but does not manufacture that
        evidence.
        """
        normalized_task_id = str(task_id or "").strip()
        owner = str(expected_claim_owner or "").strip()
        actor = str(operator or "").strip()
        explanation = str(reason or "").strip()
        quiescence = str(quiescence_evidence or "").strip()
        if not normalized_task_id or not owner or not actor or not explanation or not quiescence:
            raise ValueError("operator_hold_identity_and_evidence_required")
        if isinstance(expected_claim_epoch, bool) or not isinstance(expected_claim_epoch, int) or expected_claim_epoch < 1:
            raise ValueError("operator_hold_valid_claim_epoch_required")
        unresolved = self.store.unresolved_tool_invocations(normalized_task_id, expected_claim_epoch)
        result = {
            "ok": False,
            "status": "operator_held_after_token_loss",
            "action": "lifecycle_hold",
            "terminal": True,
            "reason": explanation,
        }
        evidence = {
            "source": "native_operator_hold",
            "operator": actor,
            "reason": explanation,
            "quiescence_evidence": quiescence,
            "expected_claim_owner": owner,
            "unresolved_tool_invocations": [item["invocation_id"] for item in unresolved],
        }
        return self.store.terminal(
            normalized_task_id,
            owner,
            expected_claim_epoch,
            "HELD_AMBIGUOUS",
            result,
            evidence,
            allow_expired_operator_hold=True,
        )

    def operator_hold_prestart(
        self,
        task_id: str,
        *,
        expected_claim_owner: str,
        expected_claim_epoch: int,
        operator: str,
        reason: str,
        quiescence_evidence: str,
    ) -> dict[str, Any]:
        """Hold an exact bridge-open failure before any desktop action existed."""
        normalized_task_id = str(task_id or '').strip()
        owner = str(expected_claim_owner or '').strip()
        if not normalized_task_id or not owner:
            raise ValueError('operator_prestart_hold_identity_required')
        task = self.store.status(normalized_task_id)
        if (
            not isinstance(task, dict)
            or task.get('state') != 'LEASED'
            or str(task.get('claim_owner') or '') != owner
            or int(task.get('claim_epoch') or 0) != int(expected_claim_epoch)
        ):
            raise NativeTaskConflict('operator_prestart_hold_claim_mismatch')
        bridge_session = self.store.db.execute(
            'SELECT 1 FROM native_bridge_sessions WHERE task_id=? AND claim_epoch=? LIMIT 1',
            (normalized_task_id, int(expected_claim_epoch)),
        ).fetchone()
        if bridge_session is not None or self.store.tool_invocations(normalized_task_id, int(expected_claim_epoch)):
            raise NativeTaskConflict('operator_prestart_hold_requires_no_session_or_invocation')
        self.store.start(normalized_task_id, owner, int(expected_claim_epoch), lease_ms=self.lease_ms)
        return self.operator_hold(
            normalized_task_id,
            expected_claim_owner=owner,
            expected_claim_epoch=int(expected_claim_epoch),
            operator=operator,
            reason=reason,
            quiescence_evidence=quiescence_evidence,
        )

    def operator_release(
        self,
        task_id: str,
        *,
        expected_claim_epoch: int,
        operator: str,
        reason: str,
        quiescence_evidence: str,
    ) -> dict[str, Any]:
        """Release one exact quarantined hold after external quiescence is proven.

        ``NativeTaskStore.operator_release`` remains the sole state writer.  The
        bridge adds the CLI identity fence and returns only a sanitized receipt;
        business payloads and invocation arguments never reach stdout.
        """
        normalized_task_id = str(task_id or "").strip()
        actor = str(operator or "").strip()
        explanation = str(reason or "").strip()
        quiescence = str(quiescence_evidence or "").strip()
        if (
            not normalized_task_id or not actor or not explanation or not quiescence
            or isinstance(expected_claim_epoch, bool) or int(expected_claim_epoch) < 0
        ):
            raise ValueError("operator_release_identity_and_evidence_required")
        task = self.store.status(normalized_task_id)
        if (
            not isinstance(task, dict)
            or task.get("state") not in {"HELD_AMBIGUOUS", "CANCELLED"}
            or int(task.get("claim_epoch") or 0) != int(expected_claim_epoch)
            or str(task.get("claim_owner") or "")
            or task.get("lease_expires_at_ms") is not None
            # Expiry quarantine clears the dead owner and lease without a
            # terminal receipt.  Its epoch and original invocation rows are
            # preserved in the operator-release transaction instead.
            or (not isinstance(task.get("terminal_receipt"), dict) and (
                task.get("state") != "HELD_AMBIGUOUS" or int(task.get("claim_epoch") or 0) < 1
            ))
        ):
            raise NativeTaskConflict("operator_release_terminal_identity_mismatch")
        receipt = self.store.operator_release(
            normalized_task_id,
            int(expected_claim_epoch),
            operator=actor,
            reason=explanation,
            quiescence_evidence=quiescence,
        )
        prior = receipt.get("prior_task") if isinstance(receipt, dict) else {}
        return {
            "released": True,
            "task_id": normalized_task_id,
            "claim_epoch": int(expected_claim_epoch),
            "operator": actor,
            "prior_state": str((prior or {}).get("state") or ""),
            "released_at_ms": int(receipt.get("released_at_ms") or 0),
        }

    def status(self, *, token: str | None = None, task_id: str | None = None) -> dict[str, Any] | None:
        if token:
            _session, task = self._session(token, require_live=False)
            return task
        if not task_id:
            raise ValueError("token_or_task_id_required")
        task = self.store.status(str(task_id))
        if task:
            epoch = int(task.get('claim_epoch') or 0)
            task['unresolved_tool_invocations'] = [
                item['invocation_id'] for item in self.store.unresolved_tool_invocations(str(task_id), epoch)
            ]
            task['operator_released'] = self.store.get_operator_release(str(task_id), epoch) is not None
        return task

    def cancel_queued_recharge(self, task_id: str, order_id: str, operator: str) -> dict[str, Any]:
        task = self.store.status(str(task_id))
        if (not task or task_id != f'qqma-recharge-{order_id}' or not operator
                or task.get('task_type') != 'qqma_recharge_dispatch' or task.get('business_id') != order_id):
            raise NativeTaskConflict('queued_recharge_identity_mismatch')
        return self.store.cancel_queued(
            task_id, expected_task_type=task['task_type'], expected_business_id=order_id,
            expected_dispatch_id=task['dispatch_id'], expected_payload_sha256=task['payload_sha256'],
            expected_claim_owner=str(task.get('claim_owner') or '') if task.get('state') == 'LEASED' else '',
            expected_claim_epoch=int(task.get('claim_epoch') or 0),
            result={'action': 'operator_complete_before_native_claim', 'terminal': True},
            evidence={'operator': operator, 'source': 'completed_order_interrupted_before_native_claim'},
        )


def _read_json(raw: str, name: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        # Report only structural diagnostics. Never echo the business payload.
        raise ValueError(
            f"{name}_invalid_json_at_{exc.pos}_chars_{len(raw)}"
        ) from exc
    if not isinstance(value, dict):
        raise ValueError(f"{name}_object_required")
    return value


def _read_stdin_json(name: str) -> dict[str, Any]:
    return _read_json(sys.stdin.read(), name)


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = argparse.ArgumentParser(prog="python -m alyx_interaction_runtime.native_owner.bridge")
    parser.add_argument("--db", default=str(native_owner_db_path()))
    parser.add_argument("--lease-ms", type=int, default=DEFAULT_NATIVE_BRIDGE_LEASE_MS)
    commands = parser.add_subparsers(dest="command", required=True)
    opened = commands.add_parser("open")
    opened.add_argument("--task-id", required=True)
    opened_task = opened.add_mutually_exclusive_group()
    opened_task.add_argument("--task")
    opened_task.add_argument("--task-stdin", action="store_true")
    action = commands.add_parser("action")
    action.add_argument("--token")
    action.add_argument("--action-id", required=True)
    action_arguments = action.add_mutually_exclusive_group(required=True)
    action_arguments.add_argument("--arguments")
    action_arguments.add_argument("--arguments-stdin", action="store_true")
    action_arguments.add_argument("--request-stdin", action="store_true")
    finish = commands.add_parser("finish")
    finish.add_argument("--token")
    finish.add_argument("--state", required=True)
    finish_result = finish.add_mutually_exclusive_group()
    finish_result.add_argument("--result")
    finish_result.add_argument("--result-stdin", action="store_true")
    finish_result.add_argument("--request-stdin", action="store_true")
    operator_hold = commands.add_parser("operator-hold")
    operator_hold.add_argument("--task-id", required=True)
    operator_hold.add_argument("--expected-claim-owner", required=True)
    operator_hold.add_argument("--expected-claim-epoch", type=int, required=True)
    operator_hold.add_argument("--operator", required=True)
    operator_hold.add_argument("--reason", required=True)
    operator_hold.add_argument("--quiescence-evidence", required=True)
    operator_success = commands.add_parser("operator-finalize-success")
    operator_success.add_argument("--task-id", required=True)
    operator_success.add_argument("--expected-claim-owner", required=True)
    operator_success.add_argument("--expected-claim-epoch", type=int, required=True)
    operator_success.add_argument("--operator", required=True)
    operator_success.add_argument("--reason", required=True)
    operator_success.add_argument("--quiescence-evidence", required=True)
    archive_authorization = commands.add_parser("authorize-session-archive")
    archive_authorization.add_argument("--task-id", required=True)
    archive_authorization.add_argument("--session-id", required=True)
    operator_hold_prestart = commands.add_parser("operator-hold-prestart")
    operator_hold_prestart.add_argument("--task-id", required=True)
    operator_hold_prestart.add_argument("--expected-claim-owner", required=True)
    operator_hold_prestart.add_argument("--expected-claim-epoch", type=int, required=True)
    operator_hold_prestart.add_argument("--operator", required=True)
    operator_hold_prestart.add_argument("--reason", required=True)
    operator_hold_prestart.add_argument("--quiescence-evidence", required=True)
    operator_release = commands.add_parser("operator-release")
    operator_release.add_argument("--task-id", required=True)
    operator_release.add_argument("--expected-claim-epoch", type=int, required=True)
    operator_release.add_argument("--operator", required=True)
    operator_release.add_argument("--reason", required=True)
    operator_release.add_argument("--quiescence-evidence", required=True)
    status = commands.add_parser("status")
    status_group = status.add_mutually_exclusive_group(required=True)
    status_group.add_argument("--token")
    status_group.add_argument("--task-id")
    status.add_argument("--action-id")
    status.add_argument("--claim-epoch", type=int)
    cancel_queued = commands.add_parser('cancel-queued-recharge')
    cancel_queued.add_argument('--task-id', required=True)
    cancel_queued.add_argument('--order-id', required=True)
    cancel_queued.add_argument('--operator', required=True)
    args = parser.parse_args(argv)

    if args.command == "status" and (args.action_id is not None or args.claim_epoch is not None):
        if not args.task_id or not args.action_id or not args.claim_epoch or args.claim_epoch < 1:
            parser.error("an action receipt requires --task-id, --action-id and --claim-epoch")
        store = NativeTaskStore.open_readonly(args.db)
        try:
            print(canonical_json(store.action_receipt(args.task_id, args.claim_epoch, args.action_id) or {}))
        finally:
            store.db.close()
        return 0

    store = NativeTaskStore.open(args.db)
    bridge = NativeBridge(store, lease_ms=args.lease_ms)
    try:
        if args.command == "open":
            task = _read_stdin_json("task") if args.task_stdin else _read_json(args.task, "task") if args.task else None
            output = bridge.open(args.task_id, task)
        elif args.command in ("action", "finish"):
            if args.request_stdin:
                if args.token is not None:
                    raise ValueError("request_stdin_cannot_be_combined_with_token")
                request = _read_stdin_json("request")
                token = request.get("token")
                field = "arguments" if args.command == "action" else "result"
                payload = request.get(field)
                if not isinstance(token, str) or not token.strip():
                    raise ValueError("request_token_required")
                if not isinstance(payload, dict):
                    raise ValueError(f"request_{field}_object_required")
            else:
                token = args.token
                if not token:
                    raise ValueError("token_required")
                if args.command == "action":
                    payload = _read_stdin_json("arguments") if args.arguments_stdin else _read_json(args.arguments, "arguments")
                else:
                    payload = _read_stdin_json("result") if args.result_stdin else _read_json(args.result or "{}", "result")
            if args.command == "action":
                output = bridge.action(token, args.action_id, payload)
            else:
                output = bridge.finish(token, args.state, payload)
        elif args.command == "operator-hold":
            output = bridge.operator_hold(
                args.task_id,
                expected_claim_owner=args.expected_claim_owner,
                expected_claim_epoch=args.expected_claim_epoch,
                operator=args.operator,
                reason=args.reason,
                quiescence_evidence=args.quiescence_evidence,
            )
        elif args.command == "operator-finalize-success":
            output = bridge.operator_finalize_success(
                args.task_id,
                expected_claim_owner=args.expected_claim_owner,
                expected_claim_epoch=args.expected_claim_epoch,
                operator=args.operator,
                reason=args.reason,
                quiescence_evidence=args.quiescence_evidence,
            )
        elif args.command == "authorize-session-archive":
            output = bridge.authorize_session_archive(args.task_id, args.session_id)
        elif args.command == "operator-hold-prestart":
            output = bridge.operator_hold_prestart(
                args.task_id,
                expected_claim_owner=args.expected_claim_owner,
                expected_claim_epoch=args.expected_claim_epoch,
                operator=args.operator,
                reason=args.reason,
                quiescence_evidence=args.quiescence_evidence,
            )
        elif args.command == 'cancel-queued-recharge':
            output = bridge.cancel_queued_recharge(args.task_id, args.order_id, args.operator)
        elif args.command == "operator-release":
            output = bridge.operator_release(
                args.task_id,
                expected_claim_epoch=args.expected_claim_epoch,
                operator=args.operator,
                reason=args.reason,
                quiescence_evidence=args.quiescence_evidence,
            )
        else:
            output = bridge.status(token=args.token, task_id=args.task_id)
        print(canonical_json(output or {}))
        return 0
    except (NativeTaskConflict, SchemaError, ValueError, RuntimeError) as exc:
        print(canonical_json({"ok": False, "error": f"{exc.__class__.__name__}: {exc}"}), file=sys.stderr)
        return 2
    finally:
        store.db.close()


if __name__ == "__main__":
    raise SystemExit(main())
