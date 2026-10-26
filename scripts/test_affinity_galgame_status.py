import copy
from pathlib import Path
from tempfile import TemporaryDirectory

from qq_agent_service.app import cat_feeding
from qq_agent_service.app import user_profile_service as ups


def _with_temp_profiles():
    tmp = TemporaryDirectory()
    old_root = ups.PROFILE_ROOT
    old_log = ups.LOG_PATH
    ups.PROFILE_ROOT = Path(tmp.name) / 'profiles'
    ups.LOG_PATH = Path(tmp.name) / 'qqagent.log'
    return tmp, old_root, old_log


def test_affinity_status_hides_score_but_shows_galgame_state():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        ret = ups.apply_affinity_delta(
            user_id='10001',
            delta=2,
            confidence=0.95,
            reason_tag='gift_feed',
            reason='用户投喂小鱼干，Alyx 接受了投喂',
            group_id='g1',
            message_id='m1',
            event_type='relationship_positive',
            key_memory='用户第一次认真投喂Alyx小鱼干，Alyx接受了这份善意',
        )
        assert ret['updated'] is True
        text = ups.get_affinity_status_text('10001')
        assert text.startswith('【关系状态】(好感度: 52 | 普通｜今日 +2)')
        assert '(信任度: 50 | 今日 +0)' in text
        assert '｜今日 +2' in text
        assert '【标签】' not in text
        assert '【印象】' in text
        assert '【下一章节解锁条件】好感度：59；信任度：54；章节进度：19%' in text
        assert text.count('【下一章节解锁条件】') == 1
        assert '【专属章节动画】第一次被 Alyx 记住（未解锁）' in text
        assert '【动画】' not in text
        assert '【可推进方向】本阶段可考虑购买：投喂：小鱼干/猫条/猫罐头/冻干/金枪鱼罐头/猫薄荷饼干/港奶茶/冻柠茶/鸳鸯茶/红豆冰/香草雪糕/巧克力新地/草莓雪糕。互动程度：普通友好互动即可，先让 Alyx 熟悉你，不要连续刷道具。' in text
        assert '逗猫棒' not in text
        assert '下一段可能和' not in text
        assert '【记忆】' not in text
        admin_text = ups.get_affinity_status_text('10001', include_score=True)
        assert '管理查看：Affinity=52 / 100' in admin_text
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_affinity_trusts_qqma_delta_without_reason_tag_whitelist():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        low_positive = ups.apply_affinity_delta(
            user_id='10002',
            delta=1,
            confidence=0.69,
            reason_tag='helpful_action',
            reason='低于下调后通用阈值的正向互动',
            group_id='g1',
            message_id='m-low-positive',
            event_type='relationship_positive',
        )
        assert low_positive == {'updated': False, 'reason': 'zero_delta'}
        profile = ups.load_user_profile('10002')
        assert profile['affinity']['score'] == 50

        supportive_positive = ups.apply_affinity_delta(
            user_id='10002',
            delta=1,
            confidence=0.75,
            reason_tag='warm_affection',
            reason='QQMA 判定为明确正向亲密互动',
            group_id='g1',
            message_id='m-warm-affection',
            event_type='relationship_positive',
        )
        assert supportive_positive['updated'] is True
        assert supportive_positive['new_score'] == 51

        warm_gesture_positive = ups.apply_affinity_delta(
            user_id='10002',
            delta=1,
            confidence=0.75,
            reason_tag='creative_support',
            reason='QQMA 判定为正向支持互动',
            group_id='g1',
            message_id='m-creative-support',
            event_type='casual',
        )
        assert warm_gesture_positive['updated'] is True
        assert warm_gesture_positive['new_score'] == 52

        image_only = ups.apply_affinity_delta(
            user_id='10002',
            delta=1,
            confidence=0.99,
            reason_tag='image_reply',
            reason='QQMA 已明确给出好感变化，本地不再按 tag 否决',
            group_id='g1',
            message_id='m-image-only',
            event_type='relationship_positive',
        )
        assert image_only['updated'] is True
        assert image_only['new_score'] == 53

        negative = ups.apply_affinity_delta(
            user_id='10002',
            delta=-1,
            confidence=0.6,
            reason_tag='unknown_negative_signal',
            reason='QQMA 判定为明确负向互动',
            group_id='g1',
            message_id='m-negative',
            event_type='relationship_negative',
        )
        assert negative['updated'] is True
        assert negative['new_score'] == 52
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_chapter_progress_cap_preserves_key_node_affinity_tier():
    assert ups._coerce_chapter_progress_delta(19) == 5
    assert ups._coerce_chapter_progress_delta(10) == 5
    assert ups._coerce_chapter_progress_delta(5) == 5
    assert ups._coerce_chapter_progress_delta(4) == 4
    assert ups._contract_positive_affinity_delta(
        3,
        confidence=0.97,
        scene_id='first_normal_interaction',
        chapter_progress_delta=5,
    ) == 3



def test_zero_delta_story_node_and_relationship_trust_are_persisted():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        ret = ups.apply_affinity_delta(
            user_id='10003',
            delta=0,
            delta_trust=1,
            confidence=0.95,
            reason_tag='trust_build',
            reason='关键剧情节点推进但好感不变',
            group_id='g1',
            message_id='m-story-zero',
            event_type='relationship_positive',
            scene_id='',
            branch_flag='accepted_care',
            chapter_progress_delta=40,
        )
        assert ret['updated'] is True
        assert ret['delta'] == 0
        assert ret['trust_delta'] == 1
        assert ret['chapter_progress'] == 5
        assert ret['scene_id'] == 'cat_feed_dried_fish'
        assert '关系变化：好感 +0 / 信任 +1' in ups.get_weekly_settlement_text('10003')
        profile = ups.load_user_profile('10003')
        aff = profile['affinity']
        assert aff['score'] == 50
        assert aff['trust_score'] == 51
        assert aff['chapter'] == 1
        assert aff['branch_history'][-1]['scene_id'] == 'cat_feed_dried_fish'
        assert any(x.get('scene_id') == 'cat_feed_dried_fish' for x in aff['memory_album'])
        assert not any(x.get('scene_id') == 'first_familiar_scent' for x in aff['memory_album'])
        assert not any(x.get('scene_id') == 'trust_bridge_01' for x in aff['memory_album'])
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_chapter_threshold_lock_blocks_positive_delta_without_unlock_field():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        profile = ups.load_user_profile('10004')
        aff = ups._ensure_affinity(profile)
        aff['score'] = 60
        aff['affinity_score'] = 60
        aff['trust_score'] = 55
        aff['chapter_progress'] = 18
        aff['chapter'] = 1
        ups.save_user_profile(profile)

        ret = ups.apply_affinity_delta(
            user_id='10004',
            delta=1,
            delta_trust=1,
            confidence=0.95,
            reason_tag='trust_build',
            reason='日常聊天已到下一章门槛但未消费节点道具',
            group_id='g1',
            message_id='m-lock-block',
            event_type='relationship_positive',
            chapter_progress_delta=2,
        )

        assert ret['updated'] is False
        assert ret['reason'] == 'chapter_locked_requires_unlock_interaction'
        profile_after = ups.load_user_profile('10004')
        aff_after = profile_after['affinity']
        assert aff_after['affinity_score'] == 60
        assert aff_after['trust_score'] == 55
        assert aff_after['chapter_progress'] == 18
        assert aff_after['chapter'] == 1
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_chapter_threshold_lock_caps_scores_before_next_threshold_without_unlock_field():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        profile = ups.load_user_profile('10004-cap')
        aff = ups._ensure_affinity(profile)
        aff['score'] = 59
        aff['affinity_score'] = 59
        aff['trust_score'] = 54
        aff['chapter_progress'] = 10
        aff['chapter'] = 1
        ups.save_user_profile(profile)

        ret = ups.apply_affinity_delta(
            user_id='10004-cap',
            delta=1,
            delta_trust=1,
            confidence=0.95,
            reason_tag='trust_build',
            reason='日常聊天不能越过下一章门槛',
            group_id='g1',
            message_id='m-lock-cap',
            event_type='relationship_positive',
            chapter_progress_delta=2,
        )

        assert ret['updated'] is False
        assert ret['reason'] == 'chapter_locked_requires_unlock_interaction'
        profile_after = ups.load_user_profile('10004-cap')
        aff_after = profile_after['affinity']
        assert aff_after['affinity_score'] == 59
        assert aff_after['trust_score'] == 54
        assert aff_after['chapter_progress'] == 10
        assert aff_after['chapter'] == 1
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_chapter_threshold_lock_unlocks_with_chapter_unlock_field():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        profile = ups.load_user_profile('10005')
        aff = ups._ensure_affinity(profile)
        aff['score'] = 60
        aff['affinity_score'] = 60
        aff['trust_score'] = 55
        aff['chapter_progress'] = 18
        aff['chapter'] = 1
        ups.save_user_profile(profile)

        ret = ups.apply_affinity_delta(
            user_id='10005',
            delta=1,
            delta_trust=1,
            confidence=0.95,
            reason_tag='quality_companionship',
            reason='本次互动满足第一章门槛并输出解锁字段',
            group_id='g1',
            message_id='m-lock-unlock',
            event_type='relationship_positive',
            scene_id='cat_toy_teaser_wand',
            branch_flag='cat_toy_accepted',
            chapter_progress_delta=10,
            item_changes=[{'item_id': 'cat_feed:teaser_wand', 'delta': -1, 'reason': 'chapter_unlock'}],
            chapter_unlock={
                'requested': True,
                'target_chapter': 2,
                'field': 'chapter_1_to_2_unlock',
                'event_id': 'chapter_1_first_observe',
                'interaction_type': 'specific_item',
                'evidence': '真实消耗逗猫棒完成稳定友好的门槛互动',
                'image_prompt': 'Alyx 和用户头像一起完成第一章印象画',
                'confidence': 0.9,
            },
        )

        assert ret['updated'] is True
        assert ret['chapter_unlocked'] is True
        assert ret['chapter'] == 2
        assert ret['chapter_progress'] == 23
        assert ret['scene_id'] == 'noticed_regular_presence'
        assert ret['chapter_unlock_event']['field'] == 'chapter_1_to_2_unlock'
        profile_after = ups.load_user_profile('10005')
        aff_after = profile_after['affinity']
        assert aff_after['affinity_score'] == 61
        assert aff_after['trust_score'] == 56
        assert aff_after['chapter'] == 2
        assert any(x.get('scene_id') == 'noticed_regular_presence' for x in aff_after['memory_album'])
        assert not any(x.get('scene_id') == 'cat_toy_teaser_wand' for x in aff_after['memory_album'])
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_chapter_threshold_lock_unlocks_from_capped_edge_with_unlock_field():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        profile = ups.load_user_profile('10005-edge')
        aff = ups._ensure_affinity(profile)
        aff['score'] = 59
        aff['affinity_score'] = 59
        aff['trust_score'] = 54
        aff['chapter_progress'] = 18
        aff['chapter'] = 1
        ups.save_user_profile(profile)

        ret = ups.apply_affinity_delta(
            user_id='10005-edge',
            delta=1,
            delta_trust=1,
            confidence=0.95,
            reason_tag='quality_companionship',
            reason='门槛边缘互动满足第一章解锁字段',
            group_id='g1',
            message_id='m-lock-unlock-edge',
            event_type='relationship_positive',
            scene_id='cat_toy_teaser_wand',
            branch_flag='cat_toy_accepted',
            chapter_progress_delta=10,
            item_changes=[{'item_id': 'cat_feed:teaser_wand', 'delta': -1, 'reason': 'chapter_unlock'}],
            chapter_unlock={
                'requested': True,
                'target_chapter': 2,
                'field': 'chapter_1_to_2_unlock',
                'event_id': 'chapter_1_first_observe',
                'interaction_type': 'specific_item',
                'evidence': '真实消耗逗猫棒完成稳定友好的门槛互动',
                'image_prompt': 'Alyx 和用户头像一起完成第一章印象画',
                'confidence': 0.9,
            },
        )

        assert ret['updated'] is True
        assert ret['chapter_unlocked'] is True
        assert ret['new_score'] == 60
        assert ret['new_trust'] == 55
        assert ret['chapter'] == 2
        assert ret['chapter_progress'] == 23
        assert ret['scene_id'] == 'noticed_regular_presence'
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_chapter_unlock_field_alone_advances_from_current_chapter_caps():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        profile = ups.load_user_profile('10005-field-only')
        aff = ups._ensure_affinity(profile)
        aff['score'] = 59
        aff['affinity_score'] = 59
        aff['trust_score'] = 54
        aff['chapter_progress'] = 19
        aff['chapter'] = 1
        ups.save_user_profile(profile)

        ret = ups.apply_affinity_delta(
            user_id='10005-field-only',
            delta=0,
            delta_trust=0,
            confidence=0.95,
            reason_tag='trust_build',
            reason='QQMA 只输出章节解锁字段',
            group_id='g1',
            message_id='m-lock-field-only',
            event_type='relationship_positive',
            chapter_unlock={
                'requested': True,
                'target_chapter': 2,
                'field': 'chapter_1_to_2_unlock',
                'event_id': 'chapter_1_first_observe',
                'interaction_type': 'key_dialogue',
                'evidence': '用户完成一次稳定友好的关键对话，Alyx 第一次真正记住用户',
                'image_prompt': 'Alyx 和用户头像一起完成第一章印象画',
                'confidence': 0.9,
            },
        )

        assert ret['updated'] is True
        assert ret['chapter_unlocked'] is True
        assert ret['new_score'] == 60
        assert ret['new_trust'] == 55
        assert ret['chapter'] == 2
        assert ret['chapter_progress'] == 20
        assert ret['chapter_unlock_event']['field'] == 'chapter_1_to_2_unlock'
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_chapter_unlock_with_explicit_zero_progress_advances_once_and_moves_prompt_forward():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        uid = '10005-zero-progress-unlock'
        profile = ups.load_user_profile(uid)
        aff = ups._ensure_affinity(profile)
        aff['score'] = 69
        aff['affinity_score'] = 69
        aff['trust_score'] = 64
        aff['chapter_progress'] = 39
        aff['chapter'] = 2
        aff['recent_message_ids'] = []
        ups.save_user_profile(profile)
        unlock = {
            'requested': True,
            'target_chapter': 3,
            'field': 'chapter_2_to_3_unlock',
            'event_id': 'chapter_2_familiar_presence',
            'interaction_type': 'key_dialogue',
            'evidence': '用户以自然且不催促的方式完成稳定陪伴门槛互动',
            'image_prompt': 'Alyx 和用户头像一起完成第二章印象画',
            'confidence': 0.95,
        }

        first = ups.apply_affinity_delta(
            uid,
            0,
            0.95,
            'stable_presence',
            '显式零进度的合法章节解锁',
            message_id='m-zero-progress-unlock-1',
            event_type='key_dialogue',
            chapter_progress_delta=0,
            chapter_unlock=unlock,
        )

        assert first['updated'] is True
        assert first['chapter_unlocked'] is True
        assert first['chapter'] == 3
        assert first['chapter_progress'] == 40
        assert first['chapter_progress_delta'] == 1

        affinity_context = ups.get_affinity_context(ups.load_user_profile(uid))
        storyline = affinity_context['storyline']
        assert storyline['chapter'] == 3
        assert storyline['chapter_progress'] == 40
        assert storyline['chapter_unlock_interaction']['target_chapter'] == 4
        assert storyline['chapter_unlock_interaction']['field'] == 'chapter_3_to_4_unlock'
        assert 'chapter_2_to_3_unlock' not in storyline['internal_next_hint']
        from plugins.persona_progression.plugin import PersonaProgressionPlugin, QQMA_PROMPT_FRAGMENTS_OPERATION
        from qqa_plugin_sdk import PluginContext

        decision = PersonaProgressionPlugin().on_message(PluginContext.from_legacy('', {
            '_qqa_internal_operation': QQMA_PROMPT_FRAGMENTS_OPERATION,
            '_qqa_internal_payload': {
                'task_type': 'chat',
                'current_text': '',
                'user_profile_context': {'affinity': affinity_context},
            },
        })).payload['decision']
        relationship = next((item for item in decision['fragments'] if item.get('slot') == 'relationship'), {})
        prompt = '\n'.join(relationship.get('lines') or [])
        assert '剧情=C3《信任建立》@40%' in prompt
        assert 'field=chapter_3_to_4_unlock' in prompt
        assert 'field=chapter_2_to_3_unlock' not in prompt

        replay = ups.apply_affinity_delta(
            uid,
            0,
            0.95,
            'stable_presence',
            '旧章节解锁信号回放',
            message_id='m-zero-progress-unlock-2',
            event_type='key_dialogue',
            chapter_progress_delta=0,
            chapter_unlock=unlock,
        )
        assert replay.get('chapter_unlocked') is False
        after_replay = ups.get_affinity_context(ups.load_user_profile(uid))['storyline']
        assert after_replay['chapter'] == 3
        assert after_replay['chapter_progress'] == 40
        assert after_replay['chapter_unlock_interaction']['field'] == 'chapter_3_to_4_unlock'
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_pinned_soulmate_chapter_unlock_is_not_swallowed_by_score_freeze():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        profile = ups.load_user_profile('534612161')
        aff = ups._ensure_affinity(profile)
        aff['score'] = 101
        aff['affinity_score'] = 101
        aff['trust_score'] = 74
        aff['level'] = 'soulmate'
        aff['stage'] = 'soulmate'
        aff['chapter_progress'] = 59
        aff['chapter'] = 3
        ups.save_user_profile(profile)

        ret = ups.apply_affinity_delta(
            user_id='534612161',
            delta=0,
            delta_trust=0,
            confidence=0.95,
            reason_tag='trust_build',
            reason='QQMA 只输出第三章解锁字段',
            group_id='',
            message_id='m-pinned-chapter-unlock',
            event_type='relationship_positive',
            chapter_unlock={
                'requested': True,
                'target_chapter': 4,
                'field': 'chapter_3_to_4_unlock',
                'event_id': 'chapter_3_trust_bridge',
                'interaction_type': 'key_dialogue',
                'evidence': '用户完成一次可靠倾听的门槛互动，Alyx 确认信任羁绊',
                'image_prompt': 'Alyx 放下戒备并看见用户头像',
                'confidence': 0.9,
            },
        )

        assert ret['updated'] is True
        assert ret['chapter_unlocked'] is True
        assert ret['new_score'] == 101
        assert ret['new_trust'] == 75
        assert ret['chapter'] == 4
        assert ret['chapter_progress'] == 60
        notice = ups.get_chapter_unlock_notice_text('534612161', ret)
        assert '【章节解锁】第 4 章《偏心与依赖》已开启。' in notice
        assert '下一章目标' in notice
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_chapter_unlock_field_alone_advances_from_current_chapter_caps():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        profile = ups.load_user_profile('10005-field-only')
        aff = ups._ensure_affinity(profile)
        aff['score'] = 59
        aff['affinity_score'] = 59
        aff['trust_score'] = 54
        aff['chapter_progress'] = 19
        aff['chapter'] = 1
        ups.save_user_profile(profile)

        ret = ups.apply_affinity_delta(
            user_id='10005-field-only',
            delta=0,
            delta_trust=0,
            confidence=0.95,
            reason_tag='trust_build',
            reason='QQMA 只输出章节解锁字段',
            group_id='g1',
            message_id='m-lock-field-only',
            event_type='relationship_positive',
            chapter_unlock={
                'requested': True,
                'target_chapter': 2,
                'field': 'chapter_1_to_2_unlock',
                'event_id': 'chapter_1_first_observe',
                'interaction_type': 'key_dialogue',
                'evidence': '用户完成一次稳定友好的关键对话，Alyx 第一次真正记住用户',
                'image_prompt': 'Alyx 和用户头像一起完成第一章印象画',
                'confidence': 0.9,
            },
        )

        assert ret['updated'] is True
        assert ret['chapter_unlocked'] is True
        assert ret['new_score'] == 60
        assert ret['new_trust'] == 55
        assert ret['chapter'] == 2
        assert ret['chapter_progress'] == 20
        assert ret['chapter_unlock_event']['field'] == 'chapter_1_to_2_unlock'
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_pinned_soulmate_chapter_unlock_is_not_swallowed_by_score_freeze():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        profile = ups.load_user_profile('534612161')
        aff = ups._ensure_affinity(profile)
        aff['score'] = 101
        aff['affinity_score'] = 101
        aff['trust_score'] = 74
        aff['level'] = 'soulmate'
        aff['stage'] = 'soulmate'
        aff['chapter_progress'] = 59
        aff['chapter'] = 3
        ups.save_user_profile(profile)

        ret = ups.apply_affinity_delta(
            user_id='534612161',
            delta=0,
            delta_trust=0,
            confidence=0.95,
            reason_tag='trust_build',
            reason='QQMA 只输出第三章解锁字段',
            group_id='',
            message_id='m-pinned-chapter-unlock',
            event_type='relationship_positive',
            chapter_unlock={
                'requested': True,
                'target_chapter': 4,
                'field': 'chapter_3_to_4_unlock',
                'event_id': 'chapter_3_trust_bridge',
                'interaction_type': 'key_dialogue',
                'evidence': '用户完成一次可靠倾听的门槛互动，Alyx 确认信任羁绊',
                'image_prompt': 'Alyx 放下戒备并看见用户头像',
                'confidence': 0.9,
            },
        )

        assert ret['updated'] is True
        assert ret['chapter_unlocked'] is True
        assert ret['new_score'] == 101
        assert ret['new_trust'] == 75
        assert ret['chapter'] == 4
        assert ret['chapter_progress'] == 60
        notice = ups.get_chapter_unlock_notice_text('534612161', ret)
        assert '【章节解锁】第 4 章《偏心与依赖》已开启。' in notice
        assert '下一章目标' in notice
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_key_memories_are_explicit_llm_written_not_fixed_event_labels():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        without_memory = ups.apply_affinity_delta(
            user_id='10020',
            delta=1,
            confidence=0.9,
            reason_tag='gift_feed',
            reason='用户投喂小鱼干',
            group_id='g1',
            message_id='m20a',
            event_type='relationship_positive',
        )
        assert without_memory['updated'] is True
        text = ups.get_affinity_status_text('10020')
        assert '【记忆】' not in text
        assert '记得第一次好感提升' not in text
        assert '记得被投喂过' not in text

        with_memory = ups.apply_affinity_delta(
            user_id='10020',
            delta=0,
            confidence=0.9,
            reason_tag='care_support',
            reason='用户认真安抚Alyx',
            group_id='g1',
            message_id='m20b',
            event_type='relationship_positive',
            key_memory='用户在一次关系波动后认真安抚Alyx，让Alyx重新安心',
        )
        assert with_memory['updated'] is True
        text = ups.get_affinity_status_text('10020')
        assert '【记忆】' not in text
        assert '用户在一次关系波动后认真安抚Alyx，让Alyx重新安心' not in text
        ctx = ups.get_affinity_context(ups.load_user_profile('10020'))
        assert ctx['key_memories'] == ['用户在一次关系波动后认真安抚Alyx，让Alyx重新安心']
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_key_memories_render_top_three_by_confidence():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        profile = ups.load_user_profile('10021')
        aff = ups._ensure_affinity(profile)
        aff['key_memories'] = [
            {'text': '低置信记忆不应显示', 'confidence': 0.2, 'created_at': '2026-06-01T00:00:00'},
            {'text': '第三高置信记忆', 'confidence': 0.8, 'created_at': '2026-06-02T00:00:00'},
            {'text': '最高置信记忆', 'confidence': 0.95, 'created_at': '2026-06-03T00:00:00'},
            {'text': '第二高置信记忆', 'confidence': 0.9, 'created_at': '2026-06-04T00:00:00'},
            {'text': '第四高置信记忆不应显示', 'confidence': 0.7, 'created_at': '2026-06-05T00:00:00'},
        ]
        ups.save_user_profile(profile)

        ctx = ups.get_affinity_context(ups.load_user_profile('10021'))
        assert ctx['key_memories'] == ['最高置信记忆', '第二高置信记忆', '第三高置信记忆']
        text = ups.get_affinity_status_text('10021')
        assert '【记忆】' not in text
        assert '最高置信记忆' not in text
        assert '低置信记忆不应显示' not in text
        assert '第四高置信记忆不应显示' not in text
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_cat_store_v3_event_updates_story_album():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        ret = ups.apply_affinity_delta(
            user_id='10004',
            delta=1,
            delta_trust=1,
            confidence=0.9,
            reason_tag='gift_feed',
            reason='猫猫士多店投喂小鱼干，Alyx 真心接受',
            group_id='g1',
            message_id='m-cat-feed-v3',
            event_type='relationship_positive',
            scene_id='',
            branch_flag='cat_feed_accepted',
            chapter_progress_delta=5,
            key_memory='用户通过猫猫士多店投喂小鱼干，Alyx真心接受了这次投喂',
        )
        assert ret['updated'] is True
        assert ret['delta'] == 1
        assert ret['trust_delta'] == 1
        assert ret['chapter_progress'] == 5
        profile = ups.load_user_profile('10004')
        aff = profile['affinity']
        assert aff['relationship_events']['accepted_feeding'] is True
        assert aff['branch_history'][-1]['scene_id'] == 'cat_feed_dried_fish'
        assert any(x.get('scene_id') == 'cat_feed_dried_fish' for x in aff['memory_album'])
        album_text = ups.get_memory_album_text('10004')
        assert '投喂小鱼干' in album_text
        assert 'cat feed dried fish' not in album_text
        assert '稀有' in album_text
        assert ups._display_scene_id('cat_feed_milk_tea_hk') == '投喂港式奶茶'
        assert 'cat feed milk tea hk' not in ups.get_memory_album_text('10004')
        ctx = ups.get_affinity_context(profile)
        assert isinstance(ctx['tags'], list)
        assert '用户通过猫猫士多店投喂小鱼干，Alyx真心接受了这次投喂' in ctx['key_memories']
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()



def test_memory_album_display_localizes_unknown_english_scene_ids():
    assert ups._display_scene_id('stand_with_master_joke') == '陪主人开玩笑'
    assert ups._display_scene_id('totally_unknown_scene') == '自定义回忆：totally unknown scene'


def test_affinity_context_injects_route_tags_events_and_boundaries():
    profile = ups._default_profile('20002')
    aff = ups._ensure_affinity(profile)
    aff['score'] = 91
    aff['affinity_score'] = 91
    aff['level'] = 'best_friend'
    aff['relationship_events'] = {'star_bell_seen': True, 'battle_bond': True, 'first_positive': True}
    aff['key_memories'] = [{'text': '用户送过星愿铃铛，Alyx记住了这次心意'}]
    aff['history'] = [{'delta': 1, 'reason_tag': 'star_bell_gift'}]
    aff['last_reason'] = '送过星愿铃铛'
    ctx = ups.get_affinity_context(profile)
    assert ctx['stage'] == '亲密'
    assert ctx['route'] == '亲密线'
    assert isinstance(ctx['tags'], list)
    assert '用户送过星愿铃铛，Alyx记住了这次心意' in ctx['key_memories']
    assert '普通聊天里主动展示' in ctx['summary']
    assert '所有需求' not in ctx['summary']
    assert ctx['status']['visible_status'].startswith('(好感度: 91 | 亲密)')
    assert ctx['status']['score'] == 91
    assert ctx['status']['key_memories'] == ctx['key_memories']


def test_storyline_catalog_exposes_chapter_animation_nodes():
    profile = ups._default_profile('20003')
    aff = ups._ensure_affinity(profile)
    aff['score'] = 82
    aff['affinity_score'] = 82
    aff['trust_score'] = 78
    aff['chapter_progress'] = 70
    aff['chapter'] = 4
    ctx = ups.get_affinity_context(profile)
    storyline = ctx['storyline']
    assert storyline['chapter'] == 4
    assert storyline['title'] == '偏心与依赖'
    assert storyline['animation_node'] == 'chapter_4_special_bias'
    assert storyline['animation_title'] == '只给你的反应'
    assert storyline['eligible'] is True
    assert any(node['scene_id'] == 'chapter_4_special_bias' for node in storyline['next_nodes'])
    assert all(int(node['progress']) > 70 for node in storyline['next_nodes'])
    assert '下一段可能和' in storyline['next_hint']
    assert '未解锁回忆线索' in storyline['memory_hint']
    assert storyline['weekly_goal']
    assert '不要每次回复都提示' in storyline['natural_hint']


def test_storyline_next_hint_stays_actionable_after_animation_unlock():
    profile = ups._default_profile('20004-actionable')
    aff = ups._ensure_affinity(profile)
    aff['score'] = 75
    aff['affinity_score'] = 75
    aff['trust_score'] = 70
    aff['chapter_progress'] = 37
    aff['chapter'] = 2
    aff['memory_album'] = [
        {'scene_id': 'familiar_scent_01', 'title': '熟悉的气味'},
        {'scene_id': 'chapter_2_familiar_presence', 'title': '习惯你的存在'},
    ]
    storyline = ups.get_affinity_context(profile)['storyline']
    assert storyline['animation_unlocked'] is False
    assert '可以继续推进下一段更深的关系节点' not in storyline['next_hint']
    assert '本章动画已解锁' not in storyline['next_hint']
    assert '候选推进方向' in storyline['next_hint']
    assert '自主评估' not in storyline['next_hint']
    assert '自主评估' in storyline['internal_next_hint']
    assert any(node['scene_id'] == 'trust_bridge_01' for node in storyline['next_nodes'])
    assert all(int(node['progress']) > 37 for node in storyline['next_nodes'])
    assert any(token in storyline['next_hint'] for token in ('安慰', '陪伴', '信任', '可靠'))


def test_all_chapters_have_smooth_lightweight_nodes():
    for chapter in ups.CHAPTER_STORYLINE:
        nodes = sorted(list(chapter.get('nodes') or []), key=lambda n: int(n.get('progress', 0) or 0))
        assert len(nodes) >= 2
        assert str(nodes[-1].get('scene_id') or '') == str(chapter.get('animation_node') or '')
        previous = int(chapter.get('progress_range', (0, 100))[0] or 0)
        for node in nodes:
            current = int(node.get('progress', 0) or 0)
            assert current >= previous
            assert current - previous <= 8
            previous = current


def test_chapter_one_has_smooth_intermediate_nodes_before_animation():
    chapter = next(ch for ch in ups.CHAPTER_STORYLINE if int(ch.get('chapter', 0) or 0) == 1)
    nodes = list(chapter.get('nodes') or [])
    by_id = {str(n.get('scene_id') or ''): int(n.get('progress', 0) or 0) for n in nodes}
    assert by_id['cat_feed_dried_fish'] == 5
    assert by_id['first_familiar_scent'] == 8
    assert by_id['first_willing_closer'] == 12
    assert by_id['first_remembered_habit'] == 15
    assert by_id['chapter_1_first_observe'] == 18

    profile = ups._default_profile('20004-ch1-smooth')
    aff = ups._ensure_affinity(profile)
    aff['score'] = 66
    aff['affinity_score'] = 66
    aff['trust_score'] = 60
    aff['chapter_progress'] = 5
    aff['chapter'] = 1
    aff['relationship_events'] = {'accepted_feeding': True, 'tag:gift_feed': True}
    aff['memory_album'] = [{'scene_id': 'cat_feed_dried_fish', 'title': '投喂小鱼干'}]
    storyline = ups.get_affinity_context(profile)['storyline']
    assert [n['scene_id'] for n in storyline['next_nodes'][:3]] == ['first_familiar_scent', 'first_willing_closer', 'first_remembered_habit']
    assert all(5 < int(n['progress']) < 18 for n in storyline['next_nodes'][:3])


def test_storyline_hint_does_not_repeat_feeding_after_accepted_feed():
    profile = ups._default_profile('20004-fed')
    aff = ups._ensure_affinity(profile)
    aff['score'] = 66
    aff['affinity_score'] = 66
    aff['trust_score'] = 60
    aff['chapter_progress'] = 5
    aff['chapter'] = 1
    aff['relationship_events'] = {'accepted_feeding': True, 'tag:gift_feed': True}
    aff['memory_album'] = [{'scene_id': 'cat_feed_dried_fish', 'title': '投喂小鱼干'}]
    storyline = ups.get_affinity_context(profile)['storyline']
    assert '认真投喂' not in storyline['next_hint']
    assert any(token in storyline['next_hint'] for token in ('可靠', '真诚', '信任', '陪伴', '稳定', '熟悉'))


def test_storyline_skips_repair_node_after_conflict_already_repaired():
    profile = ups._default_profile('20004-repaired')
    aff = ups._ensure_affinity(profile)
    aff['score'] = 101
    aff['affinity_score'] = 101
    aff['trust_score'] = 100
    aff['chapter_progress'] = 40
    aff['chapter'] = 3
    aff['relationship_events'] = {'first_hurt': True, 'repaired_after_conflict': True}
    aff['memory_album'] = [{'scene_id': 'trust_bridge_01', 'title': '信任之桥'}]
    storyline = ups.get_affinity_context(profile)['storyline']
    assert all(node['scene_id'] != 'conflict_repair_01' for node in storyline['next_nodes'])
    assert [node['scene_id'] for node in storyline['next_nodes'][:3]] == ['quiet_accompany_01', 'serious_listening_01', 'guard_lowering_01']
    assert '关系修复' not in storyline['next_hint']
    assert '安静陪伴' in storyline['next_hint']


def test_chapter3_animation_title_does_not_duplicate_unlocked_memory_node():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        profile = ups._default_profile('20004-ch3-title')
        aff = ups._ensure_affinity(profile)
        aff['score'] = 101
        aff['affinity_score'] = 101
        aff['trust_score'] = 100
        aff['chapter_progress'] = 40
        aff['chapter'] = 3
        aff['memory_album'] = [{'scene_id': 'trust_bridge_01', 'title': '信任之桥', 'chapter': 3}]
        ups.save_user_profile(profile)

        storyline = ups.get_affinity_context(profile)['storyline']
        assert storyline['animation_node'] == 'chapter_3_trust_bridge'
        assert storyline['animation_title'] == '建立羁绊'
        assert storyline['animation_unlocked'] is False

        status = ups.get_affinity_status_text('20004-ch3-title')
        album = ups.get_memory_album_text('20004-ch3-title')
        assert '【专属章节动画】建立羁绊（未解锁）' in status
        assert '【动画】' not in status
        assert '【可推进方向】本阶段可考虑购买：投喂：三文鱼小方/奶油布丁/深海拼盘。互动程度：需要更真诚的陪伴、安慰和认真回应，重点是建立信任，不是刷数量。' in status
        assert '逗猫棒' not in status
        assert '信任之桥' in album
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_stage_item_status_uses_v3_item_chapter_mapping_only():
    for chapter in range(1, 9):
        status = ups._stage_advance_hint_for_status(chapter)
        for product in cat_feeding.CAT_FEEDING_PRODUCTS:
            name = str(product.get('name') or '')
            if not name or name not in status:
                continue
            event = cat_feeding.v3_affinity_event(product)
            assert int(event.get('chapter') or 0) == chapter, f'{name} leaked into chapter {chapter} status'


def test_chapter3_stage_items_match_inventory_v3_injection():
    mapped = {
        str(product.get('name') or ''): cat_feeding.v3_affinity_event(product)
        for product in cat_feeding.CAT_FEEDING_PRODUCTS
    }
    assert mapped['三文鱼小方']['chapter'] == 3
    assert mapped['奶油布丁']['chapter'] == 3
    assert mapped['深海拼盘']['chapter'] == 3
    assert mapped['铃铛小鼠']['chapter'] == 4
    assert mapped['羽毛铃铛']['chapter'] == 4
    assert mapped['铃铛小鼠']['scene_id'] == 'soft_preference_01'

    status = ups._stage_advance_hint_for_status(3)
    assert '三文鱼小方/奶油布丁/深海拼盘' in status
    assert '铃铛小鼠/羽毛铃铛' not in status
    assert '无匹配剧情道具' not in status


def test_boundary_status_uses_next_reachable_story_item_chapter():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        profile = ups._default_profile('20004-ch3-boundary')
        aff = ups._ensure_affinity(profile)
        aff['score'] = 101
        aff['affinity_score'] = 101
        aff['trust_score'] = 100
        aff['chapter_progress'] = 59
        aff['chapter'] = 3
        aff['memory_album'] = [{'scene_id': 'chapter_3_trust_bridge', 'title': '建立羁绊', 'chapter': 3}]
        ups.save_user_profile(profile)

        status = ups.get_affinity_status_text('20004-ch3-boundary')
        assert '【剧情】第 3 章《信任建立》｜进度 59%' in status
        assert '玩具：铃铛小鼠/羽毛铃铛/纸箱城堡' in status
        assert '三文鱼小方/奶油布丁/深海拼盘' not in status
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_chapter_progress_delta_crosses_storyline_boundary():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        profile = ups._default_profile('20004-ch3-cross')
        aff = ups._ensure_affinity(profile)
        aff['score'] = 101
        aff['affinity_score'] = 101
        aff['trust_score'] = 100
        aff['chapter_progress'] = 59
        aff['chapter'] = 3
        ups.save_user_profile(profile)

        ret = ups.apply_affinity_delta(
            '20004-ch3-cross',
            delta=0,
            delta_affinity=1,
            delta_trust=1,
            event_type='relationship_positive',
            scene_id='',
            branch_flag='cat_toy_accepted',
            chapter_progress_delta=2,
            confidence=0.8,
            reason_tag='quality_companionship',
            reason='boundary crossing regression',
            item_changes=[{'action': 'consume', 'item': '铃铛小鼠', 'quantity': 1}],
            chapter_unlock={
                'requested': True,
                'target_chapter': 4,
                'field': 'chapter_3_to_4_unlock',
                'event_id': 'chapter_3_trust_bridge',
                'interaction_type': 'shared_activity',
                'evidence': '共同完成一次可靠陪伴，满足信任建立门槛',
                'image_prompt': 'Alyx 放下戒备并看见用户头像',
                'confidence': 0.9,
            },
        )
        assert ret['chapter_progress'] == 61
        assert ret['chapter_progress_delta'] == 2
        assert ret['chapter'] == 4
        assert ret['chapter_unlocked'] is True
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_item_story_progress_decision_uses_target_progress_window():
    reachable = cat_feeding.item_story_progress_decision(
        [{'action': 'consume', 'item': '铃铛小鼠', 'quantity': 1}],
        current_progress=59,
    )
    assert reachable['allowed'] is True
    assert reachable['reachable'][0]['scene_id'] == 'soft_preference_01'

    expired = cat_feeding.item_story_progress_decision(
        [{'action': 'consume', 'item': '深海拼盘', 'quantity': 1}],
        current_progress=59,
    )
    assert expired['allowed'] is False
    assert expired['reason'] == 'item_story_target_expired'


def test_manual_affinity_set_updates_canonical_score_fields():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        ret = ups.set_affinity_score('20006-manual-set', 100, 'manual regression')
        assert ret['updated'] is True
        assert ret['new_score'] == 100

        profile = ups.load_user_profile('20006-manual-set')
        aff = ups._ensure_affinity(profile)
        assert aff['score'] == 100
        assert aff['affinity_score'] == 100
        assert ups.get_affinity_context(profile)['score'] == 100
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_chapter_progress_waits_for_next_chapter_requirements():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        profile = ups._default_profile('20007-gated-chapter')
        aff = ups._ensure_affinity(profile)
        aff['score'] = 55
        aff['affinity_score'] = 55
        aff['trust_score'] = 54
        aff['chapter_progress'] = 19
        aff['chapter'] = 1
        ups.save_user_profile(profile)

        ret = ups.apply_affinity_delta(
            '20007-gated-chapter',
            delta=0,
            delta_trust=0,
            event_type='relationship_positive',
            scene_id='',
            chapter_progress_delta=10,
            confidence=0.9,
            reason_tag='trust_build',
            reason='next chapter must wait for requirements',
        )
        assert ret['updated'] is False
        assert ret['reason'] == 'chapter_locked_requires_unlock_interaction'
        profile_after = ups.load_user_profile('20007-gated-chapter')
        aff_after = profile_after['affinity']
        assert aff_after['chapter_progress'] == 19
        assert aff_after['chapter'] == 1
        assert ret['chapter_progress'] == 19
        assert ret['chapter_progress_delta'] == 0
        assert ret['scene_id'] == ''
        assert ups.get_affinity_context(profile_after)['storyline']['target_chapter'] == 2
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_chapter_delta_unlocks_only_nodes_crossed_within_single_turn_cap():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        ret = ups.apply_affinity_delta(
            user_id='20008-crossed-nodes',
            delta=0,
            delta_trust=0,
            confidence=0.95,
            reason_tag='trust_build',
            reason='large progress delta should preserve crossed memories',
            event_type='relationship_positive',
            chapter_progress_delta=10,
        )
        assert ret['chapter_progress'] == 5
        assert ret['scene_id'] == 'cat_feed_dried_fish'
        profile = ups.load_user_profile('20008-crossed-nodes')
        album_ids = [x.get('scene_id') for x in ups._ensure_affinity(profile).get('memory_album', [])]
        assert 'first_normal_interaction' in album_ids
        assert 'cat_feed_dried_fish' in album_ids
        assert 'first_familiar_scent' not in album_ids
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()



def test_storyline_node_hints_are_stage_specific_for_same_trigger_tag():
    chapter1 = next(ch for ch in ups.CHAPTER_STORYLINE if int(ch.get('chapter', 0) or 0) == 1)
    chapter3 = next(ch for ch in ups.CHAPTER_STORYLINE if int(ch.get('chapter', 0) or 0) == 3)
    first = next(n for n in chapter1['nodes'] if n['scene_id'] == 'first_normal_interaction')
    guard = next(n for n in chapter3['nodes'] if n['scene_id'] == 'guard_lowering_01')

    first_hint = ups._node_hint(first, chapter1, {})
    guard_hint = ups._node_hint(guard, chapter3, {})

    assert first_hint != guard_hint
    assert '先确认你是稳定友好的存在' in first_hint
    assert '愿意稍微放下戒备' in guard_hint


def test_all_story_nodes_with_shared_tags_have_distinct_public_hints():
    seen = {}
    duplicates = []
    for chapter in ups.CHAPTER_STORYLINE:
        for node in chapter.get('nodes') or []:
            hint = ups._node_hint(node, chapter, {})
            previous = seen.setdefault(hint, str(node.get('scene_id') or ''))
            if previous != str(node.get('scene_id') or ''):
                duplicates.append((previous, str(node.get('scene_id') or ''), hint))
    assert not duplicates

def test_storyline_keeps_repair_node_when_conflict_is_unrepaired():
    profile = ups._default_profile('20004-unrepaired')
    aff = ups._ensure_affinity(profile)
    aff['score'] = 75
    aff['affinity_score'] = 75
    aff['trust_score'] = 70
    aff['chapter_progress'] = 40
    aff['chapter'] = 3
    aff['relationship_events'] = {'first_hurt': True}
    aff['memory_album'] = [{'scene_id': 'trust_bridge_01', 'title': '信任之桥'}]
    storyline = ups.get_affinity_context(profile)['storyline']
    assert any(node['scene_id'] == 'conflict_repair_01' for node in storyline['next_nodes'])


def test_storyline_memory_hint_skips_unlocked_node():
    profile = ups._default_profile('20004')
    aff = ups._ensure_affinity(profile)
    aff['score'] = 52
    aff['affinity_score'] = 52
    aff['trust_score'] = 51
    aff['chapter_progress'] = 5
    aff['chapter'] = 1
    aff['memory_album'] = [{'scene_id': 'cat_feed_dried_fish', 'title': '投喂小鱼干'}]
    ctx = ups.get_affinity_context(profile)
    storyline = ctx['storyline']
    assert '投喂小鱼干' not in storyline['memory_hint']


def test_boundary_lock_prompt_prioritizes_next_chapter_item_unlock():
    profile = ups._default_profile('20004-chapter-lock-prompt')
    aff = ups._ensure_affinity(profile)
    aff['score'] = 59
    aff['affinity_score'] = 59
    aff['trust_score'] = 52
    aff['chapter_progress'] = 19
    aff['chapter'] = 1

    storyline = ups.get_affinity_context(profile)['storyline']
    assert storyline['chapter'] == 1
    assert storyline['target_chapter'] == 2
    assert storyline['chapter_lock_active'] is True
    assert storyline['next_nodes'] == []
    assert '章节硬锁' in storyline['next_hint']
    assert '第 2 章' in storyline['next_hint']
    assert 'chapter_1_to_2_unlock' in storyline['next_hint']
    assert '第一次被 Alyx 记住' in storyline['next_hint']
    assert '小鱼干' not in storyline['next_hint']
    assert '注意到你的出现' not in storyline['next_hint']
    assert '熟悉的气味' not in storyline['next_hint']
    assert '特定道具、关键对话、承诺或共同活动' in storyline['natural_hint']
    assert '固定道具才能解锁' in storyline['natural_hint']


def test_chapter_delta_uses_profile_chapter_at_boundary_gap():
    with TemporaryDirectory() as td:
        old_root = ups.PROFILE_ROOT
        old_log = ups.LOG_PATH
        ups.PROFILE_ROOT = Path(td)
        ups.LOG_PATH = Path(td) / 'profile.log'
        try:
            uid = '20003-delta-c2-boundary'
            profile = ups._default_profile(uid)
            aff = ups._ensure_affinity(profile)
            aff['score'] = 72
            aff['affinity_score'] = 72
            aff['trust_score'] = 70
            aff['chapter_progress'] = 18
            aff['chapter'] = 2
            aff['memory_album'] = [{'scene_id': 'chapter_1_first_observe'}]
            ups.save_user_profile(profile)
            ret = ups.apply_affinity_delta(
                uid,
                0,
                0.9,
                'trust_build',
                '进入第二章',
                event_type='relationship_positive',
                chapter_progress_delta=4,
                item_changes=[{'action': 'consume', 'item': '逗猫棒', 'quantity': 1}],
                chapter_unlock={
                    'requested': True,
                    'target_chapter': 2,
                    'field': 'chapter_1_to_2_unlock',
                    'event_id': 'chapter_1_first_observe',
                    'interaction_type': 'specific_item',
                    'evidence': '真实消耗逗猫棒完成稳定友好的门槛互动',
                    'image_prompt': 'Alyx 和用户头像一起完成第一章印象画',
                    'confidence': 0.9,
                },
            )
            assert ret['chapter'] == 2
            assert ret['chapter_progress'] == 22
            assert ret['scene_id'] == 'noticed_regular_presence'
        finally:
            ups.PROFILE_ROOT = old_root
            ups.LOG_PATH = old_log


def test_chapter_delta_accumulates_inside_current_chapter_and_matches_nodes():
    with TemporaryDirectory() as td:
        old_root = ups.PROFILE_ROOT
        old_log = ups.LOG_PATH
        ups.PROFILE_ROOT = Path(td)
        ups.LOG_PATH = Path(td) / 'profile.log'
        try:
            uid = '20004-delta-ch3'
            profile = ups._default_profile(uid)
            aff = ups._ensure_affinity(profile)
            aff['score'] = 80
            aff['affinity_score'] = 80
            aff['trust_score'] = 80
            aff['chapter_progress'] = 40
            aff['chapter'] = 3
            aff['memory_album'] = [{'scene_id': 'trust_bridge_01'}]
            ups.save_user_profile(profile)
            first = ups.apply_affinity_delta(uid, 0, 0.9, 'care_support', '陪伴', event_type='relationship_positive', chapter_progress_delta=4)
            assert first['chapter_progress'] == 44
            assert first['chapter_progress_delta'] == 4
            assert first['scene_id'] == 'quiet_accompany_01'
            second = ups.apply_affinity_delta(uid, 0, 0.9, 'care_support', '继续陪伴', event_type='relationship_positive', chapter_progress_delta=3)
            assert second['chapter_progress'] == 47
            assert second['scene_id'] == ''
            third = ups.apply_affinity_delta(uid, 0, 0.9, 'care_support', '认真倾听', event_type='relationship_positive', chapter_progress_delta=5, scene_id='cat_feed_dried_fish')
            assert third['chapter_progress'] == 52
            assert third['scene_id'] == 'serious_listening_01'
            profile = ups.load_user_profile(uid)
            album_ids = [x.get('scene_id') for x in ups._ensure_affinity(profile).get('memory_album', [])]
            assert 'quiet_accompany_01' in album_ids
            assert 'serious_listening_01' in album_ids
            assert 'cat_feed_dried_fish' not in album_ids
        finally:
            ups.PROFILE_ROOT = old_root
            ups.LOG_PATH = old_log


def test_chapter_progress_never_regresses_on_later_low_hint_event():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        first = ups.apply_affinity_delta(
            user_id='20005',
            delta=1,
            confidence=0.9,
            reason_tag='quality_companionship',
            reason='先推进到更后节点',
            group_id='g1',
            message_id='m-progress-high',
            event_type='relationship_positive',
            scene_id='',
            branch_flag='cat_feed_accepted',
            chapter_progress_delta=12,
        )
        assert first['updated'] is True
        profile = ups.load_user_profile('20005')
        assert int(profile['affinity']['chapter_progress']) == 5

        second = ups.apply_affinity_delta(
            user_id='20005',
            delta=1,
            confidence=0.88,
            reason_tag='gift_feed',
            reason='后续再次小鱼干事件给出较低hint',
            group_id='g1',
            message_id='m-progress-low',
            event_type='relationship_positive',
            scene_id='',
            branch_flag='cat_feed_accepted',
            chapter_progress_delta=5,
        )
        assert second['updated'] is True
        profile = ups.load_user_profile('20005')
        assert int(profile['affinity']['chapter_progress']) == 10
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_all_chapter_boundaries_reject_invalid_unlock_without_writes_and_accept_expected_event():
    tmp, old_root, old_log = _with_temp_profiles()
    try:
        for current, target in zip(ups.CHAPTER_STORYLINE, ups.CHAPTER_STORYLINE[1:]):
            current_no = int(current['chapter'])
            target_no = int(target['chapter'])
            boundary = int(current['progress_range'][1])
            target_low = int(target['progress_range'][0])
            score_cap = int(target['required_affinity']) - 1
            trust_cap = int(target['required_trust']) - 1
            expected = ups._chapter_unlock_interaction(current, target)
            uid = f'chapter-boundary-{current_no}'

            profile = ups.load_user_profile(uid)
            aff = ups._ensure_affinity(profile)
            aff['score'] = score_cap
            aff['affinity_score'] = score_cap
            aff['trust_score'] = trust_cap
            aff['chapter_progress'] = boundary
            aff['chapter'] = current_no
            aff['recent_message_ids'] = []
            ups.save_user_profile(profile)
            before = copy.deepcopy(ups.load_user_profile(uid)['affinity'])

            invalid = ups.apply_affinity_delta(
                uid,
                0,
                0.99,
                'trust_build',
                '错误目标章节事件',
                group_id='replay',
                message_id=f'invalid-{current_no}',
                event_type='relationship_positive',
                delta_trust=0,
                chapter_unlock={
                    'requested': True,
                    'target_chapter': current_no,
                    'field': expected['field'],
                    'event_id': expected['event_id'],
                    'interaction_type': expected['types'][0],
                    'evidence': '故意构造的错误目标章节',
                    'image_prompt': 'test only',
                    'confidence': 0.99,
                },
            )

            assert invalid['updated'] is False
            assert invalid['reason'] == 'chapter_unlock_target_mismatch'
            assert invalid['chapter_unlock_requested'] is True
            assert invalid['chapter_unlocked'] is False
            assert ups.load_user_profile(uid)['affinity'] == before

            unlocked = ups.apply_affinity_delta(
                uid,
                0,
                0.99,
                'trust_build',
                '合法门槛事件回放',
                group_id='replay',
                message_id=f'unlock-{current_no}',
                event_type='relationship_positive',
                delta_trust=0,
                chapter_unlock={
                    'requested': True,
                    'target_chapter': target_no,
                    'field': expected['field'],
                    'event_id': expected['event_id'],
                    'interaction_type': expected['types'][0],
                    'evidence': f'第 {current_no} 章门槛互动已真实完成',
                    'image_prompt': f'chapter {current_no} to {target_no}',
                    'confidence': 0.99,
                },
            )

            assert unlocked['updated'] is True
            assert unlocked['chapter_unlocked'] is True
            assert int(unlocked['chapter']) == target_no
            assert int(unlocked['chapter_progress']) == target_low
            assert int(unlocked['new_score']) == int(target['required_affinity'])
            assert int(unlocked['new_trust']) == int(target['required_trust'])
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


if __name__ == '__main__':
    test_affinity_status_hides_score_but_shows_galgame_state()
    test_affinity_trusts_qqma_delta_without_reason_tag_whitelist()
    test_key_memories_are_explicit_llm_written_not_fixed_event_labels()
    test_key_memories_render_top_three_by_confidence()
    test_zero_delta_story_node_and_relationship_trust_are_persisted()
    test_chapter_threshold_lock_blocks_positive_delta_without_unlock_field()
    test_chapter_threshold_lock_caps_scores_before_next_threshold_without_unlock_field()
    test_chapter_threshold_lock_unlocks_with_chapter_unlock_field()
    test_chapter_threshold_lock_unlocks_from_capped_edge_with_unlock_field()
    test_chapter_unlock_field_alone_advances_from_current_chapter_caps()
    test_chapter_unlock_with_explicit_zero_progress_advances_once_and_moves_prompt_forward()
    test_cat_store_v3_event_updates_story_album()
    test_affinity_context_injects_route_tags_events_and_boundaries()
    test_storyline_catalog_exposes_chapter_animation_nodes()
    test_all_chapters_have_smooth_lightweight_nodes()
    test_storyline_memory_hint_skips_unlocked_node()
    test_boundary_lock_prompt_prioritizes_next_chapter_item_unlock()
    test_chapter_one_has_smooth_intermediate_nodes_before_animation()
    test_storyline_hint_does_not_repeat_feeding_after_accepted_feed()
    test_storyline_skips_repair_node_after_conflict_already_repaired()
    test_chapter3_animation_title_does_not_duplicate_unlocked_memory_node()
    test_stage_item_status_uses_v3_item_chapter_mapping_only()
    test_chapter3_stage_items_match_inventory_v3_injection()
    test_boundary_status_uses_next_reachable_story_item_chapter()
    test_chapter_progress_delta_crosses_storyline_boundary()
    test_item_story_progress_decision_uses_target_progress_window()
    test_manual_affinity_set_updates_canonical_score_fields()
    test_chapter_progress_waits_for_next_chapter_requirements()
    test_chapter_delta_unlocks_only_nodes_crossed_within_single_turn_cap()
    test_storyline_node_hints_are_stage_specific_for_same_trigger_tag()
    test_all_story_nodes_with_shared_tags_have_distinct_public_hints()
    test_storyline_keeps_repair_node_when_conflict_is_unrepaired()
    test_storyline_next_hint_stays_actionable_after_animation_unlock()
    test_chapter_delta_uses_profile_chapter_at_boundary_gap()
    test_chapter_delta_accumulates_inside_current_chapter_and_matches_nodes()
    test_chapter_progress_never_regresses_on_later_low_hint_event()
    test_all_chapter_boundaries_reject_invalid_unlock_without_writes_and_accept_expected_event()
    print('OK: affinity galgame relationship status verified')
