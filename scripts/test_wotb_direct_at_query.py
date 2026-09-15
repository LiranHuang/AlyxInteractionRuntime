#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.wotb import runtime as wotb_stats  # noqa: E402


def _ctx() -> dict:
    return {
        'scene': 'group',
        'group_id': '111840729',
        'user_id': '534612161',
        'self_id': '2267236706',
        'message_segments': [
            {'type': 'at', 'data': {'qq': '2598066179', 'name': 'V团 SteveN_SHIJ', 'display': 'V团 SteveN_SHIJ'}}
        ],
    }


def main() -> None:
    original_find = wotb_stats._find_binding_for_user  # noqa: SLF001
    original_pass = wotb_stats._with_wotb_stats_daily_pass  # noqa: SLF001
    original_query_bound = wotb_stats._query_bound_binding  # noqa: SLF001
    try:
        wotb_stats._find_binding_for_user = lambda context, target_user_id: {  # noqa: SLF001
            'user_id': target_user_id,
            'nickname': 'SteveN_SHIJ',
            'region': 'asia',
            'account_id': 2009931443,
            'player_id': '2009931443',
        }
        wotb_stats._with_wotb_stats_daily_pass = lambda context, fn, feature='WOTB 战绩查询': fn()  # noqa: SLF001
        wotb_stats._query_bound_binding = lambda context, binding, force_refresh=False: f"OK {binding['nickname']}"  # noqa: SLF001

        text = '查战绩 @V团 SteveN_SHIJ'
        assert wotb_stats._looks_like_wotb_command(text, _ctx()) is True  # noqa: SLF001
        assert wotb_stats._looks_like_mention_query(text, _ctx()) is True  # noqa: SLF001
        assert wotb_stats._query_player(_ctx(), text) == 'OK SteveN_SHIJ'  # noqa: SLF001
        # QQBot ingress strips the native <@openid> token after converting it
        # into a canonical at segment.  WOTB must trust that structured target
        # even when the command text itself no longer contains @name.
        assert wotb_stats._query_player(_ctx(), '查战绩') == 'OK SteveN_SHIJ'  # noqa: SLF001
        print('ok')
    finally:
        wotb_stats._find_binding_for_user = original_find  # noqa: SLF001
        wotb_stats._with_wotb_stats_daily_pass = original_pass  # noqa: SLF001
        wotb_stats._query_bound_binding = original_query_bound  # noqa: SLF001


if __name__ == '__main__':
    main()
