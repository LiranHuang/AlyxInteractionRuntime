#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.skills import ironblood_farm as farm


def test_every_normal_fish_has_habitat_spot() -> None:
    all_fish = {str(item['name']) for item in farm.FISH}
    assigned = set()
    for spot in farm.FISHING_SPOTS.values():
        assigned.update(str(name) for name in spot.get('fish_weights', {}))
    assert assigned == all_fish


def test_crucian_carp_is_easy_in_pond_not_squeezed_by_other_fish() -> None:
    table = farm._fish_probability_table('池塘')
    assert set(table) == {'泥鳅', '鲫鱼', '鲤鱼', '青鱼', '锦鲤'}
    assert table['鲫鱼'] >= 0.40
    assert table['鲫鱼'] > table['泥鳅']
    assert table['鲫鱼'] > table['鲤鱼']


def test_spots_have_distinct_habitat_focus() -> None:
    assert max(farm._fish_probability_table('河湾'), key=farm._fish_probability_table('河湾').get) == '青鱼'
    dock = farm._fish_probability_table('废弃码头')
    assert dock['黑鱼'] > dock['军港鲶'] > dock['炮弹河豚']
    deep = farm._fish_probability_table('深水区')
    assert deep['蓝晶鲑'] > deep['铁血锦鲤']
    assert deep['夜光鳐'] > deep['炮弹河豚']


def test_fishing_spot_scenes_still_use_existing_backgrounds() -> None:
    from qq_agent_service.skills.farm_render import fishing_scene_background_paths

    for spot in farm.FISHING_SPOTS.values():
        paths = fishing_scene_background_paths(str(spot['scene']))
        assert paths
        assert all(path.exists() for path in paths.values())


if __name__ == '__main__':
    test_every_normal_fish_has_habitat_spot()
    test_crucian_carp_is_easy_in_pond_not_squeezed_by_other_fish()
    test_spots_have_distinct_habitat_focus()
    test_fishing_spot_scenes_still_use_existing_backgrounds()
    print('OK: ironblood farm fishing habitat distribution verified')
