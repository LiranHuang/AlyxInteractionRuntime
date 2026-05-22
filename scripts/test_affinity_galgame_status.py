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
            reason_tag='cat_feeding',
            reason='用户投喂小鱼干，Alyx 接受了投喂',
            group_id='g1',
            message_id='m1',
        )
        assert ret['updated'] is True
        text = ups.get_affinity_status_text('10001')
        assert 'Alyx 对你的印象：' in text
        assert '关系标签：投喂常客' in text
        assert '关键记忆：记得第一次好感提升、记得被投喂过' in text
        assert '52 / 100' not in text
        admin_text = ups.get_affinity_status_text('10001', include_score=True)
        assert '内部隐藏值：52 / 100' in admin_text
    finally:
        ups.PROFILE_ROOT = old_root
        ups.LOG_PATH = old_log
        tmp.cleanup()


def test_affinity_context_injects_route_tags_events_and_boundaries():
    profile = ups._default_profile('20002')
    aff = ups._ensure_affinity(profile)
    aff['score'] = 91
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
    assert '不要主动展示具体数字' in ctx['summary']
    assert '所有要求' not in ctx['summary']


if __name__ == '__main__':
    test_affinity_status_hides_score_but_shows_galgame_state()
    test_affinity_context_injects_route_tags_events_and_boundaries()
    print('OK: affinity galgame relationship status verified')
