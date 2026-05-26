from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any

from qq_agent_service.app.time_service import beijing_now

try:
    from PIL import Image, ImageDraw
except Exception:  # pragma: no cover
    Image = None
    ImageDraw = None


_W = 1280
_H = 720
_OUT_DIR = Path(__file__).resolve().parents[1] / 'state' / 'farm_renders'

# 2x3 slots, stardew-like pixel block layout
_SLOTS = {
    1: (320, 220),
    2: (640, 220),
    3: (960, 220),
    4: (320, 470),
    5: (640, 470),
    6: (960, 470),
}

_CROP_COLORS = {
    '小麦': (223, 197, 107),
    '土豆': (171, 120, 86),
    '番茄': (220, 69, 69),
    '玉米': (245, 214, 75),
    '南瓜': (235, 137, 53),
    '草莓': (221, 72, 108),
    '铁血辣椒': (201, 48, 48),
    '银叶白菜': (163, 214, 156),
    '黄金麦穗': (255, 217, 83),
    '水稻': (198, 217, 127),
    '胡萝卜': (240, 147, 70),
    '甜菜': (172, 63, 107),
    '军需豆': (104, 162, 94),
}


def _state_hash(user_id: str, weather: str, energy: int, coins: int, fields: list[dict[str, Any]]) -> str:
    rows = []
    for f in fields:
        rows.append({
            'slot': int(f.get('slot', 0) or 0),
            'crop': str(f.get('crop') or ''),
            'ready_at': str(f.get('ready_at') or ''),
        })
    payload = f'{user_id}|{weather}|{energy}|{coins}|{rows}'
    return hashlib.sha1(payload.encode('utf-8')).hexdigest()[:16]


def _is_ready(ready_at: str) -> bool:
    text = str(ready_at or '').strip()
    if not text:
        return False
    try:
        dt = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except Exception:
        return False
    return dt <= beijing_now()


def render_farm_status_image(
    user_id: str,
    user_name: str,
    weather: str,
    energy: int,
    energy_max: int,
    farm_coins: int,
    fields: list[dict[str, Any]],
) -> str:
    if Image is None or ImageDraw is None:
        return ''
    uid = str(user_id or '').strip()
    if not uid:
        return ''

    state_key = _state_hash(uid, weather, int(energy), int(farm_coins), fields)
    _OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = _OUT_DIR / f'{uid}_{state_key}.png'
    if out.exists():
        return str(out)

    img = Image.new('RGB', (_W, _H), (95, 170, 110))
    d = ImageDraw.Draw(img)

    d.rectangle((0, 0, _W, 180), fill=(129, 196, 255))
    d.rectangle((0, 180, _W, _H), fill=(102, 174, 96))
    d.rectangle((0, 620, _W, _H), fill=(90, 145, 76))

    d.rectangle((24, 20, _W - 24, 110), fill=(40, 63, 48))
    d.text((40, 34), f'铁血农场  {user_name}', fill=(242, 245, 232))
    d.text((40, 64), f'天气 {weather}   体力 {energy}/{energy_max}   农场币 {farm_coins}', fill=(226, 240, 224))

    for slot in range(1, 7):
        cx, cy = _SLOTS[slot]
        x0, y0, x1, y1 = cx - 130, cy - 80, cx + 130, cy + 80
        d.rectangle((x0, y0, x1, y1), fill=(118, 84, 58), outline=(78, 55, 39), width=4)
        d.text((x0 + 8, y0 + 6), f'{slot}号田', fill=(239, 221, 193))

        f = next((x for x in fields if int(x.get('slot', 0) or 0) == slot), None)
        crop = str((f or {}).get('crop') or '').strip()
        if not crop:
            d.text((cx - 20, cy - 10), '空地', fill=(220, 205, 190))
            continue
        color = _CROP_COLORS.get(crop, (176, 214, 120))
        d.rectangle((cx - 42, cy - 26, cx + 42, cy + 34), fill=color, outline=(34, 53, 28), width=3)
        d.text((cx - 50, cy + 42), crop[:6], fill=(247, 246, 236))
        ready = _is_ready(str((f or {}).get('ready_at') or ''))
        badge = '可收获' if ready else '生长中'
        badge_color = (249, 208, 85) if ready else (136, 190, 255)
        d.rectangle((x1 - 95, y0 + 8, x1 - 8, y0 + 34), fill=badge_color, outline=(36, 50, 30))
        d.text((x1 - 90, y0 + 12), badge, fill=(33, 33, 33))

    d.rectangle((24, 652, _W - 24, 700), fill=(40, 63, 48))
    d.text((40, 666), '提示：种田 作物名｜收获｜农场商店', fill=(224, 238, 220))

    img.save(out, format='PNG')
    return str(out)
