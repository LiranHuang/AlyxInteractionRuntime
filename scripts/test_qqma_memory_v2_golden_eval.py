from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))

import qqma_memory_v2_golden_eval as golden
from qq_agent_service.app.qqma_memory_v2 import recall_l2_memory_hybrid as hybrid
from qq_agent_service.app.qqma_memory_v2.build_l2_memory import connect_l2


def _unit_vector(kind: str) -> list[float]:
    if kind == 'work':
        return [1.0, 0.0, 0.0]
    if kind == 'deer':
        return [0.0, 1.0, 0.0]
    return [0.0, 0.0, 1.0]


def _fake_mxbai(text: str) -> list[float]:
    value = str(text or '').lower()
    if 'bosch' in value or 'kit' in value or '工作' in value or '硕士' in value:
        return _unit_vector('work')
    if '鹿' in value or 'deer' in value:
        return _unit_vector('deer')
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
                json.dumps(_fake_mxbai(content), ensure_ascii=False, separators=(',', ':')),
                f'hash-{item_id}',
            ),
        )
        con.commit()
    finally:
        con.close()


def test_golden_eval_reports_l1_and_l2_without_runtime_switch() -> None:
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
        old_embed = hybrid.embed_mxbai
        try:
            hybrid.embed_mxbai = _fake_mxbai  # type: ignore[assignment]
            assert hybrid.rebuild_l2_hybrid_index(db_path=db_path, index_path=index_path)['ok'] is True
            payload = golden.run_eval(
                db_path=db_path,
                index_path=index_path,
                cases=(
                    golden.L2GoldenCase(
                        case_id='work-positive',
                        user_id='u1',
                        group_id='g1',
                        query='Bosch 工作',
                        expectation='positive',
                        expected_any_terms=('Bosch', 'KIT', '工作'),
                    ),
                    golden.L2GoldenCase(
                        case_id='deer-cross-group-negative',
                        user_id='u1',
                        group_id='g1',
                        query='鹿管签到',
                        expectation='negative',
                        forbidden_any_terms=('鹿管签到规则只适用于 g2 群',),
                        max_new_count=0,
                    ),
                ),
            )
        finally:
            hybrid.embed_mxbai = old_embed  # type: ignore[assignment]
        assert payload['main_path_unchanged'] is True
        assert payload['runtime_prompt_integration'] == 'not_enabled'
        assert payload['l1']['pass_gate'] is True
        assert payload['l1']['checks']['latest_group_window_kept_without_ttl_filter'] is True
        assert payload['l1']['checks']['group_assistant_kept_in_latest_window'] is True
        assert payload['l2']['new_hit_at_k'] == 1.0
        assert payload['l2']['new_negative_false_positive_rate'] == 0.0
        assert payload['pass_gate'] is True


def main() -> None:
    test_golden_eval_reports_l1_and_l2_without_runtime_switch()
    print('ok')


if __name__ == '__main__':
    main()
