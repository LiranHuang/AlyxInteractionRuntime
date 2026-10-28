from __future__ import annotations

import tempfile
from datetime import datetime, timezone
from pathlib import Path

from plugins.memory import build_l2_memory as l2
from plugins.memory import build_l3_user_profile as l3
from plugins.memory import recall_l2_memory as recall
from plugins.memory.reliability_controls import group_lexicon_coverage_metrics


def _turn(*, index: int, uid: str, mid: str, text: str, group_id: str = '10001') -> dict:
    return {
        'index': index,
        'timestamp': f'2026-10-07T00:00:0{index}+00:00',
        'user_id': uid,
        'group_id': group_id,
        'message_id': mid,
        'text': text,
    }


def test_explicit_group_lexicon_is_active_only_with_independent_use() -> None:
    assert l2.extract_group_lexicon_definition('我教你，键帽就是贱猫的意思') == ('键帽', '贱猫')
    assert l2.extract_group_lexicon_definition('键帽的意思是贱猫') == ('键帽', '贱猫')
    assert l2.extract_group_lexicon_definition('键帽就是贱猫') is None
    assert l2.extract_group_lexicon_definition('打着没意思是因为你没吃上肉') is None

    original_embed = l2.embed_text
    l2.embed_text = lambda _text: [1.0, 0.0]
    try:
        active = l2._extract_group_lexicon_items([
            _turn(index=0, uid='20001', mid='90001', text='你这个键帽'),
            _turn(index=1, uid='20002', mid='90002', text='我教你，键帽就是贱猫的意思'),
        ], max_items=5)
        assert len(active) == 1
        assert active[0].quality_status == 'accepted'
        assert active[0].subject_user_id == ''
        assert active[0].source_ids == ['90002', '90001']
        assert active[0].metadata['memory_kind'] == l2.MEMORY_KIND_GROUP_LEXICON

        pending = l2._extract_group_lexicon_items([
            _turn(index=0, uid='20002', mid='90002', text='我教你，键帽就是贱猫的意思'),
        ], max_items=5)
        assert len(pending) == 1
        assert pending[0].quality_status == 'review_pending'
        assert pending[0].stability == 'uncertain'
    finally:
        l2.embed_text = original_embed


def test_group_lexicon_recall_is_same_group_only_and_coverage_is_observable() -> None:
    original_l2_embed = l2.embed_text
    original_recall_embed = recall.embed_text
    l2.embed_text = lambda _text: [1.0, 0.0]
    recall.embed_text = lambda _text: [1.0, 0.0]
    recall._QUERY_EMBEDDING_CACHE.clear()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / 'l2.sqlite3'
            group_root = root / 'group_memory'
            group_root.mkdir()
            turns = [
                _turn(index=0, uid='20001', mid='90001', text='你这个键帽'),
                _turn(index=1, uid='20002', mid='90002', text='我教你，键帽就是贱猫的意思'),
            ]
            items, gate = l2._quality_gate_l2_items(l2._extract_group_lexicon_items(turns, max_items=5))
            assert gate['accepted'] == 1
            con = l2.connect_l2(db)
            try:
                assert l2._upsert_items(con, items) == 1
                group_items = l3._load_group_l2_items(con, group_id='10001', limit=10)
                assert len(group_items) == 1
                assert group_items[0].subject_user_id == ''
                assert group_items[0].metadata['memory_kind'] == l2.MEMORY_KIND_GROUP_LEXICON
            finally:
                con.close()

            same_group = recall.recall_l2_memory(
                user_id='20003', group_id='10001', query='键帽是什么意思', min_score=0.0,
                db_path=db, use_vector_index=False,
            )
            other_group = recall.recall_l2_memory(
                user_id='20003', group_id='99999', query='键帽是什么意思', min_score=0.0,
                db_path=db, use_vector_index=False,
            )
            assert len(same_group) == 1
            assert same_group[0]['type'] == 'group_lexicon'
            assert same_group[0]['subject_user_id'] == ''
            assert other_group == []

            (group_root / 'group_memory_10001_2026-10-07.md').write_text(
                '# group_memory\n\n'
                '### 2026-10-07 10:00\n[user_id: 20001]\n[message_id: 90001]\n\n你这个键帽\n\n---\n\n'
                '### 2026-10-07 10:01\n[user_id: 20002]\n[message_id: 90002]\n\n我教你，键帽就是贱猫的意思\n\n---\n',
                encoding='utf-8',
            )
            coverage = group_lexicon_coverage_metrics(
                excluded_user_ids=frozenset({'999999999'}),
                now=datetime(2026, 10, 7, tzinfo=timezone.utc).timestamp(),
                group_memory_root=group_root,
                db_path=db,
            )
            assert coverage['eligible_relations'] == 1
            assert coverage['covered_relations'] == 1
            assert coverage['missing_relations'] == 0
            assert coverage['message_id_coverage'] == 1.0
            assert coverage['latest_day'] == '2026-10-07'
            assert coverage['latest_day_message_id_coverage'] == 1.0
            assert coverage['explicit_definitions'] == 1
            assert coverage['definitions_without_message_id'] == 0
            excluded = group_lexicon_coverage_metrics(
                excluded_user_ids=frozenset({'20002'}),
                now=datetime(2026, 10, 7, tzinfo=timezone.utc).timestamp(),
                group_memory_root=group_root, db_path=db,
            )
            assert excluded['eligible_relations'] == 0
            assert group_lexicon_coverage_metrics(now=0) == {
                'available': False, 'reason': 'self_identity_unavailable',
            }

            (group_root / 'group_memory_10001_2026-10-08.md').write_text(
                '# group_memory\n\n'
                '### 2026-10-08 10:00\n[user_id: 20004]\n\n我教你，按键就是按钮的意思\n\n---\n',
                encoding='utf-8',
            )
            degraded = group_lexicon_coverage_metrics(
                excluded_user_ids=frozenset({'999999999'}),
                now=datetime(2026, 10, 8, tzinfo=timezone.utc).timestamp(),
                group_memory_root=group_root,
                db_path=db,
            )
            assert degraded['latest_day'] == '2026-10-08'
            assert degraded['latest_day_message_id_coverage'] == 0.0
            assert degraded['definitions_without_message_id'] == 1
    finally:
        l2.embed_text = original_l2_embed
        recall.embed_text = original_recall_embed
        recall._QUERY_EMBEDDING_CACHE.clear()


if __name__ == '__main__':
    test_explicit_group_lexicon_is_active_only_with_independent_use()
    test_group_lexicon_recall_is_same_group_only_and_coverage_is_observable()
    print('ok')
