#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.app import group_level_quota


class Patch:
    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)

    def __exit__(self, *_):
        setattr(self.obj, self.name, self.old)


def _snapshot_for(role: str, used: int = 0, group_id: str = 'g1'):
    def fake_user_role(user_id):
        return role

    def fake_member_info(group_id, user_id, refresh=False):
        return {'ok': True, 'data': {'group_id': str(group_id), 'user_id': str(user_id), 'role': 'member', 'level': 20}, 'source': 'test'}

    usage_key = f'group:{group_id}:user:{role}'
    usage = {'2026-05-18': {usage_key: {'used': used, 'quota': 0, 'role': 'member'}}} if used else {}
    with Patch(group_level_quota, 'user_role', fake_user_role), Patch(group_level_quota, 'get_member_level_info', fake_member_info), Patch(group_level_quota, 'current_quota_day', lambda: '2026-05-18'), Patch(group_level_quota, '_load_json', lambda path, default: usage):
        return group_level_quota.get_member_quota_snapshot(group_id, role)


def test_master_unlimited_quota():
    snap = _snapshot_for('system_master')
    assert snap['quota'] == -1
    assert snap['remaining'] == -1
    assert snap['acl_role'] == 'system_master'


def test_leader_has_zero_free_quota_and_paid_gate():
    snap = _snapshot_for('leader')
    assert snap['quota'] == 0
    assert snap['used'] == 0
    assert snap['remaining'] == 0
    assert snap['acl_role'] == 'leader'
    with Patch(group_level_quota, 'get_member_quota_snapshot', lambda *a, **k: snap), Patch(group_level_quota, '_log', lambda *a, **k: None):
        checked = group_level_quota.check_group_level_quota('g1', 'leader')
    assert checked['allowed'] is False


def test_deputy_has_zero_free_quota_and_paid_gate():
    snap = _snapshot_for('deputy')
    assert snap['quota'] == 0
    assert snap['used'] == 0
    assert snap['remaining'] == 0
    assert snap['acl_role'] == 'deputy'
    with Patch(group_level_quota, 'get_member_quota_snapshot', lambda *a, **k: snap), Patch(group_level_quota, '_log', lambda *a, **k: None):
        checked = group_level_quota.check_group_level_quota('g1', 'deputy')
    assert checked['allowed'] is False


def test_normal_member_has_zero_free_quota_and_paid_gate():
    snap = _snapshot_for('normal_member')
    assert snap['quota'] == 0
    assert snap['used'] == 0
    assert snap['remaining'] == 0
    assert snap['acl_role'] == 'normal_member'
    with Patch(group_level_quota, 'get_member_quota_snapshot', lambda *a, **k: snap), Patch(group_level_quota, '_log', lambda *a, **k: None):
        checked = group_level_quota.check_group_level_quota('g1', 'normal_member')
    assert checked['allowed'] is False


def test_special_group_normal_member_has_five_daily_free_quota():
    snap = _snapshot_for('normal_member', used=4, group_id='1051881741')
    assert snap['quota'] == 5
    assert snap['used'] == 4
    assert snap['remaining'] == 1
    assert snap['acl_role'] == 'normal_member'
    with Patch(group_level_quota, 'get_member_quota_snapshot', lambda *a, **k: snap), Patch(group_level_quota, '_log', lambda *a, **k: None):
        checked = group_level_quota.check_group_level_quota('1051881741', 'normal_member')
    assert checked['allowed'] is True

    exhausted = _snapshot_for('normal_member', used=5, group_id='1051881741')
    assert exhausted['quota'] == 5
    assert exhausted['remaining'] == 0


def test_group_1138387946_is_unlimited():
    snap = _snapshot_for('normal_member', group_id='1138387946')
    assert snap['quota'] == -1
    assert snap['remaining'] == -1
    assert snap['acl_role'] == 'normal_member'
    with Patch(group_level_quota, 'get_member_quota_snapshot', lambda *a, **k: snap), Patch(group_level_quota, '_log', lambda *a, **k: None):
        checked = group_level_quota.check_group_level_quota('1138387946', 'normal_member')
    assert checked['allowed'] is True


def test_main_group_111840729_is_unlimited():
    snap = _snapshot_for('normal_member', group_id='111840729')
    assert snap['quota'] == -1
    assert snap['remaining'] == -1
    assert snap['acl_role'] == 'normal_member'
    with Patch(group_level_quota, 'get_member_quota_snapshot', lambda *a, **k: snap), Patch(group_level_quota, '_log', lambda *a, **k: None):
        checked = group_level_quota.check_group_level_quota('111840729', 'normal_member')
    assert checked['allowed'] is True


def test_rules_text_matches_current_policy():
    text = group_level_quota.quota_rules_text()
    assert 'master：不限额度，不扣功勋' in text
    assert '团长/副团长：无免费额度' in text
    assert '团长：10 次/天免费额度' not in text
    assert '副团长：5 次/天免费额度' not in text
    assert '1051881741 群：每人 5 次/天免费额度' in text
    assert '111840729 群：不限额度，不扣功勋' in text
    assert '1138387946 群：不限额度，不扣功勋' in text
    assert '其他群友：当天第 1、6、11… 次 Alyx 对话各自动扣除 1 功勋' in text


if __name__ == '__main__':
    test_master_unlimited_quota()
    test_leader_has_zero_free_quota_and_paid_gate()
    test_deputy_has_zero_free_quota_and_paid_gate()
    test_normal_member_has_zero_free_quota_and_paid_gate()
    test_special_group_normal_member_has_five_daily_free_quota()
    test_group_1138387946_is_unlimited()
    test_main_group_111840729_is_unlimited()
    test_rules_text_matches_current_policy()
    print('OK: QQMA daily access role quotas verified')
