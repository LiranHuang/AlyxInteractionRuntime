#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qq_agent_service.skills import wotb_stats


def _sample_bundle() -> dict:
    return {
        'profile': {
            '_id': '2040812911',
            'nickname': 'Yorigami_Shion_Very_Poor',
            'region': 'asia',
            'statistics': {
                'wn8': 2375,
                'all': {'battles': 20041},
                'special': {'winrate': 58.56, 'dpb': 2130, 'avg_tier': 8.1},
            },
            'last_battle_time': 1779368819,
        },
        'period_stats': {
            '30d': {'battles': 20, 'winrate': 55.0, 'avg_damage': 2100, 'wn8': 2200},
            '60d': {'battles': 40, 'winrate': 56.0, 'avg_damage': 2110, 'wn8': 2210},
            '90d': {'battles': 60, 'winrate': 57.0, 'avg_damage': 2120, 'wn8': 2220},
        },
        'top_tanks': [
            {'tank_name': 'T-62A', 'tier': 10, 'battles': 100, 'winrate': 60.0, 'average_damage': 2500, 'wn8': 3000},
        ],
    }


def main() -> None:
    bundle = _sample_bundle()
    pending = {
        'group_id': '111840729',
        'user_id': '3268854023',
        'conversation_scope': 'group',
        'player_name': 'Yorigami_Shion_Very_Poor',
        'nickname_hint': 'Yorigami_Shion_Very_Poor',
        'server': 'asia',
        'player_id': '2040812911',
        'account_id': '2040812911',
        'source': 'my_stats',
        'bundle_snapshot': wotb_stats._detail_query_bundle_snapshot(bundle),
    }

    original_load = wotb_stats._load_detail_query_context
    original_build = wotb_stats._build_profile_bundle
    original_pass = wotb_stats._with_wotb_stats_daily_pass
    original_log = wotb_stats._log
    events: list[str] = []
    try:
        wotb_stats._load_detail_query_context = lambda context: (pending, False)  # type: ignore[assignment]
        wotb_stats._build_profile_bundle = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('total_timeout'))  # type: ignore[assignment]
        wotb_stats._with_wotb_stats_daily_pass = lambda _context, fn, feature='': fn()  # type: ignore[assignment]
        wotb_stats._log = lambda event_type, payload: events.append(event_type)  # type: ignore[assignment]

        reply = wotb_stats._handle_detail_stats({'group_id': '111840729', 'user_id': '3268854023'}, '详细战绩')
    finally:
        wotb_stats._load_detail_query_context = original_load  # type: ignore[assignment]
        wotb_stats._build_profile_bundle = original_build  # type: ignore[assignment]
        wotb_stats._with_wotb_stats_daily_pass = original_pass  # type: ignore[assignment]
        wotb_stats._log = original_log  # type: ignore[assignment]

    assert '实时查询失败' not in reply
    assert 'Yorigami_Shion_Very_Poor / ASIA 详细战绩' in reply
    assert '近30天：场次 20' in reply
    assert 'T-62A' in reply
    assert 'wotb_detail_query_snapshot_used' in events


if __name__ == '__main__':
    main()
