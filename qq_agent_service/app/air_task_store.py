"""Durable task ownership for model adapters; transport and delivery stay separate."""
from __future__ import annotations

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
            updated_at_ms INTEGER NOT NULL DEFAULT 0
        )''')
        columns = {str(row[1]) for row in self.db.execute('PRAGMA table_info(air_tasks)')}
        for name, declaration in (
            ('backend_session_id', 'TEXT'),
            ('created_at_ms', 'INTEGER NOT NULL DEFAULT 0'),
            ('updated_at_ms', 'INTEGER NOT NULL DEFAULT 0'),
        ):
            if name not in columns:
                self.db.execute(f'ALTER TABLE air_tasks ADD COLUMN {name} {declaration}')
        self.db.execute('''CREATE TABLE IF NOT EXISTS air_session_bindings (
            account TEXT NOT NULL, session_id TEXT NOT NULL, owner TEXT NOT NULL,
            backend_session_id TEXT NOT NULL, updated_at_ms INTEGER NOT NULL,
            PRIMARY KEY(account, session_id)
        )''')
        self.db.commit()

    @staticmethod
    def _now_ms() -> int:
        return int(time.time() * 1000)

    @staticmethod
    def _identifier(value: Any, name: str) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > 256 or any(ord(char) < 32 for char in value):
            raise ValueError(f'invalid {name}')
        return value.strip()

    def submit(self, task_id: str, account: str, session_id: str, payload: dict[str, Any]) -> None:
        task_id = self._identifier(task_id, 'task')
        account = self._identifier(account, 'account')
        session_id = self._identifier(session_id, 'session')
        if not isinstance(payload, dict):
            raise ValueError('invalid task')
        encoded = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        now_ms = self._now_ms()
        with self.db:
            self.db.execute('''INSERT OR IGNORE INTO air_tasks(
                task_id,account,session_id,payload,state,created_at_ms,updated_at_ms
            ) VALUES(?,?,?,?,?,?,?)''', (task_id, account, session_id, encoded, 'staged', now_ms, now_ms))
            row = self.db.execute('SELECT account,session_id,payload FROM air_tasks WHERE task_id=?', (task_id,)).fetchone()
            if row != (account, session_id, encoded):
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
            row = self.db.execute("SELECT task_id,session_id,payload FROM air_tasks WHERE account=? AND owner=? AND state='claimed' ORDER BY rowid LIMIT 1", (account, owner)).fetchone()
            if row is None:
                row = self.db.execute("SELECT task_id,session_id,payload FROM air_tasks WHERE account=? AND state='pending' ORDER BY rowid LIMIT 1", (account,)).fetchone()
                if row:
                    self.db.execute("UPDATE air_tasks SET state='claimed',owner=?,updated_at_ms=? WHERE task_id=? AND state='pending'", (owner, self._now_ms(), row[0]))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        if not row:
            return None
        binding = self.db.execute(
            'SELECT backend_session_id FROM air_session_bindings WHERE account=? AND session_id=? AND owner=?',
            (account, row[1], owner),
        ).fetchone()
        return {
            'task_id': row[0], 'session_id': row[1], 'payload': json.loads(row[2]),
            'backend_session_id': str(binding[0]) if binding else '',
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
            'SELECT session_id,state,owner,backend_session_id,created_at_ms,updated_at_ms FROM air_tasks WHERE task_id=? AND account=?',
            (task_id, account),
        ).fetchone()
        if not row:
            return None
        return {
            'task_id': task_id, 'session_id': str(row[0]), 'state': str(row[1]),
            'owner': str(row[2] or ''), 'backend_session_id': str(row[3] or ''),
            'created_at_ms': int(row[4] or 0), 'updated_at_ms': int(row[5] or 0),
        }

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
                self.db.execute("UPDATE air_tasks SET state='completed',reply=?,updated_at_ms=? WHERE task_id=?", (encoded, self._now_ms(), task_id))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
