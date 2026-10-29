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
        memory_derived = root / 'memory-derived'
        memory_workspace = root / 'memory-workspace'
        target = root / 'target'
        source.mkdir(parents=True, exist_ok=True)
        wotb.mkdir(parents=True, exist_ok=True)
        memory_derived.mkdir(parents=True, exist_ok=True)
        memory_workspace.mkdir(parents=True, exist_ok=True)
        target.mkdir(parents=True, exist_ok=True)
        (target / 'snowluma_active_account.json').write_text(
            json.dumps({'active_self_id': 'alyx-account'}),
            encoding='utf-8',
        )
        (source / 'deer_checkin.json').write_text(
            json.dumps({'version': 2, 'users': {'user': {'streak': 3}}}),
            encoding='utf-8',
        )
        (source / 'pocket_palou.json').write_text(
            json.dumps({
                'version': 1,
                'groups': {'group': {'enabled': True}},
                'users': {'user': {'coins': 8}},
                'recovery_log': [],
            }),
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
        (source / 'merit/arsenal/images').mkdir(parents=True, exist_ok=True)
        (source / 'merit/arsenal/images/product.png').write_bytes(b'product-image')
        (source / 'merit/arsenal/secret.key').parent.mkdir(parents=True, exist_ok=True)
        (source / 'merit/arsenal/secret.key').write_bytes(b'test-secret')
        (source / 'merit/arsenal/shop_front.json').write_text('{"products":["legacy"]}', encoding='utf-8')
        (memory_derived / 'group_memory').mkdir(parents=True, exist_ok=True)
        (memory_derived / 'group_memory/group_memory_g1_2026-10-29.md').write_text(
            '# group_memory\n\n### 2026-10-29 10:00\n[user_id: u1]\n[message_id: old-message]\n\nold memory\n\n---\n',
            encoding='utf-8',
        )
        (memory_derived / 'user_memory').mkdir(parents=True, exist_ok=True)
        (memory_derived / 'user_memory/u1.md').write_text(
            '# user_memory_v2\n[user_id: u1]\n\n### 2026-10-29 10:00\n[user_id: u1]\n[group_id: g1]\n[message_id: old-user-message]\n\nold user memory\n\n---\n',
            encoding='utf-8',
        )
        (memory_derived / 'group_recent_context').mkdir(parents=True, exist_ok=True)
        (memory_derived / 'group_recent_context/g1.md').write_text('legacy context\n', encoding='utf-8')
        (memory_derived / 'user_profile_v2').mkdir(parents=True, exist_ok=True)
        (memory_derived / 'user_profile_v2/u1.json').write_text('{"source":"legacy"}', encoding='utf-8')
        (memory_workspace / 'group_profile_v2').mkdir(parents=True, exist_ok=True)
        (memory_workspace / 'group_profile_v2/g1.json').write_text('{"profile":"legacy"}', encoding='utf-8')
        (memory_workspace / 'knowledge_base').mkdir(parents=True, exist_ok=True)
        (memory_workspace / 'knowledge_base/readme.md').write_text('knowledge\n', encoding='utf-8')
        (memory_workspace / 'persona_memory.json').write_text('{"persona":"alyx"}', encoding='utf-8')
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
        (target / 'plugins/pocket_palou').mkdir(parents=True, exist_ok=True)
        (target / 'plugins/pocket_palou/pocket_palou.json').write_text(
            json.dumps({'version': 1, 'groups': {}, 'users': {}}),
            encoding='utf-8',
        )
        (target / 'plugins/alyx_daily_welfare').mkdir(parents=True, exist_ok=True)
        (target / 'plugins/alyx_daily_welfare/scheduler.json').write_text(
            json.dumps({'jobs': {'new-job': {'status': 'pending'}}, 'updated_at': 20}),
            encoding='utf-8',
        )
        (target / 'merit/arsenal').mkdir(parents=True, exist_ok=True)
        (target / 'merit/arsenal/shop_front.json').write_text('{"products":[]}', encoding='utf-8')
        (target / 'plugins/memory/data/group_memory').mkdir(parents=True, exist_ok=True)
        (target / 'plugins/memory/data/group_memory/group_memory_g1_2026-10-29.md').write_text(
            '# group_memory\n\n### 2026-10-29 11:00\n[user_id: u2]\n[message_id: new-message]\n\nnew memory\n\n---\n',
            encoding='utf-8',
        )
        (target / 'plugins/memory/data/user_memory').mkdir(parents=True, exist_ok=True)
        (target / 'plugins/memory/data/user_memory/u1.md').write_text(
            '# user_memory_v2\n[user_id: u1]\n\n### 2026-10-29 11:00\n[user_id: u1]\n[group_id: g1]\n[message_id: new-user-message]\n\nnew user memory\n\n---\n',
            encoding='utf-8',
        )
        (target / 'plugins/memory/data/group_recent_context').mkdir(parents=True, exist_ok=True)
        (target / 'plugins/memory/data/group_recent_context/g1.md').write_text('current context\n', encoding='utf-8')
        (target / 'plugins/memory/data/user_profile_v2').mkdir(parents=True, exist_ok=True)
        (target / 'plugins/memory/data/user_profile_v2/u1.json').write_text('{"source":"new"}', encoding='utf-8')
        external_roots = {
            'wotb': wotb,
            'memory_derived': memory_derived,
            'memory_workspace': memory_workspace,
        }

        before = {(item['plugin'], item['target']): item['status'] for item in plan(
            source,
            target,
            external_source_roots=external_roots,
        )}
        assert before[('deer', 'plugins/deer/deer_checkin.json')] == 'copy'
        assert before[('pocket_palou', 'plugins/pocket_palou/pocket_palou.json')] == 'replace_empty'
        assert before[('farm', 'plugins/farm/ironblood_farm.json')] == 'source_missing'
        assert before[('wotb', 'plugins/wotb/bindings.json')] == 'copy'
        assert before[('wotb', 'plugins/wotb/auto_bind_suggestions.json')] == 'merge'
        assert before[('economy', 'merit/assets.json')] == 'copy'
        assert before[('economy', 'merit/economy_accounts.json')] == 'replace_empty'
        assert before[('join_workflows', 'join_request')] == 'merge_tree'
        assert before[('alyx_daily_welfare', 'plugins/alyx_daily_welfare/scheduler.json')] == 'merge'
        assert before[('cosyvoice_tts', 'plugins/cosyvoice_tts')] == 'copy_tree'
        assert before[('arsenal', 'merit/arsenal/shop_front.json')] == 'replace_source'
        assert before[('memory', 'plugins/memory/data/group_memory')] == 'merge_tree'
        assert before[('memory', 'plugins/memory/data/group_recent_context')] == 'target_preserved'
        assert before[('memory', 'plugins/memory/data/user_profile_v2')] == 'merge_tree'

        migrated = {(item['plugin'], item['target']): item['status'] for item in apply(
            source,
            target,
            expected_account_id='alyx-account',
            external_source_roots=external_roots,
        )}
        assert migrated[('deer', 'plugins/deer/deer_checkin.json')] == 'identical'
        assert migrated[('pocket_palou', 'plugins/pocket_palou/pocket_palou.json')] == 'identical'
        assert migrated[('wotb', 'plugins/wotb/bindings.json')] == 'identical'
        assert migrated[('wotb', 'plugins/wotb/auto_bind_suggestions.json')] == 'identical'
        assert migrated[('economy', 'merit/assets.json')] == 'identical'
        assert migrated[('economy', 'merit/economy_accounts.json')] == 'identical'
        assert migrated[('join_workflows', 'join_request')] == 'identical'
        assert migrated[('alyx_daily_welfare', 'plugins/alyx_daily_welfare/scheduler.json')] == 'identical'
        assert migrated[('cosyvoice_tts', 'plugins/cosyvoice_tts')] == 'identical'
        assert migrated[('arsenal', 'merit/arsenal/shop_front.json')] == 'identical'
        assert migrated[('memory', 'plugins/memory/data/group_memory')] == 'identical'
        assert migrated[('memory', 'plugins/memory/data/group_recent_context')] == 'target_preserved'
        assert migrated[('memory', 'plugins/memory/data/user_profile_v2')] == 'identical'
        assert json.loads((target / 'plugins/deer/deer_checkin.json').read_text(encoding='utf-8'))['users']['user']['streak'] == 3
        assert json.loads(
            (target / 'plugins/pocket_palou/pocket_palou.json').read_text(encoding='utf-8')
        )['users']['user']['coins'] == 8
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
        assert (target / 'merit/arsenal/images/product.png').read_bytes() == b'product-image'
        assert (target / 'merit/arsenal/secret.key').read_bytes() == b'test-secret'
        merged_group_memory = (target / 'plugins/memory/data/group_memory/group_memory_g1_2026-10-29.md').read_text(encoding='utf-8')
        assert merged_group_memory.count('[message_id: old-message]') == 1
        assert merged_group_memory.count('[message_id: new-message]') == 1
        merged_user_memory = (target / 'plugins/memory/data/user_memory/u1.md').read_text(encoding='utf-8')
        assert merged_user_memory.count('[message_id: old-user-message]') == 1
        assert merged_user_memory.count('[message_id: new-user-message]') == 1
        assert (target / 'plugins/memory/data/group_recent_context/g1.md').read_text(encoding='utf-8') == 'current context\n'
        assert json.loads((target / 'plugins/memory/data/user_profile_v2/u1.json').read_text(encoding='utf-8'))['source'] == 'legacy'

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
