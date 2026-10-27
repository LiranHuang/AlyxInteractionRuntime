#!/usr/bin/env python3
from __future__ import annotations

import argparse
import importlib.util
import json
import tempfile
from pathlib import Path


_LEDGER_PATH = Path(__file__).with_name('artifact_ledger.py')
_SPEC = importlib.util.spec_from_file_location('artifact_ledger_relocation_test_subject', _LEDGER_PATH)
assert _SPEC is not None and _SPEC.loader is not None
ledger = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ledger)


def _register(*, artifact_id: str, location: Path, revision: int) -> dict:
    return ledger.register(argparse.Namespace(
        artifact_id=artifact_id,
        location=str(location),
        owner='test-owner',
        producer='test-suite',
        purpose='isolated relocation regression',
        classification='long_term',
        state='active',
        actor='test-suite',
        evidence='register test artifact',
        expected_global_revision=revision,
        reference=[],
        cleanup_trigger='',
        retention_basis='test retention',
        live_consumer='test suite',
        review_condition='test review',
        retirement_condition='test retirement',
    ))


def _relocate(*, artifact_id: str, location: Path, global_revision: int, entry_revision: int) -> dict:
    return ledger.relocate(argparse.Namespace(
        artifact_id=artifact_id,
        location=str(location),
        actor='test-suite',
        evidence='move canonical artifact',
        expected_global_revision=global_revision,
        expected_entry_revision=entry_revision,
    ))


def _snapshot() -> dict:
    return ledger.status()


def _expect_error(expected: str, action) -> None:
    try:
        action()
    except RuntimeError as exc:
        assert str(exc) == expected
    else:
        raise AssertionError(f'expected {expected}')


def main() -> None:
    original_path, original_roots = ledger.DB_PATH, ledger.GOVERNED_ROOTS
    try:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            ledger.DB_PATH = root / 'ledger.sqlite3'
            ledger.GOVERNED_ROOTS = (str(root.resolve()),)
            assert ledger.init()['global_revision'] == 0
            source = root / 'core.py'
            destination = root / 'plugins' / 'economy' / 'market.py'
            other = root / 'other.py'
            _register(artifact_id='market', location=source, revision=0)
            moved = _relocate(artifact_id='market', location=destination, global_revision=1, entry_revision=1)
            assert moved == {
                'artifact_id': 'market', 'from_location': str(source.resolve()), 'location': str(destination.resolve()),
                'global_revision': 2, 'entry_revision': 2,
            }
            current = _snapshot()
            market = next(item for item in current['artifacts'] if item['artifact_id'] == 'market')
            assert market['location'] == str(destination.resolve())
            assert market['state'] == 'active' and market['owner'] == 'test-owner'

            con = ledger._connect()
            try:
                event = con.execute('SELECT * FROM artifact_events WHERE artifact_id=? ORDER BY event_id DESC LIMIT 1', ('market',)).fetchone()
                evidence = json.loads(str(event['evidence']))
                assert event['operation'] == 'relocate'
                assert int(event['expected_global_revision']) == 1 and int(event['expected_entry_revision']) == 1
                assert int(event['committed_global_revision']) == 2 and int(event['committed_entry_revision']) == 2
                assert evidence == {'from_location': str(source.resolve()), 'to_location': str(destination.resolve()), 'reason': 'move canonical artifact'}
            finally:
                con.close()

            before = _snapshot()
            _expect_error('global_revision_conflict:2', lambda: _relocate(artifact_id='market', location=source, global_revision=1, entry_revision=2))
            _expect_error('entry_revision_conflict:2', lambda: _relocate(artifact_id='market', location=source, global_revision=2, entry_revision=1))
            _expect_error('artifact_location_unchanged', lambda: _relocate(artifact_id='market', location=destination, global_revision=2, entry_revision=2))
            _expect_error('artifact_not_found', lambda: _relocate(artifact_id='missing', location=source, global_revision=2, entry_revision=2))
            _register(artifact_id='other', location=other, revision=2)
            _expect_error('artifact_location_already_registered', lambda: _relocate(artifact_id='market', location=other, global_revision=3, entry_revision=2))
            after = _snapshot()
            assert before['artifacts'][0]['location'] == str(destination.resolve())
            assert after['global_revision'] == 3
            market_after = next(item for item in after['artifacts'] if item['artifact_id'] == 'market')
            assert market_after['location'] == str(destination.resolve()) and market_after['entry_revision'] == 2
    finally:
        ledger.DB_PATH, ledger.GOVERNED_ROOTS = original_path, original_roots
    print('OK: artifact ledger relocate preserves identity and rejects conflicting moves')


if __name__ == '__main__':
    main()
