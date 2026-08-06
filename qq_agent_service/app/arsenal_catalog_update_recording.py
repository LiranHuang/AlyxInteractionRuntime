from __future__ import annotations

import json
import re
import shutil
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
ARSENAL_PRODUCT_IMAGE_ROOT = STATE_DIR / 'arsenal' / 'images'
PRODUCT_IMAGE_SUFFIXES = {'.jpg', '.jpeg', '.png', '.webp'}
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


def usd_price_from_text(value: Any) -> float | None:
    return _usd_price(value)


def _slugify(value: str) -> str:
    text = re.sub(r'[^\w\u4e00-\u9fff-]+', '_', str(value or '').strip(), flags=re.UNICODE)
    return re.sub(r'_+', '_', text).strip('_').lower() or 'product'


def _record_path(run_id: str) -> Path:
    return RUNS_ROOT / _safe_id(run_id) / 'recorded_products.json'


def _recorded_screenshot_path(value: Any) -> str:
    text = str(value or '').strip()
    if not text:
        return ''
    path = Path(text).expanduser()
    if not path.is_file():
        return ''
    if path.suffix.lower() not in PRODUCT_IMAGE_SUFFIXES:
        return ''
    return str(path)


def payload_with_detail_screenshot(payload: dict[str, Any], detail_screenshot_path: Any) -> dict[str, Any]:
    row = dict(payload if isinstance(payload, dict) else {})
    if row.get('detail_screenshot_path') or row.get('screenshot_path') or row.get('image_path'):
        return row
    screenshot_path = _recorded_screenshot_path(detail_screenshot_path)
    if screenshot_path:
        row['detail_screenshot_path'] = screenshot_path
    return row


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
    contents = [
        str(item or '').strip()
        for item in (payload.get('contents') if isinstance(payload.get('contents'), list) else [])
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
        'contents': contents,
        'detail_screenshot_path': _recorded_screenshot_path(
            payload.get('detail_screenshot_path')
            or payload.get('screenshot_path')
            or payload.get('image_path')
        ),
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


def find_existing_product(*, product_title: Any, price_text: Any, source_category: Any) -> dict[str, Any] | None:
    title = str(product_title or '').strip()
    usd = _usd_price(price_text)
    category = _source_category(source_category)
    if not title or usd is None or category not in TARGET_SOURCE_CATEGORIES:
        return None
    products = arsenal_catalog.shop_front_config().get('products')
    if not isinstance(products, list):
        return None
    for item in products:
        if not isinstance(item, dict):
            continue
        if str(item.get('status') or 'available') == 'retired':
            continue
        if str(item.get('category') or '').strip() != category:
            continue
        if str(item.get('name') or '').strip() != title:
            continue
        try:
            item_usd = float(item.get('usd_price') or 0)
        except (TypeError, ValueError):
            item_usd = 0
        if abs(item_usd - usd) < 0.005:
            return dict(item)
    return None


def known_product_summary(*, categories: tuple[str, ...] = TARGET_SOURCE_CATEGORIES) -> list[dict[str, Any]]:
    scoped = set(categories)
    products = arsenal_catalog.shop_front_config().get('products')
    if not isinstance(products, list):
        return []
    rows: list[dict[str, Any]] = []
    for item in products:
        if not isinstance(item, dict):
            continue
        category = str(item.get('category') or '').strip()
        if category not in scoped or str(item.get('status') or 'available') == 'retired':
            continue
        try:
            usd = float(item.get('usd_price') or 0)
        except (TypeError, ValueError):
            usd = 0
        if usd <= 0:
            continue
        rows.append({
            'sku': str(item.get('sku') or '').strip(),
            'category': category,
            'name': str(item.get('name') or '').strip(),
            'usd_price': usd,
        })
    return rows


def _normalize_title(value: Any) -> str:
    return re.sub(r'\s+', ' ', str(value or '').strip()).casefold()


def _record_member_title(value: Any) -> str:
    text = str(value or '').strip()
    if not text:
        return ''
    text = USD_PRICE_RE.sub('', text).strip()
    return re.sub(r'\s+', ' ', text).strip(' -:：')


def _float_price(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _recorded_contents(*, explicit_contents: list[str]) -> list[str]:
    if explicit_contents:
        return explicit_contents
    return []


def _recorded_image_paths(*, detail_screenshot_path: str, sku: str) -> list[str]:
    source = Path(str(detail_screenshot_path or '').strip()).expanduser()
    if not source.is_file() or source.suffix.lower() not in PRODUCT_IMAGE_SUFFIXES:
        return []
    suffix = source.suffix.lower()
    destination = ARSENAL_PRODUCT_IMAGE_ROOT / f'{_slugify(sku)}_detail{suffix}'
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.resolve() != destination.resolve():
            tmp = destination.with_suffix(destination.suffix + '.tmp')
            shutil.copy2(source, tmp)
            tmp.replace(destination)
    except Exception:
        return []
    return [str(destination)]


def _recorded_product_row(
    *,
    title: str,
    usd: float,
    source_category: str,
    labels: list[str],
    explicit_contents: list[str],
    detail_screenshot_path: str,
    remaining_delist_time: str,
    series_key: str = '',
    family_label: str = '',
) -> dict[str, Any]:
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
        'contents': _recorded_contents(explicit_contents=explicit_contents),
        'labels': labels,
        'remaining_delist_time': remaining_delist_time,
        'updated_at': beijing_iso(),
        'server_scope': ['asia', 'eu', 'na'],
    }
    image_paths = _recorded_image_paths(detail_screenshot_path=detail_screenshot_path, sku=sku)
    if image_paths:
        row['image_paths'] = image_paths
    if series_key:
        row['series_key'] = series_key
    if family_label:
        row['family_label'] = family_label
    return row


def _products_from_record(record: dict[str, Any]) -> list[dict[str, Any]]:
    title = str(record.get('product_title') or '').strip()
    source_category = str(record.get('source_category') or '').strip()
    labels = [str(item or '').strip() for item in record.get('labels') if str(item or '').strip()] if isinstance(record.get('labels'), list) else []
    explicit_contents = [str(item or '').strip() for item in record.get('contents') if str(item or '').strip()] if isinstance(record.get('contents'), list) else []
    detail_screenshot_path = _recorded_screenshot_path(record.get('detail_screenshot_path'))
    remaining_delist_time = str(record.get('remaining_delist_time') or '').strip()
    family_members = record.get('family_members') if isinstance(record.get('family_members'), list) else []
    if bool(record.get('is_family_product')) and family_members:
        rows: list[dict[str, Any]] = []
        family_label = re.sub(r'\s*x\d+\s*$', '', title, flags=re.I).strip() or title
        series_key = _slugify(family_label)
        for member in family_members:
            member_title = _record_member_title(member)
            member_usd = _usd_price(member)
            if not member_title or member_usd is None:
                continue
            rows.append(_recorded_product_row(
                title=member_title,
                usd=member_usd,
                source_category=source_category,
                labels=labels,
                explicit_contents=explicit_contents,
                detail_screenshot_path=detail_screenshot_path,
                remaining_delist_time=remaining_delist_time,
                series_key=series_key,
                family_label=f'{family_label}系列',
            ))
        return rows
    usd = float(record.get('usd_price') or 0)
    return [_recorded_product_row(
        title=title,
        usd=usd,
        source_category=source_category,
        labels=labels,
        explicit_contents=explicit_contents,
        detail_screenshot_path=detail_screenshot_path,
        remaining_delist_time=remaining_delist_time,
    )]


def _identity_key(product: dict[str, Any]) -> tuple[str, str, float]:
    return (
        str(product.get('category') or '').strip(),
        _normalize_title(product.get('name')),
        round(_float_price(product.get('usd_price')), 2),
    )


def _preserve_existing_family_metadata(product: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
    row = dict(product)
    for key in ('series_key', 'family_key', 'family_label', 'family_name'):
        value = existing.get(key)
        if value not in (None, ''):
            row[key] = value
    existing_contents = [
        str(item or '').strip()
        for item in (existing.get('contents') if isinstance(existing.get('contents'), list) else [])
        if str(item or '').strip()
    ]
    existing_has_real_contents = any(
        not (
            item == 'WoT Blitz 店内限时美元商品'
            or item == '同系列多档店内美元商品；具体档位和价格见系列菜单'
            or item.startswith('店内标签：')
            or item.startswith('下架倒计时：')
        )
        for item in existing_contents
    )
    row_contents = row.get('contents') if isinstance(row.get('contents'), list) else []
    row_has_contents = any(str(item or '').strip() for item in row_contents)
    if existing_has_real_contents and not row_has_contents:
        row.pop('contents', None)
    existing_image_paths = [
        str(item or '').strip()
        for item in (existing.get('image_paths') if isinstance(existing.get('image_paths'), list) else [])
        if str(item or '').strip()
    ]
    row_image_paths = row.get('image_paths') if isinstance(row.get('image_paths'), list) else []
    row_has_image_paths = any(str(item or '').strip() for item in row_image_paths)
    if existing_image_paths and not row_has_image_paths:
        row.pop('image_paths', None)
    return row


def apply_recorded_run(run_id: str, *, scanned_categories: list[str] | None = None, observed_existing_skus: list[str] | None = None) -> dict[str, Any]:
    path = _record_path(run_id)
    data = _read_json(path, {})
    records = data.get('records') if isinstance(data, dict) and isinstance(data.get('records'), list) else []
    observed_existing = {str(sku or '').strip() for sku in (observed_existing_skus or []) if str(sku or '').strip()}
    if not records and not observed_existing:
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
    existing_by_sku = {str(item.get('sku') or '').strip(): item for item in existing if str(item.get('sku') or '').strip()}
    existing_by_identity: dict[tuple[str, str, float], str] = {}
    for item in existing:
        sku = str(item.get('sku') or '').strip()
        if sku and str(item.get('status') or 'available') != 'retired':
            existing_by_identity.setdefault(_identity_key(item), sku)
    recorded_products: dict[str, dict[str, Any]] = {}
    observed_categories: set[str] = set()
    for item in records:
        if not isinstance(item, dict):
            continue
        for product in _products_from_record(item):
            category = str(product.get('category') or '').strip()
            if category not in categories:
                continue
            observed_categories.add(category)
            matched_sku = existing_by_identity.get(_identity_key(product))
            if matched_sku:
                product = _preserve_existing_family_metadata(product, existing_by_sku.get(matched_sku) or {})
                product['sku'] = matched_sku
            recorded_products[str(product.get('sku') or '')] = product
    updated_skus: list[str] = []
    added_skus: list[str] = []
    next_products: list[dict[str, Any]] = []
    for product in existing:
        sku = str(product.get('sku') or '').strip()
        if sku in recorded_products:
            updated = dict(product)
            updated.update(recorded_products.pop(sku))
            next_products.append(updated)
            updated_skus.append(sku)
            continue
        next_products.append(product)
    for sku, product in recorded_products.items():
        if sku in existing_by_sku:
            updated = dict(existing_by_sku[sku])
            updated.update(product)
            next_products.append(updated)
            updated_skus.append(sku)
            continue
        next_products.append(product)
        added_skus.append(sku)
    payload['products'] = next_products
    payload['last_recording_product_run'] = {
        'run_id': _safe_id(run_id),
        'applied_at': now_iso,
        'scanned_categories': list(categories),
        'record_count': len(records),
        'observed_categories': sorted(observed_categories),
        'removed_skus': [],
        'added_skus': added_skus,
        'updated_skus': updated_skus,
        'observed_existing_skus': sorted(observed_existing),
    }
    arsenal_catalog._write_shop_front_payload(payload)
    arsenal_catalog._self_heal_shop_front_from_live_catalog()
    final_product_count = len(arsenal_catalog.shop_front_config().get('products') or [])
    return {
        'ok': True,
        'run_id': _safe_id(run_id),
        'record_count': len(records),
        'removed_skus': [],
        'added_skus': added_skus,
        'updated_skus': updated_skus,
        'product_count': final_product_count,
    }
