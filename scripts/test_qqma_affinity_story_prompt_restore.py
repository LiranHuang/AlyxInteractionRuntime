from __future__ import annotations

from plugins.persona_progression.plugin import PersonaProgressionPlugin, QQMA_PROMPT_FRAGMENTS_OPERATION
from alyx_plugin_sdk import PluginContext


def _payload() -> dict:
    user_id = 'persona-test-user'
    return {
        'task_type': 'chat',
        'user_id': user_id,
        'identity_augmentation': {
            'user_id': user_id,
            'augmentation': {
                'enabled': True,
                'user_id': user_id,
                'affinity': {
                    'level': 'close',
                    'tone_rule': '熟悉亲近，任务优先',
                    'key_memories': ['用户曾认真兑现承诺'],
                    'status': {
                        'level': 'close',
                        'score': 79,
                        'trust_score': 74,
                        'stage': '亲密',
                        'tone_rule': '熟悉亲近，任务优先',
                        'chapter_progress': 59,
                        'storyline': {
                            'chapter': 3,
                            'chapter_progress': 59,
                            'title': '信任建立',
                            'target_chapter': 4,
                            'target_required_affinity': 80,
                            'target_required_trust': 75,
                            'chapter_boundary_progress': 59,
                            'chapter_unlock_interaction': {
                                'target_chapter': 4,
                                'field': 'chapter_3_to_4_unlock',
                                'event_id': 'chapter_3_trust_bridge',
                                'title': '建立羁绊',
                                'requirement': '完成一次能证明用户可靠、认真倾听或兑现承诺的门槛互动。',
                            },
                        },
                    },
                },
            },
        },
    }


def _relationship_prompt_lines(payload: dict, *, current_text: str) -> list[str]:
    decision = PersonaProgressionPlugin().on_message(PluginContext.from_legacy('', {
        '_alyx_internal_operation': QQMA_PROMPT_FRAGMENTS_OPERATION,
        '_alyx_internal_payload': {
            'task_type': str(payload.get('task_type') or 'chat'),
            'current_text': current_text,
            'user_id': str(payload.get('user_id') or ''),
            'identity_augmentation': payload.get('identity_augmentation') if isinstance(payload.get('identity_augmentation'), dict) else {},
        },
    })).payload['decision']
    fragment = next((item for item in decision['fragments'] if item.get('slot') == 'relationship'), {})
    return list(fragment.get('lines') or [])


def test_ordinary_turn_keeps_story_state_and_unlock_contract() -> None:
    text = '\n'.join(_relationship_prompt_lines(_payload(), current_text='今晚一起把答应过的事情完成吧'))
    assert '剧情=C3《信任建立》@59%' in text
    assert '下一章=C4；解锁状态=关系数值已达/章节边界已达' in text
    assert '解锁C4需' not in text and '进度59%' not in text
    assert '使用WAI生成' not in text
    assert '印象画=chapter_3_trust_bridge《建立羁绊》' in text
    assert '解锁事件=target_chapter=4,field=chapter_3_to_4_unlock,event_id=chapter_3_trust_bridge' in text
    assert '关键记忆=' not in text


def test_explicit_relationship_query_still_includes_key_memories() -> None:
    text = '\n'.join(_relationship_prompt_lines(_payload(), current_text='我们的关系和剧情进度怎么样'))
    assert '剧情=C3《信任建立》@59%' in text
    assert '关键记忆=用户曾认真兑现承诺' in text


def test_wrong_user_identity_augmentation_has_no_relationship_fragment() -> None:
    payload = _payload()
    payload['user_id'] = 'wrong-user'
    lines = _relationship_prompt_lines(payload, current_text='我们的关系和剧情进度怎么样')
    assert lines == []


if __name__ == '__main__':
    test_ordinary_turn_keeps_story_state_and_unlock_contract()
    test_explicit_relationship_query_still_includes_key_memories()
    test_wrong_user_identity_augmentation_has_no_relationship_fragment()
    print('OK: ordinary QQMA turns retain story progress and chapter unlock contract')
