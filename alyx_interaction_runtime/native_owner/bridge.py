from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import sys
import uuid
from pathlib import Path
from typing import Any, Mapping

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError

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


class NativeBridge:
    """Command-only facade over the durable native task owner.

    A random bearer token is stored only as a SHA-256 digest. The durable session
    row binds it to the exact task, generated internal owner, and claim epoch.
    """

    def __init__(self, store: NativeTaskStore, *, lease_ms: int = 120_000) -> None:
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

    def open(self, task_id: str, task: Mapping[str, Any] | None = None) -> dict[str, Any]:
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
            raise ValueError(f"native_action_schema_invalid:{exc.message}") from exc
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
        result = DurableToolInvoker(
            self.store, task["task_id"], session["claim_owner"], int(session["claim_epoch"]),
        )(str(action_id), "desktop_action", dict(arguments), lambda: handler(handler_arguments))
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

    def status(self, *, token: str | None = None, task_id: str | None = None) -> dict[str, Any] | None:
        if token:
            _session, task = self._session(token, require_live=False)
            return task
        if not task_id:
            raise ValueError("token_or_task_id_required")
        return self.store.status(str(task_id))


def _read_json(raw: str, name: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name}_invalid_json") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{name}_object_required")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m alyx_interaction_runtime.native_owner.bridge")
    parser.add_argument("--db", default=str(native_owner_db_path()))
    parser.add_argument("--lease-ms", type=int, default=120_000)
    commands = parser.add_subparsers(dest="command", required=True)
    opened = commands.add_parser("open")
    opened.add_argument("--task-id", required=True)
    opened.add_argument("--task")
    action = commands.add_parser("action")
    action.add_argument("--token", required=True)
    action.add_argument("--action-id", required=True)
    action.add_argument("--arguments", required=True)
    finish = commands.add_parser("finish")
    finish.add_argument("--token", required=True)
    finish.add_argument("--state", required=True)
    finish.add_argument("--result", default="{}")
    status = commands.add_parser("status")
    status_group = status.add_mutually_exclusive_group(required=True)
    status_group.add_argument("--token")
    status_group.add_argument("--task-id")
    args = parser.parse_args(argv)

    store = NativeTaskStore.open(args.db)
    bridge = NativeBridge(store, lease_ms=args.lease_ms)
    try:
        if args.command == "open":
            output = bridge.open(args.task_id, _read_json(args.task, "task") if args.task else None)
        elif args.command == "action":
            output = bridge.action(args.token, args.action_id, _read_json(args.arguments, "arguments"))
        elif args.command == "finish":
            output = bridge.finish(args.token, args.state, _read_json(args.result, "result"))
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
