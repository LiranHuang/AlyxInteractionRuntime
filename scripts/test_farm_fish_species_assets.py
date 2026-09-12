#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
from PIL import Image

from plugins.farm import runtime as ironblood_farm

NEW_FISH_ICONS = {
    '泥鳅': 'fish_loach.png',
    '青鱼': 'fish_black_carp.png',
    '黑鱼': 'fish_snakehead.png',
    '虹鳟': 'fish_rainbow_trout.png',
    '军港鲶': 'fish_harbor_catfish.png',
    '炮弹河豚': 'fish_shell_puffer.png',
    '夜光鳐': 'fish_night_ray.png',
    '蓝晶鲑': 'fish_crystal_salmon.png',
}


def test_fishing_species_expansion_has_real_icons_and_spot_coverage() -> None:
    fish_names = {str(item['name']) for item in ironblood_farm.FISH}
    assert set(NEW_FISH_ICONS) <= fish_names
    assert {'泥鳅', '青鱼'} <= set(ironblood_farm.FISHING_SPOTS['池塘']['fish'])
    assert {'黑鱼', '虹鳟'} <= set(ironblood_farm.FISHING_SPOTS['河湾']['fish'])
    assert {'军港鲶', '炮弹河豚'} <= set(ironblood_farm.FISHING_SPOTS['废弃码头']['fish'])
    assert {'夜光鳐', '蓝晶鲑'} <= set(ironblood_farm.FISHING_SPOTS['深水区']['fish'])
    for name, file_name in NEW_FISH_ICONS.items():
        icon = Path(ironblood_farm._asset_icon_path(name))
        assert icon.name == file_name
        assert icon.exists(), name
        im = Image.open(icon).convert('RGBA')
        assert im.size == (128, 128), name
        assert im.getchannel('A').getbbox(), name


def test_fishing_spots_reply_lists_expanded_species() -> None:
    user = {'buildings': {'鱼塘': 3}, 'skills': {'fishing': 999}, 'permanent': {}, 'stats': {}, 'dex': {}}
    reply = ironblood_farm._fishing_spots_reply(user)
    for name in NEW_FISH_ICONS:
        assert name in reply


if __name__ == '__main__':
    test_fishing_species_expansion_has_real_icons_and_spot_coverage()
    test_fishing_spots_reply_lists_expanded_species()
    print('OK: farm fish species assets verified')
