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
        wotb = root / 'wotb'
        target = root / 'target'
        source.mkdir(parents=True, exist_ok=True)
        wotb.mkdir(parents=True, exist_ok=True)
        target.mkdir(parents=True, exist_ok=True)
        (target / 'snowluma_active_account.json').write_text(
            json.dumps({'active_self_id': 'alyx-account'}),
            encoding='utf-8',
        )
        (source / 'deer_checkin.json').write_text(
            json.dumps({'version': 2, 'users': {'user': {'streak': 3}}}),
            encoding='utf-8',
        )
        (wotb / 'bindings.json').write_text(
            json.dumps({'global': {'old-user': {'nickname': 'old'}}}),
            encoding='utf-8',
        )
        (wotb / 'auto_bind_suggestions.json').write_text(
            json.dumps({'old-group:old-user': {'candidate': 'old'}}),
            encoding='utf-8',
        )
        (target / 'plugins/wotb').mkdir(parents=True, exist_ok=True)
        (target / 'plugins/wotb/auto_bind_suggestions.json').write_text(
            json.dumps({'new-group:new-user': {'candidate': 'new'}}),
            encoding='utf-8',
        )
        external_roots = {'wotb': wotb}

        before = {(item['plugin'], item['target']): item['status'] for item in plan(
            source,
            target,
            external_source_roots=external_roots,
        )}
        assert before[('deer', 'plugins/deer/deer_checkin.json')] == 'copy'
        assert before[('farm', 'plugins/farm/ironblood_farm.json')] == 'source_missing'
        assert before[('wotb', 'plugins/wotb/bindings.json')] == 'copy'
        assert before[('wotb', 'plugins/wotb/auto_bind_suggestions.json')] == 'merge'

        migrated = {(item['plugin'], item['target']): item['status'] for item in apply(
            source,
            target,
            expected_account_id='alyx-account',
            external_source_roots=external_roots,
        )}
        assert migrated[('deer', 'plugins/deer/deer_checkin.json')] == 'identical'
        assert migrated[('wotb', 'plugins/wotb/bindings.json')] == 'identical'
        assert migrated[('wotb', 'plugins/wotb/auto_bind_suggestions.json')] == 'identical'
        assert json.loads((target / 'plugins/deer/deer_checkin.json').read_text(encoding='utf-8'))['users']['user']['streak'] == 3
        suggestions = json.loads((target / 'plugins/wotb/auto_bind_suggestions.json').read_text(encoding='utf-8'))
        assert set(suggestions) == {'old-group:old-user', 'new-group:new-user'}

        apply(source, target, expected_account_id='alyx-account', external_source_roots=external_roots)
        (target / 'plugins/deer/deer_checkin.json').write_text('{}', encoding='utf-8')
        try:
            apply(source, target, expected_account_id='alyx-account', external_source_roots=external_roots)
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
