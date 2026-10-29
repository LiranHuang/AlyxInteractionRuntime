"""Durable task ownership for model adapters; transport and delivery stay separate."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from typing import Any


class TaskConflict(ValueError):
    pass


class AirTaskStore:
    def __init__(self, connection: sqlite3.Connection):
        self.db = connection
        self.db.execute('''CREATE TABLE IF NOT EXISTS air_tasks (
            task_id TEXT PRIMARY KEY, account TEXT NOT NULL, session_id TEXT NOT NULL,
            payload TEXT NOT NULL, state TEXT NOT NULL, owner TEXT, reply TEXT,
            backend_session_id TEXT, created_at_ms INTEGER NOT NULL DEFAULT 0,
            updated_at_ms INTEGER NOT NULL DEFAULT 0,
            delivery_context TEXT NOT NULL DEFAULT '{}',
            delivery_state TEXT NOT NULL DEFAULT 'waiting_result',
            delivery_owner TEXT, delivery_payload TEXT,
            delivery_receipt TEXT, delivery_error TEXT,
            failure_reason TEXT,
            delivery_attempts INTEGER NOT NULL DEFAULT 0,
            delivery_updated_at_ms INTEGER NOT NULL DEFAULT 0
        )''')
        columns = {str(row[1]) for row in self.db.execute('PRAGMA table_info(air_tasks)')}
        for name, declaration in (
            ('backend_session_id', 'TEXT'),
            ('created_at_ms', 'INTEGER NOT NULL DEFAULT 0'),
            ('updated_at_ms', 'INTEGER NOT NULL DEFAULT 0'),
            ('delivery_context', "TEXT NOT NULL DEFAULT '{}'"),
            ('delivery_state', "TEXT NOT NULL DEFAULT 'waiting_result'"),
            ('delivery_owner', 'TEXT'),
            ('delivery_payload', 'TEXT'),
            ('delivery_receipt', 'TEXT'),
            ('delivery_error', 'TEXT'),
            ('failure_reason', 'TEXT'),
            ('delivery_attempts', 'INTEGER NOT NULL DEFAULT 0'),
            ('delivery_updated_at_ms', 'INTEGER NOT NULL DEFAULT 0'),
        ):
            if name not in columns:
                self.db.execute(f'ALTER TABLE air_tasks ADD COLUMN {name} {declaration}')
        self.db.execute('''CREATE TABLE IF NOT EXISTS air_session_bindings (
            account TEXT NOT NULL, session_id TEXT NOT NULL, owner TEXT NOT NULL,
            backend_session_id TEXT NOT NULL, updated_at_ms INTEGER NOT NULL,
            PRIMARY KEY(account, session_id)
        )''')
        self.db.execute('''CREATE TABLE IF NOT EXISTS air_conversations (
            account TEXT NOT NULL, conversation_id TEXT NOT NULL,
            session_id TEXT NOT NULL, generation INTEGER NOT NULL,
            reset_revision INTEGER NOT NULL DEFAULT 0,
            model_override TEXT, updated_at_ms INTEGER NOT NULL,
            PRIMARY KEY(account, conversation_id),
            UNIQUE(account, session_id)
        )''')
        self.db.execute("""UPDATE air_tasks SET delivery_state='pending'
                           WHERE state='completed' AND delivery_state='waiting_result'""")
        self.db.commit()

    @staticmethod
    def _now_ms() -> int:
        return int(time.time() * 1000)

    @staticmethod
    def _identifier(value: Any, name: str) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > 256 or any(ord(char) < 32 for char in value):
            raise ValueError(f'invalid {name}')
        return value.strip()

    @staticmethod
    def _rotated_session_id(conversation_id: str, generation: int) -> str:
        suffix = f':v{generation}'
        if len(conversation_id) + len(suffix) <= 256:
            return f'{conversation_id}{suffix}'
        digest = hashlib.sha256(conversation_id.encode('utf-8')).hexdigest()[:32]
        return f'conversation:{digest}{suffix}'

    def _ensure_conversation_locked(self, account: str, conversation_id: str) -> tuple[str, int, int, str]:
        row = self.db.execute(
            '''SELECT session_id,generation,reset_revision,model_override
                 FROM air_conversations WHERE account=? AND conversation_id=?''',
            (account, conversation_id),
        ).fetchone()
        if row is None:
            now_ms = self._now_ms()
            self.db.execute(
                '''INSERT INTO air_conversations(
                       account,conversation_id,session_id,generation,reset_revision,updated_at_ms
                   ) VALUES(?,?,?,?,?,?)''',
                (account, conversation_id, conversation_id, 1, 0, now_ms),
            )
            return conversation_id, 1, 0, ''
        return str(row[0]), int(row[1]), int(row[2]), str(row[3] or '')

    @staticmethod
    def _conversation_result(
        conversation_id: str,
        session_id: str,
        generation: int,
        reset_revision: int,
        model_override: str,
    ) -> dict[str, Any]:
        return {
            'conversation_id': conversation_id,
            'session_id': session_id,
            'generation': generation,
            'reset_revision': reset_revision,
            'model_override': model_override,
        }

    def resolve_conversation(self, account: str, conversation_id: str) -> dict[str, Any]:
        account = self._identifier(account, 'account')
        conversation_id = self._identifier(conversation_id, 'conversation')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            session_id, generation, reset_revision, model_override = self._ensure_conversation_locked(
                account, conversation_id,
            )
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return self._conversation_result(
            conversation_id, session_id, generation, reset_revision, model_override,
        )

    def rotate_conversation(self, account: str, conversation_id: str) -> dict[str, Any]:
        account = self._identifier(account, 'account')
        conversation_id = self._identifier(conversation_id, 'conversation')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            previous_session_id, generation, _reset_revision, model_override = self._ensure_conversation_locked(
                account, conversation_id,
            )
            generation += 1
            session_id = self._rotated_session_id(conversation_id, generation)
            now_ms = self._now_ms()
            self.db.execute(
                '''UPDATE air_conversations
                      SET session_id=?,generation=?,reset_revision=0,updated_at_ms=?
                    WHERE account=? AND conversation_id=?''',
                (session_id, generation, now_ms, account, conversation_id),
            )
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        result = self._conversation_result(conversation_id, session_id, generation, 0, model_override)
        result['previous_session_id'] = previous_session_id
        return result

    def reset_conversation(self, account: str, conversation_id: str) -> dict[str, Any]:
        """Reset backend context without changing AIR's logical session id."""
        account = self._identifier(account, 'account')
        conversation_id = self._identifier(conversation_id, 'conversation')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            session_id, generation, reset_revision, model_override = self._ensure_conversation_locked(
                account, conversation_id,
            )
            now_ms = self._now_ms()
            cancelled = self.db.execute(
                '''UPDATE air_tasks
                      SET state='cancelled',owner=NULL,backend_session_id=NULL,updated_at_ms=?
                    WHERE account=? AND session_id=?
                      AND (state IN ('pending','claimed')
                           OR (state='completed' AND delivery_state!='delivered'))''',
                (now_ms, account, session_id),
            ).rowcount
            self.db.execute(
                'DELETE FROM air_session_bindings WHERE account=? AND session_id=?',
                (account, session_id),
            )
            reset_revision += 1
            self.db.execute(
                '''UPDATE air_conversations SET reset_revision=?,updated_at_ms=?
                    WHERE account=? AND conversation_id=?''',
                (reset_revision, now_ms, account, conversation_id),
            )
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        result = self._conversation_result(
            conversation_id, session_id, generation, reset_revision, model_override,
        )
        result['cancelled_tasks'] = int(cancelled)
        return result

    def stop_conversation(self, account: str, conversation_id: str) -> dict[str, Any]:
        account = self._identifier(account, 'account')
        conversation_id = self._identifier(conversation_id, 'conversation')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            session_id, generation, reset_revision, model_override = self._ensure_conversation_locked(
                account, conversation_id,
            )
            now_ms = self._now_ms()
            cancelled = self.db.execute(
                '''UPDATE air_tasks SET state='cancelled',owner=NULL,updated_at_ms=?
                    WHERE account=? AND session_id=?
                      AND (state IN ('pending','claimed')
                           OR (state='completed' AND delivery_state!='delivered'))''',
                (now_ms, account, session_id),
            ).rowcount
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        result = self._conversation_result(
            conversation_id, session_id, generation, reset_revision, model_override,
        )
        result['cancelled_tasks'] = int(cancelled)
        return result

    def set_conversation_model(self, account: str, conversation_id: str, model_id: str) -> dict[str, Any]:
        account = self._identifier(account, 'account')
        conversation_id = self._identifier(conversation_id, 'conversation')
        model_id = self._identifier(model_id, 'model')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            session_id, generation, reset_revision, _current_model = self._ensure_conversation_locked(
                account, conversation_id,
            )
            self.db.execute(
                '''UPDATE air_conversations SET model_override=?,updated_at_ms=?
                    WHERE account=? AND conversation_id=?''',
                (model_id, self._now_ms(), account, conversation_id),
            )
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return self._conversation_result(
            conversation_id, session_id, generation, reset_revision, model_id,
        )

    def conversation_status(self, account: str, conversation_id: str) -> dict[str, Any]:
        account = self._identifier(account, 'account')
        conversation_id = self._identifier(conversation_id, 'conversation')
        status = self.resolve_conversation(account, conversation_id)
        binding = self.db.execute(
            '''SELECT owner,backend_session_id,updated_at_ms FROM air_session_bindings
                WHERE account=? AND session_id=?''',
            (account, status['session_id']),
        ).fetchone()
        active_tasks = self.db.execute(
            '''SELECT COUNT(*) FROM air_tasks
                WHERE account=? AND session_id=? AND state IN ('pending','claimed')''',
            (account, status['session_id']),
        ).fetchone()
        status.update({
            'adapter_id': str(binding[0] or '') if binding else '',
            'backend_session_id': str(binding[1] or '') if binding else '',
            'binding_updated_at_ms': int(binding[2] or 0) if binding else 0,
            'active_tasks': int(active_tasks[0] or 0) if active_tasks else 0,
        })
        return status

    def submit(
        self,
        task_id: str,
        account: str,
        session_id: str,
        payload: dict[str, Any],
        *,
        delivery_context: dict[str, Any] | None = None,
    ) -> None:
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        session_id = self._identifier(session_id, 'session')
        if not isinstance(payload, dict):
            raise ValueError('invalid task')
        if delivery_context is not None and not isinstance(delivery_context, dict):
            raise ValueError('invalid delivery context')
        encoded = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        encoded_delivery = json.dumps(delivery_context or {}, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        now_ms = self._now_ms()
        with self.db:
            self.db.execute('''INSERT OR IGNORE INTO air_tasks(
                task_id,account,session_id,payload,state,created_at_ms,updated_at_ms,
                delivery_context,delivery_updated_at_ms
            ) VALUES(?,?,?,?,?,?,?,?,?)''', (
                task_id, account, session_id, encoded, 'staged', now_ms, now_ms,
                encoded_delivery, now_ms,
            ))
            row = self.db.execute(
                'SELECT account,session_id,payload,delivery_context FROM air_tasks WHERE task_id=?',
                (task_id,),
            ).fetchone()
            if row != (account, session_id, encoded, encoded_delivery):
                raise TaskConflict('task identity collision')

    def activate(self, task_id: str, account: str, session_id: str) -> None:
        """Make a task claimable only after its AIR delivery route is durable."""
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        session_id = self._identifier(session_id, 'session')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute('SELECT state FROM air_tasks WHERE task_id=? AND account=? AND session_id=?',
                                  (task_id, account, session_id)).fetchone()
            if not row or row[0] not in ('staged', 'pending', 'claimed', 'completed'):
                raise TaskConflict('task binding mismatch')
            if row[0] == 'staged':
                self.db.execute("UPDATE air_tasks SET state='pending',updated_at_ms=? WHERE task_id=?", (self._now_ms(), task_id))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def staged(self, account: str, *, limit: int = 100) -> list[dict[str, Any]]:
        """Inspect tasks awaiting correlation recovery without making them claimable."""
        account = self._identifier(account, 'account')
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError('invalid account or limit')
        rows = self.db.execute("SELECT task_id,session_id,payload FROM air_tasks WHERE account=? AND state='staged' ORDER BY rowid LIMIT ?", (account, limit)).fetchall()
        return [{'task_id': row[0], 'session_id': row[1], 'payload': json.loads(row[2])} for row in rows]

    def claim(self, account: str, owner: str) -> dict[str, Any] | None:
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            # A retry by the same stable adapter must recover its prior claim,
            # not silently take a second task after a lost response or restart.
            row = self.db.execute("SELECT task_id,session_id,payload,backend_session_id FROM air_tasks WHERE account=? AND owner=? AND state='claimed' ORDER BY rowid LIMIT 1", (account, owner)).fetchone()
            if row is None:
                row = self.db.execute("SELECT task_id,session_id,payload,backend_session_id FROM air_tasks WHERE account=? AND state='pending' ORDER BY rowid LIMIT 1", (account,)).fetchone()
                if row:
                    self.db.execute("UPDATE air_tasks SET state='claimed',owner=?,updated_at_ms=? WHERE task_id=? AND state='pending'", (owner, self._now_ms(), row[0]))
            binding = None
            if row:
                binding = self.db.execute(
                    'SELECT backend_session_id FROM air_session_bindings WHERE account=? AND session_id=? AND owner=?',
                    (account, row[1], owner),
                ).fetchone()
                inherited = str(binding[0]) if binding else ''
                task_binding = str(row[3] or '')
                if task_binding and task_binding != inherited:
                    raise TaskConflict('task session binding mismatch')
                if inherited and not task_binding:
                    self.db.execute(
                        'UPDATE air_tasks SET backend_session_id=?,updated_at_ms=? WHERE task_id=?',
                        (inherited, self._now_ms(), row[0]),
                    )
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        if not row:
            return None
        return {
            'task_id': row[0], 'session_id': row[1], 'payload': json.loads(row[2]),
            'backend_session_id': str(row[3] or (binding[0] if binding else '')),
        }

    def bind_session(self, task_id: str, account: str, owner: str, backend_session_id: str) -> dict[str, str]:
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        backend_session_id = self._identifier(backend_session_id, 'backend session')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute(
                'SELECT session_id,state,owner,backend_session_id FROM air_tasks WHERE task_id=? AND account=?',
                (task_id, account),
            ).fetchone()
            if not row or row[1] not in ('claimed', 'completed') or row[2] != owner:
                raise TaskConflict('task ownership mismatch')
            session_id = str(row[0])
            existing = self.db.execute(
                'SELECT owner,backend_session_id FROM air_session_bindings WHERE account=? AND session_id=?',
                (account, session_id),
            ).fetchone()
            if existing is not None and existing != (owner, backend_session_id):
                raise TaskConflict('session binding mismatch')
            if row[3] not in (None, '', backend_session_id):
                raise TaskConflict('task session binding mismatch')
            now_ms = self._now_ms()
            if existing is None:
                self.db.execute(
                    'INSERT INTO air_session_bindings(account,session_id,owner,backend_session_id,updated_at_ms) VALUES(?,?,?,?,?)',
                    (account, session_id, owner, backend_session_id, now_ms),
                )
            self.db.execute(
                'UPDATE air_tasks SET backend_session_id=?,updated_at_ms=? WHERE task_id=?',
                (backend_session_id, now_ms, task_id),
            )
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return {'session_id': session_id, 'backend_session_id': backend_session_id}

    def result(self, task_id: str, account: str) -> dict[str, Any] | None:
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        row = self.db.execute("SELECT reply FROM air_tasks WHERE task_id=? AND account=? AND state='completed'", (task_id, account)).fetchone()
        return json.loads(row[0]) if row else None

    def status(self, task_id: str, account: str) -> dict[str, Any] | None:
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        row = self.db.execute(
            '''SELECT session_id,state,owner,backend_session_id,created_at_ms,updated_at_ms,
                      delivery_state,delivery_owner,delivery_attempts,delivery_updated_at_ms,delivery_error,
                      failure_reason
               FROM air_tasks WHERE task_id=? AND account=?''',
            (task_id, account),
        ).fetchone()
        if not row:
            return None
        return {
            'task_id': task_id, 'session_id': str(row[0]), 'state': str(row[1]),
            'owner': str(row[2] or ''), 'backend_session_id': str(row[3] or ''),
            'created_at_ms': int(row[4] or 0), 'updated_at_ms': int(row[5] or 0),
            'delivery_state': str(row[6] or ''), 'delivery_owner': str(row[7] or ''),
            'delivery_attempts': int(row[8] or 0), 'delivery_updated_at_ms': int(row[9] or 0),
            'delivery_error': str(row[10] or ''),
            'failure_reason': str(row[11] or ''),
        }

    def completion_response_contract(
        self,
        task_id: str,
        account: str,
        owner: str,
    ) -> dict[str, Any] | None:
        """Read the immutable task-specific contract for its current owner."""
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        row = self.db.execute(
            'SELECT state,owner,payload FROM air_tasks WHERE task_id=? AND account=?',
            (task_id, account),
        ).fetchone()
        if not row or row[0] not in ('claimed', 'completed') or row[1] != owner:
            raise TaskConflict('task ownership mismatch')
        payload = json.loads(row[2])
        request = payload.get('model_request') if isinstance(payload, dict) else None
        contract = request.get('response_contract') if isinstance(request, dict) else None
        return dict(contract) if isinstance(contract, dict) else None

    def complete(self, task_id: str, account: str, owner: str, reply: dict[str, Any]) -> None:
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        if not isinstance(reply, dict):
            raise ValueError('invalid reply')
        encoded = json.dumps(reply, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute('SELECT state,reply,session_id,backend_session_id FROM air_tasks WHERE task_id=? AND account=? AND owner=?', (task_id, account, owner)).fetchone()
            binding = self.db.execute(
                'SELECT backend_session_id FROM air_session_bindings WHERE account=? AND session_id=? AND owner=?',
                (account, str(row[2]) if row else '', owner),
            ).fetchone()
            if (not row or not row[3] or not binding or binding[0] != row[3]
                    or (row[0] == 'completed' and row[1] != encoded) or row[0] not in ('claimed', 'completed')):
                raise TaskConflict('task ownership or reply mismatch')
            if row[0] == 'claimed':
                now_ms = self._now_ms()
                self.db.execute(
                    """UPDATE air_tasks SET state='completed',reply=?,updated_at_ms=?,
                               delivery_state='pending',delivery_updated_at_ms=?,delivery_error=NULL
                       WHERE task_id=?""",
                    (encoded, now_ms, now_ms, task_id),
                )
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def fail(self, task_id: str, account: str, owner: str, reason: str) -> None:
        """Terminally release one owned task that cannot satisfy its AIR contract."""
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1024 or any(ord(char) < 32 for char in reason):
            raise ValueError('invalid task failure reason')
        reason = reason.strip()
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute(
                'SELECT state,owner,failure_reason FROM air_tasks WHERE task_id=? AND account=?',
                (task_id, account),
            ).fetchone()
            if (
                not row
                or row[1] != owner
                or row[0] not in ('claimed', 'failed')
                or (row[0] == 'failed' and str(row[2] or '') != reason)
            ):
                raise TaskConflict('task ownership or failure mismatch')
            if row[0] == 'claimed':
                now_ms = self._now_ms()
                self.db.execute(
                    """UPDATE air_tasks
                          SET state='failed',failure_reason=?,updated_at_ms=?,
                              delivery_state='not_applicable',delivery_updated_at_ms=?,delivery_error=?
                        WHERE task_id=?""",
                    (reason, now_ms, now_ms, reason, task_id),
                )
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def claim_delivery(self, account: str, owner: str) -> dict[str, Any] | None:
        """Claim or recover one completed result for AIR-owned outbound delivery."""
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'delivery owner')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute(
                """SELECT task_id,session_id,payload,reply,delivery_context,delivery_payload,delivery_attempts
                     FROM air_tasks
                    WHERE account=? AND state='completed' AND delivery_state='claimed'
                      AND delivery_owner=? ORDER BY rowid LIMIT 1""",
                (account, owner),
            ).fetchone()
            if row is None:
                row = self.db.execute(
                    """SELECT task_id,session_id,payload,reply,delivery_context,delivery_payload,delivery_attempts
                         FROM air_tasks
                        WHERE account=? AND state='completed' AND delivery_state='pending'
                        ORDER BY rowid LIMIT 1""",
                    (account,),
                ).fetchone()
                if row is not None:
                    now_ms = self._now_ms()
                    self.db.execute(
                        """UPDATE air_tasks
                              SET delivery_state='claimed',delivery_owner=?,
                                  delivery_attempts=delivery_attempts+1,delivery_updated_at_ms=?
                            WHERE task_id=? AND delivery_state='pending'""",
                        (owner, now_ms, row[0]),
                    )
                    row = (*row[:6], int(row[6] or 0) + 1)
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        if row is None:
            return None
        return {
            'task_id': str(row[0]),
            'session_id': str(row[1]),
            'payload': json.loads(row[2]),
            'reply': json.loads(row[3]),
            'delivery_context': json.loads(row[4]),
            'prepared_delivery': json.loads(row[5]) if row[5] else None,
            'delivery_attempt': int(row[6] or 0),
        }

    def prepare_delivery(
        self,
        task_id: str,
        account: str,
        owner: str,
        delivery: dict[str, Any],
    ) -> dict[str, Any]:
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'delivery owner')
        if not isinstance(delivery, dict):
            raise ValueError('invalid prepared delivery')
        encoded = json.dumps(delivery, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute(
                '''SELECT delivery_state,delivery_owner,delivery_payload
                     FROM air_tasks WHERE task_id=? AND account=? AND state='completed' ''',
                (task_id, account),
            ).fetchone()
            if not row or row[0] != 'claimed' or row[1] != owner:
                raise TaskConflict('delivery ownership mismatch')
            if row[2] not in (None, '', encoded):
                raise TaskConflict('prepared delivery mismatch')
            if not row[2]:
                self.db.execute(
                    'UPDATE air_tasks SET delivery_payload=?,delivery_updated_at_ms=? WHERE task_id=?',
                    (encoded, self._now_ms(), task_id),
                )
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return json.loads(encoded)

    def release_delivery(self, task_id: str, account: str, owner: str, error: str) -> None:
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'delivery owner')
        error = str(error or 'delivery_failed')[:500]
        with self.db:
            changed = self.db.execute(
                """UPDATE air_tasks
                      SET delivery_state='pending',delivery_owner=NULL,delivery_error=?,delivery_updated_at_ms=?
                    WHERE task_id=? AND account=? AND state='completed'
                      AND delivery_state='claimed' AND delivery_owner=?""",
                (error, self._now_ms(), task_id, account, owner),
            ).rowcount
            if changed != 1:
                raise TaskConflict('delivery ownership mismatch')

    def mark_delivered(
        self,
        task_id: str,
        account: str,
        owner: str,
        receipt: dict[str, Any],
    ) -> None:
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'delivery owner')
        if not isinstance(receipt, dict):
            raise ValueError('invalid delivery receipt')
        encoded = json.dumps(receipt, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute(
                '''SELECT delivery_state,delivery_owner,delivery_receipt
                     FROM air_tasks WHERE task_id=? AND account=? AND state='completed' ''',
                (task_id, account),
            ).fetchone()
            if not row:
                raise TaskConflict('delivery task mismatch')
            if row[0] == 'delivered':
                if row[2] != encoded:
                    raise TaskConflict('delivery receipt mismatch')
            elif row[0] == 'claimed' and row[1] == owner:
                self.db.execute(
                    """UPDATE air_tasks
                          SET delivery_state='delivered',delivery_receipt=?,delivery_error=NULL,
                              delivery_updated_at_ms=?
                        WHERE task_id=?""",
                    (encoded, self._now_ms(), task_id),
                )
            else:
                raise TaskConflict('delivery ownership mismatch')
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
