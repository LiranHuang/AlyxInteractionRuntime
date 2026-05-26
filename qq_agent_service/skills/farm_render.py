from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any

from qq_agent_service.app.time_service import beijing_now

try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover
    Image = None
    ImageDraw = None
    ImageFont = None


_W = 1536
_H = 1024
_SERVICE_ROOT = Path(__file__).resolve().parents[1]
_OUT_DIR = _SERVICE_ROOT / 'state' / 'farm_renders'
_BG_PATH = _SERVICE_ROOT / 'assets' / 'farm' / 'bg' / 'stardew_statuspanel_v1.png'

# 2x3 slots, stardew-like pixel block layout (relative anchors)
_SLOT_FRAC = {
    1: (0.25, 0.3056),
    2: (0.50, 0.3056),
    3: (0.75, 0.3056),
    4: (0.25, 0.6528),
    5: (0.50, 0.6528),
    6: (0.75, 0.6528),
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


RENDER_VERSION = 'v3'


def _state_hash(user_id: str, weather: str, energy: int, coins: int, fields: list[dict[str, Any]], status_lines: list[str] | None = None) -> str:
    rows = []
    for f in fields:
        rows.append({
            'slot': int(f.get('slot', 0) or 0),
            'crop': str(f.get('crop') or ''),
            'ready_at': str(f.get('ready_at') or ''),
        })
    bg_sig = ''
    try:
        if _BG_PATH.exists():
            st = _BG_PATH.stat()
            bg_sig = f'{int(st.st_size)}:{int(st.st_mtime)}'
    except Exception:
        bg_sig = ''
    lines_sig = '|'.join((status_lines or [])[:10])
    payload = f'{RENDER_VERSION}|{bg_sig}|{user_id}|{weather}|{energy}|{coins}|{rows}|{lines_sig}'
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


def _font(size: int):
    if ImageFont is None:
        return None
    for name in ('DejaVuSans.ttf', 'NotoSansCJK-Regular.ttc', 'NotoSansCJK-Regular.otf'):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default()
    except Exception:
        return None


def render_farm_status_image(
    user_id: str,
    user_name: str,
    weather: str,
    energy: int,
    energy_max: int,
    farm_coins: int,
    fields: list[dict[str, Any]],
    status_lines: list[str] | None = None,
) -> str:
    if Image is None or ImageDraw is None:
        return ''
    uid = str(user_id or '').strip()
    if not uid:
        return ''

    state_key = _state_hash(uid, weather, int(energy), int(farm_coins), fields, status_lines)
    _OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = _OUT_DIR / f'{uid}_{state_key}.png'
    if out.exists():
        return str(out)

    if _BG_PATH.exists():
        img = Image.open(_BG_PATH).convert('RGB').resize((_W, _H))
    else:
        img = Image.new('RGB', (_W, _H), (95, 170, 110))
    d = ImageDraw.Draw(img)
    font_slot = _font(28)
    font_crop = _font(30)
    font_badge = _font(24)
    font_header = _font(34)
    font_body = _font(29)

    field_w = int(_W * 0.23)
    field_h = int(_H * 0.20)
    crop_w = int(_W * 0.09)
    crop_h = int(_H * 0.09)

    for slot in range(1, 7):
        fx, fy = _SLOT_FRAC[slot]
        cx, cy = int(_W * fx), int(_H * fy)
        x0, y0, x1, y1 = cx - field_w // 2, cy - field_h // 2, cx + field_w // 2, cy + field_h // 2
        d.rectangle((x0, y0, x1, y1), fill=(118, 84, 58), outline=(78, 55, 39), width=5)
        d.text((x0 + 10, y0 + 8), f'{slot}号田', fill=(239, 221, 193), font=font_slot)

        f = next((x for x in fields if int(x.get('slot', 0) or 0) == slot), None)
        crop = str((f or {}).get('crop') or '').strip()
        if not crop:
            d.text((cx - 28, cy - 8), '空地', fill=(220, 205, 190), font=font_crop)
            continue
        color = _CROP_COLORS.get(crop, (176, 214, 120))
        d.rectangle((cx - crop_w // 2, cy - crop_h // 2, cx + crop_w // 2, cy + crop_h // 2), fill=color, outline=(34, 53, 28), width=4)
        d.text((cx - crop_w // 2 - 8, cy + crop_h // 2 + 8), crop[:6], fill=(247, 246, 236), font=font_crop)
        ready = _is_ready(str((f or {}).get('ready_at') or ''))
        badge = '可收获' if ready else '生长中'
        badge_color = (249, 208, 85) if ready else (136, 190, 255)
        d.rectangle((x1 - 130, y0 + 10, x1 - 10, y0 + 46), fill=badge_color, outline=(36, 50, 30), width=3)
        d.text((x1 - 122, y0 + 13), badge, fill=(33, 33, 33), font=font_badge)

    panel_h = int(_H * 0.30)
    panel_x0, panel_y0, panel_x1, panel_y1 = 26, _H - panel_h - 16, _W - 26, _H - 16
    d.rectangle((panel_x0, panel_y0, panel_x1, panel_y1), fill=(24, 36, 30), outline=(150, 124, 84), width=4)
    header = f'铁血农场｜{user_name}｜天气 {weather}｜体力 {energy}/{energy_max}｜农场币 {farm_coins}'
    d.text((panel_x0 + 18, panel_y0 + 14), header[:80], fill=(238, 241, 224), font=font_header)
    lines = list(status_lines or [])
    y = panel_y0 + 62
    for line in lines[:8]:
        d.text((panel_x0 + 18, y), str(line)[:82], fill=(220, 230, 212), font=font_body)
        y += 32

    img.save(out, format='PNG')
    return str(out)
