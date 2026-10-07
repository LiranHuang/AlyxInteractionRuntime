from __future__ import annotations

import json
import tempfile
from pathlib import Path

from qq_agent_service.app.qqma_memory_v2 import build_l2_memory as l2
from qq_agent_service.app.qqma_memory_v2 import build_l3_user_profile as l3
from qq_agent_service.app.qqma_memory_v2 import group_memory
from qq_agent_service.app.qqma_memory_v2.reliability_controls import active_l2_l3_coverage_metrics


def _turn(index: int, uid: str, text: str) -> dict:
    return {
        'index': index,
        'timestamp': f'2026-10-07T00:{index:02d}:00+00:00',
        'user_id': uid,
        'group_id': '10001',
        'message_id': str(91000 + index),
        'source_id': str(91000 + index),
        'source_type': 'group_memory',
        'confidence': 0.9,
        'text': text,
    }


def _item(fact_id: str, content: str, *, subject: str = '20001', kind: str = l2.MEMORY_KIND_USER_FACT) -> l2.L2Item:
    suffix = fact_id[-1]
    embedding = {
        'a': [1.0, 0.0, 0.0],
        'b': [0.0, 1.0, 0.0],
        'c': [0.0, 0.0, 1.0],
        'f': [0.707, 0.707, 0.0],
        'g': [0.707, 0.0, 0.707],
    }.get(suffix, [0.707, 0.707, 0.0])
    return l2.L2Item(
        id=fact_id,
        content=content,
        subject_user_id=subject,
        group_id='10001',
        scope='group',
        confidence=0.9,
        source_type='test',
        source_ids=[fact_id.replace('l2_', '92')],
        created_at='2026-10-07T00:00:00+00:00',
        last_seen_at='2026-10-07T00:00:00+00:00',
        quality_flags=['test'],
        embedding=embedding,
        metadata={'memory_kind': kind, **({'lexicon_terms': ['键帽', '贱猫']} if kind == l2.MEMORY_KIND_GROUP_LEXICON else {})},
    )


def test_replay_inputs_are_extracted_without_llm_discretion() -> None:
    samples = [
        ('20001', '那你让老黄记一下：我是Shion不是Baka', '20001'),
        ('99999', '@Alyx @1174708123 他是给你记好了，外号给给', '1174708123'),
        ('99999', '@4013776787 那你记住 @2839865174 这个人是yicheneder', '2839865174'),
        ('20004', '以后叫我内衣哥', '20004'),
        ('20005', '以后叫我aaa土方德彪', '20005'),
        ('20006', '要多少伏，我学电气的，可以给你来点专业特色', '20006'),
        ('20007', '我是v团副，v团欢迎你', '20007'),
        ('20008', '我是亚服的，主要还是找一个偏休闲点的团', '20008'),
        ('20009', '我在重庆这边上学大学城周围', '20009'),
        ('20010', '我用的16ultra,开120没问题然后游戏流畅度也不错。', '20010'),
        ('20011', '不清楚 我是端游玩家', '20011'),
        ('20012', '我不喜欢深色的', '20012'),
    ]
    old_embed = l2.embed_text
    old_master = l2.is_system_master
    l2.embed_text = lambda _text: [1.0, 0.0]
    l2.is_system_master = lambda uid: uid == '99999'
    try:
        items = l2._extract_explicit_fact_items(
            [_turn(index, uid, text) for index, (uid, text, _subject) in enumerate(samples)],
            max_items=20,
        )
    finally:
        l2.embed_text = old_embed
        l2.is_system_master = old_master
    assert len(items) == len(samples)
    assert [item.subject_user_id for item in items] == [subject for _uid, _text, subject in samples]
    assert all(item.quality_status == 'accepted' and item.stability == 'stable' for item in items)
    assert all(item.source_ids and item.metadata.get('explicit_fact_rule') for item in items)


def test_live_group_memory_requires_message_id_and_migration_is_explicit() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        old_root, old_log = group_memory.GROUP_MEMORY_ROOT, group_memory.LOG_PATH
        group_memory.GROUP_MEMORY_ROOT = root / 'group_memory'
        group_memory.LOG_PATH = root / 'qqagent.log'
        try:
            assert group_memory.append_group_memory('100', '200', '这是没有消息编号的实时消息') is False
            assert group_memory.append_group_memory(
                '100', '200', '这是历史迁移消息', allow_missing_message_id=True,
                timestamp='2026-10-07 10:00', source='historical_migration',
            ) is True
        finally:
            group_memory.GROUP_MEMORY_ROOT, group_memory.LOG_PATH = old_root, old_log
        assert 'group_memory_write_skipped_missing_message_id' in (root / 'qqagent.log').read_text(encoding='utf-8')


def test_l3_jobs_settle_only_with_audited_per_item_outcome() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = root / 'l2.sqlite3'
        profiles = root / 'users'
        con = l2.connect_l2(db)
        try:
            l2._upsert_items(con, [
                _item('l2_aaaaaaaaaaaaaaaaaaaaaaaa', '用户使用 OnePlus 13。'),
                _item('l2_bbbbbbbbbbbbbbbbbbbbbbbb', '用户今天想吃火锅。'),
                _item('l2_cccccccccccccccccccccccc', '用户学习线性代数。'),
            ])
        finally:
            con.close()
        old_pin, old_call = l3._pin_l3_builder_session_model, l3._call_l3_extractor
        l3._pin_l3_builder_session_model = lambda: None
        l3._call_l3_extractor = lambda *_args, **_kwargs: json.dumps({
            'users': [{
                'user_id': '20001',
                'identity': [],
                'preferences': [],
                'boundaries': [],
                'relationships': [],
                'stable_facts': [{
                    'text': '用户使用 OnePlus 13。',
                    'confidence': 0.9,
                    'evidence_l2_ids': ['l2_aaaaaaaaaaaaaaaaaaaaaaaa'],
                }],
                'conflicts': [],
                'not_promotable': [{
                    'l2_id': 'l2_bbbbbbbbbbbbbbbbbbbbbbbb',
                    'reason': 'transient_event',
                }],
            }],
        }, ensure_ascii=False)
        try:
            result = l3.build_l3_user_profiles_batch(
                user_ids=['20001'], db_path=db, output_root=profiles,
                min_l2_items=1, max_llm_calls=1, refresh_kg=False,
            )
        finally:
            l3._pin_l3_builder_session_model, l3._call_l3_extractor = old_pin, old_call
        assert result['l2_items_represented'] == 1
        assert result['l2_items_not_promotable'] == 1
        assert result['l2_items_unresolved'] == 1
        con = l2.connect_l2(db)
        try:
            rows = {str(row['l2_fact_id']): row for row in con.execute(
                "SELECT l2_fact_id, status, output_refs_json, last_error FROM l3_consumer_jobs WHERE consumer = 'profile_abstractor'"
            )}
        finally:
            con.close()
        assert rows['l2_aaaaaaaaaaaaaaaaaaaaaaaa']['status'] == 'processed'
        assert 'represented:' in rows['l2_aaaaaaaaaaaaaaaaaaaaaaaa']['output_refs_json']
        assert rows['l2_bbbbbbbbbbbbbbbbbbbbbbbb']['status'] == 'processed'
        assert 'not_promotable:transient_event' in rows['l2_bbbbbbbbbbbbbbbbbbbbbbbb']['output_refs_json']
        assert rows['l2_cccccccccccccccccccccccc']['status'] == 'failed'
        assert 'unresolved_without_audited_outcome' in rows['l2_cccccccccccccccccccccccc']['last_error']

        coverage = active_l2_l3_coverage_metrics(db_path=db, user_root=profiles, group_root=root / 'groups')
        assert coverage['active_l2'] == 3
        assert coverage['covered'] == 2
        assert coverage['missing'] == 1
        assert coverage['processed_without_audited_outcome'] == 0


def test_group_owned_lexicon_closes_profile_ledger() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = root / 'l2.sqlite3'
        con = l2.connect_l2(db)
        try:
            l2._upsert_items(con, [_item(
                'l2_dddddddddddddddddddddddd',
                '本群用法：“键帽”可指“贱猫”（仅用于理解本群语境，不能据此判定所有字面出现）。',
                subject='', kind=l2.MEMORY_KIND_GROUP_LEXICON,
            )])
        finally:
            con.close()
        result = l3.build_l3_group_profiles(
            group_id='10001', db_path=db, output_root=root / 'groups',
            mode=l3.EXTRACTION_MODE_DETERMINISTIC, min_l2_items=1, refresh_kg=False,
        )
        assert result['l2_items_represented'] == 1
        assert result['l2_items_unresolved'] == 0
        con = l2.connect_l2(db)
        try:
            row = con.execute(
                "SELECT status, output_refs_json FROM l3_consumer_jobs WHERE consumer = 'profile_abstractor' AND l2_fact_id = ?",
                ('l2_dddddddddddddddddddddddd',),
            ).fetchone()
        finally:
            con.close()
        assert row['status'] == 'processed'
        assert 'represented:l3_group_profile' in row['output_refs_json']


def test_manual_l2_retirement_requires_exact_audited_targets() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / 'l2.sqlite3'
        con = l2.connect_l2(db)
        try:
            l2._upsert_items(con, [_item(
                'l2_eeeeeeeeeeeeeeeeeeeeeeee',
                '用户边界（user_id=20001）：一次性修复任务',
            )])
        finally:
            con.close()
        mismatch = l2.retire_l2_items_with_audit(
            db_path=db,
            reasons_by_id={'l2_missing': 'not a real target'},
            refresh_indexes=False,
        )
        assert mismatch['ok'] is False
        result = l2.retire_l2_items_with_audit(
            db_path=db,
            reasons_by_id={'l2_eeeeeeeeeeeeeeeeeeeeeeee': 'legacy_wrapped_one_off_task'},
            refresh_indexes=False,
        )
        assert result['ok'] is True and result['retired'] == 1
        con = l2.connect_l2(db)
        try:
            item = con.execute('SELECT status, quality_reason FROM l2_items WHERE id = ?', ('l2_eeeeeeeeeeeeeeeeeeeeeeee',)).fetchone()
            job = con.execute("SELECT status FROM l3_consumer_jobs WHERE consumer = 'profile_abstractor' AND l2_fact_id = ?", ('l2_eeeeeeeeeeeeeeeeeeeeeeee',)).fetchone()
            review = con.execute('SELECT decision, reason FROM l2_quality_reviews WHERE l2_fact_id = ?', ('l2_eeeeeeeeeeeeeeeeeeeeeeee',)).fetchone()
        finally:
            con.close()
        assert item['status'] == 'retired_quality'
        assert job['status'] == 'retired'
        assert review['decision'] == 'retired_quality'


def test_v2_consumer_backfill_and_exact_requeue() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = root / 'l2.sqlite3'
        users = root / 'users'
        groups = root / 'groups'
        users.mkdir()
        groups.mkdir()
        con = l2.connect_l2(db)
        try:
            l2._upsert_items(con, [
                _item('l2_ffffffffffffffffffffffff', '用户使用测试设备。'),
                _item('l2_gggggggggggggggggggggggg', '用户学习测试课程。'),
            ])
        finally:
            con.close()
        (users / '20001.json').write_text(json.dumps({
            'user_id': '20001',
            'stable_facts': [{
                'id': 'l3_test', 'status': 'active', 'text': '用户使用测试设备。',
                'evidence_l2_ids': ['l2_ffffffffffffffffffffffff'],
            }],
        }, ensure_ascii=False), encoding='utf-8')
        result = l3.backfill_l3_consumer_jobs_from_existing_projections(
            db_path=db, profile_root=users, group_root=groups,
        )
        assert result['active_rows'] == 2
        con = l2.connect_l2(db)
        try:
            rows = {str(row['l2_fact_id']): row for row in con.execute(
                'SELECT l2_fact_id, status, processor_version, output_refs_json FROM l3_consumer_jobs WHERE consumer = ? AND processor_version = ?',
                (l2.L3_PROFILE_CONSUMER, l2.L3_CONSUMER_PROCESSOR_VERSIONS[l2.L3_PROFILE_CONSUMER]),
            )}
        finally:
            con.close()
        assert rows['l2_ffffffffffffffffffffffff']['status'] == 'processed'
        assert 'represented:historical_projection' in rows['l2_ffffffffffffffffffffffff']['output_refs_json']
        assert rows['l2_gggggggggggggggggggggggg']['status'] == 'pending'
        replay = l2.requeue_l3_profile_items(
            db_path=db,
            fact_ids=['l2_ffffffffffffffffffffffff'],
            reason='test_controlled_replay',
        )
        assert replay['ok'] is True and replay['requeued'] == 1
        con = l2.connect_l2(db)
        try:
            row = con.execute(
                'SELECT status, created_at, last_error FROM l3_consumer_jobs WHERE consumer = ? AND l2_fact_id = ? AND processor_version = ?',
                (l2.L3_PROFILE_CONSUMER, 'l2_ffffffffffffffffffffffff', l2.L3_CONSUMER_PROCESSOR_VERSIONS[l2.L3_PROFILE_CONSUMER]),
            ).fetchone()
        finally:
            con.close()
        assert row['status'] == 'pending'
        assert row['created_at'].startswith('1970-01-01')
        assert row['last_error'] == 'test_controlled_replay'


def test_required_profile_replay_overrides_model_omission_or_rejection() -> None:
    items = [
        l3.L2SourceItem(
            id='l2_required_device', content='用户使用一加13手机。', subject_user_id='20001',
            group_id='10001', scope='group', confidence=0.9, source_type='test',
            source_ids=['93001'], created_at='2026-10-07T00:00:00+00:00',
            last_seen_at='2026-10-07T00:00:00+00:00', quality_flags=[], metadata={},
        ),
        l3.L2SourceItem(
            id='l2_required_history', content='用户曾汉化三卷小说。', subject_user_id='20001',
            group_id='10001', scope='group', confidence=0.9, source_type='test',
            source_ids=['93002'], created_at='2026-10-07T00:00:00+00:00',
            last_seen_at='2026-10-07T00:00:00+00:00', quality_flags=[], metadata={},
        ),
    ]
    merged = l3._merge_required_profile_facts({
        'identity': [], 'preferences': [], 'boundaries': [], 'relationships': [],
        'stable_facts': [], 'conflicts': [],
        'not_promotable': [{'l2_id': 'l2_required_device', 'reason': 'mutable_device_fact'}],
    }, required_items=items)
    assert merged['not_promotable'] == []
    evidence = {
        fact_id
        for section in l3.SECTIONS
        for item in merged[section]
        for fact_id in item['evidence_l2_ids']
    }
    assert evidence == {'l2_required_device', 'l2_required_history'}


if __name__ == '__main__':
    test_replay_inputs_are_extracted_without_llm_discretion()
    test_live_group_memory_requires_message_id_and_migration_is_explicit()
    test_l3_jobs_settle_only_with_audited_per_item_outcome()
    test_group_owned_lexicon_closes_profile_ledger()
    test_manual_l2_retirement_requires_exact_audited_targets()
    test_v2_consumer_backfill_and_exact_requeue()
    test_required_profile_replay_overrides_model_omission_or_rejection()
    print('ok')
