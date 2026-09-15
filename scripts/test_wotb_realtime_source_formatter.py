from __future__ import annotations

import sys
import types


def _install_moderation_stub() -> None:
    actions = types.ModuleType('plugins.moderation.actions')
    actions.apply_qqma_moderation_actions = lambda *args, **kwargs: []
    actions.normalize_moderation_actions = lambda value=None: []
    moderation = types.ModuleType('plugins.moderation')
    moderation.__path__ = []
    moderation.actions = actions
    moderation.apply_qqma_moderation_actions = actions.apply_qqma_moderation_actions
    moderation.normalize_moderation_actions = actions.normalize_moderation_actions
    sys.modules.setdefault('plugins.moderation', moderation)
    sys.modules.setdefault('plugins.moderation.actions', actions)


_install_moderation_stub()

from plugins.wotb import runtime as wotb_stats


def _realtime_bundle(source: str) -> dict:
    return {
        'profile': {
            '_id': 2006810069,
            'nickname': 'LeonYellow',
            'region': 'asia',
            'statistics': {
                'all': {'battles': 56140},
                'special': {'winrate': 62.718, 'dpb': 1812.18},
                'wn8': 2851.89,
            },
            'last_battle_time': 1728658886,
            'blitzstars_url': 'https://www.blitzstars.com/player/asia/LeonYellow',
        },
        'recent_activity': {'activity_status': '长期未活跃'},
        'clan_info': {
            'clan_tag': 'HHC-M',
            'clan_name': '铁血_水母陆战队',
            'role': 'Commander',
            'role_raw': 'commander',
            'joined_at': 1724693053,
            'role_source': 'wg/clans/accountinfo',
        },
        'period_stats': {'30d': None, '60d': None, '90d': None},
        'top_tanks': [],
        '_profile_source': source,
        '_realtime_profile_fetched': True,
    }


def _assert_realtime_fields_survive(reply: str) -> None:
    assert '场次：56,140' in reply
    assert 'HHC-M / 铁血_水母陆战队' in reply
    assert '职位：团长 / Commander' in reply
    assert '活跃状态：长期未活跃' in reply
    assert '军团：暂无' not in reply


def test_api_plus_browser_rendered_clan_source_is_not_dropped():
    reply = wotb_stats._format_profile_reply(_realtime_bundle('api_plus_browser_rendered_clan'))

    _assert_realtime_fields_survive(reply)
    assert '胜率：62.72%' in reply
    assert '场均伤害：1,812' in reply
    assert 'WN8: 2,852' in reply
    assert '最近战斗：2024-10-11' in reply
    assert '场次：暂无' not in reply


def test_frontend_last_battle_plus_api_fill_clan_source_is_not_dropped():
    reply = wotb_stats._format_profile_reply(_realtime_bundle('frontend_network_last_battle_plus_api_fill'))

    _assert_realtime_fields_survive(reply)
