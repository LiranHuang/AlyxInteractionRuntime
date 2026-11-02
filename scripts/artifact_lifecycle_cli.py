#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_DB = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'alyx/artifact_lifecycle.sqlite3'


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys=ON')
    connection.execute('PRAGMA journal_mode=WAL')
    connection.execute('PRAGMA synchronous=FULL')
    connection.execute('PRAGMA busy_timeout=5000')
    return connection


def _bootstrap(connection: sqlite3.Connection, *, actor: str, evidence: str) -> dict[str, Any]:
    with connection:
        connection.executescript('''
            CREATE TABLE IF NOT EXISTS ledger_meta (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                schema_version INTEGER NOT NULL,
                ledger_revision INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS governed_roots (
                location TEXT PRIMARY KEY,
                purpose TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS artifacts (
                artifact_id TEXT PRIMARY KEY,
                location TEXT NOT NULL UNIQUE,
                owner TEXT NOT NULL,
                producer TEXT NOT NULL,
                purpose TEXT NOT NULL,
                classification TEXT NOT NULL CHECK (classification IN ('temporary', 'long_term')),
                state TEXT NOT NULL,
                entry_revision INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                references_json TEXT NOT NULL,
                cleanup_trigger_json TEXT,
                retention_basis TEXT,
                live_consumer TEXT,
                review_condition TEXT,
                retirement_condition TEXT,
                terminal_evidence TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS artifact_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                artifact_id TEXT,
                actor TEXT NOT NULL,
                operation TEXT NOT NULL,
                expected_ledger_revision INTEGER,
                expected_entry_revision INTEGER,
                committed_ledger_revision INTEGER NOT NULL,
                committed_entry_revision INTEGER,
                occurred_at TEXT NOT NULL,
                evidence TEXT NOT NULL,
                FOREIGN KEY (artifact_id) REFERENCES artifacts(artifact_id)
            );
        ''')
        row = connection.execute('SELECT ledger_revision FROM ledger_meta WHERE singleton=1').fetchone()
        if row is None:
            now = _now()
            connection.execute(
                'INSERT INTO ledger_meta(singleton, schema_version, ledger_revision, updated_at) VALUES(1, ?, 1, ?)',
                (SCHEMA_VERSION, now),
            )
            connection.execute(
                '''INSERT INTO artifact_events(
                    artifact_id, actor, operation, expected_ledger_revision, expected_entry_revision,
                    committed_ledger_revision, committed_entry_revision, occurred_at, evidence
                ) VALUES(NULL, ?, 'bootstrap', 0, NULL, 1, NULL, ?, ?)''',
                (actor, now, evidence),
            )
    return _snapshot(connection)


def _meta(connection: sqlite3.Connection) -> sqlite3.Row:
    row = connection.execute('SELECT * FROM ledger_meta WHERE singleton=1').fetchone()
    if row is None:
        raise SystemExit('ledger_not_bootstrapped')
    return row


def _snapshot(connection: sqlite3.Connection) -> dict[str, Any]:
    meta = _meta(connection)
    artifacts = [dict(row) for row in connection.execute('SELECT * FROM artifacts ORDER BY artifact_id')]
    for item in artifacts:
        item['references'] = json.loads(item.pop('references_json'))
        trigger = item.pop('cleanup_trigger_json')
        item['cleanup_trigger'] = json.loads(trigger) if trigger else None
    return {
        'schema_version': int(meta['schema_version']),
        'ledger_revision': int(meta['ledger_revision']),
        'database': str(Path(connection.execute('PRAGMA database_list').fetchone()['file']).resolve()),
        'governed_roots': [dict(row) for row in connection.execute('SELECT * FROM governed_roots ORDER BY location')],
        'artifacts': artifacts,
    }


def _advance_meta(connection: sqlite3.Connection, expected_revision: int) -> tuple[int, str]:
    meta = _meta(connection)
    actual = int(meta['ledger_revision'])
    if actual != expected_revision:
        raise SystemExit(f'ledger_revision_conflict:expected={expected_revision}:actual={actual}')
    committed = actual + 1
    now = _now()
    connection.execute(
        'UPDATE ledger_meta SET ledger_revision=?, updated_at=? WHERE singleton=1',
        (committed, now),
    )
    return committed, now


def _register_root(connection: sqlite3.Connection, args: argparse.Namespace) -> dict[str, Any]:
    location = str(Path(args.location).expanduser().resolve())
    with connection:
        committed, now = _advance_meta(connection, args.expected_ledger_revision)
        connection.execute(
            'INSERT INTO governed_roots(location, purpose, created_at) VALUES(?, ?, ?)',
            (location, args.purpose, now),
        )
        connection.execute(
            '''INSERT INTO artifact_events(
                artifact_id, actor, operation, expected_ledger_revision, expected_entry_revision,
                committed_ledger_revision, committed_entry_revision, occurred_at, evidence
            ) VALUES(NULL, ?, 'register_root', ?, NULL, ?, NULL, ?, ?)''',
            (args.actor, args.expected_ledger_revision, committed, now, args.evidence),
        )
    return _snapshot(connection)


def _register(connection: sqlite3.Connection, args: argparse.Namespace) -> dict[str, Any]:
    location = str(Path(args.location).expanduser().resolve())
    roots = [Path(row['location']) for row in connection.execute('SELECT location FROM governed_roots')]
    target = Path(location)
    if not any(target == root or root in target.parents for root in roots):
        raise SystemExit('artifact_outside_governed_roots')
    references = json.loads(args.references)
    if not isinstance(references, list):
        raise SystemExit('references_must_be_array')
    trigger: dict[str, str] | None = None
    if args.classification == 'temporary':
        if not args.cleanup_trigger_type or not args.cleanup_trigger_value:
            raise SystemExit('temporary_cleanup_trigger_required')
        trigger = {'type': args.cleanup_trigger_type, 'value': args.cleanup_trigger_value}
    elif not all((args.retention_basis, args.live_consumer, args.review_condition, args.retirement_condition)):
        raise SystemExit('long_term_retention_fields_required')
    with connection:
        committed, now = _advance_meta(connection, args.expected_ledger_revision)
        connection.execute(
            '''INSERT INTO artifacts(
                artifact_id, location, owner, producer, purpose, classification, state, entry_revision,
                created_at, updated_at, references_json, cleanup_trigger_json, retention_basis,
                live_consumer, review_condition, retirement_condition, terminal_evidence
            ) VALUES(?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, '')''',
            (
                args.artifact_id, location, args.owner, args.producer, args.purpose,
                args.classification, args.state, now, now, json.dumps(references, ensure_ascii=False),
                json.dumps(trigger, ensure_ascii=False) if trigger else None,
                args.retention_basis or None, args.live_consumer or None,
                args.review_condition or None, args.retirement_condition or None,
            ),
        )
        connection.execute(
            '''INSERT INTO artifact_events(
                artifact_id, actor, operation, expected_ledger_revision, expected_entry_revision,
                committed_ledger_revision, committed_entry_revision, occurred_at, evidence
            ) VALUES(?, ?, 'register', ?, 0, ?, 1, ?, ?)''',
            (args.artifact_id, args.actor, args.expected_ledger_revision, committed, now, args.evidence),
        )
    return _snapshot(connection)


def _transition(connection: sqlite3.Connection, args: argparse.Namespace) -> dict[str, Any]:
    with connection:
        current = connection.execute(
            'SELECT entry_revision FROM artifacts WHERE artifact_id=?', (args.artifact_id,)
        ).fetchone()
        if current is None:
            raise SystemExit('artifact_not_found')
        actual_entry = int(current['entry_revision'])
        if actual_entry != args.expected_entry_revision:
            raise SystemExit(
                f'entry_revision_conflict:expected={args.expected_entry_revision}:actual={actual_entry}'
            )
        committed, now = _advance_meta(connection, args.expected_ledger_revision)
        next_entry = actual_entry + 1
        connection.execute(
            '''UPDATE artifacts SET state=?, entry_revision=?, updated_at=?, terminal_evidence=?
               WHERE artifact_id=?''',
            (args.state, next_entry, now, args.terminal_evidence, args.artifact_id),
        )
        connection.execute(
            '''INSERT INTO artifact_events(
                artifact_id, actor, operation, expected_ledger_revision, expected_entry_revision,
                committed_ledger_revision, committed_entry_revision, occurred_at, evidence
            ) VALUES(?, ?, 'transition', ?, ?, ?, ?, ?, ?)''',
            (
                args.artifact_id, args.actor, args.expected_ledger_revision,
                args.expected_entry_revision, committed, next_entry, now, args.evidence,
            ),
        )
    return _snapshot(connection)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='AlyxInteractionRuntime canonical artifact lifecycle ledger CLI')
    parser.add_argument('--database', default=str(DEFAULT_DB))
    sub = parser.add_subparsers(dest='command', required=True)

    bootstrap = sub.add_parser('bootstrap')
    bootstrap.add_argument('--actor', required=True)
    bootstrap.add_argument('--evidence', required=True)

    show = sub.add_parser('show')
    show.add_argument('--artifact-id')

    root = sub.add_parser('register-root')
    root.add_argument('--expected-ledger-revision', type=int, required=True)
    root.add_argument('--location', required=True)
    root.add_argument('--purpose', required=True)
    root.add_argument('--actor', required=True)
    root.add_argument('--evidence', required=True)

    register = sub.add_parser('register')
    register.add_argument('--expected-ledger-revision', type=int, required=True)
    register.add_argument('--artifact-id', required=True)
    register.add_argument('--location', required=True)
    register.add_argument('--owner', required=True)
    register.add_argument('--producer', required=True)
    register.add_argument('--purpose', required=True)
    register.add_argument('--classification', choices=('temporary', 'long_term'), required=True)
    register.add_argument('--state', default='reserved')
    register.add_argument('--references', default='[]')
    register.add_argument('--cleanup-trigger-type', choices=('deadline', 'event', 'gate'))
    register.add_argument('--cleanup-trigger-value')
    register.add_argument('--retention-basis')
    register.add_argument('--live-consumer')
    register.add_argument('--review-condition')
    register.add_argument('--retirement-condition')
    register.add_argument('--actor', required=True)
    register.add_argument('--evidence', required=True)

    transition = sub.add_parser('transition')
    transition.add_argument('--expected-ledger-revision', type=int, required=True)
    transition.add_argument('--expected-entry-revision', type=int, required=True)
    transition.add_argument('--artifact-id', required=True)
    transition.add_argument('--state', required=True)
    transition.add_argument('--terminal-evidence', default='')
    transition.add_argument('--actor', required=True)
    transition.add_argument('--evidence', required=True)
    return parser


def main() -> int:
    args = _parser().parse_args()
    connection = _connect(Path(args.database).expanduser())
    try:
        if args.command == 'bootstrap':
            result = _bootstrap(connection, actor=args.actor, evidence=args.evidence)
        elif args.command == 'show':
            result = _snapshot(connection)
            if args.artifact_id:
                result['artifacts'] = [
                    item for item in result['artifacts'] if item['artifact_id'] == args.artifact_id
                ]
        elif args.command == 'register-root':
            result = _register_root(connection, args)
        elif args.command == 'register':
            result = _register(connection, args)
        else:
            result = _transition(connection, args)
    finally:
        connection.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
