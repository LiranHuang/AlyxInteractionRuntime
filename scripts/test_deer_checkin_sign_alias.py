#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.skills import deer_checkin


def test_signin_alias_parses_as_self_sign():
    parsed = deer_checkin._parse('签到', {'message_segments': []})
    assert parsed == {'kind': 'sign', 'mentions': []}


def test_signin_alias_with_mention_parses_as_help_sign():
    parsed = deer_checkin._parse('签到 @Alice', {'message_segments': [{'type': 'at', 'data': {'qq': '10001', 'name': 'Alice'}}]})
    assert parsed == {'kind': 'help_sign', 'mentions': [{'user_id': '10001', 'name': 'Alice'}]}


def test_help_text_lists_signin_alias():
    text = deer_checkin._help_text()
    assert '签到 / 鹿 / 🦌 / 鹿管' in text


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
    assert segments[3]['data']['text'].startswith('\n【补鹿】')
    assert '补鹿 15' in segments[3]['data']['text']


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
    assert '使用[看鹿]指令查看签到日历' in first
    assert '使用[鹿榜]指令查看签到排行' in first
    assert '已戒掉' in cancel
    assert '今日鹿管功勋已发放过，本次不重复发放。' in second
    assert '使用[看鹿]指令查看签到日历' in second
    assert '使用[鹿榜]指令查看签到排行' in second
    assert len(calls) == 1


if __name__ == '__main__':
    test_signin_alias_parses_as_self_sign()
    test_signin_alias_with_mention_parses_as_help_sign()
    test_help_text_lists_signin_alias()
    test_seven_day_streak_bonus_is_seven_merit()
    test_calendar_message_sends_makeup_hint_after_image()
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        test_calendar_renders_image(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_makeup_deducts_five_merit(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_cancel_then_resign_does_not_grant_merit_twice(Path(d))
    print('ok')
