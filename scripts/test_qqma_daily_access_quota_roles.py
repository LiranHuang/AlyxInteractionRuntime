#!/usr/bin/env python3
from __future__ import annotations

from types import SimpleNamespace

from plugins.economy import group_level_quota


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


def _snapshot_for(member_role: str, used: int = 0, *, is_master: bool = False):
    def fake_member_info(group_id, user_id, refresh=False):
        return {
            'ok': True,
            'data': {
                'group_id': str(group_id),
                'user_id': str(user_id),
                'role': member_role,
                'level': 20,
            },
            'source': 'test',
        }

    user_id = f'user-{member_role}'
    usage_key = f'group:g1:user:{user_id}'
    usage = {'2026-05-18': {usage_key: {'used': used, 'quota': 0, 'role': member_role}}} if used else {}
    policy = {
        'enabled': True,
        'default_daily_quota': 5,
        'vip_roles': {'leader': 30, 'deputy': 25},
        'level_rules': {'0-9': 5, '10-29': 10, '30-59': 15, '60-100': 20},
    }
    bridge = SimpleNamespace(
        audit=lambda *_args, **_kwargs: None,
        is_system_master=lambda _user_id: is_master,
        is_leader_or_above=lambda _user_id: False,
        group_member_info=lambda group_id, user_id, *, refresh=False: fake_member_info(group_id, user_id, refresh),
    )
    previous_bridge = group_level_quota._FRAMEWORK
    group_level_quota.configure(framework=bridge)
    try:
        with Patch(group_level_quota, 'current_quota_day', lambda _config=None: '2026-05-18'), \
         Patch(group_level_quota, '_load_json', lambda path, default: usage):
            return group_level_quota.get_member_quota_snapshot('g1', user_id, config=policy)
    finally:
        group_level_quota.configure(framework=previous_bridge)


def test_quota_identity_lookup_uses_the_framework_bridge():
    calls: list[tuple[str, str, bool]] = []
    bridge = SimpleNamespace(
        audit=lambda *_args, **_kwargs: None,
        is_system_master=lambda _user_id: False,
        is_leader_or_above=lambda _user_id: False,
        group_member_info=lambda group_id, user_id, *, refresh=False: calls.append((group_id, user_id, refresh)) or {'ok': True, 'body': {'data': {'user_id': user_id, 'role': 'member', 'level': '20'}}},
    )
    previous_bridge = group_level_quota._FRAMEWORK
    group_level_quota.configure(framework=bridge)
    try:
        with Patch(group_level_quota, '_load_json', lambda _path, default: default), Patch(group_level_quota, '_save_json', lambda *_args, **_kwargs: None):
            result = group_level_quota.get_member_level_info('g1', 'u1', refresh=True)
    finally:
        group_level_quota.configure(framework=previous_bridge)
    assert result['ok'] is True
    assert result['data']['level'] == 20
    assert calls == [('g1', 'u1', True)]


def test_master_unlimited_quota():
    snap = _snapshot_for('leader', is_master=True)
    assert snap['quota'] == -1
    assert snap['remaining'] == -1
    assert snap['is_master'] is True
    assert snap['role'] == 'leader'


def test_leader_has_thirty_daily_free_quota():
    snap = _snapshot_for('leader', used=29)
    assert snap['quota'] == 30
    assert snap['used'] == 29
    assert snap['remaining'] == 1
    assert snap['role'] == 'leader'


def test_deputy_has_twenty_five_daily_free_quota():
    snap = _snapshot_for('deputy', used=25)
    assert snap['quota'] == 25
    assert snap['used'] == 25
    assert snap['remaining'] == 0
    assert snap['role'] == 'deputy'


def test_level_twenty_member_has_ten_daily_quota_and_paid_gate():
    snap = _snapshot_for('member', used=10)
    assert snap['quota'] == 10
    assert snap['used'] == 10
    assert snap['remaining'] == 0
    assert snap['role'] == 'member'
    with Patch(group_level_quota, 'get_member_quota_snapshot', lambda *a, **k: snap), Patch(group_level_quota, '_log', lambda *a, **k: None):
        checked = group_level_quota.check_group_level_quota('g1', 'normal_member', config={'enabled': True})
    assert checked['allowed'] is False


def test_rules_text_matches_current_policy():
    policy = {
        'default_daily_quota': 5,
        'level_rules': {'0-9': 5, '10-29': 10, '30-59': 15, '60-100': 20},
        'vip_roles': {'deputy': 25, 'leader': 30},
    }
    text = group_level_quota.quota_rules_text(policy)
    assert '群等级额度规则：' in text
    assert '0-9级：5次/天' in text
    assert '10-29级：10次/天' in text
    assert '30-59级：15次/天' in text
    assert '60-100级：20次/天' in text
    assert 'deputy：25次/天' in text
    assert 'leader：30次/天' in text
    assert 'master：不限' in text
    assert '默认额度：5次/天' in text


if __name__ == '__main__':
    test_quota_identity_lookup_uses_the_framework_bridge()
    test_master_unlimited_quota()
    test_leader_has_thirty_daily_free_quota()
    test_deputy_has_twenty_five_daily_free_quota()
    test_level_twenty_member_has_ten_daily_quota_and_paid_gate()
    test_rules_text_matches_current_policy()
    print('OK: QQMA daily access role quotas verified')
