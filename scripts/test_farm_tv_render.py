#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from PIL import Image

from qq_agent_service.skills import farm_render


def test_farm_tv_background_asset_fills_canvas() -> None:
    bg = farm_render._FARM_TV_BG_PATH
    assert bg.exists(), bg
    img = Image.open(bg).convert('RGB')
    assert img.size == (farm_render._W, farm_render._H)
    # The TV cabinet/frame owns the full image; edges are filled with generated frame/shadow pixels.
    edge = Image.new('RGB', (farm_render._W, 8))
    edge.paste(img.crop((0, 0, farm_render._W, 4)), (0, 0))
    edge.paste(img.crop((0, farm_render._H - 4, farm_render._W, farm_render._H)), (0, 4))
    assert len(edge.getcolors(maxcolors=200000) or []) > 10


def test_farm_tv_render_puts_three_day_weather_and_host_on_screen() -> None:
    rows = [
        {'label': '今天', 'date': '05-29', 'weather': '寒潮', 'desc': '稀有鱼出没，作物无额外加成。', 'bonus': '钓鱼+2', 'festival': '无特殊节日。'},
        {'label': '明天', 'date': '05-30', 'weather': '晴天', 'desc': '平平无奇，适合养老。', 'bonus': '无加成', 'festival': '周末摸鱼：钓鱼稀有感略升。'},
        {'label': '后天', 'date': '05-31', 'weather': '小雨', 'desc': '作物产量略升。', 'bonus': '作物+1', 'festival': '周末摸鱼：钓鱼稀有感略升。'},
    ]
    path = Path(farm_render.render_farm_tv_image(rows, headline='铁血农场电视｜后勤频道', host_lines=['主持人为你播报三日天气。'], footer='提示：雨天会自动浇水。'))
    assert path.exists(), path
    img = Image.open(path).convert('RGB')
    assert img.size == (farm_render._W, farm_render._H)
    # Left weather cards and right host studio should both contain rendered content inside the TV screen.
    left_sample = img.crop((90, 115, 500, 390))
    right_sample = img.crop((550, 115, 850, 390))
    assert len(left_sample.getcolors(maxcolors=200000) or []) > 50
    assert len(right_sample.getcolors(maxcolors=200000) or []) > 50


if __name__ == '__main__':
    test_farm_tv_background_asset_fills_canvas()
    test_farm_tv_render_puts_three_day_weather_and_host_on_screen()
    print('OK: farm TV render verified')
