#!/usr/bin/env python3
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch


_LEDGER_PATH = Path(__file__).with_name('artifact_ledger.py')
_SPEC = importlib.util.spec_from_file_location('artifact_ledger_reassign_test_subject', _LEDGER_PATH)
assert _SPEC is not None and _SPEC.loader is not None
ledger = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ledger)


def _register(location: Path) -> None:
    ledger.register(argparse.Namespace(
        artifact_id='active-plugin', location=str(location), owner='retired-owner',
        producer='test-suite', purpose='isolated owner reassignment regression',
        classification='long_term', state='active', actor='test-suite',
        evidence='register test artifact', expected_global_revision=0, reference=[],
        cleanup_trigger='', retention_basis='test retention', live_consumer='test suite',
        review_condition='test review', retirement_condition='test retirement',
    ))


def _reassign(*, owner: str, global_revision: int, entry_revision: int) -> dict:
    return ledger.reassign_owner(argparse.Namespace(
        artifact_id='active-plugin', owner=owner, actor='test-suite',
        evidence='transfer active write ownership', expected_global_revision=global_revision,
        expected_entry_revision=entry_revision,
    ))


def _expect(expected: str, action) -> None:
    try:
        action()
    except (RuntimeError, ValueError) as exc:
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
            ledger.init()
            _register(root / 'plugin.py')
            before = ledger.status()['artifacts'][0]
            result = _reassign(owner='air-core-separation', global_revision=1, entry_revision=1)
            assert result == {
                'artifact_id': 'active-plugin', 'from_owner': 'retired-owner',
                'owner': 'air-core-separation', 'global_revision': 2, 'entry_revision': 2,
            }
            current = ledger.status()
            artifact = current['artifacts'][0]
            assert artifact['owner'] == 'air-core-separation'
            for key in ('artifact_id', 'location', 'producer', 'purpose', 'classification', 'state',
                        'references_json', 'cleanup_trigger_json', 'retention_basis', 'live_consumer',
                        'review_condition', 'retirement_condition', 'terminal_evidence'):
                assert artifact[key] == before[key], key
            con = ledger._connect()
            try:
                event = con.execute('SELECT * FROM artifact_events WHERE artifact_id=? ORDER BY event_id DESC LIMIT 1', ('active-plugin',)).fetchone()
                assert event['operation'] == 'reassign_owner'
                assert int(event['expected_global_revision']) == 1 and int(event['expected_entry_revision']) == 1
                assert int(event['committed_global_revision']) == 2 and int(event['committed_entry_revision']) == 2
                assert json.loads(str(event['evidence'])) == {
                    'from_owner': 'retired-owner', 'to_owner': 'air-core-separation',
                    'reason': 'transfer active write ownership',
                }
            finally:
                con.close()
            snapshot = ledger.status()
            _expect('artifact_not_found', lambda: ledger.reassign_owner(argparse.Namespace(
                artifact_id='missing', owner='next-owner', actor='test-suite',
                evidence='missing artifact', expected_global_revision=2, expected_entry_revision=2,
            )))
            assert ledger.status() == snapshot
            _expect('global_revision_conflict:2', lambda: _reassign(owner='next-owner', global_revision=1, entry_revision=2))
            _expect('entry_revision_conflict:2', lambda: _reassign(owner='next-owner', global_revision=2, entry_revision=1))
            _expect('artifact_owner_invalid', lambda: _reassign(owner='  ', global_revision=2, entry_revision=2))
            _expect('artifact_owner_unchanged', lambda: _reassign(owner='air-core-separation', global_revision=2, entry_revision=2))
            assert ledger.status() == snapshot
            ledger.register(argparse.Namespace(
                artifact_id='cli-plugin', location=str(root / 'cli_plugin.py'), owner='cli-old',
                producer='test-suite', purpose='CLI parser regression', classification='long_term',
                state='active', actor='test-suite', evidence='register CLI artifact', expected_global_revision=2,
                reference=[], cleanup_trigger='', retention_basis='test retention', live_consumer='test suite',
                review_condition='test review', retirement_condition='test retirement',
            ))
            with patch.object(sys, 'argv', [str(_LEDGER_PATH), 'reassign-owner',
                                            '--artifact-id', 'cli-plugin', '--owner', 'cli-new',
                                            '--actor', 'test-suite', '--evidence', 'CLI ownership transfer',
                                            '--expected-global-revision', '3', '--expected-entry-revision', '1']):
                assert ledger.main() == 0
            cli_artifact = next(item for item in ledger.status()['artifacts'] if item['artifact_id'] == 'cli-plugin')
            assert cli_artifact['owner'] == 'cli-new' and cli_artifact['entry_revision'] == 2
    finally:
        ledger.DB_PATH, ledger.GOVERNED_ROOTS = original_path, original_roots
    print('OK: artifact ledger reassign-owner preserves active artifact lifecycle')


if __name__ == '__main__':
    main()
