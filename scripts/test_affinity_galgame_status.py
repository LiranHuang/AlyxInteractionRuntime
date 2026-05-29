from pathlib import Path
from tempfile import TemporaryDirectory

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
        )
        assert ret['updated'] is True
        text = ups.get_affinity_status_text('10001')
        assert text.startswith('【关系状态】(好感度: 52 | 普通)')
        assert '｜今日 +2' in text
        assert '【标签】投喂常客' in text
        assert '【记忆】记得第一次好感提升、记得被投喂过' in text
        admin_text = ups.get_affinity_status_text('10001', include_score=True)
        assert '管理查看：Affinity=52 / 100' in admin_text
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_positive_affinity_uses_lowered_confidence_and_allows_warm_everyday_tags():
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
            confidence=0.70,
            reason_tag='supportive_feedback',
            reason='带上下文的真诚安慰和支持',
            group_id='g1',
            message_id='m-supportive-feedback',
            event_type='relationship_positive',
        )
        assert supportive_positive['updated'] is True
        assert supportive_positive['new_score'] == 51

        warm_gesture_positive = ups.apply_affinity_delta(
            user_id='10002',
            delta=1,
            confidence=0.70,
            reason_tag='friendly_gesture',
            reason='自然友好的摸摸头互动',
            group_id='g1',
            message_id='m-friendly-gesture',
            event_type='relationship_positive',
        )
        assert warm_gesture_positive['updated'] is True
        assert warm_gesture_positive['new_score'] == 52

        image_only = ups.apply_affinity_delta(
            user_id='10002',
            delta=1,
            confidence=0.99,
            reason_tag='image_reply',
            reason='图片-only 反应不应刷好感',
            group_id='g1',
            message_id='m-image-only',
            event_type='relationship_positive',
        )
        assert image_only == {'updated': False, 'reason': 'ordinary_positive_tag'}

        negative = ups.apply_affinity_delta(
            user_id='10002',
            delta=-1,
            confidence=0.6,
            reason_tag='boundary_violation',
            reason='明确越界',
            group_id='g1',
            message_id='m-negative',
            event_type='relationship_negative',
        )
        assert negative['updated'] is True
        assert negative['new_score'] == 51
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()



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
            scene_id='trust_bridge_01',
            branch_flag='accepted_care',
            chapter_progress=40,
        )
        assert ret['updated'] is True
        assert ret['delta'] == 0
        assert ret['trust_delta'] == 1
        assert ret['chapter_progress'] == 40
        assert '信任之桥' in ups.get_memory_album_text('10003')
        assert '关系变化：好感 +0 / 信任 +1' in ups.get_weekly_settlement_text('10003')
        assert '关键节点：信任之桥' in ups.get_weekly_settlement_text('10003')
        profile = ups.load_user_profile('10003')
        aff = profile['affinity']
        assert aff['score'] == 50
        assert aff['trust_score'] == 51
        assert aff['chapter'] == 3
        assert aff['branch_history'][-1]['scene_id'] == 'trust_bridge_01'
        assert any(x.get('scene_id') == 'trust_bridge_01' for x in aff['memory_album'])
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
            scene_id='cat_feed_dried_fish',
            branch_flag='cat_feed_accepted',
            chapter_progress=5,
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
        assert ups._display_scene_id('cat_feed_milk_tea_hk') == '投喂港式奶茶'
        assert 'cat feed milk tea hk' not in ups.get_memory_album_text('10004')
        assert '稀有' in album_text
        ctx = ups.get_affinity_context(profile)
        assert '投喂常客' in ctx['tags']
        assert '记得被投喂过' in ctx['events']
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_memory_album_display_localizes_unknown_english_scene_ids():
    assert ups._display_scene_id('stand_with_master_joke') == '陪主人开玩笑'
    assert ups._display_scene_id('totally_unknown_scene') == '未命名回忆'


def test_affinity_context_injects_route_tags_events_and_boundaries():
    profile = ups._default_profile('20002')
    aff = ups._ensure_affinity(profile)
    aff['score'] = 91
    aff['affinity_score'] = 91
    aff['level'] = 'best_friend'
    aff['relationship_events'] = {'purple_mood_seen': True, 'battle_bond': True, 'first_positive': True}
    aff['history'] = [{'delta': 1, 'reason_tag': 'purple_gift'}]
    aff['last_reason'] = '送过紫色心情'
    ctx = ups.get_affinity_context(profile)
    assert ctx['stage'] == '亲密'
    assert ctx['route'] == '亲密线'
    assert '战友' in ctx['tags']
    assert '特别在意的人' in ctx['tags']
    assert '紫色心情已留下印象' in ctx['events']
    assert '普通聊天里主动展示' in ctx['summary']
    assert '所有需求' not in ctx['summary']
    assert ctx['status']['visible_status'].startswith('(好感度: 91 | 亲密)')
    assert ctx['status']['score'] == 91
    assert ctx['status']['events'] == ctx['events']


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
    assert any(node['scene_id'] == 'cat_toy_cardboard_castle' for node in storyline['next_nodes'])
    assert '下一段可能和' in storyline['next_hint']
    assert '未解锁回忆线索' in storyline['memory_hint']
    assert storyline['weekly_goal']
    assert '不要每次回复都提示' in storyline['natural_hint']


def test_storyline_next_hint_stays_actionable_after_animation_unlock():
    profile = ups._default_profile('20004-actionable')
    aff = ups._ensure_affinity(profile)
    aff['score'] = 65
    aff['affinity_score'] = 65
    aff['trust_score'] = 60
    aff['chapter_progress'] = 38
    aff['chapter'] = 2
    aff['memory_album'] = [
        {'scene_id': 'familiar_scent_01', 'title': '熟悉的气味'},
        {'scene_id': 'chapter_2_familiar_presence', 'title': '习惯你的存在'},
    ]
    storyline = ups.get_affinity_context(profile)['storyline']
    assert storyline['animation_unlocked'] is True
    assert '可以继续推进下一段更深的关系节点' not in storyline['next_hint']
    assert '下一步：' in storyline['next_hint']
    assert any(token in storyline['next_hint'] for token in ('投喂', '陪玩', '认真聊', '逗猫棒', '陪伴'))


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
            scene_id='cat_feed_cream_pudding',
            branch_flag='cat_feed_accepted',
            chapter_progress=12,
        )
        assert first['updated'] is True
        profile = ups.load_user_profile('20005')
        assert int(profile['affinity']['chapter_progress']) == 12

        second = ups.apply_affinity_delta(
            user_id='20005',
            delta=1,
            confidence=0.88,
            reason_tag='gift_feed',
            reason='后续再次小鱼干事件给出较低hint',
            group_id='g1',
            message_id='m-progress-low',
            event_type='relationship_positive',
            scene_id='cat_feed_dried_fish',
            branch_flag='cat_feed_accepted',
            chapter_progress=5,
        )
        assert second['updated'] is True
        profile = ups.load_user_profile('20005')
        assert int(profile['affinity']['chapter_progress']) == 12
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


if __name__ == '__main__':
    test_affinity_status_hides_score_but_shows_galgame_state()
    test_positive_affinity_uses_lowered_confidence_and_allows_warm_everyday_tags()
    test_zero_delta_story_node_and_relationship_trust_are_persisted()
    test_cat_store_v3_event_updates_story_album()
    test_affinity_context_injects_route_tags_events_and_boundaries()
    test_storyline_catalog_exposes_chapter_animation_nodes()
    test_storyline_memory_hint_skips_unlocked_node()
    test_chapter_progress_never_regresses_on_later_low_hint_event()
    print('OK: affinity galgame relationship status verified')
