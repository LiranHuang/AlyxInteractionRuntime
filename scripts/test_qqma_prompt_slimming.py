#!/usr/bin/env python3
from __future__ import annotations

from unittest.mock import patch

from qq_agent_service.app.openclaw_persistent_backend import (
    QQMA_GROUP_MODERATION_CONTEXT_BLOCK,
    _alyx_presence_prompt_lines,
    _user_affinity_prompt_lines,
)
from qq_agent_service.app.qqma_memory_v2.assemble_qqma_memory_prompt import render_front_memory_sections


def test_memory_prompt_drops_ranking_internals_but_keeps_evidence() -> None:
    rendered = render_front_memory_sections(
        l1_candidates=[{
            'content': '用户明确表示偏好短回复',
            'user_id': 'u2',
            'display_name': '测试用户',
            'group_id': 'g1',
            'message_id': '9001',
            'age_minutes': 3,
            'l1_bucket': 'segment_1_latest',
            'score': 0.93,
            'scope_score': 0.88,
            'source': 'group_recent_context',
        }],
        l2_candidates=[{
            'content': '稳定偏好：回复简短',
            'subject_user_id': 'u2',
            'type': 'user_preference',
            'confidence': 0.91,
            'provenance_status': 'verified_message_id',
            'score': 0.89,
            'scope_score': 0.84,
            'source': 'l2_recall',
        }],
        current_user_id='u1',
        current_group_id='g1',
    )
    for required in (
        '用户明确表示偏好短回复', '稳定偏好：回复简短', 'user_name=测试用户(u2)',
        'message_id=9001', 'age_minutes=3', 'type=user_preference',
        'confidence=0.91', 'provenance_status=verified_message_id',
    ):
        assert required in rendered
    for retired in ('l1_bucket=', 'score=', 'scope_score=', 'source='):
        assert retired not in rendered


def test_fixed_policy_blocks_are_compact_without_contract_loss() -> None:
    payload = {'current_speaker': {'user_id': 'u1', 'group_id': 'g1'}}
    wardrobe = {
        'current_outfit_id': 'outfit_1',
        'current_outfit': {'id': 'outfit_1', 'name': '当前装', 'prompt': '当前服装描述'},
        'outfits': [
            {'id': 'outfit_1', 'name': '当前装', 'prompt': '当前服装描述'},
            {'id': 'outfit_2', 'name': '备用装', 'prompt': '备用服装描述'},
        ],
    }
    scenes = [
        {'number': 1, 'text': '群里正在聊天', 'confidence': 0.95},
        {'number': 2, 'text': '稍后可能看电影', 'confidence': 0.82},
    ]
    with patch('qq_agent_service.app.openclaw_persistent_backend.get_wardrobe_state', return_value=wardrobe), patch(
        'qq_agent_service.app.openclaw_persistent_backend.get_possible_scenes', return_value=scenes,
    ):
        ordinary = '\n'.join(_alyx_presence_prompt_lines(payload, current_text='继续聊吧'))
        changing = '\n'.join(_alyx_presence_prompt_lines(payload, current_text='换成衣柜里的备用装'))
    assert ordinary.count('outfit_1「当前装」') == 1
    assert '备用服装描述' not in ordinary
    assert '衣柜可选: 1套（用户明确换装时提供详情）' in ordinary
    assert '- outfit_2「备用装」: 备用服装描述' in changing
    for required in (
        '群聊场景按群共享，私聊按用户隔离', '#1 当前场景可作事实',
        '#2-3 是按时间排列的待验证假设', '新增潜在场景只写下一个连续空槽',
        '结束时用空 text 清除', 'confidence<0.75、不写入',
    ):
        assert required in ordinary
    assert len(ordinary) < len(changing)
    assert len(QQMA_GROUP_MODERATION_CONTEXT_BLOCK) <= 180
    assert 'AGENTS.md「QQMA Group Moderation Policy」' in QQMA_GROUP_MODERATION_CONTEXT_BLOCK
    assert '`moderation_actions` 仅为请求，由执行层校验' in QQMA_GROUP_MODERATION_CONTEXT_BLOCK


def test_story_state_and_unlock_output_contract_remain_complete() -> None:
    payload = {
        'task_type': 'chat',
        'user_profile_context': {'affinity': {'status': {
            'level': 'close', 'stage': '亲密', 'score': 79, 'trust_score': 74,
            'tone_rule': '熟悉亲近，任务优先', 'chapter_progress': 59,
            'storyline': {
                'chapter': 3, 'title': '信任建立', 'chapter_progress': 59,
                'chapter_unlock_interaction': {
                    'target_chapter': 4, 'field': 'chapter_3_to_4_unlock',
                    'event_id': 'chapter_3_trust_bridge', 'title': '建立羁绊',
                    'requirement': '完成一次证明可靠、认真倾听或兑现承诺的互动。',
                },
            },
        }}},
    }
    rendered = '\n'.join(_user_affinity_prompt_lines(payload, current_text='今晚一起兑现承诺'))
    for required in (
        '剧情: 第3章《信任建立》 · 59%', '下一章解锁所需:',
        '满足上述上限后正式解锁下一章的门槛互动:',
        '使用 Alyx 图片技能（alyx-image-character-template）在当前回合生成',
        'affinity.chapter_unlock={requested:true', 'field:"chapter_3_to_4_unlock"',
        'event_id:"chapter_3_trust_bridge"', 'interaction_type:', 'evidence:',
        'image_prompt:', 'confidence:0.86-1.0',
    ):
        assert required in rendered


if __name__ == '__main__':
    test_memory_prompt_drops_ranking_internals_but_keeps_evidence()
    test_fixed_policy_blocks_are_compact_without_contract_loss()
    test_story_state_and_unlock_output_contract_remain_complete()
    print('PASS: QQMA prompt slimming preserves memory, scene, moderation, and story contracts')
