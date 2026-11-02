#!/usr/bin/env python3
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
MEDIA_DIR = Path('/home/leon/.openclaw/media/tool-image-generation')
OUT_DIR = ROOT / 'alyx_interaction_runtime' / 'assets' / 'farm' / 'asset_items'
MANIFEST_PATH = OUT_DIR / 'manifest.json'
RESAMPLE_LANCZOS = getattr(getattr(Image, 'Resampling', Image), 'LANCZOS', Image.LANCZOS)

POWERS = (40, 60, 90, 120, 200)
TYPE_ROWS = (
    ('牛马', 'niuma'),
    ('魔丸', 'mowan'),
    ('耄耋', 'maodie'),
)


def _latest_sheet() -> Path:
    matches = sorted(MEDIA_DIR.glob('pocket_palou_type_tm_icon_sheet---*.png'), key=lambda p: p.stat().st_mtime, reverse=True)
    if not matches:
        raise FileNotFoundError('pocket_palou_type_tm_icon_sheet image2 output not found')
    return matches[0]


def _remove_plain_background(img: Image.Image) -> Image.Image:
    img = img.convert('RGBA')
    pix = img.load()
    w, h = img.size
    seen: set[tuple[int, int]] = set()
    stack = [(x, 0) for x in range(w)] + [(x, h - 1) for x in range(w)] + [(0, y) for y in range(h)] + [(w - 1, y) for y in range(h)]

    def is_bg(r: int, g: int, b: int, a: int) -> bool:
        return a < 8 or (r >= 226 and g >= 222 and b >= 208 and max(r, g, b) - min(r, g, b) <= 46)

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


def _crop_icon(sheet: Image.Image, row: int, col: int) -> Image.Image:
    w, h = sheet.size
    cell = sheet.crop((col * w // 5, row * h // 3, (col + 1) * w // 5, (row + 1) * h // 3))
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
    if not re.fullmatch(r'pocket_palou_type_tm_icon_sheet---[A-Za-z0-9_.-]+\.png', sheet_path.name):
        raise ValueError(f'unexpected sheet filename: {sheet_path.name}')
    sheet = Image.open(sheet_path).convert('RGBA')
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    archive_path = OUT_DIR / 'pocket_palou_type_tm_icon_sheet_image2_20260728.png'
    shutil.copyfile(sheet_path, archive_path)
    manifest = json.loads(MANIFEST_PATH.read_text(encoding='utf-8')) if MANIFEST_PATH.exists() else {}
    if not isinstance(manifest, dict):
        manifest = {}
    for row_index, (type_name, slug) in enumerate(TYPE_ROWS):
        for col_index, power in enumerate(POWERS):
            name = f'{type_name}{power}技能机'
            out = OUT_DIR / f'palou_tm_{slug}_{power}.png'
            _crop_icon(sheet, row_index, col_index).save(out)
            manifest[name] = {
                'file': out.name,
                'model': 'openai/gpt-image-2',
                'source_batch': 'pocket_palou_type_tm_icon_sheet',
            }
            print(name, out)
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    print(f'wrote {len(TYPE_ROWS) * len(POWERS)} typed pocket palou TM icons from {sheet_path}')


if __name__ == '__main__':
    main()
