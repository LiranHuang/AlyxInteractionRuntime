from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'alyx_interaction_runtime'))

from plugins.memory import build_l3_user_profile as l3
from plugins.memory import build_l2_memory as l2
from plugins.memory import recall_l3_user_profile as recall_l3
from plugins.memory.recall_l3_user_profile import recall_l3_user_profile
from plugins.memory.build_l2_memory import (
    L2Item,
    VECTOR_DIMENSIONS,
    _l2_quality_reject_reason,
    connect_l2,
)


def _insert_l2(path: Path, *, item_id: str, user_id: str, content: str, group_id: str = '1072756612', confidence: float = 0.91, metadata: dict | None = None) -> None:
    embedding = [0.0] * VECTOR_DIMENSIONS
    embedding[0] = 1.0
    con = connect_l2(path)
    try:
        con.execute(
            '''
            INSERT INTO l2_items (
                id, content, subject_user_id, group_id, scope, confidence,
                source_type, source_ids_json, metadata_json, created_at, last_seen_at,
                quality_flags_json, embedding_json, source_hash, status
            )
            VALUES (?, ?, ?, ?, 'group', ?, 'l2_summarizer', ?, ?, '2026-07-29T12:00:00+00:00',
                    '2026-07-29T12:00:00+00:00', ?, ?, ?, 'active')
            ''',
            (
                item_id,
                content,
                user_id,
                group_id,
                confidence,
                json.dumps([f'source-{item_id}'], ensure_ascii=False),
                json.dumps(metadata or {}, ensure_ascii=False),
                json.dumps(['llm_summarizer', 'model:gpt-5.4-mini'], ensure_ascii=False),
                json.dumps(embedding, ensure_ascii=False, separators=(',', ':')),
                item_id.replace('l2_', '', 1),
            ),
        )
        con.commit()
    finally:
        con.close()


def test_l2_builders_reject_missing_identity_and_filter_current_account(tmp_path: Path) -> None:
    output = tmp_path / 'l2.sqlite3'
    result = l2.build_l2_memory(db_path=output, source_records=[], extraction_mode='deterministic')
    assert result == {'ok': False, 'reason': 'self_identity_unavailable'}
    assert not output.exists()
    result = l2.run_l2_dream_maintenance(db_path=output)
    assert result == {'ok': False, 'reason': 'self_identity_unavailable'}
    assert not output.exists()
    result = l2.run_l2_semantic_quality_review(db_path=output)
    assert result == {'ok': False, 'reason': 'self_identity_unavailable'}
    assert not output.exists()
    turn = l2.SourceTurn('2026-01-01', '2267236706', '123', '10001', 'group_memory', 'a', 0.9, '我喜欢学习新的技术内容。')
    assert l2._clean_turn_for_llm(turn, excluded_user_ids=frozenset({'2267236706'})) is None
    assert l2._clean_turn_for_llm(turn, excluded_user_ids=frozenset({'10002'})) is not None
    item = l2.L2Item('l2_test', '喜欢学习新的技术内容。', '2267236706', '123', 'group', 0.9, 'l2_summarizer', ['10001'], '2026-01-01', '2026-01-01', [], [])
    assert l2._l2_quality_reject_reason(item, set(), excluded_user_ids=frozenset({'2267236706'})) == 'bot_subject'
    assert l2._l2_quality_reject_reason(item, set(), excluded_user_ids=frozenset({'10002'})) != 'bot_subject'
    records = [
        {'message_id': '10001', 'user_id': '10002', 'group_id': '123', 'text': '你好'},
        {'message_id': '10002', 'user_id': '2267236706', 'group_id': '123', 'text': '你好'},
    ]
    result = l2.build_l2_memory(
        excluded_user_ids=frozenset({'10002'}), db_path=output, group_id='123',
        source_records=records, extraction_mode='deterministic', staging=True,
    )
    assert result['ok'] and result['source_turns_scanned'] == 1


def test_memory_plugin_supplies_current_adapter_identity_to_l2(monkeypatch) -> None:
    from types import SimpleNamespace
    from alyx_plugin_sdk import PluginServices
    from plugins.memory.plugin import MemoryPlugin

    calls = []
    monkeypatch.setattr(l2, 'build_l2_memory', lambda **kwargs: calls.append(kwargs) or {'ok': True})
    plugin = MemoryPlugin()
    plugin.setup(PluginServices(framework=SimpleNamespace(self_user_ids=lambda: {'10002'})))
    assert plugin.service.build_group_batch_l2(batch={'group_id': '123'})['ok']
    assert plugin.service.build_triggered_l2(item={'subject_user_id': '10001'}, policy={})['ok']
    assert [call['excluded_user_ids'] for call in calls] == [frozenset({'10002'}), frozenset({'10002'})]
    missing = MemoryPlugin().service
    data = {'memory_build': {'l2_lifecycle': {'last_run_at': 1}}}
    data, result = missing.process_l2_lifecycle(data, 50000)
    assert result == {'ok': False, 'reason': 'self_identity_unavailable'}
    assert data['memory_build']['l2_lifecycle']['last_run_at'] == 1


def test_l3_builders_use_current_adapter_identity(tmp_path: Path) -> None:
    db_path = tmp_path / 'l2.sqlite3'
    l2.connect_l2(db_path).close()
    old_bot = '2267236706'
    for self_id, expected in [('10001', 1), (old_bot, 0)]:
        result = l3.build_l3_user_profiles_batch(
            user_ids=[old_bot], excluded_user_ids={self_id}, db_path=db_path,
            output_root=tmp_path / self_id, mode='deterministic', refresh_kg=False,
        )
        assert result['ok'] and result['users_seen'] == expected
    out = tmp_path / 'missing-identity'
    result = l3.build_l3_user_profiles_batch(
        user_ids=[old_bot], excluded_user_ids=set(), db_path=db_path, output_root=out,
    )
    assert result == {'ok': False, 'error': 'self_identity_unavailable'}
    assert not out.exists()
    result = l3.build_l3_user_profiles(excluded_user_ids=set(), db_path=db_path, output_root=out)
    assert result == {'ok': False, 'error': 'self_identity_unavailable'}
    assert not out.exists()


def test_incremental_profile_replaces_all_claims_from_refreshed_l2_id(tmp_path: Path) -> None:
    db_path = tmp_path / 'l2.sqlite3'
    _insert_l2(db_path, item_id='l2_phone', user_id='1736651719', content='1736651719使用苹果设备，并强烈厌恶苹果公司。')
    _insert_l2(db_path, item_id='l2_other', user_id='1736651719', content='1736651719偏好直接交流。')
    existing = {
        'stable_facts': [{
            'id': 'l3_old_phone', 'type': 'stable_facts', 'text': '1736651719使用OPPO A5手机。',
            'status': 'active', 'evidence_l2_ids': ['l2_phone'],
        }],
        'preferences': [{
            'id': 'l3_other', 'type': 'preferences', 'text': '偏好直接交流。',
            'status': 'active', 'evidence_l2_ids': ['l2_other'],
        }],
    }
    new_phone = {
        'id': 'l3_new_phone', 'type': 'preferences', 'text': '强烈厌恶苹果公司。',
        'status': 'active', 'evidence_l2_ids': ['l2_phone'],
    }
    merged = l3._merge_existing_profile_sections(
        sections={section: ([new_phone] if section == 'preferences' else []) for section in l3.SECTIONS},
        existing_profile=existing,
        source_db=db_path,
        max_items=16,
        refreshed_l2_ids={'l2_phone'},
    )
    texts = [item['text'] for values in merged.values() for item in values]
    assert '1736651719使用OPPO A5手机。' not in texts
    assert '强烈厌恶苹果公司。' in texts
    assert '偏好直接交流。' in texts


def test_exact_group_queue_settles_only_requested_facts_and_preserves_profile_claims(tmp_path: Path) -> None:
    db_path = tmp_path / 'l2.sqlite3'
    group_root = tmp_path / 'groups'
    group_root.mkdir()

    def item(fact_id: str, content: str, *, subject: str = '', group: str = 'g1') -> L2Item:
        return L2Item(
            id=fact_id,
            content=content,
            subject_user_id=subject,
            group_id=group,
            scope='group',
            confidence=0.9,
            source_type='test',
            source_ids=[f'source-{fact_id}'],
            created_at='2026-10-26T00:00:00+00:00',
            last_seen_at='2026-10-26T00:00:00+00:00',
            quality_flags=['test'],
            embedding=[1.0, 0.0],
            metadata={'memory_kind': l2.MEMORY_KIND_GROUP_LEXICON},
        )

    required_ids = ['l2_required_a', 'l2_required_b', 'l2_required_c']
    source_items = [
        item('l2_prior', '群内长期规则：发布前需要审核。'),
        item(required_ids[0], '本群把“键帽”用作贱猫的语境词。'),
        item(required_ids[1], '本群把“键盘”用作贱猫的语境词。'),
        item(required_ids[2], '本群把“键鼠”用作贱猫的语境词。'),
        item('l2_unrelated', '本群常聊 WOTB。'),
        item('l2_wrong_group', '其他群规则。', group='g2'),
        item('l2_user_owned', '用户个人偏好。', subject='u1'),
    ]
    for source_item in source_items:
        _insert_l2(
            db_path,
            item_id=source_item.id,
            user_id=source_item.subject_user_id,
            content=source_item.content,
            group_id=source_item.group_id,
            metadata=source_item.metadata,
        )
    con = connect_l2(db_path)
    try:
        for source_item in source_items:
            l2._enqueue_l3_consumer_jobs(con, fact_id=source_item.id, revision=1, created_at=source_item.last_seen_at)
        con.commit()
    finally:
        con.close()
    work = l2.pending_l3_group_profile_work(db_path=db_path, max_groups=1, max_facts_per_group=24)
    assert work[0]['group_id'] == 'g1'
    assert set(required_ids).issubset(set(work[0]['fact_ids']))
    assert 'l2_user_owned' not in work[0]['fact_ids']
    (group_root / 'g1.json').write_text(json.dumps({
        'schema_version': l3.GROUP_SCHEMA_VERSION,
        'group_id': 'g1',
        'rules': [{
            'id': 'l3_prior', 'type': 'rules', 'text': '群内长期规则：发布前需要审核。',
            'status': 'active', 'confidence': 0.9, 'evidence_l2_ids': ['l2_prior'],
        }],
        **{section: [] for section in l3.GROUP_SECTIONS if section != 'rules'},
        'evidence': {'l2_item_ids': ['l2_prior'], 'source_ids': [], 'subject_user_ids': []},
    }, ensure_ascii=False), encoding='utf-8')

    old_call = l3._call_l3_extractor
    l3._call_l3_extractor = lambda *_args, **_kwargs: json.dumps({
        'rules': [{'text': '本群语境词“键帽”用于理解内部称呼。', 'confidence': 0.9, 'evidence_l2_ids': [required_ids[0]]}],
        'atmosphere': [], 'topics': [], 'boundaries': [], 'relationships': [], 'stable_facts': [], 'conflicts': [],
        'not_promotable': [
            {'l2_id': required_ids[1], 'reason': 'duplicate_lexicon'},
            {'l2_id': required_ids[2], 'reason': 'duplicate_lexicon'},
        ],
    }, ensure_ascii=False)
    try:
        result = l3.build_l3_group_profiles(
            group_id='g1', db_path=db_path, output_root=group_root, mode=l3.EXTRACTION_MODE_LLM,
            min_l2_items=1, max_l2_items_per_group=3, max_llm_calls=1, refresh_kg=False,
            required_group_fact_ids=required_ids,
        )
    finally:
        l3._call_l3_extractor = old_call
    assert result['required_group_facts'] == 3
    assert result['l2_items_represented'] == 1
    assert result['l2_items_not_promotable'] >= 0
    profile = json.loads((group_root / 'g1.json').read_text(encoding='utf-8'))
    assert any(entry['text'] == '群内长期规则：发布前需要审核。' for entry in profile['rules'])
    con = connect_l2(db_path)
    try:
        statuses = {
            str(row['l2_fact_id']): (str(row['status']), str(row['output_refs_json']))
            for row in con.execute("SELECT l2_fact_id, status, output_refs_json FROM l3_consumer_jobs WHERE consumer = 'profile_abstractor'")
        }
    finally:
        con.close()
    assert all(statuses[fact_id][0] == 'processed' for fact_id in required_ids), statuses
    assert 'represented:l3_group_profile:g1:l2_required_a' in statuses['l2_required_a'][1]
    assert statuses['l2_unrelated'][0] == 'pending'
    assert statuses['l2_wrong_group'][0] == 'pending'
    assert statuses['l2_user_owned'][0] == 'pending'

    before_stale = (group_root / 'g1.json').read_text(encoding='utf-8')
    stale_calls: list[str] = []
    l3._call_l3_extractor = lambda *args, **_kwargs: stale_calls.append(str(args[0])) or '{}'
    try:
        stale = l3.build_l3_group_profiles(
            group_id='g1', db_path=db_path, output_root=group_root, mode=l3.EXTRACTION_MODE_LLM,
            min_l2_items=1, max_l2_items_per_group=1, max_llm_calls=1, refresh_kg=False,
            required_group_fact_ids=['l2_wrong_group'],
        )
    finally:
        l3._call_l3_extractor = old_call
    assert stale['groups_built'] == 0
    assert stale_calls == []
    assert (group_root / 'g1.json').read_text(encoding='utf-8') == before_stale

    _insert_l2(db_path, item_id='l2_structural', user_id='', content='', group_id='g1')
    con = connect_l2(db_path)
    try:
        l2._enqueue_l3_consumer_jobs(con, fact_id='l2_structural', revision=1, created_at='2026-10-26T00:00:00+00:00')
        con.commit()
    finally:
        con.close()
    profile = json.loads((group_root / 'g1.json').read_text(encoding='utf-8'))
    profile['stable_facts'].append({
        'id': 'l3_structural', 'type': 'stable_facts', 'text': '应被拒绝的旧群结论。',
        'status': 'active', 'confidence': 0.9, 'evidence_l2_ids': ['l2_structural'],
    })
    (group_root / 'g1.json').write_text(json.dumps(profile, ensure_ascii=False), encoding='utf-8')
    structural_calls: list[str] = []
    l3._call_l3_extractor = lambda *args, **_kwargs: structural_calls.append(str(args[0])) or '{}'
    try:
        structural = l3.build_l3_group_profiles(
            group_id='g1', db_path=db_path, output_root=group_root, mode=l3.EXTRACTION_MODE_LLM,
            min_l2_items=1, max_l2_items_per_group=1, max_llm_calls=1, refresh_kg=False,
            required_group_fact_ids=['l2_structural'],
        )
    finally:
        l3._call_l3_extractor = old_call
    assert structural_calls == []
    assert structural['l2_items_not_promotable'] == 1
    profile = json.loads((group_root / 'g1.json').read_text(encoding='utf-8'))
    assert not any('应被拒绝的旧群结论。' == entry.get('text') for entry in profile['stable_facts'])
    con = connect_l2(db_path)
    try:
        structural_status = con.execute(
            "SELECT status FROM l3_consumer_jobs WHERE consumer = 'profile_abstractor' AND l2_fact_id = 'l2_structural'"
        ).fetchone()
    finally:
        con.close()
    assert structural_status['status'] == 'processed'


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        test_incremental_profile_replaces_all_claims_from_refreshed_l2_id(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_exact_group_queue_settles_only_requested_facts_and_preserves_profile_claims(Path(tmp))
    recall_l3.embed_text = lambda _text: [1.0] + [0.0] * (VECTOR_DIMENSIONS - 1)  # type: ignore[assignment]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db_path = root / 'qqma_memory_v2_l2.sqlite3'
        output_root = root / 'user_profile_v2'
        _insert_l2(
            db_path,
            item_id='l2_a',
            user_id='534612161',
            content='用户偏好短直接回复，并希望阶段报告保持简洁。',
            metadata={'identity_version': 'qqma_identity_alias_v1', 'user_name': 'LeonCard', 'nickname': 'LeonNick', 'aliases': ['LeonCard', 'LeonNick']},
        )
        _insert_l2(db_path, item_id='l2_b', user_id='534612161', content='用户明确不要把旧画像结构当作长期画像 owner。')
        _insert_l2(
            db_path,
            item_id='l2_game_state',
            user_id='534612161',
            content='534612161 持续追问口袋帕佬的训练家判定、名单和最强训练家，并倾向用是否持有帕佬来定义训练家。',
        )
        _insert_l2(
            db_path,
            item_id='l2_agent_output_incident',
            user_id='534612161',
            content='593405016认为“sbenmo”像是在骂自己，因为其名字是enmo；不喜欢别人反复让Alyx发这个词。',
            group_id='1138387946',
        )
        _insert_l2(
            db_path,
            item_id='l2_operational_runtime',
            user_id='534612161',
            content='534612161要求WOTB账号绑定和识别先走API，API返回0时改用网页前端渲染按名片昵称强制查询并返回结果。',
            group_id='1072756612',
        )

        agent_output_item = L2Item(
            id='l2_agent_output_incident',
            content='593405016认为“sbenmo”像是在骂自己，因为其名字是enmo；不喜欢别人反复让Alyx发这个词。',
            subject_user_id='593405016',
            group_id='1138387946',
            scope='group',
            confidence=0.94,
            source_type='l2_summarizer',
            source_ids=['1640817646'],
            created_at='2026-08-02T05:36:42+00:00',
            last_seen_at='2026-08-02T05:36:42+00:00',
            quality_flags=['llm_summarizer'],
            embedding=[],
        )
        assert _l2_quality_reject_reason(agent_output_item, set()) == 'agent_output_incident'
        operational_runtime_item = L2Item(
            id='l2_operational_runtime',
            content='534612161要求WOTB账号绑定和识别先走API，API返回0时改用网页前端渲染按名片昵称强制查询并返回结果。',
            subject_user_id='534612161',
            group_id='1072756612',
            scope='group',
            confidence=0.98,
            source_type='l2_summarizer',
            source_ids=['957890544'],
            created_at='2026-08-02T10:54:37+00:00',
            last_seen_at='2026-08-02T10:54:37+00:00',
            quality_flags=['llm_summarizer'],
            embedding=[],
        )
        assert _l2_quality_reject_reason(operational_runtime_item, set()) == 'operational_runtime_instruction'
        reusable_preference = L2Item(
            id='l2_reusable_preference',
            content='593405016偏好Alyx直接、露骨、调戏式亲密表达。',
            subject_user_id='593405016',
            group_id='1138387946',
            scope='group',
            confidence=0.94,
            source_type='l2_summarizer',
            source_ids=['1640817647'],
            created_at='2026-08-02T05:36:42+00:00',
            last_seen_at='2026-08-02T05:36:42+00:00',
            quality_flags=['llm_summarizer'],
            embedding=[],
        )
        assert _l2_quality_reject_reason(reusable_preference, set()) == ''
        assert l3._classify_l3_lifespan_text(
            '534612161要求WOTB账号绑定和识别先走API，API返回0时改用网页前端渲染按名片昵称强制查询并返回结果。'
        ) == ('mid_term', 'operational_runtime_instruction')
        assert l3._classify_l3_lifespan_text('本周上传已重新开放，同时需要补充 L 团进度。') == (
            'mid_term',
            'short_mid_term_unstable_lifespan',
        )
        assert l3._classify_l3_lifespan_text('主人常用称呼/绑定名为 LeonYellow。') == (
            'long_term',
            'long_term_identity_or_fact',
        )
        assert l3._classify_l3_lifespan_text('对无关链接话题不想被拉扯，倾向直接进入正题。') == (
            'long_term',
            'long_term_policy_or_preference',
        )

        def fake_call(prompt: str, *, timeout_seconds: int, lane_name: str) -> str:
            assert lane_name == l3.L3_USER_PROFILE_LANE
            assert 'active L2' in prompt
            assert l3.L3_PROMOTION_BOUNDARY_PROMPT in prompt
            assert '"user_name":"LeonCard"' in prompt
            assert '"aliases":["LeonCard","LeonNick"]' in prompt
            assert 'l2_game_state' not in prompt
            assert 'l2_agent_output_incident' not in prompt
            assert 'l2_operational_runtime' not in prompt
            return json.dumps(
                {
                    'identity': [],
                    'preferences': [
                        {'text': '偏好简洁直接的阶段报告。', 'confidence': 0.9, 'evidence_l2_ids': ['l2_a']},
                        {'text': '【用户画像】旧 prompt marker 不应入库。', 'confidence': 0.99, 'evidence_l2_ids': ['l2_a']},
                    ],
                    'boundaries': [
                        {'text': '不要把旧画像结构作为长期画像 owner。', 'confidence': 0.88, 'evidence_l2_ids': ['l2_b']}
                    ],
                    'relationships': [
                        {'text': '缺证据条目必须拒绝。', 'confidence': 0.95, 'evidence_l2_ids': ['missing_l2']}
                    ],
                    'stable_facts': [
                        {'text': '用户持续关注口袋帕佬训练家判定。', 'confidence': 0.91, 'evidence_l2_ids': ['l2_game_state']},
                        {'text': '不喜欢别人反复让 Alyx 说“sbenmo”这类词。', 'confidence': 0.91, 'evidence_l2_ids': ['l2_agent_output_incident']},
                    ],
                    'conflicts': [],
                },
                ensure_ascii=False,
            )

        l3._call_l3_extractor = fake_call  # type: ignore[assignment]
        result = l3.build_l3_user_profiles(
            excluded_user_ids={'999999'},
            user_id='534612161',
            db_path=db_path,
            output_root=output_root,
            mode='llm',
            min_l2_items=2,
            max_llm_calls=1,
        )
        assert result['ok'] is True
        assert result['users_built'] == 1
        assert result['profile_items_accepted'] == 2
        assert result['profile_items_rejected'] == 4
        assert result['l2_items_skipped_not_promotable'] == 3

        profile_path = output_root / '534612161.json'
        profile = json.loads(profile_path.read_text(encoding='utf-8'))
        assert profile['schema_version'] == l3.SCHEMA_VERSION
        assert 'profile_items' not in profile
        assert profile['source']['type'] == 'qqma_memory_v2_l2_active'
        assert profile['source']['l2_db_name'] == 'qqma_memory_v2_l2.sqlite3'
        assert 'l2_db_path' not in profile['source']
        assert profile['preferences'][0]['evidence_l2_ids'] == ['l2_a']
        assert profile['boundaries'][0]['evidence_l2_ids'] == ['l2_b']
        assert profile['entity_index']['schema_version'] == 'qqma_l3_entity_index_v1'
        assert any(node['profile_item_ids'] for node in profile['entity_index']['nodes'])
        assert all(edge['type'] == 'entity_mentions_profile_item' for edge in profile['entity_index']['edges'])
        assert '【用户画像】' not in json.dumps(profile, ensure_ascii=False)
        assert '口袋帕佬' not in json.dumps(profile, ensure_ascii=False)
        assert 'sbenmo' not in json.dumps(profile, ensure_ascii=False)
        assert 'WOTB账号绑定' not in json.dumps(profile, ensure_ascii=False)

        _insert_l2(db_path, item_id='l2_c', user_id='1002', content='1002 偏好在群内先确认服务 health 再宣布修复完成。')
        _insert_l2(db_path, item_id='l2_d', user_id='1002', content='1002 不希望把一次性调试路径写进长期画像。')
        batch_calls: list[str] = []

        def fake_batch_call(prompt: str, *, timeout_seconds: int, lane_name: str) -> str:
            assert lane_name == l3.L3_USER_PROFILE_BATCH_LANE
            batch_calls.append(prompt)
            assert '批量抽象器' in prompt
            assert l3.L3_PROMOTION_BOUNDARY_PROMPT in prompt
            assert '"user_id":"534612161"' in prompt
            assert '"user_id":"1002"' in prompt
            assert 'l2_game_state' not in prompt
            return json.dumps(
                {
                    'users': [
                        {
                            'user_id': '534612161',
                            'identity': [],
                            'preferences': [
                                {'text': '偏好简洁直接的阶段报告。', 'confidence': 0.9, 'evidence_l2_ids': ['l2_a']}
                            ],
                            'boundaries': [
                                {'text': '不要把旧画像结构作为长期画像 owner。', 'confidence': 0.88, 'evidence_l2_ids': ['l2_b']}
                            ],
                            'relationships': [],
                            'stable_facts': [],
                            'conflicts': [],
                        },
                        {
                            'user_id': '1002',
                            'identity': [],
                            'preferences': [
                                {'text': '偏好先确认服务 health 再宣布修复完成。', 'confidence': 0.87, 'evidence_l2_ids': ['l2_c']}
                            ],
                            'boundaries': [
                                {'text': '不要把一次性调试路径写进长期画像。', 'confidence': 0.86, 'evidence_l2_ids': ['l2_d']}
                            ],
                            'relationships': [],
                            'stable_facts': [],
                            'conflicts': [],
                        },
                    ]
                },
                ensure_ascii=False,
            )

        l3._call_l3_extractor = fake_batch_call  # type: ignore[assignment]
        batch_result = l3.build_l3_user_profiles_batch(
            excluded_user_ids={'999999'},
            user_ids=['534612161', '1002'],
            db_path=db_path,
            output_root=output_root,
            mode='llm',
            min_l2_items=2,
            max_llm_calls=1,
        )
        assert batch_result['ok'] is True
        assert batch_result['users_built'] == 2
        assert batch_result['llm_calls_attempted'] == 1
        assert batch_result['llm_calls_succeeded'] == 1
        assert len(batch_calls) == 1
        assert (output_root / '1002.json').exists()
        batch_profile = json.loads((output_root / '1002.json').read_text(encoding='utf-8'))
        assert batch_profile['preferences'][0]['evidence_l2_ids'] == ['l2_c']
        assert batch_profile['boundaries'][0]['evidence_l2_ids'] == ['l2_d']

        group_output_root = root / 'group_profile_v2'

        def fake_group_call(prompt: str, *, timeout_seconds: int, lane_name: str) -> str:
            assert lane_name == l3.L3_GROUP_PROFILE_LANE
            assert 'L3 group_profile 抽象器' in prompt
            assert l3.L3_PROMOTION_BOUNDARY_PROMPT in prompt
            assert 'l2_game_state' not in prompt
            assert 'l2_operational_runtime' not in prompt
            return json.dumps(
                {
                    'rules': [
                        {'text': '群内记忆系统升级遵循不新增实体的边界。', 'confidence': 0.88, 'evidence_l2_ids': ['l2_b']}
                    ],
                    'atmosphere': [
                        {'text': '群内阶段报告偏好简洁直接。', 'confidence': 0.86, 'evidence_l2_ids': ['l2_a']}
                    ],
                    'topics': [],
                    'boundaries': [
                        {'text': '【长期记忆】旧 prompt marker 不应入库。', 'confidence': 0.95, 'evidence_l2_ids': ['l2_a']}
                    ],
                    'relationships': [
                        {'text': '缺证据条目必须拒绝。', 'confidence': 0.95, 'evidence_l2_ids': ['missing_l2']}
                    ],
                    'stable_facts': [],
                    'conflicts': [],
                },
                ensure_ascii=False,
            )

        l3._call_l3_extractor = fake_group_call  # type: ignore[assignment]
        group_result = l3.build_l3_group_profiles(
            group_id='1072756612',
            db_path=db_path,
            output_root=group_output_root,
            mode='llm',
            min_l2_items=1,
            max_llm_calls=1,
        )
        assert group_result['ok'] is True
        assert group_result['groups_built'] == 1
        assert group_result['profile_items_accepted'] == 2
        assert group_result['profile_items_rejected'] == 2
        assert group_result['l2_items_skipped_not_promotable'] == 2

        group_profile_path = group_output_root / '1072756612.json'
        group_profile = json.loads(group_profile_path.read_text(encoding='utf-8'))
        assert group_profile['schema_version'] == l3.GROUP_SCHEMA_VERSION
        assert group_profile['group_id'] == '1072756612'
        assert group_profile['source']['type'] == 'qqma_memory_v2_l2_group_active'
        assert 'user_id' not in group_profile
        assert 'profile_items' not in group_profile
        assert group_profile['rules'][0]['evidence_l2_ids'] == ['l2_b']
        assert group_profile['atmosphere'][0]['evidence_l2_ids'] == ['l2_a']
        assert group_profile['evidence']['subject_user_ids']
        assert group_profile['entity_index']['subject_type'] == 'group'
        assert group_profile['entity_index']['nodes']
        assert '【长期记忆】' not in json.dumps(group_profile, ensure_ascii=False)

        group_profile.pop('entity_index')
        group_profile_path.write_text(json.dumps(group_profile, ensure_ascii=False), encoding='utf-8')
        index_result = l3.rebuild_l3_entity_indexes(group_id='1072756612', profile_root=group_output_root)
        assert index_result['ok'] is True
        assert index_result['profiles_updated'] == 1
        refreshed_group_profile = json.loads(group_profile_path.read_text(encoding='utf-8'))
        assert refreshed_group_profile['entity_index']['schema_version'] == 'qqma_l3_entity_index_v1'

        rebuilt_profile = json.loads(profile_path.read_text(encoding='utf-8'))
        rebuilt_profile['entity_index'] = {
            'schema_version': 'qqma_l3_entity_index_v1',
            'nodes': [
                {
                    'id': 'poison_entity_index_node',
                    'name': 'entity_index_poison_runtime_source',
                    'profile_item_ids': [rebuilt_profile['preferences'][0]['id']],
                    'evidence_l2_ids': ['l2_a'],
                }
            ],
            'edges': [],
        }
        profile_path.write_text(json.dumps(rebuilt_profile, ensure_ascii=False), encoding='utf-8')
        kg_path = root / 'qqma_memory_v2_l3_kg.sqlite3'
        kg_result = l3.rebuild_l3_kg(kg_path=kg_path, user_root=output_root, group_root=group_output_root)
        assert kg_result['ok'] is True
        assert kg_result['schema_version'] == l3.L3_KG_SCHEMA_VERSION
        assert kg_result['nodes'] > 0
        assert kg_result['edges'] > 0
        kg_status = l3.l3_kg_status(kg_path=kg_path)
        assert kg_status['ok'] is True
        assert kg_status['nodes']['profile_item'] >= 1
        assert kg_status['nodes']['l2_item'] >= 1
        assert kg_status['edges']['entity_mentions_profile_item'] >= 1
        assert any(key.startswith('l2_item_') for key in kg_status['edges'])
        kg_con = l3.connect_l3_kg(kg_path)
        try:
            poison_count = kg_con.execute(
                "SELECT COUNT(*) FROM nodes WHERE name = 'entity_index_poison_runtime_source'"
            ).fetchone()[0]
            assert poison_count == 0
            profile_path_count = kg_con.execute("SELECT COUNT(*) FROM nodes WHERE profile_path != ''").fetchone()[0]
            assert profile_path_count == 0, 'L3 KG must not inject local profile file paths'
            legacy_node_count = kg_con.execute("SELECT COUNT(*) FROM nodes WHERE node_type = 'legacy_evidence'").fetchone()[0]
            legacy_edge_count = kg_con.execute("SELECT COUNT(*) FROM edges WHERE edge_type = 'profile_item_evidence_legacy'").fetchone()[0]
            assert legacy_node_count == 0 and legacy_edge_count == 0, 'L3 KG owner is L2-backed profile items only'
        finally:
            kg_con.close()
        lifecycle_before = l3.l2_kg_lifecycle_status(db_path=db_path)
        assert lifecycle_before['counts'].get('pending', 0) >= 1
        direct_result = l3.refresh_l3_kg_from_l2(kg_path=kg_path, db_path=db_path, max_items=10, only_pending=True, mark_processed=True, mode='deterministic')
        assert direct_result['ok'] is True
        assert direct_result['processed'] >= 1
        kg_con = l3.connect_l3_kg(kg_path)
        try:
            row = kg_con.execute("SELECT name, aliases_json, properties_json, terms_json FROM nodes WHERE node_type = 'subject_user' AND user_id = ? ORDER BY LENGTH(aliases_json) DESC", ('534612161',)).fetchone()
            assert row is not None
            assert row['name'] == '534612161'
            assert 'LeonCard' in row['aliases_json'], dict(row)
            assert 'LeonNick' in row['properties_json']
            assert '534612161' in row['terms_json']
        finally:
            kg_con.close()
        lifecycle_after = l3.l2_kg_lifecycle_status(db_path=db_path)
        assert lifecycle_after['counts'].get('pending', 0) == 0
        assert lifecycle_after['counts'].get('processed', 0) >= 1

        admin_before = l3.l3_kg_admin_report(kg_path=kg_path, db_path=db_path)
        assert admin_before['ok'] is True
        assert 'duplicate_node_groups' in admin_before
        dry_maintenance = l3.run_l3_kg_maintenance(kg_path=kg_path, db_path=db_path, dry_run=True)
        assert dry_maintenance['ok'] is True
        assert dry_maintenance['dry_run'] is True
        maintenance = l3.run_l3_kg_maintenance(kg_path=kg_path, db_path=db_path, dry_run=False)
        assert maintenance['ok'] is True
        assert maintenance['dry_run'] is False
        admin_after = l3.l3_kg_admin_report(kg_path=kg_path, db_path=db_path)
        assert admin_after['ok'] is True
        assert admin_after['duplicate_node_groups']['count'] <= admin_before['duplicate_node_groups']['count']
        export_path = root / 'kg_export.json'
        export_result = l3.export_l3_kg(output_path=export_path, kg_path=kg_path)
        assert export_result['ok'] is True
        imported_kg_path = root / 'kg_imported.sqlite3'
        import_result = l3.import_l3_kg(input_path=export_path, kg_path=imported_kg_path)
        assert import_result['ok'] is True
        assert l3.l3_kg_status(kg_path=imported_kg_path)['ok'] is True

        graph_db_path = root / 'qqma_memory_v2_l2_graph.sqlite3'
        _insert_l2(
            graph_db_path,
            item_id='l2_graph_a',
            user_id='534612161',
            content='Leon 喜欢简洁直接的项目阶段报告。',
            metadata={'user_name': 'LeonCard', 'aliases': ['LeonCard']},
        )
        _insert_l2(graph_db_path, item_id='l2_graph_b', user_id='534612161', content='这是一条没有长期知识的即时闲聊。')
        _insert_l2(
            graph_db_path,
            item_id='l2_graph_game_state',
            user_id='534612161',
            content='534612161 持续追问口袋帕佬训练家判定和最强训练家名单。',
        )
        graph_kg_path = root / 'qqma_memory_v2_l3_graph.sqlite3'
        graph_calls: list[str] = []

        def fake_graph_call(prompt: str, *, timeout_seconds: int) -> str:
            graph_calls.append(prompt)
            assert '知识图谱抽取器' in prompt
            assert l3.L3_PROMOTION_BOUNDARY_PROMPT in prompt
            assert '"user_name":"LeonCard"' in prompt
            assert 'l2_graph_game_state' not in prompt
            return json.dumps(
                {
                    'nodes': [
                        {
                            'temp_id': 'p1',
                            'label': 'Person',
                            'name': 'LeonCard',
                            'content': '用户 534612161',
                            'confidence': 0.9,
                            'user_id': '534612161',
                            'aliases': ['LeonCard'],
                            'source_l2_ids': ['l2_graph_a'],
                            'properties': {},
                        },
                        {
                            'temp_id': 'pref1',
                            'label': 'Preference',
                            'name': '简洁阶段报告',
                            'content': '偏好简洁直接的项目阶段报告。',
                            'confidence': 0.88,
                            'source_l2_ids': ['l2_graph_a'],
                            'properties': {},
                        },
                    ],
                    'edges': [
                        {'source': 'p1', 'target': 'pref1', 'relation': 'HAS_PREFERENCE', 'confidence': 0.86, 'source_l2_ids': ['l2_graph_a']}
                    ],
                },
                ensure_ascii=False,
            )

        l3._call_l3_graph_extractor = fake_graph_call  # type: ignore[assignment]
        graph_result = l3.refresh_l3_kg_from_l2(
            kg_path=graph_kg_path,
            db_path=graph_db_path,
            max_items=10,
            only_pending=True,
            mark_processed=True,
            mode='llm',
            max_llm_calls=1,
        )
        assert graph_result['ok'] is True
        assert graph_result['mode'] == 'llm'
        assert graph_result['llm_calls_attempted'] == 1
        assert graph_result['llm_calls_succeeded'] == 1
        assert graph_result['processed'] == 3
        assert graph_result['pending_retry'] == 0
        assert graph_result['no_graph_processed'] == 1
        assert graph_result['skipped_not_promotable'] == 1
        assert len(graph_calls) == 1
        graph_status = l3.l3_kg_status(kg_path=graph_kg_path)
        assert graph_status['nodes']['Person'] >= 1
        assert graph_status['nodes']['Preference'] >= 1
        assert graph_status['edges']['HAS_PREFERENCE'] >= 1
        graph_con = l3.connect_l3_kg(graph_kg_path)
        try:
            contaminated = graph_con.execute(
                "SELECT COUNT(*) FROM nodes WHERE name LIKE '%帕佬%' OR text LIKE '%帕佬%' OR terms_json LIKE '%帕佬%'"
            ).fetchone()[0]
            assert contaminated == 0
            person = graph_con.execute("SELECT name, aliases_json FROM nodes WHERE node_type = 'Person' AND user_id = ?", ('534612161',)).fetchone()
            assert person is not None
            assert person['name'] == '534612161'
            assert 'LeonCard' in person['aliases_json']
        finally:
            graph_con.close()
        graph_lifecycle = l3.l2_kg_lifecycle_status(db_path=graph_db_path)
        assert graph_lifecycle['counts'].get('processed', 0) == 3
        assert graph_lifecycle['counts'].get('pending', 0) == 0
        graph_health = l3.l3_kg_health_report(kg_path=graph_kg_path, db_path=graph_db_path)
        assert graph_health['ok'] is True
        assert graph_health['warnings'] == []
        assert graph_health['processed_details'].get('no_graph_processed') == 1
        assert graph_health['retry_rows_at_or_above_threshold'] == 0

        kb_root = root / 'knowledge_base'
        kb_root.mkdir(parents=True, exist_ok=True)
        (kb_root / '规则制度').mkdir(parents=True, exist_ok=True)
        (kb_root / '报告索引').mkdir(parents=True, exist_ok=True)
        (kb_root / '规则制度' / '通行规则.md').write_text('# 通行规则\n\n铁血军团通行规则要求成员遵守审核流程。', encoding='utf-8')
        (kb_root / '报告索引' / '模板.md').write_text('# 模板\n\n这是报告生成模板，不应自动进入长期召回。', encoding='utf-8')
        kb_chunk_index = root / 'kb_chunks.json'
        kb_chunk_index.write_text(
            json.dumps(
                {
                    'chunks': [
                        {
                            'chunk_id': '规则制度/通行规则.md#0',
                            'doc_id': '规则制度/通行规则.md',
                            'relative_path': '规则制度/通行规则.md',
                            'title': '通行规则',
                            'heading': '通行规则',
                            'text': '铁血军团通行规则要求成员遵守审核流程。',
                            'chunk_index': 0,
                            'keywords': ['铁血军团', '通行规则', '审核流程'],
                            'source_type': 'content',
                            'category': '规则制度',
                        },
                        {
                            'chunk_id': '报告索引/模板.md#0',
                            'doc_id': '报告索引/模板.md',
                            'relative_path': '报告索引/模板.md',
                            'title': '报告模板',
                            'heading': '模板',
                            'text': '报告生成模板材料。',
                            'chunk_index': 0,
                            'keywords': ['报告', '模板'],
                            'source_type': 'report',
                            'category': '报告索引',
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            encoding='utf-8',
        )
        old_kb_root = l3.get_qqmanager_memory_knowledge_root
        old_chunk_path = l3.CHUNK_INDEX_PATH
        old_rebuild = l3.rebuild_kb_index
        try:
            l3.get_qqmanager_memory_knowledge_root = lambda: kb_root  # type: ignore[assignment]
            l3.CHUNK_INDEX_PATH = kb_chunk_index  # type: ignore[assignment]
            l3.rebuild_kb_index = lambda: {'documents_indexed': 2, 'chunks_indexed': 2}  # type: ignore[assignment]
            kb_kg_path = root / 'qqma_memory_v2_l3_kb.sqlite3'
            kb_result = l3.refresh_l3_kg_from_knowledge_base(kg_path=kb_kg_path)
            assert kb_result['ok'] is True
            assert kb_result['chunks_indexed'] == 1
            assert kb_result['chunks_skipped'] == 1
            kb_status = l3.l3_kg_status(kg_path=kb_kg_path)
            assert kb_status['nodes']['knowledge_chunk'] == 1
            assert kb_status['knowledge_chunks_indexed'] == 1
            kb_con = l3.connect_l3_kg(kb_kg_path)
            try:
                row = kb_con.execute("SELECT text, properties_json FROM nodes WHERE node_type = 'knowledge_chunk'").fetchone()
                assert row is not None
                properties = json.loads(row['properties_json'])
                assert properties['source_ref'] == 'kb:规则制度/通行规则.md#chunk0'
                assert '/home/leon/' not in row['text']
                report_count = kb_con.execute("SELECT COUNT(*) FROM nodes WHERE text LIKE '%报告生成模板%'").fetchone()[0]
                assert report_count == 0
            finally:
                kb_con.close()
            kb_items = recall_l3_user_profile(
                user_id='534612161',
                query='铁血军团通行规则审核流程',
                profile_root=output_root,
                kg_db_path=kb_kg_path,
                top_k=6,
                min_score=0.0,
            )
            assert not any(item.get('source') == 'recall_l3_knowledge_base' for item in kb_items), kb_items
            assert all('/home/leon/' not in item['text'] for item in kb_items)
        finally:
            l3.get_qqmanager_memory_knowledge_root = old_kb_root  # type: ignore[assignment]
            l3.CHUNK_INDEX_PATH = old_chunk_path  # type: ignore[assignment]
            l3.rebuild_kb_index = old_rebuild  # type: ignore[assignment]


if __name__ == '__main__':
    main()
