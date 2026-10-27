#!/usr/bin/env python3
from __future__ import annotations

import inspect
from pathlib import Path

from qq_agent_service.app.reply_normalizer import normalize_model_reply_with_metadata
from plugins.moderation.actions import apply_qqma_moderation_actions, normalize_moderation_actions
from plugins.moderation import actions as qqma_moderation_actions
from qq_agent_service.app.user_profile_service import apply_affinity_delta


def test_metadata_defaults_are_structured() -> None:
    normalized = normalize_model_reply_with_metadata('{"user_id":"534612161","message_id":"msg-9002","reply":"收到喵","safety":"ok","reason":""}')
    assert normalized['reply'] == '收到喵'
    assert normalized['metadata']['user_id'] == '534612161'
    assert normalized['metadata']['message_id'] == 'msg-9002'
    assert normalized['metadata']['reason'] == ''
    assert normalized['metadata']['message_confidence'] == {'score': 0.5, 'stance': 'uncertain'}
    assert normalized['metadata']['scene'] == {'number': 1, 'text': '', 'confidence': 0.5}
    assert normalized['metadata']['affinity']['event_type'] == 'casual'
    assert normalized['metadata']['affinity']['delta_affinity'] == 0
    assert normalized['metadata']['affinity']['delta_trust'] == 0
    assert normalized['metadata']['affinity']['reason_tag'] == 'unclear'
    assert normalized['metadata']['affinity']['key_memory'] == ''
    assert normalized['metadata']['affinity']['key_memories'] == []
    assert 'impression' not in normalized['metadata']
    assert normalized['metadata']['item_changes'] == []
    assert normalized['metadata']['moderation_actions'] == []


def test_chapter_progress_is_not_a_writable_affinity_parameter() -> None:
    assert 'chapter_progress' not in inspect.signature(apply_affinity_delta).parameters


def test_chapter_progress_delta_is_clamped_to_five_per_turn() -> None:
    for requested, expected in ((19, 5), (10, 5), (5, 5), (4, 4), (0, 0)):
        raw = {
            'user_id': '534612161',
            'reply': '收到喵',
            'affinity': {'chapter_progress_delta': requested},
        }
        affinity = normalize_model_reply_with_metadata(raw)['metadata']['affinity']
        assert affinity['chapter_progress_delta'] == expected


def test_stringified_affinity_and_item_changes_are_parsed_but_impression_is_rejected() -> None:
    raw = {
        'user_id': '534612161',
        'message_id': 'group-msg-001',
        'mention_user_ids': ['1677023143'],
        'reply': '吃掉了喵',
        'message_confidence': '{"score":0.82,"stance":"believe","reason":"符合用户长期发言风格和上下文"}',
        'safety': 'ok',
        'reason': '',
        'scene': '{"number":1,"text":"主人正在上班","confidence":0.93}',
        'affinity': '{"event_type":"relationship_positive","delta_affinity":1,"delta_trust":1,"scene_id":"quiet_accompany_01","branch_flag":"accepted_care","chapter_progress":99,"chapter_progress_delta":2,"chapter_unlock":{"requested":true,"target_chapter":2,"field":"chapter_1_to_2_unlock","event_id":"chapter_1_first_observe","interaction_type":"key_dialogue","evidence":"完成一次稳定友好的关键对话","image_prompt":"Alyx和用户头像","confidence":0.91},"confidence":0.91,"reason_tag":"gift_feed","reason":"确实投喂并陪伴","key_memory":"用户第一次认真投喂Alyx","key_memories":["一起完成一次关键修复"]}',
        'impression': '{"profile_ops":[{"op":"add","category":"preference","polarity":"positive","text":"偏好 affinity/impression/item_changes 顶层结构化","aliases":[],"confidence":0.86}],"confidence":0.86,"reason":"用户明确要求"}',
        'item_changes': '[{"item":"小鱼干","delta":-1,"reason":"主人奖励Alyx吃小鱼干"}]',
    }
    normalized = normalize_model_reply_with_metadata(raw)
    meta = normalized['metadata']
    assert meta['message_id'] == 'group-msg-001'
    assert 'mention_user_ids' not in meta
    assert meta['message_confidence']['score'] == 0.82
    assert meta['message_confidence']['stance'] == 'believe'
    assert 'reason' not in meta['message_confidence']
    assert meta['scene'] == {'number': 1, 'text': '主人正在上班', 'confidence': 0.93}
    assert meta['affinity']['event_type'] == 'relationship_positive'
    assert meta['affinity']['delta_affinity'] == 1
    assert meta['affinity']['delta_trust'] == 1
    assert 'chapter_progress' not in meta['affinity']
    assert meta['affinity']['chapter_progress_delta'] == 2
    assert meta['affinity']['chapter_unlock']['field'] == 'chapter_1_to_2_unlock'
    assert meta['affinity']['chapter_unlock']['event_id'] == 'chapter_1_first_observe'
    assert meta['affinity']['chapter_unlock']['interaction_type'] == 'key_dialogue'
    assert meta['affinity']['key_memory'] == '用户第一次认真投喂Alyx'
    assert meta['affinity']['key_memories'] == ['一起完成一次关键修复']
    assert 'reason' not in meta['affinity']
    assert 'impression' not in meta
    assert meta['item_changes'][0]['name'] == '小鱼干'
    assert meta['item_changes'][0]['delta'] == -1


def test_item_changes_are_structural_without_catalog_interpretation() -> None:
    raw = {
        'reply': '去猫猫商店看看喵',
        'item_changes': [
            {'item': '未知礼物', 'action': 'grant', 'quantity': '2', 'reason_tag': 'untrusted'},
            {'item_id': 'opaque:item', 'change': '-3'},
            {'unexpected': 'ignored'},
        ],
    }
    normalized = normalize_model_reply_with_metadata(raw)
    assert normalized['reply'] == '去猫猫商店看看喵'
    assert normalized['metadata']['item_changes'] == [
        {'name': '未知礼物', 'action': 'grant', 'quantity': 2, 'reason': 'untrusted'},
        {'item_id': 'opaque:item', 'delta': -3},
    ]
    source = (Path(__file__).resolve().parents[1] / 'qq_agent_service/app/reply_normalizer.py').read_text(encoding='utf-8')
    assert 'cat_feeding' not in source


def test_scene_and_single_reason_contract_are_canonicalized() -> None:
    raw = {
        'user_id': '534612161',
        'reply': '主人路上注意安全喵',
        'message_confidence': {'score': 0.94, 'stance': 'believe', 'reason': 'legacy duplicate'},
        'reason': '主人明确说自己正在上班路上。',
        'scene': {'number': 1, 'text': '主人正在上班路上', 'confidence': 0.94},
        'affinity': {'event_type': 'casual', 'delta_affinity': 0, 'delta_trust': 0, 'confidence': 0.5, 'event_tag': 'commute', 'reason': 'legacy duplicate'},
        'impression': {'profile_ops': [], 'confidence': 0.5, 'reason': 'legacy duplicate'},
        'item_changes': [],
    }
    meta = normalize_model_reply_with_metadata(raw)['metadata']
    assert meta['reason'] == '主人明确说自己正在上班路上。'
    assert meta['scene'] == {'number': 1, 'text': '主人正在上班路上', 'confidence': 0.94}
    assert meta['affinity']['reason_tag'] == 'commute'
    assert 'reason' not in meta['message_confidence']
    assert 'reason' not in meta['scene']
    assert 'reason' not in meta['affinity']
    assert 'impression' not in meta


def test_nested_scene_and_wardrobe_command_are_preserved_for_compatibility() -> None:
    raw = {
        'user_id': '534612161',
        'reply': '换好了。',
        'scene': {
            'context': 'group',
            'current': {'text': '暖色休息厅帘幕旁', 'confidence': 0.98},
            'outfit': {
                'action': 'add_and_set_current',
                'id': 'outfit_002',
                'name': '雪白夜宴黑丝装',
                'description': '白色露肩荷叶边短裙，搭配薄透黑丝和黑色一字扣高跟鞋',
            },
        },
    }
    scene = normalize_model_reply_with_metadata(raw)['metadata']['scene']
    assert scene == {
        'number': 1,
        'text': '暖色休息厅帘幕旁',
        'confidence': 0.98,
        'outfit': {
            'action': 'add_and_set_current',
            'id': 'outfit_002',
            'name': '雪白夜宴黑丝装',
            'prompt': '白色露肩荷叶边短裙，搭配薄透黑丝和黑色一字扣高跟鞋',
        },
    }


def test_moderation_actions_are_structured_metadata() -> None:
    raw = {
        'user_id': '534612161',
        'message_id': 'group-msg-002',
        'reply': '已按群规处理。',
        'safety': 'ok',
        'reason': '',
        'moderation_actions': [
            {
                'action': 'mute',
                'target_user_id': '1094950020',
                'duration_seconds': 600,
                'evidence_message_id': '913196933',
                'reason': '重复辱骂刷屏',
            },
            {
                'action': 'delete',
                'message_id': '913196933',
                'reason': '清理违规消息',
            },
        ],
    }
    normalized = normalize_model_reply_with_metadata(raw)
    actions = normalized['metadata']['moderation_actions']
    assert actions == [
        {
            'action': 'mute',
            'reason': '重复辱骂刷屏',
            'category': '',
            'target_user_id': '1094950020',
            'evidence_message_id': '913196933',
            'duration_seconds': 600,
        },
        {
            'action': 'recall',
            'reason': '清理违规消息',
            'category': '',
            'evidence_message_id': '913196933',
        },
    ]


def test_moderation_actions_align_with_group_moderation_skill_helpers() -> None:
    actions = normalize_moderation_actions([
        {'action': 'unban', 'target_user_id': '2105272244', 'reason': '主人要求解除禁言'},
        {'action': 'set_group_card', 'target_user_id': '2105272244', 'card': '总部团副 ICECAY', 'reason': '主人指定群名片'},
        {'action': 'set_essence_msg', 'message_id': '913196933', 'reason': '主人要求设精'},
    ])
    assert actions == [
        {
            'action': 'unmute',
            'reason': '主人要求解除禁言',
            'category': '',
            'target_user_id': '2105272244',
        },
        {
            'action': 'set_group_card',
            'reason': '主人指定群名片',
            'category': '',
            'target_user_id': '2105272244',
            'card': '总部团副 ICECAY',
        },
        {
            'action': 'set_essence',
            'reason': '主人要求设精',
            'category': '',
            'evidence_message_id': '913196933',
        },
    ]


def test_mention_user_ids_are_ignored_metadata() -> None:
    raw = '{"user_id":"534612161","mention_user_ids":["1677023143","not-a-qq","1677023143"],"reply":"你好呀喵","safety":"ok","reason":""}'
    normalized = normalize_model_reply_with_metadata(raw)
    assert normalized['reply'] == '你好呀喵'
    assert normalized['metadata']['user_id'] == '534612161'
    assert 'mention_user_ids' not in normalized['metadata']


def test_moderation_action_executor_dry_run_and_missing_target() -> None:
    actions = normalize_moderation_actions([
        {'action': 'mute', 'target_user_id': '1094950020', 'duration_seconds': 600, 'evidence_message_id': '913196933', 'reason': '重复辱骂刷屏'},
        {'action': 'unmute', 'target_user_id': '2105272244', 'reason': '解除禁言'},
        {'action': 'mute', 'duration_seconds': 600, 'evidence_message_id': '913196934', 'reason': '缺目标'},
    ])
    results = apply_qqma_moderation_actions(actions, group_id='1072756612', source_user_id='534612161', source_message_id='913196933', dry_run=True)
    assert results[0]['ok'] is True
    assert results[0]['skipped'] is True
    assert results[0]['reason'] == 'dry_run'
    assert results[1]['action'] == 'unmute'
    assert results[1]['ok'] is True
    assert results[1]['skipped'] is True
    assert results[1]['reason'] == 'dry_run'
    assert results[2]['ok'] is False
    assert results[2]['skipped'] is True
    assert results[2]['reason'] == 'missing_target_user_id'


def test_multi_evidence_recall_keeps_terminal_mute_action() -> None:
    raw_actions = [
        {'action': 'recall', 'message_id': '888809991', 'target_user_id': '2105272244', 'reason': '第一条攻击'},
        {'action': 'recall', 'message_id': '76923417', 'target_user_id': '2105272244', 'reason': '第二条攻击'},
        {'action': 'recall', 'message_id': '311034676', 'target_user_id': '2105272244', 'reason': '第三条攻击'},
        {'action': 'recall', 'message_id': '415695949', 'target_user_id': '2105272244', 'reason': '第四条攻击'},
        {'action': 'mute', 'target_user_id': '2105272244', 'duration_seconds': 60, 'reason': '连续攻击'},
    ]
    actions = normalize_moderation_actions(raw_actions)
    assert len(actions) == 5
    assert [item['action'] for item in actions] == ['recall', 'recall', 'recall', 'recall', 'mute']
    assert actions[3]['evidence_message_id'] == '415695949'
    assert actions[4]['duration_seconds'] == 60

    results = apply_qqma_moderation_actions(
        actions,
        group_id='111840729',
        source_user_id='534612161',
        source_message_id='-566794395',
        dry_run=True,
    )
    assert len(results) == 5
    assert all(item['ok'] is True and item['reason'] == 'dry_run' for item in results)
    assert results[4]['action'] == 'mute'
    assert results[4]['duration_seconds'] == 60


def test_moderation_action_bound_remains_audited() -> None:
    events: list[tuple[str, dict]] = []
    old_audit = qqma_moderation_actions.audit
    try:
        qqma_moderation_actions.audit = lambda event, **fields: events.append((event, fields))
        actions = normalize_moderation_actions([
            {'action': 'recall', 'message_id': str(100000000 + index), 'reason': f'证据 {index}'}
            for index in range(9)
        ])
    finally:
        qqma_moderation_actions.audit = old_audit

    assert len(actions) == qqma_moderation_actions.MAX_ACTIONS == 8
    assert events == [('qqma_moderation_actions_truncated', {
        'raw_action_count': 9,
        'valid_action_count': 9,
        'kept_action_count': 8,
        'dropped_valid_action_count': 1,
    })]


def test_poke_bypasses_protected_member_moderation_guard() -> None:
    calls: list[dict] = []

    class FakeClient:
        def send_poke(self, user_id, group_id=None):
            calls.append({'user_id': user_id, 'group_id': group_id})
            return {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}

    old_is_deputy = qqma_moderation_actions.is_deputy_or_above
    old_client = qqma_moderation_actions.get_snowluma_client
    try:
        qqma_moderation_actions.is_deputy_or_above = lambda user_id: True
        qqma_moderation_actions.get_snowluma_client = lambda: FakeClient()
        results = apply_qqma_moderation_actions(
            [{'action': 'poke', 'target_user_id': '534612161', 'reason': '主人要求测试 poke'}],
            group_id='1072756612',
            source_user_id='534612161',
            source_message_id='733877307',
        )
    finally:
        qqma_moderation_actions.is_deputy_or_above = old_is_deputy
        qqma_moderation_actions.get_snowluma_client = old_client

    assert calls == [{'user_id': '534612161', 'group_id': '1072756612'}]
    assert results[0]['action'] == 'poke'
    assert results[0]['ok'] is True
    assert results[0]['skipped'] is False
    assert results[0]['reason'] == ''


def test_cross_group_poke_uses_action_group_for_system_master() -> None:
    calls: list[dict] = []

    class FakeClient:
        def send_poke(self, user_id, group_id=None):
            calls.append({'user_id': user_id, 'group_id': group_id})
            return {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}

    old_client = qqma_moderation_actions.get_snowluma_client
    try:
        qqma_moderation_actions.get_snowluma_client = lambda: FakeClient()
        actions = normalize_moderation_actions([
            {'action': 'poke', 'group_id': '111840729', 'target_user_id': '2105272244', 'reason': '主人要求跨群 poke'},
        ])
        results = apply_qqma_moderation_actions(
            actions,
            group_id='1072756612',
            source_user_id='534612161',
            source_message_id='703444896',
        )
    finally:
        qqma_moderation_actions.get_snowluma_client = old_client

    assert actions[0]['group_id'] == '111840729'
    assert calls == [{'user_id': '2105272244', 'group_id': '111840729'}]
    assert results[0]['group_id'] == '111840729'
    assert results[0]['ok'] is True
    assert results[0]['skipped'] is False


def test_cross_group_action_requires_system_master() -> None:
    calls: list[dict] = []

    class FakeClient:
        def send_poke(self, user_id, group_id=None):
            calls.append({'user_id': user_id, 'group_id': group_id})
            return {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}

    old_client = qqma_moderation_actions.get_snowluma_client
    try:
        qqma_moderation_actions.get_snowluma_client = lambda: FakeClient()
        results = apply_qqma_moderation_actions(
            [{'action': 'poke', 'group_id': '111840729', 'target_user_id': '2105272244', 'reason': '跨群 poke'}],
            group_id='1072756612',
            source_user_id='2105272244',
            source_message_id='703444896',
        )
    finally:
        qqma_moderation_actions.get_snowluma_client = old_client

    assert calls == []
    assert results[0]['group_id'] == '111840729'
    assert results[0]['ok'] is False
    assert results[0]['skipped'] is True
    assert results[0]['reason'] == 'cross_group_requires_system_master'


def test_empty_reply_keeps_structured_metadata() -> None:
    raw = '{"user_id":"534612161","message_id":"msg-quiet","reply":"","message_confidence":0.2,"safety":"ok","reason":"","affinity":{"event_type":"casual","delta_affinity":0,"delta_trust":0,"scene_id":"","branch_flag":"","chapter_progress_delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"impression":{"summary_delta":"","tags":[],"traits":[],"preferences":[],"notes":[],"confidence":0.5,"reason":""},"item_changes":[]}'
    normalized = normalize_model_reply_with_metadata(raw)
    assert normalized['reply'] == 'NO_REPLY'
    assert normalized['metadata']['message_confidence'] == {'score': 0.2, 'stance': 'uncertain'}
    assert normalized['metadata']['message_id'] == 'msg-quiet'
    assert normalized['metadata']['affinity']['event_type'] == 'casual'
    assert 'impression' not in normalized['metadata']
    assert normalized['metadata']['item_changes'] == []


if __name__ == '__main__':
    test_metadata_defaults_are_structured()
    test_chapter_progress_is_not_a_writable_affinity_parameter()
    test_stringified_affinity_and_item_changes_are_parsed_but_impression_is_rejected()
    test_item_changes_are_structural_without_catalog_interpretation()
    test_scene_and_single_reason_contract_are_canonicalized()
    test_moderation_actions_are_structured_metadata()
    test_moderation_actions_align_with_group_moderation_skill_helpers()
    test_mention_user_ids_are_ignored_metadata()
    test_moderation_action_executor_dry_run_and_missing_target()
    test_multi_evidence_recall_keeps_terminal_mute_action()
    test_moderation_action_bound_remains_audited()
    test_poke_bypasses_protected_member_moderation_guard()
    test_cross_group_poke_uses_action_group_for_system_master()
    test_cross_group_action_requires_system_master()
    test_empty_reply_keeps_structured_metadata()
    print('OK: QQMA output contract metadata verified')
