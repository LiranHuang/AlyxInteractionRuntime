from __future__ import annotations

import json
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
        'l2_item': {
            'id': FACT_ID,
            'current': _snap(current, l2._L2_RESTORE_FIELDS),
            'restore': _snap(before, l2._L2_RESTORE_FIELDS),
        },
        'jobs': [
            {
                'current': _snap(current_job, l2._L3_JOB_RESTORE_FIELDS),
                'restore': {
                    **_snap(restore_job, l2._L3_JOB_RESTORE_FIELDS),
                    'status': 'pending',
                    'attempts': 0,
                    'processed_at': '',
                    'last_error': '',
                    'output_refs_json': '[]',
                },
            }
            for restore_job, current_job in zip(restore_jobs, current_jobs)
        ],
    }


def test_l2_restore_is_evidence_gated_and_preserves_source_ids() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / 'l2.sqlite3'
        con = l2.connect_l2(db)
        l2._upsert_items(con, [_item()])
        before = con.execute('SELECT * FROM l2_items WHERE id = ?', (FACT_ID,)).fetchone()
        jobs = con.execute('SELECT * FROM l3_consumer_jobs WHERE l2_fact_id = ?', (FACT_ID,)).fetchall()
        assert len(jobs) == 2
        assert l2.retire_l2_items_with_audit(
            reasons_by_id={FACT_ID: 'mistaken review target'},
            db_path=db,
            refresh_indexes=False,
        )['ok']
        current = con.execute('SELECT * FROM l2_items WHERE id = ?', (FACT_ID,)).fetchone()
        current_jobs = con.execute('SELECT * FROM l3_consumer_jobs WHERE l2_fact_id = ?', (FACT_ID,)).fetchall()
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
        deleted_item = {
            'id': 'l3_47004e92660e877ed5fa049d',
            'type': 'identity',
            'text': 'Snowluma restored identity fact.',
            'confidence': 0.97,
            'status': 'active',
            'updated_at': '2026-10-20T00:00:00+02:00',
            'evidence_l2_ids': [FACT_ID],
            'evidence_source_ids': RAW_IDS,
            'group_ids': [GROUP_ID],
        }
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
            'section': 'identity',
            'text_fingerprint': l3._profile_item_fingerprint(section='identity', text=deleted_item['text']),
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
            'user_id': uid,
            'item_id': deleted_item['id'],
            'section': 'identity',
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
        restored = l3.restore_l3_profile_item_tombstone(
            evidence=evidence,
            profile_root=root,
            rebuild_derived=False,
        )
        assert restored['ok'] is True
        actual = json.loads(path.read_text(encoding='utf-8'))
        assert actual['identity'] == [deleted_item]
        assert actual['preferences'] == [other_item]
        assert actual[l3.PROFILE_ITEM_DELETIONS_KEY][0]['deleted_at'] == tombstone['deleted_at']
        assert actual[l3.PROFILE_ITEM_DELETIONS_KEY][0]['restore_audit_id'] == 'restore_l3_test_audit'
        assert actual[l3.PROFILE_ITEM_LIFECYCLE_AUDIT_KEY][0]['review_reference'] == REFERENCE
        rebuilt, accepted, rejected_count, returned = l3._build_profile_document(
            user_id=uid,
            items=[],
            extracted={'identity': [], 'preferences': [], 'boundaries': [], 'relationships': [], 'stable_facts': [], 'conflicts': []},
            mode='deterministic_debug',
            source_db=Path(tmp) / 'missing-l2.sqlite3',
            max_profile_items_per_section=8,
            existing_profile=actual,
        )
        assert rebuilt['identity'] == [] or rebuilt['identity'] == [deleted_item]
        assert actual[l3.PROFILE_ITEM_DELETIONS_KEY][0]['restore_reference'] == REFERENCE


def main() -> None:
    test_l2_restore_is_evidence_gated_and_preserves_source_ids()
    test_l3_restore_preserves_tombstone_audit_and_non_target_items()
    print(json.dumps({'ok': True}))


if __name__ == '__main__':
    main()
