#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.skills import merit_system


def test_farm_coin_merges_into_farm_warehouse_block():
    text = merit_system._merge_farm_assets('【农场仓库】土豆×4\n【特殊仓库】炎夏鱼王×1', '农场币：5')
    assert '【铁血农场】' not in text
    assert text.startswith('【农场仓库】\n农场币：5\n土豆×4')
    assert '【特殊仓库】炎夏鱼王×1' in text


def test_farm_coin_uses_farm_warehouse_when_no_items():
    text = merit_system._merge_farm_assets('暂无道具', '农场币：5')
    assert text == '【农场仓库】\n农场币：5\n暂无道具'


def test_legacy_farm_label_is_normalized():
    text = merit_system._merge_farm_assets('【铁血农场】小麦×1', '农场币：2')
    assert text == '【农场仓库】\n农场币：2\n小麦×1'


if __name__ == '__main__':
    test_farm_coin_merges_into_farm_warehouse_block()
    test_farm_coin_uses_farm_warehouse_when_no_items()
    test_legacy_farm_label_is_normalized()
    print('ok')
