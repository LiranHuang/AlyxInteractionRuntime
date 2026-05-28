from __future__ import annotations

import hashlib
import os
import re
import urllib.request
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
_AVATAR_DIR = _SERVICE_ROOT / 'state' / 'farm_avatar_cache'
_BG_DIR = _SERVICE_ROOT / 'assets' / 'farm' / 'bg'
_CROP_SPRITE_DIR = _SERVICE_ROOT / 'assets' / 'farm' / 'crops' / 'sprites'
_WEATHER_ICON_DIR = _SERVICE_ROOT / 'assets' / 'farm' / 'weather' / 'icons'
_WEATHER_EFFECT_DIR = _SERVICE_ROOT / 'assets' / 'farm' / 'weather' / 'effects'
_SCENERY_DIR = _SERVICE_ROOT / 'assets' / 'farm' / 'scenery'
_CJK_FONT_PATH = _SERVICE_ROOT / 'assets' / 'farm' / 'fonts' / 'NotoSansCJK-Regular.ttc'
_FALLBACK_BG_PATH = _BG_DIR / 'stardew_statuspanel_v1.png'
_HOUSE_STAGE_BG = {
    1: _BG_DIR / 'house_stage_1.jpg',
    2: _BG_DIR / 'house_stage_2.jpg',
    3: _BG_DIR / 'house_stage_3.jpg',
    4: _BG_DIR / 'house_stage_4.jpg',
    5: _BG_DIR / 'house_stage_5.jpg',
}
_ENV_BG_DIRS = {
    'valley': _BG_DIR / 'env_valley_v3',
    'river': _BG_DIR / 'env_river_v2',
    'plains': _BG_DIR / 'env_plains_v2',
}
_TERRAIN_V3_BG_DIRS = {
    'valley': _BG_DIR / 'env_valley_v3',
    'river': _BG_DIR / 'env_lakeside_v3',
    'plains': _BG_DIR / 'env_plains_v3',
}
_TERRAIN_V3_LABELS = {
    'valley': '山谷',
    'river': '湖畔',
    'plains': '平原',
}
_TERRAIN_V3_PERIOD_LABELS = {
    'morning': '早晨',
    'noon': '中午',
    'evening': '黄昏',
    'night': '夜晚',
}
_TERRAIN_V3_CLOUDY_WEATHERS = {'小雨', '暴雨', '大风'}
_FISHING_SPOT_BG_DIR = _BG_DIR / 'fishing_spots'
_FARM_TV_BG_PATH = _BG_DIR / 'farm_tv' / 'farm_tv_screen_v1.png'
_FARM_TV_SCREEN_BOX = (64, 48, 896, 438)
_FISHING_SCENE_TERRAINS = {
    'pond': 'valley',
    'riverbend': 'river',
    'dock': 'river',
    'deepwater': 'plains',
}
_TIME_PERIODS = {'morning', 'noon', 'evening', 'night'}

# 2x3 slots, stardew-like pixel block layout (relative anchors)
_SLOT_FRAC = {
    1: (0.295, 0.43),
    2: (0.50, 0.43),
    3: (0.705, 0.43),
    4: (0.28, 0.665),
    5: (0.50, 0.665),
    6: (0.72, 0.665),
}

_CROP_SLUGS = {
    '小麦': 'wheat',
    '土豆': 'potato',
    '番茄': 'tomato',
    '玉米': 'corn',
    '南瓜': 'pumpkin',
    '草莓': 'strawberry',
    '铁血辣椒': 'iron_chili',
    '银叶白菜': 'silver_cabbage',
    '黄金麦穗': 'golden_wheat',
    '水稻': 'rice',
    '胡萝卜': 'carrot',
    '甜菜': 'beet',
    '军需豆': 'military_bean',
}
_SPRITE_CACHE: dict[tuple[str, str], Any] = {}
_FONT_CACHE: dict[int, Any] = {}
_WEATHER_ICON_CACHE: dict[str, Any] = {}
_WEATHER_EFFECT_CACHE: dict[str, Any] = {}
_SCENERY_CACHE: dict[str, Any] = {}
_SHOP_ICON_CACHE: dict[str, Any] = {}


RENDER_VERSION = 'v49'
LIST_TEMPLATE_VERSION = 'v3'


def _avatar_cache_path(user_id: str) -> Path:
    safe = re.sub(r'[^0-9A-Za-z_-]+', '_', str(user_id or '').strip() or 'unknown')
    return _AVATAR_DIR / f'{safe}.jpg'


def _download_avatar(user_id: str) -> Path | None:
    uid = str(user_id or '').strip()
    if not uid or not uid.isdigit():
        return None
    _AVATAR_DIR.mkdir(parents=True, exist_ok=True)
    path = _avatar_cache_path(uid)
    try:
        if path.exists() and path.stat().st_size > 200:
            return path
    except Exception:
        pass
    for url in (
        f'https://q1.qlogo.cn/g?b=qq&nk={uid}&s=640',
        f'https://q.qlogo.cn/headimg_dl?dst_uin={uid}&spec=640&img_type=jpg',
    ):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'QQAgent-FarmRender/1.0'})
            with urllib.request.urlopen(req, timeout=3) as resp:
                raw = resp.read(1024 * 512)
            if len(raw) < 200:
                continue
            tmp = path.with_suffix('.tmp')
            tmp.write_bytes(raw)
            with Image.open(tmp) as im:
                im.verify()
            os.replace(tmp, path)
            return path
        except Exception:
            try:
                tmp = path.with_suffix('.tmp')
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
    return path if path.exists() else None


def _font(size: int):
    if size in _FONT_CACHE:
        return _FONT_CACHE[size]
    try:
        from PIL import ImageFont
        if _CJK_FONT_PATH.exists():
            font = ImageFont.truetype(str(_CJK_FONT_PATH), size)
        else:
            font = ImageFont.truetype('DejaVuSans.ttf', size)
    except Exception:
        try:
            from PIL import ImageFont
            font = ImageFont.load_default()
        except Exception:
            font = None
    _FONT_CACHE[size] = font
    return font


def _text_size(d, text: str, font, stroke_width: int = 0) -> tuple[int, int]:
    value = str(text or '')
    try:
        box = d.textbbox((0, 0), value, font=font, stroke_width=stroke_width)
        return box[2] - box[0], box[3] - box[1]
    except Exception:
        return len(value) * 12, 18


def _wrap_text_by_width(d, text: str, font, max_width: int, *, max_lines: int = 2, stroke_width: int = 1) -> list[str]:
    value = str(text or '').strip()
    if not value:
        return []
    lines: list[str] = []
    current = ''
    for ch in value:
        candidate = current + ch
        if current and _text_size(d, candidate, font, stroke_width=stroke_width)[0] > max_width:
            lines.append(current)
            current = ch
            if len(lines) >= max_lines:
                break
        else:
            current = candidate
    if len(lines) < max_lines and current:
        lines.append(current)
    if len(lines) == max_lines:
        source_len = sum(len(line) for line in lines)
        if source_len < len(value):
            last = lines[-1]
            while last and _text_size(d, last + '…', font, stroke_width=stroke_width)[0] > max_width:
                last = last[:-1]
            lines[-1] = (last + '…') if last else '…'
    return lines


def _draw_fit_text(
    d,
    xy: tuple[int, int],
    text: str,
    max_width: int,
    size: int,
    fill: tuple[int, int, int],
    stroke_fill: tuple[int, int, int],
    stroke_width: int = 1,
    min_size: int = 14,
) -> None:
    value = str(text or '')
    chosen = _font(size)
    for font_size in range(size, min_size - 1, -1):
        candidate = _font(font_size)
        w, _ = _text_size(d, value, candidate, stroke_width=stroke_width)
        if w <= max_width:
            chosen = candidate
            break
    else:
        while value and _text_size(d, value + '…', chosen, stroke_width=stroke_width)[0] > max_width:
            value = value[:-1]
        value = (value + '…') if value else '…'
    d.text(xy, value, font=chosen, fill=fill, stroke_width=stroke_width, stroke_fill=stroke_fill)


def _centered_text(d, xy: tuple[int, int], text: str, font, fill: tuple[int, int, int], stroke_fill: tuple[int, int, int] = (21, 28, 22)) -> None:
    x, y = xy
    value = str(text or '')
    w, h = _text_size(d, value, font, stroke_width=2)
    d.text((x - w // 2, y - h // 2), value, font=font, fill=fill, stroke_width=2, stroke_fill=stroke_fill)


def _draw_stardew_frame(d, box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    d.rectangle(box, fill=(126, 65, 18), outline=(90, 45, 12), width=2)
    d.rectangle((box[0] + 4, box[1] + 4, box[2] - 4, box[3] - 4), fill=(210, 122, 23), outline=(238, 164, 45), width=2)
    content = (box[0] + 12, box[1] + 10, box[2] - 12, box[3] - 10)
    d.rectangle(content, fill=(255, 221, 159), outline=(126, 65, 18), width=2)
    return content


def _load_shop_icon(path_text: str):
    if Image is None:
        return None
    path = Path(str(path_text or '').strip())
    if not path.is_absolute():
        path = _SERVICE_ROOT / path
    key = str(path)
    if key in _SHOP_ICON_CACHE:
        return _SHOP_ICON_CACHE[key]
    if not path.exists():
        return None
    try:
        icon = Image.open(path).convert('RGBA')
    except Exception:
        return None
    _SHOP_ICON_CACHE[key] = icon
    return icon


def _draw_shop_icon(img, d, icon_path: str, box: tuple[int, int, int, int]) -> None:
    icon = _load_shop_icon(icon_path)
    if icon is None:
        return
    tile = icon.copy()
    tile.thumbnail((box[2] - box[0] - 8, box[3] - box[1] - 8), Image.Resampling.LANCZOS)
    d.rounded_rectangle(box, radius=8, fill=(255, 221, 159), outline=(198, 112, 28), width=1)
    img.paste(tile, (box[0] + (box[2] - box[0] - tile.width) // 2, box[1] + (box[3] - box[1] - tile.height) // 2), tile)


def _farm_list_hash(title: str, subtitle: str, items: list[dict[str, Any]], footer: str, columns: int, min_canvas_height: int = 0) -> str:
    compact = []
    for item in items[:80]:
        compact.append({
            'section': str(item.get('section') or ''),
            'name': str(item.get('name') or ''),
            'meta': str(item.get('meta') or ''),
            'price': str(item.get('price') or ''),
            'desc': str(item.get('desc') or ''),
            'tag': str(item.get('tag') or ''),
            'owned': str(item.get('owned') or ''),
            'icon': str(item.get('icon') or ''),
        })
    payload = f'{LIST_TEMPLATE_VERSION}|{title}|{subtitle}|{footer}|{columns}|{int(min_canvas_height or 0)}|{compact}'
    return hashlib.sha1(payload.encode('utf-8')).hexdigest()[:16]


def render_farm_inventory_template(
    title: str,
    items: list[dict[str, Any]],
    *,
    subtitle: str = '',
    footer: str = '',
    columns: int = 2,
    min_canvas_height: int = 0,
) -> str:
    """Render a reusable Stardew-style large inventory/list panel for farm list commands.

    Intended future callers: 农场商店、农场作物、农场渔具、农场加工、农场委托.
    Each item accepts: section, name, meta, price, desc, tag, owned, icon.
    """
    if Image is None or ImageDraw is None:
        return ''
    clean_items = [item for item in items if isinstance(item, dict)]
    if not clean_items:
        return ''
    col_count = max(1, min(3, int(columns or 2)))
    title_text = str(title or '铁血农场').strip() or '铁血农场'
    subtitle_text = str(subtitle or '').strip()
    footer_text = str(footer or '').strip()
    min_canvas_h = max(0, int(min_canvas_height or 0))
    state_key = _farm_list_hash(title_text, subtitle_text, clean_items, footer_text, col_count, min_canvas_h)
    _OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = _OUT_DIR / f'farm_list_{state_key}.jpg'
    if out.exists():
        return str(out)

    margin = 6
    panel_w = 948
    gap = 12
    content_w = panel_w - 48
    card_w = (content_w - gap * (col_count - 1)) // col_count
    title_font = _font(30)
    sub_font = _font(16)
    section_font = _font(18)
    name_font = _font(18)
    small_font = _font(14)
    desc_font = _font(13)
    line_h = 19

    measure_img = Image.new('RGB', (960, 200), (0, 0, 0))
    measure = ImageDraw.Draw(measure_img)
    measured: list[dict[str, Any]] = []
    for raw in clean_items[:60]:
        has_icon = bool(str(raw.get('icon') or '').strip())
        icon_w = 56 if has_icon else 0
        text_w = card_w - 24 - icon_w
        desc_lines = _wrap_text_by_width(measure, str(raw.get('desc') or ''), desc_font, text_w, max_lines=2, stroke_width=0)
        name_lines = _wrap_text_by_width(measure, str(raw.get('name') or ''), name_font, max(80, text_w - 84), max_lines=1, stroke_width=0)
        card_h = max(82 if has_icon else 72, 48 + len(desc_lines) * line_h)
        measured.append({'item': raw, 'section': str(raw.get('section') or '').strip(), 'desc_lines': desc_lines, 'name_lines': name_lines, 'card_h': card_h, 'has_icon': has_icon})

    groups: list[tuple[str, list[dict[str, Any]]]] = []
    for card in measured:
        section = str(card['section'] or '')
        if not groups or groups[-1][0] != section:
            groups.append((section, [card]))
        else:
            groups[-1][1].append(card)

    rows_h = 0
    for section, cards in groups:
        if section:
            rows_h += 34
        for idx in range(0, len(cards), col_count):
            row_cards = cards[idx:idx + col_count]
            rows_h += max(int(card['card_h']) for card in row_cards) + gap
    footer_h = 34 if footer_text else 0
    header_h = 88 if subtitle_text else 62
    panel_h = max(220, header_h + rows_h + footer_h + 42, min_canvas_h - margin * 2)
    img_h = panel_h + margin * 2
    img = Image.new('RGB', (960, img_h), (210, 122, 23))
    d = ImageDraw.Draw(img)

    panel = (margin, margin, margin + panel_w, margin + panel_h)
    content = _draw_stardew_frame(d, panel)
    x0, y0, x1, _ = content
    d.text((x0 + 18, y0 + 14), title_text, font=title_font, fill=(67, 38, 20), stroke_width=1, stroke_fill=(255, 238, 190))
    if subtitle_text:
        d.text((x0 + 20, y0 + 52), subtitle_text, font=sub_font, fill=(130, 72, 38), stroke_width=1, stroke_fill=(255, 238, 190))
    y = y0 + header_h
    d.line((x0 + 14, y - 12, x1 - 14, y - 12), fill=(198, 112, 28), width=2)

    for section, cards in groups:
        if section:
            d.rounded_rectangle((x0 + 14, y, x0 + 170, y + 24), radius=6, fill=(126, 65, 18), outline=(90, 45, 12), width=1)
            d.text((x0 + 24, y + 1), section, font=section_font, fill=(255, 221, 159), stroke_width=1, stroke_fill=(67, 38, 20))
            y += 34
        for idx in range(0, len(cards), col_count):
            row_cards = cards[idx:idx + col_count]
            row_h = max(int(card['card_h']) for card in row_cards)
            for col, card in enumerate(row_cards):
                item = card['item']
                cx = x0 + 18 + col * (card_w + gap)
                cy = y
                card_box = (cx, cy, cx + card_w, cy + row_h)
                d.rounded_rectangle(card_box, radius=10, fill=(255, 235, 188), outline=(126, 65, 18), width=2)
                icon_path = str(item.get('icon') or '').strip()
                text_x = cx + 12
                text_w = card_w - 24
                if icon_path:
                    icon_box = (cx + 10, cy + 11, cx + 62, cy + 63)
                    _draw_shop_icon(img, d, icon_path, icon_box)
                    text_x = cx + 70
                    text_w = card_w - 82
                tag = str(item.get('tag') or '').strip()
                if tag:
                    tag_w = min(72, max(42, _text_size(d, tag, small_font, stroke_width=1)[0] + 16))
                    d.rounded_rectangle((card_box[2] - tag_w - 8, cy + 8, card_box[2] - 8, cy + 30), radius=6, fill=(210, 122, 23), outline=(126, 65, 18), width=1)
                    _draw_fit_text(d, (card_box[2] - tag_w, cy + 9), tag, tag_w - 8, 14, (255, 244, 207), (67, 38, 20), stroke_width=1, min_size=11)
                name = (card['name_lines'] or [str(item.get('name') or '')])[0]
                _draw_fit_text(d, (text_x, cy + 9), name, max(80, text_w - 80), 18, (67, 38, 20), (255, 238, 190), stroke_width=1, min_size=13)
                meta = str(item.get('meta') or '').strip()
                price = str(item.get('price') or '').strip()
                if meta or price:
                    _draw_fit_text(d, (text_x, cy + 33), '｜'.join(x for x in (meta, price) if x), max(80, text_w - 70), 14, (130, 72, 38), (255, 238, 190), stroke_width=1, min_size=11)
                owned = str(item.get('owned') or '').strip()
                if owned:
                    _draw_fit_text(d, (cx + card_w - 78, cy + 33), owned, 64, 14, (130, 37, 30), (255, 238, 190), stroke_width=1, min_size=11)
                for line_idx, line in enumerate(card['desc_lines']):
                    d.text((text_x, cy + 52 + line_idx * line_h), line, font=desc_font, fill=(86, 63, 45), stroke_width=1, stroke_fill=(255, 238, 190))
            y += row_h + gap

    if footer_text:
        footer_y = y + 6
        d.line((x0 + 14, footer_y, x1 - 14, footer_y), fill=(198, 112, 28), width=2)
        _draw_fit_text(d, (x0 + 20, footer_y + 10), footer_text, x1 - x0 - 40, 15, (130, 72, 38), (255, 238, 190), stroke_width=1, min_size=12)

    quality = 84
    while True:
        img.save(out, format='JPEG', quality=quality, optimize=True)
        try:
            if out.stat().st_size <= _MAX_BYTES or quality <= 58:
                break
        except Exception:
            break
        quality -= 8
    return str(out)


def _weather_icon_key(weather: str) -> str:
    name = str(weather or '').strip()
    return {
        '晴天': 'sunny',
        '小雨': 'light_rain',
        '暴雨': 'storm',
        '大风': 'wind',
        '丰收日': 'harvest',
        '寒潮': 'cold',
        '和风': 'breeze',
    }.get(name, 'sunny')


def _load_weather_effect(name: str):
    if Image is None:
        return None
    key = str(name or '').strip()
    if key in _WEATHER_EFFECT_CACHE:
        return _WEATHER_EFFECT_CACHE[key]
    path = _WEATHER_EFFECT_DIR / f'{key}.png'
    if not path.exists():
        return None
    try:
        effect = Image.open(path).convert('RGBA').resize((_W, _H), Image.Resampling.LANCZOS)
    except Exception:
        return None
    _WEATHER_EFFECT_CACHE[key] = effect
    return effect


def _load_weather_icon(weather: str):
    if Image is None:
        return None
    key = _weather_icon_key(weather)
    if key in _WEATHER_ICON_CACHE:
        return _WEATHER_ICON_CACHE[key]
    path = _WEATHER_ICON_DIR / f'{key}.png'
    if not path.exists():
        return None
    try:
        icon = Image.open(path).convert('RGBA')
    except Exception:
        return None
    _WEATHER_ICON_CACHE[key] = icon
    return icon


def _farm_tv_bg_signature() -> str:
    try:
        st = _FARM_TV_BG_PATH.stat()
        return f'{int(st.st_size)}:{int(st.st_mtime)}'
    except Exception:
        return 'missing'


def _load_farm_tv_background():
    if Image is None:
        return None
    if _FARM_TV_BG_PATH.exists():
        try:
            return Image.open(_FARM_TV_BG_PATH).convert('RGB').resize((_W, _H), Image.Resampling.NEAREST)
        except Exception:
            pass
    img = Image.new('RGB', (_W, _H), (82, 45, 24))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, _W - 1, _H - 1), fill=(95, 52, 28), outline=(34, 22, 16), width=8)
    d.rectangle((54, 38, 906, 458), fill=(38, 28, 24), outline=(232, 166, 72), width=6)
    d.rectangle(_FARM_TV_SCREEN_BOX, fill=(32, 63, 72), outline=(101, 154, 146), width=4)
    return img


def _draw_tv_line_panel(d, box: tuple[int, int, int, int], *, fill: tuple[int, int, int], outline: tuple[int, int, int]) -> None:
    x0, y0, x1, y1 = box
    d.rectangle(box, fill=outline)
    d.rectangle((x0 + 3, y0 + 3, x1 - 3, y1 - 3), fill=fill)
    d.line((x0 + 3, y0 + 3, x1 - 3, y0 + 3), fill=(137, 210, 193), width=1)


def _draw_weather_icon_on_tv(img, weather: str, box: tuple[int, int, int, int]) -> None:
    icon = _load_weather_icon(weather)
    if icon is None:
        return
    tile = icon.copy()
    tile.thumbnail((box[2] - box[0], box[3] - box[1]), Image.Resampling.NEAREST)
    img.paste(tile, (box[0] + (box[2] - box[0] - tile.width) // 2, box[1] + (box[3] - box[1] - tile.height) // 2), tile)


def _draw_pixel_tv_host(img, box: tuple[int, int, int, int]) -> None:
    if Image is None or ImageDraw is None:
        return
    x0, y0, x1, y1 = box
    low = Image.new('RGBA', (108, 148), (0, 0, 0, 0))
    d = ImageDraw.Draw(low)
    # studio glow
    d.rectangle((0, 0, 107, 147), fill=(38, 65, 92, 255))
    d.rectangle((0, 92, 107, 147), fill=(54, 38, 54, 255))
    d.rectangle((8, 8, 100, 30), fill=(71, 103, 132, 255))
    d.rectangle((12, 12, 96, 14), fill=(124, 177, 179, 255))
    # hair silhouette
    d.rectangle((34, 20, 78, 72), fill=(75, 39, 28, 255))
    d.rectangle((27, 34, 85, 88), fill=(75, 39, 28, 255))
    d.rectangle((24, 52, 35, 98), fill=(63, 31, 24, 255))
    d.rectangle((76, 50, 88, 98), fill=(63, 31, 24, 255))
    d.rectangle((39, 15, 73, 28), fill=(110, 58, 33, 255))
    d.rectangle((32, 28, 80, 37), fill=(112, 60, 35, 255))
    # face/neck
    skin = (238, 177, 128, 255)
    shade = (204, 128, 91, 255)
    d.rectangle((38, 30, 74, 68), fill=skin)
    d.rectangle((44, 68, 68, 80), fill=skin)
    d.rectangle((38, 62, 74, 68), fill=shade)
    # bangs
    d.rectangle((34, 28, 50, 39), fill=(89, 43, 28, 255))
    d.rectangle((60, 27, 77, 38), fill=(89, 43, 28, 255))
    d.rectangle((48, 23, 63, 34), fill=(122, 66, 38, 255))
    # eyes, blush, smile
    d.rectangle((45, 47, 49, 51), fill=(36, 38, 48, 255))
    d.rectangle((63, 47, 67, 51), fill=(36, 38, 48, 255))
    d.rectangle((39, 55, 46, 58), fill=(232, 128, 128, 180))
    d.rectangle((66, 55, 73, 58), fill=(232, 128, 128, 180))
    d.rectangle((53, 59, 60, 61), fill=(142, 62, 64, 255))
    # earrings
    d.rectangle((34, 53, 37, 58), fill=(242, 204, 82, 255))
    d.rectangle((75, 53, 78, 58), fill=(242, 204, 82, 255))
    # outfit and arms
    d.rectangle((30, 80, 82, 126), fill=(56, 127, 150, 255))
    d.rectangle((40, 80, 72, 93), fill=(238, 222, 175, 255))
    d.rectangle((48, 82, 64, 97), fill=(207, 74, 83, 255))
    d.rectangle((19, 87, 31, 122), fill=skin)
    d.rectangle((82, 87, 94, 122), fill=skin)
    # desk/microphone
    d.rectangle((10, 118, 98, 147), fill=(131, 75, 38, 255))
    d.rectangle((10, 118, 98, 122), fill=(232, 156, 69, 255))
    d.rectangle((53, 101, 57, 121), fill=(24, 30, 34, 255))
    d.rectangle((49, 96, 61, 104), fill=(44, 52, 58, 255))
    d.rectangle((52, 98, 58, 102), fill=(118, 196, 193, 255))
    scale = max(1, min((x1 - x0) // low.width, (y1 - y0) // low.height))
    sprite = low.resize((low.width * scale, low.height * scale), Image.Resampling.NEAREST)
    img.paste(sprite, (x0 + (x1 - x0 - sprite.width) // 2, y0 + (y1 - y0 - sprite.height) // 2), sprite)


def _farm_tv_hash(weather_rows: list[dict[str, str]], headline: str, host_lines: list[str], footer: str) -> str:
    payload = f'farm_tv_v1|{RENDER_VERSION}|{_farm_tv_bg_signature()}|{headline}|{weather_rows}|{host_lines}|{footer}'
    return hashlib.sha1(payload.encode('utf-8')).hexdigest()[:16]


def render_farm_tv_image(weather_rows: list[dict[str, str]], *, headline: str = '铁血农场电视', host_lines: list[str] | None = None, footer: str = '') -> str:
    if Image is None or ImageDraw is None:
        return ''
    clean_rows = [row for row in weather_rows[:3] if isinstance(row, dict)]
    if not clean_rows:
        return ''
    title_text = str(headline or '铁血农场电视').strip() or '铁血农场电视'
    host_text = [str(line or '').strip() for line in (host_lines or []) if str(line or '').strip()]
    footer_text = str(footer or '').strip()
    state_key = _farm_tv_hash(clean_rows, title_text, host_text, footer_text)
    _OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = _OUT_DIR / f'farm_tv_{state_key}.jpg'
    if out.exists():
        return str(out)
    img = _load_farm_tv_background()
    if img is None:
        return ''
    d = ImageDraw.Draw(img)
    sx0, sy0, sx1, sy1 = _FARM_TV_SCREEN_BOX
    content = (sx0 + 22, sy0 + 16, sx1 - 22, sy1 - 18)
    # glass tint and inner broadcast title bar
    d.rectangle(content, fill=(23, 49, 58))
    for y in range(content[1] + 4, content[3], 8):
        d.line((content[0] + 2, y, content[2] - 2, y), fill=(19, 43, 52), width=1)
    title_font = _font(25)
    sub_font = _font(14)
    d.rectangle((content[0], content[1], content[2], content[1] + 42), fill=(31, 70, 79), outline=(103, 170, 157), width=2)
    d.text((content[0] + 18, content[1] + 7), title_text, font=title_font, fill=(255, 230, 150), stroke_width=2, stroke_fill=(14, 29, 36))
    d.text((content[2] - 188, content[1] + 14), 'LIVE  后勤频道', font=sub_font, fill=(176, 235, 217), stroke_width=1, stroke_fill=(14, 29, 36))

    left = (content[0] + 14, content[1] + 72, content[0] + 430, content[3] - 38)
    right = (content[0] + 452, content[1] + 72, content[2] - 14, content[3] - 38)
    d.text((left[0], left[1] - 25), '三日天气预报', font=_font(18), fill=(196, 238, 207), stroke_width=1, stroke_fill=(11, 27, 34))
    card_h = (left[3] - left[1] - 16) // 3
    for idx, row in enumerate(clean_rows[:3]):
        y = left[1] + idx * (card_h + 8)
        box = (left[0], y, left[2], y + card_h)
        fill = (255, 238, 190) if idx == 0 else (229, 218, 174)
        _draw_tv_line_panel(d, box, fill=fill, outline=(116, 178, 154))
        label = str(row.get('label') or '')
        date = str(row.get('date') or '')
        weather = str(row.get('weather') or '')
        desc = str(row.get('desc') or '')
        bonus = str(row.get('bonus') or '')
        festival = str(row.get('festival') or '')
        icon_box = (box[0] + 12, box[1] + 15, box[0] + 62, box[1] + 65)
        _draw_weather_icon_on_tv(img, weather, icon_box)
        d.text((box[0] + 74, box[1] + 10), f'{label} {date}', font=_font(18), fill=(54, 42, 34), stroke_width=1, stroke_fill=(255, 248, 212))
        d.text((box[0] + 74, box[1] + 35), f'{weather}｜{bonus}', font=_font(16), fill=(91, 55, 35), stroke_width=1, stroke_fill=(255, 248, 212))
        small = _font(13)
        desc_line = '｜'.join(x for x in (desc, festival) if x)
        for line_idx, line in enumerate(_wrap_text_by_width(d, desc_line, small, box[2] - box[0] - 86, max_lines=2, stroke_width=0)):
            d.text((box[0] + 74, box[1] + 58 + line_idx * 16), line, font=small, fill=(67, 67, 53))

    _draw_tv_line_panel(d, right, fill=(27, 48, 71), outline=(116, 178, 154))
    d.text((right[0] + 14, right[1] + 10), '主持人播报', font=_font(18), fill=(255, 230, 150), stroke_width=2, stroke_fill=(13, 24, 35))
    studio = (right[0] + 18, right[1] + 38, right[2] - 18, right[1] + 198)
    d.rectangle(studio, fill=(41, 75, 105), outline=(116, 178, 154), width=2)
    d.rectangle((studio[0] + 8, studio[1] + 10, studio[2] - 8, studio[1] + 28), fill=(70, 108, 139))
    d.line((studio[0] + 8, studio[1] + 18, studio[2] - 8, studio[1] + 18), fill=(138, 212, 196), width=2)
    _draw_pixel_tv_host(img, (studio[0] + 78, studio[1] + 12, studio[2] - 76, studio[3] - 4))

    caption = (right[0] + 18, right[1] + 210, right[2] - 18, right[3] - 18)
    d.rectangle(caption, fill=(242, 223, 177), outline=(141, 92, 52), width=2)
    y = caption[1] + 10
    for line in host_text[:4]:
        for wrapped in _wrap_text_by_width(d, line, _font(15), caption[2] - caption[0] - 20, max_lines=2, stroke_width=0):
            d.text((caption[0] + 10, y), wrapped, font=_font(15), fill=(54, 42, 34), stroke_width=1, stroke_fill=(255, 247, 210))
            y += 19
            if y > caption[3] - 20:
                break
        if y > caption[3] - 20:
            break

    if footer_text:
        foot_box = (content[0] + 14, content[3] - 30, content[2] - 14, content[3] - 6)
        d.rectangle(foot_box, fill=(14, 30, 37), outline=(69, 122, 118), width=1)
        _draw_fit_text(d, (foot_box[0] + 10, foot_box[1] + 4), footer_text, foot_box[2] - foot_box[0] - 20, 14, (176, 235, 217), (8, 20, 25), stroke_width=1, min_size=11)

    # Subtle glass shine over dynamic content.
    overlay = Image.new('RGBA', (_W, _H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.polygon([(sx0 + 18, sy0 + 8), (sx0 + 250, sy0 + 8), (sx0 + 92, sy1 - 20), (sx0 + 20, sy1 - 20)], fill=(255, 255, 255, 20))
    img = Image.alpha_composite(img.convert('RGBA'), overlay).convert('RGB')
    quality = 88
    while True:
        img.save(out, format='JPEG', quality=quality, optimize=True)
        try:
            if out.stat().st_size <= _MAX_BYTES or quality <= 60:
                break
        except Exception:
            break
        quality -= 8
    return str(out)


def _load_crop_sprite(crop_name: str, stage: str):
    if Image is None:
        return None
    slug = _CROP_SLUGS.get(str(crop_name or '').strip())
    key = (slug or '', str(stage or 'grow'))
    if not slug:
        return None
    if key in _SPRITE_CACHE:
        return _SPRITE_CACHE[key]
    path = _CROP_SPRITE_DIR / f'{slug}_{stage}.png'
    if not path.exists():
        return None
    try:
        sprite = Image.open(path).convert('RGBA')
    except Exception:
        return None
    _SPRITE_CACHE[key] = sprite
    return sprite



def _load_scenery_sprite(name: str):
    if Image is None:
        return None
    key = str(name or '').strip()
    if key in _SCENERY_CACHE:
        return _SCENERY_CACHE[key]
    path = _SCENERY_DIR / f'{key}.png'
    if not path.exists():
        return None
    try:
        sprite = Image.open(path).convert('RGBA')
    except Exception:
        return None
    _SCENERY_CACHE[key] = sprite
    return sprite


def _draw_scarecrows(img, count: int = 0) -> None:
    sprite = _load_scenery_sprite('scarecrow_pixel')
    if sprite is None:
        return
    # Four perimeter empty-ground spots around the field grid; bottom pair moves to lower side gaps.
    positions = ((190, 292), (770, 292), (130, 456), (830, 456))
    for x, y in positions[:max(0, min(4, int(count or 0)))]:
        tile = sprite.copy()
        tile.thumbnail((58, 78), Image.Resampling.LANCZOS)
        img.paste(tile, (int(x - tile.width / 2), int(y - tile.height)), tile)


def _draw_locked_field_signs(img, purchased_slots: set[int]) -> None:
    sprite = _load_scenery_sprite('locked_field_sign')
    if sprite is None:
        return
    for slot in range(1, 7):
        if slot in purchased_slots:
            continue
        fx, fy = _SLOT_FRAC[slot]
        cx, cy = int(_W * fx), int(_H * fy)
        tile = sprite.copy()
        tile.thumbnail((42, 60), Image.Resampling.LANCZOS)
        img.paste(tile, (int(cx - tile.width / 2), int(cy - tile.height + 16)), tile)


def _normalise_terrain(value: str) -> str:
    text = str(value or '').strip().lower()
    return text if text in _ENV_BG_DIRS else 'valley'


def _current_time_period() -> str:
    hour = int(beijing_now().hour)
    if 5 <= hour < 11:
        return 'morning'
    if 11 <= hour < 17:
        return 'noon'
    if 17 <= hour < 21:
        return 'evening'
    return 'night'


def _normalise_time_period(value: str) -> str:
    text = str(value or '').strip().lower()
    return text if text in _TIME_PERIODS else _current_time_period()


def _terrain_v3_bg_candidates(terrain_key: str, level: int, weather: str, period: str) -> list[Path]:
    if terrain_key in {'river', 'plains'} and int(level or 1) != 1:
        return []
    env_dir = _TERRAIN_V3_BG_DIRS.get(terrain_key)
    terrain_label = _TERRAIN_V3_LABELS.get(terrain_key, '')
    if not env_dir or not terrain_label:
        return []
    label = '阴天' if str(weather or '').strip() in _TERRAIN_V3_CLOUDY_WEATHERS else _TERRAIN_V3_PERIOD_LABELS.get(period, '中午')
    candidates = [
        env_dir / f'lv{level}{terrain_label}农场{label}.png',
        env_dir / f'lv{level}{terrain_label}农场中午.png',
    ]
    if terrain_key == 'valley':
        candidates.append(env_dir / 'lv1山谷农场中午.png')
    return candidates


def _stage_bg_path(house_level: int, weather: str = '', terrain: str = 'valley', time_period: str = '') -> Path:
    level = max(1, min(5, int(house_level or 1)))
    terrain_key = _normalise_terrain(terrain)
    period = _normalise_time_period(time_period)
    if terrain_key in _ENV_BG_DIRS:
        env_dir = _ENV_BG_DIRS[terrain_key]
        candidates = [
            *_terrain_v3_bg_candidates(terrain_key, level, weather, period),
            env_dir / f'house_stage_{level}_{period}.jpg',
            env_dir / f'house_stage_{level}_noon.jpg',
            env_dir / f'house_stage_{level}.jpg',
        ]
        for candidate in candidates:
            if candidate.exists():
                return candidate
    table = _HOUSE_STAGE_BG
    path = table.get(level) or table[1]
    if path.exists():
        return path
    fallback = _HOUSE_STAGE_BG.get(level) or _HOUSE_STAGE_BG[1]
    return fallback if fallback.exists() else _FALLBACK_BG_PATH


def farm_selection_background_paths() -> dict[str, Path]:
    return {
        'valley': _stage_bg_path(1, '', 'valley', 'noon'),
        'river': _stage_bg_path(1, '', 'river', 'noon'),
        'plains': _stage_bg_path(1, '', 'plains', 'noon'),
    }


def fishing_scene_background_path(scene: str, weather: str = '', time_period: str = '') -> Path:
    scene_key = str(scene or '').strip().lower()
    period = _normalise_time_period(time_period)
    candidates: list[Path] = [
        _FISHING_SPOT_BG_DIR / f'{scene_key}_{period}.png',
        _FISHING_SPOT_BG_DIR / f'{scene_key}_noon.png',
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    terrain = _FISHING_SCENE_TERRAINS.get(scene_key, 'valley')
    return _stage_bg_path(1, weather, terrain, time_period)


def fishing_scene_background_paths(scene: str) -> dict[str, Path]:
    return {
        'morning': fishing_scene_background_path(scene, '', 'morning'),
        'noon': fishing_scene_background_path(scene, '', 'noon'),
        'evening': fishing_scene_background_path(scene, '', 'evening'),
        'rainy': fishing_scene_background_path(scene, '小雨', 'noon'),
    }


def _state_hash(user_id: str, weather: str, energy: int, coins: int, fields: list[dict[str, Any]], status_lines: list[str] | None = None, house_level: int = 1, weather_desc: str = '', terrain: str = 'valley', time_period: str = '', scarecrow_count: int = 0) -> str:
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
        bg_path = _stage_bg_path(house_level, weather, terrain, time_period)
        if bg_path.exists():
            st = bg_path.stat()
            bg_sig = f'{int(st.st_size)}:{int(st.st_mtime)}'
    except Exception:
        bg_sig = ''
    lines_sig = '|'.join((status_lines or [])[:10])
    minute_bucket = int(beijing_now().timestamp() // 300)
    terrain_key = _normalise_terrain(terrain)
    period = _normalise_time_period(time_period)
    payload = f'{RENDER_VERSION}|bucket:{minute_bucket}|terrain:{terrain_key}|period:{period}|house:{house_level}|scarecrow:{max(0, min(4, int(scarecrow_count or 0)))}|{bg_sig}|{user_id}|{weather}|{weather_desc}|{energy}|{coins}|{rows}|{lines_sig}'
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


def _apply_weather_mood_effects(img, weather: str) -> None:
    name = str(weather or '').strip()
    if name == '暴雨':
        overlay = Image.new('RGBA', (_W, _H), (32, 55, 86, 72))
        img.paste(Image.alpha_composite(img.convert('RGBA'), overlay).convert('RGB'))
        rain = _load_weather_effect('storm_rain_overlay')
        if rain is not None:
            composed = Image.alpha_composite(img.convert('RGBA'), rain)
            img.paste(composed.convert('RGB'))
    elif name == '小雨':
        overlay = Image.new('RGBA', (_W, _H), (50, 68, 86, 34))
        img.paste(Image.alpha_composite(img.convert('RGBA'), overlay).convert('RGB'))
        rain = _load_weather_effect('storm_rain_overlay')
        if rain is not None:
            light = rain.copy()
            alpha = light.getchannel('A').point(lambda value: int(value * 0.35))
            light.putalpha(alpha)
            img.paste(Image.alpha_composite(img.convert('RGBA'), light).convert('RGB'))
    elif name in {'阴天', '多云'}:
        overlay = Image.new('RGBA', (_W, _H), (66, 74, 84, 48))
        img.paste(Image.alpha_composite(img.convert('RGBA'), overlay).convert('RGB'))
    elif name == '寒潮':
        overlay = Image.new('RGBA', (_W, _H), (165, 215, 255, 38))
        img.paste(Image.alpha_composite(img.convert('RGBA'), overlay).convert('RGB'))


def _weather_panel_layout(d, weather: str, desc: str) -> dict[str, Any]:
    name = str(weather or '').strip()
    desc_text = str(desc or '').strip()
    font_title = _font(22)
    font_desc = _font(13)
    title_text = f'天气：{name}'
    title_w, title_h = _text_size(d, title_text, font_title, stroke_width=2)
    max_text_w = 360
    min_text_w = max(150, min(max_text_w, title_w))
    text_w = min_text_w
    desc_lines: list[str] = []
    for candidate_w in (min_text_w, 220, 280, 320, max_text_w):
        candidate_w = max(min_text_w, min(max_text_w, int(candidate_w)))
        desc_lines = _wrap_text_by_width(d, desc_text, font_desc, candidate_w, max_lines=3, stroke_width=1)
        widest_desc = max((_text_size(d, line, font_desc, stroke_width=1)[0] for line in desc_lines), default=0)
        text_w = max(title_w, widest_desc, candidate_w if desc_text else min_text_w)
        if widest_desc <= candidate_w:
            break
    text_w = min(max_text_w, max(min_text_w, text_w))
    desc_lines = _wrap_text_by_width(d, desc_text, font_desc, text_w, max_lines=3, stroke_width=1)
    desc_h = 16
    panel_w = min(_W - 36, max(270, 66 + text_w + 36))
    panel_h = max(68, 8 + 7 + title_h + (8 if desc_lines else 0) + len(desc_lines) * desc_h + 8 + 8)
    panel = (18, 14, 18 + panel_w, 14 + panel_h)
    inner = (panel[0] + 8, panel[1] + 8, panel[2] - 8, panel[3] - 8)
    text_x = inner[0] + 66
    text_max_w = max(120, inner[2] - text_x - 12)
    desc_lines = _wrap_text_by_width(d, desc_text, font_desc, text_max_w, max_lines=3, stroke_width=1)
    return {
        'name': name,
        'title': title_text,
        'panel': panel,
        'inner': inner,
        'text_x': text_x,
        'text_max_w': text_max_w,
        'desc_lines': desc_lines,
        'title_font': font_title,
        'desc_font': font_desc,
        'desc_line_h': desc_h,
    }


def _draw_weather_panel(img, d, weather: str, desc: str) -> None:
    layout = _weather_panel_layout(d, weather, desc)
    name = layout['name']
    panel = layout['panel']
    inner = layout['inner']
    d.rounded_rectangle(panel, radius=18, fill=(25, 34, 35), outline=(225, 204, 137), width=2)
    inner = (panel[0] + 8, panel[1] + 8, panel[2] - 8, panel[3] - 8)
    d.rounded_rectangle(inner, radius=13, fill=(39, 51, 47), outline=(98, 125, 100), width=1)
    icon = _load_weather_icon(name)
    if icon is not None:
        tile = icon.copy()
        tile.thumbnail((42, 42), Image.Resampling.LANCZOS)
        img.paste(tile, (inner[0] + 12, inner[1] + (inner[3] - inner[1] - tile.height) // 2), tile)
    text_x = int(layout['text_x'])
    text_max_w = int(layout['text_max_w'])
    desc_lines = list(layout['desc_lines'])
    _draw_fit_text(d, (text_x, inner[1] + 7), str(layout['title']), text_max_w, 22, (244, 235, 199), (21, 28, 22), stroke_width=2, min_size=16)
    desc_y = inner[1] + 40
    desc_line_h = int(layout['desc_line_h'])
    for idx, line in enumerate(desc_lines):
        _draw_fit_text(d, (text_x, desc_y + idx * desc_line_h), line, text_max_w, 13, (220, 230, 212), (21, 28, 22), stroke_width=1, min_size=10)



def _draw_stardew_text_panel(d, box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    d.rectangle(box, fill=(126, 65, 18), outline=(90, 45, 12), width=2)
    d.rectangle((box[0] + 4, box[1] + 4, box[2] - 4, box[3] - 4), fill=(210, 122, 23), outline=(238, 164, 45), width=2)
    content = (box[0] + 12, box[1] + 10, box[2] - 12, box[3] - 10)
    d.rectangle(content, fill=(255, 221, 159), outline=(126, 65, 18), width=2)
    return content


def _draw_line_panel(d, box: tuple[int, int, int, int], lines: list[str], *, font_size: int = 16, max_lines: int = 7) -> None:
    # Equipment/status side panels reuse the energy-bar HUD style: dark rounded frame,
    # compact inner panel, adaptive size from wrapped content.
    font = _font(font_size)
    line_h = font_size + 7
    max_w = max(120, box[2] - box[0] - 48)
    wrapped: list[str] = []
    for raw in [str(x).strip() for x in lines if str(x).strip()]:
        for part in [x.strip() for x in raw.splitlines() if x.strip()]:
            remaining = max_lines - len(wrapped)
            if remaining <= 0:
                break
            wrapped.extend(_wrap_text_by_width(d, part, font, max_w, max_lines=remaining, stroke_width=1))
    if not wrapped:
        return
    widest = max((_text_size(d, line, font, stroke_width=1)[0] for line in wrapped[:max_lines]), default=0)
    panel_w = min(box[2] - box[0], max(210, widest + 48))
    panel_h = min(box[3] - box[1], max(62, 28 + min(len(wrapped), max_lines) * line_h))
    x1 = box[2]
    y0 = box[1]
    panel = (x1 - panel_w, y0, x1, y0 + panel_h)
    d.rounded_rectangle(panel, radius=18, fill=(25, 34, 35), outline=(225, 204, 137), width=2)
    inner = (panel[0] + 8, panel[1] + 8, panel[2] - 8, panel[3] - 8)
    d.rounded_rectangle(inner, radius=13, fill=(39, 51, 47), outline=(98, 125, 100), width=1)
    text_x = inner[0] + 12
    text_y = inner[1] + 9
    text_w = max(80, inner[2] - text_x - 10)
    for idx, line in enumerate(wrapped[:max_lines]):
        color = (244, 235, 199) if idx == 0 else (220, 230, 212)
        _draw_fit_text(d, (text_x, text_y + idx * line_h), line, text_w, font_size, color, (21, 28, 22), stroke_width=1, min_size=11)


def _draw_center_text_panel(d, lines: list[str]) -> None:
    raw_lines = [str(x).strip() for x in (lines or []) if str(x).strip()]
    if not raw_lines:
        return
    title_font = _font(22)
    body_font = _font(17)
    max_text_w = 390
    wrapped: list[tuple[str, bool]] = []
    for idx, raw in enumerate(raw_lines[:6]):
        font = title_font if idx == 0 else body_font
        max_lines = 1 if idx == 0 else max(1, 6 - len(wrapped))
        for line in _wrap_text_by_width(d, raw, font, max_text_w, max_lines=max_lines, stroke_width=1):
            wrapped.append((line, idx == 0))
        if len(wrapped) >= 6:
            break
    if not wrapped:
        return
    widest = max((_text_size(d, line, title_font if is_title else body_font, stroke_width=1)[0] for line, is_title in wrapped), default=0)
    panel_w = max(330, min(470, widest + 76))
    line_h = 28
    panel_h = max(96, 38 + len(wrapped) * line_h)
    x0 = (_W - panel_w) // 2
    y0 = (_H - panel_h) // 2 - 4
    content = _draw_stardew_text_panel(d, (x0, y0, x0 + panel_w, y0 + panel_h))
    text_x = content[0] + 18
    text_w = max(120, content[2] - text_x - 18)
    y = content[1] + 14
    for line, is_title in wrapped:
        font_size = 21 if is_title else 17
        fill = (67, 38, 20) if is_title else (92, 52, 28)
        _draw_fit_text(d, (text_x, y), line, text_w, font_size, fill, (255, 238, 190), stroke_width=1, min_size=12)
        y += line_h


def _draw_center_item_panel(img, d, panel: dict[str, Any]) -> None:
    if not isinstance(panel, dict) or not panel:
        return
    title = str(panel.get('title') or '').strip()
    subtitle = str(panel.get('subtitle') or '').strip()
    lines = [str(x).strip() for x in (panel.get('lines') or []) if str(x).strip()]
    icon_path = Path(str(panel.get('icon_path') or '')) if str(panel.get('icon_path') or '').strip() else None
    title_font = _font(20)
    sub_font = _font(15)
    line_font = _font(15)
    raw_texts = [title, subtitle] + lines[:2]
    widest = max((_text_size(d, text, title_font if idx == 0 else sub_font, stroke_width=1)[0] for idx, text in enumerate(raw_texts) if text), default=120)
    panel_w = max(218, min(330, widest + 52))
    icon_h = 94 if icon_path and icon_path.exists() else 72
    text_rows = (1 if title else 0) + (1 if subtitle else 0) + min(2, len(lines))
    panel_h = max(178, min(278, 44 + icon_h + text_rows * 24))
    box = ((_W - panel_w) // 2, 156, (_W + panel_w) // 2, 156 + panel_h)
    content = _draw_stardew_text_panel(d, box)
    icon_box = (content[0] + (content[2] - content[0] - 104) // 2, content[1] + 14, content[0] + (content[2] - content[0] + 104) // 2, content[1] + 14 + icon_h)
    if icon_path and icon_path.exists():
        try:
            icon = Image.open(icon_path).convert('RGBA')
            icon.thumbnail((96, max(70, icon_h - 6)), Image.Resampling.LANCZOS)
            img.paste(icon, (icon_box[0] + (icon_box[2] - icon_box[0] - icon.width) // 2, icon_box[1] + (icon_box[3] - icon_box[1] - icon.height) // 2), icon)
        except Exception:
            d.rounded_rectangle(icon_box, radius=12, fill=(255, 235, 188), outline=(126, 65, 18), width=2)
    else:
        d.rounded_rectangle(icon_box, radius=12, fill=(255, 235, 188), outline=(126, 65, 18), width=2)
    max_w = max(80, content[2] - content[0] - 20)
    y = icon_box[3] + 8
    if title:
        _draw_fit_text(d, (content[0] + 10, y), title, max_w, 20, (67, 38, 20), (255, 238, 190), stroke_width=1, min_size=13)
        y += 26
    if subtitle:
        _draw_fit_text(d, (content[0] + 10, y), subtitle, max_w, 15, (130, 37, 30), (255, 238, 190), stroke_width=1, min_size=10)
        y += 22
    for line in lines[:2]:
        _draw_fit_text(d, (content[0] + 10, y), line, max_w, 15, (67, 38, 20), (255, 238, 190), stroke_width=1, min_size=10)
        y += 20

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
    weather_desc: str = '',
    energy_recover_text: str = '',
    terrain: str = 'valley',
    time_period: str = '',
    game_info_lines: list[str] | None = None,
    scarecrow_count: int = 0,
    player_status_text: str = '',
    achievement_title: str = '',
    background_path: str = '',
    draw_fields: bool = True,
    npc_portrait_path: str = '',
    right_info_lines: list[str] | None = None,
    center_item_panel: dict[str, Any] | None = None,
    center_text_lines: list[str] | None = None,
) -> str:
    if Image is None or ImageDraw is None:
        return ''
    uid = str(user_id or '').strip()
    if not uid:
        return ''

    terrain_key = _normalise_terrain(terrain)
    period = _normalise_time_period(time_period)
    status_for_hash = list(status_lines or []) + [str(user_name or ''), str(energy_recover_text or ''), str(player_status_text or ''), str(achievement_title or ''), str(background_path or ''), str(draw_fields), str(npc_portrait_path or ''), str(right_info_lines or []), str(center_item_panel or {}), str(center_text_lines or [])] + [str(line or '') for line in (game_info_lines or [])[:8]]
    scarecrows = max(0, min(4, int(scarecrow_count or 0)))
    state_key = _state_hash(uid, weather, int(energy), int(farm_coins), fields, status_for_hash, house_level, weather_desc, terrain_key, period, scarecrows)
    _OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = _OUT_DIR / f'{uid}_{state_key}.jpg'
    if out.exists():
        return str(out)

    override_bg = Path(str(background_path or '')) if str(background_path or '').strip() else None
    bg_path = override_bg if override_bg and override_bg.exists() else _stage_bg_path(house_level, weather, terrain_key, period)
    if bg_path.exists():
        img = Image.open(bg_path).convert('RGB').resize((_W, _H))
    else:
        img = Image.new('RGB', (_W, _H), (95, 170, 110))
    d = ImageDraw.Draw(img)

    # 作物、未购买农田标识与稻草人先作为场景物件绘制；阴天/雨天滤镜随后覆盖它们，HUD 最后绘制。
    # 作物状态图层：种子/成长期/成熟期；作物名与剩余时间全部进入图中。
    if draw_fields:
        purchased_slots = {int(x.get('slot', 0) or 0) for x in fields if int(x.get('slot', 0) or 0) > 0}
        _draw_locked_field_signs(img, purchased_slots)
    crop_font = _font(19)
    time_font = _font(18)
    sprite_size = int(_H * 0.10)
    for slot in (range(1, 7) if draw_fields else []):
        fx, fy = _SLOT_FRAC[slot]
        cx, cy = int(_W * fx), int(_H * fy)
        f = next((x for x in fields if int(x.get('slot', 0) or 0) == slot), None)
        crop = str((f or {}).get('crop') or '').strip()
        if not crop:
            continue
        stage = _crop_stage(f or {})
        sprite = _load_crop_sprite(crop, stage)
        if sprite is not None:
            tile = sprite.copy()
            tile.thumbnail((sprite_size, sprite_size), Image.Resampling.LANCZOS)
            img.paste(tile, (cx - tile.width // 2, cy - tile.height // 2), tile)
        remain = _remaining_text(str((f or {}).get('ready_at') or ''))
        label_y = cy + sprite_size // 2 + 14
        label_w = 96
        label_h = 48
        tx0, ty0, tx1, ty1 = cx - label_w // 2, label_y, cx + label_w // 2, label_y + label_h
        d.rounded_rectangle((tx0, ty0, tx1, ty1), radius=4, fill=(28, 35, 30), outline=(225, 204, 137), width=2)
        _centered_text(d, (cx, ty0 + 15), crop[:5], crop_font, (244, 235, 199))
        if remain:
            _centered_text(d, (cx, ty0 + 36), remain[:8], time_font, (203, 235, 178))

    if draw_fields:
        _draw_scarecrows(img, scarecrows)
    _apply_weather_mood_effects(img, str(weather))
    d = ImageDraw.Draw(img)
    npc_path = Path(str(npc_portrait_path or '')) if str(npc_portrait_path or '').strip() else None
    if npc_path and npc_path.exists():
        try:
            portrait = Image.open(npc_path).convert('RGBA')
            portrait.thumbnail((176, 220), Image.Resampling.LANCZOS)
            px = 28
            py = max(92, _H - portrait.height - 118)
            shadow = Image.new('RGBA', (portrait.width + 18, portrait.height + 18), (0, 0, 0, 0))
            sd = ImageDraw.Draw(shadow)
            sd.ellipse((8, portrait.height - 4, portrait.width + 10, portrait.height + 14), fill=(0, 0, 0, 70))
            img.paste(shadow, (px - 8, py - 4), shadow)
            img.paste(portrait, (px, py), portrait)
        except Exception:
            pass
    _draw_weather_panel(img, d, str(weather), str(weather_desc))

    info_font = _font(18)
    player_font = _font(20)
    coin_font = _font(18)
    player_text = str(user_name or '农场主')
    achievement = str(achievement_title or '').strip()
    if achievement and achievement not in player_text:
        player_text = f'{player_text}｜{achievement}'
    coin_text = f'农场币：{farm_coins}'
    status_text = str(player_status_text or '').strip()
    coin_status_text = f'{coin_text}｜{status_text}' if status_text else coin_text
    player_w, _player_h = _text_size(d, player_text, player_font, stroke_width=1)
    coin_status_w, _coin_status_h = _text_size(d, coin_status_text, coin_font, stroke_width=1)
    avatar_size = 58
    right_margin = 18
    hud_right = _W - right_margin
    text_content_w = max(player_w, coin_status_w) + 22
    player_panel_w = min(430, max(210, text_content_w + avatar_size + 52))
    player_panel_h = 84
    player_panel = (hud_right - player_panel_w, 16, hud_right, 16 + player_panel_h)
    # Stardew-like warm pixel HUD frame: thick orange outer frame + pale inset panels.
    d.rectangle(player_panel, fill=(126, 65, 18), outline=(90, 45, 12), width=2)
    d.rectangle((player_panel[0] + 4, player_panel[1] + 4, player_panel[2] - 4, player_panel[3] - 4), fill=(210, 122, 23), outline=(238, 164, 45), width=2)
    content = (player_panel[0] + 12, player_panel[1] + 10, player_panel[2] - avatar_size - 26, player_panel[3] - 10)
    d.rectangle(content, fill=(255, 221, 159), outline=(126, 65, 18), width=2)
    split_y = content[1] + (content[3] - content[1]) // 2
    d.line((content[0] + 4, split_y, content[2] - 4, split_y), fill=(198, 112, 28), width=2)
    avatar_x = player_panel[2] - avatar_size - 12
    avatar_y = player_panel[1] + (player_panel_h - avatar_size) // 2
    d.rectangle((avatar_x - 4, avatar_y - 4, avatar_x + avatar_size + 4, avatar_y + avatar_size + 4), fill=(126, 65, 18), outline=(90, 45, 12), width=2)
    d.rectangle((avatar_x - 1, avatar_y - 1, avatar_x + avatar_size + 1, avatar_y + avatar_size + 1), fill=(255, 235, 188), outline=(238, 164, 45), width=1)
    avatar_path = _download_avatar(uid)
    if avatar_path:
        try:
            av = Image.open(avatar_path).convert('RGB').resize((avatar_size, avatar_size), Image.Resampling.LANCZOS)
            img.paste(av, (avatar_x, avatar_y))
        except Exception:
            d.rectangle((avatar_x, avatar_y, avatar_x + avatar_size, avatar_y + avatar_size), fill=(92, 124, 84), outline=(126, 65, 18), width=1)
    else:
        d.rectangle((avatar_x, avatar_y, avatar_x + avatar_size, avatar_y + avatar_size), fill=(92, 124, 84), outline=(126, 65, 18), width=1)
    text_max_w = max(80, content[2] - content[0] - 20)
    text_x = content[0] + 10
    _draw_fit_text(d, (text_x, content[1] + 5), player_text, text_max_w, 20, (67, 38, 20), (255, 238, 190), stroke_width=1, min_size=15)
    _draw_fit_text(d, (text_x, split_y + 6), coin_status_text, text_max_w, 18, (130, 37, 30), (255, 238, 190), stroke_width=1, min_size=12)

    recover_text = f'恢复：{energy_recover_text or "已满"}'
    energy_label = '体力'
    cell_w, cell_h, cell_gap = 16, 18, 3
    energy_count = max(1, int(energy_max or 1))
    bar_w = energy_count * cell_w + max(0, energy_count - 1) * cell_gap
    label_w, _ = _text_size(d, energy_label, info_font, stroke_width=1)
    recover_w, _ = _text_size(d, recover_text, info_font, stroke_width=1)
    energy_panel_w = min(430, max(340, label_w + 12 + bar_w + 18 + recover_w + 34))
    energy_panel_h = 58
    energy_panel = (hud_right - energy_panel_w, _H - energy_panel_h - 16, hud_right, _H - 16)
    d.rounded_rectangle(energy_panel, radius=18, fill=(25, 34, 35), outline=(225, 204, 137), width=2)
    energy_inner = (energy_panel[0] + 8, energy_panel[1] + 8, energy_panel[2] - 8, energy_panel[3] - 8)
    d.rounded_rectangle(energy_inner, radius=13, fill=(39, 51, 47), outline=(98, 125, 100), width=1)
    x = energy_inner[0] + 12
    y = energy_inner[1] + 12
    d.text((x, y), energy_label, font=info_font, fill=(244, 235, 199), stroke_width=1, stroke_fill=(21, 28, 22))
    x += label_w + 12
    filled = max(0, min(energy_count, int(energy or 0)))
    for idx in range(energy_count):
        x0 = x + idx * (cell_w + cell_gap)
        fill = (112, 214, 120) if idx < filled else (93, 87, 70)
        d.rectangle((x0, energy_inner[1] + 12, x0 + cell_w, energy_inner[1] + 12 + cell_h), fill=fill, outline=(225, 204, 137), width=1)
    x += bar_w + 18
    _draw_fit_text(d, (x, y), recover_text, max(70, energy_inner[2] - x - 8), 18, (244, 235, 199), (21, 28, 22), stroke_width=1, min_size=13)


    equip_lines = [str(line).strip() for line in (right_info_lines or []) if str(line).strip()]
    if equip_lines:
        _draw_line_panel(d, (_W - 338, (_H - 240) // 2, _W - 18, (_H + 240) // 2), equip_lines[:8], font_size=15, max_lines=8)
    _draw_center_item_panel(img, d, center_item_panel or {})
    if not center_item_panel:
        _draw_center_text_panel(d, list(center_text_lines or []))

    info_lines = [str(line).strip() for line in (game_info_lines or []) if str(line).strip()]
    if info_lines:
        line_font = _font(16)
        raw_info = info_lines[:4]
        line_h = 22
        min_panel_w = 156
        max_panel_w = 308
        horizontal_chrome = 44
        content_x_pad = 10
        longest_line_w = max((_text_size(d, line, line_font, stroke_width=1)[0] for line in raw_info), default=0)
        panel_w = max(min_panel_w, min(max_panel_w, longest_line_w + horizontal_chrome + content_x_pad * 2))
        line_max_w = panel_w - horizontal_chrome - content_x_pad * 2
        max_panel_h = _H - 16 - 112
        max_lines = max(1, (max_panel_h - 42) // line_h)
        wrapped: list[str] = []
        for raw_line in raw_info:
            remaining = max_lines - len(wrapped)
            if remaining <= 0:
                break
            wrapped.extend(_wrap_text_by_width(d, raw_line, line_font, line_max_w, max_lines=remaining, stroke_width=1))
        if not wrapped:
            wrapped = ['']
        panel_h = min(max_panel_h, max(62, 42 + len(wrapped) * line_h))
        info_panel = (18, _H - panel_h - 16, 18 + panel_w, _H - 16)
        d.rectangle(info_panel, fill=(126, 65, 18), outline=(90, 45, 12), width=2)
        d.rectangle((info_panel[0] + 4, info_panel[1] + 4, info_panel[2] - 4, info_panel[3] - 4), fill=(210, 122, 23), outline=(238, 164, 45), width=2)
        info_content = (info_panel[0] + 12, info_panel[1] + 10, info_panel[2] - 12, info_panel[3] - 10)
        d.rectangle(info_content, fill=(255, 221, 159), outline=(126, 65, 18), width=2)
        y0 = info_content[1] + 10
        for idx, line in enumerate(wrapped):
            _draw_fit_text(d, (info_content[0] + content_x_pad, y0 + idx * line_h), line, line_max_w, 16, (67, 38, 20), (255, 238, 190), stroke_width=1, min_size=12)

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
