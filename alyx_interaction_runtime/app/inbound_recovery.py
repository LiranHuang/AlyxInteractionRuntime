"""Durable, account-scoped ingress waiting for a verified SnowLuma account.

The existing dedupe file holds processing receipts, not raw events. This inbox
retains those events until the canonical webhook has completed admission/routing.
One in-process consumer drains it; pending rows survive restart without leases.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

from alyx_interaction_runtime.app.audit_logger import audit
from alyx_interaction_runtime.app.runtime_paths import hot_state_root
from alyx_interaction_runtime.app.snowluma_account_runtime import read_snowluma_account_state


class PendingInboundStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, timeout=10, check_same_thread=False)
        self._db.execute('PRAGMA journal_mode=WAL')
        self._db.execute('PRAGMA synchronous=FULL')
        self._db.execute('''CREATE TABLE IF NOT EXISTS pending_inbound (
            seq INTEGER PRIMARY KEY, event_key TEXT NOT NULL UNIQUE,
            account TEXT NOT NULL, body TEXT NOT NULL, received_ms INTEGER NOT NULL,
            generation INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0, error_type TEXT NOT NULL DEFAULT '',
            completed_ms INTEGER NOT NULL DEFAULT 0
        )''')
        self._db.execute('CREATE INDEX IF NOT EXISTS pending_inbound_account_queue ON pending_inbound(account,state,seq)')
        self._db.execute('CREATE INDEX IF NOT EXISTS pending_inbound_completed ON pending_inbound(state,completed_ms)')
        self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def enqueue(self, body: dict[str, Any], generation: int, received_at: float) -> dict[str, Any]:
        account = str(body.get('self_id') or '')
        if not account.isascii() or not account.isdecimal():
            raise ValueError('pending inbound account missing')
        encoded = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        identity = [account, body.get('post_type'), body.get('message_type'),
                    str(body.get('group_id') or ''), str(body.get('user_id') or ''),
                    str(body.get('message_id') or '') or encoded]
        key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
        with self._lock, self._db:
            self._db.execute('DELETE FROM pending_inbound WHERE state=? AND completed_ms<?',
                             ('completed', int((time.time() - 7 * 86400) * 1000)))
            self._db.execute('''INSERT OR IGNORE INTO pending_inbound
                (event_key,account,body,received_ms,generation) VALUES(?,?,?,?,?)''',
                (key, account, encoded, int(received_at * 1000), int(generation)))
            state = self._db.execute('SELECT state FROM pending_inbound WHERE event_key=?', (key,)).fetchone()[0]
        return {'event_key': key, 'state': state}

    def has_pending(self, account: str) -> bool:
        with self._lock:
            return self._db.execute('SELECT 1 FROM pending_inbound WHERE account=? AND state=? LIMIT 1',
                                    (account, 'pending')).fetchone() is not None

    def head(self, account: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute('''SELECT event_key,body,received_ms,generation FROM pending_inbound
                WHERE account=? AND state=? ORDER BY seq LIMIT 1''', (account, 'pending')).fetchone()
        return {'event_key': row[0], 'body': json.loads(row[1]), 'received_at': row[2] / 1000,
                'generation': row[3]} if row else None

    def finish(self, key: str) -> None:
        with self._lock, self._db:
            # Keep a small dedupe tombstone, never retain completed message text.
            self._db.execute("UPDATE pending_inbound SET state='completed',body='{}',completed_ms=? WHERE event_key=?",
                             (int(time.time() * 1000), key))

    def failed(self, key: str, error_type: str) -> None:
        with self._lock, self._db:
            self._db.execute('UPDATE pending_inbound SET attempts=attempts+1,error_type=? WHERE event_key=?',
                             (error_type, key))


_STORE: PendingInboundStore | None = None
_STORE_LOCK = threading.Lock()


def pending_inbound_store() -> PendingInboundStore:
    global _STORE
    with _STORE_LOCK:
        if _STORE is None:
            _STORE = PendingInboundStore(hot_state_root() / 'inbound_pending.sqlite3')
        return _STORE


async def run_pending_inbound(stop: asyncio.Event, replay: Callable[[dict[str, Any]], bool]) -> None:
    store = pending_inbound_store()
    while not stop.is_set():
        delay = 1.0
        state = read_snowluma_account_state()
        account = str(state.get('active_self_id') or '')
        entry = store.head(account) if state.get('api_ready') and account else None
        if entry:
            try:
                if await asyncio.to_thread(replay, entry):
                    store.finish(entry['event_key'])
                    audit('inbound_buffer_replayed', message_id=str(entry['body'].get('message_id') or ''),
                          event_key=entry['event_key'], account_id=account)
                    continue
            except Exception as exc:
                store.failed(entry['event_key'], type(exc).__name__)
                audit('inbound_buffer_replay_failed', event_key=entry['event_key'], error_type=type(exc).__name__)
                delay = 5.0
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass
