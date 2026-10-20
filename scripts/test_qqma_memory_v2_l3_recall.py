from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app.qqma_memory_v2 import assemble_qqma_memory_prompt as assembler
from qq_agent_service.app.qqma_memory_v2.assemble_qqma_memory_prompt import build_memory_recall_query
from qq_agent_service.app.qqma_memory_v2.build_l3_user_profile import connect_l3_kg, rebuild_l3_kg
from qq_agent_service.app.qqma_memory_v2.recall_l3_user_profile import recall_l3_group_profile, recall_l3_user_profile


def _write_profile(root: Path, user_id: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / f'{user_id}.json').write_text(
        json.dumps(
            {
                'schema_version': 'qqma_memory_v2_user_profile_v1',
                'user_id': user_id,
                'status': 'active',
                'confidence': 0.9,
                'identity': [
                    {'id': 'l3_identity', 'type': 'identity', 'text': '常用称呼为 LeonYellow。', 'confidence': 0.86, 'status': 'active', 'evidence_l2_ids': ['l2_identity']},
                    {'id': 'l3_legacy_identity', 'type': 'identity', 'text': 'legacy 旧身份条目不应进入长期记忆 prompt。', 'confidence': 0.99, 'status': 'active', 'evidence_legacy_ids': ['legacy_a'], 'migration_source': 'legacy_user_profile'},
                ],
                'preferences': [
                    {'id': 'l3_pref', 'type': 'preferences', 'text': '偏好先行动修复再报告。', 'confidence': 0.92, 'status': 'active', 'evidence_l2_ids': ['l2_a']},
                    {'id': 'l3_no_evidence', 'type': 'preferences', 'text': '没有证据的条目不能召回。', 'confidence': 0.99, 'status': 'active'},
                ],
                'boundaries': [
                    {'id': 'l3_boundary', 'type': 'boundaries', 'text': '不喜欢 patch-on-patch 和 fallback 兜底。', 'confidence': 0.93, 'status': 'active', 'evidence_l2_ids': ['l2_boundary']}
                ],
                'relationships': [
                    {'id': 'l3_alyx_relation', 'type': 'relationships', 'text': '与 Alyx 有长期主人式亲密关系定位。', 'confidence': 0.91, 'status': 'active', 'evidence_l2_ids': ['l2_relation']},
                    {'id': 'l3_legacy_assistant_reply', 'type': 'relationships', 'text': '不是固定贴标签那种啦喵～Alyx 更看重相处感觉和信任。', 'confidence': 0.9, 'status': 'active', 'evidence_legacy_ids': ['legacy_reply'], 'migration_source': 'legacy_user_profile'},
                    {'id': 'l3_legacy_affinity_delta', 'type': 'relationships', 'text': 'Alyx 与该用户发生关系变化：事件 affection_expression；原因 friendly_affection_from_member；信任 +1；好感后 47；信任后 48', 'confidence': 0.65, 'status': 'active', 'evidence_legacy_ids': ['legacy_affinity'], 'migration_source': 'legacy_user_profile'},
                ],
                'stable_facts': [
                    {'id': 'l3_fact', 'type': 'stable_facts', 'text': '长期关注 QQMA 记忆系统一致性。', 'confidence': 0.9, 'status': 'active', 'evidence_l2_ids': ['l2_b']},
                    {'id': 'l3_work', 'type': 'stable_facts', 'text': '工作/职业背景：有 Bosch 博世毕业设计和德国 KIT 机械硕士背景。', 'confidence': 0.92, 'status': 'active', 'evidence_l2_ids': ['l2_work']},
                    {'id': 'l3_bridge', 'type': 'stable_facts', 'text': 'AlphaFlux 项目要求先保持架构边界再扩展能力。', 'confidence': 0.91, 'status': 'active', 'evidence_l2_ids': ['l2_seed']},
                ],
                'conflicts': [],
                'evidence': {'l2_item_ids': ['l2_a', 'l2_b', 'l2_identity', 'l2_boundary', 'l2_work'], 'legacy_profile_ids': ['legacy_a', 'legacy_b']},
                'entity_index': {
                    'schema_version': 'qqma_l3_entity_index_v1',
                    'source': 'profile_items_and_l2_evidence',
                    'subject_type': 'user',
                    'nodes': [
                        {'id': 'ent_alphaflux', 'type': 'entity', 'name': 'alphaflux', 'aliases': ['架构边界'], 'sections': ['stable_facts'], 'profile_item_ids': ['l3_bridge'], 'evidence_l2_ids': ['l2_seed']}
                    ],
                    'edges': [{'id': 'ent_alphaflux->l3_bridge', 'source': 'ent_alphaflux', 'target': 'l3_bridge', 'type': 'entity_mentions_profile_item'}],
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding='utf-8',
    )


def _write_group_profile(root: Path, group_id: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / f'{group_id}.json').write_text(
        json.dumps(
            {
                'schema_version': 'qqma_memory_v2_group_profile_v1',
                'group_id': group_id,
                'status': 'active',
                'confidence': 0.88,
                'rules': [
                    {'id': 'l3g_rule', 'type': 'rules', 'text': '群内记忆系统升级不新增实体。', 'confidence': 0.88, 'status': 'active', 'evidence_l2_ids': ['l2_g_a'], 'subject_user_ids': ['534612161']}
                ],
                'atmosphere': [
                    {'id': 'l3g_atmo', 'type': 'atmosphere', 'text': '群内阶段报告偏好短直接。', 'confidence': 0.86, 'status': 'active', 'evidence_l2_ids': ['l2_g_b']}
                ],
                'topics': [],
                'boundaries': [],
                'relationships': [],
                'stable_facts': [
                    {'id': 'l3g_no_evidence', 'type': 'stable_facts', 'text': '无证据群画像不能召回。', 'confidence': 0.99, 'status': 'active'}
                ],
                'conflicts': [],
                'evidence': {'l2_item_ids': ['l2_g_a', 'l2_g_b']},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding='utf-8',
    )


def test_cross_user_l3_recall_keeps_owner_binding(tmp_path: Path, monkeypatch) -> None:
    recalled_user_id = '534612161'
    current_user_id = '11111'
    monkeypatch.setattr(
        'qq_agent_service.app.qqma_memory_v2.recall_l3_user_profile.embed_text',
        lambda _value: [1.0],
    )
    monkeypatch.setattr(
        'qq_agent_service.app.qqma_memory_v2.recall_l3_user_profile.embed_texts',
        lambda values: [[1.0] for _value in values],
    )
    _write_profile(tmp_path, recalled_user_id)
    items = recall_l3_user_profile(
        user_id=recalled_user_id,
        query='偏好先行动修复再报告',
        profile_root=tmp_path,
        top_k=2,
        min_score=0.0,
    )
    assert items
    assert all(item.get('subject_type') == 'user' for item in items)
    assert all(item.get('subject_user_id') == recalled_user_id for item in items)

    packet = assembler.assemble_front_prompt(
        user_id=current_user_id,
        group_id='1072756612',
        current_text=f'@{recalled_user_id} 你之前说过什么',
        l1_packet={'prompt_messages': []},
        recalled_l2=[],
        recalled_l3=items,
        use_llm_query_rewrite=False,
    )
    assert packet['l3_subject_user_ids'] == [recalled_user_id]
    long_term_section = packet['prompt_text'].split('【长期记忆】', 1)[1]
    assert recalled_user_id in long_term_section
    assert f'subject_user_id={current_user_id}' not in long_term_section


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        group_root = root / 'group_profile_v2'
        kg_path = root / 'qqma_memory_v2_l3_kg.sqlite3'
        _write_profile(root, '534612161')
        _write_group_profile(group_root, '1072756612')
        kg_result = rebuild_l3_kg(kg_path=kg_path, user_root=root, group_root=group_root)
        assert kg_result['ok'] is True
        assert kg_result['nodes'] > 0 and kg_result['edges'] > 0
        kg_con = connect_l3_kg(kg_path)
        try:
            seed_entity = kg_con.execute(
                "SELECT id FROM nodes WHERE node_type = 'entity' AND name = 'alphaflux' LIMIT 1"
            ).fetchone()
            assert seed_entity is not None
            kg_con.execute(
                '''
                INSERT OR REPLACE INTO nodes (
                    id, node_type, name, subject_type, user_id, group_id, section, profile_item_id,
                    profile_path, text, confidence, status, updated_at, evidence_l2_json,
                    evidence_legacy_json, terms_json, aliases_json, properties_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)
                ''',
                (
                    'kg_concept_bfs_path',
                    'Concept',
                    '路径展开',
                    'user',
                    '534612161',
                    '',
                    '',
                    '',
                    '',
                    'AlphaFlux KG 路径展开能力',
                    0.88,
                    '2026-08-02T00:00:00+00:00',
                    json.dumps(['l2_seed'], ensure_ascii=False),
                    '[]',
                    json.dumps(['路径展开'], ensure_ascii=False),
                    '[]',
                    '{}',
                ),
            )
            kg_con.execute(
                '''
                INSERT OR REPLACE INTO nodes (
                    id, node_type, name, subject_type, user_id, group_id, section, profile_item_id,
                    profile_path, text, confidence, status, updated_at, evidence_l2_json,
                    evidence_legacy_json, terms_json, aliases_json, properties_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)
                ''',
                (
                    'kg_goal_bfs_path',
                    'Goal',
                    '受限 BFS',
                    'user',
                    '534612161',
                    '',
                    '',
                    '',
                    '',
                    '后续目标是实现带 depth、timeout、max nodes 和 max edges 的受限 BFS。',
                    0.9,
                    '2026-08-02T00:00:00+00:00',
                    json.dumps(['l2_seed'], ensure_ascii=False),
                    '[]',
                    json.dumps(['受限 bfs'], ensure_ascii=False),
                    '[]',
                    '{}',
                ),
            )
            kg_con.execute(
                "INSERT OR REPLACE INTO edges(id, source_id, target_id, edge_type, weight, evidence_l2_json, confidence, properties_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ('edge_seed_to_concept', seed_entity['id'], 'kg_concept_bfs_path', 'RELATED_TO', 0.9, json.dumps(['l2_seed']), 0.9, '{}'),
            )
            kg_con.execute(
                "INSERT OR REPLACE INTO edges(id, source_id, target_id, edge_type, weight, evidence_l2_json, confidence, properties_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ('edge_concept_to_goal', 'kg_concept_bfs_path', 'kg_goal_bfs_path', 'LEADS_TO', 0.9, json.dumps(['l2_seed']), 0.9, '{}'),
            )
            kg_con.commit()
        finally:
            kg_con.close()
        items = recall_l3_user_profile(
            user_id='534612161',
            query='记忆系统要干净直接修复，不要 fallback',
            profile_root=root,
            top_k=6,
            min_score=0.0,
        )
        texts = [item['text'] for item in items]
        assert any('fallback' in text for text in texts), 'L3 recall should return relevant boundary/profile entries'
        assert all(item.get('profile_user_id') == '534612161' for item in items), 'L3 recall must stay on current user profile'
        assert all(item.get('subject_type') == 'user' for item in items), 'user-profile L3 recall must declare user ownership'
        assert all(item.get('subject_user_id') == '534612161' for item in items), 'every recalled L3 item must bind its owning user'
        assert all(item.get('evidence_l2_ids') for item in items), 'prompt-facing L3 recall must require current L2 evidence'
        assert all('evidence_legacy_ids' not in item for item in items), 'prompt-facing L3 recall must not expose legacy evidence path'
        assert not any('没有证据' in text for text in texts), 'L3 recall must reject unevidenced profile items'
        assert not any('legacy' in text.lower() or '好感后 47' in text or '不是固定贴标签' in text for text in texts), 'legacy profile migration rows must not be prompt-facing L3'

        work_query = build_memory_recall_query(user_id='534612161', current_text='明天又要上班了', profile_root=root)
        work_items = recall_l3_user_profile(
            user_id='534612161',
            query=work_query,
            profile_root=root,
            top_k=4,
        )
        work_texts = [item['text'] for item in work_items]
        assert any('Bosch' in text and 'KIT' in text for text in work_texts), 'l2_query_rewrite should connect work intent to user background terms'
        natural_work_query = build_memory_recall_query(user_id='534612161', current_text='主人是做什么的', profile_root=root)
        assert '工作' in natural_work_query and '职业' in natural_work_query and '背景' in natural_work_query, 'natural 做什么 question should map to work/background recall terms'
        natural_work_items = recall_l3_user_profile(
            user_id='534612161',
            query=natural_work_query,
            profile_root=root,
            top_k=4,
        )
        assert any('Bosch' in item['text'] and 'KIT' in item['text'] for item in natural_work_items), 'natural 做什么 question should recall work background'
        identity_speaker = {
            'user_id': '534612161',
            'display_name': 'Leon Display',
            'card': 'M团 LeonYellow',
            'nickname': 'LeonYellow',
            'roles': ['system master'],
            'wotb_binding': {'nickname': 'LeonYellow', 'server': 'ASIA', 'account_id': 'wotb_534'},
        }
        identity_plan = assembler.build_memory_recall_query_plan(
            user_id='534612161',
            current_text='我是谁',
            profile_root=root,
            current_speaker=identity_speaker,
        )
        assert identity_plan['subject_identity_rewrite'] is True
        identity_packets = identity_plan['subject_identity_packets']
        assert identity_packets and identity_packets[0]['user_id'] == '534612161'
        assert any('LeonYellow' in name for name in identity_packets[0]['names']), 'current speaker names should feed identity packet'
        assert '534612161' in identity_plan['query'] and 'leonyellow' in identity_plan['query'].lower(), 'identity packet should bridge self query to stable user identity'
        identity_items = recall_l3_user_profile(
            user_id='534612161',
            query=identity_plan['query'],
            profile_root=root,
            top_k=8,
            min_score=0.0,
        )
        assert any(item['id'] == 'l3_identity' for item in identity_items), 'self identity query should recall identity profile via subject identity packet'
        casual_plan = assembler.build_memory_recall_query_plan(
            user_id='534612161',
            current_text='我想吃饭',
            profile_root=root,
            current_speaker=identity_speaker,
        )
        assert casual_plan['subject_identity_rewrite'] is False
        assert casual_plan['subject_identity_packets'], 'identity packet should be available for any resolved current subject'
        assert 'LeonYellow' not in casual_plan['query'] and '534612161' not in casual_plan['query'], 'ordinary self chatter must not import identity recall terms'
        casual_llm_plan = assembler.build_memory_recall_query_plan(
            user_id='534612161',
            current_text='我想吃饭',
            profile_root=root,
            current_speaker=identity_speaker,
            use_llm_query_rewrite=True,
        )
        assert casual_llm_plan['llm_query_rewrite']['selected'] is False, 'ordinary short self chatter must not trigger LLM recall-query rewrite'
        assert casual_llm_plan['llm_query_rewrite'].get('skip_reason') == 'deterministic_confident'
        casual_prompt = assembler._llm_query_rewrite_prompt(casual_plan, l1_packet=None)
        assert '"identities"' in casual_prompt and 'LeonYellow' in casual_prompt, 'LLM rewrite should still know which subject ordinary current-user questions refer to'
        assert 'system master' not in casual_prompt.lower(), 'runtime role/permission labels must not become rewrite identity bindings'
        addressed_plan = assembler.build_memory_recall_query_plan(
            user_id='534612161',
            current_text='我喜欢你',
            profile_root=root,
            current_speaker=identity_speaker,
        )
        assert addressed_plan['subject_identity_rewrite'] is False
        assert addressed_plan['addressed_agent_identity_packet']['names'][0] == 'Alyx'
        assert addressed_plan['addressed_agent_identity_rewrite'] is True
        assert 'alyx' in addressed_plan['query'].lower() and '亲密' in addressed_plan['query'] and '亲密表达' in addressed_plan['query']
        addressed_items = recall_l3_user_profile(
            user_id='534612161',
            query=addressed_plan['query'],
            profile_root=root,
            top_k=4,
            min_score=0.0,
        )
        assert any(item['id'] == 'l3_alyx_relation' for item in addressed_items), 'second-person relation query should recall Alyx relationship profile via addressed-agent packet'
        addressed_casual_plan = assembler.build_memory_recall_query_plan(
            user_id='534612161',
            current_text='你知道今天周几吗',
            profile_root=root,
            current_speaker=identity_speaker,
        )
        assert addressed_casual_plan['addressed_agent_identity_packet'], 'addressee packet should be available when second-person refers to Alyx'
        assert addressed_casual_plan['addressed_agent_identity_rewrite'] is False
        assert 'alyx' not in addressed_casual_plan['query'].lower() and '亲密' not in addressed_casual_plan['query'], 'ordinary second-person chatter must not import addressee relation terms'
        addressed_casual_llm_plan = assembler.build_memory_recall_query_plan(
            user_id='534612161',
            current_text='你知道今天周几吗',
            profile_root=root,
            current_speaker=identity_speaker,
            use_llm_query_rewrite=True,
        )
        assert addressed_casual_llm_plan['llm_query_rewrite']['selected'] is False, 'ordinary addressee chatter must not trigger LLM recall-query rewrite'
        addressed_prompt = assembler._llm_query_rewrite_prompt(addressed_casual_plan, l1_packet=None)
        assert '"addressee"' in addressed_prompt and 'Alyx' in addressed_prompt, 'LLM rewrite should receive compact addressed-agent packet'

        private_l1 = {
            'prompt_messages': [
                {'role': 'user', 'text': '明天周五后又可以休息啦'},
                {'role': 'assistant', 'text': '明天就是周五，熬过一天就能休息啦'},
                {'role': 'user', 'text': '你又不知道主人上什么班'},
            ],
        }
        continuation_query = build_memory_recall_query(
            user_id='534612161',
            current_text='好累啊宝宝，明天还有一天',
            l1_packet=private_l1,
            profile_root=root,
        )
        assert '工作' in continuation_query and '职业' in continuation_query, 'rewrite should bridge selected L1 context through concept clusters'
        raw_only_l1 = {
            'user_recent_context': [
                {'role': 'user', 'text': '你又不知道主人上什么班'},
            ],
            'l1_segments': {
                'inject_messages': [
                    {'role': 'user', 'text': '旧 FIFO 工作上下文不应桥接 recall query'},
                ],
            },
        }
        raw_only_query = build_memory_recall_query(
            user_id='534612161',
            current_text='好累啊宝宝，明天还有一天',
            l1_packet=raw_only_l1,
            profile_root=root,
        )
        assert '职业' not in raw_only_query and '岗位' not in raw_only_query, 'raw L1/fifo fallback must not bridge recall query'
        assert '旧 FIFO 工作上下文' not in raw_only_query
        continuation_items = recall_l3_user_profile(
            user_id='534612161',
            query=continuation_query,
            profile_root=root,
            top_k=4,
        )
        assert any('Bosch' in item['text'] and 'KIT' in item['text'] for item in continuation_items), 'concept-bridged rewrite should recall work background'
        rule_query = build_memory_recall_query(
            user_id='534612161',
            current_text='机器人主动触发回复需要什么',
            l1_packet=private_l1,
            profile_root=root,
        )
        assert 'bosch' not in rule_query and 'kit' not in rule_query, 'unrelated concepts must not inherit work context'
        linked_l3_items = recall_l3_user_profile(
            user_id='534612161',
            query='继续处理这个',
            profile_root=root,
            top_k=4,
            min_score=0.0,
            seed_l2_items=[{'id': 'l2_seed', 'content': 'AlphaFlux 架构边界'}],
        )
        assert any(item['id'] == 'l3_bridge' for item in linked_l3_items), 'L3 recall should expand from L2-linked evidence/entity seeds'
        assert any(item.get('recall_path') in {'l2_linked_profile', 'l2_entity_expansion'} for item in linked_l3_items), 'L3 debug path should expose L2-to-L3 expansion'
        kg_l3_items = recall_l3_user_profile(
            user_id='534612161',
            query='alphaflux',
            profile_root=root,
            kg_db_path=kg_path,
            top_k=4,
            min_score=0.0,
        )
        assert any(item['id'] == 'l3_bridge' for item in kg_l3_items), 'SQLite KG entity lookup should expand to linked profile item'
        assert any(item.get('recall_path') == 'sqlite_kg_profile_expansion' for item in kg_l3_items), 'SQLite KG expansion should be visible in recall_path'
        bfs_items = recall_l3_user_profile(
            user_id='534612161',
            query='alphaflux',
            profile_root=root,
            kg_db_path=kg_path,
            top_k=8,
            min_score=0.0,
            prompt_budget_chars=1600,
        )
        assert any(item['id'] == 'kg_goal_bfs_path' for item in bfs_items), 'SQLite KG recall should include bounded BFS graph nodes beyond one-hop entity links'
        bfs_goal = next(item for item in bfs_items if item['id'] == 'kg_goal_bfs_path')
        assert bfs_goal['recall_path'] == 'sqlite_kg_bounded_bfs'
        assert bfs_goal['kg_bfs']['depth'] == 2
        assert bfs_goal['kg_bfs']['nodes_seen'] <= 48 and bfs_goal['kg_bfs']['edges_seen'] <= 96

        default_plan = assembler.build_memory_recall_query_plan(user_id='534612161', current_text='主人最近忙什么', profile_root=root)
        assert default_plan['rewrite_backend'] == 'deterministic', 'LLM query rewrite should be switch-controlled and off by default in tests'
        assert default_plan['llm_query_rewrite']['enabled'] is False
        assert default_plan['llm_query_rewrite']['ok'] is None
        light_prompt = assembler._llm_query_rewrite_prompt(default_plan, l1_packet=private_l1)
        assert 'deterministic_plan' not in light_prompt
        assert light_prompt.count('JSON only') == 1
        assert '"identities"' in light_prompt and 'LeonYellow' in light_prompt, 'LLM rewrite prompt should receive compact subject identity packet when identity/profile rewrite is active'
        assert len(light_prompt) < 1400, 'LLM query rewrite prompt should stay lightweight'
        orig_call = assembler._call_llm_query_rewrite
        orig_pin = assembler._pin_llm_query_rewrite_session_model
        try:
            assembler._pin_llm_query_rewrite_session_model = lambda: True  # type: ignore[assignment]
            assembler._call_llm_query_rewrite = lambda prompt, *, timeout_seconds: json.dumps({  # type: ignore[assignment]
                'semantic_query': '主人 LeonYellow 最近的工作 项目 机械 背景',
                'intent_terms': ['工作', '项目'],
                'context_terms': ['机械背景'],
                'recall_terms': ['bosch', 'kit', '机器人驱动'],
            }, ensure_ascii=False)
            llm_plan = assembler.build_memory_recall_query_plan(
                user_id='534612161',
                current_text='主人最近忙什么',
                profile_root=root,
                use_llm_query_rewrite=True,
            )
            assert llm_plan['rewrite_backend'] == 'deterministic_plus_llm'
            assert llm_plan['llm_query_rewrite']['selected'] is True
            assert llm_plan['llm_query_rewrite']['ok'] is True
            assert '机器人驱动' in llm_plan['query'] and 'bosch' in llm_plan['query'], 'LLM terms should merge into the canonical query plan'
            assert llm_plan['resolved_subject_user_ids'] == ['534612161'], 'LLM rewrite must not replace deterministic subject resolution'

            assembler._call_llm_query_rewrite = lambda prompt, *, timeout_seconds: (_ for _ in ()).throw(RuntimeError('boom'))  # type: ignore[assignment]
            fallback_plan = assembler.build_memory_recall_query_plan(
                user_id='534612161',
                current_text='主人最近忙什么',
                profile_root=root,
                use_llm_query_rewrite=True,
            )
            assert fallback_plan['rewrite_backend'] == 'deterministic'
            assert fallback_plan['llm_query_rewrite']['ok'] is False
            assert fallback_plan['query'], 'LLM failure should keep deterministic recall query available'
        finally:
            assembler._call_llm_query_rewrite = orig_call  # type: ignore[assignment]
            assembler._pin_llm_query_rewrite_session_model = orig_pin  # type: ignore[assignment]

        group_items = recall_l3_group_profile(
            group_id='1072756612',
            query='群里记忆系统升级不要新增实体',
            profile_root=group_root,
            top_k=4,
            min_score=0.0,
        )
        group_texts = [item['text'] for item in group_items]
        assert any('不新增实体' in text for text in group_texts), 'Group L3 recall should return relevant group profile entries'
        assert all(item.get('subject_type') == 'group' for item in group_items), 'Group L3 recall must mark subject_type=group'
        assert all(item.get('profile_group_id') == '1072756612' for item in group_items), 'Group L3 recall must stay on current group'
        assert all(item.get('evidence_l2_ids') for item in group_items), 'Group L3 recall must require L2 evidence'
        assert not any('无证据' in text for text in group_texts), 'Group L3 recall must reject unevidenced group items'
        unrelated_group_items = recall_l3_group_profile(
            group_id='1072756612',
            query='天星是罪人',
            profile_root=group_root,
            top_k=4,
            min_score=0.0,
        )
        assert unrelated_group_items == [], 'Group L3 recall must not fill top_k with unrelated profile items'

        assembler.recall_l3_user_profile = lambda **kwargs: items[:2]  # type: ignore[assignment]
        assembler.recall_l3_group_profile = lambda **kwargs: group_items[:1]  # type: ignore[assignment]
        prompt = assembler.assemble_front_prompt(
            user_id='534612161',
            group_id='1072756612',
            current_text='记忆系统要干净直接修复',
            recalled_l2=[],
        )['prompt_text']
        assert prompt.count('【临时记忆】') == 1
        assert prompt.count('【稳定记忆】') == 1
        assert prompt.count('【长期记忆】') == 1
        assert '群内记忆系统升级不新增实体' in prompt
        assert '【用户画像】' not in prompt
        assert '画像摘要' not in prompt


if __name__ == '__main__':
    main()
