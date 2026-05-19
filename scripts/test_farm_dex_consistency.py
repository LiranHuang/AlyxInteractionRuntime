#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.skills import ironblood_farm


def _sample_user() -> dict:
    return {
        'name': 'DexTester',
        'stats': {},
        'dex': {
            '作物': {'小麦': 1, '玉米': 1},
            '变异作物': {'爆裂玉米': 1, '金芒小麦': 1},
            '加工品': {'军需面包': 1},
            '鱼类': {'鲫鱼': 1},
            '杂物': {'螺丝': 1},
        },
        'buildings': {'农场小屋': 0},
        'house': {'furniture': {}},
        'energy': 10,
        'energy_date': ironblood_farm._today(),
        'energy_updated_at': ironblood_farm.beijing_iso(),
        'farm_coins': 0,
        'fields': [],
        'permanent': {},
        'skills': {},
    }


def test_dex_reply_includes_all_counted_categories() -> None:
    user = _sample_user()
    reply = ironblood_farm._dex_reply(user)
    assert '作物｜2' in reply
    assert '变异作物｜2' in reply
    assert '加工品｜1' in reply
    assert '鱼类｜1' in reply
    assert '杂物｜1' in reply
    assert '合计：7' in reply
    assert ironblood_farm._dex_total(user) == 7


def test_house_uses_same_dex_total_as_dex_reply() -> None:
    user = _sample_user()
    house = ironblood_farm._house_reply(user)
    dex = ironblood_farm._dex_reply(user)
    assert '图鉴：已解锁 7 项' in house
    assert '合计：7' in dex


if __name__ == '__main__':
    test_dex_reply_includes_all_counted_categories()
    test_house_uses_same_dex_total_as_dex_reply()
    print('OK: farm dex display consistency verified')
