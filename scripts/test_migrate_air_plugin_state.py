from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

from scripts.migrate_air_plugin_state import MigrationConflict, apply, plan, validate_target_account


def test_plugin_state_migration_is_idempotent_and_fail_closed() -> None:
    configured = str(os.environ.get('AIR_PLUGIN_MIGRATION_TEST_ROOT') or '').strip()
    owns_root = not configured
    root = Path(configured or tempfile.mkdtemp(prefix='air-plugin-migration-')).resolve()
    try:
        source = root / 'source'
        target = root / 'target'
        source.mkdir(parents=True, exist_ok=True)
        target.mkdir(parents=True, exist_ok=True)
        (target / 'snowluma_active_account.json').write_text(
            json.dumps({'active_self_id': 'alyx-account'}),
            encoding='utf-8',
        )
        (source / 'deer_checkin.json').write_text(
            json.dumps({'version': 2, 'users': {'user': {'streak': 3}}}),
            encoding='utf-8',
        )

        before = {item['plugin']: item['status'] for item in plan(source, target)}
        assert before['deer'] == 'copy'
        assert before['farm'] == 'source_missing'

        migrated = {item['plugin']: item['status'] for item in apply(
            source,
            target,
            expected_account_id='alyx-account',
        )}
        assert migrated['deer'] == 'identical'
        assert json.loads((target / 'plugins/deer/deer_checkin.json').read_text(encoding='utf-8'))['users']['user']['streak'] == 3

        apply(source, target, expected_account_id='alyx-account')
        (target / 'plugins/deer/deer_checkin.json').write_text('{}', encoding='utf-8')
        try:
            apply(source, target, expected_account_id='alyx-account')
        except MigrationConflict as exc:
            assert 'deer' in str(exc)
        else:
            raise AssertionError('migration must reject a divergent target')

        try:
            validate_target_account(target, 'other-account')
        except ValueError as exc:
            assert 'mismatch' in str(exc)
        else:
            raise AssertionError('migration must reject a cross-account target')
    finally:
        if owns_root:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    test_plugin_state_migration_is_idempotent_and_fail_closed()
    print('OK: AIR plugin state migration is idempotent and fail closed')
