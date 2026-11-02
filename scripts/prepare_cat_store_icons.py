#!/usr/bin/env python3
from __future__ import annotations

import json
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
MEDIA_DIR = Path('/home/leon/.openclaw/media/tool-image-generation')
CONFIG_PATH = ROOT / 'scripts' / 'cat_store_icon_batches.json'
OUT_DIR = ROOT / 'alyx_interaction_runtime' / 'assets' / 'farm' / 'cat_store_items'
MANIFEST_PATH = OUT_DIR / 'manifest.json'

SLUGS = {
    '小鱼干':'dried_fish','猫条':'cat_stick','猫罐头':'cat_can','冻干':'freeze_dried',
    '金枪鱼罐头':'tuna_can','猫薄荷饼干':'catnip_cookie','三文鱼小方':'salmon_cube','奶油布丁':'cream_pudding',
    '豪华猫饭':'premium_cat_meal','深海拼盘':'seafood_platter','港奶茶':'milk_tea_hk','冻柠茶':'lemon_tea_hk',
    '鸳鸯茶':'yin_yang','红豆冰':'red_bean_ice','香草雪糕':'vanilla_cone','巧克力新地':'chocolate_sundae',
    '草莓雪糕':'strawberry_icecream','逗猫棒':'teaser_wand','毛线球':'yarn_ball','激光笔':'laser_pointer',
    '铃铛小鼠':'bell_mouse','羽毛铃铛':'feather_bell','纸箱城堡':'cardboard_castle','紫色心情':'purple_mood',
}

def latest_batch_image(batch_id: str) -> Path:
    matches = sorted(MEDIA_DIR.glob(f'cat_store_batch_{batch_id}---*.png'), key=lambda p: p.stat().st_mtime, reverse=True)
    if not matches:
        raise FileNotFoundError(batch_id)
    return matches[0]

def remove_white_background(img: Image.Image) -> Image.Image:
    img = img.convert('RGBA')
    pix = img.load(); w, h = img.size
    stack = [(x, 0) for x in range(w)] + [(x, h - 1) for x in range(w)] + [(0, y) for y in range(h)] + [(w - 1, y) for y in range(h)]
    seen: set[tuple[int, int]] = set()
    def bg(r, g, b, a): return a < 8 or (r >= 238 and g >= 238 and b >= 238 and max(r, g, b) - min(r, g, b) <= 18)
    while stack:
        x, y = stack.pop()
        if (x, y) in seen or not (0 <= x < w and 0 <= y < h):
            continue
        r, g, b, a = pix[x, y]
        if not bg(r, g, b, a):
            continue
        seen.add((x, y)); pix[x, y] = (r, g, b, 0)
        stack.extend(((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)))
    return img

def crop_to_icon(sheet: Image.Image, index: int) -> Image.Image:
    w, h = sheet.size; col = index % 2; row = index // 2
    cell = sheet.crop((col * w // 2, row * h // 2, (col + 1) * w // 2, (row + 1) * h // 2))
    cell = remove_white_background(cell)
    bbox = cell.getchannel('A').getbbox()
    if bbox:
        cell = cell.crop(bbox)
    cell.thumbnail((112, 112), Image.Resampling.LANCZOS)
    canvas = Image.new('RGBA', (128, 128), (0, 0, 0, 0))
    canvas.paste(cell, ((128 - cell.width) // 2, (128 - cell.height) // 2), cell)
    return canvas

def main() -> None:
    cfg = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    manifest = {}
    for batch in cfg['batches']:
        sheet = Image.open(latest_batch_image(batch['id'])).convert('RGBA')
        for idx, name in enumerate(batch['items']):
            out = OUT_DIR / f'{SLUGS[name]}.png'
            crop_to_icon(sheet, idx).save(out)
            manifest[name] = {'file': out.name, 'source_batch': batch['id'], 'model': cfg['model']}
            print(name, out)
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    print(f'wrote {len(manifest)} icons to {MANIFEST_PATH}')

if __name__ == '__main__':
    main()
