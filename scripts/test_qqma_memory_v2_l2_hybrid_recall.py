from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qq_agent_service.app.qqma_memory_v2 import build_l2_memory
from qq_agent_service.app.qqma_memory_v2.build_l2_memory import connect_l2
from qq_agent_service.app.qqma_memory_v2 import recall_l2_memory_hybrid as hybrid
from qq_agent_service.app.qqma_memory_v2.recall_l2_memory import recall_l2_memory

legacy_recall = importlib.import_module('qq_agent_service.app.qqma_memory_v2.recall_l2_memory')


def _unit_vector(kind: str) -> list[float]:
    if kind == 'work':
        return [1.0, 0.0, 0.0]
    if kind == 'deer':
        return [0.0, 1.0, 0.0]
    return [0.0, 0.0, 1.0]


def _fake_retrieval_embedding(text: str, *, task_type: str = 'query') -> list[float]:
    value = str(text or '').lower()
    if 'bosch' in value or 'kit' in value or '工作' in value or '硕士' in value:
        return _unit_vector('work')
    if '鹿' in value or 'deer' in value:
        return _unit_vector('deer')
    if '军火库' in value or 'elc' in value or '下架' in value or '商品' in value:
        return _unit_vector('other')
    return _unit_vector('other')


def _insert_l2(path: Path, *, item_id: str, user_id: str, group_id: str, scope: str, content: str) -> None:
    con = connect_l2(path)
    try:
        con.execute(
            '''
            INSERT INTO l2_items (
                id, content, subject_user_id, group_id, scope, confidence,
                source_type, source_ids_json, created_at, last_seen_at,
                quality_flags_json, embedding_json, source_hash, status
            )
            VALUES (?, ?, ?, ?, ?, 0.91, 'l2_summarizer', ?,
                    '2026-08-09T08:00:00+00:00', '2026-08-09T08:00:00+00:00',
                    ?, ?, ?, 'active')
            ''',
            (
                item_id,
                content,
                user_id,
                group_id,
                scope,
                json.dumps([f'msg-{item_id}'], ensure_ascii=False),
                json.dumps(['llm_summarizer'], ensure_ascii=False),
                json.dumps([0.0] * 384, ensure_ascii=False, separators=(',', ':')),
                f'hash-{item_id}',
            ),
        )
        con.commit()
    finally:
        con.close()


def test_hybrid_index_rebuild_and_scope_gate() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / 'l2.sqlite3'
        index_path = Path(tmp) / 'l2_hybrid.sqlite3'
        _insert_l2(
            db_path,
            item_id='work-u1',
            user_id='u1',
            group_id='g1',
            scope='private',
            content='LeonYellow 在 KIT 读硕士，毕业论文在 Bosch 进行。',
        )
        _insert_l2(
            db_path,
            item_id='deer-g2',
            user_id='u2',
            group_id='g2',
            scope='group',
            content='鹿管签到规则只适用于 g2 群。',
        )
        old_embed = hybrid.embed_retrieval_text
        try:
            hybrid.embed_retrieval_text = _fake_retrieval_embedding  # type: ignore[assignment]
            result = hybrid.rebuild_l2_hybrid_index(db_path=db_path, index_path=index_path)
            assert result['ok'] is True
            assert result['indexed_rows'] == 2
            assert result['vector_dimensions'] == 3
            status = hybrid.l2_hybrid_index_status(db_path=db_path, index_path=index_path)
            assert status['fresh'] is True
            work = hybrid.debug_recall_l2_memory_hybrid(
                user_id='u1',
                group_id='g1',
                query='Bosch 工作是什么',
                db_path=db_path,
                index_path=index_path,
                top_k=5,
                min_score=0.1,
            )
            assert work['returned_count'] == 1
            assert work['items'][0]['id'] == 'work-u1'
            isolated = hybrid.debug_recall_l2_memory_hybrid(
                user_id='u1',
                group_id='g1',
                query='鹿管签到',
                db_path=db_path,
                index_path=index_path,
                top_k=5,
                min_score=0.1,
            )
            assert all(item['id'] != 'deer-g2' for item in isolated['items'])
            con = connect_l2(db_path)
            try:
                con.execute("UPDATE l2_items SET content = '普通记录，不再包含工作地点。' WHERE id = 'work-u1'")
                con.execute("UPDATE l2_items SET content = 'Bosch 工作记录已迁移到这一行。' WHERE id = 'deer-g2'")
                con.commit()
            finally:
                con.close()
            assert hybrid.rebuild_l2_hybrid_index(db_path=db_path, index_path=index_path)['ok'] is True
            index_con = hybrid.sqlite3.connect(str(index_path))
            try:
                fts_rows = index_con.execute(
                    '''
                    SELECT l2_hybrid_items.id
                    FROM l2_hybrid_fts
                    JOIN l2_hybrid_items ON l2_hybrid_items.rowid = l2_hybrid_fts.rowid
                    WHERE l2_hybrid_fts MATCH '"bosch"'
                    '''
                ).fetchall()
                assert fts_rows == [('deer-g2',)]
            finally:
                index_con.close()
        finally:
            hybrid.embed_retrieval_text = old_embed  # type: ignore[assignment]


def test_hybrid_compare_is_debug_only_and_old_recall_stays_local() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / 'l2.sqlite3'
        index_path = Path(tmp) / 'l2_hybrid.sqlite3'
        _insert_l2(
            db_path,
            item_id='work-u1',
            user_id='u1',
            group_id='g1',
            scope='private',
            content='LeonYellow 在 KIT 读硕士，毕业论文在 Bosch 进行。',
        )
        old_embed = hybrid.embed_retrieval_text
        old_legacy_embed = legacy_recall.embed_text
        try:
            hybrid.embed_retrieval_text = _fake_retrieval_embedding  # type: ignore[assignment]
            legacy_recall.embed_text = _fake_retrieval_embedding  # type: ignore[assignment]
            assert hybrid.rebuild_l2_hybrid_index(db_path=db_path, index_path=index_path)['ok'] is True
            compare = hybrid.debug_compare_l2_recall(
                user_id='u1',
                group_id='g1',
                query='Bosch 工作是什么',
                db_path=db_path,
                index_path=index_path,
                top_k=3,
                min_score=0.0,
            )
            assert compare['mode'] == 'dual_debug'
            assert compare['new_debug']['backend'] == 'qqma_hybrid_v2'
            assert compare.get('observation') is None
            persisted = hybrid.debug_compare_l2_recall(
                user_id='u1',
                group_id='g1',
                query='Bosch 工作是什么',
                db_path=db_path,
                index_path=index_path,
                top_k=3,
                min_score=0.0,
                persist_observation=True,
            )
            assert persisted['observation']['persisted'] is True
            con = hybrid.sqlite3.connect(str(index_path))
            try:
                observation = con.execute(
                    '''
                    SELECT query_text, user_id, group_id, old_returned_count,
                           new_returned_count, new_index_status
                    FROM l2_dual_debug_observations
                    '''
                ).fetchone()
                assert observation == ('Bosch 工作是什么', 'u1', 'g1', 1, 1, 'fresh')
            finally:
                con.close()
            assert hybrid.rebuild_l2_hybrid_index(db_path=db_path, index_path=index_path)['ok'] is True
            con = hybrid.sqlite3.connect(str(index_path))
            try:
                assert con.execute('SELECT COUNT(*) FROM l2_dual_debug_observations').fetchone()[0] == 1
            finally:
                con.close()
            old_items = recall_l2_memory(user_id='u1', group_id='g1', query='Bosch 工作是什么', db_path=db_path, top_k=3, min_score=0.0)
            assert all(item['source'] == 'recall_l2_memory' for item in old_items)
            assert all(item.get('candidate_source') != 'mxbai_vector_plus_fts5_bm25' for item in old_items)
        finally:
            hybrid.embed_retrieval_text = old_embed  # type: ignore[assignment]
            legacy_recall.embed_text = old_legacy_embed  # type: ignore[assignment]


def test_hybrid_exact_fts_match_survives_recent_scope_candidate_cap() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / 'l2.sqlite3'
        index_path = Path(tmp) / 'l2_hybrid.sqlite3'
        _insert_l2(
            db_path,
            item_id='exact-old-work',
            user_id='u1',
            group_id='',
            scope='private',
            content='LeonYellow 在 KIT 读硕士，毕业论文在博世进行。',
        )
        for index in range(241):
            _insert_l2(
                db_path,
                item_id=f'newer-noise-{index:03d}',
                user_id='u1',
                group_id='',
                scope='private',
                content=f'无关的近期记录 {index}',
            )
        con = connect_l2(db_path)
        try:
            con.execute("UPDATE l2_items SET last_seen_at = '2026-08-01T00:00:00+00:00' WHERE id = 'exact-old-work'")
            con.execute("UPDATE l2_items SET last_seen_at = '2026-08-11T00:00:00+00:00' WHERE id LIKE 'newer-noise-%'")
            con.commit()
        finally:
            con.close()
        old_embed = hybrid.embed_retrieval_text
        try:
            hybrid.embed_retrieval_text = _fake_retrieval_embedding  # type: ignore[assignment]
            assert hybrid.rebuild_l2_hybrid_index(db_path=db_path, index_path=index_path)['ok'] is True
            result = hybrid.debug_recall_l2_memory_hybrid(
                user_id='u1',
                group_id='',
                query='KIT 硕士 博世 毕业论文',
                db_path=db_path,
                index_path=index_path,
                top_k=5,
                min_score=0.0,
            )
            assert 'exact-old-work' in [item['id'] for item in result['items']]
        finally:
            hybrid.embed_retrieval_text = old_embed  # type: ignore[assignment]


def test_hybrid_l2_recall_gate_blocks_low_signal_queries() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / 'l2.sqlite3'
        index_path = Path(tmp) / 'l2_hybrid.sqlite3'
        _insert_l2(
            db_path,
            item_id='arsenal-u1',
            user_id='u1',
            group_id='',
            scope='private',
            content='LeonYellow要求军火库下架这个商品，并一并下架防卫者、ELC集装箱系列、优选礼包、独家特供和必备礼包。',
        )
        _insert_l2(
            db_path,
            item_id='confirm-g1',
            user_id='u2',
            group_id='g1',
            scope='group',
            content='343282863确认2304184307主要是懒。',
        )
        _insert_l2(
            db_path,
            item_id='deer-g1',
            user_id='u2',
            group_id='g1',
            scope='group',
            content='鹿榜规则是签到后查看排行。',
        )
        old_embed = hybrid.embed_retrieval_text
        try:
            hybrid.embed_retrieval_text = _fake_retrieval_embedding  # type: ignore[assignment]
            assert hybrid.rebuild_l2_hybrid_index(db_path=db_path, index_path=index_path)['ok'] is True
            for query, user_id, group_id in (
                ('确认', 'u2', 'g1'),
                ('军火库', 'u1', ''),
                ('挑战道馆', 'u2', 'g1'),
                ('购买秘药', 'u2', 'g1'),
                ('使用秘药', 'u2', 'g1'),
                ('🦌', 'u2', 'g1'),
                ('鹿', 'u2', 'g1'),
                ('@Alyx', 'u2', 'g1'),
            ):
                result = hybrid.debug_recall_l2_memory_hybrid(
                    user_id=user_id,
                    group_id=group_id,
                    query=query,
                    db_path=db_path,
                    index_path=index_path,
                    top_k=5,
                    min_score=0.0,
                )
                assert result['returned_count'] == 0, query
                assert result['l2_recall_gate']['allowed'] is False, query
                assert result['reason'] == 'low_signal_no_anchor', query
        finally:
            hybrid.embed_retrieval_text = old_embed  # type: ignore[assignment]


def test_hybrid_l2_recall_gate_blocks_ambient_group_chat() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / 'l2.sqlite3'
        index_path = Path(tmp) / 'l2_hybrid.sqlite3'
        _insert_l2(
            db_path,
            item_id='normal-g1',
            user_id='u2',
            group_id='g1',
            scope='group',
            content='3281691075认为这很正常，没什么特别需要记录。',
        )
        old_embed = hybrid.embed_retrieval_text
        try:
            hybrid.embed_retrieval_text = _fake_retrieval_embedding  # type: ignore[assignment]
            assert hybrid.rebuild_l2_hybrid_index(db_path=db_path, index_path=index_path)['ok'] is True
            for query in (
                '你看我牛不',
                '等我一会儿',
                '这不很正常',
                '那没办法了',
                '难道是博士',
                '测试消息',
                '对决 @534612161',
                '决斗 @1558650100',
                '捕捉 @2093379654',
                '牛牛决斗 @343282863',
                '牛牛贴贴 @3281691075',
                '查战绩 @2272287492',
                '解绑账号 @3667897338',
                '帕佬币提现5',
                '@534612161',
                '@534612161 老登再爆点功勋',
                '@1558650100 哈哈哈，撸撸你的尾巴',
                '噢，原来是傲娇',
                'https://www.bilibili.com/video/BV11v3F6BEu2/',
                'T-34-85 逼裤脱离？',
            ):
                result = hybrid.debug_recall_l2_memory_hybrid(
                    user_id='u1',
                    group_id='g1',
                    query=query,
                    db_path=db_path,
                    index_path=index_path,
                    top_k=5,
                    min_score=0.0,
                )
                assert result['returned_count'] == 0, query
                assert result['l2_recall_gate']['allowed'] is False, query
        finally:
            hybrid.embed_retrieval_text = old_embed  # type: ignore[assignment]


def test_hybrid_prefers_strong_fts_anchor_over_vector_only_noise() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / 'l2.sqlite3'
        index_path = Path(tmp) / 'l2_hybrid.sqlite3'
        _insert_l2(
            db_path,
            item_id='noise-45t',
            user_id='u2',
            group_id='g1',
            scope='group',
            content='2782136328提到自己曾单车隔坡抽死一辆45t。',
        )
        _insert_l2(
            db_path,
            item_id='good-autoloader',
            user_id='u3',
            group_id='g1',
            scope='group',
            content='1282273575关注《坦克世界》弹夹车的分配机制，认为两边弹夹车数量会尽量相等。',
        )
        old_embed = hybrid.embed_retrieval_text
        try:
            hybrid.embed_retrieval_text = _fake_retrieval_embedding  # type: ignore[assignment]
            assert hybrid.rebuild_l2_hybrid_index(db_path=db_path, index_path=index_path)['ok'] is True
            result = hybrid.debug_recall_l2_memory_hybrid(
                user_id='u1',
                group_id='g1',
                query='之前看两辆45t我还以为弹夹车也行',
                db_path=db_path,
                index_path=index_path,
                top_k=5,
                min_score=0.0,
            )
            assert result['returned_count'] >= 1
            assert result['items'][0]['id'] == 'good-autoloader'
            assert result['items'][0]['fts_rank_score'] > 0.0
        finally:
            hybrid.embed_retrieval_text = old_embed  # type: ignore[assignment]


def test_hybrid_gate_allows_rich_question_with_strong_result_anchor() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / 'l2.sqlite3'
        index_path = Path(tmp) / 'l2_hybrid.sqlite3'
        _insert_l2(
            db_path,
            item_id='animalization-g1',
            user_id='u1',
            group_id='g1',
            scope='group',
            content='u1认为动物化词语不必然带贬义，反对先入为主把“猴子”理解成歧视。',
        )
        old_embed = hybrid.embed_retrieval_text
        try:
            hybrid.embed_retrieval_text = _fake_retrieval_embedding  # type: ignore[assignment]
            assert hybrid.rebuild_l2_hybrid_index(db_path=db_path, index_path=index_path)['ok'] is True
            result = hybrid.debug_recall_l2_memory_hybrid(
                user_id='u1',
                group_id='g1',
                query='你自己一口一个喵，别人喊你猫娘。同样是动物化，是猴子就可以，是猫就不行？',
                db_path=db_path,
                index_path=index_path,
                top_k=5,
                min_score=0.0,
            )
            assert result['l2_recall_gate']['allowed'] is True
            assert result['returned_count'] >= 1
            assert result['items'][0]['id'] == 'animalization-g1'
        finally:
            hybrid.embed_retrieval_text = old_embed  # type: ignore[assignment]


def test_hybrid_result_anchor_rejects_weak_overlap_only() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / 'l2.sqlite3'
        index_path = Path(tmp) / 'l2_hybrid.sqlite3'
        _insert_l2(
            db_path,
            item_id='normal-g1',
            user_id='u2',
            group_id='g1',
            scope='group',
            content='3281691075认为这很正常，没什么特别需要记录。',
        )
        old_embed = hybrid.embed_retrieval_text
        try:
            hybrid.embed_retrieval_text = _fake_retrieval_embedding  # type: ignore[assignment]
            assert hybrid.rebuild_l2_hybrid_index(db_path=db_path, index_path=index_path)['ok'] is True
            result = hybrid.debug_recall_l2_memory_hybrid(
                user_id='u1',
                group_id='g1',
                query='正常规则是什么',
                db_path=db_path,
                index_path=index_path,
                top_k=5,
                min_score=0.0,
            )
            assert result['l2_recall_gate']['allowed'] is True
            assert result['returned_count'] == 0
            assert result['dropped_reasons'].get('weak_anchor_drop', 0) >= 1
        finally:
            hybrid.embed_retrieval_text = old_embed  # type: ignore[assignment]


def test_hybrid_l2_recall_gate_keeps_anchored_positive_queries() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / 'l2.sqlite3'
        index_path = Path(tmp) / 'l2_hybrid.sqlite3'
        _insert_l2(
            db_path,
            item_id='arsenal-u1',
            user_id='u1',
            group_id='',
            scope='private',
            content='LeonYellow要求军火库下架这个商品，并一并下架防卫者、ELC集装箱系列、优选礼包、独家特供和必备礼包。',
        )
        _insert_l2(
            db_path,
            item_id='deer-g1',
            user_id='u2',
            group_id='g1',
            scope='group',
            content='鹿榜规则是签到后查看排行。',
        )
        _insert_l2(
            db_path,
            item_id='work-u1',
            user_id='u1',
            group_id='',
            scope='private',
            content='LeonYellow 在 KIT 读硕士，毕业论文在 Bosch 进行，平时会去上班。',
        )
        old_embed = hybrid.embed_retrieval_text
        try:
            hybrid.embed_retrieval_text = _fake_retrieval_embedding  # type: ignore[assignment]
            assert hybrid.rebuild_l2_hybrid_index(db_path=db_path, index_path=index_path)['ok'] is True
            arsenal = hybrid.debug_recall_l2_memory_hybrid(
                user_id='u1',
                group_id='',
                query='你还记得我上次军火库下架了哪些商品吗',
                db_path=db_path,
                index_path=index_path,
                top_k=5,
                min_score=0.0,
            )
            assert arsenal['l2_recall_gate']['allowed'] is True
            assert arsenal['returned_count'] >= 1
            assert arsenal['items'][0]['id'] == 'arsenal-u1'
            deer = hybrid.debug_recall_l2_memory_hybrid(
                user_id='u2',
                group_id='g1',
                query='鹿榜规则是什么',
                db_path=db_path,
                index_path=index_path,
                top_k=5,
                min_score=0.0,
            )
            assert deer['l2_recall_gate']['allowed'] is True
            assert deer['returned_count'] >= 1
            assert deer['items'][0]['id'] == 'deer-g1'
            work = hybrid.debug_recall_l2_memory_hybrid(
                user_id='u1',
                group_id='',
                query='明天又要上班了',
                db_path=db_path,
                index_path=index_path,
                top_k=5,
                min_score=0.0,
            )
            assert work['l2_recall_gate']['allowed'] is True
            assert work['returned_count'] >= 1
            assert work['items'][0]['id'] == 'work-u1'
        finally:
            hybrid.embed_retrieval_text = old_embed  # type: ignore[assignment]


def test_hybrid_subject_binding_is_scope_only_not_a_relevance_anchor() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / 'l2.sqlite3'
        index_path = Path(tmp) / 'l2_hybrid.sqlite3'
        _insert_l2(
            db_path,
            item_id='work-u1',
            user_id='u1',
            group_id='',
            scope='private',
            content='LeonYellow 在 KIT 读硕士最后一学期，毕业论文在 Bosch 进行。',
        )
        _insert_l2(
            db_path,
            item_id='preference-u1',
            user_id='u1',
            group_id='',
            scope='private',
            content='LeonYellow 喜欢简短直接的回复。',
        )
        query_plan = {
            'query': (
                '主人是做什么的 上班 工作 职业 岗位 专业 工资 打工 工作日 班表 '
                '休息 学历 背景 硕士 博士 毕业 论文 学校 大学 公司 实习 u1 leonyellow'
            ),
            'raw_text': '主人是做什么的',
            'intent_terms': [
                '上班', '工作', '职业', '岗位', '专业', '工资', '打工', '工作日',
                '班表', '休息', '学历', '背景', '硕士', '博士', '毕业', '论文',
                '学校', '大学', '公司', '实习',
            ],
            'expanded_terms': [
                '上班', '工作', '职业', '岗位', '专业', '工资', '打工', '工作日',
                '班表', '休息', '学历', '背景', '硕士', '博士', '毕业', '论文',
                '学校', '大学', '公司', '实习', 'u1', 'leonyellow',
            ],
            'resolved_subject_user_ids': ['u1'],
            'subject_identity_packets': [
                {'user_id': 'u1', 'names': ['LeonYellow'], 'bindings': [], 'facts': []},
            ],
        }
        old_embed = hybrid.embed_retrieval_text
        try:
            hybrid.embed_retrieval_text = _fake_retrieval_embedding  # type: ignore[assignment]
            assert hybrid.rebuild_l2_hybrid_index(db_path=db_path, index_path=index_path)['ok'] is True
            result = hybrid.debug_recall_l2_memory_hybrid(
                user_id='u1',
                group_id='',
                query=str(query_plan['query']),
                query_plan=query_plan,
                db_path=db_path,
                index_path=index_path,
                top_k=5,
                min_score=0.0,
            )
            assert result['returned_count'] == 1
            assert result['items'][0]['id'] == 'work-u1'
            schedule_plan = dict(query_plan)
            schedule_plan.update({
                'query': str(query_plan['query']).replace('主人是做什么的', '明天又要上班了'),
                'raw_text': '明天又要上班了',
                'resolved_subject_user_ids': [],
            })
            schedule = hybrid.debug_recall_l2_memory_hybrid(
                user_id='u1',
                group_id='',
                query=str(schedule_plan['query']),
                query_plan=schedule_plan,
                db_path=db_path,
                index_path=index_path,
                top_k=5,
                min_score=0.0,
            )
            assert schedule['returned_count'] == 1
            assert schedule['items'][0]['id'] == 'work-u1'
        finally:
            hybrid.embed_retrieval_text = old_embed  # type: ignore[assignment]


def test_l2_maintenance_refreshes_hybrid_derived_index() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / 'l2.sqlite3'
        index_path = hybrid.l2_hybrid_index_path(db_path)
        _insert_l2(
            db_path,
            item_id='work-u1',
            user_id='u1',
            group_id='g1',
            scope='private',
            content='LeonYellow 在 Bosch 工作。',
        )
        con = connect_l2(db_path)
        try:
            con.execute(
                "UPDATE l2_items SET source_ids_json = ? WHERE id = 'work-u1'",
                (json.dumps(['123456789'], ensure_ascii=False),),
            )
            con.commit()
        finally:
            con.close()
        old_embed = hybrid.embed_retrieval_text
        old_mode = os.environ.get('QQMA_L2_RECALL_BACKEND')
        try:
            os.environ['QQMA_L2_RECALL_BACKEND'] = 'dual_debug'
            hybrid.embed_retrieval_text = _fake_retrieval_embedding  # type: ignore[assignment]
            result = build_l2_memory.run_l2_dream_maintenance(db_path=db_path)
            assert result['l2_hybrid_index']['ok'] is True
            assert result['l2_hybrid_index']['fresh'] is True
            assert hybrid.l2_hybrid_index_status(db_path=db_path, index_path=index_path)['fresh'] is True
            _insert_l2(
                db_path,
                item_id='preference-u1',
                user_id='u1',
                group_id='g1',
                scope='private',
                content='用户明确表示长期不喜欢红色，并要求以后避免红色。',
            )
            con = connect_l2(db_path)
            try:
                con.execute(
                    "UPDATE l2_items SET source_ids_json = ? WHERE id = 'preference-u1'",
                    (json.dumps(['123456790'], ensure_ascii=False),),
                )
                con.commit()
            finally:
                con.close()
            calls = 0

            def counting_embed(text: str, *, task_type: str = 'query') -> list[float]:
                nonlocal calls
                calls += 1
                return _fake_retrieval_embedding(text, task_type=task_type)

            hybrid.embed_retrieval_text = counting_embed  # type: ignore[assignment]
            refreshed = build_l2_memory.run_l2_dream_maintenance(db_path=db_path)
            assert refreshed['l2_hybrid_index']['fresh'] is True
            assert refreshed['l2_hybrid_index']['reused_embeddings'] == 1
            assert calls == 1, 'only the new active L2 row should require a new hybrid embedding'
        finally:
            hybrid.embed_retrieval_text = old_embed  # type: ignore[assignment]
            if old_mode is None:
                os.environ.pop('QQMA_L2_RECALL_BACKEND', None)
            else:
                os.environ['QQMA_L2_RECALL_BACKEND'] = old_mode


def test_active_l2_build_refreshes_hybrid_derived_index() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / 'l2.sqlite3'
        source_turn = build_l2_memory.SourceTurn(
            timestamp='2026-08-13T20:00:00+00:00',
            user_id='u1',
            group_id='g1',
            message_id='123456789',
            source_type='group_memory',
            source_id='group_memory_g1.md',
            confidence=0.91,
            text='用户明确表示长期喜欢蓝色，并要求以后优先选择蓝色。',
        )
        old_iter = build_l2_memory._iter_source_turns
        old_embed_text = build_l2_memory.embed_text
        old_embed_hybrid = hybrid.embed_retrieval_text
        old_mode = os.environ.get('QQMA_L2_RECALL_BACKEND')
        try:
            os.environ['QQMA_L2_RECALL_BACKEND'] = 'dual_debug'
            build_l2_memory._iter_source_turns = lambda **_: iter([source_turn])  # type: ignore[assignment]
            build_l2_memory.embed_text = lambda _text: [0.0] * 384  # type: ignore[assignment]
            hybrid.embed_retrieval_text = _fake_retrieval_embedding  # type: ignore[assignment]
            result = build_l2_memory.build_l2_memory(
                db_path=db_path,
                replace_scope=False,
                extraction_mode=build_l2_memory.EXTRACTION_MODE_DETERMINISTIC,
                staging=False,
                max_source_files=1,
                max_items=1,
            )
            assert result['items_written'] == 1
            assert result['l2_hybrid_index']['ok'] is True
            assert result['l2_hybrid_index']['fresh'] is True
            assert hybrid.l2_hybrid_index_status(db_path=db_path)['fresh'] is True
        finally:
            build_l2_memory._iter_source_turns = old_iter  # type: ignore[assignment]
            build_l2_memory.embed_text = old_embed_text  # type: ignore[assignment]
            hybrid.embed_retrieval_text = old_embed_hybrid  # type: ignore[assignment]
            if old_mode is None:
                os.environ.pop('QQMA_L2_RECALL_BACKEND', None)
            else:
                os.environ['QQMA_L2_RECALL_BACKEND'] = old_mode


def main() -> None:
    test_hybrid_index_rebuild_and_scope_gate()
    test_hybrid_compare_is_debug_only_and_old_recall_stays_local()
    test_hybrid_exact_fts_match_survives_recent_scope_candidate_cap()
    test_hybrid_l2_recall_gate_blocks_low_signal_queries()
    test_hybrid_l2_recall_gate_blocks_ambient_group_chat()
    test_hybrid_prefers_strong_fts_anchor_over_vector_only_noise()
    test_hybrid_gate_allows_rich_question_with_strong_result_anchor()
    test_hybrid_result_anchor_rejects_weak_overlap_only()
    test_hybrid_l2_recall_gate_keeps_anchored_positive_queries()
    test_hybrid_subject_binding_is_scope_only_not_a_relevance_anchor()
    test_l2_maintenance_refreshes_hybrid_derived_index()
    test_active_l2_build_refreshes_hybrid_derived_index()
    print('ok')


if __name__ == '__main__':
    main()
