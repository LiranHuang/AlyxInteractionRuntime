from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from qq_agent_service.app.merit_ledger import STATE_DIR
from qq_agent_service.app.time_service import beijing_iso

ARSENAL_DIR = STATE_DIR / 'arsenal'
CATALOG_PATH = ARSENAL_DIR / 'catalog.json'
PAYMENT_QR_PATH = ARSENAL_DIR / 'payment_qr.json'

CATEGORY_ORDER = ('gold', 'premium', 'bundle', 'pass', 'other')
CATEGORY_LABELS = {
    'gold': '金币',
    'premium': '高级账号',
    'bundle': '坦克礼包',
    'pass': '通行证',
    'other': '限时活动/其他',
}

DEFAULT_PRODUCTS: tuple[dict[str, Any], ...] = (
    {
        'sku': 'wotb_gold_8500',
        'name': '8500金币',
        'category': 'gold',
        'server_scope': ['asia', 'eu', 'na'],
        'base_price_cny': 68.0,
        'status': 'available',
        'source': 'manual',
        'source_detail': '人工维护',
        'notes': 'V1 手动维护',
    },
    {
        'sku': 'wotb_gold_17000',
        'name': '17000金币',
        'category': 'gold',
        'server_scope': ['asia', 'eu', 'na'],
        'base_price_cny': 128.0,
        'status': 'available',
        'source': 'manual',
        'source_detail': '人工维护',
        'notes': 'V1 手动维护',
    },
    {
        'sku': 'wotb_gold_30000',
        'name': '30000金币',
        'category': 'gold',
        'server_scope': ['asia', 'eu', 'na'],
        'base_price_cny': 198.0,
        'status': 'available',
        'source': 'manual',
        'source_detail': '人工维护',
        'notes': 'V1 手动维护',
    },
    {
        'sku': 'wotb_premium_30d',
        'name': '高级账号30天',
        'category': 'premium',
        'server_scope': ['asia', 'eu', 'na'],
        'base_price_cny': 58.0,
        'status': 'available',
        'source': 'manual',
        'source_detail': '人工维护',
        'notes': 'V1 手动维护',
    },
    {
        'sku': 'wotb_battle_pass_basic',
        'name': '通行证基础档',
        'category': 'pass',
        'server_scope': ['asia', 'eu', 'na'],
        'base_price_cny': 68.0,
        'status': 'available',
        'source': 'manual',
        'source_detail': '人工维护',
        'notes': 'V1 手动维护',
    },
)

DEFAULT_PAYMENT_QR = {
    'default': {
        'payment_method': 'qr_alipay',
        'payment_qr_id': 'master_alipay_v1',
        'display_text': '请使用 master 指定收款码付款；如未看到二维码，请联系 master 补发。',
        'image_path': '',
        'updated_at': '',
    }
}


def _read_json(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if data else default
    except Exception:
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def ensure_defaults() -> None:
    now = beijing_iso()
    if not CATALOG_PATH.exists():
        rows = []
        for product in DEFAULT_PRODUCTS:
            row = dict(product)
            row.setdefault('updated_at', now)
            rows.append(row)
        _write_json(CATALOG_PATH, {'version': 1, 'products': rows, 'updated_at': now})
    if not PAYMENT_QR_PATH.exists():
        data = json.loads(json.dumps(DEFAULT_PAYMENT_QR, ensure_ascii=False))
        data['default']['updated_at'] = now
        _write_json(PAYMENT_QR_PATH, {'version': 1, 'payment_qr': data, 'updated_at': now})


def list_products(category: str | None = None, *, include_unavailable: bool = False) -> list[dict[str, Any]]:
    ensure_defaults()
    raw = _read_json(CATALOG_PATH, {'products': []})
    rows = raw.get('products') if isinstance(raw, dict) else []
    products: list[dict[str, Any]] = []
    for item in rows if isinstance(rows, list) else []:
        if not isinstance(item, dict):
            continue
        row = dict(item)
        row['category'] = str(row.get('category') or '').strip()
        row['sku'] = str(row.get('sku') or '').strip()
        if not row['sku'] or not row['category']:
            continue
        if category and row['category'] != str(category):
            continue
        if not include_unavailable and str(row.get('status') or 'available') != 'available':
            continue
        products.append(row)
    products.sort(key=lambda p: (CATEGORY_ORDER.index(p['category']) if p['category'] in CATEGORY_ORDER else 99, float(p.get('base_price_cny') or 0), p['sku']))
    return products


def get_product(sku: str) -> dict[str, Any] | None:
    key = str(sku or '').strip()
    if not key:
        return None
    for product in list_products(include_unavailable=True):
        if str(product.get('sku') or '') == key:
            return product
    return None


def payment_qr() -> dict[str, Any]:
    ensure_defaults()
    raw = _read_json(PAYMENT_QR_PATH, {'payment_qr': DEFAULT_PAYMENT_QR})
    data = raw.get('payment_qr') if isinstance(raw, dict) else {}
    row = data.get('default') if isinstance(data, dict) else {}
    return dict(row) if isinstance(row, dict) else dict(DEFAULT_PAYMENT_QR['default'])


def category_label(category: str) -> str:
    return CATEGORY_LABELS.get(str(category or '').strip(), str(category or '').strip() or '其他')
