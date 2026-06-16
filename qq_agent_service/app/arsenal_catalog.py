from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from qq_agent_service.app.merit_ledger import STATE_DIR
from qq_agent_service.app.time_service import beijing_iso

ARSENAL_DIR = STATE_DIR / 'arsenal'
CATALOG_PATH = ARSENAL_DIR / 'catalog.json'
PAYMENT_QR_PATH = ARSENAL_DIR / 'payment_qr.json'
SHOP_FRONT_PATH = ARSENAL_DIR / 'shop_front.json'

CATEGORY_ORDER = ('hot', 'discount', 'resource', 'tank', 'gold', 'premium', 'container', 'limited_bundle')
CATEGORY_LABELS = {
    'hot': '当红爆款',
    'discount': '优惠',
    'resource': '资源',
    'tank': '坦克',
    'gold': '金币',
    'premium': '高级账号',
    'container': '集装箱',
    'limited_bundle': '限时礼包',
}
GOLD_PRODUCT_GROUP_ORDER = {
    'gold': 0,
    'gold_ticket': 1,
}
GOLD_PRODUCT_GROUP_LABELS = {
    'gold': '金币',
    'gold_ticket': '金票',
}

ACCOUNT_SCOPED_STOCK_FIELDS = (
    'observed_remaining',
    'stock',
    'stock_count',
    'remaining',
    'remaining_count',
    'available_count',
    'inventory_count',
)
ACCOUNT_SCOPED_REMAINING_RE = re.compile(r'^\s*剩\s*余\s*\d+')

LOW_PRICE_USD_COST_CNY_PER_100_USD = 458.0
LOW_PRICE_USD_COST_CNY_PER_USD = LOW_PRICE_USD_COST_CNY_PER_100_USD / 100.0
LOW_PRICE_RECHARGE_LINEAR_USD_CEILING = 2.99
LOW_PRICE_RECHARGE_CNY_PER_0_99_USD = 6.0
LOW_PRICE_RECHARGE_LINEAR_CNY_PER_USD = LOW_PRICE_RECHARGE_CNY_PER_0_99_USD / 0.99
LOW_PRICE_RECHARGE_MARKUP_BY_USD_TIER: tuple[tuple[float | None, float], ...] = (
    (4.99, 1.19),
    (7.99, 1.18),
    (9.99, 1.17),
    (19.99, 1.15),
    (None, 1.13),
)
STANDARD_CNY_TO_USD_PRICE_TABLE: tuple[tuple[float, float], ...] = (
    (6.0, 0.99),
    (12.0, 1.99),
    (18.0, 2.99),
    (25.0, 3.99),
    (30.0, 4.99),
    (38.0, 5.99),
    (45.0, 6.99),
    (50.0, 7.99),
    (60.0, 8.99),
    (68.0, 9.99),
    (78.0, 11.99),
    (98.0, 14.99),
    (113.0, 16.99),
    (118.0, 17.99),
    (128.0, 19.99),
    (163.0, 24.99),
    (178.0, 27.99),
    (198.0, 29.99),
    (223.0, 32.99),
    (233.0, 34.99),
    (258.0, 39.99),
    (268.0, 41.99),
    (283.0, 44.99),
    (318.0, 49.99),
    (488.0, 74.99),
    (548.0, 84.99),
    (818.0, 124.99),
)


def usd_price_from_standard_cny(standard_price_cny: float | int | str | None) -> float | None:
    try:
        standard = float(standard_price_cny or 0)
    except (TypeError, ValueError):
        return None
    if standard <= 0:
        return None
    return min(STANDARD_CNY_TO_USD_PRICE_TABLE, key=lambda row: abs(row[0] - standard))[1]


def low_price_cost_cny_from_usd(usd_price: float | int | str | None) -> float | None:
    try:
        amount = float(usd_price or 0)
    except (TypeError, ValueError):
        return None
    if amount <= 0:
        return None
    return round(amount * LOW_PRICE_USD_COST_CNY_PER_USD, 2)


def recharge_price_cny_from_standard_and_cost(
    standard_price_cny: float | int | str | None,
    cost_price_cny: float | int | str | None,
    usd_price: float | int | str | None = None,
) -> int | None:
    try:
        standard = float(standard_price_cny or 0)
        cost = float(cost_price_cny or 0)
        usd = float(usd_price or 0)
    except (TypeError, ValueError):
        return None
    if standard <= 0 or cost <= 0:
        return None
    if usd <= 0:
        if cost >= standard:
            return int(round(standard))
        return None
    if usd <= LOW_PRICE_RECHARGE_LINEAR_USD_CEILING:
        return int(round(usd * LOW_PRICE_RECHARGE_LINEAR_CNY_PER_USD))
    if cost >= standard:
        return int(round(standard))
    for max_usd, multiplier in LOW_PRICE_RECHARGE_MARKUP_BY_USD_TIER:
        if max_usd is None or usd <= max_usd:
            return int(round(cost * multiplier))
    return None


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
        'category': 'discount',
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
        'payment_method': 'qr_alipay_wechat',
        'payment_qr_id': 'master_qr_v1',
        'display_text': '请使用下方支付宝或微信收款码付款。',
        'image_paths': [],
        'updated_at': '',
    }
}

DEFAULT_SHOP_FRONT = {
    'version': 1,
    'updated_at': '',
    'collection_standard': '军火库只录入金币:人民币比率＞50的礼包；低于 50:1 的含金币礼包不纳入商店列表。',
    'entries': [
        {'slot': 1, 'type': 'product', 'sku': 'wotb_ingame_pass_advanced_usd'},
        {'slot': 2, 'type': 'product', 'sku': 'wotb_ingame_pass_extended_usd'},
        {'slot': 3, 'type': 'product', 'sku': 'wotb_ingame_bundle_victory_path_usd', 'show_contents': True},
        {'slot': 4, 'type': 'product', 'sku': 'wotb_ingame_bundle_heroes_choice_usd', 'show_contents': True},
        {'slot': 5, 'type': 'product', 'sku': 'wotb_ingame_bundle_strategic_choice_usd', 'show_contents': True},
        {'slot': 6, 'type': 'product', 'sku': 'wotb_ingame_bundle_surprise_pack_usd', 'show_contents': True},
        {'slot': 7, 'type': 'product', 'sku': 'wotb_ingame_bundle_best_moment_usd', 'show_contents': True},
        {'slot': 8, 'type': 'product', 'sku': 'wotb_ingame_hot_rich_offer_gold', 'show_contents': True},
        {'slot': 9, 'type': 'product', 'sku': 'wotb_ingame_bundle_first_class_collection_usd', 'show_contents': True},
        {'slot': 10, 'type': 'product', 'sku': 'wotb_ingame_bundle_deadly_duo_usd', 'show_contents': True},
        {'slot': 11, 'type': 'product', 'sku': 'wotb_ingame_tank_skoda_t_56_usd', 'show_contents': True},
        {'slot': 12, 'type': 'product', 'sku': 'wotb_ingame_bundle_star_spangled_squad_usd', 'show_contents': True},
        {'slot': 13, 'type': 'product', 'sku': 'wotb_ingame_tank_ix_char_futur_4_usd', 'show_contents': True},
        {'slot': 14, 'type': 'product', 'sku': 'wotb_ingame_tank_x_kampfpanzer_usd', 'title': 'X Kampfpanzer 50t'},
        {
            'slot': 15,
            'type': 'series',
            'series_key': 'titan_jpanther_ii',
            'title': 'Titan JPanther II 集装箱 系列',
            'skus': [
                'wotb_ingame_container_titan_jpanther_i_x1_usd',
                'wotb_ingame_container_titan_jpanther_i_x2_usd',
                'wotb_ingame_container_titan_jpanther_i_x4_usd',
                'wotb_ingame_container_titan_jpanther_i_x7_usd',
                'wotb_ingame_container_titan_jpanther_i_x10_usd',
                'wotb_ingame_container_titan_jpanther_i_x20_usd',
            ],
        },
        {
            'slot': 16,
            'type': 'series',
            'series_key': 'strangers_squad',
            'title': '陌生人小队系列',
            'skus': [
                'wotb_ingame_bundle_strangers_squad_usd',
                'wotb_ingame_container_lucky_tier_viii_usd',
                'wotb_ingame_container_lucky_tier_viii_x3_usd',
                'wotb_ingame_container_lucky_tier_vii_usd',
                'wotb_ingame_container_lucky_tier_vi_usd',
                'wotb_ingame_container_lucky_tier_v_usd',
            ],
        },
        {'slot': 17, 'type': 'category_series', 'series_key': 'gold', 'title': '金币商品', 'category': 'gold'},
        {'slot': 18, 'type': 'merit_recharge', 'title': '军团功勋充值'},
    ],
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


def _parse_expires_at(value: Any) -> datetime | None:
    text = str(value or '').strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return None


def _is_expired(product: dict[str, Any], now: datetime | None = None) -> bool:
    expires = _parse_expires_at(product.get('expires_at'))
    if not expires:
        return False
    current = now or datetime.now(expires.tzinfo)
    if expires.tzinfo is None:
        current = current.replace(tzinfo=None)
    return expires <= current


def _is_rmb_recharge_product(product: dict[str, Any]) -> bool:
    return str(product.get('price_currency') or 'CNY').strip().upper() == 'CNY'


def _is_catalog_visible_product(product: dict[str, Any]) -> bool:
    if _is_rmb_recharge_product(product):
        return True
    return bool(product.get('display_in_catalog')) and product.get('order_enabled') is False


def is_account_scoped_stock_marker(value: Any) -> bool:
    return bool(ACCOUNT_SCOPED_REMAINING_RE.search(str(value or '').strip()))


def catalog_product_view(product: dict[str, Any]) -> dict[str, Any]:
    row = dict(product)
    if is_account_scoped_stock_marker(row.get('observed_remaining')):
        row.pop('observed_remaining', None)
    for field in ACCOUNT_SCOPED_STOCK_FIELDS:
        if field == 'observed_remaining':
            continue
        row.pop(field, None)
    return row


def product_is_available(product: dict[str, Any], now: datetime | None = None) -> bool:
    return (
        _is_catalog_visible_product(product)
        and str(product.get('status') or 'available') == 'available'
        and not _is_expired(product, now)
    )


def gold_product_group(product: dict[str, Any]) -> str:
    explicit = str(product.get('product_group') or '').strip()
    if explicit:
        return explicit
    sku = str(product.get('sku') or '').casefold()
    name = str(product.get('name') or '').casefold()
    if 'ticket' in sku or '票券' in name or '金票' in name:
        return 'gold_ticket'
    return 'gold'


def gold_product_group_label(group: str) -> str:
    return GOLD_PRODUCT_GROUP_LABELS.get(str(group or '').strip(), str(group or '').strip() or '其他')


def _product_sort_key(product: dict[str, Any]) -> tuple[int, int, float, str]:
    category = str(product.get('category') or '').strip()
    category_idx = CATEGORY_ORDER.index(category) if category in CATEGORY_ORDER else 99
    group_idx = GOLD_PRODUCT_GROUP_ORDER.get(gold_product_group(product), 99) if category == 'gold' else 0
    return (category_idx, group_idx, float(product.get('base_price_cny') or 0), str(product.get('sku') or ''))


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
    if not SHOP_FRONT_PATH.exists():
        data = json.loads(json.dumps(DEFAULT_SHOP_FRONT, ensure_ascii=False))
        data['updated_at'] = now
        _write_json(SHOP_FRONT_PATH, data)


def list_products(category: str | None = None, *, include_unavailable: bool = False) -> list[dict[str, Any]]:
    ensure_defaults()
    raw = _read_json(CATALOG_PATH, {'products': []})
    rows = raw.get('products') if isinstance(raw, dict) else []
    products: list[dict[str, Any]] = []
    now: datetime | None = None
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
        row = catalog_product_view(row)
        expires = _parse_expires_at(row.get('expires_at'))
        product_now = now
        if expires and (product_now is None or product_now.tzinfo != expires.tzinfo):
            product_now = datetime.now(expires.tzinfo)
            now = product_now
        if not include_unavailable and not product_is_available(row, product_now):
            continue
        if row['category'] == 'gold':
            row['product_group'] = gold_product_group(row)
        products.append(row)
    products.sort(key=_product_sort_key)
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


def shop_front_config() -> dict[str, Any]:
    ensure_defaults()
    data = _read_json(SHOP_FRONT_PATH, DEFAULT_SHOP_FRONT)
    return data if isinstance(data, dict) else dict(DEFAULT_SHOP_FRONT)


def shop_front_entries() -> list[dict[str, Any]]:
    config = shop_front_config()
    rows = config.get('entries') if isinstance(config.get('entries'), list) else []
    entries: list[dict[str, Any]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        row = dict(item)
        try:
            row['slot'] = int(row.get('slot') or 0)
        except Exception:
            row['slot'] = 0
        if row['slot'] <= 0:
            continue
        entries.append(row)
    entries.sort(key=lambda item: int(item.get('slot') or 0))
    return entries


def shop_front_entry_by_slot(slot: int | str) -> dict[str, Any] | None:
    try:
        target = int(slot)
    except Exception:
        return None
    for entry in shop_front_entries():
        if int(entry.get('slot') or 0) == target:
            return entry
    return None


def shop_front_series_products(series_key: str) -> list[dict[str, Any]]:
    key = str(series_key or '').strip()
    if not key:
        return []
    for entry in shop_front_entries():
        if str(entry.get('series_key') or '') != key:
            continue
        entry_type = str(entry.get('type') or '').strip()
        products: list[dict[str, Any]] = []
        if entry_type == 'category_series':
            return list_products(str(entry.get('category') or ''))
        for sku in entry.get('skus') if isinstance(entry.get('skus'), list) else []:
            product = get_product(str(sku or ''))
            if product and product_is_available(product):
                products.append(product)
        return products
    return []


def shop_front_collection_standard() -> str:
    config = shop_front_config()
    return str(config.get('collection_standard') or DEFAULT_SHOP_FRONT['collection_standard']).strip()
