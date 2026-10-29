from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from plugins.memory import assemble_qqma_tick_memory_prompt as tick_assembler


def main() -> None:
    now = datetime.now(timezone.utc)
    recent_ts = now.isoformat()
    old_ts = (now - timedelta(days=3)).isoformat()
    old_l2 = tick_assembler.recall_l2_for_front_prompt
    old_l3 = tick_assembler.recall_l3_user_profile
    old_group_l3 = tick_assembler.recall_l3_group_profile
    calls: list[dict] = []

    def fake_l2(*, user_id, group_id, query, query_plan=None):
        calls.append({'layer': 'l2', 'user_id': user_id, 'group_id': group_id, 'query': query})
        if user_id:
            items = [{
                'id': f'l2_{user_id}',
                'content': f'{user_id} 习惯继续讨论未完话题',
                'subject_user_id': user_id,
                'group_id': group_id,
                'confidence': 0.9,
                'score': 0.7,
            }]
        else:
            items = [{
                'id': 'l2_group',
                'content': '当前群近期经常讨论车队和军团活跃度',
                'subject_user_id': '1002',
                'group_id': group_id,
                'confidence': 0.92,
                'score': 0.8,
            }]
        return {'items': items, 'backend': {'mode': 'test'}}

    def fake_l3(*, user_id, query, top_k=6, min_score=0.16, prompt_budget_chars=1000, profile_root=None, seed_l2_items=None):
        calls.append({'layer': 'l3', 'user_id': user_id, 'query': query, 'seed_l2_count': len(seed_l2_items or [])})
        return [
            {
                'id': 'kg_global_m41',
                'text': 'M41.2025 的全局知识库材料不能冒充候选用户长期记忆',
                'type': 'kg_knowledge_base',
                'source': 'recall_l3_knowledge_base',
                'confidence': 0.82,
                'score': 0.46,
            },
            {
                'id': f'l3_{user_id}',
                'text': f'{user_id} 偏好短句接话',
                'type': 'preferences',
                'confidence': 0.88,
                'score': 0.6,
                'evidence_l2_ids': [f'l2_{user_id}'],
            },
        ]

    def fake_group_l3(*, group_id, query, top_k=3, min_score=0.16, prompt_budget_chars=520, profile_root=None, seed_l2_items=None, resolved_subject_user_ids=None, subject_match_mode=''):
        calls.append({'layer': 'group_l3', 'group_id': group_id, 'query': query, 'seed_l2_count': len(seed_l2_items or [])})
        return [{
            'id': f'l3g_{group_id}',
            'text': '当前群偏好接住未完话题再开新话题',
            'subject_type': 'group',
            'group_id': group_id,
            'type': 'stable_facts',
            'confidence': 0.9,
            'score': 0.7,
            'evidence_l2_ids': ['l2_group'],
        }]

    try:
        tick_assembler.recall_l2_for_front_prompt = fake_l2  # type: ignore[assignment]
        tick_assembler.recall_l3_user_profile = fake_l3  # type: ignore[assignment]
        tick_assembler.recall_l3_group_profile = fake_group_l3  # type: ignore[assignment]
        packet = tick_assembler.assemble_qqma_tick_memory_prompt(
            group_id='1072756612',
            group_recent_context={
                'group_id': '1072756612',
                'entries': [
                    {'ts': old_ts, 'role': 'user', 'user_id': '1003', 'message_id': 'old-group-msg', 'text': '多天前群近期不能进入 tick'},
                    {'ts': recent_ts, 'role': 'user', 'user_id': '1001', 'message_id': '9001', 'text': '这车今天又被秒了'},
                    {'ts': recent_ts, 'role': 'user', 'user_id': '1001', 'message_id': '9003', 'text': '图片:[media_ref=qq_image:9003:0]'},
                    {'ts': recent_ts, 'role': 'user', 'user_id': '1001', 'message_id': '9004', 'text': '配图里那个车 图片:[media_ref=qq_image:9004:0]'},
                    {'ts': recent_ts, 'role': 'user', 'user_id': '1002', 'message_id': '9002', 'text': '刚才那个话题还没说完 {sticker}'},
                ],
            },
            candidate_user_ids=['1002'],
            current_text='QQA 主动找话题 tick：这段调度指令不能作为召回 query',
        )
    finally:
        tick_assembler.recall_l2_for_front_prompt = old_l2  # type: ignore[assignment]
        tick_assembler.recall_l3_user_profile = old_l3  # type: ignore[assignment]
        tick_assembler.recall_l3_group_profile = old_group_l3  # type: ignore[assignment]

    prompt = packet['prompt_text']
    recall_prompt = packet['recall_prompt_text']
    assert packet['schema_version'] == 'qqma_memory_v2_tick_prompt_v1'
    assert packet['candidate_user_ids'] == ['1002', '1001']
    assert 'QQA 主动找话题 tick' not in packet['topic_query']
    assert 'QQA 主动找话题 tick' not in packet['recall_query']
    assert '这车今天又被秒了' in packet['topic_query']
    assert '刚才那个话题还没说完' in packet['topic_query']
    assert '时间' in packet['recall_query']
    assert '【证据】' not in prompt
    assert prompt.count('【临时记忆】') == 1
    assert prompt.count('【稳定记忆】') == 1
    assert prompt.count('【长期记忆】') == 1
    assert '【临时记忆】' not in recall_prompt
    assert recall_prompt.count('【稳定记忆】') == 1
    assert recall_prompt.count('【长期记忆】') == 1
    empty_recall = tick_assembler._empty_packet(task_type='group_proactive_topic')['recall_prompt_text']
    assert '【临时记忆】' not in empty_recall
    assert '当前未结束情景:' not in prompt
    assert '记忆使用规则:' not in prompt
    assert prompt.index('【临时记忆】') < prompt.index('【稳定记忆】') < prompt.index('【长期记忆】')
    assert ('相关近期' + '上下文:') not in prompt
    assert 'user_id=1001' in prompt
    assert '配图里那个车' in prompt
    assert '图片:[media_ref=' not in prompt
    assert 'qq_image:' not in prompt
    assert 'M41.2025' not in prompt
    assert 'kg_knowledge_base' not in prompt
    assert 'subject_user_id=1002' not in _temporary_memory_block(prompt)
    assert 'candidate_user_recent_context' not in prompt
    assert packet['sections']['temporary_memory']['source'] == 'group_recent_context'
    assert 'candidate_user_recent_items' not in packet['sections']['temporary_memory']
    assert '出战 @帕佬用户' not in prompt
    assert '其它群内容不能进入 tick' not in prompt
    assert '私聊内容不能进入群 tick' not in prompt
    assert '多天前候选用户近期不能进入 tick' not in prompt
    assert '多天前群近期不能进入 tick' not in prompt
    assert 'message_id=qqa-in-' not in prompt
    assert 'group_id=1072756612' not in prompt
    assert '【记忆包】' not in prompt
    group_l2_calls = [call for call in calls if call['layer'] == 'l2' and not call['user_id']]
    assert group_l2_calls and group_l2_calls[0]['group_id'] == '1072756612'
    assert 'QQA 主动找话题 tick' not in group_l2_calls[0]['query']
    assert group_l2_calls[0]['query'] == packet['topic_query']
    assert any(call['layer'] == 'group_l3' and call['seed_l2_count'] >= 1 for call in calls), 'tick group L3 should receive L2 seed items'
    assert any(call['layer'] == 'l3' and call['user_id'] == '1002' and call['seed_l2_count'] >= 1 for call in calls), 'candidate L3 should receive same-user L2 seed items'


def _temporary_memory_block(prompt: str) -> str:
    start = prompt.index('【临时记忆】')
    end = prompt.index('【稳定记忆】')
    return prompt[start:end]


if __name__ == '__main__':
    main()
