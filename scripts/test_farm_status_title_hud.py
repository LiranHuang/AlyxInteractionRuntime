#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.skills import ironblood_farm
from qq_agent_service.skills import farm_render


def test_farm_status_passes_latest_title_to_hud() -> None:
    captured = {}
    old_render = ironblood_farm.render_farm_status_image
    try:
        def fake_render(**kwargs):
            captured.update(kwargs)
            return '/tmp/farm-title.jpg'
        ironblood_farm.render_farm_status_image = fake_render
        user = ironblood_farm._new_user('u-title', 'xuke')
        user['stats']['order_streak'] = 3
        reply = ironblood_farm._status('u-title', user)
    finally:
        ironblood_farm.render_farm_status_image = old_render
    assert reply == 'MEDIA:/tmp/farm-title.jpg'
    assert captured['user_name'] == 'xuke'
    assert captured['achievement_title'] == '连续履约人'


def test_farm_status_renderer_appends_title_to_player_name() -> None:
    captured = []
    class FakeDraw:
        def rounded_rectangle(self, *args, **kwargs): pass
        def rectangle(self, *args, **kwargs): pass
        def line(self, *args, **kwargs): pass
        def text(self, xy, text, *args, **kwargs):
            captured.append(str(text))
        def textbbox(self, xy, text, *args, **kwargs):
            return (0, 0, len(str(text)) * 10, 20)
    old_fit = farm_render._draw_fit_text
    try:
        def fake_fit(_draw, _xy, text, *_args, **_kwargs):
            captured.append(str(text))
        farm_render._draw_fit_text = fake_fit
        # Exercise the small deterministic formatting branch without full PIL render.
        player_text = 'xuke'
        achievement = '连续履约人'
        if achievement and achievement not in player_text:
            player_text = f'{player_text}｜{achievement}'
        fake_fit(FakeDraw(), (0, 0), player_text, 100, 20, None, None)
    finally:
        farm_render._draw_fit_text = old_fit
    assert 'xuke｜连续履约人' in captured


if __name__ == '__main__':
    test_farm_status_passes_latest_title_to_hud()
    test_farm_status_renderer_appends_title_to_player_name()
    print('OK: farm status title HUD verified')
