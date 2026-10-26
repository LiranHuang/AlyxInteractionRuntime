from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app.qqma_memory_v2 import assemble_qqma_memory_prompt as front
from qq_agent_service.app.qqma_memory_v2.assemble_qqma_memory_prompt import assemble_front_prompt
from qq_agent_service.app.qqma_memory_v2.build_l1_packet import build_l1_packet_from_contexts


OLD_TITLES = ('【临时记忆】', '【稳定记忆】', '【长期记忆】')


def main() -> None:
    now = datetime.now(timezone.utc)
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
            {'content': '高语义低 scope 稳定记忆应注入', 'score': 0.90, 'scope_score': 0.08},
            {'content': '低语义高 scope 稳定记忆不应注入', 'score': 0.39, 'scope_score': 0.90},
            {'content': '旧格式低 scope 稳定记忆不应注入', 'scope_score': 0.39},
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
    assert '高语义低 scope 稳定记忆应注入' in threshold_prompt
    assert '低语义高 scope 稳定记忆不应注入' not in threshold_prompt
    assert '旧格式低 scope 稳定记忆不应注入' not in threshold_prompt
    assert '低分长期记忆不应注入' not in threshold_prompt
    assert '边界临时记忆应注入' in threshold_prompt
    assert '边界稳定记忆应注入' in threshold_prompt
    assert '边界长期记忆应注入' in threshold_prompt
    assert threshold_packet['front_prompt']['sections']['stable_memory']['items'] == 2
    assert threshold_packet['front_prompt']['sections']['long_term_memory']['items'] == 1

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
                {'ts': (now - timedelta(minutes=30)).isoformat(), 'role': 'user', 'user_id': '3168571359', 'group_id': '111840729', 'message_id': '965440166', 'text': '@Alyx 新的废土活动是什么'},
                {'ts': (now - timedelta(minutes=29)).isoformat(), 'role': 'user', 'user_id': '3168571359', 'group_id': '111840729', 'message_id': '2116632679', 'text': '@Alyx -3d加强什么时候实装'},
            ],
        },
        group_recent_context={
            'entries': [
                {'ts': (now - timedelta(minutes=2)).isoformat(), 'role': 'assistant', 'user_id': '2267236706', 'group_id': '111840729', 'text': '废土活动我这边没看到完整规则图，不敢乱编喵。一般先看游戏内活动页入口。'},
                {'ts': (now - timedelta(minutes=1)).isoformat(), 'role': 'user', 'user_id': '3168571359', 'group_id': '111840729', 'message_id': '1884517865', 'text': '@Alyx ？你穿越到哪一天了'},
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
                {'ts': (now - timedelta(minutes=4)).isoformat(), 'role': 'user', 'user_id': '3168571359', 'group_id': '111840729', 'message_id': '965440166', 'text': '@Alyx 新的废土活动是什么'},
                {'ts': (now - timedelta(minutes=2)).isoformat(), 'role': 'user', 'user_id': '3168571359', 'group_id': '111840729', 'message_id': '844218751', 'text': '@Alyx 怎么参与'},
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



if __name__ == '__main__':
    main()
