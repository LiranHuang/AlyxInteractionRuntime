from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qq_agent_service.app.qqma_memory_v2 import build_l2_memory as builder
from qq_agent_service.app.qqma_memory_v2.build_l2_memory import (
    EMBEDDING_BACKEND,
    EMBEDDING_MODEL,
    VECTOR_DIMENSIONS,
    connect_l2,
    l2_vector_index_status,
    rebuild_l2_vector_index,
    reembed_l2_nomic_vectors,
)
from qq_agent_service.app.qqma_memory_v2 import recall_l2_memory as l2
from qq_agent_service.app.qqma_memory_v2 import recall_l3_user_profile as l3


def vector(text: str) -> list[float]:
    values = [0.0] * VECTOR_DIMENSIONS
    lowered = text.lower()
    values[0 if ('work' in lowered or '职业' in lowered or '工作' in lowered or 'kit' in lowered) else 1] = 1.0
    return values


def insert_l2(path: Path, item_id: str, user_id: str, group_id: str, scope: str, content: str) -> None:
    con = connect_l2(path)
    try:
        con.execute(
            '''INSERT INTO l2_items(id, content, subject_user_id, group_id, scope, confidence, source_type,
            source_ids_json, created_at, last_seen_at, quality_flags_json, embedding_json, source_hash, status)
            VALUES (?, ?, ?, ?, ?, .9, 'test', '[]', '2026-09-01', '2026-09-01', '[]', ?, ?, 'active')''',
            (item_id, content, user_id, group_id, scope, json.dumps(vector(content)), item_id),
        )
        con.commit()
    finally:
        con.close()


def main() -> None:
    assert EMBEDDING_MODEL == 'nomic-embed-text'
    assert EMBEDDING_BACKEND == 'ollama:nomic-embed-text'
    old_embed = l2.embed_text
    old_l3_embed = l3.embed_text
    old_l3_embed_texts = l3.embed_texts
    old_builder_embed_texts = builder.embed_texts
    l2.embed_text = vector  # type: ignore[assignment]
    l3.embed_text = vector  # type: ignore[assignment]
    l3.embed_texts = lambda texts: [vector(text) for text in texts]  # type: ignore[assignment]
    builder.embed_texts = lambda texts: [vector(text) for text in texts]  # type: ignore[assignment]
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / 'l2.sqlite3'
            insert_l2(db, 'private-work', 'u1', '', 'private', '职业背景在 KIT。')
            insert_l2(db, 'same-group-work', 'u2', 'g1', 'group', '团队的工作说明。')
            insert_l2(db, 'other-group-work', 'u3', 'g2', 'group', '其他群的工作说明。')
            insert_l2(db, 'duplicate-work', 'u1', '', 'private', '职业背景在 KIT。')
            assert rebuild_l2_vector_index(db_path=db)['ok']
            migration = reembed_l2_nomic_vectors(db_path=db, batch_size=2)
            assert migration['ok'] and migration['active_rows_reembedded'] == 4
            assert migration['embedding_backend'] == 'ollama:nomic-embed-text'
            assert l2_vector_index_status(db_path=db)['fresh'] is True
            con = connect_l2(db)
            try:
                assert all(len(json.loads(row['embedding_json'])) == VECTOR_DIMENSIONS for row in con.execute("SELECT embedding_json FROM l2_items WHERE status = 'active'"))
            finally:
                con.close()
            items = l2.recall_l2_memory(user_id='u1', group_id='g1', query='work', db_path=db, min_score=.45, top_k=8)
            assert {item['id'] for item in items} == {'private-work', 'same-group-work'}
            assert all(item['score'] >= .45 for item in items)
            private = l2.recall_l2_memory(user_id='u1', group_id='', query='work', db_path=db, min_score=.45, top_k=8)
            assert [item['id'] for item in private] == ['private-work'], 'private recall must not infer groups'
            budget = l2.recall_l2_memory(user_id='u1', group_id='g1', query='work', db_path=db, min_score=.45, top_k=1, prompt_budget_chars=30)
            assert len(budget) == 1

            profile = root / 'profiles'
            profile.mkdir()
            (profile / 'u1.json').write_text(json.dumps({
                'user_id': 'u1', 'preferences': [
                    {'id': 'work', 'text': '职业背景在 KIT。', 'confidence': .9, 'status': 'active', 'evidence_l2_ids': ['private-work']},
                    {'id': 'noise', 'text': '鹿群排行记录。', 'confidence': .9, 'status': 'active', 'evidence_l2_ids': ['x']},
                ],
            }, ensure_ascii=False), encoding='utf-8')
            l3_items = l3.recall_l3_user_profile(user_id='u1', query='work', profile_root=profile, min_score=.45)
            assert [item['id'] for item in l3_items] == ['work']
    finally:
        l2.embed_text = old_embed  # type: ignore[assignment]
        l3.embed_text = old_l3_embed  # type: ignore[assignment]
        l3.embed_texts = old_l3_embed_texts  # type: ignore[assignment]
        builder.embed_texts = old_builder_embed_texts  # type: ignore[assignment]


if __name__ == '__main__':
    main()
