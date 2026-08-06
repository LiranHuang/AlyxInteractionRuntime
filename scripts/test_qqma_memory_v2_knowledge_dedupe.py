from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app.qqma_memory_v2 import recall_l3_user_profile as recall_module
from qq_agent_service.app.qqma_memory_v2.build_l2_memory import VECTOR_DIMENSIONS
from qq_agent_service.app.qqma_memory_v2.build_l3_user_profile import connect_l3_kg, rebuild_l3_kg


def test_knowledge_base_recall_dedupes_same_content_across_source_paths(tmp_path: Path) -> None:
    group_root = tmp_path / 'group_profile_v2'
    group_root.mkdir(parents=True)
    (group_root / '111840729.json').write_text(
        json.dumps(
            {
                'schema_version': 'qqma_memory_v2_group_profile_v1',
                'group_id': '111840729',
                'status': 'active',
                'confidence': 0.9,
                'rules': [],
                'atmosphere': [],
                'topics': [],
                'boundaries': [],
                'relationships': [],
                'stable_facts': [],
                'conflicts': [],
                'evidence': {'l2_item_ids': []},
            },
            ensure_ascii=False,
        ),
        encoding='utf-8',
    )
    kg_path = tmp_path / 'qqma_memory_v2_l3_kg.sqlite3'
    rebuild_l3_kg(kg_path=kg_path, user_root=tmp_path / 'users', group_root=group_root)
    con = connect_l3_kg(kg_path)
    try:
        for node_id, source_ref, source_path in [
            ('kbchunk_creed_cadre_a', 'kb:军团信条/铁血信条_五_干部.md#chunk1', '军团信条/铁血信条_五_干部.md'),
            ('kbchunk_creed_cadre_b', 'kb:规则制度/ironblood_library/铁血信条_五_干部.md#chunk1', '规则制度/ironblood_library/铁血信条_五_干部.md'),
        ]:
            con.execute(
                '''
                INSERT OR REPLACE INTO nodes (
                    id, node_type, name, subject_type, user_id, group_id, section, profile_item_id,
                    profile_path, text, confidence, status, updated_at, evidence_l2_json,
                    evidence_legacy_json, terms_json, aliases_json, properties_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)
                ''',
                (
                    node_id,
                    'knowledge_chunk',
                    '铁血信条(五) 干部',
                    'knowledge',
                    '',
                    '',
                    '',
                    '',
                    '',
                    '铁血信条(五) 干部 分团 干部权限移除与退休规则。',
                    0.82,
                    '2026-08-02T00:00:00+00:00',
                    '[]',
                    '[]',
                    json.dumps(['铁血信条', '干部', '分团', '权限', '退休规则'], ensure_ascii=False),
                    '[]',
                    json.dumps(
                        {
                            'source_kind': 'knowledge_base',
                            'source_ref': source_ref,
                            'source_path': source_path,
                            'source_hash': 'same-cadre-content-hash',
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
        con.commit()
    finally:
        con.close()

    old_embed_text = recall_module.embed_text
    try:
        recall_module.embed_text = lambda text: [0.0] * VECTOR_DIMENSIONS  # type: ignore[assignment]
        items = recall_module.recall_l3_group_profile(
            group_id='111840729',
            query='铁血信条 干部 分团 权限 退休规则',
            profile_root=group_root,
            kg_db_path=kg_path,
            top_k=6,
            min_score=0.0,
            prompt_budget_chars=1600,
        )
    finally:
        recall_module.embed_text = old_embed_text  # type: ignore[assignment]

    kb_items = [item for item in items if item.get('type') == 'kg_knowledge_base']
    assert len(kb_items) == 1
    assert kb_items[0]['source_hash'] == 'same-cadre-content-hash'
    assert '军团信条/铁血信条_五_干部.md#chunk1' in kb_items[0]['text']


def test_knowledge_base_recall_rejects_weak_addressed_agent_anchor(tmp_path: Path) -> None:
    group_root = tmp_path / 'group_profile_v2'
    group_root.mkdir(parents=True)
    (group_root / '111840729.json').write_text(
        json.dumps(
            {
                'schema_version': 'qqma_memory_v2_group_profile_v1',
                'group_id': '111840729',
                'status': 'active',
                'confidence': 0.9,
                'rules': [],
                'atmosphere': [],
                'topics': [],
                'boundaries': [],
                'relationships': [],
                'stable_facts': [],
                'conflicts': [],
                'evidence': {'l2_item_ids': []},
            },
            ensure_ascii=False,
        ),
        encoding='utf-8',
    )
    kg_path = tmp_path / 'qqma_memory_v2_l3_kg.sqlite3'
    rebuild_l3_kg(kg_path=kg_path, user_root=tmp_path / 'users', group_root=group_root)
    con = connect_l3_kg(kg_path)
    try:
        con.execute(
            '''
            INSERT OR REPLACE INTO nodes (
                id, node_type, name, subject_type, user_id, group_id, section, profile_item_id,
                profile_path, text, confidence, status, updated_at, evidence_l2_json,
                evidence_legacy_json, terms_json, aliases_json, properties_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)
            ''',
            (
                'kbchunk_alyx_lore',
                'knowledge_chunk',
                '数据机仆Alyx的再启',
                'knowledge',
                '',
                '',
                '',
                '',
                '',
                '数据机仆Alyx重新上线，能够接受团友呼唤，进行问答、闲谈与知识检索。',
                0.82,
                '2026-08-02T00:00:00+00:00',
                '[]',
                '[]',
                json.dumps(['Alyx', '知识检索', '问答', '闲谈'], ensure_ascii=False),
                '[]',
                json.dumps(
                    {
                        'source_kind': 'knowledge_base',
                        'source_ref': 'kb:军团编年史/铁血编年史.md#chunk85',
                        'source_path': '军团编年史/铁血编年史.md',
                        'source_hash': 'alyx-lore-hash',
                    },
                    ensure_ascii=False,
                ),
            ),
        )
        con.commit()
    finally:
        con.close()

    old_embed_text = recall_module.embed_text
    try:
        recall_module.embed_text = lambda text: [0.0] * VECTOR_DIMENSIONS  # type: ignore[assignment]
        weak_anchor_items = recall_module.recall_l3_group_profile(
            group_id='111840729',
            query='@Alyx 你抓一下周报相册的album_id，然后把这周和上周的周报长图上传进去',
            profile_root=group_root,
            kg_db_path=kg_path,
            top_k=6,
            min_score=0.0,
            prompt_budget_chars=1600,
        )
        specific_items = recall_module.recall_l3_group_profile(
            group_id='111840729',
            query='Alyx 知识检索 问答',
            profile_root=group_root,
            kg_db_path=kg_path,
            top_k=6,
            min_score=0.0,
            prompt_budget_chars=1600,
        )
    finally:
        recall_module.embed_text = old_embed_text  # type: ignore[assignment]

    assert not any(item.get('source_hash') == 'alyx-lore-hash' for item in weak_anchor_items)
    assert any(item.get('source_hash') == 'alyx-lore-hash' for item in specific_items)


def test_knowledge_base_recall_does_not_use_group_profile_expansion_terms(tmp_path: Path) -> None:
    group_root = tmp_path / 'group_profile_v2'
    group_root.mkdir(parents=True)
    (group_root / '1072756612.json').write_text(
        json.dumps(
            {
                'schema_version': 'qqma_memory_v2_group_profile_v1',
                'group_id': '1072756612',
                'status': 'active',
                'confidence': 0.9,
                'rules': [],
                'atmosphere': [],
                'topics': [],
                'boundaries': [],
                'relationships': [],
                'stable_facts': [],
                'conflicts': [],
                'evidence': {'l2_item_ids': []},
            },
            ensure_ascii=False,
        ),
        encoding='utf-8',
    )
    kg_path = tmp_path / 'qqma_memory_v2_l3_kg.sqlite3'
    rebuild_l3_kg(kg_path=kg_path, user_root=tmp_path / 'users', group_root=group_root)
    con = connect_l3_kg(kg_path)
    try:
        con.execute(
            '''
            INSERT OR REPLACE INTO nodes (
                id, node_type, name, subject_type, user_id, group_id, section, profile_item_id,
                profile_path, text, confidence, status, updated_at, evidence_l2_json,
                evidence_legacy_json, terms_json, aliases_json, properties_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)
            ''',
            (
                'entity_group_alyx',
                'entity',
                'alyx',
                'group',
                '',
                '1072756612',
                '',
                '',
                '',
                'alyx',
                0.9,
                '2026-08-06T00:00:00+00:00',
                '[]',
                '[]',
                json.dumps(['alyx'], ensure_ascii=False),
                '[]',
                '{}',
            ),
        )
        con.execute(
            '''
            INSERT OR REPLACE INTO nodes (
                id, node_type, name, subject_type, user_id, group_id, section, profile_item_id,
                profile_path, text, confidence, status, updated_at, evidence_l2_json,
                evidence_legacy_json, terms_json, aliases_json, properties_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)
            ''',
            (
                'profile_item_group_alyx_sticker',
                'profile_item',
                'Alyx表情贴图规则',
                'group',
                '',
                '1072756612',
                'rules',
                'l3_group_alyx_sticker',
                '',
                '高能发言点评要配多张不同情绪的 Alyx 表情贴图，并嵌入点评内容里。',
                0.93,
                '2026-08-06T00:00:00+00:00',
                json.dumps(['l2_group_alyx_sticker'], ensure_ascii=False),
                '[]',
                json.dumps(['Alyx', '不同', '内容', '表情贴图'], ensure_ascii=False),
                '[]',
                '{}',
            ),
        )
        con.execute(
            '''
            INSERT OR REPLACE INTO edges (
                id, source_id, target_id, edge_type, weight, evidence_l2_json, confidence, properties_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (
                'edge_group_alyx_profile_item',
                'entity_group_alyx',
                'profile_item_group_alyx_sticker',
                'entity_mentions_profile_item',
                1.0,
                '[]',
                0.9,
                '{}',
            ),
        )
        con.execute(
            '''
            INSERT OR REPLACE INTO nodes (
                id, node_type, name, subject_type, user_id, group_id, section, profile_item_id,
                profile_path, text, confidence, status, updated_at, evidence_l2_json,
                evidence_legacy_json, terms_json, aliases_json, properties_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)
            ''',
            (
                'kbchunk_generic_overlap',
                'knowledge_chunk',
                '泛重合知识库片段',
                'knowledge',
                '',
                '',
                '',
                '',
                '',
                '这段知识库内容描述了不同阶段的活动奖励。',
                0.82,
                '2026-08-06T00:00:00+00:00',
                '[]',
                '[]',
                json.dumps(['不同', '内容', '活动奖励'], ensure_ascii=False),
                '[]',
                json.dumps(
                    {
                        'source_kind': 'knowledge_base',
                        'source_ref': 'kb:测试/泛重合.md#chunk0',
                        'source_path': '测试/泛重合.md',
                        'source_hash': 'generic-overlap-hash',
                    },
                    ensure_ascii=False,
                ),
            ),
        )
        con.commit()
    finally:
        con.close()

    old_embed_text = recall_module.embed_text
    try:
        recall_module.embed_text = lambda text: [0.0] * VECTOR_DIMENSIONS  # type: ignore[assignment]
        items = recall_module.recall_l3_group_profile(
            group_id='1072756612',
            query='@Alyx 修好没有 alyx 修好 好没 没有',
            profile_root=group_root,
            kg_db_path=kg_path,
            top_k=6,
            min_score=0.0,
            prompt_budget_chars=1600,
        )
        long_glue_query_items = recall_module.recall_l3_group_profile(
            group_id='1072756612',
            query='@Alyx 我问的是你在1118群session的回复为什么没有像在这个session中查我的帕佬都有谁 alyx 1118 session 我问 问的 的是 是你 你在 的回 回复 复为 为什 什么 么没 没有 有像 像在 在这 这个 中查 查我 我的 的帕 帕佬 佬都 都有 有谁',
            profile_root=group_root,
            kg_db_path=kg_path,
            top_k=6,
            min_score=0.0,
            prompt_budget_chars=1600,
        )
    finally:
        recall_module.embed_text = old_embed_text  # type: ignore[assignment]

    assert not any(item.get('source_hash') == 'generic-overlap-hash' for item in items)
    assert not any(item.get('source_hash') == 'generic-overlap-hash' for item in long_glue_query_items)
    assert not any(item.get('id') == 'profile_item_group_alyx_sticker' for item in long_glue_query_items)


def test_l2_seed_expansion_does_not_promote_subject_ids_as_profile_terms() -> None:
    expansion = recall_module._l2_seed_expansion([  # type: ignore[attr-defined]
        {
            'id': 'l2_palou_preference',
            'content': '534612161 持续追问口袋帕佬的训练家判定、名单和最强训练家。',
        },
    ])

    assert '534612161' not in expansion.get('terms', [])
    assert '帕佬' in expansion.get('terms', [])
