from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Mapping

from .contracts import NativeTaskSpec, NativeTerminalReceipt, canonical_json


class NativeTaskConflict(RuntimeError):
    pass


class NativeTaskStore:
    """Durable single-lane task owner with generation fencing.

    An expired LEASED task may be reclaimed because no effects are allowed before
    RUNNING. An expired RUNNING task is quarantined as HELD_AMBIGUOUS and is never
    replayed automatically.
    """

    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA busy_timeout=10000")
        self._init_schema()

    @classmethod
    def open(cls, path: str) -> "NativeTaskStore":
        db = sqlite3.connect(path, timeout=10, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        return cls(db)

    @classmethod
    def open_readonly(cls, path: str) -> "NativeTaskStore":
        from pathlib import Path
        db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        store = cls.__new__(cls)
        store.db = db
        return store

    def _init_schema(self) -> None:
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS native_tasks (
                task_id TEXT PRIMARY KEY,
                task_type TEXT NOT NULL,
                business_id TEXT NOT NULL,
                dispatch_id TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                payload_sha256 TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('QUEUED','LEASED','RUNNING','SUCCEEDED','FAILED','CANCELLED','HELD_AMBIGUOUS')),
                claim_owner TEXT NOT NULL DEFAULT '',
                claim_epoch INTEGER NOT NULL DEFAULT 0,
                lease_expires_at_ms INTEGER,
                created_at_ms INTEGER NOT NULL,
                updated_at_ms INTEGER NOT NULL,
                terminal_receipt_json TEXT,
                UNIQUE(task_type, business_id, dispatch_id)
            );
            CREATE INDEX IF NOT EXISTS native_tasks_claim_lane
                ON native_tasks(state, lease_expires_at_ms, created_at_ms, task_id);
            CREATE TABLE IF NOT EXISTS native_tool_invocations (
                invocation_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES native_tasks(task_id),
                claim_epoch INTEGER NOT NULL,
                tool_call_id TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                arguments_sha256 TEXT NOT NULL,
                arguments_json TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('STARTED','SUCCEEDED','FAILED_NOT_EXECUTED','UNKNOWN')),
                result_json TEXT,
                error_text TEXT NOT NULL DEFAULT '',
                created_at_ms INTEGER NOT NULL,
                updated_at_ms INTEGER NOT NULL,
                UNIQUE(task_id, claim_epoch, tool_call_id)
            );
        """)
        self.db.execute("""CREATE TABLE IF NOT EXISTS native_operator_releases (
            task_id TEXT NOT NULL REFERENCES native_tasks(task_id),
            claim_epoch INTEGER NOT NULL,
            receipt_json TEXT NOT NULL,
            PRIMARY KEY(task_id, claim_epoch)
        )""")
        self.db.commit()

        try:
            self.db.execute('BEGIN IMMEDIATE')
            columns = {row['name'] for row in self.db.execute('PRAGMA table_info(native_tool_invocations)')}
            if 'executor_json' not in columns:
                self.db.execute("ALTER TABLE native_tool_invocations ADD COLUMN executor_json TEXT NOT NULL DEFAULT '{}'")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def recovery_candidates(self) -> list[dict[str, Any]]:
        return [self._row(row) for row in self.db.execute(
            "SELECT * FROM native_tasks WHERE state IN ('RUNNING','HELD_AMBIGUOUS') ORDER BY created_at_ms"
        )]

    def quarantine_idle(self, task_id: str, *, claim_epoch: int, cutoff_ms: int) -> dict[str, Any] | None:
        """Fence the old token atomically before a timeout reaper touches processes."""
        try:
            self.db.execute('BEGIN IMMEDIATE')
            row = self._get(task_id)
            activity = self.db.execute(
                'SELECT MAX(updated_at_ms) FROM native_tool_invocations WHERE task_id=? AND claim_epoch=?',
                (task_id, claim_epoch),
            ).fetchone()[0] or 0
            if (row['claim_epoch'] != claim_epoch or row['state'] not in {'RUNNING', 'HELD_AMBIGUOUS'}
                    or max(row['updated_at_ms'], activity) > cutoff_ms):
                self.db.commit()
                return None
            if row['state'] == 'RUNNING' or not row['terminal_receipt_json']:
                receipt = NativeTerminalReceipt(
                    task_id=task_id, task_type=row['task_type'], business_id=row['business_id'],
                    dispatch_id=row['dispatch_id'], claim_epoch=claim_epoch,
                    payload_sha256=row['payload_sha256'], terminal_state='HELD_AMBIGUOUS',
                    result={'action': 'lifecycle_hold', 'terminal': True, 'ok': False,
                            'status': 'native_idle_timeout'},
                    evidence={'source': 'native_idle_timeout', 'cutoff_ms': cutoff_ms},
                ).as_dict()
                self.db.execute(
                    "UPDATE native_tasks SET state='HELD_AMBIGUOUS',claim_owner='',lease_expires_at_ms=NULL,"
                    'terminal_receipt_json=? WHERE task_id=?', (canonical_json(receipt), task_id),
                )
            value = self.status(task_id)
            self.db.commit()
            return value
        except Exception:
            self.db.rollback()
            raise

    def record_executor(self, invocation_id: str, identity: Mapping[str, Any]) -> None:
        # Called before desktop effects, while the same claim is still live.
        try:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute('SELECT * FROM native_tool_invocations WHERE invocation_id=?', (invocation_id,)).fetchone()
            task = self._get(row['task_id'])
            self.assert_live_claim(row['task_id'], task['claim_owner'], row['claim_epoch'])
            self.db.execute('UPDATE native_tool_invocations SET executor_json=? WHERE invocation_id=?',
                            (canonical_json(identity), invocation_id))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    @staticmethod
    def _now_ms() -> int:
        return int(time.time() * 1000)

    def enqueue(self, spec: NativeTaskSpec, *, now_ms: int | None = None) -> dict[str, Any]:
        now = self._now_ms() if now_ms is None else int(now_ms)
        payload_json = canonical_json(spec.payload)
        try:
            self.db.execute("BEGIN IMMEDIATE")
            existing = self.db.execute(
                "SELECT * FROM native_tasks WHERE task_id=? OR (task_type=? AND business_id=? AND dispatch_id=?)",
                (spec.task_id, spec.task_type, spec.business_id, spec.dispatch_id),
            ).fetchone()
            if existing is not None:
                exact = (
                    existing["task_id"] == spec.task_id
                    and existing["task_type"] == spec.task_type
                    and existing["business_id"] == spec.business_id
                    and existing["dispatch_id"] == spec.dispatch_id
                    and existing["payload_sha256"] == spec.payload_sha256
                    and existing["payload_json"] == payload_json
                )
                if not exact:
                    raise NativeTaskConflict("native_task_identity_conflict")
                result = self._row(existing)
            else:
                self.db.execute(
                    """INSERT INTO native_tasks(
                        task_id,task_type,business_id,dispatch_id,payload_json,payload_sha256,
                        state,created_at_ms,updated_at_ms
                    ) VALUES (?,?,?,?,?,?,'QUEUED',?,?)""",
                    (spec.task_id, spec.task_type, spec.business_id, spec.dispatch_id,
                     payload_json, spec.payload_sha256, now, now),
                )
                result = self._row(self._get(spec.task_id))
            self.db.commit()
            return result
        except Exception:
            self.db.rollback()
            raise

    def get_operator_release(self, task_id: str, claim_epoch: int) -> dict[str, Any] | None:
        row = self.db.execute(
            "SELECT receipt_json FROM native_operator_releases WHERE task_id=? AND claim_epoch=?",
            (task_id, claim_epoch),
        ).fetchone()
        return None if row is None else json.loads(row["receipt_json"])

    def tool_invocations(self, task_id: str, claim_epoch: int) -> list[dict[str, Any]]:
        """Return the durable invocation rows for one exact task generation."""
        rows = self.db.execute(
            "SELECT * FROM native_tool_invocations WHERE task_id=? AND claim_epoch=? ORDER BY rowid",
            (str(task_id), int(claim_epoch)),
        ).fetchall()
        return [dict(row) for row in rows]

    def action_receipt(self, task_id: str, claim_epoch: int, tool_call_id: str) -> dict[str, Any] | None:
        """Look up a tool call after its executor has exited."""
        row = self.db.execute(
            """SELECT task.state AS task_state, call.state AS call_state, call.result_json,
                      EXISTS(SELECT 1 FROM native_tool_invocations pending
                             WHERE pending.task_id = task.task_id
                               AND pending.state IN ('STARTED', 'UNKNOWN')) AS unresolved
               FROM native_tasks task
               LEFT JOIN native_tool_invocations call ON call.task_id = task.task_id
                   AND call.claim_epoch = task.claim_epoch AND call.tool_call_id = ?
               WHERE task.task_id = ? AND task.claim_epoch = ?""",
            (tool_call_id, task_id, claim_epoch),
        ).fetchone()
        if row is None:
            return None
        if row["call_state"] == "SUCCEEDED":
            return {"state": "SUCCEEDED", "result": json.loads(row["result_json"])}
        if row["unresolved"]:
            return {"state": "UNRESOLVED"}
        if row["task_state"] == "RUNNING":
            return {"state": row["call_state"] or "NOT_STARTED"}
        return None

    def operator_release(
        self, task_id: str, expected_claim_epoch: int, *, operator: str, reason: str,
        quiescence_evidence: str = "", now_ms: int | None = None,
    ) -> dict[str, Any]:
        """Record an operator's external quiescence decision; never replay or rewrite history."""
        if not isinstance(task_id, str) or not task_id.strip() or task_id != task_id.strip():
            raise ValueError("task_id_required")
        if isinstance(expected_claim_epoch, bool) or not isinstance(expected_claim_epoch, int) or expected_claim_epoch < 0:
            raise ValueError("valid_claim_epoch_required")
        if (
            not isinstance(operator, str) or not operator.strip()
            or not isinstance(reason, str) or not reason.strip()
            or not isinstance(quiescence_evidence, str)
        ):
            raise ValueError("operator_and_reason_required")
        quiescence = quiescence_evidence.strip()
        now = self._now_ms() if now_ms is None else int(now_ms)
        try:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._get(task_id)
            if row["claim_epoch"] != expected_claim_epoch:
                raise NativeTaskConflict("operator_release_epoch_conflict")
            existing = self.get_operator_release(task_id, expected_claim_epoch)
            if existing is not None:
                if (
                    existing["operator"] != operator
                    or existing["reason"] != reason
                    or str(existing.get("quiescence_evidence") or "") != quiescence
                ):
                    raise NativeTaskConflict("operator_release_receipt_conflict")
                self.db.commit()
                return existing
            malformed_cancelled = row["state"] == "CANCELLED" and (
                row["claim_owner"] != "" or row["lease_expires_at_ms"] is not None
                or row["terminal_receipt_json"] is None
            )
            if row["state"] != "HELD_AMBIGUOUS" and not malformed_cancelled:
                raise NativeTaskConflict("operator_release_not_eligible")
            invocations = self.db.execute(
                "SELECT * FROM native_tool_invocations WHERE task_id=? ORDER BY rowid", (task_id,),
            ).fetchall()
            receipt = {"task_id": task_id, "claim_epoch": expected_claim_epoch, "operator": operator,
                       "reason": reason, "quiescence_evidence": quiescence,
                       "released_at_ms": now, "prior_task": dict(row),
                       "prior_invocations": [dict(invocation) for invocation in invocations]}
            self.db.execute("INSERT INTO native_operator_releases VALUES (?,?,?)",
                            (task_id, expected_claim_epoch, canonical_json(receipt)))
            self.db.commit()
            return receipt
        except Exception:
            self.db.rollback()
            raise

    def claim(self, owner: str, *, now_ms: int | None = None, lease_ms: int = 30_000) -> dict[str, Any] | None:
        return self._claim(owner, task_id=None, now_ms=now_ms, lease_ms=lease_ms)

    def claim_task(
        self, task_id: str, owner: str, *, now_ms: int | None = None, lease_ms: int = 30_000,
    ) -> dict[str, Any] | None:
        """Claim only ``task_id`` without consuming another queued lane item."""
        normalized_task_id = str(task_id).strip()
        if not normalized_task_id:
            raise ValueError("task_id_required")
        return self._claim(owner, task_id=normalized_task_id, now_ms=now_ms, lease_ms=lease_ms)

    def _claim(
        self, owner: str, *, task_id: str | None, now_ms: int | None, lease_ms: int,
    ) -> dict[str, Any] | None:
        owner = str(owner).strip()
        if not owner or lease_ms < 1:
            raise ValueError("valid_owner_and_lease_required")
        now = self._now_ms() if now_ms is None else int(now_ms)
        try:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute(
                """UPDATE native_tasks SET state='HELD_AMBIGUOUS',claim_owner='',lease_expires_at_ms=NULL,updated_at_ms=?
                   WHERE state='RUNNING' AND lease_expires_at_ms IS NOT NULL AND lease_expires_at_ms < ?""",
                (now, now),
            )
            # One physical desktop is shared by every business task. A live
            # claim, quarantined outcome, or inconsistent terminal claim must
            # block a different task; expiry alone cannot prove UI quiescence.
            occupied = self.db.execute(
                """SELECT 1 FROM native_tasks t WHERE
                   (state IN ('RUNNING','HELD_AMBIGUOUS')
                   OR (state='LEASED' AND lease_expires_at_ms IS NOT NULL AND lease_expires_at_ms >= ?)
                   OR (state IN ('SUCCEEDED','FAILED','CANCELLED') AND
                       (claim_owner != '' OR lease_expires_at_ms IS NOT NULL OR terminal_receipt_json IS NULL)))
                   AND NOT (t.state IN ('HELD_AMBIGUOUS','CANCELLED') AND EXISTS (SELECT 1 FROM native_operator_releases r
                                   WHERE r.task_id=t.task_id AND r.claim_epoch=t.claim_epoch))
                   LIMIT 1""", (now,),
            ).fetchone()
            if occupied is not None:
                self.db.commit()
                return None
            if task_id is None:
                row = self.db.execute(
                    """SELECT task_id FROM native_tasks
                       WHERE state='QUEUED' OR (state='LEASED' AND lease_expires_at_ms < ?)
                       ORDER BY created_at_ms,task_id LIMIT 1""",
                    (now,),
                ).fetchone()
            else:
                row = self.db.execute(
                    """SELECT task_id FROM native_tasks WHERE task_id=?
                       AND (state='QUEUED' OR (state='LEASED' AND lease_expires_at_ms < ?))""",
                    (task_id, now),
                ).fetchone()
            if row is None:
                self.db.commit()
                return None
            claimed_task_id = str(row["task_id"])
            self.db.execute(
                """UPDATE native_tasks SET state='LEASED',claim_owner=?,claim_epoch=claim_epoch+1,
                   lease_expires_at_ms=?,updated_at_ms=? WHERE task_id=?""",
                (owner, now + lease_ms, now, claimed_task_id),
            )
            claimed = self._row(self._get(claimed_task_id))
            self.db.commit()
            return claimed
        except Exception:
            self.db.rollback()
            raise

    def start(self, task_id: str, owner: str, claim_epoch: int, *, now_ms: int | None = None, lease_ms: int = 30_000) -> dict[str, Any]:
        return self._lease_transition(task_id, owner, claim_epoch, "LEASED", "RUNNING", now_ms, lease_ms)

    def heartbeat(self, task_id: str, owner: str, claim_epoch: int, *, now_ms: int | None = None, lease_ms: int = 30_000) -> dict[str, Any]:
        return self._lease_transition(task_id, owner, claim_epoch, "RUNNING", "RUNNING", now_ms, lease_ms)

    def _lease_transition(self, task_id: str, owner: str, claim_epoch: int, expected: str, target: str, now_ms: int | None, lease_ms: int) -> dict[str, Any]:
        now = self._now_ms() if now_ms is None else int(now_ms)
        if lease_ms < 1:
            raise ValueError("valid_lease_required")
        try:
            self.db.execute("BEGIN IMMEDIATE")
            if expected == 'LEASED':
                occupied = self.db.execute(
                    """SELECT 1 FROM native_tasks t WHERE task_id != ? AND
                       (state IN ('RUNNING','HELD_AMBIGUOUS') OR
                        (state='LEASED' AND lease_expires_at_ms IS NOT NULL AND lease_expires_at_ms >= ?) OR
                        (state IN ('SUCCEEDED','FAILED','CANCELLED') AND
                         (claim_owner != '' OR lease_expires_at_ms IS NOT NULL OR terminal_receipt_json IS NULL)))
                       AND NOT (t.state IN ('HELD_AMBIGUOUS','CANCELLED') AND EXISTS (SELECT 1 FROM native_operator_releases r
                                       WHERE r.task_id=t.task_id AND r.claim_epoch=t.claim_epoch))
                       LIMIT 1""", (task_id, now),
                ).fetchone()
                if occupied is not None:
                    raise NativeTaskConflict('native_desktop_lane_occupied')
            changed = self.db.execute(
                """UPDATE native_tasks SET state=?,lease_expires_at_ms=?,updated_at_ms=?
                   WHERE task_id=? AND state=? AND claim_owner=? AND claim_epoch=?
                     AND lease_expires_at_ms IS NOT NULL AND lease_expires_at_ms >= ?
                     AND NOT EXISTS (SELECT 1 FROM native_operator_releases r
                                     WHERE r.task_id=native_tasks.task_id AND r.claim_epoch=native_tasks.claim_epoch)""",
                (target, now + lease_ms, now, task_id, expected, owner, claim_epoch, now),
            ).rowcount
            if changed != 1:
                raise NativeTaskConflict("stale_or_invalid_native_task_claim")
            result = self._row(self._get(task_id))
            self.db.commit()
            return result
        except Exception:
            self.db.rollback()
            raise

    def terminal(
        self,
        task_id: str,
        owner: str,
        claim_epoch: int,
        terminal_state: str,
        result: Mapping[str, Any],
        evidence: Mapping[str, Any],
        *,
        now_ms: int | None = None,
        expected_terminal_invocation_id: str | None = None,
        allow_expired_operator_hold: bool = False,
    ) -> dict[str, Any]:
        now = self._now_ms() if now_ms is None else int(now_ms)
        try:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._get(task_id)
            if self.get_operator_release(task_id, claim_epoch) is not None:
                raise NativeTaskConflict("native_task_operator_released")
            receipt = NativeTerminalReceipt(
                task_id=row["task_id"], task_type=row["task_type"], business_id=row["business_id"],
                dispatch_id=row["dispatch_id"], claim_epoch=int(claim_epoch), payload_sha256=row["payload_sha256"],
                terminal_state=terminal_state, result=result, evidence=evidence,
            ).as_dict()
            receipt_json = canonical_json(receipt)
            existing = row["terminal_receipt_json"]
            if existing is not None:
                if existing != receipt_json:
                    raise NativeTaskConflict("terminal_receipt_conflict")
                self.db.commit()
                return json.loads(existing)
            if (
                row["state"] != "RUNNING"
                or row["claim_owner"] != owner
                or int(row["claim_epoch"]) != int(claim_epoch)
                or row["lease_expires_at_ms"] is None
                or (int(row["lease_expires_at_ms"]) < now and not (
                    allow_expired_operator_hold
                    and terminal_state == "HELD_AMBIGUOUS"
                    and result.get("action") == "lifecycle_hold"
                    and result.get("terminal") is True
                    and evidence.get("source") == "native_operator_hold"
                    and str(evidence.get("operator") or "").strip()
                    and str(evidence.get("reason") or "").strip()
                    and str(evidence.get("quiescence_evidence") or "").strip()
                    and evidence.get("expected_claim_owner") == owner
                ))
            ):
                raise NativeTaskConflict("stale_or_invalid_native_task_claim")
            if expected_terminal_invocation_id is not None:
                latest = self.db.execute(
                    "SELECT invocation_id, state FROM native_tool_invocations WHERE task_id=? AND claim_epoch=? ORDER BY rowid DESC LIMIT 1",
                    (task_id, claim_epoch),
                ).fetchone()
                if latest is None or latest['invocation_id'] != expected_terminal_invocation_id or latest['state'] != 'SUCCEEDED':
                    raise NativeTaskConflict('native_terminal_invocation_changed')
            unresolved = self.db.execute(
                "SELECT 1 FROM native_tool_invocations WHERE task_id=? AND claim_epoch=? "
                "AND state IN ('STARTED','UNKNOWN') LIMIT 1",
                (task_id, claim_epoch),
            ).fetchone()
            if terminal_state != "HELD_AMBIGUOUS" and unresolved is not None:
                raise NativeTaskConflict("native_task_has_unresolved_tool_invocation")
            self.db.execute(
                """UPDATE native_tasks SET state=?,claim_owner='',lease_expires_at_ms=NULL,
                   terminal_receipt_json=?,updated_at_ms=? WHERE task_id=?""",
                (terminal_state, receipt_json, now, task_id),
            )
            self.db.commit()
            return receipt
        except Exception:
            self.db.rollback()
            raise

    def cancel_queued(
        self,
        task_id: str,
        *,
        expected_task_type: str,
        expected_business_id: str,
        expected_dispatch_id: str,
        expected_payload_sha256: str,
        result: Mapping[str, Any],
        evidence: Mapping[str, Any],
        expected_claim_owner: str = '',
        expected_claim_epoch: int = 0,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        """Cancel one exact task before execution without inventing execution.

        Only a pristine QUEUED row or an exact LEASED prestart claim with no
        invocation history is eligible.
        The complete persisted identity is required so a stale DSH receipt
        cannot cancel a different queued task.
        """
        requested = str(task_id or '').strip()
        expected = {
            'task_type': str(expected_task_type or '').strip(),
            'business_id': str(expected_business_id or '').strip(),
            'dispatch_id': str(expected_dispatch_id or '').strip(),
            'payload_sha256': str(expected_payload_sha256 or '').strip(),
        }
        if not requested or any(not value for value in expected.values()):
            raise ValueError('queued_cancel_identity_required')
        if not isinstance(result, Mapping) or not isinstance(evidence, Mapping):
            raise ValueError('queued_cancel_receipt_object_required')
        now = self._now_ms() if now_ms is None else int(now_ms)
        try:
            self.db.execute('BEGIN IMMEDIATE')
            row = self._get(requested)
            if any(str(row[key]) != value for key, value in expected.items()):
                raise NativeTaskConflict('queued_cancel_identity_conflict')
            receipt = NativeTerminalReceipt(
                task_id=row['task_id'], task_type=row['task_type'], business_id=row['business_id'],
                dispatch_id=row['dispatch_id'], claim_epoch=int(expected_claim_epoch), payload_sha256=row['payload_sha256'],
                terminal_state='CANCELLED', result=result, evidence=evidence,
            ).as_dict()
            receipt_json = canonical_json(receipt)
            existing = row['terminal_receipt_json']
            if existing is not None:
                if row['state'] != 'CANCELLED' or existing != receipt_json:
                    raise NativeTaskConflict('terminal_receipt_conflict')
                self.db.commit()
                return json.loads(existing)
            queued = (row['state'] == 'QUEUED' and row['claim_owner'] == ''
                      and int(row['claim_epoch']) == 0 and row['lease_expires_at_ms'] is None
                      and not expected_claim_owner and expected_claim_epoch == 0)
            leased = (row['state'] == 'LEASED' and bool(expected_claim_owner)
                      and row['claim_owner'] == expected_claim_owner
                      and int(row['claim_epoch']) == expected_claim_epoch and expected_claim_epoch > 0)
            if not (queued or leased):
                raise NativeTaskConflict('queued_cancel_not_pristine')
            invocation = self.db.execute(
                'SELECT 1 FROM native_tool_invocations WHERE task_id=? LIMIT 1', (requested,),
            ).fetchone()
            if invocation is not None:
                raise NativeTaskConflict('queued_cancel_has_tool_invocation')
            self.db.execute(
                """UPDATE native_tasks SET state='CANCELLED',claim_owner='',lease_expires_at_ms=NULL,
                   terminal_receipt_json=?,updated_at_ms=? WHERE task_id=?""",
                (receipt_json, now, requested),
            )
            self.db.commit()
            return receipt
        except Exception:
            self.db.rollback()
            raise

    def assert_live_claim(self, task_id: str, owner: str, claim_epoch: int, *, now_ms: int | None = None) -> dict[str, Any]:
        now = self._now_ms() if now_ms is None else int(now_ms)
        row = self._get(task_id)
        if (
            self.get_operator_release(task_id, claim_epoch) is not None
            or row["state"] != "RUNNING" or row["claim_owner"] != owner
            or int(row["claim_epoch"]) != int(claim_epoch)
            or row["lease_expires_at_ms"] is None or int(row["lease_expires_at_ms"]) < now
        ):
            raise NativeTaskConflict("stale_or_invalid_native_task_claim")
        return self._row(row)

    def begin_tool_invocation(
        self, task_id: str, owner: str, claim_epoch: int, tool_call_id: str,
        tool_name: str, arguments: Mapping[str, Any], *, invocation_id: str,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        now = self._now_ms() if now_ms is None else int(now_ms)
        arguments_json = canonical_json(arguments)
        import hashlib
        arguments_sha256 = hashlib.sha256(arguments_json.encode("utf-8")).hexdigest()
        try:
            self.db.execute("BEGIN IMMEDIATE")
            self.assert_live_claim(task_id, owner, claim_epoch, now_ms=now)
            existing = self.db.execute(
                "SELECT * FROM native_tool_invocations WHERE task_id=? AND claim_epoch=? AND tool_call_id=?",
                (task_id, claim_epoch, str(tool_call_id)),
            ).fetchone()
            if existing is not None:
                if existing["tool_name"] != tool_name or existing["arguments_sha256"] != arguments_sha256:
                    raise NativeTaskConflict("native_tool_call_identity_conflict")
                result = {**self._invocation_row(existing), "_new": False}
            else:
                busy = self.db.execute(
                    "SELECT 1 FROM native_tool_invocations WHERE task_id=? AND state IN ('STARTED','UNKNOWN') LIMIT 1",
                    (task_id,),
                ).fetchone()
                if busy is not None:
                    raise NativeTaskConflict('native_desktop_action_unresolved')
                self.db.execute(
                    """INSERT INTO native_tool_invocations(invocation_id,task_id,claim_epoch,tool_call_id,tool_name,
                       arguments_sha256,arguments_json,state,created_at_ms,updated_at_ms)
                       VALUES (?,?,?,?,?,?,?,'STARTED',?,?)""",
                    (invocation_id, task_id, claim_epoch, str(tool_call_id), tool_name,
                     arguments_sha256, arguments_json, now, now),
                )
                result = {**self._invocation_row(self.db.execute(
                    "SELECT * FROM native_tool_invocations WHERE invocation_id=?", (invocation_id,),
                ).fetchone()), "_new": True}
            self.db.commit()
            return result
        except Exception:
            self.db.rollback()
            raise

    def finish_tool_invocation(
        self, invocation_id: str, state: str, *, result: Mapping[str, Any] | None = None,
        error: str = "", now_ms: int | None = None,
    ) -> dict[str, Any]:
        if state not in {"SUCCEEDED", "FAILED_NOT_EXECUTED", "UNKNOWN"}:
            raise ValueError("invalid_tool_invocation_terminal_state")
        now = self._now_ms() if now_ms is None else int(now_ms)
        result_json = canonical_json(result) if result is not None else None
        try:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT * FROM native_tool_invocations WHERE invocation_id=?", (invocation_id,)).fetchone()
            if row is None:
                raise NativeTaskConflict("native_tool_invocation_not_found")
            if self.get_operator_release(row["task_id"], row["claim_epoch"]) is not None:
                raise NativeTaskConflict("native_task_operator_released")
            if row["state"] != "STARTED":
                if row["state"] != state or row["result_json"] != result_json or row["error_text"] != str(error):
                    raise NativeTaskConflict("native_tool_invocation_receipt_conflict")
                self.db.commit()
                return self._invocation_row(row)
            self.db.execute(
                "UPDATE native_tool_invocations SET state=?,result_json=?,error_text=?,updated_at_ms=? WHERE invocation_id=?",
                (state, result_json, str(error), now, invocation_id),
            )
            value = self._invocation_row(self.db.execute("SELECT * FROM native_tool_invocations WHERE invocation_id=?", (invocation_id,)).fetchone())
            self.db.commit()
            return value
        except Exception:
            self.db.rollback()
            raise

    def unresolved_tool_invocations(self, task_id: str, claim_epoch: int) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT * FROM native_tool_invocations WHERE task_id=? AND claim_epoch=? AND state IN ('STARTED','UNKNOWN') ORDER BY created_at_ms",
            (task_id, claim_epoch),
        ).fetchall()
        return [self._invocation_row(row) for row in rows]

    def status(self, task_id: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM native_tasks WHERE task_id=?", (task_id,)).fetchone()
        return None if row is None else self._row(row)

    def _get(self, task_id: str) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM native_tasks WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise NativeTaskConflict("native_task_not_found")
        return row

    @staticmethod
    def _invocation_row(row: sqlite3.Row) -> dict[str, Any]:
        value = dict(row)
        value["arguments"] = json.loads(value.pop("arguments_json"))
        result = value.pop("result_json")
        value["result"] = None if result is None else json.loads(result)
        return value

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        value = dict(row)
        value["payload"] = json.loads(value.pop("payload_json"))
        receipt = value.pop("terminal_receipt_json")
        value["terminal_receipt"] = None if receipt is None else json.loads(receipt)
        return value
