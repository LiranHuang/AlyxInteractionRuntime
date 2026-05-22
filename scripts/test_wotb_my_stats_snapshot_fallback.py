#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qq_agent_service.skills import wotb_stats


def _sample_bundle() -> dict:
    return {
        'profile': {
            '_id': '2006810069',
            'nickname': 'LeonYellow',
            'region': 'asia',
            'statistics': {
                'wn8': 2852,
                'all': {'battles': 56140},
                'special': {'winrate': 62.718, 'dpb': 1812.18},
            },
            'last_battle_time': 1728658886,
        },
        'recent_activity': {'activity_status': '长期未活跃'},
        'clan_info': {
            'clan_tag': 'HHC-M',
            'clan_name': '铁血_水母陆战队',
            'role': 'Commander',
            'role_raw': 'commander',
        },
        'period_stats': {'30d': None, '60d': None, '90d': None},
        'top_tanks': [],
        '_profile_source': 'blitzstars_current_api_fallback',
        '_realtime_profile_fetched': True,
    }


def main() -> None:
    bundle = _sample_bundle()
    pending = {
        'group_id': '1072756612',
        'user_id': '534612161',
        'conversation_scope': 'group',
        'player_name': 'LeonYellow',
        'nickname_hint': 'LeonYellow',
        'server': 'asia',
        'player_id': '2006810069',
        'account_id': '2006810069',
        'source': 'profile_query',
        'bundle_snapshot': wotb_stats._detail_query_bundle_snapshot(bundle),
    }
    binding = {
        'user_id': '534612161',
        'nickname': 'LeonYellow',
        'region': 'asia',
        'account_id': 2006810069,
        'player_id': '2006810069',
    }

    original_load = wotb_stats._load_detail_query_context
    original_build = wotb_stats._build_profile_bundle
    original_log = wotb_stats._log
    events: list[str] = []
    try:
        wotb_stats._load_detail_query_context = lambda context: (pending, False)  # type: ignore[assignment]
        wotb_stats._build_profile_bundle = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('total_timeout'))  # type: ignore[assignment]
        wotb_stats._log = lambda event_type, payload: events.append(event_type)  # type: ignore[assignment]

        reply = wotb_stats._query_bound_binding({'group_id': '1072756612', 'user_id': '534612161'}, binding)
    finally:
        wotb_stats._load_detail_query_context = original_load  # type: ignore[assignment]
        wotb_stats._build_profile_bundle = original_build  # type: ignore[assignment]
        wotb_stats._log = original_log  # type: ignore[assignment]

    assert '实时查询失败' not in reply
    assert 'LeonYellow / ASIA' in reply
    assert '场次：56,140' in reply
    assert '使用最近一次成功查询快照' in reply
    assert 'wotb_bound_query_snapshot_used' in events

    try:
        wotb_stats._load_detail_query_context = lambda context: (pending, False)  # type: ignore[assignment]
        wotb_stats._build_profile_bundle = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('total_timeout'))  # type: ignore[assignment]
        refresh_reply = wotb_stats._query_bound_binding({'group_id': '1072756612', 'user_id': '534612161'}, binding, force_refresh=True)
    finally:
        wotb_stats._load_detail_query_context = original_load  # type: ignore[assignment]
        wotb_stats._build_profile_bundle = original_build  # type: ignore[assignment]

    assert '实时查询失败' in refresh_reply


if __name__ == '__main__':
    main()
