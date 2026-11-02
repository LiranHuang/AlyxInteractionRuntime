#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'alyx_interaction_runtime'))

from plugins.wotb import runtime as wotb_stats  # noqa: E402


def _detail_bundle() -> dict:
    return {
        'profile': {
            '_id': 2017425426,
            'nickname': 'goddeity',
            'region': 'asia',
            'statistics': {
                'all': {'battles': 31894},
                'special': {'winrate': 58.566, 'dpb': 1935.77, 'avg_tier': 8.6},
                'wn8': 2315.76,
            },
            'last_battle_time': 1780070000,
        },
        'recent_activity': {'activity_status': '7 天内活跃'},
        'clan_info': {'clan_tag': 'HHC', 'clan_name': 'HHC_中国铁血军团', 'role': 'Private', 'role_raw': 'private'},
        'period_stats': {
            '30d': {'battles': 12, 'winrate': 60.0, 'avg_damage': 2000, 'wn8': 2400},
            '60d': {'battles': 20, 'winrate': 59.0, 'avg_damage': 1980, 'wn8': 2350},
            '90d': {'battles': 30, 'winrate': 58.0, 'avg_damage': 1960, 'wn8': 2300},
        },
        'top_tanks': [
            {'tank_name': 'T-62A', 'tier': 10, 'battles': 50, 'winrate': 62.0, 'average_damage': 2600, 'wn8': 3000},
        ],
    }


def main() -> None:
    calls: list[tuple] = []
    original_load_detail = wotb_stats._load_detail_query_context  # noqa: SLF001
    original_api_build = wotb_stats._api_build_profile  # noqa: SLF001
    original_basic_build = wotb_stats._build_profile_bundle  # noqa: SLF001
    original_pass = wotb_stats._with_wotb_stats_daily_pass  # noqa: SLF001
    try:
        wotb_stats._load_detail_query_context = lambda _context: ({  # noqa: SLF001
            'group_id': '111840729',
            'user_id': '534612161',
            'player_name': 'goddeity',
            'server': 'asia',
            'account_id': '2017425426',
        }, False)

        def fake_api_build(server, account_id, top_tank_limit=0):
            calls.append((server, account_id, top_tank_limit))
            assert top_tank_limit == 5
            return _detail_bundle()

        wotb_stats._api_build_profile = fake_api_build  # noqa: SLF001
        wotb_stats._build_profile_bundle = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('basic bundle must not be used'))  # noqa: SLF001
        wotb_stats._with_wotb_stats_daily_pass = lambda _context, fn, feature='': fn()  # noqa: SLF001

        reply = wotb_stats._handle_detail_stats({'group_id': '111840729', 'user_id': '534612161'}, '详细战绩')  # noqa: SLF001
        assert calls == [('asia', 2017425426, 5)]
        assert 'goddeity / ASIA 详细战绩' in reply
        assert '近30天：场次 12' in reply
        assert 'T-62A' in reply
        assert '暂无' not in reply.split('近30天：', 1)[1].split('\n', 1)[0]
        print('ok')
    finally:
        wotb_stats._load_detail_query_context = original_load_detail  # noqa: SLF001
        wotb_stats._api_build_profile = original_api_build  # noqa: SLF001
        wotb_stats._build_profile_bundle = original_basic_build  # noqa: SLF001
        wotb_stats._with_wotb_stats_daily_pass = original_pass  # noqa: SLF001


if __name__ == '__main__':
    main()
