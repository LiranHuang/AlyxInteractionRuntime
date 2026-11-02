#!/usr/bin/env python3
"""Regression coverage for projecting durable profile facts into L2 and L3."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'alyx_interaction_runtime'))

from plugins.memory import build_l2_memory as l2
from plugins.memory import build_l3_user_profile as l3
from plugins.memory import recall_l2_memory as recall_l2
from plugins.memory import recall_l3_user_profile as recall_l3
from plugins.memory import user_memory


def _vector(_text: str) -> list[float]:
    return [1.0] + [0.0] * (l2.VECTOR_DIMENSIONS - 1)


def test_user_memory_plugin_persists_scoped_entries_and_rejects_sensitive_text(monkeypatch, tmp_path):
    monkeypatch.setattr(user_memory, 'get_qqmanager_memory_root', lambda: tmp_path)
    assert user_memory.append_user_memory('u1', '群聊内容', group_id='g1', message_id='123', timestamp='2026-09-21T12:00:00+08:00')
    assert not user_memory.append_user_memory('u1', '群聊内容', group_id='g1', message_id='123', timestamp='2026-09-21T12:00:00+08:00')
    assert not user_memory.append_user_memory('u1', 'password: secret', group_id='g1', message_id='124')
    entries = user_memory.load_user_memory('u1')
    assert len(entries) == 1
    assert (entries[0].user_id, entries[0].group_id, entries[0].message_id, entries[0].text) == ('u1', 'g1', '123', '群聊内容')
    assert not user_memory.load_user_memory('u2')


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        profile_root = root / 'user_profile_v2'
        profile_root.mkdir()
        owner_id = '534612161'
        fact = 'LeonYellow 在德国 KIT 攻读机械工程硕士，毕业论文在 Bosch 进行机器人驱动相关工作；未记录具体办公地点。'
        (profile_root / f'{owner_id}.json').write_text(json.dumps({
            'schema_version': 'qqma_memory_v2_user_profile_v1',
            'user_id': owner_id,
            'status': 'active',
            'confidence': 0.94,
            'updated_at': '2026-09-16T08:00:00+00:00',
            'stable_facts': [{
                'id': 'owner-background',
                'text': fact,
                'confidence': 0.94,
                'status': 'active',
                'evidence_message_ids': ['987654321'],
            }],
            'evidence': {'source_ids': ['987654321']},
        }, ensure_ascii=False), encoding='utf-8')
        # A profile fact without source-message evidence must not become an L2
        # fact merely because it is present in a profile document.
        (profile_root / 'other.json').write_text(json.dumps({
            'schema_version': 'qqma_memory_v2_user_profile_v1',
            'user_id': 'other',
            'stable_facts': [{'id': 'unproven', 'text': '未证实的稳定事实。', 'confidence': 0.99, 'status': 'active'}],
        }, ensure_ascii=False), encoding='utf-8')

        old_root, old_user_root, old_embed = l2.get_qqmanager_memory_root, user_memory.get_qqmanager_memory_root, l2.embed_text
        l2.get_qqmanager_memory_root = lambda: root  # type: ignore[assignment]
        user_memory.get_qqmanager_memory_root = lambda: root  # type: ignore[assignment]
        l2.embed_text = _vector  # type: ignore[assignment]
        try:
            db_path = root / 'indexes' / 'qqma_memory_v2_l2.sqlite3'
            result = l2.build_l2_memory(
                excluded_user_ids=frozenset({'999999999'}),
                user_id=owner_id,
                group_id='group-a',
                db_path=db_path,
                staging=False,
                extraction_mode=l2.EXTRACTION_MODE_DETERMINISTIC,
            )
        finally:
            l2.get_qqmanager_memory_root, user_memory.get_qqmanager_memory_root, l2.embed_text = old_root, old_user_root, old_embed  # type: ignore[assignment]

        assert result['ok'] and result['items_written'] == 1, result
        assert l2.l2_vector_index_status(db_path=db_path)['fresh'] is True
        con = l2.connect_l2(db_path)
        try:
            row = con.execute('SELECT content, scope, group_id, source_type, source_ids_json FROM l2_items').fetchone()
        finally:
            con.close()
        assert row is not None and row['scope'] == 'private' and row['group_id'] == ''
        assert row['source_type'] == 'user_profile_stable_fact'
        assert 'KIT' in row['content'] and 'Bosch' in row['content'] and '未记录具体办公地点' in row['content']
        assert '987654321' in json.loads(row['source_ids_json'])
        old_l2_recall_embed = recall_l2.embed_text
        recall_l2.embed_text = _vector  # type: ignore[assignment]
        try:
            owner_items = recall_l2.recall_l2_memory(user_id=owner_id, group_id='group-a', query='KIT Bosch 毕业论文', db_path=db_path, top_k=3, min_score=0.45)
            other_items = recall_l2.recall_l2_memory(user_id='other-user', group_id='group-a', query='KIT Bosch 毕业论文', db_path=db_path, top_k=3, min_score=0.45)
        finally:
            recall_l2.embed_text = old_l2_recall_embed  # type: ignore[assignment]
        assert any('KIT' in item['content'] and 'Bosch' in item['content'] for item in owner_items)
        assert not other_items, 'private owner profile facts must not cross user/group boundaries'

        profile_output = root / 'projected_profiles'
        l3_result = l3.build_l3_user_profiles(
            excluded_user_ids={'999999'},
            user_id=owner_id,
            db_path=db_path,
            output_root=profile_output,
            mode=l3.EXTRACTION_MODE_DETERMINISTIC,
            min_l2_items=1,
        )
        assert l3_result['ok'] and l3_result['users_built'] == 1
        projected = json.loads((profile_output / f'{owner_id}.json').read_text(encoding='utf-8'))
        assert any('KIT' in item['text'] and 'Bosch' in item['text'] for item in projected['stable_facts'])

        old_recall_embed, old_recall_embeds = recall_l3.embed_text, recall_l3.embed_texts
        recall_l3.embed_text = _vector  # type: ignore[assignment]
        recall_l3.embed_texts = lambda texts: [_vector(text) for text in texts]  # type: ignore[assignment]
        try:
            recalled = recall_l3.recall_l3_user_profile(
                user_id=owner_id,
                query='他的职业、KIT 和 Bosch 毕业论文背景是什么？',
                profile_root=profile_output,
                top_k=3,
                min_score=0.45,
            )
        finally:
            recall_l3.embed_text, recall_l3.embed_texts = old_recall_embed, old_recall_embeds  # type: ignore[assignment]
        assert any('KIT' in item['text'] and 'Bosch' in item['text'] for item in recalled), recalled


if __name__ == '__main__':
    main()
