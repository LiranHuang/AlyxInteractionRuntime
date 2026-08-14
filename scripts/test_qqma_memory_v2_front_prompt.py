from __future__ import annotations

import sys
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app.qqma_memory_v2 import assemble_qqma_memory_prompt as front
from qq_agent_service.app.qqma_memory_v2.assemble_qqma_memory_prompt import assemble_front_prompt
from qq_agent_service.app.qqma_memory_v2.build_l1_packet import build_l1_packet_from_contexts


OLD_TITLES = ('【临时记忆】', '【稳定记忆】', '【长期记忆】')


def main() -> None:
    packet = assemble_front_prompt(
        user_id='u1',
        group_id='g1',
        current_text='短回复',
        recalled_l2=[{'content': '当前用户喜欢短回复', 'subject_user_id': 'u1', 'group_id': 'g1', 'confidence': 0.9, 'score': 0.7}],
        recalled_l3=[{'text': '长期偏好：直接给结论', 'subject_user_id': 'u1', 'confidence': 0.95, 'score': 0.8}],
        use_llm_query_rewrite=False,
    )
    prompt = packet['prompt_text']
    assert packet['schema_version'] == 'qqma_memory_v2_front_prompt_v1'
    assert packet['front_prompt']['owner'] == 'assemble_front_prompt'
    assert '【证据】' not in prompt
    assert prompt.count('【临时记忆】') == 1
    assert prompt.count('【稳定记忆】') == 1
    assert prompt.count('【长期记忆】') == 1
    assert prompt.index('【临时记忆】') < prompt.index('【稳定记忆】') < prompt.index('【长期记忆】')
    assert '长期偏好：直接给结论' in prompt
    assert '当前用户喜欢短回复' in prompt
    assert packet['front_prompt']['front_title_counts'] == {title: 1 for title in OLD_TITLES}

    threshold_packet = assemble_front_prompt(
        user_id='u1',
        group_id='g1',
        current_text='阈值检查',
        l1_packet={
            'prompt_messages': [
                {'text': 'selector 已准入的临时记忆应注入', 'l1_score': 0.39},
                {'text': '边界临时记忆应注入', 'l1_score': 0.40},
            ],
        },
        recalled_l2=[
            {'content': '低 scope 稳定记忆不应注入', 'score': 0.90, 'scope_score': 0.39},
            {'content': '边界稳定记忆应注入', 'score': 0.40},
        ],
        recalled_l3=[
            {'text': '低分长期记忆不应注入', 'score': 0.39},
            {'text': '边界长期记忆应注入', 'score': 0.40},
        ],
        use_llm_query_rewrite=False,
    )
    threshold_prompt = threshold_packet['prompt_text']
    assert 'selector 已准入的临时记忆应注入' in threshold_prompt
    assert '低 scope 稳定记忆不应注入' not in threshold_prompt
    assert '低分长期记忆不应注入' not in threshold_prompt
    assert '边界临时记忆应注入' in threshold_prompt
    assert '边界稳定记忆应注入' in threshold_prompt
    assert '边界长期记忆应注入' in threshold_prompt

    legacy_l1_packet = assemble_front_prompt(
        user_id='u1',
        group_id='g1',
        current_text='新消息',
        l1_packet={
            'l1_segments': {
                'inject_messages': [
                    {'text': '旧 FIFO inject_messages 不应再进入前台或 recall query', 'role': 'user', 'l1_score': 0.9},
                ],
            },
        },
        recalled_l2=[],
        recalled_l3=[],
        use_llm_query_rewrite=False,
    )
    legacy_prompt = legacy_l1_packet['prompt_text']
    legacy_query = legacy_l1_packet['recall_query']
    assert '旧 FIFO inject_messages 不应再进入前台或 recall query' not in legacy_prompt
    assert '旧 FIFO inject_messages 不应再进入前台或 recall query' not in legacy_query

    l1_packet = build_l1_packet_from_contexts(
        user_id='3168571359',
        group_id='111840729',
        current_text='@Alyx ？你穿越到哪一天了',
        user_recent_context={
            'entries': [
                {'ts': '2026-07-31T13:53:46+00:00', 'role': 'user', 'user_id': '3168571359', 'group_id': '111840729', 'message_id': '965440166', 'text': '@Alyx 新的废土活动是什么'},
                {'ts': '2026-08-01T10:04:46+00:00', 'role': 'user', 'user_id': '3168571359', 'group_id': '111840729', 'message_id': '2116632679', 'text': '@Alyx -3d加强什么时候实装'},
            ],
        },
        group_recent_context={
            'entries': [
                {'ts': '2026-08-06T11:04:37+00:00', 'role': 'assistant', 'user_id': '2267236706', 'group_id': '111840729', 'text': '废土活动我这边没看到完整规则图，不敢乱编喵。一般先看游戏内活动页入口。'},
                {'ts': '2026-08-06T11:05:17+00:00', 'role': 'user', 'user_id': '3168571359', 'group_id': '111840729', 'message_id': '1884517865', 'text': '@Alyx ？你穿越到哪一天了'},
            ],
        },
    )
    bad_prompt = assemble_front_prompt(
        user_id='3168571359',
        group_id='111840729',
        current_text='@Alyx ？你穿越到哪一天了',
        l1_packet=l1_packet,
        recalled_l2=[],
        recalled_l3=[],
        use_llm_query_rewrite=False,
    )['prompt_text']
    assert '新的废土活动是什么' not in bad_prompt
    assert '-3d加强什么时候实装' not in bad_prompt
    assert '废土活动我这边没看到完整规则图' in bad_prompt, 'latest group recent rows should be injected without TTL/relevance filtering'
    assert bad_prompt.count('\n- ') <= 14

    relevant_l1_packet = build_l1_packet_from_contexts(
        user_id='3168571359',
        group_id='111840729',
        current_text='@Alyx 新的废土活动怎么参与',
        user_recent_context={
            'entries': [
                {'ts': '2026-07-31T13:53:46+00:00', 'role': 'user', 'user_id': '3168571359', 'group_id': '111840729', 'message_id': '965440166', 'text': '@Alyx 新的废土活动是什么'},
                {'ts': '2026-07-31T13:56:54+00:00', 'role': 'user', 'user_id': '3168571359', 'group_id': '111840729', 'message_id': '844218751', 'text': '@Alyx 怎么参与'},
            ],
        },
        group_recent_context={'entries': []},
    )
    relevant_prompt = assemble_front_prompt(
        user_id='3168571359',
        group_id='111840729',
        current_text='@Alyx 新的废土活动怎么参与',
        l1_packet=relevant_l1_packet,
        recalled_l2=[],
        recalled_l3=[],
        use_llm_query_rewrite=False,
    )['prompt_text']
    assert '新的废土活动是什么' in relevant_prompt
    assert '怎么参与' in relevant_prompt

    old_recall = front.recall_l2_memory
    old_hybrid = front.recall_l2_memory_hybrid
    old_compare = front.debug_compare_l2_recall
    old_env = os.environ.get(front.L2_RECALL_BACKEND_ENV)
    try:
        front.recall_l2_memory = lambda **kwargs: [{'id': 'old', 'content': 'old 稳定记忆', 'score': 0.8, 'confidence': 0.8}]  # type: ignore[assignment]
        front.recall_l2_memory_hybrid = lambda **kwargs: [{'id': 'new', 'content': 'hybrid 稳定记忆', 'score': 0.8, 'confidence': 0.8}]  # type: ignore[assignment]
        front.debug_compare_l2_recall = lambda **kwargs: {  # type: ignore[assignment]
            'old_returned_count': 1,
            'new_returned_count': 1,
            'overlap_ids': [],
            'new_only_ids': ['new'],
            'old_only_ids': ['old'],
            'old_debug': {'elapsed_ms': 10, 'items': [{'id': 'old', 'content': 'old 稳定记忆', 'score': 0.8, 'confidence': 0.8}]},
            'new_debug': {'elapsed_ms': 20, 'items': [{'id': 'new', 'content': 'hybrid 稳定记忆', 'score': 0.8, 'confidence': 0.8}]},
            'observation': {'persisted': True},
        }

        os.environ.pop(front.L2_RECALL_BACKEND_ENV, None)
        default_packet = assemble_front_prompt(user_id='u1', group_id='g1', current_text='backend smoke', recalled_l3=[], use_llm_query_rewrite=False)
        assert 'old 稳定记忆' in default_packet['prompt_text']
        assert 'hybrid 稳定记忆' not in default_packet['prompt_text']
        assert default_packet['l2_recall_backend']['mode'] == front.L2_RECALL_BACKEND_LOCAL

        os.environ[front.L2_RECALL_BACKEND_ENV] = front.L2_RECALL_BACKEND_DUAL_DEBUG
        dual_packet = assemble_front_prompt(user_id='u1', group_id='g1', current_text='backend smoke', recalled_l3=[], use_llm_query_rewrite=False)
        assert 'old 稳定记忆' in dual_packet['prompt_text']
        assert 'hybrid 稳定记忆' not in dual_packet['prompt_text'], 'dual_debug must not change prompt-facing L2 candidates'
        assert dual_packet['l2_recall_backend']['mode'] == front.L2_RECALL_BACKEND_DUAL_DEBUG
        assert dual_packet['l2_recall_backend']['prompt_source'] == front.L2_RECALL_BACKEND_LOCAL
        assert dual_packet['l2_recall_backend']['new_only_ids'] == ['new']
        assert dual_packet['l2_recall_backend']['observation_persisted'] is True

        os.environ[front.L2_RECALL_BACKEND_ENV] = front.L2_RECALL_BACKEND_HYBRID
        hybrid_packet = assemble_front_prompt(user_id='u1', group_id='g1', current_text='backend smoke', recalled_l3=[], use_llm_query_rewrite=False)
        assert 'hybrid 稳定记忆' in hybrid_packet['prompt_text']
        assert 'old 稳定记忆' not in hybrid_packet['prompt_text']
        assert hybrid_packet['l2_recall_backend']['prompt_source'] == front.L2_RECALL_BACKEND_HYBRID
    finally:
        front.recall_l2_memory = old_recall  # type: ignore[assignment]
        front.recall_l2_memory_hybrid = old_hybrid  # type: ignore[assignment]
        front.debug_compare_l2_recall = old_compare  # type: ignore[assignment]
        if old_env is None:
            os.environ.pop(front.L2_RECALL_BACKEND_ENV, None)
        else:
            os.environ[front.L2_RECALL_BACKEND_ENV] = old_env


if __name__ == '__main__':
    main()
