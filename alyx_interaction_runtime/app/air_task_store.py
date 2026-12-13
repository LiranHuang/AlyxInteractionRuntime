"""Durable task ownership for model adapters; transport and delivery stay separate."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from typing import Any


#: Queued chat work older than this must never enter a model session.  A stalled
#: adapter would otherwise answer hours-old group messages when it recovers.
DEFAULT_TASK_MAX_AGE_SECONDS = 3600
STALE_TASK_REASON = 'stale_task_age'


class TaskConflict(ValueError):
    pass


class AirTaskStore:
    def __init__(self, connection: sqlite3.Connection):
        self.db = connection
        self.max_task_age_ms = self._configured_max_task_age_ms()
        self.db.execute('''CREATE TABLE IF NOT EXISTS air_tasks (
            task_id TEXT PRIMARY KEY, account TEXT NOT NULL, session_id TEXT NOT NULL,
            payload TEXT NOT NULL, task_type TEXT NOT NULL DEFAULT 'chat',
            state TEXT NOT NULL, owner TEXT, reply TEXT,
            backend_session_id TEXT, created_at_ms INTEGER NOT NULL DEFAULT 0,
            updated_at_ms INTEGER NOT NULL DEFAULT 0,
            delivery_context TEXT NOT NULL DEFAULT '{}',
            delivery_state TEXT NOT NULL DEFAULT 'waiting_result',
            delivery_owner TEXT, delivery_payload TEXT,
            delivery_receipt TEXT, delivery_error TEXT,
            failure_reason TEXT,
            delivery_attempts INTEGER NOT NULL DEFAULT 0,
            delivery_updated_at_ms INTEGER NOT NULL DEFAULT 0,
            priority INTEGER NOT NULL DEFAULT 100,
            claim_epoch INTEGER NOT NULL DEFAULT 0,
            claim_attempts INTEGER NOT NULL DEFAULT 0,
            claim_lease_expires_at_ms INTEGER NOT NULL DEFAULT 0
        )''')
        columns = {str(row[1]) for row in self.db.execute('PRAGMA table_info(air_tasks)')}
        task_type_added = 'task_type' not in columns
        for name, declaration in (
            ('task_type', "TEXT NOT NULL DEFAULT 'chat'"),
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
            ('priority', 'INTEGER NOT NULL DEFAULT 100'),
            ('claim_epoch', 'INTEGER NOT NULL DEFAULT 0'),
            ('claim_attempts', 'INTEGER NOT NULL DEFAULT 0'),
            ('claim_lease_expires_at_ms', 'INTEGER NOT NULL DEFAULT 0'),
        ):
            if name not in columns:
                self.db.execute(f'ALTER TABLE air_tasks ADD COLUMN {name} {declaration}')
        if task_type_added:
            rows = self.db.execute('SELECT task_id,payload FROM air_tasks').fetchall()
            for task_id, encoded_payload in rows:
                try:
                    payload = json.loads(str(encoded_payload))
                except (TypeError, ValueError):
                    payload = {}
                task_type = self._task_type(payload) if isinstance(payload, dict) else 'chat'
                self.db.execute(
                    'UPDATE air_tasks SET task_type=? WHERE task_id=?',
                    (task_type, task_id),
                )
        # All hot-path task selection must stay index-backed.  The payload and
        # reply columns can make a production task database hundreds of MB;
        # scanning that table while AirTaskRuntime owns its process-wide lock
        # blocks every MCP submit/claim operation on a bind-mounted database.
        self.db.execute(
            '''CREATE INDEX IF NOT EXISTS air_tasks_claim_lease_type_idx
                 ON air_tasks(account, state, task_type, claim_lease_expires_at_ms, claim_attempts)'''
        )
        self.db.execute(
            '''CREATE INDEX IF NOT EXISTS air_tasks_claim_owner_type_idx
                 ON air_tasks(account, owner, state, task_type, priority)'''
        )
        self.db.execute(
            '''CREATE INDEX IF NOT EXISTS air_tasks_pending_type_idx
                 ON air_tasks(account, state, task_type, priority)'''
        )
        self.db.execute(
            '''CREATE INDEX IF NOT EXISTS air_tasks_session_queue_idx
                 ON air_tasks(account, session_id, state)'''
        )
        self.db.execute(
            '''CREATE INDEX IF NOT EXISTS air_tasks_delivery_owner_idx
                 ON air_tasks(account, state, delivery_state, delivery_owner, priority)'''
        )
        self.db.execute(
            '''CREATE INDEX IF NOT EXISTS air_tasks_delivery_pending_idx
                 ON air_tasks(account, state, delivery_state, priority)'''
        )
        # Admission tombstones and receipts are deliberately retained: deleting one
        # would permit a delayed submit to cross a recovered/cancelled reservation.
        self.db.execute('''CREATE TABLE IF NOT EXISTS air_task_admissions (
            account TEXT NOT NULL, admission_id TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('open','cancelled','committed')),
            task_id TEXT UNIQUE,
            PRIMARY KEY(account, admission_id)
        )''')
        self.db.execute('''CREATE TABLE IF NOT EXISTS air_session_bindings (
            account TEXT NOT NULL, session_id TEXT NOT NULL, owner TEXT NOT NULL,
            backend_session_id TEXT NOT NULL, updated_at_ms INTEGER NOT NULL,
            output_cursor INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(account, session_id)
        )''')
        binding_columns = {
            str(row[1]) for row in self.db.execute('PRAGMA table_info(air_session_bindings)')
        }
        if 'output_cursor' not in binding_columns:
            self.db.execute(
                'ALTER TABLE air_session_bindings ADD COLUMN output_cursor INTEGER NOT NULL DEFAULT 0'
            )
        self.db.execute('''CREATE TABLE IF NOT EXISTS air_conversations (
            account TEXT NOT NULL, conversation_id TEXT NOT NULL,
            session_id TEXT NOT NULL, generation INTEGER NOT NULL,
            reset_revision INTEGER NOT NULL DEFAULT 0,
            model_override TEXT, updated_at_ms INTEGER NOT NULL,
            PRIMARY KEY(account, conversation_id),
            UNIQUE(account, session_id)
        )''')
        # Existing delivery indexes lead with account. Without that constraint
        # SQLite scans the payload-heavy task table on every process restart.
        # Enumerate the small covering index, then seek each account's recovery
        # rows; retain the same transition for every account and every task.
        accounts = self.db.execute('SELECT DISTINCT account FROM air_tasks').fetchall()
        for (account,) in accounts:
            self.db.execute("""UPDATE air_tasks SET delivery_state='pending'
                               WHERE account=? AND state='completed'
                                 AND delivery_state='waiting_result'""", (account,))
        self.db.commit()

    @staticmethod
    def _configured_max_task_age_ms() -> int:
        raw = os.environ.get('ALYX_TASK_MAX_AGE_SECONDS', '').strip()
        try:
            seconds = int(raw) if raw else DEFAULT_TASK_MAX_AGE_SECONDS
        except ValueError:
            seconds = DEFAULT_TASK_MAX_AGE_SECONDS
        if not 60 <= seconds <= 7 * 24 * 3600:
            seconds = DEFAULT_TASK_MAX_AGE_SECONDS
        return seconds * 1000

    @staticmethod
    def _now_ms() -> int:
        return int(time.time() * 1000)

    @staticmethod
    def _identifier(value: Any, name: str) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > 256 or any(ord(char) < 32 for char in value):
            raise ValueError(f'invalid {name}')
        return value.strip()

    @staticmethod
    def _task_priority(payload: dict[str, Any]) -> int:
        task_type = str(payload.get('task_type') or 'chat').strip().lower()
        if task_type in {'chat', 'chat_long'}:
            return 0
        if task_type in {'observed_group_chat', 'newcomer_group_chat'}:
            return 50
        if task_type.startswith('group_proactive') or 'proactive' in task_type:
            return 200
        return 100

    @staticmethod
    def _task_type(payload: dict[str, Any]) -> str:
        value = str(payload.get('task_type') or 'chat').strip().lower()
        return value or 'chat'

    @staticmethod
    def _claim_epoch(value: Any) -> int:
        if type(value) is not int or value < 1:
            raise ValueError('invalid claim epoch')
        return value

    @staticmethod
    def _lease_ms(value: Any) -> int:
        if type(value) is not int or not 5_000 <= value <= 3_600_000:
            raise ValueError('invalid claim lease')
        return value

    @staticmethod
    def _rotated_session_id(conversation_id: str, generation: int) -> str:
        suffix = f':v{generation}'
        if len(conversation_id) + len(suffix) <= 256:
            return f'{conversation_id}{suffix}'
        digest = hashlib.sha256(conversation_id.encode('utf-8')).hexdigest()[:32]
        return f'conversation:{digest}{suffix}'

    @staticmethod
    def _legacy_conversation_matches(canonical: str, candidate: str) -> bool:
        if canonical.startswith('group:'):
            group_id = canonical[6:]
            if not group_id or ':v' in group_id:
                return False
            prefix = f'g:{group_id}:u:'
            return candidate.startswith(prefix) and bool(candidate[len(prefix):])
        if canonical.startswith('private:'):
            peer_id = canonical[8:]
            return bool(peer_id) and ':v' not in peer_id and candidate == f'p:{peer_id}'
        return False

    def _adopt_legacy_binding_locked(self, account: str, conversation_id: str) -> tuple[str, int, int, str] | None:
        """Move the freshest legacy conversation onto its canonical identity.

        Updating the conversation row rather than copying its binding preserves the
        exact backend session and satisfies the unique (account, session_id) owner.
        Superseded legacy rows stay available for audit but are no longer routed.
        """
        if not (conversation_id.startswith('group:') or conversation_id.startswith('private:')):
            return None
        candidates = self.db.execute(
            '''SELECT c.conversation_id,c.session_id,c.generation,c.reset_revision,
                      c.model_override,b.updated_at_ms,c.updated_at_ms,b.owner,b.backend_session_id
                 FROM air_conversations AS c
                 JOIN air_session_bindings AS b
                   ON b.account=c.account AND b.session_id=c.session_id
                WHERE c.account=?''',
            (account,),
        ).fetchall()
        matches = [row for row in candidates if self._legacy_conversation_matches(conversation_id, str(row[0]))]
        if not matches:
            return None
        selected = max(matches, key=lambda row: (int(row[5] or 0), int(row[6] or 0), str(row[0])))
        generation = int(selected[2])
        session_id = self._rotated_session_id(conversation_id, generation) if generation > 1 else conversation_id
        now_ms = self._now_ms()
        self.db.execute(
            '''INSERT OR IGNORE INTO air_session_bindings(
                   account,session_id,owner,backend_session_id,updated_at_ms
               ) VALUES(?,?,?,?,?)''',
            (account, session_id, str(selected[7]), str(selected[8]), now_ms),
        )
        self.db.execute(
            '''UPDATE air_conversations SET conversation_id=?,session_id=?,updated_at_ms=?
                 WHERE account=? AND conversation_id=?''',
            (conversation_id, session_id, now_ms, account, str(selected[0])),
        )
        return session_id, generation, int(selected[3]), str(selected[4] or '')

    def _normalize_canonical_session_locked(
        self,
        account: str,
        conversation_id: str,
        row: tuple[Any, ...],
    ) -> tuple[str, int, int, str]:
        session_id, generation, reset_revision, model_override = str(row[0]), int(row[1]), int(row[2]), str(row[3] or '')
        if not (conversation_id.startswith('group:') or conversation_id.startswith('private:')):
            return session_id, generation, reset_revision, model_override
        canonical_session = self._rotated_session_id(conversation_id, generation) if generation > 1 else conversation_id
        if session_id == canonical_session:
            return session_id, generation, reset_revision, model_override
        binding = self.db.execute(
            '''SELECT owner,backend_session_id,updated_at_ms FROM air_session_bindings
                 WHERE account=? AND session_id=?''',
            (account, session_id),
        ).fetchone()
        now_ms = self._now_ms()
        if binding is not None:
            self.db.execute(
                '''INSERT OR IGNORE INTO air_session_bindings(
                       account,session_id,owner,backend_session_id,updated_at_ms
                   ) VALUES(?,?,?,?,?)''',
                (account, canonical_session, str(binding[0]), str(binding[1]), max(now_ms, int(binding[2] or 0))),
            )
        self.db.execute(
            '''UPDATE air_conversations SET session_id=?,updated_at_ms=?
                 WHERE account=? AND conversation_id=? AND session_id=?''',
            (canonical_session, now_ms, account, conversation_id, session_id),
        )
        return canonical_session, generation, reset_revision, model_override

    def _ensure_conversation_locked(self, account: str, conversation_id: str) -> tuple[str, int, int, str]:
        row = self.db.execute(
            '''SELECT session_id,generation,reset_revision,model_override
                 FROM air_conversations WHERE account=? AND conversation_id=?''',
            (account, conversation_id),
        ).fetchone()
        if row is None:
            adopted = self._adopt_legacy_binding_locked(account, conversation_id)
            if adopted is not None:
                return adopted
            now_ms = self._now_ms()
            self.db.execute(
                '''INSERT INTO air_conversations(
                       account,conversation_id,session_id,generation,reset_revision,updated_at_ms
                   ) VALUES(?,?,?,?,?,?)''',
                (account, conversation_id, conversation_id, 1, 0, now_ms),
            )
            return conversation_id, 1, 0, ''
        return self._normalize_canonical_session_locked(account, conversation_id, row)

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

    def list_bindings(self, account: str, owner: str) -> list[dict[str, Any]]:
        """Return only the backend sessions owned by one authenticated adapter."""
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        rows = self.db.execute(
            '''SELECT session_id,backend_session_id,output_cursor,updated_at_ms
                 FROM air_session_bindings
                WHERE account=? AND owner=?
                ORDER BY session_id''',
            (account, owner),
        ).fetchall()
        return [
            {
                'session_ref': str(row[0]),
                'backend_session_id': str(row[1]),
                'output_cursor': int(row[2] or 0),
                'updated_at_ms': int(row[3] or 0),
            }
            for row in rows
        ]

    @staticmethod
    def _unsolicited_delivery_context(
        encoded_context: str,
        *,
        message_id: str,
        account: str,
    ) -> dict[str, Any]:
        context = json.loads(encoded_context)
        if not isinstance(context, dict):
            raise TaskConflict('session delivery route is invalid')
        request = context.get('request')
        router = context.get('router')
        if not isinstance(request, dict) or not isinstance(router, dict):
            raise TaskConflict('session delivery route is incomplete')
        request = json.loads(json.dumps(request, ensure_ascii=False))
        router = json.loads(json.dumps(router, ensure_ascii=False))
        envelope = request.get('envelope') if isinstance(request.get('envelope'), dict) else {}
        metadata = envelope.get('metadata') if isinstance(envelope.get('metadata'), dict) else {}
        envelope['message_id'] = message_id
        metadata.update({
            'raw_message_id': '',
            'account_id': account,
            'identity_trusted': True,
        })
        envelope['metadata'] = metadata
        envelope['account_ref'] = {'account_id': account}
        request.update({
            'envelope': envelope,
            'raw_text': '',
            'clean_content': '',
            'message_segments': [],
            'ingress_started_at': time.time(),
            'reply_to_bot_mention': False,
        })
        router.update({
            'content': '',
            'current_text': '',
            'message_id': '',
            'delivery_state': {'prompt_context': {}, 'delivery_effect': None},
            'task_type': 'backend_proactive',
        })
        return {'request': request, 'router': router}

    def advance_output_cursor(
        self,
        account: str,
        owner: str,
        session_ref: str,
        backend_session_id: str,
        cursor: int,
    ) -> dict[str, Any]:
        """Persist observation of a backend turn that intentionally has no AIR output."""
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        session_ref = self._identifier(session_ref, 'session')
        backend_session_id = self._identifier(backend_session_id, 'backend session')
        if type(cursor) is not int or cursor < 0:
            raise ValueError('invalid output cursor')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute(
                '''SELECT output_cursor FROM air_session_bindings
                    WHERE account=? AND session_id=? AND owner=? AND backend_session_id=?''',
                (account, session_ref, owner, backend_session_id),
            ).fetchone()
            if row is None:
                binding = self.db.execute(
                    '''SELECT backend_session_id FROM air_session_bindings
                        WHERE account=? AND session_id=? AND owner=?''',
                    (account, session_ref, owner),
                ).fetchone()
                if binding is None:
                    raise TaskConflict('session binding mismatch')
                # The adapter recreated its backend session for this AIR
                # session.  Adopt the live id unless another in-flight task
                # still depends on the previous one, so reconnecting a reset
                # conversation cannot brick its cursor forever.
                if self._other_claim_holds_binding(account, session_ref, owner, '', str(binding[0] or '')):
                    raise TaskConflict('session binding mismatch')
                now_ms = self._now_ms()
                self.db.execute(
                    '''UPDATE air_session_bindings SET backend_session_id=?,output_cursor=?,updated_at_ms=?
                        WHERE account=? AND session_id=? AND owner=?''',
                    (backend_session_id, cursor, now_ms, account, session_ref, owner),
                )
                current = cursor
            else:
                current = int(row[0] or 0)
                if cursor > current:
                    self.db.execute(
                        '''UPDATE air_session_bindings SET output_cursor=?,updated_at_ms=?
                            WHERE account=? AND session_id=? AND owner=? AND backend_session_id=?''',
                        (cursor, self._now_ms(), account, session_ref, owner, backend_session_id),
                    )
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return {'session_ref': session_ref, 'output_cursor': max(current, cursor)}

    def _other_claim_holds_binding(
        self,
        account: str,
        session_id: str,
        owner: str,
        task_id: str,
        backend_session_id: str,
    ) -> bool:
        """True when another in-flight task still depends on this backend session."""
        row = self.db.execute(
            '''SELECT 1 FROM air_tasks
                WHERE account=? AND session_id=? AND owner=? AND state='claimed'
                  AND task_id<>? AND backend_session_id=? LIMIT 1''',
            (account, session_id, owner, task_id, backend_session_id),
        ).fetchone()
        return row is not None

    def reconcile_output_cursor(
        self,
        account: str,
        owner: str,
        session_ref: str,
        backend_session_id: str,
        expected_cursor: int,
        observed_latest_cursor: int,
    ) -> dict[str, Any]:
        """CAS-reset a cursor proven to belong to an older backend event stream."""
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        session_ref = self._identifier(session_ref, 'session')
        backend_session_id = self._identifier(backend_session_id, 'backend session')
        if type(expected_cursor) is not int or expected_cursor < 1:
            raise ValueError('invalid expected output cursor')
        if type(observed_latest_cursor) is not int or observed_latest_cursor < 0 or expected_cursor <= observed_latest_cursor:
            raise ValueError('invalid observed backend cursor')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            changed = self.db.execute(
                '''UPDATE air_session_bindings SET output_cursor=0,updated_at_ms=?
                    WHERE account=? AND session_id=? AND owner=? AND backend_session_id=?
                      AND output_cursor=?''',
                (self._now_ms(), account, session_ref, owner, backend_session_id, expected_cursor),
            ).rowcount
            if changed != 1:
                stale = self.db.execute(
                    '''SELECT backend_session_id FROM air_session_bindings
                        WHERE account=? AND session_id=? AND owner=?''',
                    (account, session_ref, owner),
                ).fetchone()
                recreated = bool(stale and str(stale[0] or '') != backend_session_id)
                if not recreated or self._other_claim_holds_binding(
                    account, session_ref, owner, '', str(stale[0] or ''),
                ):
                    raise TaskConflict('output cursor reconciliation conflict')
                # A recreated backend session starts a fresh turn stream, so its
                # cursor is already 0: adopt the live id and settle the stream.
                self.db.execute(
                    '''UPDATE air_session_bindings SET backend_session_id=?,output_cursor=0,updated_at_ms=?
                        WHERE account=? AND session_id=? AND owner=?''',
                    (backend_session_id, self._now_ms(), account, session_ref, owner),
                )
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return {'session_ref': session_ref, 'output_cursor': 0}

    def verify_claimed_media_calls(self, task_id: str, account: str, owner: str, call_ids: Any) -> None:
        if not isinstance(call_ids, list) or not call_ids or len(call_ids) > 32:
            raise ValueError('invalid media call identities')
        for call_id in call_ids:
            call_id = self._identifier(call_id, 'tool call')
            child_id = 'air-media-' + hashlib.sha256(f'{account}\0{task_id}\0{call_id}'.encode()).hexdigest()[:48]
            if not self.db.execute('SELECT 1 FROM air_tasks WHERE task_id=? AND account=? AND owner=?',
                                   (child_id, account, owner)).fetchone():
                raise TaskConflict('media tool call not queued')

    def publish_claimed_media(self, task_id: str, account: str, owner: str, claim_epoch: int,
                              call_id: str, reply: dict[str, Any], *, tool_kind: str = 'media') -> dict[str, Any]:
        """Persist an idempotent in-turn delivery without completing its parent."""
        if tool_kind not in {'media', 'message', 'moderation'}:
            raise ValueError('invalid in-turn delivery kind')
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        call_id = self._identifier(call_id, 'tool call')
        claim_epoch = self._claim_epoch(claim_epoch)
        child_id = ('air-media-' if tool_kind == 'media' else 'air-tool-') + hashlib.sha256(f'{account}\0{task_id}\0{call_id}'.encode()).hexdigest()[:48]
        encoded_reply = json.dumps(reply, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute(
                'SELECT session_id,state,owner,backend_session_id,claim_epoch,claim_lease_expires_at_ms,delivery_context FROM air_tasks WHERE task_id=? AND account=?',
                (task_id, account),
            ).fetchone()
            if not row or row[2] != owner or int(row[4] or 0) != claim_epoch:
                raise TaskConflict('media task ownership mismatch')
            binding = self.db.execute(
                'SELECT backend_session_id FROM air_session_bindings WHERE account=? AND session_id=? AND owner=?',
                (account, row[0], owner),
            ).fetchone()
            if not row[3] or not binding or binding[0] != row[3]:
                raise TaskConflict('media session binding mismatch')
            existing = self.db.execute('SELECT account,session_id,owner,reply FROM air_tasks WHERE task_id=?', (child_id,)).fetchone()
            if existing:
                if existing != (account, row[0], owner, encoded_reply):
                    raise TaskConflict('media tool call identity collision')
            else:
                if row[1] != 'claimed' or int(row[5] or 0) <= self._now_ms():
                    raise TaskConflict('media task claim expired')
                context = self._unsolicited_delivery_context(row[6], message_id=child_id, account=account)
                now = self._now_ms()
                payload = json.dumps({'task_type': 'backend_proactive', '_air_unsolicited': True,
                                      'source_task_id': task_id, 'source_call_id': call_id,
                                      'tool_kind': tool_kind},
                                     sort_keys=True, separators=(',', ':'), ensure_ascii=False)
                self.db.execute(
                    '''INSERT INTO air_tasks(task_id,account,session_id,payload,task_type,state,owner,reply,
                       backend_session_id,created_at_ms,updated_at_ms,delivery_context,delivery_state,delivery_updated_at_ms,priority)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (child_id, account, row[0], payload, 'in_turn_media' if tool_kind == 'media' else 'in_turn_tool', 'completed', owner, encoded_reply,
                     row[3], now, now, json.dumps(context, sort_keys=True, separators=(',', ':'), ensure_ascii=False),
                     'pending', now, 0),
                )
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return self.status(child_id, account)

    def publish_backend_output(
        self,
        *,
        account: str,
        owner: str,
        event_id: str,
        session_ref: str,
        backend_session_id: str,
        cursor: int,
        reply: dict[str, Any],
    ) -> dict[str, Any]:
        """Turn one unsolicited bound-backend output into the canonical AIR delivery job."""
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        event_id = self._identifier(event_id, 'message')
        session_ref = self._identifier(session_ref, 'session')
        backend_session_id = self._identifier(backend_session_id, 'backend session')
        if type(cursor) is not int or cursor < 1:
            raise ValueError('invalid output cursor')
        if not isinstance(reply, dict):
            raise ValueError('invalid reply')
        task_id = 'air-message-' + hashlib.sha256(
            f'{account}\0{owner}\0{event_id}'.encode('utf-8'),
        ).hexdigest()[:48]
        encoded_reply = json.dumps(reply, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        payload = {
            'task_type': 'backend_proactive',
            'source_event_id': event_id,
            '_air_unsolicited': True,
        }
        encoded_payload = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            binding = self.db.execute(
                '''SELECT output_cursor FROM air_session_bindings
                    WHERE account=? AND session_id=? AND owner=? AND backend_session_id=?''',
                (account, session_ref, owner, backend_session_id),
            ).fetchone()
            if binding is None:
                stale = self.db.execute(
                    '''SELECT output_cursor,backend_session_id FROM air_session_bindings
                        WHERE account=? AND session_id=? AND owner=?''',
                    (account, session_ref, owner),
                ).fetchone()
                # The adapter recreated its backend session for this AIR
                # session; adopt the live id unless another in-flight task
                # still depends on the previous one.
                if stale is None or self._other_claim_holds_binding(
                    account, session_ref, owner, '', str(stale[1] or ''),
                ):
                    raise TaskConflict('session binding mismatch')
                self.db.execute(
                    '''UPDATE air_session_bindings SET backend_session_id=?,output_cursor=0,updated_at_ms=?
                        WHERE account=? AND session_id=? AND owner=?''',
                    (backend_session_id, self._now_ms(), account, session_ref, owner),
                )
                binding = (0,)
            existing = self.db.execute(
                '''SELECT account,session_id,payload,reply,backend_session_id
                     FROM air_tasks WHERE task_id=?''',
                (task_id,),
            ).fetchone()
            expected = (account, session_ref, encoded_payload, encoded_reply, backend_session_id)
            if existing is not None:
                if existing != expected:
                    raise TaskConflict('message identity collision')
            else:
                if cursor <= int(binding[0] or 0):
                    raise TaskConflict('backend output cursor is stale')
                route = self.db.execute(
                    '''SELECT delivery_context FROM air_tasks
                        WHERE account=? AND session_id=? AND delivery_context!='{}'
                        ORDER BY updated_at_ms DESC,rowid DESC LIMIT 1''',
                    (account, session_ref),
                ).fetchone()
                if route is None:
                    raise TaskConflict('session has no AIR delivery route')
                delivery_context = self._unsolicited_delivery_context(
                    str(route[0]), message_id=event_id, account=account,
                )
                encoded_delivery = json.dumps(
                    delivery_context, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                )
                now_ms = self._now_ms()
                self.db.execute(
                    '''INSERT INTO air_tasks(
                           task_id,account,session_id,payload,task_type,state,owner,reply,
                           backend_session_id,created_at_ms,updated_at_ms,
                           delivery_context,delivery_state,delivery_updated_at_ms,priority
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (
                        task_id, account, session_ref, encoded_payload, 'chat', 'completed', owner,
                        encoded_reply, backend_session_id, now_ms, now_ms,
                        encoded_delivery, 'pending', now_ms, 100,
                    ),
                )
            self.db.execute(
                '''UPDATE air_session_bindings
                      SET output_cursor=MAX(output_cursor,?),updated_at_ms=?
                    WHERE account=? AND session_id=? AND owner=? AND backend_session_id=?''',
                (cursor, self._now_ms(), account, session_ref, owner, backend_session_id),
            )
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        status = self.status(task_id, account)
        if status is None:
            raise RuntimeError('AIR message disappeared after publication')
        return status

    def open_admission(self, account: str, admission_id: str) -> dict[str, Any]:
        """Create once, never reopen a cancelled or committed admission."""
        account = self._identifier(account, 'account')
        admission_id = self._identifier(admission_id, 'admission')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            self.db.execute(
                "INSERT OR IGNORE INTO air_task_admissions(account,admission_id,state) VALUES(?,?,'open')",
                (account, admission_id),
            )
            row = self.db.execute(
                'SELECT state,task_id FROM air_task_admissions WHERE account=? AND admission_id=?',
                (account, admission_id),
            ).fetchone()
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return {'state': row[0], 'task_id': row[1]}

    def admission_task(self, account: str, admission_id: str) -> dict[str, Any] | None:
        """Read a committed admission and its exact durable task as one snapshot."""
        account = self._identifier(account, 'account')
        admission_id = self._identifier(admission_id, 'admission')
        row = self.db.execute(
            '''SELECT a.state,a.task_id,t.account,t.payload FROM air_task_admissions AS a
               LEFT JOIN air_tasks AS t ON t.task_id=a.task_id
               WHERE a.account=? AND a.admission_id=?''', (account, admission_id),
        ).fetchone()
        if row is None or row[0] in ('open', 'cancelled'):
            return None
        if row[0] != 'committed' or not row[1] or row[2] != account or not row[3]:
            raise RuntimeError('invalid committed admission task')
        payload = json.loads(row[3])
        if not isinstance(payload, dict):
            raise RuntimeError('invalid committed admission payload')
        return {'state': 'committed', 'task_id': row[1], 'payload': payload}

    def cancel_admission(self, account: str, admission_id: str) -> dict[str, Any]:
        """Fence late submits or return the receipt of the submit that won."""
        account = self._identifier(account, 'account')
        admission_id = self._identifier(admission_id, 'admission')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            self.db.execute(
                "INSERT OR IGNORE INTO air_task_admissions(account,admission_id,state) VALUES(?,?,'cancelled')",
                (account, admission_id),
            )
            self.db.execute(
                "UPDATE air_task_admissions SET state='cancelled' WHERE account=? AND admission_id=? AND state='open'",
                (account, admission_id),
            )
            row = self.db.execute(
                'SELECT state,task_id FROM air_task_admissions WHERE account=? AND admission_id=?',
                (account, admission_id),
            ).fetchone()
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return {'state': row[0], 'task_id': row[1]}

    def submit(
        self,
        task_id: str,
        account: str,
        session_id: str,
        payload: dict[str, Any],
        *,
        delivery_context: dict[str, Any] | None = None,
        admission_id: str | None = None,
        activate: bool = False,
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
        admission_id = self._identifier(admission_id, 'admission') if admission_id is not None else None
        now_ms = self._now_ms()
        self.db.execute('BEGIN IMMEDIATE')
        try:
            if admission_id is not None:
                admission = self.db.execute(
                    'SELECT state,task_id FROM air_task_admissions WHERE account=? AND admission_id=?',
                    (account, admission_id),
                ).fetchone()
                if admission is None or admission[0] == 'cancelled':
                    raise TaskConflict('admission is not open')
                if admission[0] == 'committed' and admission[1] != task_id:
                    raise TaskConflict('admission identity collision')
                owner = self.db.execute(
                    'SELECT account,admission_id FROM air_task_admissions WHERE task_id=?', (task_id,),
                ).fetchone()
                if owner is not None and owner != (account, admission_id):
                    raise TaskConflict('task admission collision')
                # Do not attach a new reservation to an independently existing task.
                existing_task = self.db.execute(
                    'SELECT 1 FROM air_tasks WHERE task_id=?', (task_id,),
                ).fetchone()
                if admission[0] == 'open' and existing_task is not None:
                    raise TaskConflict('task admission collision')
                if admission[0] == 'committed' and existing_task is None:
                    raise TaskConflict('committed admission task is missing')
            self.db.execute('''INSERT OR IGNORE INTO air_tasks(
                task_id,account,session_id,payload,task_type,state,created_at_ms,updated_at_ms,
                delivery_context,delivery_updated_at_ms,priority
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?)''', (
                task_id, account, session_id, encoded, self._task_type(payload), 'staged', now_ms, now_ms,
                encoded_delivery, now_ms, self._task_priority(payload),
            ))
            row = self.db.execute(
                'SELECT account,session_id,payload,delivery_context FROM air_tasks WHERE task_id=?',
                (task_id,),
            ).fetchone()
            if row != (account, session_id, encoded, encoded_delivery):
                raise TaskConflict('task identity collision')
            if activate:
                task_state = self.db.execute('SELECT state FROM air_tasks WHERE task_id=?', (task_id,)).fetchone()
                if task_state[0] not in ('staged', 'pending', 'claimed', 'completed'):
                    raise TaskConflict('task binding mismatch')
                if task_state[0] == 'staged':
                    self.db.execute("UPDATE air_tasks SET state='pending',updated_at_ms=? WHERE task_id=?", (now_ms, task_id))
            if admission_id is not None and admission[0] == 'open':
                self.db.execute(
                    "UPDATE air_task_admissions SET state='committed',task_id=? WHERE account=? AND admission_id=? AND state='open'",
                    (task_id, account, admission_id),
                )
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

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

    def claim(
        self,
        account: str,
        owner: str,
        *,
        lease_ms: int = 120_000,
        max_attempts: int = 3,
        excluded_task_ids: tuple[str, ...] = (),
    ) -> dict[str, Any] | None:
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        lease_ms = self._lease_ms(lease_ms)
        if type(max_attempts) is not int or not 1 <= max_attempts <= 100:
            raise ValueError('invalid max claim attempts')
        if not isinstance(excluded_task_ids, tuple) or len(excluded_task_ids) > 64:
            raise ValueError('invalid excluded task ids')
        excluded = tuple(dict.fromkeys(self._identifier(value, 'task') for value in excluded_task_ids))
        exclusion_sql = f" AND task_id NOT IN ({','.join('?' for _ in excluded)})" if excluded else ''
        now_ms = self._now_ms()
        lease_expires_at_ms = now_ms + lease_ms
        # Long-polling adapters call claim even when the queue is idle.  Do not
        # acquire SQLite's single writer lock unless this call can actually
        # refresh/recover/claim work.  A concurrent local submit wakes the
        # runtime condition; an external submit is observed on the next bounded
        # poll, while genuine write contention still fails closed below.
        actionable = self.db.execute(
            """SELECT 1 FROM air_tasks WHERE account=? AND (
                       (state='claimed' AND claim_lease_expires_at_ms<=?)
                    OR (state='claimed' AND owner=?"""
            + exclusion_sql + ") OR (state='pending'" + exclusion_sql + ")) LIMIT 1",
            (account, now_ms, owner, *excluded, *excluded),
        ).fetchone()
        if actionable is None:
            return None
        self.db.execute('BEGIN IMMEDIATE')
        try:
            # Requeue abandoned work and dead-letter repeatedly abandoned tasks.
            self.db.execute(
                """UPDATE air_tasks
                      SET state='dead_letter',owner=NULL,failure_reason='claim_lease_exhausted',
                          claim_lease_expires_at_ms=0,updated_at_ms=?,
                          delivery_state='not_applicable',delivery_updated_at_ms=?,
                          delivery_error='claim_lease_exhausted'
                    WHERE account=? AND state='claimed' AND claim_lease_expires_at_ms<=?
                      AND claim_attempts>=?""",
                (now_ms, now_ms, account, now_ms, max_attempts),
            )
            self.db.execute(
                """UPDATE air_tasks
                      SET state='pending',owner=NULL,claim_lease_expires_at_ms=0,updated_at_ms=?
                    WHERE account=? AND state='claimed' AND claim_lease_expires_at_ms<=?
                      AND claim_attempts<?""",
                (now_ms, account, now_ms, max_attempts),
            )
            # Queue age gate: work that waited longer than the patience bound is
            # about messages the user has long moved past.  Expire it before the
            # claim so it never enters a model session, then never retry it.
            self.db.execute(
                """UPDATE air_tasks
                      SET state='failed',owner=NULL,failure_reason=?,
                          claim_lease_expires_at_ms=0,updated_at_ms=?,
                          delivery_state='not_applicable',delivery_updated_at_ms=?,
                          delivery_error=?
                    WHERE account=? AND state='pending' AND created_at_ms>0
                      AND created_at_ms<=?""",
                (
                    STALE_TASK_REASON, now_ms, now_ms, STALE_TASK_REASON,
                    account, now_ms - self.max_task_age_ms,
                ),
            )
            # A second process with the same stable adapter id takes over by
            # advancing the fencing epoch, so the prior process becomes stale.
            row = self.db.execute(
                """SELECT task_id,session_id,payload,backend_session_id,claim_epoch,claim_attempts
                     FROM air_tasks WHERE account=? AND owner=? AND state='claimed'"""
                + exclusion_sql + " ORDER BY priority,rowid LIMIT 1",
                (account, owner, *excluded),
            ).fetchone()
            in_flight = row is not None
            if row is not None:
                epoch = int(row[4] or 0) + 1
                self.db.execute(
                    """UPDATE air_tasks SET claim_epoch=?,claim_lease_expires_at_ms=?,updated_at_ms=?
                         WHERE task_id=? AND state='claimed' AND owner=?""",
                    (epoch, lease_expires_at_ms, now_ms, row[0], owner),
                )
                row = (*row[:4], epoch, row[5])
            else:
                row = self.db.execute(
                    """SELECT task_id,session_id,payload,backend_session_id,claim_epoch,claim_attempts
                         FROM air_tasks AS candidate WHERE account=? AND state='pending'"""
                    + exclusion_sql + """
                          AND NOT EXISTS (
                              SELECT 1 FROM air_tasks AS blocker
                               WHERE blocker.account=candidate.account
                                 AND blocker.session_id=candidate.session_id
                                 AND (blocker.state='claimed'
                                      OR (blocker.state IN ('staged','pending')
                                          AND blocker.rowid<candidate.rowid))
                          ) ORDER BY priority,rowid LIMIT 1""",
                    (account, *excluded),
                ).fetchone()
                if row:
                    epoch = int(row[4] or 0) + 1
                    attempts = int(row[5] or 0) + 1
                    changed = self.db.execute(
                        """UPDATE air_tasks
                              SET state='claimed',owner=?,claim_epoch=?,claim_attempts=?,
                                  claim_lease_expires_at_ms=?,updated_at_ms=?
                            WHERE task_id=? AND state='pending'""",
                        (owner, epoch, attempts, lease_expires_at_ms, now_ms, row[0]),
                    ).rowcount
                    if changed != 1:
                        raise TaskConflict('task claim race')
                    row = (*row[:4], epoch, attempts)
            binding = None
            if row:
                binding = self.db.execute(
                    'SELECT backend_session_id FROM air_session_bindings WHERE account=? AND session_id=? AND owner=?',
                    (account, row[1], owner),
                ).fetchone()
                inherited = str(binding[0]) if binding else ''
                task_binding = str(row[3] or '')
                if task_binding and task_binding != inherited:
                    if in_flight:
                        raise TaskConflict('task session binding mismatch')
                    # A queued task keeps the binding it had when it was last
                    # handed out.  If the adapter has since recreated that
                    # session, the stale id can never match again and would
                    # wedge the queue head forever; the live binding wins.
                    self.db.execute(
                        'UPDATE air_tasks SET backend_session_id=?,updated_at_ms=? WHERE task_id=?',
                        (inherited or None, now_ms, row[0]),
                    )
                    row = (*row[:3], inherited or None, row[4], row[5])
                elif inherited and not task_binding:
                    self.db.execute(
                        'UPDATE air_tasks SET backend_session_id=?,updated_at_ms=? WHERE task_id=?',
                        (inherited, now_ms, row[0]),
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
            'claim_epoch': int(row[4]), 'claim_attempt': int(row[5]),
            'claim_lease_expires_at_ms': lease_expires_at_ms,
        }

    def heartbeat(
        self,
        task_id: str,
        account: str,
        owner: str,
        claim_epoch: int,
        *,
        lease_ms: int = 120_000,
    ) -> dict[str, int]:
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        claim_epoch = self._claim_epoch(claim_epoch)
        lease_ms = self._lease_ms(lease_ms)
        now_ms = self._now_ms()
        expires = now_ms + lease_ms
        changed = self.db.execute(
            """UPDATE air_tasks SET claim_lease_expires_at_ms=?,updated_at_ms=?
                 WHERE task_id=? AND account=? AND owner=? AND state='claimed'
                   AND claim_epoch=? AND claim_lease_expires_at_ms>?""",
            (expires, now_ms, task_id, account, owner, claim_epoch, now_ms),
        ).rowcount
        self.db.commit()
        if changed != 1:
            raise TaskConflict('task claim lease lost')
        return {'claim_epoch': claim_epoch, 'claim_lease_expires_at_ms': expires}

    def bind_session(self, task_id: str, account: str, owner: str, backend_session_id: str, claim_epoch: int) -> dict[str, str]:
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        backend_session_id = self._identifier(backend_session_id, 'backend session')
        claim_epoch = self._claim_epoch(claim_epoch)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute(
                'SELECT session_id,state,owner,backend_session_id,claim_epoch,claim_lease_expires_at_ms FROM air_tasks WHERE task_id=? AND account=?',
                (task_id, account),
            ).fetchone()
            if (not row or row[1] != 'claimed' or row[2] != owner or int(row[4] or 0) != claim_epoch
                    or int(row[5] or 0) <= self._now_ms()):
                raise TaskConflict('task ownership mismatch')
            session_id = str(row[0])
            existing = self.db.execute(
                'SELECT owner,backend_session_id FROM air_session_bindings WHERE account=? AND session_id=?',
                (account, session_id),
            ).fetchone()
            now_ms = self._now_ms()
            if existing is None:
                if row[3] not in (None, '', backend_session_id):
                    raise TaskConflict('task session binding mismatch')
                self.db.execute(
                    'INSERT INTO air_session_bindings(account,session_id,owner,backend_session_id,updated_at_ms) VALUES(?,?,?,?,?)',
                    (account, session_id, owner, backend_session_id, now_ms),
                )
            elif existing[0] != owner:
                raise TaskConflict('session binding mismatch')
            elif existing[1] != backend_session_id:
                # The adapter recreated its backend session for this AIR
                # session.  Adopt the live id (a fresh turn stream, so its
                # cursor restarts) unless another in-flight task still depends
                # on the previous one.
                if self._other_claim_holds_binding(account, session_id, owner, task_id, str(existing[1] or '')):
                    raise TaskConflict('session binding mismatch')
                self.db.execute(
                    '''UPDATE air_session_bindings SET backend_session_id=?,output_cursor=0,updated_at_ms=?
                        WHERE account=? AND session_id=? AND owner=?''',
                    (backend_session_id, now_ms, account, session_id, owner),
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

    def rebind_archived_session(self, task_id: str, account: str, owner: str, expected_backend_session_id: str, backend_session_id: str, claim_epoch: int) -> dict[str, str]:
        """CAS the binding and claimed task together; retries are idempotent."""
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        expected = self._identifier(expected_backend_session_id, 'expected backend session')
        replacement = self._identifier(backend_session_id, 'backend session')
        claim_epoch = self._claim_epoch(claim_epoch)
        if expected == replacement:
            raise ValueError('replacement must differ')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute('SELECT session_id,state,owner,backend_session_id,claim_epoch,claim_lease_expires_at_ms FROM air_tasks WHERE task_id=? AND account=?', (task_id, account)).fetchone()
            if (not row or row[1] != 'claimed' or row[2] != owner or int(row[4] or 0) != claim_epoch
                    or int(row[5] or 0) <= self._now_ms()):
                raise TaskConflict('task ownership mismatch')
            binding = self.db.execute('SELECT owner,backend_session_id FROM air_session_bindings WHERE account=? AND session_id=?', (account, row[0])).fetchone()
            if binding == (owner, replacement) and row[3] == replacement:
                self.db.commit()
                return {'session_id': row[0], 'backend_session_id': replacement}
            if binding != (owner, expected) or row[3] != expected:
                raise TaskConflict('session binding mismatch')
            now = self._now_ms()
            self.db.execute('UPDATE air_session_bindings SET backend_session_id=?,output_cursor=0,updated_at_ms=? WHERE account=? AND session_id=? AND owner=? AND backend_session_id=?', (replacement, now, account, row[0], owner, expected))
            self.db.execute('UPDATE air_tasks SET backend_session_id=?,updated_at_ms=? WHERE task_id=? AND account=? AND owner=? AND state=? AND backend_session_id=?', (replacement, now, task_id, account, owner, 'claimed', expected))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return {'session_id': row[0], 'backend_session_id': replacement}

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
                      failure_reason,priority,claim_epoch,claim_attempts,claim_lease_expires_at_ms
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
            'delivery_error': str(row[10] or ''), 'failure_reason': str(row[11] or ''),
            'priority': int(row[12] or 0), 'claim_epoch': int(row[13] or 0),
            'claim_attempts': int(row[14] or 0), 'claim_lease_expires_at_ms': int(row[15] or 0),
        }

    def completion_response_contract(
        self,
        task_id: str,
        account: str,
        owner: str,
        claim_epoch: int,
    ) -> dict[str, Any] | None:
        """Read the immutable task-specific contract for its current owner."""
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        claim_epoch = self._claim_epoch(claim_epoch)
        row = self.db.execute(
            'SELECT state,owner,payload,claim_epoch,claim_lease_expires_at_ms FROM air_tasks WHERE task_id=? AND account=?',
            (task_id, account),
        ).fetchone()
        active = bool(row and row[0] == 'claimed' and row[1] == owner
                      and int(row[3] or 0) == claim_epoch and int(row[4] or 0) > self._now_ms())
        terminal_retry = bool(row and row[0] == 'completed' and row[1] == owner
                              and int(row[3] or 0) == claim_epoch)
        if not active and not terminal_retry:
            raise TaskConflict('task ownership mismatch')
        payload = json.loads(row[2])
        request = payload.get('model_request') if isinstance(payload, dict) else None
        contract = request.get('response_contract') if isinstance(request, dict) else None
        return dict(contract) if isinstance(contract, dict) else None

    def complete(self, task_id: str, account: str, owner: str, claim_epoch: int, reply: dict[str, Any]) -> None:
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        claim_epoch = self._claim_epoch(claim_epoch)
        if not isinstance(reply, dict):
            raise ValueError('invalid reply')
        encoded = json.dumps(reply, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute('SELECT state,reply,session_id,backend_session_id,claim_epoch,claim_lease_expires_at_ms FROM air_tasks WHERE task_id=? AND account=? AND owner=?', (task_id, account, owner)).fetchone()
            if (row and row[0] == 'completed' and int(row[4] or 0) == claim_epoch):
                if row[1] != encoded:
                    raise TaskConflict('task ownership or reply mismatch')
                self.db.commit()
                return
            binding = self.db.execute(
                'SELECT backend_session_id FROM air_session_bindings WHERE account=? AND session_id=? AND owner=?',
                (account, str(row[2]) if row else '', owner),
            ).fetchone()
            if (not row or not row[3] or not binding or binding[0] != row[3]
                    or row[0] != 'claimed' or int(row[4] or 0) != claim_epoch
                    or int(row[5] or 0) <= self._now_ms()):
                raise TaskConflict('task ownership or reply mismatch')
            now_ms = self._now_ms()
            changed = self.db.execute(
                """UPDATE air_tasks SET state='completed',reply=?,updated_at_ms=?,
                           claim_lease_expires_at_ms=0,delivery_state='pending',
                           delivery_updated_at_ms=?,delivery_error=NULL
                   WHERE task_id=? AND state='claimed' AND owner=? AND claim_epoch=?""",
                (encoded, now_ms, now_ms, task_id, owner, claim_epoch),
            ).rowcount
            if changed != 1:
                raise TaskConflict('task claim lease lost')
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def fail(self, task_id: str, account: str, owner: str, claim_epoch: int, reason: str) -> None:
        """Terminally release one owned task that cannot satisfy its AIR contract."""
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'owner')
        claim_epoch = self._claim_epoch(claim_epoch)
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1024 or any(ord(char) < 32 for char in reason):
            raise ValueError('invalid task failure reason')
        reason = reason.strip()
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute(
                'SELECT state,owner,failure_reason,claim_epoch,claim_lease_expires_at_ms FROM air_tasks WHERE task_id=? AND account=?',
                (task_id, account),
            ).fetchone()
            if row and row[0] in ('failed', 'dead_letter', 'cancelled'):
                # Already terminal (expired, dead-lettered or cancelled): the
                # adapter's cleanup must stay idempotent instead of turning a
                # settled task into an MCP error.  The first reason wins.
                self.db.commit()
                return
            if (not row or row[1] != owner or row[0] != 'claimed'
                    or int(row[3] or 0) != claim_epoch or int(row[4] or 0) <= self._now_ms()):
                raise TaskConflict('task ownership or failure mismatch')
            now_ms = self._now_ms()
            changed = self.db.execute(
                """UPDATE air_tasks
                      SET state='failed',failure_reason=?,updated_at_ms=?,claim_lease_expires_at_ms=0,
                          delivery_state='not_applicable',delivery_updated_at_ms=?,delivery_error=?
                    WHERE task_id=? AND state='claimed' AND owner=? AND claim_epoch=?""",
                (reason, now_ms, now_ms, reason, task_id, owner, claim_epoch),
            ).rowcount
            if changed != 1:
                raise TaskConflict('task claim lease lost')
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def claim_delivery(self, account: str, owner: str, *, lane: str = 'all') -> dict[str, Any] | None:
        """Claim or recover one completed result for AIR-owned outbound delivery."""
        account = self._identifier(account, 'account')
        owner = self._identifier(owner, 'delivery owner')
        if lane not in {'all', 'media', 'regular'}:
            raise ValueError('invalid delivery lane')
        lane_filter = " AND task_type='in_turn_media'" if lane == 'media' else " AND task_type!='in_turn_media'" if lane == 'regular' else ''
        claimed_sql = """SELECT task_id,session_id,payload,reply,delivery_context,delivery_payload,delivery_attempts
                           FROM air_tasks
                          WHERE account=? AND state='completed' AND delivery_state='claimed'
                            AND delivery_owner=?""" + lane_filter + " ORDER BY priority,rowid LIMIT 1"
        pending_sql = """SELECT task_id,session_id,payload,reply,delivery_context,delivery_payload,delivery_attempts
                           FROM air_tasks
                          WHERE account=? AND state='completed' AND delivery_state='pending'""" + lane_filter + " ORDER BY priority,rowid LIMIT 1"

        row = self.db.execute(claimed_sql, (account, owner)).fetchone()
        if row is None:
            pending = self.db.execute(
                """SELECT 1 FROM air_tasks
                     WHERE account=? AND state='completed' AND delivery_state='pending'""" + lane_filter + " LIMIT 1",
                (account,),
            ).fetchone()
            if pending is None:
                return None

            self.db.execute('BEGIN IMMEDIATE')
            try:
                row = self.db.execute(claimed_sql, (account, owner)).fetchone()
                if row is None:
                    row = self.db.execute(pending_sql, (account,)).fetchone()
                if row is not None:
                    now_ms = self._now_ms()
                    changed = self.db.execute(
                        """UPDATE air_tasks
                              SET delivery_state='claimed',delivery_owner=?,
                                  delivery_attempts=delivery_attempts+1,delivery_updated_at_ms=?
                            WHERE task_id=? AND delivery_state='pending'""",
                        (owner, now_ms, row[0]),
                    ).rowcount
                    if changed != 1:
                        raise TaskConflict('delivery claim lost')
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
