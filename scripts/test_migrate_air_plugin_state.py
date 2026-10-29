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
        (source / 'merit').mkdir(parents=True, exist_ok=True)
        (source / 'merit/assets.json').write_text(
            json.dumps({'version': 1, 'users': {'old-user': {'merit': 7}}, 'transactions': []}),
            encoding='utf-8',
        )
        (source / 'merit/economy_accounts.json').write_text(
            json.dumps({
                'version': 1,
                'fund': {'balance': 470, 'initial_balance': 500, 'total_in': 500, 'total_out': 30},
                'subgroups': {},
                'weeks': {},
                'transactions': [{'tx_id': 'econ_00000001', 'amount': 30}],
            }),
            encoding='utf-8',
        )
        (source / 'join_request').mkdir(parents=True, exist_ok=True)
        (source / 'join_request/history.jsonl').write_text('{"event":"old"}\n', encoding='utf-8')
        (source / 'join_request/processed_requests.json').write_text(
            json.dumps({'request-1': {'status': 'accepted'}}),
            encoding='utf-8',
        )
        (source / 'plugins/alyx_daily_welfare').mkdir(parents=True, exist_ok=True)
        (source / 'plugins/alyx_daily_welfare/scheduler.json').write_text(
            json.dumps({'jobs': {'old-job': {'status': 'done'}}, 'updated_at': 10}),
            encoding='utf-8',
        )
        (source / 'plugins/cosyvoice_tts/human_samples').mkdir(parents=True, exist_ok=True)
        (source / 'plugins/cosyvoice_tts/human_samples/reference.wav').write_bytes(b'voice')
        (source / 'plugins/cosyvoice_tts/generated').mkdir(parents=True, exist_ok=True)
        (source / 'plugins/cosyvoice_tts/generated/cache.wav').write_bytes(b'cache')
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
        (target / 'merit').mkdir(parents=True, exist_ok=True)
        (target / 'merit/economy_accounts.json').write_text(
            json.dumps({
                'version': 1,
                'fund': {'balance': 500, 'initial_balance': 500, 'total_in': 500, 'total_out': 0},
                'subgroups': {},
                'weeks': {},
                'transactions': [],
            }),
            encoding='utf-8',
        )
        (target / 'join_request').mkdir(parents=True, exist_ok=True)
        (target / 'join_request/current.json').write_text('{}', encoding='utf-8')
        (target / 'join_request/processed_requests.json').write_text('{}', encoding='utf-8')
        (target / 'plugins/alyx_daily_welfare').mkdir(parents=True, exist_ok=True)
        (target / 'plugins/alyx_daily_welfare/scheduler.json').write_text(
            json.dumps({'jobs': {'new-job': {'status': 'pending'}}, 'updated_at': 20}),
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
        assert before[('economy', 'merit/assets.json')] == 'copy'
        assert before[('economy', 'merit/economy_accounts.json')] == 'replace_empty'
        assert before[('join_workflows', 'join_request')] == 'merge_tree'
        assert before[('alyx_daily_welfare', 'plugins/alyx_daily_welfare/scheduler.json')] == 'merge'
        assert before[('cosyvoice_tts', 'plugins/cosyvoice_tts')] == 'copy_tree'

        migrated = {(item['plugin'], item['target']): item['status'] for item in apply(
            source,
            target,
            expected_account_id='alyx-account',
            external_source_roots=external_roots,
        )}
        assert migrated[('deer', 'plugins/deer/deer_checkin.json')] == 'identical'
        assert migrated[('wotb', 'plugins/wotb/bindings.json')] == 'identical'
        assert migrated[('wotb', 'plugins/wotb/auto_bind_suggestions.json')] == 'identical'
        assert migrated[('economy', 'merit/assets.json')] == 'identical'
        assert migrated[('economy', 'merit/economy_accounts.json')] == 'identical'
        assert migrated[('join_workflows', 'join_request')] == 'identical'
        assert migrated[('alyx_daily_welfare', 'plugins/alyx_daily_welfare/scheduler.json')] == 'identical'
        assert migrated[('cosyvoice_tts', 'plugins/cosyvoice_tts')] == 'identical'
        assert json.loads((target / 'plugins/deer/deer_checkin.json').read_text(encoding='utf-8'))['users']['user']['streak'] == 3
        suggestions = json.loads((target / 'plugins/wotb/auto_bind_suggestions.json').read_text(encoding='utf-8'))
        assert set(suggestions) == {'old-group:old-user', 'new-group:new-user'}
        economy = json.loads((target / 'merit/economy_accounts.json').read_text(encoding='utf-8'))
        assert economy['fund']['balance'] == 470
        assert len(economy['transactions']) == 1
        welfare = json.loads((target / 'plugins/alyx_daily_welfare/scheduler.json').read_text(encoding='utf-8'))
        assert set(welfare['jobs']) == {'old-job', 'new-job'}
        assert welfare['updated_at'] == 20
        assert (target / 'join_request/history.jsonl').is_file()
        assert (target / 'join_request/current.json').is_file()
        assert json.loads((target / 'join_request/processed_requests.json').read_text(encoding='utf-8')) == {
            'request-1': {'status': 'accepted'},
        }
        assert (target / 'plugins/cosyvoice_tts/human_samples/reference.wav').read_bytes() == b'voice'
        assert not (target / 'plugins/cosyvoice_tts/generated/cache.wav').exists()

        apply(source, target, expected_account_id='alyx-account', external_source_roots=external_roots)
        (target / 'join_request/history.jsonl').write_text('{"event":"new"}\n', encoding='utf-8')
        try:
            apply(source, target, expected_account_id='alyx-account', external_source_roots=external_roots)
        except MigrationConflict as exc:
            assert 'join_workflows' in str(exc)
        else:
            raise AssertionError('migration must reject a divergent tree file')
        (target / 'join_request/history.jsonl').write_text(
            (source / 'join_request/history.jsonl').read_text(encoding='utf-8'),
            encoding='utf-8',
        )
        (target / 'plugins/deer/deer_checkin.json').write_text('{}', encoding='utf-8')
        try:
            apply(source, target, expected_account_id='alyx-account', external_source_roots=external_roots)
        except MigrationConflict as exc:
            assert 'deer' in str(exc)
        else:
            raise AssertionError('migration must reject a divergent target')

        (target / 'plugins/deer/deer_checkin.json').write_text(
            (source / 'deer_checkin.json').read_text(encoding='utf-8'),
            encoding='utf-8',
        )
        (target / 'merit/economy_accounts.json').write_text(
            json.dumps({
                'version': 1,
                'fund': {'balance': 499, 'initial_balance': 500, 'total_in': 500, 'total_out': 1},
                'subgroups': {},
                'weeks': {},
                'transactions': [{'tx_id': 'new-target-tx'}],
            }),
            encoding='utf-8',
        )
        try:
            apply(source, target, expected_account_id='alyx-account', external_source_roots=external_roots)
        except MigrationConflict as exc:
            assert 'economy' in str(exc)
        else:
            raise AssertionError('migration must reject a non-empty financial target')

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
