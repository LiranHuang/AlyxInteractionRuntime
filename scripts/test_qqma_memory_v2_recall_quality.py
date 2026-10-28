from __future__ import annotations

import sys
import sqlite3
import numpy as np
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qq_agent_service.app.qqma_memory_v2 import recall_l2_memory as l2
from qq_agent_service.app.qqma_memory_v2 import recall_l3_user_profile as l3
from qq_agent_service.app.qqma_memory_v2 import recall_hybrid as hybrid
from qq_agent_service.app.qqma_memory_v2 import assemble_qqma_tick_memory_prompt as tick
from qq_agent_service.app.qqma_memory_v2.assemble_qqma_memory_prompt import _cross_layer_same_fact, _dedupe_section_items, _fair_allocate_recall_candidates, build_memory_recall_query_plan, render_front_memory_sections


def main() -> None:
    # Cross-user facts remain eligible; current subject gets only a calibrated
    # ranking bonus, not an isolation filter.
    context = {'uid': 'u1', 'resolved_subject_user_ids': []}
    own = {'subject_user_id': 'u1'}
    peer = {'subject_user_id': 'u2'}
    assert l2._scope_priority(own, context) > l2._scope_priority(peer, context)
    assert l2._scope_priority(peer, context) == 0.0

    l2_items = [{'id': f'l2-{i}', 'score': .9 - i * .01} for i in range(6)]
    l3_items = [{'id': f'l3-{i}', 'score': .7 - i * .01} for i in range(4)]
    selected_l2, selected_l3 = _fair_allocate_recall_candidates(l2_items, l3_items, total=6)
    assert len(selected_l2) + len(selected_l3) == 6
    assert len(selected_l2) == 6 and not selected_l3

    # Same words from different speakers must never collapse into one fact.
    twins = [{'content': '喜欢短发', 'subject_user_id': uid, 'group_id': 'g1', 'scope': 'group'} for uid in ('u1', 'u2')]
    assert len(l2._dedupe(twins)) == 2
    assert len(l3._dedupe([{'text': '喜欢短发', 'type': 'preferences', 'subject_user_id': uid} for uid in ('u1', 'u2')])) == 2
    relations = [{'text': '两人互相陪伴', 'subject_type': 'group', 'group_id': 'g1', 'subject_user_ids': ids} for ids in (['u1', 'u2'], ['u1', 'u3'])]
    assert len(_dedupe_section_items(relations)) == 2
    assert not _cross_layer_same_fact(relations[0], relations[1])
    context = l2._recall_context(user_id='u1', group_id='', query='短发', query_plan=None)
    mask = l2._index_scope_mask(subject_user_ids=np.array(['u1', 'u1', 'u2', '']), group_ids=np.array(['', 'g1', 'g1', 'g1']), scopes=np.array(['private', 'group', 'group', 'group']), context=context, con=None)
    assert mask.tolist() == [True, True, False, False]
    lexicons = [{'text': text, 'subject_type': 'group', 'group_id': 'g1'} for text in ('“键帽”在本群可指“贱猫”。', '群内“键帽”指代“贱猫”。')]
    assert len(_dedupe_section_items(lexicons)) == 1
    plan = build_memory_recall_query_plan(user_id='u1', current_text='那专业呢', include_user_profile_terms=False, use_llm_query_rewrite=False,
        l1_packet={'prompt_messages': [{'role': 'user', 'text': '我在德国读大学'}]})
    assert '我在德国读大学' in plan['relevance_query']

    old = hybrid._local_model
    hybrid._local_model = lambda: None
    try:
        fallback = hybrid.rerank_and_admit('键帽是什么意思', [
            {'id': 'matching', 'content': '群内键帽是贱猫的谐音。', 'score': 0.01},
            {'id': 'unrelated', 'content': '用户曾担任副团长。', 'score': 0.99},
        ])
        assert [x['id'] for x in fallback] == ['matching']
        assert fallback[0]['relevance_path'] == 'lexical_fallback'
        assert not hybrid.rerank_and_admit('群里禁言有什么规定', [
            {'id': 'lexicon', 'text': '群内键帽指贱猫', 'score': .99},
            {'id': 'opinion', 'text': '某人认为禁言60秒处罚太重', 'score': .99},
        ])
        hybrid._POOL.submit(lambda: None).result()
        assert hybrid._INFERENCE_SLOT.acquire(blocking=False)
        try:
            busy = hybrid.rerank_and_admit('键帽是什么意思', [{'id': 'busy', 'text': '键帽指贱猫', 'score': .99}])
            assert busy and busy[0]['relevance_path'] == 'lexical_fallback'
        finally:
            hybrid._INFERENCE_SLOT.release()
    finally:
        hybrid._local_model = old

    old_score = hybrid._score_candidates
    hybrid._score_candidates = lambda _query, items: [.08, .01][:len(items)]
    try:
        evidence = [{'id': 'right', 'content': '论文是在 Bosch 做的', 'subject_user_id': 'u1'}, {'id': 'wrong', 'content': '旧文档已废弃', 'subject_user_id': 'u2'}]
        admitted = hybrid.rerank_and_admit('那论文单位呢', evidence, anchor_subjects=['u1'])
        assert [x['id'] for x in admitted] == ['right'] and admitted[0]['relevance_path'] == 'local_cross_encoder_margin'
        assert not hybrid.rerank_and_admit('那论文单位呢', evidence, anchor_subjects=['u2'])
        assert '论文是在 Bosch 做的' in render_front_memory_sections(l2_candidates=admitted)
        assert not hybrid.rerank_and_admit('那论文单位呢', evidence[:1], anchor_subjects=['u1'])
        hybrid._score_candidates = lambda _query, items: [.08, 0.0][:len(items)]
        assert not hybrid.rerank_and_admit('那论文单位呢', evidence, anchor_subjects=['u1'])
    finally:
        hybrid._score_candidates = old_score

    # Exercise both scope directions and embedding failure through the real L2
    # entry using an in-process database; never touch a live memory store.
    def memory_db(_path):
        con = sqlite3.connect(':memory:')
        con.row_factory = sqlite3.Row
        from qq_agent_service.app.qqma_memory_v2.build_l2_memory import _ensure_schema
        _ensure_schema(con)
        for key, subject, group, scope in (('private-a', 'u1', '', 'private'), ('group-a', 'u1', 'g1', 'group'), ('group-b', 'u2', 'g1', 'group')):
            con.execute('''INSERT INTO l2_items (id,content,subject_user_id,group_id,scope,confidence,source_type,source_ids_json,metadata_json,created_at,last_seen_at,quality_flags_json,embedding_json,source_hash,status) VALUES (?,?,?,?,?,.9,'test','[]','{}','2026','2026','[]','[]',?,'active')''', (key, '喜欢短发', subject, group, scope, key))
        return con
    old_connect, old_embed, old_model = l2.connect_l2, l2._embed_query_text, hybrid._local_model
    l2.connect_l2 = memory_db
    l2._embed_query_text = lambda _q: (_ for _ in ()).throw(RuntimeError('offline'))
    hybrid._local_model = lambda: None
    try:
        group = l2.recall_l2_memory(user_id='u1', group_id='g1', query='我喜欢短发', db_path=Path(__file__), use_vector_index=False)
        private = l2.recall_l2_memory(user_id='u1', group_id='', query='我喜欢短发', db_path=Path(__file__), use_vector_index=False)
        addressed = l2.recall_l2_memory(user_id='u1', group_id='g1', query='u2喜欢短发', db_path=Path(__file__), use_vector_index=False,
            query_plan={'raw_text': 'u2喜欢短发', 'resolved_subject_user_ids': ['u2']})
        assert {x['id'] for x in group} == {'private-a', 'group-a'}
        assert {x['id'] for x in private} == {'private-a', 'group-a'}
        assert {x['id'] for x in addressed} == {'group-b'}
        assert all(x['relevance_path'] == 'lexical_fallback' for x in group + private)
    finally:
        l2.connect_l2, l2._embed_query_text, hybrid._local_model = old_connect, old_embed, old_model

    old_path, old_read, old_l3_embed, old_l3_many, old_model = l3.group_profile_path, l3._read_group_profile, l3.embed_text, l3.embed_texts, hybrid._local_model
    l3.group_profile_path = lambda *_args, **_kwargs: Path(__file__)
    l3._read_group_profile = lambda *_args, **_kwargs: {'group_id': 'g1', 'relationships': [
        {'id': 'g12', 'text': '两人在群中发生互动', 'subject_user_ids': ['u1', 'u2'], 'evidence_l2_ids': ['r12']},
        {'id': 'g13', 'text': '两人在群中发生互动', 'subject_user_ids': ['u1', 'u3'], 'evidence_l2_ids': ['r13']},
    ]}
    l3.embed_text, l3.embed_texts, hybrid._local_model = lambda _q: [1., 0.], lambda texts: [[1., 0.] for _ in texts], lambda: None
    try:
        group_profile = l3.recall_l3_group_profile(group_id='g1', query='我和u2互动', resolved_subject_user_ids=['u1', 'u2'])
        assert [item['id'] for item in group_profile] == ['g12']
    finally:
        l3.group_profile_path, l3._read_group_profile, l3.embed_text, l3.embed_texts, hybrid._local_model = old_path, old_read, old_l3_embed, old_l3_many, old_model

    def relation_db(_path):
        import json
        con = sqlite3.connect(':memory:')
        con.row_factory = sqlite3.Row
        from qq_agent_service.app.qqma_memory_v2.build_l2_memory import _ensure_schema
        _ensure_schema(con)
        rows = (('r12', ['u1', 'u2'], 'group', 'g1'), ('r13', ['u1', 'u3'], 'group', 'g1'), ('r23', ['u2', 'u3'], 'group', 'g1'),
                ('bad_private', ['u1', 'u2'], 'private', 'g1'), ('bad_empty_group', ['u1', 'u2'], 'group', ''),
                ('bad_duplicate', ['u1', 'u1'], 'group', 'g1'), ('bad_three', ['u1', 'u2', 'u3'], 'group', 'g1'))
        for key, subjects, scope, group_id in rows:
            meta = json.dumps({'memory_kind': 'user_relation', 'related_user_ids': subjects})
            con.execute('''INSERT INTO l2_items (id,content,subject_user_id,group_id,scope,confidence,source_type,source_ids_json,metadata_json,created_at,last_seen_at,quality_flags_json,embedding_json,source_hash,status) VALUES (?,?,?,?,?,.9,'test','[]',?,'2026','2026','[]','[]',?,'active')''', (key, '两人在群中发生互动', '', group_id, scope, meta, key))
        con.execute('''INSERT INTO l2_items (id,content,subject_user_id,group_id,scope,confidence,source_type,source_ids_json,metadata_json,created_at,last_seen_at,quality_flags_json,embedding_json,source_hash,status) VALUES ('bad_json','两人在群中发生互动','','g1','group',.9,'test','[]','{broken','2026','2026','[]','[]','bad_json','active')''')
        return con
    old_connect, old_embed, old_model = l2.connect_l2, l2._embed_query_text, hybrid._local_model
    l2.connect_l2 = relation_db
    l2._embed_query_text = lambda _q: (_ for _ in ()).throw(RuntimeError('offline'))
    hybrid._local_model = lambda: None
    try:
        plan = {'raw_text': '我和u2互动', 'resolved_subject_user_ids': ['u1', 'u2']}
        group = l2.recall_l2_memory(user_id='u1', group_id='g1', query=plan['raw_text'], query_plan=plan, db_path=Path(__file__), use_vector_index=False)
        private = l2.recall_l2_memory(user_id='u1', group_id='', query=plan['raw_text'], query_plan=plan, db_path=Path(__file__), use_vector_index=False)
        assert {item['id'] for item in group} == {'r12'}
        assert {item['id'] for item in private} == {'r12'}
        assert private[0]['subject_user_ids'] == ['u1', 'u2']
        text = render_front_memory_sections(l2_candidates=private, current_user_id='u1')
        assert 'subject_user_ids' in text and 'u1' in text and 'u2' in text and 'group_id=g1' in text
    finally:
        l2.connect_l2, l2._embed_query_text, hybrid._local_model = old_connect, old_embed, old_model

    old_connect, old_embed, old_model = l2.connect_l2, l2._embed_query_text, hybrid._local_model
    old_query, old_group, old_user = tick.build_memory_recall_query, tick.recall_l3_group_profile, tick.recall_l3_user_profile
    l2.connect_l2, l2._embed_query_text, hybrid._local_model = relation_db, lambda _q: (_ for _ in ()).throw(RuntimeError('offline')), lambda: None
    tick.build_memory_recall_query = lambda **kwargs: kwargs['current_text']
    tick.recall_l3_group_profile = lambda **_kwargs: []
    tick.recall_l3_user_profile = lambda **_kwargs: []
    try:
        batch = {'entries': [{'role': 'user', 'user_id': 'u1', 'group_id': 'g1', 'message_id': '12345678', 'text': '我和u2互动'}]}
        packet = tick.assemble_qqma_tick_memory_prompt(group_id='g1', group_recent_context=batch, candidate_user_ids=['u1', 'u2'], batch_message_ids=['12345678'])
        assert packet['prompt_text'].count('两人在群中发生互动') == 1
        assert 'u3' not in packet['prompt_text']
        assert 'subject_user_ids' in packet['prompt_text']
        assert packet['l1_injected_message_ids'] == ['12345678']
    finally:
        l2.connect_l2, l2._embed_query_text, hybrid._local_model = old_connect, old_embed, old_model
        tick.build_memory_recall_query, tick.recall_l3_group_profile, tick.recall_l3_user_profile = old_query, old_group, old_user

    def tail_db(_path):
        con = sqlite3.connect(':memory:')
        con.row_factory = sqlite3.Row
        from qq_agent_service.app.qqma_memory_v2.build_l2_memory import _ensure_schema
        _ensure_schema(con)
        for index in range(30):
            content = '群内键帽指贱猫' if index == 29 else '无关聊天'
            vector = '[0,1]' if index == 29 else '[1,0]'
            con.execute('''INSERT INTO l2_items (id,content,subject_user_id,group_id,scope,confidence,source_type,source_ids_json,metadata_json,created_at,last_seen_at,quality_flags_json,embedding_json,source_hash,status) VALUES (?,?,?,?,?,.9,'test','[]','{}','2026','2026','[]',?,?,'active')''', (str(index), content, 'u1', 'g1', 'group', vector, str(index)))
        return con
    old_connect, old_embed, old_model = l2.connect_l2, l2._embed_query_text, hybrid._local_model
    l2.connect_l2, l2._embed_query_text, hybrid._local_model = tail_db, lambda _q: [1., 0.], lambda: None
    try:
        found = l2.recall_l2_memory(user_id='u1', group_id='g1', query='键帽是什么意思', db_path=Path(__file__), use_vector_index=False)
        assert [item['id'] for item in found] == ['29']
        assert found[0]['candidate_source'] == 'lexical'
    finally:
        l2.connect_l2, l2._embed_query_text, hybrid._local_model = old_connect, old_embed, old_model


if __name__ == '__main__':
    main()
