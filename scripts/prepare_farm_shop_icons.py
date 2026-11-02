#!/usr/bin/env python3
from __future__ import annotations

import json
import re
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
MEDIA_DIR = Path('/home/leon/.openclaw/media/tool-image-generation')
CONFIG_PATH = ROOT / 'scripts' / 'farm_shop_icon_batches.json'
OUT_DIR = ROOT / 'alyx_interaction_runtime' / 'assets' / 'farm' / 'shop_items'
MANIFEST_PATH = OUT_DIR / 'manifest.json'

SLUGS = {
    '普通鱼饵': 'bait_plain', '高级鱼饵': 'bait_premium', '夜光鱼饵': 'bait_luminous', '军需鱼饵': 'bait_military',
    '丰收肥料': 'fertilizer_harvest', '幸运水桶': 'lucky_bucket', '温室券': 'greenhouse_ticket', '自动照料卡': 'auto_care_card',
    '活力饮料': 'energy_drink', '稻草人': 'scarecrow',
    '小麦种子': 'seed_wheat', '土豆种子': 'seed_potato', '番茄种子': 'seed_tomato', '玉米种子': 'seed_corn',
    '水稻种子': 'seed_rice', '胡萝卜种子': 'seed_carrot', '甜菜种子': 'seed_beet', '军需豆种子': 'seed_military_bean',
    '南瓜种子': 'seed_pumpkin', '草莓种子': 'seed_strawberry', '铁血辣椒种子': 'seed_iron_chili', '银叶白菜种子': 'seed_silver_cabbage',
    '黄金麦穗种子': 'seed_golden_wheat',
    '简易木桌': 'furniture_simple_table', '橡木餐桌': 'furniture_oak_table', '指挥官长桌': 'furniture_commander_table',
    '草垫小床': 'furniture_straw_bed', '木架单人床': 'furniture_wood_bed', '铁血软床': 'furniture_ironblood_bed',
    '旧木柜': 'furniture_old_cabinet', '玻璃展示柜': 'furniture_glass_cabinet', '军需收藏柜': 'furniture_supply_cabinet',
    '纸糊灯笼': 'furniture_paper_lantern', '暖光台灯': 'furniture_warm_lamp', '战术吊灯': 'furniture_tactical_lamp',
    '竹制鱼竿': 'rod_bamboo', '铁制鱼竿': 'rod_iron', '复合鱼竿': 'rod_composite', '碳纤维鱼竿': 'rod_carbon',
    '金色鱼竿': 'rod_gold', '钛合金鱼竿': 'rod_titanium', '深海鱼竿': 'rod_deepsea', '铁血鱼王竿': 'rod_ironblood_king',
}


def latest_batch_image(batch_id: str) -> Path:
    pattern = f'farm_shop_batch_{batch_id}---*.png'
    matches = sorted(MEDIA_DIR.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    if not matches:
        raise FileNotFoundError(f'No generated image for {batch_id}: {pattern}')
    return matches[0]


def remove_white_background(img: Image.Image) -> Image.Image:
    img = img.convert('RGBA')
    pix = img.load()
    w, h = img.size
    stack = [(x, 0) for x in range(w)] + [(x, h - 1) for x in range(w)] + [(0, y) for y in range(h)] + [(w - 1, y) for y in range(h)]
    seen: set[tuple[int, int]] = set()

    def bg_like(r: int, g: int, b: int, a: int) -> bool:
        if a < 8:
            return True
        return r >= 238 and g >= 238 and b >= 238 and max(r, g, b) - min(r, g, b) <= 12

    while stack:
        x, y = stack.pop()
        if (x, y) in seen or not (0 <= x < w and 0 <= y < h):
            continue
        r, g, b, a = pix[x, y]
        if not bg_like(r, g, b, a):
            continue
        seen.add((x, y))
        pix[x, y] = (r, g, b, 0)
        stack.extend(((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)))
    return img


def crop_to_icon(sheet: Image.Image, index: int) -> Image.Image:
    w, h = sheet.size
    col = index % 2
    row = index // 2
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
    config = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, dict[str, str]] = {}
    for batch in config['batches']:
        sheet_path = latest_batch_image(batch['id'])
        sheet = Image.open(sheet_path).convert('RGBA')
        for idx, name in enumerate(batch['items']):
            slug = SLUGS[name]
            icon = crop_to_icon(sheet, idx)
            out = OUT_DIR / f'{slug}.png'
            icon.save(out)
            manifest[name] = {'file': f'{slug}.png', 'source_batch': batch['id'], 'model': config['model']}
            print(f'{name}\t{out}')
    missing = sorted(set(SLUGS) - set(manifest))
    if missing:
        raise SystemExit(f'missing icons: {missing}')
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    print(f'wrote {MANIFEST_PATH} ({len(manifest)} icons)')


if __name__ == '__main__':
    main()
