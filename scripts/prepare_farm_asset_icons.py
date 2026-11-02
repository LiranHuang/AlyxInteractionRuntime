#!/usr/bin/env python3
from __future__ import annotations

import json
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
MEDIA_DIR = Path('/home/leon/.openclaw/media/tool-image-generation')
CONFIG_PATH = ROOT / 'scripts' / 'farm_asset_icon_batches.json'
OUT_DIR = ROOT / 'alyx_interaction_runtime' / 'assets' / 'farm' / 'asset_items'
MANIFEST_PATH = OUT_DIR / 'manifest.json'

SLUGS = {
    '小麦':'crop_wheat','土豆':'crop_potato','番茄':'crop_tomato','玉米':'crop_corn','南瓜':'crop_pumpkin','草莓':'crop_strawberry','水稻':'crop_rice','胡萝卜':'crop_carrot','甜菜':'crop_beet','军需豆':'crop_military_bean','铁血辣椒':'crop_iron_chili','极品军需豆':'crop_military_bean_legendary',
    '鲫鱼':'fish_crucian','鲤鱼':'fish_carp','鲈鱼':'fish_bass','鳗鱼':'fish_eel','锦鲤':'fish_koi','银鳞鱼':'fish_silver','装甲鲟鱼':'fish_armored_sturgeon','极品鲫鱼':'fish_crucian_legendary',
    '月光稻':'rare_moon_rice','水晶草莓':'rare_crystal_strawberry','炎夏鱼王':'rare_summer_fish_king','爆裂玉米':'rare_burst_corn',
    '银叶白菜':'crop_silver_cabbage','黄金麦穗':'crop_golden_wheat','金芒小麦':'rare_golden_wheat','巨型南瓜':'rare_giant_pumpkin',
    '装甲胡萝卜':'rare_armored_carrot','赤晶甜菜':'rare_crystal_beet','铁血军需豆':'rare_ironblood_bean','铁血锦鲤':'fish_ironblood_koi',
    '春潮鱼王':'fish_king_spring','秋汛鱼王':'fish_king_autumn','寒渊鱼王':'fish_king_winter',
    '军需面包':'processed_military_bread','战地炖菜':'processed_battle_stew','铁血豆罐头':'processed_ironblood_beans','补给箱':'junk_supply_crate',
    '军需饭团':'processed_rice_ball','番茄鱼汤':'processed_tomato_fish_soup','锦鲤便当':'processed_koi_bento','胡萝卜浓汤':'processed_carrot_soup',
    '甜菜糖浆':'processed_beet_syrup','草莓果酱':'processed_strawberry_jam','丰收餐包':'processed_harvest_bread_pack','突击口粮':'processed_assault_ration',
    '旧战报':'junk_old_report','旧靴子':'junk_old_boot','螺丝':'junk_screw','破履带':'junk_broken_tread','偷牛卡':'niuniu_steal_card','护裆':'niuniu_guard','伟哥':'niuniu_viagra',
}
ALIASES = {
    '优质': '', '精品': '', '极品': '',
}

def latest_batch_image(batch_id: str) -> Path:
    matches = sorted(MEDIA_DIR.glob(f'farm_asset_batch_{batch_id}---*.png'), key=lambda p: p.stat().st_mtime, reverse=True)
    if not matches:
        raise FileNotFoundError(batch_id)
    return matches[0]

def remove_white_background(img: Image.Image) -> Image.Image:
    img = img.convert('RGBA')
    pix = img.load(); w,h=img.size
    stack=[(x,0) for x in range(w)]+[(x,h-1) for x in range(w)]+[(0,y) for y in range(h)]+[(w-1,y) for y in range(h)]
    seen=set()
    def bg(r,g,b,a): return a<8 or (r>=238 and g>=238 and b>=238 and max(r,g,b)-min(r,g,b)<=16)
    while stack:
        x,y=stack.pop()
        if (x,y) in seen or not (0<=x<w and 0<=y<h): continue
        r,g,b,a=pix[x,y]
        if not bg(r,g,b,a): continue
        seen.add((x,y)); pix[x,y]=(r,g,b,0)
        stack.extend(((x+1,y),(x-1,y),(x,y+1),(x,y-1)))
    return img

def crop_to_icon(sheet: Image.Image, index: int) -> Image.Image:
    w,h=sheet.size; col=index%2; row=index//2
    cell=sheet.crop((col*w//2,row*h//2,(col+1)*w//2,(row+1)*h//2))
    cell=remove_white_background(cell)
    bbox=cell.getchannel('A').getbbox()
    if bbox: cell=cell.crop(bbox)
    cell.thumbnail((112,112), Image.Resampling.LANCZOS)
    canvas=Image.new('RGBA',(128,128),(0,0,0,0))
    canvas.paste(cell,((128-cell.width)//2,(128-cell.height)//2),cell)
    return canvas

def main():
    cfg=json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    manifest={}
    for batch in cfg['batches']:
        sheet=Image.open(latest_batch_image(batch['id'])).convert('RGBA')
        for idx,name in enumerate(batch['items']):
            slug=SLUGS[name]
            out=OUT_DIR/f'{slug}.png'
            crop_to_icon(sheet,idx).save(out)
            manifest[name]={'file':out.name,'source_batch':batch['id'],'model':cfg['model']}
            print(name,out)
    MANIFEST_PATH.write_text(json.dumps(manifest,ensure_ascii=False,indent=2,sort_keys=True)+'\n',encoding='utf-8')
    print(f'wrote {len(manifest)} icons to {MANIFEST_PATH}')
if __name__=='__main__': main()
