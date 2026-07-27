from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app import arsenal_catalog
from qq_agent_service.app.merit_ledger import STATE_DIR
from qq_agent_service.app.time_service import beijing_iso


RECORDING_ROOT = STATE_DIR / 'arsenal_catalog_update'
RUNS_ROOT = RECORDING_ROOT / 'runs'
STATE_PATH = RECORDING_ROOT / 'scheduler.json'
TARGET_SOURCE_CATEGORIES = ('hot', 'discount', 'tank', 'container')
SOURCE_CATEGORY_ALIASES = {
    '当红爆款': 'hot',
    'hot': 'hot',
    '优惠': 'discount',
    'discount': 'discount',
    '坦克': 'tank',
    'tank': 'tank',
    '集装箱': 'container',
    'container': 'container',
    'popup': 'popup',
}
GOLD_PRICE_RE = re.compile(r'(?:金币|金幣|gold|金券|票券|^\s*[\d,\s]+\s*$)', re.I)
USD_PRICE_RE = re.compile(r'(?:US\s*\$|\$|USD)\s*([0-9]+(?:\.[0-9]{1,2})?)|([0-9]+(?:\.[0-9]{1,2})?)\s*USD', re.I)


def _read_json(path: Path, default: Any) -> Any:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default
    return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    tmp.replace(path)


def _safe_id(value: Any, default: str = 'run') -> str:
    text = str(value or '').strip()
    safe = ''.join(ch if ch.isalnum() or ch in {'-', '_'} else '_' for ch in text)[:96]
    return safe or default


def _source_category(value: Any) -> str:
    return SOURCE_CATEGORY_ALIASES.get(str(value or '').strip(), '')


def _usd_price(value: Any) -> float | None:
    text = str(value or '').strip()
    if not text or GOLD_PRICE_RE.search(text) and not USD_PRICE_RE.search(text):
        return None
    match = USD_PRICE_RE.search(text)
    if not match:
        return None
    raw = match.group(1) or match.group(2)
    try:
        amount = float(raw)
    except (TypeError, ValueError):
        return None
    return amount if amount > 0 else None


def _slugify(value: str) -> str:
    text = re.sub(r'[^\w\u4e00-\u9fff-]+', '_', str(value or '').strip(), flags=re.UNICODE)
    return re.sub(r'_+', '_', text).strip('_').lower() or 'product'


def _record_path(run_id: str) -> Path:
    return RUNS_ROOT / _safe_id(run_id) / 'recorded_products.json'


def _category_for_product(source_category: str, title: str, labels: list[str]) -> str:
    if source_category in TARGET_SOURCE_CATEGORIES:
        return source_category
    text = ' '.join([title, *labels])
    if any(token in text for token in ('坦克', '战车', 'Tank', 'tank')):
        return 'tank'
    if '集装箱' in text or 'container' in text.casefold():
        return 'container'
    return 'discount'


def validate_record(payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    title = str(payload.get('product_title') or payload.get('title') or '').strip()
    if not title:
        return None, 'missing_product_title'
    price_text = str(payload.get('price_text') or payload.get('price') or '').strip()
    usd = _usd_price(price_text)
    if usd is None:
        return None, 'non_usd_or_gold_price'
    source_category = _source_category(payload.get('source_category'))
    if not source_category:
        return None, 'invalid_source_category'
    labels = [
        str(item or '').strip()
        for item in (payload.get('labels') if isinstance(payload.get('labels'), list) else [])
        if str(item or '').strip()
    ]
    is_family = bool(payload.get('is_family_product'))
    family_members = [
        str(item or '').strip()
        for item in (payload.get('family_members') if isinstance(payload.get('family_members'), list) else [])
        if str(item or '').strip()
    ]
    if is_family and not family_members:
        return None, 'family_members_required'
    run_id = _safe_id(payload.get('run_id') or payload.get('task_id') or time.strftime('manual-%Y%m%dT%H%M%SZ', time.gmtime()))
    record = {
        'run_id': run_id,
        'product_title': title,
        'labels': labels,
        'price_text': price_text,
        'usd_price': usd,
        'is_family_product': is_family,
        'family_members': family_members,
        'remaining_delist_time': str(payload.get('remaining_delist_time') or '').strip(),
        'source_category': source_category,
        'recorded_at': datetime.now(timezone.utc).isoformat(),
    }
    return record, ''


def record_product(payload: dict[str, Any]) -> dict[str, Any]:
    record, reason = validate_record(payload if isinstance(payload, dict) else {})
    if not record:
        return {'ok': False, 'recorded': False, 'reason': reason}
    path = _record_path(str(record.get('run_id') or ''))
    data = _read_json(path, {'version': 1, 'records': []})
    records = data.get('records') if isinstance(data, dict) and isinstance(data.get('records'), list) else []
    records.append(record)
    data = {'version': 1, 'run_id': record['run_id'], 'updated_at': beijing_iso(), 'records': records}
    _write_json(path, data)
    return {
        'ok': True,
        'recorded': True,
        'run_id': record['run_id'],
        'record_count': len(records),
        'product_title': record['product_title'],
        'source_category': record['source_category'],
    }


def recorded_source_categories(run_id: str) -> list[str]:
    path = _record_path(run_id)
    data = _read_json(path, {})
    records = data.get('records') if isinstance(data, dict) and isinstance(data.get('records'), list) else []
    categories = {
        _source_category(item.get('source_category'))
        for item in records
        if isinstance(item, dict) and _source_category(item.get('source_category')) in TARGET_SOURCE_CATEGORIES
    }
    return sorted(categories)


def _product_from_record(record: dict[str, Any]) -> dict[str, Any]:
    title = str(record.get('product_title') or '').strip()
    source_category = str(record.get('source_category') or '').strip()
    labels = [str(item or '').strip() for item in record.get('labels') if str(item or '').strip()] if isinstance(record.get('labels'), list) else []
    usd = float(record.get('usd_price') or 0)
    category = _category_for_product(source_category, title, labels)
    sku = f'wotb_auto_{category}_{_slugify(title)}_usd'
    cny = arsenal_catalog.fixed_recharge_price_cny_from_usd(usd)
    row: dict[str, Any] = {
        'sku': sku,
        'name': title,
        'category': category,
        'frontend_category': category,
        'ingame_shop_category_hint': category,
        'shop_category_candidates': [category],
        'usd_price': usd,
        'base_price_cny': cny if cny is not None else round(usd * 6.0, 2),
        'status': 'available',
        'source': 'qqma_recording_product',
        'source_detail': 'QQMA 主控军火库扫描记录',
        'labels': labels,
        'remaining_delist_time': str(record.get('remaining_delist_time') or '').strip(),
        'updated_at': beijing_iso(),
        'server_scope': ['asia', 'eu', 'na'],
    }
    family_members = record.get('family_members') if isinstance(record.get('family_members'), list) else []
    if bool(record.get('is_family_product')) and family_members:
        row['family_key'] = f'family_{_slugify(title)}'
        row['family_members'] = [str(item or '').strip() for item in family_members if str(item or '').strip()]
    return row


def apply_recorded_run(run_id: str, *, scanned_categories: list[str] | None = None) -> dict[str, Any]:
    path = _record_path(run_id)
    data = _read_json(path, {})
    records = data.get('records') if isinstance(data, dict) and isinstance(data.get('records'), list) else []
    if not records:
        return {
            'ok': False,
            'run_id': _safe_id(run_id),
            'reason': 'no_recorded_products',
            'record_count': 0,
            'removed_skus': [],
            'added_skus': [],
            'updated_skus': [],
            'product_count': len(arsenal_catalog.shop_front_config().get('products') or []),
        }
    categories = tuple(scanned_categories or list(TARGET_SOURCE_CATEGORIES))
    now_iso = beijing_iso()
    payload = arsenal_catalog.shop_front_config()
    products = payload.get('products') if isinstance(payload.get('products'), list) else []
    existing = [dict(item) for item in products if isinstance(item, dict)]
    recorded_products: dict[str, dict[str, Any]] = {}
    observed_categories: set[str] = set()
    for item in records:
        if not isinstance(item, dict):
            continue
        product = _product_from_record(item)
        category = str(product.get('category') or '').strip()
        if category not in categories:
            continue
        recorded_products[str(product.get('sku') or '')] = product
        observed_categories.add(category)
    scoped_categories = set(categories)
    next_products: list[dict[str, Any]] = []
    removed_skus: list[str] = []
    updated_skus: list[str] = []
    added_skus: list[str] = []
    for product in existing:
        sku = str(product.get('sku') or '').strip()
        category = str(product.get('category') or '').strip()
        if category in scoped_categories and sku not in recorded_products:
            removed_skus.append(sku)
            retired = dict(product)
            retired['status'] = 'retired'
            retired['retired_at'] = now_iso
            retired['retired_by'] = 'qqma_recording_product_scope_reconcile'
            continue
        if sku in recorded_products:
            updated = dict(product)
            updated.update(recorded_products.pop(sku))
            next_products.append(updated)
            updated_skus.append(sku)
            continue
        next_products.append(product)
    for sku, product in recorded_products.items():
        next_products.append(product)
        added_skus.append(sku)
    payload['products'] = next_products
    payload['last_recording_product_run'] = {
        'run_id': _safe_id(run_id),
        'applied_at': now_iso,
        'scanned_categories': list(categories),
        'record_count': len(records),
        'observed_categories': sorted(observed_categories),
        'removed_skus': removed_skus,
        'added_skus': added_skus,
        'updated_skus': updated_skus,
    }
    arsenal_catalog._write_shop_front_payload(payload)
    return {
        'ok': True,
        'run_id': _safe_id(run_id),
        'record_count': len(records),
        'removed_skus': removed_skus,
        'added_skus': added_skus,
        'updated_skus': updated_skus,
        'product_count': len(next_products),
    }
