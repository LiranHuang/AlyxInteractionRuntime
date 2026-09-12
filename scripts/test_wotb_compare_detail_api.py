#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from plugins.wotb import runtime as wotb_stats  # noqa: E402


def _bundle(account_id: int, nickname: str, battles: int, tank_name: str) -> dict:
    return {
        'profile': {
            '_id': account_id,
            'nickname': nickname,
            'region': 'asia',
            'statistics': {
                'all': {'battles': battles, 'wins': int(battles * 0.6), 'damage_dealt': battles * 2000},
                'special': {'winrate': 60.0, 'dpb': 2000},
                'wn8': 2500,
            },
            'last_battle_time': 1780070000,
        },
        'recent_activity': {'activity_status': '7 天内活跃'},
        'clan_info': {'clan_tag': 'HHC', 'clan_name': 'HHC_中国铁血军团'},
        'period_stats': {
            '30d': {'battles': 12, 'winrate': 66.7, 'avg_damage': 2300, 'wn8': 2800},
            '60d': {'battles': 20, 'winrate': 65.0, 'avg_damage': 2250, 'wn8': 2700},
            '90d': {'battles': 30, 'winrate': 64.0, 'avg_damage': 2200, 'wn8': 2600},
        },
        'top_tanks': [
            {'tank_name': tank_name, 'tier': 10, 'battles': 100, 'winrate': 62.0, 'average_damage': 2600, 'wn8': 3000},
        ],
    }


def main() -> None:
    original_search = wotb_stats._search_candidates  # noqa: SLF001
    original_api_build = wotb_stats._api_build_profile  # noqa: SLF001
    original_basic_build = wotb_stats._build_profile_bundle  # noqa: SLF001
    original_model = wotb_stats.generate_model_reply
    original_pass = wotb_stats._with_wotb_stats_daily_pass  # noqa: SLF001
    calls: list[tuple[str, int, int]] = []

    try:
        wotb_stats._search_candidates = lambda nickname, server=None: [{  # noqa: SLF001
            'nickname': nickname,
            'region': server or 'asia',
            'account_id': 101 if nickname == 'AlphaUser' else 202,
        }]

        def fake_api_build(server, account_id, top_tank_limit=0):
            calls.append((server, int(account_id), top_tank_limit))
            assert top_tank_limit == 5
            if int(account_id) == 101:
                return _bundle(101, 'AlphaUser', 1000, 'T-62A')
            return _bundle(202, 'BravoUser', 2000, 'Grille 15')

        wotb_stats._api_build_profile = fake_api_build  # noqa: SLF001
        wotb_stats._build_profile_bundle = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('basic bundle must not be used'))  # noqa: SLF001
        wotb_stats.generate_model_reply = lambda _payload, _limit: {'reply': ''}
        wotb_stats._with_wotb_stats_daily_pass = lambda _context, fn, feature='': fn()  # noqa: SLF001

        result = wotb_stats._handle_compare(  # noqa: SLF001
            {'group_id': '1072756612', 'user_id': '534612161'},
            '对比战绩 AlphaUser 和 BravoUser',
        )
        assert isinstance(result, dict)
        reply = str(result.get('reply') or '')
        assert calls == [('asia', 101, 5), ('asia', 202, 5)]
        assert '30 DAYS CHANGE：12 BATTLES' in reply
        assert 'TOP TANKS：T-62A vs Grille 15' in reply
        assert '30 DAYS CHANGE：暂无 vs 暂无' not in reply
        assert 'TOP TANKS：暂无 vs 暂无' not in reply
        print('ok')
    finally:
        wotb_stats._search_candidates = original_search  # noqa: SLF001
        wotb_stats._api_build_profile = original_api_build  # noqa: SLF001
        wotb_stats._build_profile_bundle = original_basic_build  # noqa: SLF001
        wotb_stats.generate_model_reply = original_model
        wotb_stats._with_wotb_stats_daily_pass = original_pass  # noqa: SLF001


if __name__ == '__main__':
    main()
