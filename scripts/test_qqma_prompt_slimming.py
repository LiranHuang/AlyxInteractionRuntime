#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from alyx_plugin_sdk import PluginContext, PluginServices
from plugins.moderation.plugin import QQMA_GROUP_MODERATION_CONTEXT_BLOCK
from plugins.persona_progression.plugin import PersonaProgressionPlugin, QQMA_PROMPT_FRAGMENTS_OPERATION
from alyx_interaction_runtime.app.openclaw_persistent_backend import _message_text_for_payload
from alyx_interaction_runtime.app.plugin_dispatch import collect_qqma_prompt_fragments
from plugins.memory.assemble_qqma_memory_prompt import render_front_memory_sections


class _SceneMemory:
    def __init__(self, scenes: list[dict]) -> None:
        self.scenes = scenes
        self.calls: list[tuple[str, str]] = []

    def get_possible_scenes(self, *, user_id: str = '', group_id: str = '') -> list[dict]:
        self.calls.append((user_id, group_id))
        return [dict(scene) for scene in self.scenes]


def _presence_lines(payload: dict, *, current_text: str, slot: str = 'alyx_presence', memory=None) -> list[str]:
    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    identity = payload.get('identity_augmentation') if isinstance(payload.get('identity_augmentation'), dict) else {}
    plugin = PersonaProgressionPlugin(services=PluginServices(memory=memory)) if memory is not None else PersonaProgressionPlugin()
    decision = plugin.on_message(PluginContext.from_legacy('', {
        '_alyx_internal_operation': QQMA_PROMPT_FRAGMENTS_OPERATION,
        '_alyx_internal_payload': {
            'user_id': str(speaker.get('user_id') or payload.get('user_id') or identity.get('user_id') or ''),
            'group_id': str(speaker.get('group_id') or payload.get('group_id') or ''),
            'current_text': current_text,
            'task_type': str(payload.get('task_type') or ''),
            'identity_augmentation': identity,
        },
    })).payload['decision']
    fragments = decision['fragments']
    fragment = next((item for item in fragments if item.get('slot') == slot), {})
    return list(fragment.get('lines') or [])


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
    memory = _SceneMemory(scenes)
    with patch('plugins.persona_progression.plugin.get_wardrobe_state', return_value=wardrobe):
        ordinary = '\n'.join(_presence_lines(payload, current_text='继续聊吧', memory=memory))
        changing = '\n'.join(_presence_lines(payload, current_text='换成衣柜里的备用装', memory=memory))
    assert memory.calls == [('u1', 'g1'), ('u1', 'g1')]
    assert ordinary.count('outfit_1「当前装」') == 1
    assert '备用服装描述' not in ordinary
    assert '衣柜可选: 1套（用户明确换装时提供详情）' in ordinary
    assert '- outfit_2「备用装」: 备用服装描述' in changing
    for required in (
        'scene群共享/私聊隔离', '#1事实', '#2-3时序待验',
        '新增写下一连续空槽', '空text清除', 'confidence<0.75不写',
    ):
        assert required in ordinary
    assert len(ordinary) < len(changing)
    assert len(ordinary) <= 250
    assert len(QQMA_GROUP_MODERATION_CONTEXT_BLOCK) <= 130
    assert 'AGENTS「QQMA Group Moderation Policy」' in QQMA_GROUP_MODERATION_CONTEXT_BLOCK
    assert '`moderation_actions`仅请求，执行层校验' in QQMA_GROUP_MODERATION_CONTEXT_BLOCK


def test_story_state_and_unlock_output_contract_remain_complete() -> None:
    payload = {
        'task_type': 'chat',
        'user_id': 'u1',
        'identity_augmentation': {'user_id': 'u1', 'augmentation': {'affinity': {'status': {
            'level': 'close', 'stage': '亲密', 'score': 79, 'trust_score': 74,
            'tone_rule': '熟悉亲近，任务优先', 'chapter_progress': 59,
            'storyline': {
                'chapter': 3, 'title': '信任建立', 'chapter_progress': 59,
                'chapter_boundary_progress': 59,
                'chapter_unlock_interaction': {
                    'target_chapter': 4, 'field': 'chapter_3_to_4_unlock',
                    'event_id': 'chapter_3_trust_bridge', 'title': '建立羁绊',
                    'requirement': '完成一次证明可靠、认真倾听或兑现承诺的互动。',
                },
            },
        }}}},
    }
    rendered = '\n'.join(_presence_lines(payload, current_text='今晚一起兑现承诺', slot='relationship'))
    for required in (
        '剧情=C3《信任建立》@59%', '下一章=C4；解锁状态=', '门槛=',
        '印象画=chapter_3_trust_bridge《建立羁绊》',
        '解锁事件=target_chapter=4,field=chapter_3_to_4_unlock,event_id=chapter_3_trust_bridge',
    ):
        assert required in rendered
    for skill_owned in ('chapter_progress_delta≤', 'affinity.chapter_unlock:requested=true', 'interaction_type∈', 'image_prompt='):
        assert skill_owned not in rendered
    assert '解锁C4需' not in rendered and '进度59%' not in rendered
    assert len(rendered) <= 480


def test_dynamic_fixed_blocks_stay_within_scene_budgets() -> None:
    wardrobe = {
        'current_outfit_id': 'outfit_1',
        'current_outfit': {'id': 'outfit_1', 'name': '当前装', 'prompt': '当前服装描述'},
        'outfits': [{'id': 'outfit_1', 'name': '当前装', 'prompt': '当前服装描述'}],
    }
    scenes = [{'number': 1, 'text': '正在聊天', 'confidence': 0.95}]
    affinity = {
        'status': {
            'level': 'close', 'stage': '亲密', 'score': 79, 'trust_score': 74,
            'tone_rule': '熟悉亲近，任务优先', 'chapter_progress': 59,
            'storyline': {
                'chapter': 3, 'title': '信任建立', 'chapter_boundary_progress': 59,
                'chapter_unlock_interaction': {
                    'target_chapter': 4, 'field': 'chapter_3_to_4_unlock',
                    'event_id': 'chapter_3_trust_bridge', 'title': '建立羁绊',
                    'requirement': '完成一次证明可靠、认真倾听或兑现承诺的互动。',
                },
            },
        },
    }

    def payload(group_id: str) -> dict:
        return {
            'task_type': 'chat', 'message_id': '12345', 'current_user_message': '今晚一起兑现承诺',
            'current_speaker': {'user_id': 'u1', 'group_id': group_id, 'nickname': '测试用户', 'roles': ['member']},
            'identity_augmentation': {'user_id': 'u1', 'augmentation': {'affinity': affinity}},
            'reply_delivery': {'direct_bot_mention': bool(group_id)},
        }

    with patch('plugins.persona_progression.plugin.get_wardrobe_state', return_value=wardrobe), patch(
        'plugins.memory.service.MemoryPluginService.get_possible_scenes', return_value=scenes,
    ), patch(
        'plugins.memory.service.MemoryPluginService.assemble_front_prompt',
        return_value={
            'prompt_text': '【临时记忆】\n- 无\n【稳定记忆】\n- 无\n【长期记忆】\n- 无',
            'front_prompt': {},
        },
    ):
        group = payload('g1')
        private = payload('')
        for current in (group, private):
            current['plugin_prompt_fragments'] = collect_qqma_prompt_fragments({
                'task_type': current['task_type'],
                'scene': 'group' if current['current_speaker']['group_id'] else 'private',
                'message_id': current['message_id'],
                'user_id': current['current_speaker']['user_id'],
                'group_id': current['current_speaker']['group_id'],
                'current_text': current['current_user_message'],
                'current_user_message': current['current_user_message'],
                'current_speaker': current['current_speaker'],
                'reply_delivery': current['reply_delivery'],
                'identity_augmentation': current['identity_augmentation'],
            })
        _message_text_for_payload(group)
        private_message = _message_text_for_payload(private)

    group_blocks = {row['block_id']: row['chars'] for row in group['_prompt_plan']['blocks']}
    private_blocks = {row['block_id']: row['chars'] for row in private['_prompt_plan']['blocks']}
    assert group['_prompt_plan']['total_chars'] <= 1000
    assert private['_prompt_plan']['total_chars'] <= 1050
    assert group_blocks['plugin:relationship'] <= 540
    assert group_blocks['plugin:alyx_presence'] <= 250
    assert group_blocks['plugin:group_moderation'] <= 130
    assert group_blocks['plugin:reply_strategy'] <= 75
    assert group_blocks['plugin:speaker_identity'] <= 110
    assert private_blocks['plugin:memory_build'] <= 210
    assert '【记忆构建】' in private_message
    assert 'reason:"长期价值"}`' in private_message and 'reason:"长期价值"}}`' not in private_message


def test_persona_scene_read_is_memory_service_only_and_fails_closed() -> None:
    memory = _SceneMemory([{'number': 1, 'text': 'Alyx 在花园里等候', 'confidence': 0.96}])
    payload = {'current_speaker': {'user_id': 'u-scene', 'group_id': 'g-scene'}}
    rendered = '\n'.join(_presence_lines(payload, current_text='继续聊吧', memory=memory))
    assert memory.calls == [('u-scene', 'g-scene')]
    assert '当前场景: Alyx 在花园里等候 (confidence=0.96)' in rendered

    unavailable = PersonaProgressionPlugin(services=PluginServices(memory=object()))
    result = unavailable.on_message(PluginContext.from_legacy('', {
        '_alyx_internal_operation': QQMA_PROMPT_FRAGMENTS_OPERATION,
        '_alyx_internal_payload': {'user_id': 'u-scene', 'group_id': 'g-scene', 'current_text': '继续聊吧'},
    })).payload['decision']
    assert result.get('outcome') == 'available'
    unavailable_lines = [line for fragment in result.get('fragments', []) for line in fragment.get('lines', [])]
    assert '当前场景: 未记录' in unavailable_lines
    assert not any('Alyx 在花园里等候' in line for line in unavailable_lines)

    proactive = PersonaProgressionPlugin(services=PluginServices(memory=memory)).on_message(PluginContext.from_legacy('', {
        '_alyx_internal_operation': QQMA_PROMPT_FRAGMENTS_OPERATION,
        '_alyx_internal_payload': {'user_id': 'u-scene', 'group_id': 'g-scene', 'task_type': 'group_proactive_topic'},
    })).payload['decision']
    assert proactive == {'outcome': 'available', 'fragments': []}
    assert memory.calls == [('u-scene', 'g-scene')]
    source = (Path(__file__).resolve().parents[1] / 'plugins' / 'persona_progression' / 'plugin.py').read_text(encoding='utf-8')
    assert 'import get_possible_scenes' not in source


if __name__ == '__main__':
    test_memory_prompt_drops_ranking_internals_but_keeps_evidence()
    test_fixed_policy_blocks_are_compact_without_contract_loss()
    test_story_state_and_unlock_output_contract_remain_complete()
    test_dynamic_fixed_blocks_stay_within_scene_budgets()
    test_persona_scene_read_is_memory_service_only_and_fails_closed()
    print('PASS: QQMA prompt slimming preserves memory, scene, moderation, and story contracts')
