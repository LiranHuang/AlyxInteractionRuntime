from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from qq_agent_service.app.merit_ledger import STATE_DIR

PRODUCTS_PATH = STATE_DIR / 'products.json'

DEFAULT_PRODUCTS: list[dict[str, Any]] = [
    {'product_id': 'arsenal_wotb_pack_001', 'name': 'WOTB 小额礼包', 'aliases': ['WOTB小额礼包', '小额礼包'], 'category': 'arsenal_topup', 'price_merit': 300, 'enabled': True, 'delivery_mode': 'manual', 'requires_operator': True, 'direct_purchase': True, 'description': '铁血军火库代充商品，需执行员人工处理'},
    {'product_id': 'arsenal_wotb_gold_001', 'name': 'WOTB 金币礼包', 'aliases': ['WOTB金币礼包', '金币礼包'], 'category': 'arsenal_topup', 'price_merit': 600, 'enabled': True, 'delivery_mode': 'manual', 'requires_operator': True, 'direct_purchase': True, 'description': '铁血军火库代充商品，需执行员人工处理'},
    {'product_id': 'arsenal_wotb_pass_001', 'name': 'WOTB 通行证', 'aliases': ['WOTB通行证', '通行证'], 'category': 'arsenal_topup', 'price_merit': 800, 'enabled': True, 'delivery_mode': 'manual', 'requires_operator': True, 'direct_purchase': True, 'description': '铁血军火库代充商品，需执行员人工处理'},
    {'product_id': 'arsenal_wotb_special_001', 'name': 'WOTB 特惠礼包', 'aliases': ['WOTB特惠礼包', '特惠礼包'], 'category': 'arsenal_topup', 'price_merit': 1000, 'enabled': True, 'delivery_mode': 'manual', 'requires_operator': True, 'direct_purchase': True, 'description': '铁血军火库代充商品，需执行员人工处理'},
    {'product_id': 'event_signup_ticket_001', 'name': '活动报名券', 'aliases': ['活动报名券', '报名券'], 'category': 'qqa_item', 'price_merit': 20, 'enabled': True, 'delivery_mode': 'auto', 'description': '自动发放到“我的资产”', 'item_key': 'qqa:event_signup_ticket'},
    {'product_id': 'group_card_decoration_001', 'name': '群名片装饰券', 'aliases': ['群名片装饰券', '名片装饰券'], 'category': 'qqa_item', 'price_merit': 50, 'enabled': True, 'delivery_mode': 'auto', 'description': '自动发放到“我的资产”', 'item_key': 'qqa:group_card_decoration_ticket'},
]


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='products.', suffix='.tmp', dir=str(STATE_DIR))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write('\n')
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp): os.unlink(tmp)
        except Exception: pass


def ensure_products() -> dict[str, Any]:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if PRODUCTS_PATH.exists():
        try:
            data = json.loads(PRODUCTS_PATH.read_text(encoding='utf-8'))
            if isinstance(data, dict) and isinstance(data.get('products'), list):
                defaults = {str(p.get('product_id')): p for p in DEFAULT_PRODUCTS}
                cleaned: list[dict[str, Any]] = []
                changed = False
                seen: set[str] = set()
                for item in data.get('products', []):
                    if not isinstance(item, dict):
                        changed = True
                        continue
                    pid = str(item.get('product_id') or '')
                    if pid == 'team_broadcast_ticket_001' or str(item.get('category') or '') == 'llm_quota' or pid.startswith('llm_chat_'):
                        changed = True
                        continue
                    if pid in defaults:
                        merged = {**item, **defaults[pid]}
                        cleaned.append(merged)
                        seen.add(pid)
                        if merged != item:
                            changed = True
                    else:
                        cleaned.append(item)
                for pid, product in defaults.items():
                    if pid not in seen:
                        cleaned.append(product)
                        changed = True
                if cleaned != data.get('products', []):
                    changed = True
                data['products'] = cleaned
                if changed:
                    _atomic_write(PRODUCTS_PATH, data)
                return data
        except Exception:
            pass
    data = {'version': 1, 'products': DEFAULT_PRODUCTS}
    _atomic_write(PRODUCTS_PATH, data)
    return data


def list_products(enabled_only: bool = True) -> list[dict[str, Any]]:
    data = ensure_products()
    rows = [dict(p) for p in data.get('products', []) if isinstance(p, dict)]
    if enabled_only:
        rows = [p for p in rows if bool(p.get('enabled', False))]
    return rows


def get_product(product_id: str) -> dict[str, Any] | None:
    pid = str(product_id or '').strip()
    for p in list_products(enabled_only=False):
        if str(p.get('product_id') or '') == pid:
            return p
    return None


def find_product(query: str) -> dict[str, Any] | None:
    q = ''.join(str(query or '').lower().split())
    if not q:
        return None
    products = list_products(enabled_only=True)
    for p in products:
        candidates = [p.get('product_id'), p.get('name'), *(p.get('aliases') or [])]
        for c in candidates:
            cq = ''.join(str(c or '').lower().split())
            if cq and (q == cq or q in cq or cq in q):
                return p
    return None
