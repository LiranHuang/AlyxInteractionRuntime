from __future__ import annotations

import json
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'alyx_interaction_runtime'))

from plugins.memory import build_l2_memory as l2_builder
from plugins.memory import build_l3_user_profile as l3_builder
from plugins.memory import user_memory
from plugins.memory.assemble_qqma_memory_prompt import assemble_front_prompt, build_memory_recall_query_plan
from plugins.memory.build_l2_memory import connect_l2, embed_text, l2_vector_index_status, rebuild_l2_vector_index, run_l2_dream_maintenance
from plugins.memory.recall_l2_memory import debug_recall_l2_memory, recall_l2_memory


def _insert_l2(path: Path, *, item_id: str, user_id: str, group_id: str, content: str, source_ids: list[str] | None = None) -> None:
    con = connect_l2(path)
    try:
        con.execute(
            '''
            INSERT INTO l2_items (
                id, content, subject_user_id, group_id, scope, confidence,
                source_type, source_ids_json, created_at, last_seen_at,
                quality_flags_json, embedding_json, source_hash, status
            )
            VALUES (?, ?, ?, ?, 'group', 0.91, 'l2_summarizer', ?,
                    '2026-07-29T12:00:00+00:00', '2026-07-29T12:00:00+00:00',
                    ?, ?, ?, 'active')
            ''',
            (
                item_id,
                content,
                user_id,
                group_id,
                json.dumps(source_ids or [f'source-{item_id}'], ensure_ascii=False),
                json.dumps(['llm_summarizer'], ensure_ascii=False),
                json.dumps(embed_text(content), ensure_ascii=False, separators=(',', ':')),
                item_id.replace('l2_', '', 1),
            ),
        )
        con.commit()
    finally:
        con.close()


def _insert_l2_at(path: Path, *, item_id: str, user_id: str, group_id: str, content: str, last_seen_at: str, scope: str = 'group') -> None:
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
                    '2026-07-29T12:00:00+00:00', ?,
                    ?, ?, ?, 'active')
            ''',
            (
                item_id,
                content,
                user_id,
                group_id,
                scope,
                json.dumps([f'source-{item_id}'], ensure_ascii=False),
                last_seen_at,
                json.dumps(['llm_summarizer'], ensure_ascii=False),
                json.dumps(embed_text(content), ensure_ascii=False, separators=(',', ':')),
                item_id.replace('l2_', '', 1),
            ),
        )
        con.commit()
    finally:
        con.close()


def _sample_clean_turns() -> list[dict[str, object]]:
    return [
        {
            'index': idx,
            'timestamp': f'2026-07-31T00:00:{idx:02d}+00:00',
            'user_id': 'u1',
            'group_id': 'g1',
            'message_id': str(1900000000 + idx),
            'source_type': 'group_recent_context',
            'source_id': f'g1.md:{idx}',
            'confidence': 0.9,
            'text': f'稳定偏好验证 turn {idx}: 用户要求报告先给结论再给证据',
        }
        for idx in range(14)
    ]


def test_group_communication_correction_replay() -> None:
    turns = [
        l2_builder.SourceTurn('2026-10-28T03:26:27+00:00', '3268854023', '111840729', '-726635115', 'group_memory', 'test', .82, '请使用北京时间。'),
        l2_builder.SourceTurn('2026-10-28T03:27:27+00:00', '3268854023', '111840729', '726635116', 'group_memory', 'test', .82, '明天北京时间18点提醒我。'),
    ]
    captured = []
    def fake_summarizer(prompt: str, **_kwargs) -> str:
        captured.append(prompt)
        payload = json.loads(prompt.split('IN:', 1)[1])
        assert [t['mid'] for t in payload['target']] == ['-726635115', '726635116']
        return json.dumps({'memories': [{'memory_kind': 'user_fact', 'decision': 'accepted',
            'subject_user_id': '3268854023', 'fact': '用户在本群要求使用北京时间。',
            'evidence_message_ids': ['-726635115'], 'source_indices': [0], 'stability': 'uncertain',
            'confidence': .82, 'group_id': '111840729', 'scope': 'group'}], 'maintenance': []})
    old_call, old_embed = l2_builder._call_summarizer, l2_builder.embed_text
    l2_builder._call_summarizer, l2_builder.embed_text = fake_summarizer, lambda _text: []
    try:
        stats = l2_builder.SummarizerStats()
        items = l2_builder._extract_l2_items_with_summarizer(turns, max_items=5, llm_chunk_size=5,
            llm_context_turns=2, max_llm_calls=1, summarizer_timeout_seconds=1, worker_url='', stats=stats,
            excluded_user_ids=frozenset({'2267236706'}))
        assert len(captured) == 1 and stats.calls_succeeded == 1
        assert len(items) == 1 and items[0].subject_user_id == '3268854023'
        assert items[0].group_id == '111840729' and '-726635115' in items[0].source_ids
        assert '726635116' not in items[0].source_ids
    finally:
        l2_builder._call_summarizer, l2_builder.embed_text = old_call, old_embed


def test_fixed_l2_prompt_envelope_with_variable_input_contract() -> None:
    replay = [
        {'index': 0, 'user_id': '3498450026', 'group_id': 'private', 'message_id': '2068289122', 'text': '请看这张图片'},
        {'index': 1, 'user_id': '3498450026', 'group_id': 'private', 'message_id': '1922663804', 'text': '请看这张图片'},
        {'index': 2, 'user_id': '3498450026', 'group_id': 'private', 'message_id': '114133645', 'text': '那你的照片呢'},
        {'index': 3, 'user_id': '3498450026', 'group_id': 'private', 'message_id': '928754000', 'text': '那快一点'},
        {'index': 4, 'user_id': '3498450026', 'group_id': 'private', 'message_id': '2068289122', 'text': '请看这张图片'},
    ]
    private_prompt = l2_builder._summarizer_prompt(
        l1_1_latest_context=replay[1:3],
        l1_2_target_turns=replay,
        l1_3_older_context=replay[:2],
        stream_key='private:3498450026',
    )
    private_static, private_payload_text = private_prompt.split('IN:', 1)
    private_payload = json.loads(private_payload_text)
    assert [turn['mid'] for turn in private_payload['target']] == ['2068289122', '1922663804', '114133645', '928754000']
    assert private_payload['before'] == [] and private_payload['after'] == []
    assert 'group_lexicon' in private_static and 'user_relation' in private_static
    assert 'Maintenance keys=' in private_static
    assert private_payload['scope'] == 'private' and private_payload['existing'] == []
    assert len(private_static) < 2600
    private_output = json.loads(private_static.split('SHAPE:', 1)[1].strip())
    assert private_output == {'memories': [], 'maintenance': []}
    assert l2_builder._parse_summarizer_output(json.dumps(private_output)) == ([], [])

    group_prompt = l2_builder._summarizer_prompt(
        l1_1_latest_context=[],
        l1_2_target_turns=[replay[0]],
        l1_3_older_context=[],
        stream_key='group:g1',
        existing_l2_context=[{'id': 'l2_existing', 'fact': '旧事实'}],
    )
    group_static, group_payload_text = group_prompt.split('IN:', 1)
    assert group_static == private_static
    assert len(group_static) < 2600
    assert 'group_lexicon' in group_static
    assert 'user_relation' in group_static
    assert 'committed/ongoing plans/projects' in group_static
    assert 'transient commands/emotions/wants/plans/incidents' in group_static
    assert 'One-off exceptional impact=>accepted salient_event' in group_static
    assert 'Rhetorical ownership/consent/safety boundary=>user_fact' in group_static
    assert 'Group communication corrections (timezone/language/units/format)=>speaker-bound group user_fact' in group_static
    assert 'record requests as requests' in group_static
    assert 'No invented consensus or permanence' in group_static
    assert 'one-time event/reminder settings are not conventions' in group_static
    assert 'Maintenance keys=' in group_static
    group_payload = json.loads(group_payload_text)
    assert group_payload['scope'] == 'group' and group_payload['existing'][0]['id'] == 'l2_existing'
    assert json.loads(group_static.split('SHAPE:', 1)[1].strip()) == {'memories': [], 'maintenance': []}

    # The supported L2 contract retains a speaker-bound request without
    # inventing consensus or changing the existing L3 promotion boundary.
    turn = {'index': 0, 'timestamp': '2026-10-28T03:26:27+00:00', 'user_id': '3268854023',
            'group_id': '111840729', 'message_id': '-726635115', 'text': '请使用北京时间。', 'confidence': .82}
    memory = {'memory_kind': 'user_fact', 'decision': 'accepted', 'subject_user_id': '3268854023',
              'fact': '用户在本群要求使用北京时间。', 'evidence_message_ids': ['-726635115'],
              'source_indices': [0], 'stability': 'uncertain', 'confidence': .82,
              'group_id': '111840729', 'scope': 'group'}
    old_embed = l2_builder.embed_text
    l2_builder.embed_text = lambda _text: []
    try:
        item = l2_builder._item_from_summarizer_memory(memory, target_by_index={0: turn}, excluded_user_ids=frozenset())
        assert item is not None and item.subject_user_id == '3268854023'
        assert item.group_id == '111840729' and item.scope == 'group' and item.source_ids == ['-726635115']
        assert l2_builder._item_from_summarizer_memory(dict(memory, subject_user_id=''), target_by_index={0: turn}) is None
        assert l2_builder._item_from_summarizer_memory(dict(memory, memory_kind='group_rule'), target_by_index={0: turn}) is None
    finally:
        l2_builder.embed_text = old_embed

    review_item_fields = {
        'content': '稳定事实', 'subject_user_id': 'u1', 'group_id': 'g1', 'scope': 'group', 'confidence': 0.9,
        'source_type': 'l2_summarizer', 'source_ids': ['m1'], 'created_at': '2026-10-25T00:00:00+00:00',
        'last_seen_at': '2026-10-25T00:00:00+00:00', 'quality_flags': [], 'embedding': [],
    }
    user_review_prompt = l2_builder._historical_quality_review_prompt(
        items=[l2_builder.L2Item(id='l2_user', metadata={'memory_kind': 'user_fact'}, **review_item_fields)],
        evidence_by_fact={'l2_user': ['证据']},
    )
    lexicon_review_prompt = l2_builder._historical_quality_review_prompt(
        items=[l2_builder.L2Item(id='l2_lexicon', metadata={'memory_kind': 'group_lexicon'}, **review_item_fields)],
        evidence_by_fact={'l2_lexicon': ['定义与独立使用']},
    )
    user_review_static = user_review_prompt.split('IN:', 1)[0]
    lexicon_review_static = lexicon_review_prompt.split('IN:', 1)[0]
    assert user_review_static == lexicon_review_static
    assert 'definition+independent use' in user_review_static


def test_group_user_relation_l2_contract_and_l3_boundary() -> None:
    target = {
        0: {'index': 0, 'user_id': '10001', 'group_id': '90001', 'message_id': '200000001', 'text': '晚上好'},
        1: {'index': 1, 'user_id': '10002', 'group_id': '90001', 'message_id': '200000002', 'text': '你也晚上好'},
    }
    memory = {
        'memory_kind': 'user_relation',
        'decision': 'accepted',
        'subject_user_id': '',
        'related_user_ids': ['10002', '10001'],
        'fact': '两人互相问候并接续了对话',
        'evidence_message_ids': ['200000001', '200000002'],
        'source_indices': [0, 1],
        'stability': 'stable',
        'confidence': 0.82,
        'group_id': '90001',
        'scope': 'group',
    }
    def parsed(raw_memory: dict[str, object], raw_target: dict[int, dict[str, object]] = target):
        original_embed = l2_builder.embed_text
        l2_builder.embed_text = lambda _text: [0.1, 0.2]  # type: ignore[assignment]
        try:
            return l2_builder._item_from_summarizer_memory(raw_memory, target_by_index=raw_target, excluded_user_ids=frozenset({'999999999'}))
        finally:
            l2_builder.embed_text = original_embed  # type: ignore[assignment]

    item = parsed(memory)
    assert item is not None, 'one ordinary reciprocal exchange must qualify for L2'
    assert item.subject_user_id == '' and item.scope == 'group' and item.group_id == '90001'
    assert item.metadata['memory_kind'] == 'user_relation'
    assert item.metadata['related_user_ids'] == ['10001', '10002']
    assert item.metadata['evidence_user_ids'] == ['10001', '10002']
    assert item.source_ids == ['200000001', '200000002']
    assert '发生过互动' in item.content and '稳定关系' not in item.content
    accepted, gate = l2_builder._quality_gate_l2_items([item])
    assert accepted == [item] and gate['accepted'] == 1

    reverse = dict(memory, related_user_ids=['10001', '10002'])
    reverse_item = parsed(reverse)
    assert reverse_item is not None
    assert l2_builder._l2_dedupe_key(reverse_item) == l2_builder._l2_dedupe_key(item)

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / 'relation_identity.sqlite3'
        base = replace(item, id='l2_relation_ab', content='同样的互动摘要', source_ids=['211000001', '211000002'])
        other_pair = replace(
            base,
            id='l2_relation_ac',
            source_ids=['211000003', '211000004'],
            metadata={**base.metadata, 'related_user_ids': ['10001', '10003'], 'evidence_user_ids': ['10001', '10003']},
        )
        reversed_pair = replace(
            base,
            id='l2_relation_ba',
            source_ids=['211000005', '211000006'],
            metadata={**base.metadata, 'related_user_ids': ['10002', '10001']},
        )
        con = connect_l2(db_path)
        try:
            assert l2_builder._upsert_items(con, [base]) == 1
            assert l2_builder._upsert_items(con, [other_pair]) == 1
            assert con.execute("SELECT COUNT(*) FROM l2_items WHERE status = 'active'").fetchone()[0] == 2
            assert l2_builder._upsert_items(con, [reversed_pair]) == 0
            assert con.execute("SELECT COUNT(*) FROM l2_items WHERE status = 'active'").fetchone()[0] == 2
        finally:
            con.close()

    one_sided = dict(memory, source_indices=[0], evidence_message_ids=['200000001'])
    assert parsed(one_sided) is None
    same_user = dict(memory, related_user_ids=['10001', '10001'])
    assert parsed(same_user) is None
    bot_endpoint = dict(memory, related_user_ids=['10001', '999999999'])
    assert parsed(bot_endpoint) is None
    private_relation = dict(memory, scope='private', group_id='private')
    assert parsed(private_relation) is None
    cross_group_target = {0: target[0], 1: dict(target[1], group_id='90002')}
    assert parsed(memory, cross_group_target) is None

    prompt = l2_builder._summarizer_prompt(
        l1_1_latest_context=[],
        l1_2_target_turns=list(target.values()),
        l1_3_older_context=[],
        stream_key='group:90001',
    )
    static_contract = prompt.partition('IN:')[0]
    assert 'one ordinary reciprocal exchange qualifies for L2' in static_contract
    assert 'no co-presence/one-sided mention' in static_contract
    assert 'relation.related_user_ids=[sorted uidA,uidB]' in static_contract

    l3_item = l3_builder.L2SourceItem(
        id=item.id,
        content=item.content,
        subject_user_id=item.subject_user_id,
        group_id=item.group_id,
        scope=item.scope,
        confidence=item.confidence,
        source_type=item.source_type,
        source_ids=item.source_ids,
        created_at=item.created_at,
        last_seen_at=item.last_seen_at,
        quality_flags=item.quality_flags,
        metadata=item.metadata,
    )
    l3_prompt = l3_builder._group_l3_extractor_prompt(group_id='90001', items=[l3_item])
    assert '不等于稳定关系' in l3_prompt
    assert 'insufficient_relation_stability' in l3_prompt
    assert json.loads(l3_prompt.split('输入 JSON：\n', 1)[1])['l2_items'][0]['related_user_ids'] == ['10001', '10002']
    assert all(not values for values in l3_builder._deterministic_group_profile([l3_item]).values())


def main() -> None:
    test_group_communication_correction_replay()
    test_fixed_l2_prompt_envelope_with_variable_input_contract()
    test_group_user_relation_l2_contract_and_l3_boundary()
    with tempfile.TemporaryDirectory() as tmp:
        orig_root = l2_builder.get_qqmanager_memory_root
        orig_pin = l2_builder._pin_summarizer_session_model
        assert l2_builder.DEFAULT_LLM_CHUNK_SIZE == 5
        assert l2_builder.DEFAULT_LLM_CONTEXT_TURNS == 2
        segments = list(l2_builder._iter_l1_segments(
            _sample_clean_turns(),
            target_size=l2_builder.DEFAULT_LLM_CHUNK_SIZE,
            context_size=l2_builder.DEFAULT_LLM_CONTEXT_TURNS,
        ))
        assert len(segments[0]['l1_2_target_turns']) == 5
        assert len(segments[1]['l1_3_older_context']) <= 2
        prompt = l2_builder._summarizer_prompt(
            l1_1_latest_context=segments[0]['l1_1_latest_context'],
            l1_2_target_turns=segments[0]['l1_2_target_turns'],
            l1_3_older_context=segments[0]['l1_3_older_context'],
            stream_key='group:g1',
        )
        static_contract = prompt.partition('IN:')[0]
        assert len(static_contract) < 2600, 'fixed L2 contract should stay compact while covering both scopes'
        assert len(prompt) < 3350, 'L2 summarizer prompt should stay bounded with sample context included'
        assert prompt.count('JSON only') == 1
        for required in ('facts/preferences', 'committed/ongoing plans/projects', 'strong opinions', 'skills', 'rules/boundaries'):
            assert required in prompt
        for reusable_style in ('Alyx interaction', 'companionship', 'relationship', 'roleplay'):
            assert prompt.count(reusable_style) == 1
        assert 'Preserve original intent/intensity/direct/vulgar wording' in prompt
        assert 'no sanitizing/moralizing/euphemism' in prompt
        assert 'reported/inferred/disputed provenance' in prompt
        assert 'never promote third-party guesses' in prompt
        assert 'Strong short evidence qualifies' in prompt
        assert 'Write uid/display third-person standalone' in prompt
        assert 'One-off exceptional impact=>accepted salient_event' in prompt
        assert 'Rhetorical ownership/consent/safety boundary=>user_fact' in prompt
        for rejected in ('greetings', 'weak replies/questions/confirmations', 'transient commands/emotions/wants/plans/incidents', 'unanchored guesses/trivia', 'missing subjects'):
            assert rejected in prompt
        assert prompt.count('third-person') == 1
        assert prompt.count('standalone') == 1
        assert 'before' in prompt and 'target' in prompt and 'after' in prompt
        assert 'source_indices' in prompt and 'evidence_message_ids' in prompt
        assert json.loads(static_contract.split('SHAPE:', 1)[1].strip()) == {'memories': [], 'maintenance': []}
        assert 'l1_segments' not in prompt
        assert 'L1-1_latest_context' not in prompt
        assert 'L1-2_target_turns' not in prompt
        assert 'L1-3_older_context' not in prompt
        assert 'tags' not in prompt
        age_plan = build_memory_recall_query_plan(
            user_id='534612161',
            group_id='111840729',
            current_text='@1558650100 多少岁',
            use_llm_query_rewrite=False,
        )
        assert age_plan['subject_user_ids'] == ['1558650100']
        assert {'年龄', '中考', '未成年'} & set(age_plan['expanded_terms'])
        assert age_plan['subject_identity_rewrite'] is False, 'explicit @ user id is already resolved without identity rewrite'
        strong_short = l2_builder.SourceTurn(
            '2026-07-31T00:00:00+00:00',
            '534612161',
            'private',
            '1888000001',
            'user_recent_context',
            '534612161.md',
            0.82,
            '抱紧我',
            user_name='LeonYellow',
        )
        weak_short = l2_builder.SourceTurn(
            '2026-07-31T00:00:01+00:00',
            '534612161',
            'private',
            '1888000002',
            'user_recent_context',
            '534612161.md',
            0.82,
            '好的',
            user_name='LeonYellow',
        )
        short_question = l2_builder.SourceTurn(
            '2026-07-31T00:00:02+00:00',
            '534612161',
            'private',
            '1888000003',
            'user_recent_context',
            '534612161.md',
            0.82,
            '在吗',
            user_name='LeonYellow',
        )
        assert l2_builder._clean_turn_for_llm(strong_short) is not None, 'short explicit interaction preference should reach L2 summarizer evidence'
        assert l2_builder._clean_turn_for_llm(weak_short) is not None, 'short weak acknowledgements should reach LLM and be rejected by summarizer/quality gate'
        assert l2_builder._clean_turn_for_llm(short_question) is not None, 'short low-signal questions should reach LLM and be rejected by summarizer/quality gate'
        try:
            l2_builder.get_qqmanager_memory_root = lambda: Path(tmp)  # type: ignore[assignment]
            l2_builder._pin_summarizer_session_model = lambda: True  # type: ignore[assignment]
            active_result = l2_builder.build_l2_memory(
                excluded_user_ids=frozenset({'999999999'}),
                staging=False,
                extraction_mode='summarizer',
                max_source_files=1,
                max_items=1,
                max_llm_calls=1,
            )
        finally:
            l2_builder.get_qqmanager_memory_root = orig_root  # type: ignore[assignment]
            l2_builder._pin_summarizer_session_model = orig_pin  # type: ignore[assignment]
        assert active_result['staging'] is False
        assert active_result['path'].endswith('qqma_memory_v2_l2.sqlite3')
        assert active_result['active_db_untouched'] is False

        user_memory_root = Path(tmp) / 'user_memory'
        user_memory_root.mkdir(parents=True, exist_ok=True)
        (user_memory_root / '534612161.md').write_text(
            '\n'.join([
                '# user_memory_v2',
                '[user_id: 534612161]',
                '',
                '### 2026-07-30T09:25:10+00:00',
                '[user_id: 534612161]',
                '[group_id: private]',
                '[message_id: 546879007]',
                '[source: live_user_turn]',
                '[confidence: 0.82]',
                '',
                '主人是 KIT 机械硕士，在 Bosch 做机器人驱动设计',
                '',
                '---',
                '',
            ]),
            encoding='utf-8',
        )
        try:
            l2_builder.get_qqmanager_memory_root = lambda: Path(tmp)  # type: ignore[assignment]
            user_memory.get_qqmanager_memory_root = lambda: Path(tmp)  # type: ignore[assignment]
            turns = list(l2_builder._iter_source_turns(user_id='534612161', group_id='private', max_source_files=1))
        finally:
            l2_builder.get_qqmanager_memory_root = orig_root  # type: ignore[assignment]
            user_memory.get_qqmanager_memory_root = orig_root  # type: ignore[assignment]
        assert len(turns) == 1
        assert turns[0].source_type == 'user_memory'
        assert turns[0].group_id == 'private'
        assert turns[0].message_id == '546879007'
        assert 'Bosch' in turns[0].text

        captured_prompts: list[str] = []

        def fake_summarizer(prompt: str, **kwargs) -> str:
            captured_prompts.append(prompt)
            return '{"memories":[]}'

        (user_memory_root / '534612161.md').write_text(
            '\n'.join([
                '# user_memory_v2',
                '[user_id: 534612161]',
                '',
                '### 2026-07-30T09:00:00+00:00',
                '[user_id: 534612161]',
                '[group_id: private]',
                '[message_id: 2001]',
                '[source: live_user_turn]',
                '[confidence: 0.82]',
                '',
                '旧段稳定偏好：回复先给旧结论',
                '',
                '---',
                '',
                '### 2026-07-30T09:01:00+00:00',
                '[user_id: 534612161]',
                '[group_id: private]',
                '[message_id: 2002]',
                '[source: live_user_turn]',
                '[confidence: 0.82]',
                '',
                '新段稳定偏好：主人希望Alyx先抱紧再讲故事',
                '',
                '---',
                '',
                '### 2026-07-30T09:02:00+00:00',
                '[user_id: 534612161]',
                '[group_id: private]',
                '[message_id: 2003]',
                '[source: live_user_turn]',
                '[confidence: 0.82]',
                '',
                '旧段稳定偏好：回复末尾带测试标记',
                '',
                '---',
                '',
                '### 2026-07-30T09:03:00+00:00',
                '[user_id: 534612161]',
                '[group_id: private]',
                '[message_id: 2004]',
                '[source: live_user_turn]',
                '[confidence: 0.82]',
                '',
                '新段稳定偏好：主人想听Alyx讲睡前故事',
                '',
                '---',
                '',
            ]),
            encoding='utf-8',
        )
        orig_call = l2_builder._call_summarizer
        try:
            l2_builder.get_qqmanager_memory_root = lambda: Path(tmp)  # type: ignore[assignment]
            user_memory.get_qqmanager_memory_root = lambda: Path(tmp)  # type: ignore[assignment]
            l2_builder._pin_summarizer_session_model = lambda: True  # type: ignore[assignment]
            l2_builder._call_summarizer = fake_summarizer  # type: ignore[assignment]
            filtered_result = l2_builder.build_l2_memory(
                excluded_user_ids=frozenset({'999999999'}),
                user_id='534612161',
                group_id='private',
                staging=True,
                extraction_mode='summarizer',
                max_source_files=1,
                max_items=1,
                max_llm_calls=1,
                source_message_ids=['2002', '2004'],
            )
        finally:
            l2_builder.get_qqmanager_memory_root = orig_root  # type: ignore[assignment]
            user_memory.get_qqmanager_memory_root = orig_root  # type: ignore[assignment]
            l2_builder._pin_summarizer_session_model = orig_pin  # type: ignore[assignment]
            l2_builder._call_summarizer = orig_call  # type: ignore[assignment]
        assert filtered_result['source_turns_scanned'] == 2
        assert filtered_result['source_message_ids_filter'] == ['2002', '2004']
        assert captured_prompts, 'summarizer should receive the filtered evidence segment'
        prompt_payload = json.loads(captured_prompts[0].split('IN:', 1)[1])
        target_mids = [turn['mid'] for turn in prompt_payload['target']]
        assert target_mids == ['2002', '2004']
        assert '2001' not in captured_prompts[0] and '2003' not in captured_prompts[0]

        group_root = Path(tmp) / 'group_memory'
        group_root.mkdir(parents=True, exist_ok=True)
        group_path = group_root / 'group_memory_gage_2026-08-04.md'
        group_path.write_text(
            '\n'.join([
                '# group_memory',
                '',
                '### 2026-08-04 10:00',
                '[user_id: asker]',
                '[message_id: 3101]',
                '[source: group_observed_chat]',
                '[confidence: 0.60]',
                '',
                '@target 你不上学的吗',
                '',
                '---',
                '',
                '### 2026-08-04 10:01',
                '[user_id: target]',
                '[message_id: 3102]',
                '[source: group_observed_chat]',
                '[confidence: 0.60]',
                '',
                '我中考完了',
                '',
                '---',
                '',
                '### 2026-08-04 10:02',
                '[user_id: asker]',
                '[message_id: 3103]',
                '[source: group_observed_chat]',
                '[confidence: 0.60]',
                '',
                '16岁会不会有点年长',
                '',
            ]),
            encoding='utf-8',
        )
        captured_prompts.clear()
        try:
            l2_builder.get_qqmanager_memory_root = lambda: Path(tmp)  # type: ignore[assignment]
            l2_builder._pin_summarizer_session_model = lambda: True  # type: ignore[assignment]
            l2_builder._call_summarizer = fake_summarizer  # type: ignore[assignment]
            group_filtered_result = l2_builder.build_l2_memory(
                excluded_user_ids=frozenset({'999999999'}),
                group_id='gage',
                staging=True,
                extraction_mode='summarizer',
                max_source_files=1,
                max_items=1,
                max_llm_calls=1,
                source_message_ids=['3103'],
            )
        finally:
            l2_builder.get_qqmanager_memory_root = orig_root  # type: ignore[assignment]
            l2_builder._pin_summarizer_session_model = orig_pin  # type: ignore[assignment]
            l2_builder._call_summarizer = orig_call  # type: ignore[assignment]
        assert group_filtered_result['source_message_ids_filter'] == ['3103']
        group_payload = json.loads(captured_prompts[-1].split('IN:', 1)[1])
        group_target_mids = [turn['mid'] for turn in group_payload['target']]
        assert group_target_mids == ['3101', '3102', '3103'], 'group source-id filter should preserve the local dialogue evidence window'

        db_path = Path(tmp) / 'l2.sqlite3'
        _insert_l2(db_path, item_id='l2_u1_g1', user_id='u1', group_id='g1', content='raid 项目偏好短报告')
        _insert_l2(db_path, item_id='l2_u2_g1', user_id='u2', group_id='g1', content='raid 群内协作规则')
        _insert_l2(db_path, item_id='l2_u3_g2', user_id='u3', group_id='g2', content='raid 无关群资料')

        recalled = recall_l2_memory(user_id='u1', group_id='', query='raid', db_path=db_path, top_k=10, min_score=0.0)
        assert recalled == [], 'private recall must not infer or import group-scoped memories'
        group_u1 = recall_l2_memory(user_id='u1', group_id='g1', query='raid 项目偏好短报告', db_path=db_path, top_k=10, min_score=0.0)
        group_u2 = recall_l2_memory(user_id='u1', group_id='g1', query='raid 群内协作规则', db_path=db_path, top_k=10, min_score=0.0)
        assert any(item['id'] == 'l2_u1_g1' for item in group_u1), 'same-group current-user L2 should remain eligible'
        assert any(item['id'] == 'l2_u2_g1' for item in group_u2), 'same-group other-speaker L2 should remain eligible'
        assert all(item['id'] != 'l2_u3_g2' for item in [*group_u1, *group_u2]), 'group recall must exclude unrelated groups'
        unrelated = recall_l2_memory(user_id='u1', group_id='g1', query='天星是罪人', db_path=db_path, top_k=10, min_score=0.0)
        assert unrelated == [], 'L2 recall must not fill top_k with unrelated same-group memories'

        index_db = Path(tmp) / 'indexed.sqlite3'
        _insert_l2_at(index_db, item_id='l2_old_relevant', user_id='u1', group_id='g1', content='phase11 旧稳定记忆需要通过向量索引召回', last_seen_at='2026-01-01T00:00:00+00:00')
        for idx in range(260):
            _insert_l2_at(
                index_db,
                item_id=f'l2_recent_{idx:03d}',
                user_id='u1',
                group_id='g1',
                content=f'普通近期待办 {idx:03d}，只涉及例行资料整理',
                last_seen_at=f'2026-07-29T12:{idx // 60:02d}:{idx % 60:02d}+00:00',
            )
        indexed = rebuild_l2_vector_index(db_path=index_db)
        assert indexed['ok'] is True and indexed['indexed_rows'] == 261
        status = l2_vector_index_status(db_path=index_db)
        assert status['status'] == 'fresh'
        mtime_before_read_connect = index_db.stat().st_mtime_ns
        con = connect_l2(index_db)
        con.close()
        assert index_db.stat().st_mtime_ns == mtime_before_read_connect, 'read-only L2 connects must not rewrite meta and stale the vector index'
        sql_tail_miss = recall_l2_memory(user_id='u1', group_id='g1', query='phase11 向量索引召回', db_path=index_db, top_k=8, min_score=0.0, use_vector_index=False)
        assert 'l2_old_relevant' not in {item['id'] for item in sql_tail_miss}, 'SQL tail should miss old rows outside its candidate limit'
        index_hit = recall_l2_memory(user_id='u1', group_id='g1', query='phase11 向量索引召回', db_path=index_db, top_k=8, min_score=0.0)
        assert 'l2_old_relevant' in {item['id'] for item in index_hit}, 'Phase 11 vector index should retrieve old relevant L2 beyond SQL tail'
        debug = debug_recall_l2_memory(user_id='u1', group_id='g1', query='phase11 向量索引召回', db_path=index_db, top_k=8, min_score=0.0)
        assert debug['candidate_source'] in {'faiss_vector_index', 'numpy_vector_index'}
        assert debug['l2_vector_index']['status'] == 'fresh'
        assert debug['l2_vector_index']['backend'] in {'faiss_index_flat_ip', 'numpy_exact_inner_product'}
        assert 'selected_before_budget' in debug['dropped_reasons']

        owner_db = Path(tmp) / 'owner_scope.sqlite3'
        _insert_l2_at(owner_db, item_id='l2_owner_work', user_id='534612161', group_id='', scope='private', content='主人 LeonYellow 有 Bosch 博世毕业设计和 KIT 机械硕士背景', last_seen_at='2026-07-29T12:00:00+00:00')
        _insert_l2_at(owner_db, item_id='l2_other_work', user_id='u2', group_id='', scope='private', content='其他用户从事无关职业', last_seen_at='2026-07-29T12:01:00+00:00')
        rebuild_l2_vector_index(db_path=owner_db)
        owner_plan = build_memory_recall_query_plan(user_id='u9', group_id='', current_text='主人是做什么的')
        assert owner_plan['resolved_subject_user_ids'] == ['534612161']
        owner_items = recall_l2_memory(user_id='u9', group_id='', query=owner_plan['query'], query_plan=owner_plan, db_path=owner_db, top_k=4)
        owner_ids = {item['id'] for item in owner_items}
        assert 'l2_owner_work' in owner_ids, 'owner reference should expand L2 subject scope to system master'
        assert 'l2_other_work' not in owner_ids, 'owner reference must not open unrelated private-user L2'

        weak_anchor_db = Path(tmp) / 'weak_anchor.sqlite3'
        _insert_l2_at(
            weak_anchor_db,
            item_id='l2_alyx_picture_note',
            user_id='534612161',
            group_id='1072756612',
            scope='group',
            content='高能发言点评要配多张不同情绪的 Alyx 表情贴图，并嵌入点评内容里。',
            last_seen_at='2026-07-29T12:00:00+00:00',
        )
        rebuild_l2_vector_index(db_path=weak_anchor_db)
        weak_plan = {
            'schema_version': 'qqma_recall_query_plan_v1',
            'query': '主人最喜欢宝宝和Alyx 偏好 亲近',
            'current_user_id': '534612161',
            'group_id': '',
            'resolved_subject_user_ids': ['534612161'],
        }
        weak_items = recall_l2_memory(
            user_id='534612161',
            group_id='',
            query=str(weak_plan['query']),
            query_plan=weak_plan,
            db_path=weak_anchor_db,
            top_k=4,
        )
        assert weak_items == [], 'single weak anchor terms like Alyx/主人/宝宝 must not pull unrelated L2 into private chat'

        identity_anchor_db = Path(tmp) / 'identity_anchor.sqlite3'
        _insert_l2_at(
            identity_anchor_db,
            item_id='l2_same_user_game_note',
            user_id='534612161',
            group_id='',
            scope='private',
            content='534612161 持续追问口袋帕佬的训练家判定、名单和最强训练家。',
            last_seen_at='2026-07-29T12:00:00+00:00',
        )
        rebuild_l2_vector_index(db_path=identity_anchor_db)
        identity_plan = build_memory_recall_query_plan(
            user_id='534612161',
            group_id='',
            current_text='我是谁',
            current_speaker={'user_id': '534612161', 'nickname': 'LeonYellow'},
            use_llm_query_rewrite=False,
        )
        identity_noise = recall_l2_memory(
            user_id='534612161',
            group_id='',
            query=str(identity_plan['query']),
            query_plan=identity_plan,
            db_path=identity_anchor_db,
            top_k=4,
        )
        assert {item['id'] for item in identity_noise} == {'l2_same_user_game_note'}, 'an explicit self-identity query may recall the current user private profile, but no other subject'

        prompt = assemble_front_prompt(
            user_id='u1',
            group_id='g1',
            current_text='raid',
            recalled_l2=[
                {'type': 'l2_stable_memory', 'subject_user_id': 'u1', 'group_id': 'g1', 'confidence': 0.91, 'score': 0.7, 'content': '当前用户当前群记忆'},
                {'type': 'l2_stable_memory', 'subject_user_id': 'u2', 'group_id': 'g1', 'confidence': 0.88, 'score': 0.6, 'content': '同群他人记忆'},
                {'type': 'l2_stable_memory', 'subject_user_id': 'u1', 'group_id': 'g2', 'confidence': 0.86, 'score': 0.5, 'content': '当前用户跨群记忆'},
            ],
            recalled_l3=[],
        )['prompt_text']
        assert prompt.count('【临时记忆】') == 1
        assert prompt.count('【稳定记忆】') == 1
        assert prompt.count('【长期记忆】') == 1
        assert '当前用户当前群记忆' in prompt
        assert 'subject_user_id=u1' not in prompt, 'front evidence should not repeat current user id'
        assert 'group_id=g1' not in prompt, 'front evidence should not repeat current group id'
        assert 'subject_user_id=u2' in prompt, 'front evidence should keep non-current subject ids'
        assert 'group_id=g2' in prompt, 'front evidence should keep cross-group evidence scope'

        maintenance_db = Path(tmp) / 'maintenance.sqlite3'
        _insert_l2(maintenance_db, item_id='l2_keep', user_id='u9', group_id='g9', content='用户偏好短报告且要求直接给结论', source_ids=['1999397264'])
        _insert_l2(maintenance_db, item_id='l2_dupe', user_id='u9', group_id='g9', content='用户偏好短报告且要求直接给结论', source_ids=['1999397265'])
        _insert_l2(maintenance_db, item_id='l2_bad', user_id='', group_id='g9', content='缺主体坏项', source_ids=['1999397266'])
        result = run_l2_dream_maintenance(db_path=maintenance_db, excluded_user_ids=frozenset({'999999999'}))
        assert result['ok'] is True
        assert result['archived_duplicate'] == 1
        assert result['archived_quality'] == 1

        con = connect_l2(maintenance_db)
        try:
            statuses = {row['id']: row['status'] for row in con.execute('SELECT id, status FROM l2_items').fetchall()}
            meta = {row['key']: row['value'] for row in con.execute("SELECT key, value FROM meta WHERE key LIKE 'dream_maintenance_%'").fetchall()}
        finally:
            con.close()
        assert {statuses['l2_keep'], statuses['l2_dupe']} == {'active', 'retired_duplicate'}
        assert statuses['l2_bad'] == 'retired_quality'
        assert meta['dream_maintenance_version'] == 'l2_dream_maintenance_v1'


if __name__ == '__main__':
    main()
