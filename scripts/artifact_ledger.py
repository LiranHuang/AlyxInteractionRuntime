from __future__ import annotations

import argparse
import hashlib
import json
import ntpath
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / 'state' / 'artifact_lifecycle.sqlite3'
SCHEMA_VERSION = '1'
GOVERNED_ROOTS = (
    str(ROOT.resolve()),
    r'D:\OpenClawWorkspaces\QQManagerAgent\memory',
    r'D:\OpenClawWorkspaces\QQManagerAgent\AGENTS.md',
    r'D:\OpenClawWorkspaces\QQManagerAgent\SOUL.md',
    r'D:\OpenClawWorkspaces\QQManagerAgent\scripts\fx_rate_deliver.sh',
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys=ON')
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('PRAGMA synchronous=FULL')
    con.execute('PRAGMA busy_timeout=10000')
    return con


def init() -> dict[str, Any]:
    con = _connect()
    try:
        con.executescript('''
            CREATE TABLE IF NOT EXISTS ledger_meta (
                singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                schema_version TEXT NOT NULL,
                global_revision INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS governed_roots (
                location TEXT PRIMARY KEY
            );
            CREATE TABLE IF NOT EXISTS artifacts (
                artifact_id TEXT PRIMARY KEY,
                location TEXT NOT NULL UNIQUE,
                owner TEXT NOT NULL,
                producer TEXT NOT NULL,
                purpose TEXT NOT NULL,
                classification TEXT NOT NULL CHECK(classification IN ('temporary','long_term')),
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
                artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
                actor TEXT NOT NULL,
                operation TEXT NOT NULL,
                expected_global_revision INTEGER NOT NULL,
                expected_entry_revision INTEGER,
                committed_global_revision INTEGER NOT NULL,
                committed_entry_revision INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                evidence TEXT NOT NULL
            );
        ''')
        now = _now()
        con.execute(
            'INSERT OR IGNORE INTO ledger_meta(singleton,schema_version,global_revision,updated_at) VALUES (1,?,?,?)',
            (SCHEMA_VERSION, 0, now),
        )
        for root in GOVERNED_ROOTS:
            con.execute('INSERT OR IGNORE INTO governed_roots(location) VALUES (?)', (root,))
        con.commit()
        return status(con)
    finally:
        con.close()


def status(con: sqlite3.Connection | None = None) -> dict[str, Any]:
    owned = con is None
    con = con or _connect()
    try:
        meta = con.execute('SELECT * FROM ledger_meta WHERE singleton=1').fetchone()
        return {
            'database': str(DB_PATH),
            'schema_version': str(meta['schema_version']) if meta else '',
            'global_revision': int(meta['global_revision']) if meta else -1,
            'governed_roots': [str(row['location']) for row in con.execute('SELECT location FROM governed_roots ORDER BY location')],
            'artifacts': [dict(row) for row in con.execute('SELECT * FROM artifacts ORDER BY location')],
        }
    finally:
        if owned:
            con.close()


def register(args: argparse.Namespace) -> dict[str, Any]:
    location = str(Path(args.location).resolve())
    if args.classification == 'temporary':
        trigger = json.loads(args.cleanup_trigger)
        if set(trigger) != {'type', 'value'} or trigger['type'] not in {'deadline', 'event', 'gate'}:
            raise ValueError('temporary_requires_exact_cleanup_trigger')
    else:
        trigger = None
        if not all((args.retention_basis, args.live_consumer, args.review_condition, args.retirement_condition)):
            raise ValueError('long_term_requires_retention_fields')
    con = _connect()
    try:
        con.execute('BEGIN IMMEDIATE')
        meta = con.execute('SELECT global_revision FROM ledger_meta WHERE singleton=1').fetchone()
        current = int(meta['global_revision'])
        if current != args.expected_global_revision:
            raise RuntimeError(f'global_revision_conflict:{current}')
        if con.execute('SELECT 1 FROM artifacts WHERE artifact_id=? OR location=?', (args.artifact_id, location)).fetchone():
            raise RuntimeError('artifact_or_location_already_registered')
        now = _now(); committed = current + 1
        con.execute('''INSERT INTO artifacts(
            artifact_id,location,owner,producer,purpose,classification,state,entry_revision,created_at,updated_at,
            references_json,cleanup_trigger_json,retention_basis,live_consumer,review_condition,retirement_condition
        ) VALUES (?,?,?,?,?,?,?,1,?,?,?,?,?,?,?,?)''', (
            args.artifact_id, location, args.owner, args.producer, args.purpose, args.classification, args.state,
            now, now, json.dumps(args.reference, ensure_ascii=False),
            json.dumps(trigger, ensure_ascii=False) if trigger else None,
            args.retention_basis or None, args.live_consumer or None, args.review_condition or None, args.retirement_condition or None,
        ))
        con.execute('UPDATE ledger_meta SET global_revision=?,updated_at=? WHERE singleton=1', (committed, now))
        con.execute('''INSERT INTO artifact_events(
            artifact_id,actor,operation,expected_global_revision,expected_entry_revision,
            committed_global_revision,committed_entry_revision,created_at,evidence
        ) VALUES (?,?,?,?,?,?,?,?,?)''', (args.artifact_id,args.actor,'register',current,None,committed,1,now,args.evidence))
        con.commit()
        return {'artifact_id': args.artifact_id, 'location': location, 'global_revision': committed, 'entry_revision': 1}
    except Exception:
        con.rollback(); raise
    finally:
        con.close()


def transition(args: argparse.Namespace) -> dict[str, Any]:
    con = _connect()
    try:
        con.execute('BEGIN IMMEDIATE')
        meta = con.execute('SELECT global_revision FROM ledger_meta WHERE singleton=1').fetchone()
        row = con.execute('SELECT entry_revision FROM artifacts WHERE artifact_id=?', (args.artifact_id,)).fetchone()
        if row is None:
            raise RuntimeError('artifact_not_found')
        current_global = int(meta['global_revision']); current_entry = int(row['entry_revision'])
        if current_global != args.expected_global_revision:
            raise RuntimeError(f'global_revision_conflict:{current_global}')
        if current_entry != args.expected_entry_revision:
            raise RuntimeError(f'entry_revision_conflict:{current_entry}')
        now = _now(); committed_global = current_global + 1; committed_entry = current_entry + 1
        terminal = args.evidence if args.state in {'retired','deleted','accepted'} else ''
        con.execute('UPDATE artifacts SET state=?,entry_revision=?,updated_at=?,terminal_evidence=CASE WHEN ? != "" THEN ? ELSE terminal_evidence END WHERE artifact_id=?',
                    (args.state,committed_entry,now,terminal,terminal,args.artifact_id))
        con.execute('UPDATE ledger_meta SET global_revision=?,updated_at=? WHERE singleton=1',(committed_global,now))
        con.execute('''INSERT INTO artifact_events(
            artifact_id,actor,operation,expected_global_revision,expected_entry_revision,
            committed_global_revision,committed_entry_revision,created_at,evidence
        ) VALUES (?,?,?,?,?,?,?,?,?)''',
                    (args.artifact_id,args.actor,'transition',current_global,current_entry,committed_global,committed_entry,now,args.evidence))
        con.commit()
        return {'artifact_id':args.artifact_id,'state':args.state,'global_revision':committed_global,'entry_revision':committed_entry}
    except Exception:
        con.rollback(); raise
    finally:
        con.close()


def relocate(args: argparse.Namespace) -> dict[str, Any]:
    """Move one existing artifact record without replacing its stable identity."""
    location = str(Path(args.location).resolve())
    con = _connect()
    try:
        con.execute('BEGIN IMMEDIATE')
        meta = con.execute('SELECT global_revision FROM ledger_meta WHERE singleton=1').fetchone()
        row = con.execute('SELECT location,entry_revision FROM artifacts WHERE artifact_id=?', (args.artifact_id,)).fetchone()
        if row is None:
            raise RuntimeError('artifact_not_found')
        current_global = int(meta['global_revision']); current_entry = int(row['entry_revision'])
        if current_global != args.expected_global_revision:
            raise RuntimeError(f'global_revision_conflict:{current_global}')
        if current_entry != args.expected_entry_revision:
            raise RuntimeError(f'entry_revision_conflict:{current_entry}')
        previous_location = str(row['location'])
        if previous_location == location:
            raise RuntimeError('artifact_location_unchanged')
        occupied = con.execute('SELECT artifact_id FROM artifacts WHERE location=?', (location,)).fetchone()
        if occupied is not None:
            raise RuntimeError('artifact_location_already_registered')
        now = _now(); committed_global = current_global + 1; committed_entry = current_entry + 1
        event_evidence = json.dumps({
            'from_location': previous_location,
            'to_location': location,
            'reason': str(args.evidence),
        }, ensure_ascii=False, separators=(',', ':'))
        con.execute('UPDATE artifacts SET location=?,entry_revision=?,updated_at=? WHERE artifact_id=?',
                    (location, committed_entry, now, args.artifact_id))
        con.execute('UPDATE ledger_meta SET global_revision=?,updated_at=? WHERE singleton=1', (committed_global, now))
        con.execute('''INSERT INTO artifact_events(
            artifact_id,actor,operation,expected_global_revision,expected_entry_revision,
            committed_global_revision,committed_entry_revision,created_at,evidence
        ) VALUES (?,?,?,?,?,?,?,?,?)''',
                    (args.artifact_id, args.actor, 'relocate', current_global, current_entry,
                     committed_global, committed_entry, now, event_evidence))
        con.commit()
        return {
            'artifact_id': args.artifact_id,
            'from_location': previous_location,
            'location': location,
            'global_revision': committed_global,
            'entry_revision': committed_entry,
        }
    except Exception:
        con.rollback(); raise
    finally:
        con.close()


def relocate_root(args: argparse.Namespace) -> dict[str, Any]:
    """Atomically relocate one Windows governed root and its artifact locations."""
    old, new = args.old_root, args.new_root
    def key(path: str) -> str:
        return ntpath.normcase(ntpath.normpath(path))
    def under(path: str, root: str) -> bool:
        path_key, root_key = key(path), key(root)
        return path_key == root_key or path_key.startswith(root_key + '\\')
    for root in (old, new):
        if not ntpath.isabs(root) or not ntpath.splitdrive(root)[0] or ntpath.normpath(root) != root or root.endswith('\\'):
            raise ValueError('governed_root_invalid')
    if under(old, new) or under(new, old):
        raise ValueError('governed_roots_overlap')
    con = _connect()
    try:
        con.execute('BEGIN IMMEDIATE')
        current = int(con.execute('SELECT global_revision FROM ledger_meta WHERE singleton=1').fetchone()['global_revision'])
        if current != args.expected_global_revision:
            raise RuntimeError(f'global_revision_conflict:{current}')
        roots = [str(row['location']) for row in con.execute('SELECT location FROM governed_roots')]
        if roots.count(old) != 1:
            raise RuntimeError('governed_root_exact_match_required')
        if any(under(root, old) or under(root, new) or under(new, root) for root in roots if root != old):
            raise RuntimeError('governed_root_collision')
        rows = list(con.execute('SELECT artifact_id,location,entry_revision FROM artifacts'))
        moves = []
        occupied = set()
        for row in rows:
            location = str(row['location'])
            if under(location, old):
                # Normalization would hide ambiguous dot segments or change the suffix.
                if ntpath.normpath(location) != location:
                    raise RuntimeError('artifact_location_not_normalized')
                suffix = location[len(old):]
                moves.append((row, new + suffix))
            else:
                occupied.add(key(location))
        if not moves:
            raise RuntimeError('governed_root_has_no_artifacts')
        for row, destination in moves:
            destination_key = key(destination)
            if destination_key in occupied:
                raise RuntimeError('artifact_location_collision')
            occupied.add(destination_key)
        now = _now(); committed = current + 1
        con.execute('UPDATE governed_roots SET location=? WHERE location=?', (new, old))
        for row, destination in moves:
            entry = int(row['entry_revision'])
            evidence = json.dumps({'from_location': str(row['location']), 'to_location': destination,
                                   'from_root': old, 'to_root': new, 'reason': str(args.evidence)},
                                  ensure_ascii=False, separators=(',', ':'))
            con.execute('UPDATE artifacts SET location=?,entry_revision=?,updated_at=? WHERE artifact_id=?',
                        (destination, entry + 1, now, row['artifact_id']))
            con.execute('''INSERT INTO artifact_events(
                artifact_id,actor,operation,expected_global_revision,expected_entry_revision,
                committed_global_revision,committed_entry_revision,created_at,evidence
            ) VALUES (?,?,?,?,?,?,?,?,?)''',
                        (row['artifact_id'], args.actor, 'relocate_root', current, entry, committed, entry + 1, now, evidence))
        con.execute('UPDATE ledger_meta SET global_revision=?,updated_at=? WHERE singleton=1', (committed, now))
        con.commit()
        return {'from_root': old, 'to_root': new, 'members': len(moves), 'global_revision': committed}
    except Exception:
        con.rollback(); raise
    finally:
        con.close()


def reassign_owner(args: argparse.Namespace) -> dict[str, Any]:
    """Transfer one active artifact's write owner without changing its lifecycle."""
    owner = str(args.owner or '').strip()
    if not owner:
        raise ValueError('artifact_owner_invalid')
    con = _connect()
    try:
        con.execute('BEGIN IMMEDIATE')
        meta = con.execute('SELECT global_revision FROM ledger_meta WHERE singleton=1').fetchone()
        row = con.execute(
            'SELECT owner,entry_revision FROM artifacts WHERE artifact_id=?', (args.artifact_id,)
        ).fetchone()
        if row is None:
            raise RuntimeError('artifact_not_found')
        current_global = int(meta['global_revision'])
        current_entry = int(row['entry_revision'])
        if current_global != args.expected_global_revision:
            raise RuntimeError(f'global_revision_conflict:{current_global}')
        if current_entry != args.expected_entry_revision:
            raise RuntimeError(f'entry_revision_conflict:{current_entry}')
        previous_owner = str(row['owner'])
        if previous_owner == owner:
            raise RuntimeError('artifact_owner_unchanged')
        now = _now()
        committed_global = current_global + 1
        committed_entry = current_entry + 1
        event_evidence = json.dumps({
            'from_owner': previous_owner,
            'to_owner': owner,
            'reason': str(args.evidence),
        }, ensure_ascii=False, separators=(',', ':'))
        con.execute(
            'UPDATE artifacts SET owner=?,entry_revision=?,updated_at=? WHERE artifact_id=?',
            (owner, committed_entry, now, args.artifact_id),
        )
        con.execute(
            'UPDATE ledger_meta SET global_revision=?,updated_at=? WHERE singleton=1',
            (committed_global, now),
        )
        con.execute('''INSERT INTO artifact_events(
            artifact_id,actor,operation,expected_global_revision,expected_entry_revision,
            committed_global_revision,committed_entry_revision,created_at,evidence
        ) VALUES (?,?,?,?,?,?,?,?,?)''', (
            args.artifact_id, args.actor, 'reassign_owner', current_global, current_entry,
            committed_global, committed_entry, now, event_evidence,
        ))
        con.commit()
        return {
            'artifact_id': args.artifact_id,
            'from_owner': previous_owner,
            'owner': owner,
            'global_revision': committed_global,
            'entry_revision': committed_entry,
        }
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def apply_closed_manifest(args: argparse.Namespace) -> dict[str, Any]:
    """Atomically adopt, relocate, or accept every member of a closed file manifest."""
    manifest_path = Path(args.manifest).resolve(strict=True)
    payload = json.loads(manifest_path.read_text(encoding='utf-8'))
    if payload.get('schema') != 'air.artifact-migration.v1':
        raise ValueError('artifact_manifest_schema_invalid')
    entries = payload.get('entries')
    if not isinstance(entries, list) or not entries:
        raise ValueError('artifact_manifest_entries_required')
    normalized: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    seen_sources: set[str] = set()
    seen_destinations: set[str] = set()
    for raw in entries:
        if not isinstance(raw, dict):
            raise ValueError('artifact_manifest_entry_invalid')
        entry = {
            'artifact_id': str(raw.get('artifact_id') or '').strip(),
            'source': str(Path(str(raw.get('source') or '')).resolve()),
            'destination': str(Path(str(raw.get('destination') or '')).resolve()),
            'sha256': str(raw.get('sha256') or '').strip().lower(),
            'purpose': str(raw.get('purpose') or 'AIR identity migration member').strip(),
        }
        if not entry['artifact_id'] or len(entry['sha256']) != 64:
            raise ValueError('artifact_manifest_identity_invalid')
        if entry['artifact_id'] in seen_ids or entry['source'] in seen_sources or entry['destination'] in seen_destinations:
            raise ValueError('artifact_manifest_duplicate_member')
        seen_ids.add(entry['artifact_id']); seen_sources.add(entry['source']); seen_destinations.add(entry['destination'])
        normalized.append(entry)

    phase = str(args.phase)
    con = _connect()
    try:
        con.execute('BEGIN IMMEDIATE')
        meta = con.execute('SELECT global_revision FROM ledger_meta WHERE singleton=1').fetchone()
        current_global = int(meta['global_revision'])
        if current_global != args.expected_global_revision:
            raise RuntimeError(f'global_revision_conflict:{current_global}')
        now = _now(); committed_global = current_global + 1
        results: list[dict[str, Any]] = []
        for entry in normalized:
            source = Path(entry['source']); destination = Path(entry['destination'])
            observed_path = source if phase == 'adopt' else destination
            if not observed_path.is_file() or _sha256(observed_path) != entry['sha256']:
                raise RuntimeError(f'artifact_manifest_hash_mismatch:{entry["artifact_id"]}')
            row = con.execute('SELECT * FROM artifacts WHERE artifact_id=?', (entry['artifact_id'],)).fetchone()
            location_row = con.execute('SELECT artifact_id FROM artifacts WHERE location=?', (entry['source'],)).fetchone()
            if phase == 'adopt':
                if row is None and location_row is None:
                    entry_revision = 1
                    con.execute('''INSERT INTO artifacts(
                        artifact_id,location,owner,producer,purpose,classification,state,entry_revision,created_at,updated_at,
                        references_json,cleanup_trigger_json,retention_basis,live_consumer,review_condition,retirement_condition
                    ) VALUES (?,?,?,?,?,'long_term','active',1,?,?, '[]',NULL,?,?,?,?)''', (
                        entry['artifact_id'], entry['source'], args.owner, args.producer, entry['purpose'], now, now,
                        'Retained as tracked AIR source', 'Alyx Interaction Runtime',
                        'Review when the tracked source is replaced', 'Retire only through a governed Git lifecycle change',
                    ))
                    operation = 'manifest_register'
                else:
                    if row is None or str(row['location']) != entry['source'] or (location_row and str(location_row['artifact_id']) != entry['artifact_id']):
                        raise RuntimeError(f'artifact_manifest_identity_conflict:{entry["artifact_id"]}')
                    entry_revision = int(row['entry_revision']) + 1
                    con.execute('UPDATE artifacts SET state=?,entry_revision=?,updated_at=? WHERE artifact_id=?',
                                ('active', entry_revision, now, entry['artifact_id']))
                    operation = 'manifest_adopt'
            elif phase == 'relocate':
                if row is None or str(row['location']) != entry['source']:
                    raise RuntimeError(f'artifact_manifest_source_mismatch:{entry["artifact_id"]}')
                occupied = con.execute('SELECT artifact_id FROM artifacts WHERE location=?', (entry['destination'],)).fetchone()
                if occupied is not None and str(occupied['artifact_id']) != entry['artifact_id']:
                    raise RuntimeError(f'artifact_manifest_destination_conflict:{entry["artifact_id"]}')
                entry_revision = int(row['entry_revision']) + 1
                con.execute('UPDATE artifacts SET location=?,entry_revision=?,updated_at=? WHERE artifact_id=?',
                            (entry['destination'], entry_revision, now, entry['artifact_id']))
                operation = 'manifest_relocate'
            elif phase == 'accept':
                if row is None or str(row['location']) != entry['destination']:
                    raise RuntimeError(f'artifact_manifest_destination_mismatch:{entry["artifact_id"]}')
                entry_revision = int(row['entry_revision']) + 1
                con.execute('UPDATE artifacts SET state=?,entry_revision=?,updated_at=?,terminal_evidence=? WHERE artifact_id=?',
                            ('accepted', entry_revision, now, args.evidence, entry['artifact_id']))
                operation = 'manifest_accept'
            else:
                raise ValueError('artifact_manifest_phase_invalid')
            event_evidence = json.dumps({
                'manifest': str(manifest_path), 'source': entry['source'], 'destination': entry['destination'],
                'sha256': entry['sha256'], 'reason': str(args.evidence),
            }, ensure_ascii=False, separators=(',', ':'))
            con.execute('''INSERT INTO artifact_events(
                artifact_id,actor,operation,expected_global_revision,expected_entry_revision,
                committed_global_revision,committed_entry_revision,created_at,evidence
            ) VALUES (?,?,?,?,?,?,?,?,?)''', (
                entry['artifact_id'], args.actor, operation, current_global,
                None if operation == 'manifest_register' else entry_revision - 1,
                committed_global, entry_revision, now, event_evidence,
            ))
            results.append({'artifact_id': entry['artifact_id'], 'entry_revision': entry_revision})
        con.execute('UPDATE ledger_meta SET global_revision=?,updated_at=? WHERE singleton=1', (committed_global, now))
        con.commit()
        return {'phase': phase, 'manifest': str(manifest_path), 'members': len(results),
                'global_revision': committed_global, 'artifacts': results}
    except Exception:
        con.rollback(); raise
    finally:
        con.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('init'); sub.add_parser('status')
    reg = sub.add_parser('register')
    for name in ('artifact-id','location','owner','producer','purpose','classification','state','actor','evidence'):
        reg.add_argument(f'--{name}', required=name not in {'state'})
    reg.set_defaults(state='active')
    reg.add_argument('--expected-global-revision', type=int, required=True)
    reg.add_argument('--reference', action='append', default=[])
    reg.add_argument('--cleanup-trigger', default='')
    for name in ('retention-basis','live-consumer','review-condition','retirement-condition'):
        reg.add_argument(f'--{name}', default='')
    trans = sub.add_parser('transition')
    trans.add_argument('--artifact-id', required=True); trans.add_argument('--state', required=True)
    trans.add_argument('--actor', required=True); trans.add_argument('--evidence', required=True)
    trans.add_argument('--expected-global-revision', type=int, required=True)
    trans.add_argument('--expected-entry-revision', type=int, required=True)
    move = sub.add_parser('relocate')
    move.add_argument('--artifact-id', required=True); move.add_argument('--location', required=True)
    move.add_argument('--actor', required=True); move.add_argument('--evidence', required=True)
    move.add_argument('--expected-global-revision', type=int, required=True)
    move.add_argument('--expected-entry-revision', type=int, required=True)
    root_move = sub.add_parser('relocate-root')
    root_move.add_argument('--old-root', required=True); root_move.add_argument('--new-root', required=True)
    root_move.add_argument('--actor', required=True); root_move.add_argument('--evidence', required=True)
    root_move.add_argument('--expected-global-revision', type=int, required=True)
    reassign = sub.add_parser('reassign-owner')
    reassign.add_argument('--artifact-id', required=True); reassign.add_argument('--owner', required=True)
    reassign.add_argument('--actor', required=True); reassign.add_argument('--evidence', required=True)
    reassign.add_argument('--expected-global-revision', type=int, required=True)
    reassign.add_argument('--expected-entry-revision', type=int, required=True)
    manifest = sub.add_parser('apply-manifest')
    manifest.add_argument('--manifest', required=True)
    manifest.add_argument('--phase', choices=('adopt', 'relocate', 'accept'), required=True)
    manifest.add_argument('--owner', required=True); manifest.add_argument('--producer', required=True)
    manifest.add_argument('--actor', required=True); manifest.add_argument('--evidence', required=True)
    manifest.add_argument('--expected-global-revision', type=int, required=True)
    args = parser.parse_args()
    result = (
        init() if args.command == 'init' else status() if args.command == 'status' else
        register(args) if args.command == 'register' else transition(args) if args.command == 'transition' else
        relocate(args) if args.command == 'relocate' else relocate_root(args) if args.command == 'relocate-root' else reassign_owner(args) if args.command == 'reassign-owner' else
        apply_closed_manifest(args)
    )
    print(json.dumps(result, ensure_ascii=False, indent=2)); return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({'ok': False, 'error': f'{exc.__class__.__name__}:{exc}'}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)
