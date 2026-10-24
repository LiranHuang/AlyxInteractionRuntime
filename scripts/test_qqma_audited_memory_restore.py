from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app.qqma_memory_v2 import build_l2_memory as l2
from qq_agent_service.app.qqma_memory_v2 import build_l3_user_profile as l3


RAW_IDS = ['184821742', '1748311898', '30186835']
GROUP_ID = '111840729'
SENDER_ID = '1990236739'
FACT_ID = 'l2_1e86d85c877540395d4b5025'
REFERENCE = 'l2manual_dc01bc93a94e23bd'
SOURCE_CONTEXT = [
    {'observed_at': '2026-09-24T18:27:27+02:00', 'user_id': '343282863', 'group_id': GROUP_ID, 'message_id': '545389114', 'text': '@1990236739 自闭了'},
    {'observed_at': '2026-09-24T18:28:10+02:00', 'user_id': '343282863', 'group_id': GROUP_ID, 'message_id': '583429643', 'text': '起重机这车给我一种要伤害没人头要人头没伤害的感觉'},
    {'observed_at': '2026-09-24T18:28:34+02:00', 'user_id': SENDER_ID, 'group_id': GROUP_ID, 'message_id': '184821742', 'text': '人头大于协助等于伤害'},
    {'observed_at': '2026-09-24T18:28:47+02:00', 'user_id': SENDER_ID, 'group_id': GROUP_ID, 'message_id': '1748311898', 'text': '抢人头最重要'},
    {'observed_at': '2026-09-24T18:29:00+02:00', 'user_id': SENDER_ID, 'group_id': GROUP_ID, 'message_id': '30186835', 'text': '可以不攒弹也得抢人头'},
    {'observed_at': '2026-09-24T18:36:23+02:00', 'user_id': '343282863', 'group_id': GROUP_ID, 'message_id': '-1799936793', 'text': '受不了'},
    {'observed_at': '2026-09-24T18:36:29+02:00', 'user_id': '343282863', 'group_id': GROUP_ID, 'message_id': '-425825196', 'text': '一群傻逼'},
    {'observed_at': '2026-09-24T18:36:32+02:00', 'user_id': '343282863', 'group_id': GROUP_ID, 'message_id': '-777138000', 'text': '下了下了'},
]


def _evidence_root() -> Path:
    value = os.environ.get('QQMA_SHADOW_RECOVERY_ROOT')
    assert value, 'QQMA_SHADOW_RECOVERY_ROOT is required'
    root = Path(value).expanduser()
    assert root.is_dir(), root
    return root


def _item() -> l2.L2Item:
    return l2.L2Item(
        id=FACT_ID,
        content='Frozen audited fact from Snowluma evidence.',
        subject_user_id=SENDER_ID,
        group_id=GROUP_ID,
        scope='group',
        confidence=0.97,
        source_type='l2_explicit_fact',
        source_ids=RAW_IDS,
        created_at='2026-10-20T00:00:00+02:00',
        last_seen_at='2026-10-20T00:00:00+02:00',
        quality_flags=['deterministic_explicit_fact'],
        embedding=[0.1, 0.2],
        metadata={'frozen': True},
    )


def _snap(row, fields):
    return {field: row[field] for field in fields}


def _l2_evidence(con, before, current, restore_jobs, current_jobs):
    return {
        'corrective_audit_id': 'restore_test_audit',
        'review_reference': REFERENCE,
        'raw_message_ids': RAW_IDS,
        'source_context': SOURCE_CONTEXT,
        'l2_item': {
            'id': FACT_ID,
            'current': _snap(current, l2._L2_RESTORE_FIELDS),
            'restore': _snap(before, l2._L2_RESTORE_FIELDS),
        },
        'jobs': [
            {
                'current': _snap(current_job, l2._L3_JOB_RESTORE_FIELDS),
                'restore': _snap(restore_job, l2._L3_JOB_RESTORE_FIELDS),
            }
            for restore_job, current_job in zip(restore_jobs, current_jobs)
        ],
    }


def test_l2_restore_is_evidence_gated_and_preserves_source_ids() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / 'l2.sqlite3'
        shutil.copy2(_evidence_root() / 'qqma_memory_v2_l2.sqlite3', db)
        con = l2.connect_l2(db)
        before = con.execute('SELECT * FROM l2_items WHERE id = ?', (FACT_ID,)).fetchone()
        jobs = con.execute('SELECT * FROM l3_consumer_jobs WHERE l2_fact_id = ? ORDER BY consumer, l2_revision, processor_version', (FACT_ID,)).fetchall()
        assert len(jobs) == 3
        assert l2.retire_l2_items_with_audit(
            reasons_by_id={FACT_ID: 'mistaken review target'},
            db_path=db,
            refresh_indexes=False,
        )['ok']
        generated_reference = con.execute('SELECT run_id FROM l2_quality_reviews WHERE l2_fact_id = ? ORDER BY created_at DESC LIMIT 1', (FACT_ID,)).fetchone()['run_id']
        con.execute('UPDATE l2_quality_reviews SET run_id = ? WHERE run_id = ?', (REFERENCE, generated_reference))
        con.commit()
        current = con.execute('SELECT * FROM l2_items WHERE id = ?', (FACT_ID,)).fetchone()
        current_jobs = con.execute('SELECT * FROM l3_consumer_jobs WHERE l2_fact_id = ? ORDER BY consumer, l2_revision, processor_version', (FACT_ID,)).fetchall()
        evidence = _l2_evidence(con, before, current, jobs, current_jobs)
        before_ids = con.execute('SELECT message_id FROM l2_evidence WHERE l2_fact_id = ? ORDER BY message_id', (FACT_ID,)).fetchall()

        missing = dict(evidence)
        missing['l2_item'] = dict(evidence['l2_item'])
        missing['l2_item']['restore'] = dict(evidence['l2_item']['restore'])
        missing['l2_item']['restore'].pop('content')
        rejected = l2.restore_l2_item_with_audit(evidence=missing, db_path=db, refresh_indexes=False)
        assert rejected['ok'] is False
        assert rejected['error'] == 'complete_l2_snapshots_required'

        mismatch = dict(evidence)
        mismatch['l2_item'] = dict(evidence['l2_item'])
        mismatch['l2_item']['current'] = dict(evidence['l2_item']['current'])
        mismatch['l2_item']['current']['status'] = 'active'
        rejected = l2.restore_l2_item_with_audit(evidence=mismatch, db_path=db, refresh_indexes=False)
        assert rejected['error'] == 'l2_current_state_mismatch'

        restored = l2.restore_l2_item_with_audit(evidence=evidence, db_path=db, refresh_indexes=False)
        assert restored['ok'] is True
        row = con.execute('SELECT * FROM l2_items WHERE id = ?', (FACT_ID,)).fetchone()
        assert row['status'] == 'active'
        assert json.loads(row['source_ids_json']) == RAW_IDS
        after_ids = con.execute('SELECT message_id FROM l2_evidence WHERE l2_fact_id = ? ORDER BY message_id', (FACT_ID,)).fetchall()
        assert [row['message_id'] for row in after_ids] == [row['message_id'] for row in before_ids]
        restored_jobs = con.execute('SELECT * FROM l3_consumer_jobs WHERE l2_fact_id = ? ORDER BY consumer, processor_version', (FACT_ID,)).fetchall()
        expected_jobs = sorted((_snap(job, l2._L3_JOB_RESTORE_FIELDS) for job in jobs), key=lambda row: (row['consumer'], row['processor_version']))
        assert [_snap(job, l2._L3_JOB_RESTORE_FIELDS) for job in restored_jobs] == expected_jobs
        audit = con.execute('SELECT review_version, decision, reason FROM l2_quality_reviews WHERE run_id = ?', ('restore_test_audit',)).fetchone()
        assert audit['review_version'] == l2.AUDITED_RESTORE_VERSION
        assert audit['decision'] == 'corrective_restore'
        assert REFERENCE in audit['reason']
        con.close()


def test_l3_restore_preserves_tombstone_audit_and_non_target_items() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / 'profiles'
        root.mkdir()
        uid = SENDER_ID
        deleted_item = dict(l3.AUDITED_RESTORE_L3_ITEM)
        other_item = {
            'id': 'l3_other',
            'type': 'preferences',
            'text': 'Unrelated preference remains unchanged.',
            'confidence': 0.91,
            'status': 'active',
            'evidence_l2_ids': ['l2_other'],
        }
        tombstone = {
            'item_id': deleted_item['id'],
            'section': 'preferences',
            'text_fingerprint': l3._profile_item_fingerprint(section='preferences', text=deleted_item['text']),
            'evidence_l2_ids': [FACT_ID],
            'deleted_at': '2026-10-24T00:00:00+02:00',
            'restored_at': '',
            'restore_audit_id': '',
            'restore_reference': '',
        }
        profile = {
            'schema_version': l3.SCHEMA_VERSION,
            'user_id': uid,
            'status': 'active',
            'confidence': 0.91,
            'generated_at': '2026-10-20T00:00:00+02:00',
            'updated_at': '2026-10-24T00:00:00+02:00',
            'source': {},
            'identity': [],
            'preferences': [other_item],
            'boundaries': [], 'relationships': [], 'stable_facts': [], 'conflicts': [],
            l3.PROFILE_ITEM_DELETIONS_KEY: [tombstone],
        }
        path = l3.user_profile_path(uid, root=root)
        path.write_text(json.dumps(profile, ensure_ascii=False), encoding='utf-8')
        evidence = {
            'corrective_audit_id': 'restore_l3_test_audit',
            'review_reference': REFERENCE,
            'raw_message_ids': RAW_IDS,
            'source_context': SOURCE_CONTEXT,
            'user_id': uid,
            'item_id': deleted_item['id'],
            'section': 'preferences',
            'current_tombstone': tombstone,
            'restore_item': deleted_item,
            'restore_index': 0,
        }
        rejected = l3.restore_l3_profile_item_tombstone(
            evidence={**evidence, 'current_tombstone': {**tombstone, 'deleted_at': 'wrong'}},
            profile_root=root,
            rebuild_derived=False,
        )
        assert rejected['error'] == 'l3_tombstone_mismatch'
        kg_path = Path(tmp) / 'l3.sqlite3'
        assert l3.save_l3_kg_node(
            node_id='unrelated-retained',
            node_type='concept',
            name='Unrelated retained node',
            kg_path=kg_path,
        )['ok']
        restored = l3.restore_l3_profile_item_tombstone(
            evidence=evidence,
            profile_root=root,
            kg_path=kg_path,
            rebuild_derived=True,
        )
        assert restored['ok'] is True
        actual = json.loads(path.read_text(encoding='utf-8'))
        assert actual['preferences'] == [deleted_item, other_item]
        assert actual[l3.PROFILE_ITEM_DELETIONS_KEY][0]['deleted_at'] == tombstone['deleted_at']
        assert actual[l3.PROFILE_ITEM_DELETIONS_KEY][0]['restore_audit_id'] == 'restore_l3_test_audit'
        assert actual[l3.PROFILE_ITEM_LIFECYCLE_AUDIT_KEY][0]['review_reference'] == REFERENCE
        unrelated = l3.search_l3_kg(query='Unrelated retained node', kg_path=kg_path)
        assert [item['id'] for item in unrelated['items']] == ['unrelated-retained']
        restored_node = l3.search_l3_kg(query='击杀人头', user_id=uid, kg_path=kg_path)
        assert any(item['id'] == f"profile_item:{deleted_item['id']}" for item in restored_node['items'])
        deletion_records = l3._profile_item_deletion_records(actual)
        assert not l3._profile_item_is_deleted(deleted_item, deletion_records)
        assert actual[l3.PROFILE_ITEM_DELETIONS_KEY][0]['restore_reference'] == REFERENCE



def test_l3_kg_commit_failure_restores_profile(monkeypatch=None) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / 'profiles'
        root.mkdir()
        deleted_item = dict(l3.AUDITED_RESTORE_L3_ITEM)
        tombstone = {
            'item_id': deleted_item['id'],
            'section': 'preferences',
            'text_fingerprint': l3._profile_item_fingerprint(section='preferences', text=deleted_item['text']),
            'evidence_l2_ids': [FACT_ID],
            'deleted_at': '2026-10-24T00:00:00+02:00',
            'restored_at': '', 'restore_audit_id': '', 'restore_reference': '',
        }
        profile = {
            'schema_version': l3.SCHEMA_VERSION, 'user_id': SENDER_ID, 'status': 'active',
            'confidence': 0.91, 'generated_at': '2026-10-20T00:00:00+02:00',
            'updated_at': '2026-10-24T00:00:00+02:00', 'source': {},
            'identity': [], 'preferences': [], 'boundaries': [], 'relationships': [],
            'stable_facts': [], 'conflicts': [], l3.PROFILE_ITEM_DELETIONS_KEY: [tombstone],
        }
        path = l3.user_profile_path(SENDER_ID, root=root)
        path.write_text(json.dumps(profile, ensure_ascii=False), encoding='utf-8')
        original_profile = json.loads(path.read_text(encoding='utf-8'))
        evidence = {
            'corrective_audit_id': 'restore_l3_commit_failure', 'review_reference': REFERENCE,
            'raw_message_ids': RAW_IDS, 'source_context': SOURCE_CONTEXT,
            'user_id': SENDER_ID, 'item_id': deleted_item['id'], 'section': 'preferences',
            'current_tombstone': tombstone, 'restore_item': deleted_item, 'restore_index': 0,
        }
        real_connect = l3.connect_l3_kg
        class FailingCommit:
            def __init__(self, inner): self.inner = inner
            def __getattr__(self, name): return getattr(self.inner, name)
            def commit(self): raise RuntimeError('forced_kg_commit_failure')
        l3.connect_l3_kg = lambda path=None: FailingCommit(real_connect(path))
        try:
            try:
                l3.restore_l3_profile_item_tombstone(evidence=evidence, profile_root=root, kg_path=Path(tmp) / 'l3.sqlite3')
            except RuntimeError as exc:
                assert str(exc) == 'forced_kg_commit_failure'
            else:
                raise AssertionError('expected forced KG commit failure')
        finally:
            l3.connect_l3_kg = real_connect
        assert json.loads(path.read_text(encoding='utf-8')) == original_profile



def test_supplied_frozen_snapshot_guard() -> None:
    """Validate the externally supplied snapshot without assuming a production path."""
    root = _evidence_root()
    db_path = root / 'qqma_memory_v2_l2.sqlite3'
    profile_path = root / 'user_profile_v2' / f'{SENDER_ID}.json'
    assert db_path.is_file(), db_path
    assert profile_path.is_file(), profile_path

    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    row = con.execute('SELECT * FROM l2_items WHERE id = ?', (FACT_ID,)).fetchone()
    assert row is not None
    assert row['status'] == 'active'
    assert row['quality_status'] == 'accepted'
    assert row['stability'] == 'stable'
    assert row['quality_reason'] == '连续表达明确且可复用的游戏评价偏好'
    assert row['quality_version'] == 'l2_semantic_quality_gpt54mini_v2'
    assert row['reviewed_at'] == row['reviewed_by'] == row['retired_at'] == row['retirement_reason'] == ''
    assert row['l3_kg_status'] == 'processed'
    assert row['l3_kg_processed_at'] == '2026-09-24T18:58:35+02:00'
    assert row['l3_kg_attempts'] == 1
    assert row['l3_kg_last_error'] == ''
    assert json.loads(row['source_ids_json']) == RAW_IDS
    jobs = {
        (job['consumer'], job['processor_version']): job
        for job in con.execute('SELECT * FROM l3_consumer_jobs WHERE l2_fact_id = ?', (FACT_ID,))
    }
    assert len(jobs) == 3
    graph = jobs[('knowledge_graph_extractor', 'qqma_l3_graph_incremental_v1')]
    assert (graph['status'], graph['attempts'], graph['processed_at'], json.loads(graph['output_refs_json'])) == (
        'processed', 1, '2026-09-24T18:58:35+02:00', [f'kg:l2:{FACT_ID}']
    )
    profile = jobs[('profile_abstractor', 'qqma_l3_profile_incremental_v1')]
    assert (profile['status'], profile['attempts'], profile['processed_at']) == (
        'processed', 1, '2026-09-24T18:58:34+02:00'
    )
    audited = jobs[('profile_abstractor', 'qqma_l3_profile_incremental_v2_audited_outcome')]
    assert (audited['status'], audited['attempts'], audited['processed_at'], json.loads(audited['output_refs_json'])) == (
        'processed', 0, '2026-10-07T20:43:58+02:00', [f'represented:historical_projection:{FACT_ID}']
    )
    con.close()

    frozen_profile = json.loads(profile_path.read_text(encoding='utf-8'))
    target_items = [
        item
        for item in frozen_profile.get('preferences', [])
        if isinstance(item, dict) and item.get('id') == 'l3_47004e92660e877ed5fa049d'
    ]
    assert target_items == [{
        'id': 'l3_47004e92660e877ed5fa049d',
        'type': 'preferences',
        'text': '在游戏中重视击杀人头，认为击杀优先于协助或伤害数据。',
        'confidence': 0.91,
        'status': 'active',
        'updated_at': '2026-09-24T18:58:32+02:00',
        'evidence_l2_ids': [FACT_ID],
        'evidence_source_ids': ['1748311898', '184821742', '30186835'],
        'group_ids': [GROUP_ID],
    }]
    target_nodes = [
        node for node in frozen_profile.get('entity_index', {}).get('nodes', [])
        if 'l3_47004e92660e877ed5fa049d' in (node.get('profile_item_ids') or [])
    ]
    assert target_nodes
    assert all(node.get('subject_type') == 'user' for node in target_nodes)
    assert all(node.get('evidence_l2_ids') == [FACT_ID] for node in target_nodes)

def main() -> None:
    test_l2_restore_is_evidence_gated_and_preserves_source_ids()
    test_l3_restore_preserves_tombstone_audit_and_non_target_items()
    test_l3_kg_commit_failure_restores_profile()
    test_supplied_frozen_snapshot_guard()
    print(json.dumps({'ok': True}))


if __name__ == '__main__':
    main()
