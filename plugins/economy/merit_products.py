from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from plugins.economy.state.merit_ledger import STATE_DIR

PRODUCTS_PATH = STATE_DIR / 'products.json'

def _default_products() -> list[dict[str, Any]]:
    from alyx_interaction_runtime.app.plugin_dispatch import request_plugin_decision
    decision = request_plugin_decision('title', 'title.product_catalog.v1', {})
    products = decision.get('products') if isinstance(decision, dict) else None
    return [dict(product) for product in products] if isinstance(products, list) and all(isinstance(product, dict) for product in products) else []


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='products.', suffix='.tmp', dir=str(path.parent))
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
    default_products = _default_products()
    if PRODUCTS_PATH.exists():
        try:
            data = json.loads(PRODUCTS_PATH.read_text(encoding='utf-8'))
            if isinstance(data, dict) and isinstance(data.get('products'), list):
                defaults = {str(p.get('product_id')): p for p in default_products}
                cleaned: list[dict[str, Any]] = []
                changed = False
                seen: set[str] = set()
                for item in data.get('products', []):
                    if not isinstance(item, dict):
                        changed = True
                        continue
                    pid = str(item.get('product_id') or '')
                    if pid in defaults:
                        merged = {**item, **defaults[pid]}
                        cleaned.append(merged)
                        seen.add(pid)
                        if merged != item:
                            changed = True
                    else:
                        changed = True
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
    data = {'version': 1, 'products': default_products}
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
