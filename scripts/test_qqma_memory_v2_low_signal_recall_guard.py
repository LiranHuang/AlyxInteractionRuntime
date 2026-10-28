"""Regression coverage for the conservative pre-embedding recall guard."""
from __future__ import annotations

from plugins.memory.recall_query_guard import should_skip_recall_query


def test_clear_no_memory_chatter_is_skipped() -> None:
    # Keep the negative corpus explicit: these are not broad short-text cases.
    for query in ('', '🙂👍', '嗯，好的', '收到！', '哈哈哈'):
        assert should_skip_recall_query(query), query


def test_short_questions_entities_owner_refs_and_facts_are_kept() -> None:
    for query in ('在吗？', 'Bosch', '主人是谁？', '我饿了', 'KIT'):
        assert not should_skip_recall_query(query), query


def test_l3_guard_precedes_embedding(monkeypatch, tmp_path) -> None:
    from qq_agent_service.app.qqma_memory_v2 import recall_l3_user_profile as recall_module

    def fail_if_embedded(_query: str):
        raise AssertionError('low-signal query must be stopped before embedding')

    monkeypatch.setattr(recall_module, 'embed_text', fail_if_embedded)
    assert recall_module.recall_l3_user_profile(
        user_id='u1', query='🙂👍', profile_root=tmp_path,
    ) == []


def test_l2_guard_precedes_database_access(monkeypatch, tmp_path) -> None:
    from qq_agent_service.app.qqma_memory_v2 import recall_l2_memory as recall_module

    def fail_if_database_opened(_path):
        raise AssertionError('low-signal query must be stopped before database access')

    monkeypatch.setattr(recall_module, 'connect_l2', fail_if_database_opened)
    assert recall_module.recall_l2_memory(
        user_id='u1', group_id='g1', query='🙂👍', db_path=tmp_path,
    ) == []
