#!/usr/bin/env python3
from __future__ import annotations

import inspect
from pathlib import Path

from alyx_interaction_runtime.app.reply_normalizer import normalize_model_reply_with_metadata
from plugins.moderation.actions import apply_qqma_moderation_actions, normalize_moderation_actions
from plugins.moderation import actions as qqma_moderation_actions
from plugins.persona_progression.profile_state import apply_affinity_delta


def test_framework_metadata_is_structural_and_plugin_fields_are_opaque() -> None:
    normalized = normalize_model_reply_with_metadata('{"user_id":"534612161","message_id":"msg-9002","reply":"收到喵","safety":"ok","reason":""}')
    assert normalized['reply'] == '收到喵'
    assert normalized['metadata'] == {
        'user_id': '534612161',
        'message_id': 'msg-9002',
        'reason': '',
        'message_confidence': {'score': 0.5, 'stance': 'uncertain'},
        'moderation_actions': [],
    }
    assert not ({'scene', 'affinity', 'item_changes'} & set(normalized['metadata']))


def test_chapter_progress_is_not_a_writable_affinity_parameter() -> None:
    assert 'chapter_progress' not in inspect.signature(apply_affinity_delta).parameters


def test_persona_plugin_owns_affinity_caps() -> None:
    from plugins.persona_progression.plugin import _normalize_qqma_affinity
    for requested, expected in ((19, 5), (10, 5), (5, 5), (4, 4), (0, 0)):
        affinity = _normalize_qqma_affinity({'chapter_progress_delta': requested})
        assert affinity is not None
        assert affinity['chapter_progress_delta'] == expected


def test_plugin_fields_are_carried_opaque_without_framework_aliases() -> None:
    raw = {
        'user_id': '534612161',
        'message_id': 'group-msg-001',
        'reply': '吃掉了喵',
        'scene': '{"number":1,"text":"主人正在上班","confidence":0.93}',
        'affinity': '{"event_type":"relationship_positive","delta_affinity":1,"delta_trust":1,"chapter_progress_delta":2}',
        'item_changes': '[{"item":"小鱼干","delta":-1,"reason":"主人奖励Alyx吃小鱼干"}]',
        'impression': {'must_not_cross_boundary': True},
    }
    meta = normalize_model_reply_with_metadata(raw)['metadata']
    assert meta['scene'] == {'number': 1, 'text': '主人正在上班', 'confidence': 0.93}
    assert meta['affinity'] == {
        'event_type': 'relationship_positive', 'delta_affinity': 1,
        'delta_trust': 1, 'chapter_progress_delta': 2,
    }
    assert meta['item_changes'] == [{'item': '小鱼干', 'delta': -1, 'reason': '主人奖励Alyx吃小鱼干'}]
    assert 'impression' not in meta
    source = (Path(__file__).resolve().parents[1] / 'alyx_interaction_runtime/app/reply_normalizer.py').read_text(encoding='utf-8')
    assert '_normalize_qqma_affinity' not in source
    assert 'MAX_CHAPTER_PROGRESS_DELTA' not in source


def test_persona_owns_scene_and_wardrobe_schema() -> None:
    from plugins.persona_progression.plugin import _normalize_qqma_scene
    scene = _normalize_qqma_scene({
        'current': {'text': '暖色休息厅帘幕旁', 'confidence': 0.98},
        'outfit': {
            'action': 'add_and_set_current',
            'id': 'outfit_002',
            'name': '雪白夜宴黑丝装',
            'description': '白色露肩荷叶边短裙',
        },
    })
    assert scene == {
        'number': 1,
        'text': '暖色休息厅帘幕旁',
        'confidence': 0.98,
        'outfit': {
            'action': 'add_and_set_current',
            'id': 'outfit_002',
            'name': '雪白夜宴黑丝装',
            'prompt': '白色露肩荷叶边短裙',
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


def test_empty_reply_keeps_opaque_plugin_metadata() -> None:
    raw = '{"user_id":"534612161","message_id":"msg-quiet","reply":"","message_confidence":0.2,"safety":"ok","reason":"","affinity":{"event_type":"casual","delta_affinity":0,"delta_trust":0,"scene_id":"","branch_flag":"","chapter_progress_delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"impression":{"summary_delta":"","tags":[],"traits":[],"preferences":[],"notes":[],"confidence":0.5,"reason":""},"item_changes":[]}'
    normalized = normalize_model_reply_with_metadata(raw)
    assert normalized['reply'] == 'NO_REPLY'
    assert normalized['metadata']['message_confidence'] == {'score': 0.2, 'stance': 'uncertain'}
    assert normalized['metadata']['message_id'] == 'msg-quiet'
    assert normalized['metadata']['affinity']['event_type'] == 'casual'
    assert 'impression' not in normalized['metadata']
    assert normalized['metadata']['item_changes'] == []


if __name__ == '__main__':
    test_framework_metadata_is_structural_and_plugin_fields_are_opaque()
    test_chapter_progress_is_not_a_writable_affinity_parameter()
    test_persona_plugin_owns_affinity_caps()
    test_plugin_fields_are_carried_opaque_without_framework_aliases()
    test_persona_owns_scene_and_wardrobe_schema()
    test_moderation_actions_are_structured_metadata()
    test_moderation_actions_align_with_group_moderation_skill_helpers()
    test_mention_user_ids_are_ignored_metadata()
    test_moderation_action_executor_dry_run_and_missing_target()
    test_multi_evidence_recall_keeps_terminal_mute_action()
    test_moderation_action_bound_remains_audited()
    test_poke_bypasses_protected_member_moderation_guard()
    test_cross_group_poke_uses_action_group_for_system_master()
    test_cross_group_action_requires_system_master()
    test_empty_reply_keeps_opaque_plugin_metadata()
    print('OK: QQMA output contract metadata verified')
