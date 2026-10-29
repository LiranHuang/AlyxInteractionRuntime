"""Durable task ownership for model adapters; transport and delivery stay separate."""
from __future__ import annotations

import json
import sqlite3
from typing import Any


class TaskConflict(ValueError):
    pass


class AirTaskStore:
    def __init__(self, connection: sqlite3.Connection):
        self.db = connection
        self.db.execute('''CREATE TABLE IF NOT EXISTS air_tasks (
            task_id TEXT PRIMARY KEY, account TEXT NOT NULL, session_id TEXT NOT NULL,
            payload TEXT NOT NULL, state TEXT NOT NULL, owner TEXT, reply TEXT
        )''')
        self.db.commit()

    def submit(self, task_id: str, account: str, session_id: str, payload: dict[str, Any]) -> None:
        if not all(isinstance(x, str) and x.strip() for x in (task_id, account, session_id)) or not isinstance(payload, dict):
            raise ValueError('invalid task')
        encoded = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO air_tasks(task_id,account,session_id,payload,state) VALUES(?,?,?,?,?)',
                            (task_id, account, session_id, encoded, 'staged'))
            row = self.db.execute('SELECT account,session_id,payload FROM air_tasks WHERE task_id=?', (task_id,)).fetchone()
            if row != (account, session_id, encoded):
                raise TaskConflict('task identity collision')

    def activate(self, task_id: str, account: str, session_id: str) -> None:
        """Make a task claimable only after its AIR delivery route is durable."""
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute('SELECT state FROM air_tasks WHERE task_id=? AND account=? AND session_id=?',
                                  (task_id, account, session_id)).fetchone()
            if not row or row[0] not in ('staged', 'pending', 'claimed', 'completed'):
                raise TaskConflict('task binding mismatch')
            if row[0] == 'staged':
                self.db.execute("UPDATE air_tasks SET state='pending' WHERE task_id=?", (task_id,))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def claim(self, account: str, owner: str) -> dict[str, Any] | None:
        if not account or not owner:
            raise ValueError('account and owner required')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            # A retry by the same stable adapter must recover its prior claim,
            # not silently take a second task after a lost response or restart.
            row = self.db.execute("SELECT task_id,session_id,payload FROM air_tasks WHERE account=? AND owner=? AND state='claimed' ORDER BY rowid LIMIT 1", (account, owner)).fetchone()
            if row is None:
                row = self.db.execute("SELECT task_id,session_id,payload FROM air_tasks WHERE account=? AND state='pending' ORDER BY rowid LIMIT 1", (account,)).fetchone()
                if row:
                    self.db.execute("UPDATE air_tasks SET state='claimed',owner=? WHERE task_id=? AND state='pending'", (owner, row[0]))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return {'task_id': row[0], 'session_id': row[1], 'payload': json.loads(row[2])} if row else None

    def result(self, task_id: str, account: str) -> dict[str, Any] | None:
        if not task_id or not account:
            raise ValueError('task and account required')
        row = self.db.execute("SELECT reply FROM air_tasks WHERE task_id=? AND account=? AND state='completed'", (task_id, account)).fetchone()
        return json.loads(row[0]) if row else None

    def complete(self, task_id: str, account: str, owner: str, reply: dict[str, Any]) -> None:
        if not isinstance(reply, dict):
            raise ValueError('invalid reply')
        encoded = json.dumps(reply, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute('SELECT state,reply FROM air_tasks WHERE task_id=? AND account=? AND owner=?', (task_id, account, owner)).fetchone()
            if not row or (row[0] == 'completed' and row[1] != encoded) or row[0] not in ('claimed', 'completed'):
                raise TaskConflict('task ownership or reply mismatch')
            if row[0] == 'claimed':
                self.db.execute("UPDATE air_tasks SET state='completed',reply=? WHERE task_id=?", (encoded, task_id))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
