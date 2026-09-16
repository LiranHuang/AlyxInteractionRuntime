"""Live Nomic-only smoke test for QQMA L2/L3 scoped vector recall."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qq_agent_service.app.qqma_memory_v2.build_l2_memory import (
    EMBEDDING_BACKEND,
    EMBEDDING_MODEL,
    VECTOR_DIMENSIONS,
    connect_l2,
    embed_text,
    l2_vector_index_status,
    reembed_l2_nomic_vectors,
)
from qq_agent_service.app.qqma_memory_v2.recall_l2_memory import recall_l2_memory
from qq_agent_service.app.qqma_memory_v2.recall_l3_user_profile import recall_l3_user_profile


def _insert(path: Path, item_id: str, user_id: str, group_id: str, scope: str, content: str) -> None:
    con = connect_l2(path)
    try:
        con.execute(
            '''INSERT INTO l2_items(id, content, subject_user_id, group_id, scope, confidence, source_type,
            source_ids_json, created_at, last_seen_at, quality_flags_json, embedding_json, source_hash, status)
            VALUES (?, ?, ?, ?, ?, .9, 'test', '[]', '2026-09-16', '2026-09-16', '[]', ?, ?, 'active')''',
            (item_id, content, user_id, group_id, scope, json.dumps(embed_text(content)), item_id),
        )
        con.commit()
    finally:
        con.close()


def main() -> None:
    assert EMBEDDING_MODEL == 'nomic-embed-text'
    assert EMBEDDING_BACKEND == 'ollama:nomic-embed-text'
    assert len(embed_text('QQMA Nomic runtime verification')) == VECTOR_DIMENSIONS
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = root / 'l2.sqlite3'
        _insert(db, 'private-work', 'u1', '', 'private', '用户在德国 KIT 学机械硕士，曾在 Bosch 做机器人驱动设计。')
        _insert(db, 'group-rule', 'u2', 'g1', 'group', '本群阶段报告先给结论，再给证据。')
        _insert(db, 'other-group', 'u3', 'g2', 'group', '其他群的无关记忆。')
        migrated = reembed_l2_nomic_vectors(db_path=db)
        assert migrated['ok'] and migrated['active_rows_reembedded'] == 3
        assert l2_vector_index_status(db_path=db)['fresh'] is True
        l2_items = recall_l2_memory(user_id='u1', group_id='g1', query='我的职业和 KIT 背景是什么', db_path=db, top_k=4, min_score=.45)
        assert any(item['id'] == 'private-work' for item in l2_items)
        assert all(item['id'] != 'other-group' for item in l2_items), 'L2 must preserve group scope isolation'
        private_items = recall_l2_memory(user_id='u1', group_id='', query='我的职业和 KIT 背景是什么', db_path=db, top_k=4, min_score=.45)
        assert [item['id'] for item in private_items] == ['private-work'], 'private L2 recall must not infer groups'
        profile_root = root / 'profiles'
        profile_root.mkdir()
        (profile_root / 'u1.json').write_text(json.dumps({'user_id': 'u1', 'preferences': [
            {'id': 'work', 'text': '用户在德国 KIT 学机械硕士，曾在 Bosch 做机器人驱动设计。', 'confidence': .9, 'status': 'active', 'evidence_l2_ids': ['private-work']},
            {'id': 'noise', 'text': '鹿群排行记录。', 'confidence': .9, 'status': 'active', 'evidence_l2_ids': ['other']},
        ]}, ensure_ascii=False), encoding='utf-8')
        l3_items = recall_l3_user_profile(user_id='u1', query='用户的职业和 KIT 背景', profile_root=profile_root, top_k=2, min_score=.45)
        assert any(item['id'] == 'work' for item in l3_items), 'L3 must use Nomic-only vectors'


if __name__ == '__main__':
    main()
