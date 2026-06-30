#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.skills import deer_checkin
from qq_agent_service.skills import niuniu_duel


def test_signin_alias_parses_as_self_sign():
    parsed = deer_checkin._parse('签到', {'message_segments': []})
    assert parsed == {'kind': 'sign', 'mentions': []}


def test_signin_alias_with_mention_parses_as_help_sign():
    parsed = deer_checkin._parse('签到 @Alice', {'message_segments': [{'type': 'at', 'data': {'qq': '10001', 'name': 'Alice'}}]})
    assert parsed == {'kind': 'help_sign', 'mentions': [{'user_id': '10001', 'name': 'Alice'}]}


def test_help_text_lists_signin_alias():
    text = deer_checkin._help_text()
    assert '签到 / 鹿 / 🦌 / 鹿管' in text
    assert '重复鹿触发牛牛锻炼' in text
    assert '鹿榜：查看总次数排行榜' in text
    assert '本月鹿榜：查看本月排行榜' in text
    assert '• 鹿榜：查看本月排行榜' not in text
    assert '发送“鹿榜”查看本月排行榜' not in text
    assert '同时触发牛牛锻炼/每日道具' not in text


def test_rank_aliases_split_all_time_and_month():
    assert deer_checkin._parse('鹿榜', {'message_segments': []}) == {'kind': 'rank', 'mentions': []}
    assert deer_checkin._parse('🦌榜', {'message_segments': []}) == {'kind': 'rank', 'mentions': []}
    assert deer_checkin._parse('本月鹿榜', {'message_segments': []}) == {'kind': 'month_rank', 'mentions': []}
    assert deer_checkin._parse('本月🦌榜', {'message_segments': []}) == {'kind': 'month_rank', 'mentions': []}


def test_rank_defaults_to_all_time_and_month_rank_stays_month(tmp_path):
    original_state_path = deer_checkin.STATE_PATH
    original_lock_path = deer_checkin.LOCK_PATH
    try:
        deer_checkin.STATE_PATH = tmp_path / 'deer_checkin.json'
        deer_checkin.LOCK_PATH = tmp_path / 'deer_checkin.lock'
        deer_checkin.STATE_PATH.write_text(
            '''{
  "version": 2,
  "users": {
    "u1": {
      "name": "Alice",
      "months": {
        "2026-05": {"days": {"1": {"count": 3}}, "total": 3},
        "2026-06": {"days": {"1": {"count": 1}}, "total": 1}
      },
      "total_all_time": 4
    },
    "u2": {
      "name": "Bob",
      "months": {
        "2026-06": {"days": {"1": {"count": 2}}, "total": 2}
      },
      "total_all_time": 2
    }
  }
}
''',
            encoding='utf-8',
        )
        total_rank = deer_checkin._rank('g1')
        month_rank = deer_checkin._rank('g1', scope='month')
    finally:
        deer_checkin.STATE_PATH = original_state_path
        deer_checkin.LOCK_PATH = original_lock_path
    assert total_rank.splitlines()[:3] == [
        '鹿管总排行榜',
        '🥇 Alice：4 次',
        '🥈 Bob：2 次',
    ]
    assert month_rank.splitlines()[:3] == [
        '鹿管本月排行榜 · 2026-06',
        '🥇 Bob：2 次',
        '🥈 Alice：1 次',
    ]


def test_seven_day_streak_bonus_is_seven_merit():
    amount, bonus = deer_checkin._merit_reward_for_streak(7)
    assert bonus == 7
    assert amount == 8


def test_calendar_renders_image(tmp_path):
    original_image_dir = deer_checkin.IMAGE_DIR
    try:
        deer_checkin.IMAGE_DIR = tmp_path
        user = {'name': 'Alice', 'months': {}, 'total_all_time': 0}
        path = deer_checkin._render_calendar('g1', 'u1', user)
    finally:
        deer_checkin.IMAGE_DIR = original_image_dir
    assert path.exists()
    assert path.stat().st_size > 0


def test_calendar_message_sends_makeup_hint_after_image():
    segments = deer_checkin._calendar_message_segments('10001', 'Alice', '/tmp/calendar.png')
    assert [seg['type'] for seg in segments] == ['at', 'text', 'image', 'text']
    assert segments[0]['data']['qq'] == '10001'
    assert 'Alice 的鹿管日历' in segments[1]['data']['text']
    assert segments[2]['data']['file'] == '/tmp/calendar.png'
    assert segments[3]['data']['text'] == '\n【补鹿】消耗5功勋补签，指令[补鹿 15]'


def test_calendar_send_failure_has_no_visible_fallback(tmp_path):
    original_state_path = deer_checkin.STATE_PATH
    original_lock_path = deer_checkin.LOCK_PATH
    original_render = deer_checkin._render_calendar
    original_send = deer_checkin.send_group_segments
    try:
        deer_checkin.STATE_PATH = tmp_path / 'deer_checkin.json'
        deer_checkin.LOCK_PATH = tmp_path / 'deer_checkin.lock'
        image_path = tmp_path / 'calendar.png'
        image_path.write_bytes(b'png')
        deer_checkin._render_calendar = lambda *_args, **_kwargs: image_path
        deer_checkin.send_group_segments = lambda *_args, **_kwargs: {'success': False, 'retcode': 1}
        ret = deer_checkin._calendar('g1', 'u1', 'Alice', dry_run=False)
    finally:
        deer_checkin.STATE_PATH = original_state_path
        deer_checkin.LOCK_PATH = original_lock_path
        deer_checkin._render_calendar = original_render
        deer_checkin.send_group_segments = original_send
    assert ret == {'handled': True, 'action': 'image_send_failed'}
    assert 'reply' not in ret


def test_calendar_unknown_delivery_counts_as_sent(tmp_path):
    original_state_path = deer_checkin.STATE_PATH
    original_lock_path = deer_checkin.LOCK_PATH
    original_render = deer_checkin._render_calendar
    original_send = deer_checkin.send_group_segments
    try:
        deer_checkin.STATE_PATH = tmp_path / 'deer_checkin.json'
        deer_checkin.LOCK_PATH = tmp_path / 'deer_checkin.lock'
        image_path = tmp_path / 'calendar.png'
        image_path.write_bytes(b'png')
        deer_checkin._render_calendar = lambda *_args, **_kwargs: image_path
        deer_checkin.send_group_segments = lambda *_args, **_kwargs: {
            'success': True,
            'delivery_status': 'unknown',
            'delivery_status_unknown': True,
        }
        ret = deer_checkin._calendar('g1', 'u1', 'Alice', dry_run=False)
    finally:
        deer_checkin.STATE_PATH = original_state_path
        deer_checkin.LOCK_PATH = original_lock_path
        deer_checkin._render_calendar = original_render
        deer_checkin.send_group_segments = original_send
    assert ret == {'handled': True, 'action': 'image_sent'}


def test_makeup_deducts_five_merit(tmp_path):
    original_state_path = deer_checkin.STATE_PATH
    original_lock_path = deer_checkin.LOCK_PATH
    original_receive = deer_checkin.fund_receive_user
    calls = []
    try:
        deer_checkin.STATE_PATH = tmp_path / 'deer_checkin.json'
        deer_checkin.LOCK_PATH = tmp_path / 'deer_checkin.lock'
        def fake_receive(user_id, amount, reason, operator_user_id, tx_type='fund_receive'):
            calls.append((user_id, amount, reason, operator_user_id, tx_type))
            return {'available': 95}, {'tx_id': 'tx1'}
        deer_checkin.fund_receive_user = fake_receive
        reply = deer_checkin._makeup('g1', 'u1', 'Alice', max(1, deer_checkin._now().day - 1))
    finally:
        deer_checkin.STATE_PATH = original_state_path
        deer_checkin.LOCK_PATH = original_lock_path
        deer_checkin.fund_receive_user = original_receive
    assert '消耗 5 功勋' in reply
    assert calls and calls[0][1] == deer_checkin.MAKEUP_MERIT_COST
    assert calls[0][4] == 'deer_makeup'


def test_cancel_then_resign_does_not_grant_merit_twice(tmp_path):
    original_state_path = deer_checkin.STATE_PATH
    original_lock_path = deer_checkin.LOCK_PATH
    original_grant = deer_checkin.fund_grant_user
    original_feature = deer_checkin.is_feature_enabled
    original_asset_check = deer_checkin._asset_has_deer_merit_grant
    calls = []
    try:
        deer_checkin.STATE_PATH = tmp_path / 'deer_checkin.json'
        deer_checkin.LOCK_PATH = tmp_path / 'deer_checkin.lock'
        deer_checkin.is_feature_enabled = lambda _group_id, _feature: False
        deer_checkin._asset_has_deer_merit_grant = lambda _uid, _date_key: False
        def fake_grant(user_id, amount, reason, operator_user_id, tx_type='checkin'):
            calls.append((user_id, amount, reason, operator_user_id, tx_type))
            return {'available': 100 + len(calls)}, {'tx_id': f'tx{len(calls)}'}
        deer_checkin.fund_grant_user = fake_grant
        first = deer_checkin._sign('g1', 'u1', 'Alice', 'u1', 'Alice', is_help=False)
        cancel = deer_checkin._cancel('g1', 'u1', 'Alice', deer_checkin._now().day)
        second = deer_checkin._sign('g1', 'u1', 'Alice', 'u1', 'Alice', is_help=False)
    finally:
        deer_checkin.STATE_PATH = original_state_path
        deer_checkin.LOCK_PATH = original_lock_path
        deer_checkin.fund_grant_user = original_grant
        deer_checkin.is_feature_enabled = original_feature
        deer_checkin._asset_has_deer_merit_grant = original_asset_check
    assert '功勋 +1' in first
    assert '发送[看鹿][鹿榜]查看签到日历和排行' in first
    assert '已戒掉' in cancel
    assert '今日鹿管功勋已发放过，本次不重复发放。' in second
    assert '发送[看鹿][鹿榜]查看签到日历和排行' in second
    assert len(calls) == 1


def test_sign_reply_shows_daily_checkin_order(tmp_path):
    original_state_path = deer_checkin.STATE_PATH
    original_lock_path = deer_checkin.LOCK_PATH
    original_grant = deer_checkin.fund_grant_user
    original_feature = deer_checkin.is_feature_enabled
    original_asset_check = deer_checkin._asset_has_deer_merit_grant
    try:
        deer_checkin.STATE_PATH = tmp_path / 'deer_checkin.json'
        deer_checkin.LOCK_PATH = tmp_path / 'deer_checkin.lock'
        deer_checkin.is_feature_enabled = lambda _group_id, _feature: False
        deer_checkin._asset_has_deer_merit_grant = lambda _uid, _date_key: False
        deer_checkin.fund_grant_user = lambda user_id, amount, reason, operator_user_id, tx_type='checkin': ({'available': 10 + int(user_id[-1])}, {'tx_id': user_id})
        first = deer_checkin._sign('g1', 'u1', 'Alice', 'u1', 'Alice', is_help=False)
        second = deer_checkin._sign('g1', 'u2', 'Bob', 'u2', 'Bob', is_help=False)
    finally:
        deer_checkin.STATE_PATH = original_state_path
        deer_checkin.LOCK_PATH = original_lock_path
        deer_checkin.fund_grant_user = original_grant
        deer_checkin.is_feature_enabled = original_feature
        deer_checkin._asset_has_deer_merit_grant = original_asset_check
    assert '今日第1个鹿管签到喵。连续 1 天，功勋 +1' in first
    assert '今日第2个鹿管签到喵。连续 1 天，功勋 +1' in second
    assert '今日鹿管签到成功喵' not in first + second


def test_first_sign_does_not_trigger_niuniu_duplicate_sign_does(tmp_path):
    original_state_path = deer_checkin.STATE_PATH
    original_lock_path = deer_checkin.LOCK_PATH
    original_grant = deer_checkin.fund_grant_user
    original_feature = deer_checkin.is_feature_enabled
    original_asset_check = deer_checkin._asset_has_deer_merit_grant
    original_niuniu_builder = niuniu_duel.build_deer_checkin_niuniu_text
    calls = []
    try:
        deer_checkin.STATE_PATH = tmp_path / 'deer_checkin.json'
        deer_checkin.LOCK_PATH = tmp_path / 'deer_checkin.lock'
        deer_checkin.is_feature_enabled = lambda _group_id, feature: feature == 'niuniu_duel'
        deer_checkin._asset_has_deer_merit_grant = lambda _uid, _date_key: False
        deer_checkin.fund_grant_user = lambda user_id, amount, reason, operator_user_id, tx_type='checkin': ({'available': 11}, {'tx_id': user_id})
        def fake_niuniu(group_id, target_id, name):
            calls.append((group_id, target_id, name))
            return '【牛牛锻炼】重复鹿才触发'
        niuniu_duel.build_deer_checkin_niuniu_text = fake_niuniu
        first = deer_checkin._sign('g1', 'u1', 'Alice', 'u1', 'Alice', is_help=False)
        second = deer_checkin._sign('g1', 'u1', 'Alice', 'u1', 'Alice', is_help=False)
    finally:
        deer_checkin.STATE_PATH = original_state_path
        deer_checkin.LOCK_PATH = original_lock_path
        deer_checkin.fund_grant_user = original_grant
        deer_checkin.is_feature_enabled = original_feature
        deer_checkin._asset_has_deer_merit_grant = original_asset_check
        niuniu_duel.build_deer_checkin_niuniu_text = original_niuniu_builder
    assert '今日第1个鹿管签到喵。连续 1 天，功勋 +1' in first
    assert '【牛牛锻炼】' not in first
    assert second == '【牛牛锻炼】重复鹿才触发'
    assert calls == [('g1', 'u1', 'Alice')]


if __name__ == '__main__':
    test_signin_alias_parses_as_self_sign()
    test_signin_alias_with_mention_parses_as_help_sign()
    test_help_text_lists_signin_alias()
    test_rank_aliases_split_all_time_and_month()
    test_seven_day_streak_bonus_is_seven_merit()
    test_calendar_message_sends_makeup_hint_after_image()
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        test_calendar_send_failure_has_no_visible_fallback(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_calendar_unknown_delivery_counts_as_sent(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_rank_defaults_to_all_time_and_month_rank_stays_month(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_calendar_renders_image(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_makeup_deducts_five_merit(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_cancel_then_resign_does_not_grant_merit_twice(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_sign_reply_shows_daily_checkin_order(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_first_sign_does_not_trigger_niuniu_duplicate_sign_does(Path(d))
    print('ok')
