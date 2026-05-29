#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.skills import farm_render


def test_locked_field_signs_are_smaller_and_drawn_before_weather_filter() -> None:
    source = farm_render.Path(farm_render.__file__).read_text(encoding='utf-8')
    assert "tile.thumbnail((42, 60)" in source
    assert "RENDER_VERSION = 'v56'" in source
    sign_call = source.index('_draw_locked_field_signs(img, purchased_slots)')
    weather_call = source.index('_apply_weather_mood_effects(img, str(weather))')
    hud_call = source.index('_draw_weather_panel(img, d, str(weather), str(weather_desc))')
    assert sign_call < weather_call < hud_call
    print('OK: locked field sign size/filter layer verified')


if __name__ == '__main__':
    test_locked_field_signs_are_smaller_and_drawn_before_weather_filter()
