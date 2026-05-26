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


_W = 960
_H = 540
_MAX_BYTES = 500 * 1024
_SERVICE_ROOT = Path(__file__).resolve().parents[1]
_OUT_DIR = _SERVICE_ROOT / 'state' / 'farm_renders'
_BG_DIR = _SERVICE_ROOT / 'assets' / 'farm' / 'bg'
_FALLBACK_BG_PATH = _BG_DIR / 'stardew_statuspanel_v1.png'
_HOUSE_STAGE_BG = {
    1: _BG_DIR / 'house_stage_1.jpg',
    2: _BG_DIR / 'house_stage_2.jpg',
    3: _BG_DIR / 'house_stage_3.jpg',
    4: _BG_DIR / 'house_stage_4.jpg',
}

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


RENDER_VERSION = 'v8'


def _stage_bg_path(house_level: int) -> Path:
    level = max(1, min(4, int(house_level or 1)))
    path = _HOUSE_STAGE_BG.get(level) or _HOUSE_STAGE_BG[1]
    return path if path.exists() else _FALLBACK_BG_PATH


def _state_hash(user_id: str, weather: str, energy: int, coins: int, fields: list[dict[str, Any]], status_lines: list[str] | None = None, house_level: int = 1) -> str:
    rows = []
    for f in fields:
        rows.append({
            'slot': int(f.get('slot', 0) or 0),
            'crop': str(f.get('crop') or ''),
            'planted_at': str(f.get('planted_at') or ''),
            'ready_at': str(f.get('ready_at') or ''),
        })
    bg_sig = ''
    try:
        bg_path = _stage_bg_path(house_level)
        if bg_path.exists():
            st = bg_path.stat()
            bg_sig = f'{int(st.st_size)}:{int(st.st_mtime)}'
    except Exception:
        bg_sig = ''
    lines_sig = '|'.join((status_lines or [])[:10])
    minute_bucket = int(beijing_now().timestamp() // 300)
    payload = f'{RENDER_VERSION}|bucket:{minute_bucket}|house:{house_level}|{bg_sig}|{user_id}|{weather}|{energy}|{coins}|{rows}|{lines_sig}'
    return hashlib.sha1(payload.encode('utf-8')).hexdigest()[:16]


def _parse_dt(value: str):
    text = str(value or '').strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace('Z', '+00:00'))
    except Exception:
        return None


def _remaining_text(ready_at: str) -> str:
    dt = _parse_dt(ready_at)
    if not dt:
        return ''
    now = beijing_now()
    if dt <= now:
        return 'READY'
    minutes = max(1, int((dt - now).total_seconds() // 60))
    h, m = divmod(minutes, 60)
    return f'{h}h{m:02d}m' if h else f'{m}m'


def _crop_stage(field: dict[str, Any]) -> str:
    planted = _parse_dt(str(field.get('planted_at') or ''))
    ready = _parse_dt(str(field.get('ready_at') or ''))
    now = beijing_now()
    if ready and ready <= now:
        return 'mature'
    if not planted or not ready or ready <= planted:
        return 'grow'
    progress = (now - planted).total_seconds() / max(60, (ready - planted).total_seconds())
    if progress < 0.12:
        return 'seed'
    return 'grow'


def _draw_seed(d, cx: int, cy: int, size: int, color: tuple[int, int, int]) -> None:
    r = max(8, size // 5)
    d.ellipse((cx - r, cy - r // 2, cx + r, cy + r // 2), fill=(145, 96, 55), outline=(74, 49, 30), width=2)
    d.line((cx, cy, cx + r, cy - r), fill=color, width=3)


def _draw_grow(d, cx: int, cy: int, size: int, color: tuple[int, int, int]) -> None:
    stem = (58, 111, 55)
    d.line((cx, cy + size // 3, cx, cy - size // 4), fill=stem, width=max(4, size // 10))
    d.ellipse((cx - size // 2, cy - size // 5, cx, cy + size // 5), fill=color, outline=(38, 76, 40), width=3)
    d.ellipse((cx, cy - size // 5, cx + size // 2, cy + size // 5), fill=color, outline=(38, 76, 40), width=3)


def _draw_mature(d, cx: int, cy: int, size: int, color: tuple[int, int, int]) -> None:
    stem = (55, 104, 48)
    d.line((cx, cy + size // 2, cx, cy - size // 3), fill=stem, width=max(5, size // 9))
    for dx, dy in ((0, -18), (-22, -2), (22, -2), (-12, 20), (12, 20)):
        r = max(10, size // 5)
        d.ellipse((cx + dx - r, cy + dy - r, cx + dx + r, cy + dy + r), fill=color, outline=(39, 76, 39), width=3)


def render_farm_status_image(
    user_id: str,
    user_name: str,
    weather: str,
    energy: int,
    energy_max: int,
    farm_coins: int,
    fields: list[dict[str, Any]],
    status_lines: list[str] | None = None,
    house_level: int = 1,
) -> str:
    if Image is None or ImageDraw is None:
        return ''
    uid = str(user_id or '').strip()
    if not uid:
        return ''

    state_key = _state_hash(uid, weather, int(energy), int(farm_coins), fields, status_lines, house_level)
    _OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = _OUT_DIR / f'{uid}_{state_key}.jpg'
    if out.exists():
        return str(out)

    bg_path = _stage_bg_path(house_level)
    if bg_path.exists():
        img = Image.open(bg_path).convert('RGB').resize((_W, _H))
    else:
        img = Image.new('RGB', (_W, _H), (95, 170, 110))
    d = ImageDraw.Draw(img)
    # 作物状态图层：种子/成长期/成熟期，底部只放 ASCII 剩余时间，避免中文乱码。
    time_font = None
    try:
        from PIL import ImageFont
        time_font = ImageFont.truetype('DejaVuSans.ttf', 20)
    except Exception:
        time_font = None
    sprite_size = int(_H * 0.10)
    for slot in range(1, 7):
        fx, fy = _SLOT_FRAC[slot]
        cx, cy = int(_W * fx), int(_H * fy)
        f = next((x for x in fields if int(x.get('slot', 0) or 0) == slot), None)
        crop = str((f or {}).get('crop') or '').strip()
        if not crop:
            continue
        color = _CROP_COLORS.get(crop, (176, 214, 120))
        stage = _crop_stage(f or {})
        if stage == 'seed':
            _draw_seed(d, cx, cy, sprite_size, color)
        elif stage == 'mature':
            _draw_mature(d, cx, cy, sprite_size, color)
        else:
            _draw_grow(d, cx, cy, sprite_size, color)
        remain = _remaining_text(str((f or {}).get('ready_at') or ''))
        if remain:
            # Small high-contrast tag with ASCII only: e.g. 2h14m / READY.
            tx0, ty0, tx1, ty1 = cx - 44, cy + sprite_size // 2 + 4, cx + 44, cy + sprite_size // 2 + 28
            d.rectangle((tx0, ty0, tx1, ty1), fill=(28, 35, 30), outline=(225, 204, 137), width=2)
            d.text((tx0 + 7, ty0 + 2), remain[:8], fill=(244, 235, 199), font=time_font)

    quality = 82
    while True:
        img.save(out, format='JPEG', quality=quality, optimize=True)
        try:
            if out.stat().st_size <= _MAX_BYTES or quality <= 58:
                break
        except Exception:
            break
        quality -= 8
    return str(out)
