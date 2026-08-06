from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app.qqma_memory_v2.assemble_qqma_memory_prompt import assemble_front_prompt, select_prompt_evidence


OLD_TITLES = ('【临时记忆】', '【稳定记忆】', '【长期记忆】')


def main() -> None:
    selected = select_prompt_evidence(
        l1_candidates=[
            {'content': '刚才说到车队报名', 'user_id': 'u1', 'group_id': 'g1', 'message_id': '101', 'score': 0.4},
        ],
        l2_candidates=[
            {'content': '当前用户喜欢短回复', 'subject_user_id': 'u1', 'group_id': 'g1', 'confidence': 0.9, 'score': 0.7},
            {'content': '跨群证据需要保留群范围', 'subject_user_id': 'u1', 'group_id': 'g2', 'confidence': 0.8, 'score': 0.6},
        ],
        l3_candidates=[
            {'text': '长期偏好：直接给结论', 'subject_user_id': 'u1', 'confidence': 0.95, 'score': 0.8},
            {'text': '当前用户喜欢短回复', 'subject_user_id': 'u1', 'confidence': 0.95, 'score': 0.8},
        ],
        current_user_id='u1',
        current_group_id='g1',
    )
    assert [item['content'] for item in selected] == [
        '长期偏好：直接给结论',
        '当前用户喜欢短回复',
        '跨群证据需要保留群范围',
        '刚才说到车队报名',
    ]
    assert selected[0]['layer'] == 'L3'
    assert selected[1]['layer'] == 'L3', 'dedupe should keep the higher-ranked duplicate only once'
    assert 'subject_user_id=u1' not in selected[1]['metadata']
    assert 'group_id=g1' not in selected[1]['metadata']
    assert 'group_id=g2' in selected[2]['metadata']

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
    assert prompt.count('【证据】') == 1
    assert all(title not in prompt for title in OLD_TITLES)
    assert '长期偏好：直接给结论' in prompt
    assert '当前用户喜欢短回复' in prompt
    assert packet['front_prompt']['old_front_titles'] == {title: 0 for title in OLD_TITLES}


if __name__ == '__main__':
    main()
