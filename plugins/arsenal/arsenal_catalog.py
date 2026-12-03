from __future__ import annotations

# Arsenal business implementation; loaded only through the Arsenal plugin.

import hashlib
import json
import math
import re
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.config_service import get_state_root
from alyx_interaction_runtime.app.time_service import beijing_iso

ARSENAL_DIR = get_state_root() / 'merit' / 'arsenal'
PAYMENT_QR_PATH = ARSENAL_DIR / 'payment_qr.json'
SHOP_FRONT_PATH = ARSENAL_DIR / 'shop_front.json'
OBSOLETE_CATALOG_PATH = ARSENAL_DIR / 'catalog.json'
# Compatibility alias for tests and older tooling; no separate catalog file exists anymore.
CATALOG_PATH = SHOP_FRONT_PATH

CATEGORY_ORDER = ('activity_offer', 'hot', 'discount', 'push', 'resource', 'tank', 'gold', 'esports', 'premium', 'container', 'limited_bundle')
CATEGORY_LABELS = {
    'activity_offer': '活动优惠',
    'hot': '当红爆款',
    'discount': '优惠',
    'push': '推送',
    'resource': '资源',
    'tank': '坦克',
    'gold': '金币/金券',
    'esports': '电竞',
    'premium': '高级账号',
    'container': '集装箱',
    'limited_bundle': '限时礼包',
}
LAUNCH_NOTICE_TITLE = '【铁血军火库｜新品上架】'
LAUNCH_NOTICE_DISCOUNT_LINES = (
    '优惠规则：',
    '- 功勋可抵扣：每 10 功勋抵 1 元，单笔最高抵 5 元',
)
LAUNCH_NOTICE_ORDER_TEXT = '下单方式：需要的车长私聊 Alyx 发“军火库”。登录邮箱、验证码、付款信息不要发群里喵。'
GOLD_PRODUCT_GROUP_ORDER = {
    'gold': 0,
    'gold_ticket': 1,
}
GOLD_PRODUCT_GROUP_LABELS = {
    'gold': '金币',
    'gold_ticket': '金票',
}
SERIES_TITLE_OVERRIDES = {
    'gold_box_push': '金币盒推送',
}
PRODUCT_ROUTING_OVERRIDES: tuple[dict[str, Any], ...] = (
    {
        'match': {
            'sku': 'wotb_ingame_discount_violent_attack_bundle_usd_20260710',
        },
        'category': 'tank',
        'ingame_shop_category_hint': 'tank',
        'shop_category_candidates': ['tank'],
    },
)
PRODUCT_MANUAL_OVERRIDES: tuple[dict[str, Any], ...] = (
    {
        'match': {
            'derived_series_key': '超赞_集装箱',
        },
        'status': 'expired',
        'expires_at': '2026-07-10T00:00:00+08:00',
        'expired_at': '2026-07-10T00:00:00+08:00',
    },
    {
        'match': {
            'sku': 'wotb_anniversary_task_pass_usd',
        },
        'status': 'expired',
        'expires_at': '2026-07-11T00:00:00+08:00',
        'expired_at': '2026-07-11T00:00:00+08:00',
    },
    {
        'match': {
            'sku': 'wotb_anniversary_booster_pass_usd',
        },
        'status': 'expired',
        'expires_at': '2026-07-11T00:00:00+08:00',
        'expired_at': '2026-07-11T00:00:00+08:00',
    },
    {
        'match': {
            'sku': 'wotb_ingame_bundle_custom_elements_gold_usd',
        },
        'status': 'expired',
        'expires_at': '2026-07-11T00:00:00+08:00',
        'expired_at': '2026-07-11T00:00:00+08:00',
    },
    {
        'match': {
            'sku': 'wotb_ingame_resources_champion_choice_usd',
        },
        'status': 'expired',
        'expires_at': '2026-07-11T00:00:00+08:00',
        'expired_at': '2026-07-11T00:00:00+08:00',
    },
)
RETIRED_PRODUCT_TOMBSTONES: dict[str, dict[str, Any]] = {
    'wotb_ingame_discount_awesome_container_x1_usd_20260701': {
        'sku': 'wotb_ingame_discount_awesome_container_x1_usd_20260701',
        'name': '“超赞！”集装箱 x1',
        'category': 'discount',
        'status': 'expired',
        'expires_at': '2026-07-10T00:00:00+08:00',
        'expired_at': '2026-07-10T00:00:00+08:00',
        'source': 'manual_retired_tombstone',
    },
    'wotb_anniversary_task_pass_usd': {
        'sku': 'wotb_anniversary_task_pass_usd',
        'name': '周年庆任务战令',
        'category': 'discount',
        'status': 'expired',
        'expires_at': '2026-07-11T00:00:00+08:00',
        'expired_at': '2026-07-11T00:00:00+08:00',
        'source': 'manual_retired_tombstone',
    },
    'wotb_anniversary_booster_pass_usd': {
        'sku': 'wotb_anniversary_booster_pass_usd',
        'name': '周年庆加速战令',
        'category': 'discount',
        'status': 'expired',
        'expires_at': '2026-07-11T00:00:00+08:00',
        'expired_at': '2026-07-11T00:00:00+08:00',
        'source': 'manual_retired_tombstone',
    },
}
TRAILING_QUANTITY_RE = re.compile(r'(?:\s*(?:x|X|×|乘|[*])\s*\d{1,3})\s*$')
SERIES_QUANTITY_RE = re.compile(r'(?:x|X|×|乘|[*])\s*\d{1,3}\b')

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

# Canonical recharge pricing: interpolate the two user-defined anchors directly
# as CNY price y = K*x + D through (USD 1, CNY 6) and (USD 20, CNY 116).
FIXED_USD_PRICE_FORMULA_CEILING = 20.0
FIXED_USD_PRICE_K = 110 / 19
FIXED_USD_PRICE_D = 4 / 19
# The high-price segment continues the effective rate reached by the anchor
# curve at the ceiling; it is derived here so future anchor changes cannot
# leave a stale second pricing policy behind.
FIXED_USD_RATE_ABOVE_CEILING = round((
    FIXED_USD_PRICE_K * FIXED_USD_PRICE_FORMULA_CEILING + FIXED_USD_PRICE_D
) / FIXED_USD_PRICE_FORMULA_CEILING, 12)
# Legacy constant names remain aliases for integrations that import them.
FIXED_USD_RATE_FORMULA_CEILING = FIXED_USD_PRICE_FORMULA_CEILING
FIXED_USD_RATE_K = FIXED_USD_PRICE_K
FIXED_USD_RATE_D = FIXED_USD_PRICE_D
EUR_TO_USD_PRICE_DIVISOR = 1.20
EBAY_LISTING_EUR_DISCOUNT_RATE = 0.75
FIXED_USD_RATE_PRICING_ANCHOR = 'direct_usd_price_formula_v12'
AUTO_SWEEP_MIN_INTERVAL_SECONDS = 300
_AUTO_SWEEP_LOCK = threading.RLock()
_LAST_AUTO_SWEEP_TS = 0.0
STANDARD_CNY_TO_USD_PRICE_TABLE: tuple[tuple[float, float], ...] = (
    (6.0, 0.99),
    (12.0, 1.99),
    (18.0, 2.99),
    (25.0, 3.99),
    (30.0, 4.99),
    (38.0, 5.99),
    (37.43, 5.99),
    (45.0, 6.99),
    (50.0, 7.99),
    (60.0, 8.99),
    (68.0, 9.99),
    (73.0, 10.99),
    (78.0, 11.99),
    (98.0, 14.99),
    (92.52, 14.99),
    (113.0, 16.99),
    (118.0, 17.99),
    (128.0, 19.99),
    (163.0, 24.99),
    (178.0, 27.99),
    (198.0, 29.99),
    (223.0, 32.99),
    (233.0, 34.99),
    (238.0, 35.99),
    (258.0, 39.99),
    (263.27, 39.99),
    (268.0, 41.99),
    (283.0, 44.99),
    (318.0, 49.99),
    (488.0, 74.99),
    (518.0, 79.99),
    (548.0, 84.99),
    (644.28, 99.99),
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


def fixed_usd_rate_from_usd(usd_price: float | int | str | None) -> float | None:
    """Return the effective CNY/USD rate implied by the canonical price curve."""
    try:
        usd = float(usd_price or 0)
    except (TypeError, ValueError):
        return None
    if usd <= 0:
        return None
    if usd < FIXED_USD_PRICE_FORMULA_CEILING:
        return (FIXED_USD_PRICE_K * usd + FIXED_USD_PRICE_D) / usd
    return FIXED_USD_RATE_ABOVE_CEILING


def fixed_recharge_price_cny_from_usd(usd_price: float | int | str | None) -> int | None:
    try:
        usd = float(usd_price or 0)
    except (TypeError, ValueError):
        return None
    if usd <= 0:
        return None
    if usd < FIXED_USD_PRICE_FORMULA_CEILING:
        # Direct price interpolation; do not convert K/D through the legacy
        # effective-rate formula.
        price_cny = FIXED_USD_PRICE_K * usd + FIXED_USD_PRICE_D
    else:
        price_cny = usd * FIXED_USD_RATE_ABOVE_CEILING
    return math.ceil(price_cny)


def apply_fixed_usd_pricing(product: dict[str, Any]) -> dict[str, Any]:
    row = dict(product)
    cny = fixed_recharge_price_cny_from_usd(row.get('usd_price'))
    if cny is None:
        return row
    row['base_price_cny'] = cny
    row['pricing_anchor'] = FIXED_USD_RATE_PRICING_ANCHOR
    return row


def usd_price_from_eur(eur_price: float | int | str | None) -> float | None:
    try:
        eur = float(eur_price or 0)
    except (TypeError, ValueError):
        return None
    if eur <= 0:
        return None
    raw_usd = eur / EUR_TO_USD_PRICE_DIVISOR
    whole_usd = int(raw_usd)
    if raw_usd - whole_usd > 0.5:
        return round(whole_usd + 0.99, 2)
    return round(raw_usd, 2)


def fixed_recharge_price_cny_from_eur(eur_price: float | int | str | None) -> int | None:
    return fixed_recharge_price_cny_from_usd(usd_price_from_eur(eur_price))


def ebay_listing_price_eur_from_screenshot_eur(eur_price: float | int | str | None) -> float | None:
    try:
        eur = float(eur_price or 0)
    except (TypeError, ValueError):
        return None
    if eur <= 0:
        return None
    return round(eur * EBAY_LISTING_EUR_DISCOUNT_RATE + 1e-9, 2)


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
    'products': [],
    'product_families': [],
    'collection_standard': '军火库优先录入金币:人民币比率≥50的礼包；含限时外观/集装箱/坦克等核心道具的可购买礼包可单独收录。',
    'entries': [
        {'slot': 1, 'type': 'product', 'sku': 'wotb_ingame_pass_advanced_usd'},
        {'slot': 2, 'type': 'product', 'sku': 'wotb_ingame_pass_extended_usd'},
        {'slot': 3, 'type': 'product', 'sku': 'wotb_ingame_subscription_rewards_7d_usd', 'show_contents': True},
        {'slot': 4, 'type': 'product', 'sku': 'wotb_ingame_subscription_essential_bundle_cn', 'show_contents': True},
        {
            'slot': 5,
            'type': 'series',
            'series_key': 'fortune_machine',
            'title': '占卜机系列',
            'skus': [
                'wotb_ingame_fortune_machine_x1_cn',
                'wotb_ingame_fortune_machine_x3_cn',
                'wotb_ingame_fortune_machine_x5_cn',
                'wotb_ingame_fortune_machine_x7_cn',
                'wotb_ingame_fortune_machine_x10_cn',
                'wotb_ingame_fortune_machine_x20_cn',
                'wotb_ingame_fortune_machine_x50_cn',
            ],
        },
        {'slot': 6, 'type': 'product', 'sku': 'wotb_ingame_tank_ix_erich_konzept_i_usd', 'show_contents': True},
        {'slot': 7, 'type': 'category_series', 'series_key': 'gold', 'title': '金币/金券', 'category': 'gold'},
        {'slot': 8, 'type': 'merit_recharge', 'title': '军团功勋充值'},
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


def _apply_product_routing_overrides(product: dict[str, Any]) -> dict[str, Any]:
    row = dict(product)
    sku = str(row.get('sku') or '').strip()
    series_key = str(row.get('series_key') or '').strip()
    for override in PRODUCT_ROUTING_OVERRIDES:
        match = override.get('match') if isinstance(override.get('match'), dict) else {}
        if match.get('sku') and sku != str(match.get('sku') or '').strip():
            continue
        if match.get('series_key') and series_key != str(match.get('series_key') or '').strip():
            continue
        row['category'] = str(override.get('category') or row.get('category') or '').strip()
        row['ingame_shop_category_hint'] = str(
            override.get('ingame_shop_category_hint') or row.get('ingame_shop_category_hint') or row['category']
        ).strip()
        candidates = override.get('shop_category_candidates')
        if isinstance(candidates, list):
            row['shop_category_candidates'] = [str(item or '').strip() for item in candidates if str(item or '').strip()]
        break
    return row


def _apply_product_manual_overrides(product: dict[str, Any]) -> dict[str, Any]:
    row = dict(product)
    sku = str(row.get('sku') or '').strip()
    derived_series_key = str(row.get('series_key') or '').strip() or _series_key_for_name(str(row.get('name') or ''))
    for override in PRODUCT_MANUAL_OVERRIDES:
        match = override.get('match') if isinstance(override.get('match'), dict) else {}
        if match.get('sku') and sku != str(match.get('sku') or '').strip():
            continue
        if match.get('derived_series_key') and derived_series_key != str(match.get('derived_series_key') or '').strip():
            continue
        for key in ('status', 'expires_at', 'expired_at'):
            if key in override:
                row[key] = override[key]
        break
    return row


def _content_items(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value or '').strip()
    return [text] if text else []


def product_category(product: dict[str, Any]) -> str:
    """The backend category is the only catalog and display classification."""
    return str(product.get('category') or '').strip()


def _canonicalize_product_family_metadata(product: dict[str, Any]) -> dict[str, Any]:
    """Repair the legacy key/display double-suffix shape at the catalog owner.

    ``series_key`` is identity while ``family_label`` is display text.  One old
    recorder used an already suffixed label as the key and then suffixed it a
    second time for display.  Only that mechanically provable pair is changed;
    intentional legacy keys that merely end in ``系列`` remain untouched.
    """
    row = dict(product)
    series_key = str(row.get('series_key') or '').strip()
    family_label = str(row.get('family_label') or '').strip()
    if series_key.endswith('系列') and family_label == f'{series_key}系列':
        base = re.sub(r'(?:\s*系列)+\s*$', '', series_key).strip()
        if base:
            row['series_key'] = base
            row['family_label'] = f'{base}系列'
    return row


def catalog_product_view(product: dict[str, Any]) -> dict[str, Any]:
    row = _canonicalize_product_family_metadata(product)
    row = _apply_product_routing_overrides(row)
    row = _apply_product_manual_overrides(row)
    row = apply_fixed_usd_pricing(row)
    if is_account_scoped_stock_marker(row.get('observed_remaining')):
        row.pop('observed_remaining', None)
    for field in ACCOUNT_SCOPED_STOCK_FIELDS:
        if field == 'observed_remaining':
            continue
        row.pop(field, None)
    row.pop('frontend_category', None)
    return row


def _normalized_live_products(
    rows: list[dict[str, Any]],
    *,
    include_unavailable: bool = False,
) -> list[dict[str, Any]]:
    products: list[dict[str, Any]] = []
    now: datetime | None = None
    for item in rows:
        if not isinstance(item, dict):
            continue
        row = dict(item)
        row['category'] = str(row.get('category') or '').strip()
        row['sku'] = str(row.get('sku') or '').strip()
        if not row['sku'] or not row['category']:
            continue
        product_view = catalog_product_view(row)
        expires = _parse_expires_at(product_view.get('expires_at'))
        product_now = now
        if expires and (product_now is None or product_now.tzinfo != expires.tzinfo):
            product_now = datetime.now(expires.tzinfo)
            now = product_now
        if not include_unavailable and not product_is_available(product_view, product_now):
            continue
        if product_view['category'] == 'gold':
            product_view['product_group'] = gold_product_group(product_view)
        products.append(product_view)
    products.sort(key=_product_sort_key)
    return products


def cleanup_obsolete_catalog_file() -> None:
    if OBSOLETE_CATALOG_PATH == SHOP_FRONT_PATH:
        return
    try:
        if OBSOLETE_CATALOG_PATH.exists():
            OBSOLETE_CATALOG_PATH.unlink()
    except OSError:
        pass


def _shop_front_payload() -> dict[str, Any]:
    ensure_defaults()
    raw = _read_json(SHOP_FRONT_PATH, DEFAULT_SHOP_FRONT)
    payload = dict(DEFAULT_SHOP_FRONT)
    if isinstance(raw, dict):
        payload.update(raw)
    raw_entries = payload.get('entries') if isinstance(payload.get('entries'), list) else []
    cleaned_entries = [{key: value for key, value in entry.items() if key != 'frontend_category'}
                       for entry in raw_entries if isinstance(entry, dict)]
    payload['entries'] = cleaned_entries
    raw_products = raw.get('products') if isinstance(raw, dict) else None
    if isinstance(raw_products, list):
        normalized_products = _normalized_live_products(
            [dict(row) for row in raw_products if isinstance(row, dict)],
            include_unavailable=True,
        )
        raw_by_sku = {
            str(row.get('sku') or '').strip(): row
            for row in raw_products if isinstance(row, dict) and str(row.get('sku') or '').strip()
        }
        series_rewrites: dict[str, set[str]] = {}
        for product in normalized_products:
            raw_product = raw_by_sku.get(str(product.get('sku') or '').strip()) or {}
            old_key = str(raw_product.get('series_key') or '').strip()
            new_key = str(product.get('series_key') or '').strip()
            if old_key and new_key and old_key != new_key:
                series_rewrites.setdefault(old_key, set()).add(new_key)
        if series_rewrites:
            rewritten_entries: list[dict[str, Any]] = []
            for entry in cleaned_entries:
                row = dict(entry)
                old_key = str(row.get('series_key') or '').strip()
                replacements = series_rewrites.get(old_key) or set()
                if len(replacements) == 1:
                    new_key = next(iter(replacements))
                    row['series_key'] = new_key
                    if str(row.get('title') or '').strip() == f'{old_key}系列':
                        row['title'] = f'{new_key}系列'
                rewritten_entries.append(row)
            cleaned_entries = rewritten_entries
            payload['entries'] = cleaned_entries
        if normalized_products != raw_products or cleaned_entries != raw_entries:
            payload['products'] = normalized_products
            payload['updated_at'] = beijing_iso()
            _write_json(SHOP_FRONT_PATH, payload)
        else:
            payload['products'] = normalized_products
        return payload
    normalized_products = _normalized_live_products(
        [dict(row) for row in DEFAULT_PRODUCTS],
        include_unavailable=True,
    )
    payload['products'] = normalized_products
    payload['updated_at'] = beijing_iso()
    _write_json(SHOP_FRONT_PATH, payload)
    return payload


def _write_shop_front_payload(payload: dict[str, Any], *, expected_snapshot: bytes | None = None) -> None:
    data = dict(DEFAULT_SHOP_FRONT)
    if isinstance(payload, dict):
        data.update(payload)
    raw_products = data.get('products') if isinstance(data.get('products'), list) else []
    normalized_products = _normalized_live_products(
        [dict(row) for row in raw_products if isinstance(row, dict)],
        include_unavailable=expected_snapshot is not None,
    )
    data['products'] = normalized_products
    data['updated_at'] = beijing_iso()
    if expected_snapshot is None:
        _write_json(SHOP_FRONT_PATH, data)
        return
    with tempfile.TemporaryDirectory(prefix='.shop-front-', dir=SHOP_FRONT_PATH.parent) as directory:
        staged = Path(directory) / SHOP_FRONT_PATH.name
        _write_json(staged, data)
        if SHOP_FRONT_PATH.read_bytes() != expected_snapshot:
            raise ValueError('catalog_review_catalog_changed')
        staged.replace(SHOP_FRONT_PATH)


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


def _shop_front_entry_has_live_products(entry: dict[str, Any], products_by_sku: dict[str, dict[str, Any]]) -> bool:
    entry_type = str(entry.get('type') or '').strip()
    if entry_type == 'merit_recharge':
        return True
    if entry_type == 'product':
        product = products_by_sku.get(str(entry.get('sku') or '').strip())
        return bool(product and product_is_available(product))
    if entry_type == 'category_series':
        category = str(entry.get('category') or '').strip()
        return any(
            product_is_available(product) and str(product.get('category') or '').strip() == category
            for product in products_by_sku.values()
        )
    if entry_type == 'series':
        skus = entry.get('skus') if isinstance(entry.get('skus'), list) else []
        return any(
            product_is_available(products_by_sku.get(str(sku or '').strip()) or {})
            for sku in skus
        )
    return False


def _shop_front_section_key(entry: dict[str, Any], products_by_sku: dict[str, dict[str, Any]]) -> str:
    entry_type = str(entry.get('type') or '').strip()
    if entry_type == 'product':
        product = products_by_sku.get(str(entry.get('sku') or '').strip()) or {}
        return product_category(product)
    if entry_type == 'series':
        categories = {product_category(products_by_sku[sku])
                      for sku in entry.get('skus') or [] if sku in products_by_sku}
        if len(categories) == 1:
            return next(iter(categories))
    return product_category(entry)


def category_sort_index(category: str) -> int:
    return CATEGORY_ORDER.index(category) if category in CATEGORY_ORDER else len(CATEGORY_ORDER)


def _should_include_in_fallback_shop_front(product: dict[str, Any]) -> bool:
    explicit = product.get('show_in_shop_front')
    if explicit is False:
        return False
    if explicit is True:
        return True
    if not product_is_available(product):
        return False
    category = product_category(product)
    shop_hint = str(product.get('ingame_shop_category_hint') or '').strip()
    series_key = str(product.get('series_key') or '').strip() or _series_key_for_name(str(product.get('name') or ''))
    if series_key:
        return True
    if category == 'hot' and (
        str(product.get('source') or '').strip() == 'qqma_recording_product' or shop_hint == 'hot'
    ):
        return True
    if category in {'activity_offer', 'discount', 'push', 'tank', 'container'}:
        return True
    if shop_hint in {'discount', 'tank'}:
        return True
    remaining = product.get('purchase_limit_remaining')
    if remaining not in (None, '') and category in {'hot', 'limited_bundle', 'container'}:
        return True
    return False


def _prune_catalog_products_to_shop_front(
    entries: list[dict[str, Any]],
    products: list[dict[str, Any]],
) -> dict[str, Any]:
    keep_skus: set[str] = set()
    keep_categories: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        entry_type = str(entry.get('type') or '').strip()
        if entry_type == 'product':
            sku = str(entry.get('sku') or '').strip()
            if sku:
                keep_skus.add(sku)
            continue
        if entry_type == 'series':
            for raw in entry.get('skus') if isinstance(entry.get('skus'), list) else []:
                sku = str(raw or '').strip()
                if sku:
                    keep_skus.add(sku)
            continue
        if entry_type == 'category_series':
            category = str(entry.get('category') or '').strip()
            if category:
                keep_categories.add(category)
    kept_products: list[dict[str, Any]] = []
    removed_skus: list[str] = []
    for item in products:
        if not isinstance(item, dict):
            continue
        row = dict(item)
        sku = str(row.get('sku') or '').strip()
        category = str(row.get('category') or '').strip()
        if sku and (sku in keep_skus or category in keep_categories):
            kept_products.append(row)
            continue
        if sku:
            removed_skus.append(sku)
    return {
        'products': kept_products,
        'removed_skus': removed_skus,
    }


def prune_catalog_to_shop_front(*, entries: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    payload = _shop_front_payload()
    products = payload.get('products') if isinstance(payload.get('products'), list) else []
    front_rows = entries if entries is not None else shop_front_config().get('entries')
    normalized_entries = [dict(row) for row in front_rows if isinstance(row, dict)] if isinstance(front_rows, list) else []
    pruned = _prune_catalog_products_to_shop_front(
        normalized_entries,
        [dict(row) for row in products if isinstance(row, dict)] if isinstance(products, list) else [],
    )
    removed_skus = list(pruned.get('removed_skus') or [])
    if not removed_skus:
        return {'changed': False, 'removed_skus': [], 'product_count': len(products if isinstance(products, list) else [])}
    payload['products'] = list(pruned.get('products') or [])
    _write_shop_front_payload(payload)
    return {
        'changed': True,
        'removed_skus': removed_skus,
        'product_count': len(payload['products']),
    }


def sweep_expired_products(*, force: bool = False) -> dict[str, Any]:
    global _LAST_AUTO_SWEEP_TS
    now_ts = time.time()
    with _AUTO_SWEEP_LOCK:
        if not force and _LAST_AUTO_SWEEP_TS and (now_ts - _LAST_AUTO_SWEEP_TS) < AUTO_SWEEP_MIN_INTERVAL_SECONDS:
            return {
                'changed': False,
                'skipped': True,
                'reason': 'rate_limited',
                'expired_skus': [],
                'removed_front_product_skus': [],
                'removed_front_series_keys': [],
                'removed_product_skus': [],
            }
        now_iso = beijing_iso()
        ensure_defaults()
        shop_front_payload = _shop_front_payload()
        products = shop_front_payload.get('products') if isinstance(shop_front_payload.get('products'), list) else []
        changed = False
        expired_skus: list[str] = []
        normalized_products: list[dict[str, Any]] = []
        for item in products if isinstance(products, list) else []:
            if not isinstance(item, dict):
                continue
            row = dict(item)
            if str(row.get('status') or 'available') == 'available' and _is_expired(row):
                row['status'] = 'expired'
                row['expired_at'] = str(row.get('expires_at') or row.get('expired_at') or now_iso)
                row['updated_at'] = now_iso
                changed = True
                sku = str(row.get('sku') or '').strip()
                if sku:
                    expired_skus.append(sku)
            normalized_products.append(row)
        products_by_sku = {
            str(row.get('sku') or '').strip(): row
            for row in normalized_products
            if str(row.get('sku') or '').strip()
        }
        original_entries = shop_front_payload.get('entries') if isinstance(shop_front_payload.get('entries'), list) else []
        removed_front_product_skus: list[str] = []
        removed_front_series_keys: list[str] = []
        new_entries: list[tuple[int, dict[str, Any]]] = []
        for original_index, item in enumerate(original_entries if isinstance(original_entries, list) else []):
            if not isinstance(item, dict):
                continue
            row = dict(item)
            if _shop_front_entry_has_live_products(row, products_by_sku):
                new_entries.append((original_index, row))
                continue
            entry_type = str(row.get('type') or '').strip()
            if entry_type == 'product':
                sku = str(row.get('sku') or '').strip()
                if sku:
                    removed_front_product_skus.append(sku)
            elif entry_type in {'series', 'category_series'}:
                series_key = str(row.get('series_key') or '').strip()
                if series_key:
                    removed_front_series_keys.append(series_key)
            changed = True
        new_entries.sort(key=lambda item: (
            category_sort_index(_shop_front_section_key(item[1], products_by_sku)),
            item[0],
        ))
        normalized_entries = [row for _, row in new_entries]
        for idx, row in enumerate(normalized_entries, start=1):
            if int(row.get('slot') or 0) != idx:
                changed = True
            row['slot'] = idx
        prune_result = _prune_catalog_products_to_shop_front(normalized_entries, normalized_products)
        removed_product_skus = list(prune_result.get('removed_skus') or [])
        if removed_product_skus:
            changed = True
            normalized_products = list(prune_result.get('products') or normalized_products)
        if changed:
            shop_front_payload['entries'] = normalized_entries
            shop_front_payload['products'] = normalized_products
            shop_front_payload['updated_at'] = now_iso
            _write_shop_front_payload(shop_front_payload)
        _LAST_AUTO_SWEEP_TS = now_ts
        return {
            'changed': changed,
            'skipped': False,
            'expired_skus': expired_skus,
            'removed_front_product_skus': removed_front_product_skus,
            'removed_front_series_keys': removed_front_series_keys,
            'removed_product_skus': removed_product_skus,
            'shop_front_entry_count': len(normalized_entries),
        }


def ensure_defaults() -> None:
    now = beijing_iso()
    cleanup_obsolete_catalog_file()
    if not PAYMENT_QR_PATH.exists():
        data = json.loads(json.dumps(DEFAULT_PAYMENT_QR, ensure_ascii=False))
        data['default']['updated_at'] = now
        _write_json(PAYMENT_QR_PATH, {'version': 1, 'payment_qr': data, 'updated_at': now})
    if not SHOP_FRONT_PATH.exists():
        data = json.loads(json.dumps(DEFAULT_SHOP_FRONT, ensure_ascii=False))
        seed_products = []
        for product in DEFAULT_PRODUCTS:
            row = dict(product)
            row.setdefault('updated_at', now)
            seed_products.append(row)
        data['products'] = seed_products
        data['updated_at'] = now
        _write_json(SHOP_FRONT_PATH, data)


def list_products(category: str | None = None, *, include_unavailable: bool = False) -> list[dict[str, Any]]:
    payload = _shop_front_payload()
    rows = payload.get('products') if isinstance(payload.get('products'), list) else []
    products = _normalized_live_products(
        [dict(row) for row in rows if isinstance(row, dict)],
        include_unavailable=include_unavailable,
    )
    if category:
        return [row for row in products if row.get('category') == str(category)]
    return products


def get_product(sku: str) -> dict[str, Any] | None:
    key = str(sku or '').strip()
    if not key:
        return None
    for product in list_products(include_unavailable=True):
        if str(product.get('sku') or '') == key:
            return product
    tombstone = RETIRED_PRODUCT_TOMBSTONES.get(key)
    if isinstance(tombstone, dict):
        return catalog_product_view(tombstone)
    return None


def payment_qr() -> dict[str, Any]:
    ensure_defaults()
    raw = _read_json(PAYMENT_QR_PATH, {'payment_qr': DEFAULT_PAYMENT_QR})
    data = raw.get('payment_qr') if isinstance(raw, dict) else {}
    row = data.get('default') if isinstance(data, dict) else {}
    return dict(row) if isinstance(row, dict) else dict(DEFAULT_PAYMENT_QR['default'])


def category_label(category: str) -> str:
    return CATEGORY_LABELS.get(str(category or '').strip(), str(category or '').strip() or '其他')


def _format_cny(value: Any) -> str:
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return str(value or '').strip()
    if amount.is_integer():
        return str(int(amount))
    return f'{amount:.2f}'.rstrip('0').rstrip('.')


def _slugify(value: str) -> str:
    text = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", str(value or "").strip(), flags=re.UNICODE)
    return re.sub(r"_+", "_", text).strip("_").lower() or "item"


def _normalize_series_title(name: str) -> str:
    text = str(name or "").strip()
    text = TRAILING_QUANTITY_RE.sub("", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip("（）() ").strip()


def _series_key_for_name(name: str) -> str:
    base = _normalize_series_title(name)
    if not SERIES_QUANTITY_RE.search(str(name or "")):
        return ""
    return _slugify(base)


def _series_title(series_key: str, product_name: str) -> str:
    explicit = SERIES_TITLE_OVERRIDES.get(str(series_key or '').strip())
    if explicit:
        return explicit
    return f"{_normalize_series_title(product_name)}系列"


def _product_family_identity(product: dict[str, Any]) -> tuple[str, str]:
    family_key = str(product.get('family_key') or '').strip()
    if family_key:
        return ('family', family_key)
    series_key = str(product.get('series_key') or '').strip() or _series_key_for_name(str(product.get('name') or ''))
    if series_key:
        return ('series', series_key)
    return ('', '')


def _configured_product_family_info(product: dict[str, Any]) -> dict[str, Any]:
    sku = str(product.get('sku') or '').strip()
    name = str(product.get('name') or '').strip()
    payload = _shop_front_payload()
    groups = payload.get('product_families') if isinstance(payload.get('product_families'), list) else []
    for item in groups:
        if not isinstance(item, dict):
            continue
        skus = [str(raw or '').strip() for raw in item.get('skus') if str(raw or '').strip()] if isinstance(item.get('skus'), list) else []
        members = [str(raw or '').strip() for raw in item.get('members') if str(raw or '').strip()] if isinstance(item.get('members'), list) else []
        if (sku and sku in skus) or (name and name in members):
            label = str(item.get('label') or item.get('name') or item.get('key') or '').strip()
            key = str(item.get('key') or item.get('family_key') or '').strip() or _slugify(label or name)
            key = key if ':' in key else f'family:{key}'
            member_names: list[str] = []
            seen_names: set[str] = set()
            for member_sku in skus:
                member = get_product(member_sku) or {}
                member_name = str(member.get('name') or '').strip()
                if member_name and member_name not in seen_names:
                    seen_names.add(member_name)
                    member_names.append(member_name)
            for member_name in members:
                if member_name and member_name not in seen_names:
                    seen_names.add(member_name)
                    member_names.append(member_name)
            if len(member_names) < 2:
                return {}
            return {
                'key': key,
                'label': label or key,
                'members': member_names,
            }
    return {}


def product_family_info(product: dict[str, Any]) -> dict[str, Any]:
    configured_family = _configured_product_family_info(product)
    if configured_family:
        return configured_family
    family_type, family_key = _product_family_identity(product)
    if not family_key:
        return {}
    members: list[dict[str, Any]] = []
    for candidate in list_products():
        if _product_family_identity(candidate) == (family_type, family_key):
            members.append(candidate)
    seen_names: set[str] = set()
    member_names: list[str] = []
    for member in members:
        name = str(member.get('name') or '').strip()
        if not name or name in seen_names:
            continue
        seen_names.add(name)
        member_names.append(name)
    if len(member_names) < 2:
        return {}
    explicit_label = next(
        (
            str(member.get('family_label') or member.get('family_name') or '').strip()
            for member in members
            if str(member.get('family_label') or member.get('family_name') or '').strip()
        ),
        '',
    )
    label = explicit_label or (
        _series_title(family_key, str(product.get('name') or ''))
        if family_type == 'series'
        else family_key
    )
    return {
        'key': f'{family_type}:{family_key}',
        'label': label,
        'members': member_names,
    }


def _unique_image_paths(products: list[dict[str, Any]]) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()
    seen_hashes: set[str] = set()
    for product in products:
        for raw in product.get('image_paths') if isinstance(product.get('image_paths'), list) else []:
            path = str(raw or '').strip()
            if not path or path in seen:
                continue
            digest = _image_content_hash(path)
            if digest and digest in seen_hashes:
                continue
            seen.add(path)
            if digest:
                seen_hashes.add(digest)
            paths.append(path)
    return paths


def _image_content_hash(path: str) -> str:
    try:
        source = Path(path).expanduser()
        if not source.is_file():
            return ''
        return hashlib.sha256(source.read_bytes()).hexdigest()
    except Exception:
        return ''


def _sentence(text: str) -> str:
    value = str(text or '').strip()
    if not value:
        return ''
    return value if value.endswith(('。', '！', '？', '.', '!', '?')) else f'{value}。'


def _launch_notice_products(spec: dict[str, Any]) -> list[dict[str, Any]]:
    skus = spec.get('skus') if isinstance(spec.get('skus'), list) else []
    if not skus and spec.get('sku'):
        skus = [spec.get('sku')]
    products: list[dict[str, Any]] = []
    for sku in skus:
        product = get_product(str(sku or ''))
        if product:
            products.append(product)
    return products


def _entry_contains_sku(entry: dict[str, Any], sku: str) -> bool:
    entry_type = str(entry.get('type') or '').strip()
    if entry_type == 'product':
        return str(entry.get('sku') or '').strip() == sku
    if entry_type == 'series':
        raw_skus = entry.get('skus') if isinstance(entry.get('skus'), list) else []
        return sku in {str(item or '').strip() for item in raw_skus}
    return False


def _series_notice_content(products: list[dict[str, Any]]) -> str:
    for product in products:
        raw_contents = product.get('contents') if isinstance(product.get('contents'), list) else []
        contents = [str(item or '').strip() for item in raw_contents]
        content = '、'.join(item for item in contents if item)
        if content:
            return content
    return ''


def _notice_product_identity(product: dict[str, Any]) -> tuple[str, float]:
    try:
        usd = round(float(product.get('usd_price') or 0), 2)
    except (TypeError, ValueError):
        usd = 0.0
    return (re.sub(r'\s+', ' ', str(product.get('name') or '').strip()).casefold(), usd)


def launch_notice_groups_for_skus(skus: list[str]) -> list[dict[str, Any]]:
    """Build canonical launch-notice specs for new SKUs from the current shop front."""
    pending = [str(sku or '').strip() for sku in skus if str(sku or '').strip()]
    if not pending:
        return []
    groups: list[dict[str, Any]] = []
    used_group_keys: set[str] = set()
    used_product_identities: set[tuple[str, float]] = set()
    for sku in pending:
        product = get_product(sku)
        if not product or not product_is_available(product):
            continue
        product_identity = _notice_product_identity(product)
        if product_identity in used_product_identities:
            continue
        entry = next((row for row in shop_front_entries() if _entry_contains_sku(row, sku)), None)
        if entry and str(entry.get('type') or '').strip() == 'series':
            raw_entry_skus = entry.get('skus') if isinstance(entry.get('skus'), list) else []
            entry_skus = [str(item or '').strip() for item in raw_entry_skus]
            products = [item for item in (get_product(row_sku) for row_sku in entry_skus) if item and product_is_available(item)]
            series_identities = {_notice_product_identity(item) for item in products}
            key = f"series:{str(entry.get('series_key') or '').strip()}:{','.join(sorted(str(item) for item in series_identities))}"
            if key in used_group_keys:
                continue
            if not products:
                continue
            spec = {
                'title': str(entry.get('title') or '').strip() or _series_title(str(entry.get('series_key') or ''), str(products[0].get('name') or '')),
                'skus': [str(item.get('sku') or '').strip() for item in products if str(item.get('sku') or '').strip()],
            }
            content = _series_notice_content(products)
            if content:
                spec['content'] = content
            groups.append(spec)
            used_group_keys.add(key)
            used_product_identities.update(series_identities)
            continue
        key = f'product:{sku}'
        if key in used_group_keys:
            continue
        groups.append({'title': str(product.get('name') or '').strip(), 'sku': sku})
        used_group_keys.add(key)
        used_product_identities.add(product_identity)
    return groups


def format_launch_notice(groups: list[dict[str, Any]], *, include_media: bool = True) -> str:
    """Render the canonical public announcement format for arsenal new arrivals."""
    lines: list[str] = [LAUNCH_NOTICE_TITLE]
    all_products: list[dict[str, Any]] = []
    for spec in groups:
        if not isinstance(spec, dict):
            continue
        products = _launch_notice_products(spec)
        if not products:
            continue
        all_products.extend(products)
        title = str(spec.get('title') or '').strip()
        if not title:
            title = str(products[0].get('name') or '').strip()
        if not title:
            continue
        if len(products) == 1:
            product = products[0]
            label = str(spec.get('label') or title).strip()
            lines.append('')
            lines.append(f'{label}：¥{_format_cny(product.get("base_price_cny"))}')
        else:
            lines.extend(['', title])
            for product in products:
                name = str(product.get('name') or '').strip()
                lines.append(f'- {name}：¥{_format_cny(product.get("base_price_cny"))}')
        content = str(spec.get('content') or '').strip()
        if not content and len(products) == 1:
            product = products[0]
            raw_contents = product.get('contents') if isinstance(product.get('contents'), list) else []
            contents = [str(item or '').strip() for item in raw_contents]
            content = '、'.join(item for item in contents if item)
            remaining = product.get('purchase_limit_remaining')
            if remaining not in (None, ''):
                content = f'{content}；限购剩余 {remaining}' if content else f'限购剩余 {remaining}'
        if content:
            lines.append(f'内容：{_sentence(content)}')
    lines.extend(['', *LAUNCH_NOTICE_DISCOUNT_LINES, '', LAUNCH_NOTICE_ORDER_TEXT])
    if include_media:
        for path in _unique_image_paths(all_products):
            lines.append(f'MEDIA:{path}')
    return '\n'.join(lines).strip()


def shop_front_config() -> dict[str, Any]:
    return _shop_front_payload()


def _fallback_shop_front_entries_from_live_catalog() -> list[dict[str, Any]]:
    live_products = [
        product for product in list_products()
        if str(product.get('category') or '').strip() != 'gold' and _should_include_in_fallback_shop_front(product)
    ]
    live_products.sort(key=_product_sort_key)
    grouped_entries: list[dict[str, Any]] = []
    used_series: set[str] = set()
    for product in live_products:
        sku = str(product.get('sku') or '').strip()
        if not sku:
            continue
        series_key = str(product.get('series_key') or '').strip() or _series_key_for_name(str(product.get('name') or ''))
        if series_key:
            if series_key in used_series:
                continue
            series_rows = [
                row for row in live_products
                if (
                    str(row.get('series_key') or '').strip() or _series_key_for_name(str(row.get('name') or ''))
                ) == series_key
            ]
            series_skus = [str(row.get('sku') or '').strip() for row in series_rows if str(row.get('sku') or '').strip()]
            if len(series_skus) >= 2 and len({product_category(row) for row in series_rows}) == 1:
                grouped_entries.append({
                    'type': 'series',
                    'series_key': series_key,
                    'title': _series_title(series_key, str(product.get('name') or '')),
                    'skus': series_skus,
                    'category': str(product.get('category') or '').strip(),
                })
                used_series.add(series_key)
                continue
        product_entry = {'type': 'product', 'sku': sku}
        contents = product.get('contents')
        has_contents = (
            isinstance(contents, list) and any(str(item or '').strip() for item in contents)
        ) or bool(str(contents or '').strip())
        if has_contents:
            product_entry['show_contents'] = True
        grouped_entries.append(product_entry)
    entries: list[dict[str, Any]] = grouped_entries
    entries.append({'type': 'category_series', 'series_key': 'gold', 'title': '金币/金券', 'category': 'gold'})
    entries.append({'type': 'merit_recharge', 'title': '军团功勋充值'})
    products_by_sku = {str(product.get('sku') or ''): product for product in live_products}
    entries.sort(key=lambda entry: category_sort_index(_shop_front_section_key(entry, products_by_sku)))
    normalized: list[dict[str, Any]] = []
    for idx, entry in enumerate(entries, start=1):
        row = dict(entry)
        row['slot'] = idx
        normalized.append(row)
    return normalized


def _shop_front_needs_live_catalog_rebuild(rows: list[dict[str, Any]]) -> bool:
    live_non_gold = [
        product for product in list_products()
        if str(product.get('category') or '').strip() != 'gold'
    ]
    if not live_non_gold:
        return False
    dynamic_entries = [
        row for row in rows
        if str(row.get('type') or '').strip() in {'product', 'series'}
    ]
    if not dynamic_entries:
        return True
    expected_dynamic_keys = {
        _shop_front_slot_key
        for _shop_front_slot_key in (
            f"series:{entry.get('series_key')}" if str(entry.get('series_key') or '') else f"product:{entry.get('sku')}"
            for entry in _fallback_shop_front_entries_from_live_catalog()
            if str(entry.get('type') or '').strip() in {'product', 'series'}
        )
    }
    current_dynamic_keys = {
        f"series:{row.get('series_key')}" if str(row.get('series_key') or '') else f"product:{row.get('sku')}"
        for row in dynamic_entries
    }
    if current_dynamic_keys != expected_dynamic_keys:
        return True
    products_by_sku = {
        str(product.get('sku') or '').strip(): product
        for product in list_products(include_unavailable=True)
        if str(product.get('sku') or '').strip()
    }
    seen_order: list[int] = [
        category_sort_index(_shop_front_section_key(row, products_by_sku))
        for row in rows
        if str(row.get('type') or '').strip() in {'product', 'series', 'category_series', 'merit_recharge'}
    ]
    if seen_order != sorted(seen_order):
        return True
    for row in dynamic_entries:
        if not _shop_front_entry_has_live_products(row, products_by_sku):
            return True
        if row.get('type') == 'series':
            categories = {product_category(products_by_sku[sku])
                          for sku in row.get('skus') or [] if sku in products_by_sku}
            if len(categories) != 1:
                return True
    split_series_counts: dict[str, int] = {}
    for row in dynamic_entries:
        if str(row.get('type') or '').strip() != 'product':
            continue
        sku = str(row.get('sku') or '').strip()
        if not sku:
            continue
        product = products_by_sku.get(sku)
        if not isinstance(product, dict):
            continue
        if not _should_include_in_fallback_shop_front(product):
            return True
        contents = product.get('contents')
        has_contents = (
            isinstance(contents, list) and any(str(item or '').strip() for item in contents)
        ) or bool(str(contents or '').strip())
        if has_contents and not bool(row.get('show_contents')):
            return True
        series_key = str(product.get('series_key') or '').strip() or _series_key_for_name(str(product.get('name') or ''))
        if not series_key:
            continue
        series_categories = {
            product_category(item) for item in live_non_gold
            if (str(item.get('series_key') or '').strip() or _series_key_for_name(str(item.get('name') or ''))) == series_key
        }
        if len(series_categories) != 1:
            continue
        split_series_counts[series_key] = split_series_counts.get(series_key, 0) + 1
        if split_series_counts[series_key] >= 2:
            return True
    return False


def _self_heal_shop_front_from_live_catalog() -> None:
    config = shop_front_config()
    rows = config.get('entries') if isinstance(config.get('entries'), list) else []
    normalized_rows = [dict(row) for row in rows if isinstance(row, dict)]
    if not _shop_front_needs_live_catalog_rebuild(normalized_rows):
        return
    rebuilt_entries = _fallback_shop_front_entries_from_live_catalog()
    config['entries'] = rebuilt_entries
    config['updated_at'] = beijing_iso()
    _write_json(SHOP_FRONT_PATH, config)
    prune_catalog_to_shop_front(entries=rebuilt_entries)


def shop_front_entries() -> list[dict[str, Any]]:
    _self_heal_shop_front_from_live_catalog()
    config = shop_front_config()
    rows = config.get('entries') if isinstance(config.get('entries'), list) else []
    entries: list[dict[str, Any]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        row = dict(item)
        row.pop('frontend_category', None)
        try:
            row['slot'] = int(row.get('slot') or 0)
        except Exception:
            row['slot'] = 0
        if row['slot'] <= 0:
            continue
        entry_type = str(row.get('type') or '').strip()
        if entry_type == 'product':
            product = get_product(str(row.get('sku') or '').strip())
            if product:
                row['category'] = product_category(product)
        elif entry_type == 'series':
            series_products: list[dict[str, Any]] = []
            for sku in row.get('skus') if isinstance(row.get('skus'), list) else []:
                product = get_product(str(sku or '').strip())
                if product and product_is_available(product):
                    series_products.append(product)
            if series_products:
                row['category'] = product_category(series_products[0])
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
