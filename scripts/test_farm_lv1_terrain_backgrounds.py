from __future__ import annotations

from pathlib import Path

from qq_agent_service.skills import farm_render


def _assert_name(path: Path, expected: str) -> None:
    assert path.name == expected, f'{path} != {expected}'
    assert path.exists(), path


def main() -> None:
    selection = farm_render.farm_selection_background_paths()
    _assert_name(selection['plains'], 'lv1平原农场中午.png')
    _assert_name(selection['river'], 'lv1湖畔农场中午.png')
    _assert_name(selection['valley'], 'lv1山谷农场中午.png')

    _assert_name(farm_render._stage_bg_path(1, '', 'plains', 'morning'), 'lv1平原农场早晨.png')
    _assert_name(farm_render._stage_bg_path(1, '', 'plains', 'evening'), 'lv1平原农场黄昏.png')
    _assert_name(farm_render._stage_bg_path(1, '', 'plains', 'night'), 'lv1平原农场夜晚.png')
    _assert_name(farm_render._stage_bg_path(1, '小雨', 'plains', 'noon'), 'lv1平原农场阴天.png')
    _assert_name(farm_render._stage_bg_path(1, '寒潮', 'plains', 'noon'), 'lv1平原农场中午.png')

    _assert_name(farm_render._stage_bg_path(1, '', 'river', 'morning'), 'lv1湖畔农场早晨.png')
    _assert_name(farm_render._stage_bg_path(1, '', 'river', 'evening'), 'lv1湖畔农场黄昏.png')
    _assert_name(farm_render._stage_bg_path(1, '', 'river', 'night'), 'lv1湖畔农场夜晚.png')
    _assert_name(farm_render._stage_bg_path(1, '暴雨', 'river', 'noon'), 'lv1湖畔农场阴天.png')
    _assert_name(farm_render._stage_bg_path(1, '寒潮', 'river', 'evening'), 'lv1湖畔农场黄昏.png')

    plains_lv2 = farm_render._stage_bg_path(2, '', 'plains', 'noon')
    river_lv2 = farm_render._stage_bg_path(2, '', 'river', 'noon')
    assert 'env_plains_v2' in str(plains_lv2), plains_lv2
    assert 'env_river_v2' in str(river_lv2), river_lv2
    print('OK: lv1 plains/lakeside use v3 assets and higher levels keep v2 backgrounds')


if __name__ == '__main__':
    main()
