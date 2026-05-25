#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.skills import wotb_stats


def test_strict_query_gate_rejects_natural_language_tail() -> None:
    ctx = {'scene': 'group', 'group_id': '111840729', 'user_id': 'u1'}
    assert wotb_stats._looks_like_wotb_command('查询我对你token的贡献', ctx) is False  # noqa: SLF001
    assert wotb_stats._looks_like_wotb_command('查战绩 Token_LM 的贡献', ctx) is False  # noqa: SLF001


def test_strict_query_gate_accepts_clean_nickname_queries() -> None:
    ctx = {'scene': 'group', 'group_id': '111840729', 'user_id': 'u1'}
    assert wotb_stats._looks_like_wotb_command('查询 Token_LM', ctx) is True  # noqa: SLF001
    assert wotb_stats._looks_like_wotb_command('查战绩 Token_LM EU', ctx) is True  # noqa: SLF001


def test_prefix_parse_requires_single_queryable_nickname() -> None:
    assert wotb_stats._parse_strict_prefixed_player_query('查询 Token_LM', ('查询',)) == ('Token_LM', None)  # noqa: SLF001
    assert wotb_stats._parse_strict_prefixed_player_query('查询 Token_LM EU', ('查询',)) == ('Token_LM', 'eu')  # noqa: SLF001
    assert wotb_stats._parse_strict_prefixed_player_query('查询 Token_LM 的贡献', ('查询',)) is None  # noqa: SLF001


if __name__ == '__main__':
    test_strict_query_gate_rejects_natural_language_tail()
    test_strict_query_gate_accepts_clean_nickname_queries()
    test_prefix_parse_requires_single_queryable_nickname()
    print('OK: WOTB strict query gate verified')
