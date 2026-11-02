#!/usr/bin/env python3
from __future__ import annotations

import json
import re
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
MEDIA_DIR = Path('/home/leon/.openclaw/media/tool-image-generation')
OUT_DIR = ROOT / 'alyx_interaction_runtime' / 'assets' / 'farm' / 'asset_items'
MANIFEST_PATH = OUT_DIR / 'manifest.json'
RESAMPLE_LANCZOS = getattr(getattr(Image, 'Resampling', Image), 'LANCZOS', Image.LANCZOS)

ITEMS: list[tuple[str, str]] = [
    ('帕佬球', 'palou_ball_normal'),
    ('高级帕佬球', 'palou_ball_advanced'),
    ('超级帕佬球', 'palou_ball_super'),
    ('大师帕佬球', 'palou_ball_master'),
    ('40技能机', 'palou_tm_40'),
    ('60技能机', 'palou_tm_60'),
    ('90技能机', 'palou_tm_90'),
    ('120技能机', 'palou_tm_120'),
    ('200技能机', 'palou_tm_200'),
    ('初级经验秘药', 'palou_level_elixir'),
    ('赎身契', 'palou_release_contract'),
    ('防御立场', 'palou_defense_stance'),
]


def _latest_sheet() -> Path:
    matches = sorted(MEDIA_DIR.glob('pocket_palou_item_icon_sheet---*.png'), key=lambda p: p.stat().st_mtime, reverse=True)
    if not matches:
        raise FileNotFoundError('pocket_palou_item_icon_sheet image2 output not found')
    return matches[0]


def _remove_plain_background(img: Image.Image) -> Image.Image:
    img = img.convert('RGBA')
    pix = img.load()
    w, h = img.size
    seen: set[tuple[int, int]] = set()
    stack = [(x, 0) for x in range(w)] + [(x, h - 1) for x in range(w)] + [(0, y) for y in range(h)] + [(w - 1, y) for y in range(h)]

    def is_bg(r: int, g: int, b: int, a: int) -> bool:
        return a < 8 or (r >= 226 and g >= 226 and b >= 218 and max(r, g, b) - min(r, g, b) <= 36)

    while stack:
        x, y = stack.pop()
        if (x, y) in seen or not (0 <= x < w and 0 <= y < h):
            continue
        r, g, b, a = pix[x, y]
        if not is_bg(r, g, b, a):
            continue
        seen.add((x, y))
        pix[x, y] = (r, g, b, 0)
        stack.extend(((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)))
    return img


def _crop_icon(sheet: Image.Image, index: int) -> Image.Image:
    w, h = sheet.size
    col = index % 4
    row = index // 4
    cell = sheet.crop((col * w // 4, row * h // 3, (col + 1) * w // 4, (row + 1) * h // 3))
    cell = _remove_plain_background(cell)
    bbox = cell.getchannel('A').getbbox()
    if bbox:
        cell = cell.crop(bbox)
    cell.thumbnail((112, 112), RESAMPLE_LANCZOS)
    canvas = Image.new('RGBA', (128, 128), (0, 0, 0, 0))
    canvas.paste(cell, ((128 - cell.width) // 2, (128 - cell.height) // 2), cell)
    return canvas


def main() -> None:
    sheet_path = _latest_sheet()
    if not re.fullmatch(r'pocket_palou_item_icon_sheet---[A-Za-z0-9_.-]+\.png', sheet_path.name):
        raise ValueError(f'unexpected sheet filename: {sheet_path.name}')
    sheet = Image.open(sheet_path).convert('RGBA')
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(MANIFEST_PATH.read_text(encoding='utf-8')) if MANIFEST_PATH.exists() else {}
    if not isinstance(manifest, dict):
        manifest = {}
    for idx, (name, slug) in enumerate(ITEMS):
        out = OUT_DIR / f'{slug}.png'
        _crop_icon(sheet, idx).save(out)
        manifest[name] = {
            'file': out.name,
            'model': 'openai/gpt-image-2',
            'source_batch': 'pocket_palou_item_icon_sheet',
        }
        print(name, out)
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    print(f'wrote {len(ITEMS)} pocket palou icons from {sheet_path}')


if __name__ == '__main__':
    main()
