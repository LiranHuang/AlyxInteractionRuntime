from __future__ import annotations

import json
import re
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app import arsenal_catalog
from qq_agent_service.app.merit_ledger import STATE_DIR
from qq_agent_service.app.time_service import BEIJING_TZ, beijing_iso, beijing_now


RECORDING_ROOT = STATE_DIR / 'arsenal_catalog_update'
RUNS_ROOT = RECORDING_ROOT / 'runs'
STATE_PATH = RECORDING_ROOT / 'scheduler.json'
ARSENAL_PRODUCT_IMAGE_ROOT = STATE_DIR / 'arsenal' / 'images'
PRODUCT_IMAGE_SUFFIXES = {'.jpg', '.jpeg', '.png', '.webp'}
TARGET_SOURCE_CATEGORIES = ('hot', 'discount', 'tank', 'container')
PUSH_SOURCE_CATEGORY = 'popup'
RECORDED_SOURCE_CATEGORIES = (*TARGET_SOURCE_CATEGORIES, PUSH_SOURCE_CATEGORY)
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
    'push': PUSH_SOURCE_CATEGORY,
    '推送': PUSH_SOURCE_CATEGORY,
}
GOLD_PRICE_RE = re.compile(r'(?:金币|金幣|gold|金券|票券|^\s*[\d,\s]+\s*$)', re.I)
USD_PRICE_RE = re.compile(r'(?:US\s*[$＄]|[$＄]|USD)\s*([0-9]+(?:\.[0-9]{1,2})?)|([0-9]+(?:\.[0-9]{1,2})?)\s*USD', re.I)
EUR_PRICE_RE = re.compile(r'(?:€|EUR)\s*([0-9]+(?:[\.,][0-9]{1,2})?)|([0-9]+(?:[\.,][0-9]{1,2})?)\s*(?:€|EUR)', re.I)
DELTA_DAYS_RE = re.compile(r'(\d+(?:\.\d+)?)\s*(?:天|日|d|day|days)', re.I)
DELTA_HOURS_RE = re.compile(r'(\d+(?:\.\d+)?)\s*(?:小时|小時|时|時|h|hr|hrs|hour|hours)', re.I)
DELTA_MINUTES_RE = re.compile(r'(\d+(?:\.\d+)?)\s*(?:分钟|分鐘|分|m|min|mins|minute|minutes)', re.I)
ISO_DATE_RE = re.compile(r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ T](\d{1,2})(?::(\d{1,2}))?)?')
CHINESE_DATE_RE = re.compile(r'(?:(\d{4})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?(?:\s*(\d{1,2})\s*(?:[:：点时時])\s*(\d{1,2})?)?')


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


def bind_catalog_run(payload: dict[str, Any], *, active_run_id: str) -> dict[str, Any]:
    """Bind scan-time recordings to the catalog run that owns apply/publish."""
    bound = dict(payload)
    canonical_run_id = str(active_run_id or '').strip()
    if canonical_run_id:
        # The public tool deliberately does not expose run_id. An active scan
        # therefore owns the recording even if a stale internal caller value is
        # present; without an active scan, validate_record keeps manual fallback.
        bound['run_id'] = canonical_run_id
    return bound


def _parse_price_amount(value: Any) -> float | None:
    try:
        amount = float(str(value or '').strip().replace(',', '.'))
    except (TypeError, ValueError):
        return None
    return amount if amount > 0 else None


def _usd_price(value: Any) -> float | None:
    text = str(value or '').strip()
    if not text or GOLD_PRICE_RE.search(text) and not USD_PRICE_RE.search(text):
        return None
    match = USD_PRICE_RE.search(text)
    if not match:
        return None
    raw = match.group(1) or match.group(2)
    return _parse_price_amount(raw)


def _eur_price(value: Any) -> float | None:
    text = str(value or '').strip()
    if not text:
        return None
    match = EUR_PRICE_RE.search(text)
    if not match:
        return None
    return _parse_price_amount(match.group(1) or match.group(2))


def _price_fact(value: Any) -> dict[str, Any] | None:
    usd = _usd_price(value)
    if usd is not None:
        return {'source_currency': 'USD', 'usd_price': usd}
    eur = _eur_price(value)
    if eur is None:
        return None
    usd_from_eur = arsenal_catalog.usd_price_from_eur(eur)
    if usd_from_eur is None:
        return None
    ebay_eur = arsenal_catalog.ebay_listing_price_eur_from_screenshot_eur(eur)
    return {
        'source_currency': 'EUR',
        'eur_price': eur,
        'usd_price': usd_from_eur,
        'ebay_listing_price_eur': ebay_eur,
    }


MAX_FAMILY_NAVIGATION_COUNT = 24


def normalize_family_member(value: Any, *, allow_missing_screenshot: bool = False) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(value, dict):
        return None, 'family_member_must_be_object'
    if allow_missing_screenshot and not {'title', 'price_text', 'contents', 'labels', 'remaining_delist_time'}.issubset(value):
        return None, 'family_member_required_fields_missing'
    title = str(value.get('title') or value.get('product_title') or '').strip()
    if not title:
        return None, 'family_member_missing_title'
    price_text = str(value.get('price_text') or value.get('price') or '').strip()
    if _price_fact(price_text) is None:
        return None, 'family_member_invalid_price'
    screenshot_path = _recorded_screenshot_path(
        value.get('screenshot_path') or value.get('detail_screenshot_path') or value.get('image_path')
    )
    if not screenshot_path and not allow_missing_screenshot:
        return None, 'family_member_missing_screenshot'
    return {
        'title': title,
        'price_text': price_text,
        'contents': [
            str(item or '').strip()
            for item in (value.get('contents') if isinstance(value.get('contents'), list) else [])
            if str(item or '').strip()
        ],
        'labels': [
            str(item or '').strip()
            for item in (value.get('labels') if isinstance(value.get('labels'), list) else [])
            if str(item or '').strip()
        ],
        'remaining_delist_time': str(value.get('remaining_delist_time') or '').strip(),
        'screenshot_path': screenshot_path,
    }, ''


def family_member_key(value: dict[str, Any]) -> str:
    title = re.sub(r'\s+', ' ', str(value.get('title') or '').strip()).casefold()
    fact = _price_fact(value.get('price_text'))
    usd = float(fact.get('usd_price') or 0) if fact else 0
    return f'{title}|{usd:.2f}'


def normalize_family_members(values: Any, *, allow_missing_screenshot: bool = False) -> tuple[list[dict[str, Any]] | None, str]:
    if not isinstance(values, list) or not values:
        return None, 'family_members_required'
    members: list[dict[str, Any]] = []
    keys: set[str] = set()
    for value in values:
        member, reason = normalize_family_member(value, allow_missing_screenshot=allow_missing_screenshot)
        if not member:
            return None, reason
        key = family_member_key(member)
        if key in keys:
            return None, 'duplicate_family_member'
        keys.add(key)
        members.append(member)
    return members, ''


def _expires_at_from_delist_text(value: Any, *, now: datetime | None = None) -> str:
    text = str(value or '').strip()
    if not text:
        return ''
    base = now or beijing_now()
    if base.tzinfo is None:
        base = base.replace(tzinfo=BEIJING_TZ)

    iso_match = ISO_DATE_RE.search(text)
    if iso_match:
        year, month, day, hour, minute = iso_match.groups()
        try:
            return datetime(
                int(year),
                int(month),
                int(day),
                int(hour or 0),
                int(minute or 0),
                tzinfo=base.tzinfo,
            ).isoformat(timespec='seconds')
        except ValueError:
            return ''

    chinese_match = CHINESE_DATE_RE.search(text)
    if chinese_match:
        year_raw, month, day, hour, minute = chinese_match.groups()
        year = int(year_raw) if year_raw else base.year
        try:
            candidate = datetime(
                year,
                int(month),
                int(day),
                int(hour or 0),
                int(minute or 0),
                tzinfo=base.tzinfo,
            )
        except ValueError:
            candidate = None
        if candidate is not None:
            if not year_raw and candidate < base - timedelta(days=1):
                try:
                    candidate = candidate.replace(year=candidate.year + 1)
                except ValueError:
                    return ''
            return candidate.isoformat(timespec='seconds')

    days = sum(float(match.group(1)) for match in DELTA_DAYS_RE.finditer(text))
    hours = sum(float(match.group(1)) for match in DELTA_HOURS_RE.finditer(text))
    minutes = sum(float(match.group(1)) for match in DELTA_MINUTES_RE.finditer(text))
    if days or hours or minutes:
        expires = base + timedelta(days=days, hours=hours, minutes=minutes)
        return expires.isoformat(timespec='seconds')
    return ''


def usd_price_from_text(value: Any) -> float | None:
    fact = _price_fact(value)
    if not fact:
        return None
    try:
        return float(fact.get('usd_price') or 0)
    except (TypeError, ValueError):
        return None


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


def _price_matches(left: Any, right: Any) -> bool:
    left_fact = _price_fact(left)
    right_fact = _price_fact(right)
    if not left_fact or not right_fact:
        return str(left or '').strip() == str(right or '').strip()
    return abs(float(left_fact.get('usd_price') or 0) - float(right_fact.get('usd_price') or 0)) < 0.005


def _detail_capture_matches_payload(payload: dict[str, Any], capture: dict[str, Any]) -> bool:
    title = str(payload.get('product_title') or payload.get('title') or '').strip()
    capture_title = str(capture.get('product_title') or '').strip()
    if title and capture_title and title != capture_title:
        return False
    source_category = _source_category(payload.get('source_category'))
    capture_category = _source_category(capture.get('source_category'))
    if source_category and capture_category and source_category != capture_category:
        return False
    price_text = str(payload.get('price_text') or payload.get('price') or '').strip()
    capture_price = str(capture.get('price_text') or '').strip()
    if price_text and capture_price and not _price_matches(price_text, capture_price):
        return False
    return True


def _payload_with_current_page_fact_screenshot(payload: dict[str, Any]) -> dict[str, Any]:
    row = dict(payload if isinstance(payload, dict) else {})
    all_visible = bool(row.get('is_family_product')) and str(row.get('family_display_mode') or '').strip() == 'all_visible'
    if not all_visible and (row.get('detail_screenshot_path') or row.get('screenshot_path') or row.get('image_path')):
        return row
    if all_visible:
        # all_visible evidence is backend-authoritative: discard every caller path
        # before resolving the current detail capture.
        row.pop('detail_screenshot_path', None)
        row.pop('screenshot_path', None)
        row.pop('image_path', None)
    run_id = str(row.get('run_id') or row.get('task_id') or '').strip()
    if not run_id:
        try:
            from qq_agent_service.app import arsenal_catalog_update_runner
            run_id = arsenal_catalog_update_runner.active_run_id()
        except Exception:
            run_id = ''
    if not run_id:
        return row
    try:
        from qq_agent_service.app import arsenal_catalog_update_runner
        paths = arsenal_catalog_update_runner.artifact_paths(run_id)
        # The product-detail capture is usable only when the current page fact
        # proves it is the same frame. A stale last capture is never a fallback.
        detail_capture = _read_json(paths.get('last_product_detail_capture'), {}) if paths.get('last_product_detail_capture') else {}
        page_fact_path = paths.get('page_fact')
        current_fact = _read_json(page_fact_path, {}) if page_fact_path else {}
        detail_path = str(detail_capture.get('screenshot_path') or detail_capture.get('image_path') or '').strip() if isinstance(detail_capture, dict) else ''
        current_path = str(current_fact.get('screenshot_path') or current_fact.get('image_path') or '').strip() if isinstance(current_fact, dict) else ''
        page_fact = detail_capture if (
            isinstance(detail_capture, dict)
            and isinstance(current_fact, dict)
            and detail_path
            and current_path
            and detail_path == current_path
        ) else current_fact
    except Exception:
        page_fact = {}
    if not isinstance(page_fact, dict):
        if all_visible:
            row['_family_current_detail_screenshot_error'] = 'family_current_detail_screenshot_required'
        return row
    if str(page_fact.get('page_type') or '').strip() != 'product_detail_page':
        if all_visible:
            row['_family_current_detail_screenshot_error'] = 'family_current_detail_screenshot_required'
        page_fact = {}
    screenshot_path = _recorded_screenshot_path(page_fact.get('screenshot_path') or page_fact.get('image_path'))
    if screenshot_path:
        row['detail_screenshot_path'] = screenshot_path
        return row
    if all_visible:
        row['_family_current_detail_screenshot_error'] = 'family_current_detail_screenshot_required'
    # No independent last-capture fallback: without a current-frame proof the
    # caller must be rejected rather than bound to a historical screenshot.
    return row


def _category_for_product(source_category: str, title: str, labels: list[str]) -> str:
    if source_category == PUSH_SOURCE_CATEGORY:
        return 'push'
    text = ' '.join([title, *labels])
    if any(token in text for token in ('坦克', '战车', 'Tank', 'tank')):
        return 'tank'
    if '集装箱' in text or 'container' in text.casefold():
        return 'container'
    if source_category in TARGET_SOURCE_CATEGORIES:
        return source_category
    return 'discount'


def validate_record(payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    title = str(payload.get('product_title') or payload.get('title') or '').strip()
    if not title:
        return None, 'missing_product_title'
    is_family = bool(payload.get('is_family_product'))
    family_display_mode = str(payload.get('family_display_mode') or '').strip()
    all_visible = is_family and family_display_mode == 'all_visible'
    if all_visible and not re.search(r'系列\s*$', title):
        return None, 'all_visible_product_title_must_be_series'
    price_text = str(payload.get('price_text') or payload.get('price') or '').strip()
    if all_visible and price_text:
        return None, 'all_visible_top_level_price_must_be_empty'
    price = (_price_fact(price_text) if price_text else None) or {}
    if not all_visible and not price:
        return None, 'non_usd_or_eur_or_gold_price'
    if not all_visible and str(price.get('source_currency') or '') != 'USD':
        return None, 'ordinary_product_requires_usd_price'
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
    if is_family and family_display_mode == 'all_visible' and payload.get('_family_current_detail_screenshot_error'):
        return None, str(payload.get('_family_current_detail_screenshot_error'))
    raw_family_members = payload.get('family_members')
    family_members: list[Any] = []
    if is_family:
        if family_display_mode not in {'all_visible', 'paged_next'}:
            return None, 'family_display_mode_required'
        normalized_members, family_reason = normalize_family_members(
            raw_family_members,
            # Screenshot binding is backend plumbing, not QQMA family semantics.
            allow_missing_screenshot=True,
        )
        if normalized_members is None:
            return None, family_reason
        family_members = normalized_members
    elif 'family_display_mode' in payload:
        return None, 'family_display_mode_for_non_family'
    elif 'family_members' in payload:
        return None, 'family_members_for_non_family'
    run_id = _safe_id(payload.get('run_id') or payload.get('task_id') or time.strftime('manual-%Y%m%dT%H%M%SZ', time.gmtime()))
    remaining_delist_time = str(payload.get('remaining_delist_time') or '').strip()
    expires_at = str(
        payload.get('expires_at')
        or payload.get('delist_at')
        or payload.get('delist_date')
        or ''
    ).strip() or _expires_at_from_delist_text(remaining_delist_time)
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
        'source_price_currency': price.get('source_currency'),
        'usd_price': price.get('usd_price'),
        'is_family_product': is_family,
        'family_display_mode': family_display_mode,
        'family_members': family_members,
        'remaining_delist_time': remaining_delist_time,
        'source_category': source_category,
        'recorded_at': datetime.now(timezone.utc).isoformat(),
    }
    if is_family and family_display_mode == 'all_visible':
        bound_screenshot = str(record.get('detail_screenshot_path') or '').strip()
        if not bound_screenshot:
            return None, 'family_missing_current_detail_screenshot'
        for member in family_members:
            member['screenshot_path'] = bound_screenshot
    if expires_at:
        record['expires_at'] = expires_at
    if price.get('eur_price') is not None:
        record['eur_price'] = price.get('eur_price')
    if price.get('ebay_listing_price_eur') is not None:
        record['ebay_listing_price_eur'] = price.get('ebay_listing_price_eur')
    return record, ''


def _same_run_record_conflict(records: list[Any], record: dict[str, Any]) -> dict[str, Any] | None:
    title = re.sub(r'\s+', ' ', str(record.get('product_title') or '').strip()).casefold()
    title_base = re.sub(r'\s*[x×]\s*\d+\s*$', '', title, flags=re.I).strip()
    source_category = _source_category(record.get('source_category'))
    for item in records:
        if not isinstance(item, dict) or not _price_matches(item.get('price_text'), record.get('price_text')):
            continue
        if _source_category(item.get('source_category')) != source_category:
            continue
        existing_title = re.sub(r'\s+', ' ', str(item.get('product_title') or '').strip()).casefold()
        if existing_title == title:
            return {'reason': 'duplicate_recorded_product', 'existing_product_title': item.get('product_title')}
        existing_base = re.sub(r'\s*[x×]\s*\d+\s*$', '', existing_title, flags=re.I).strip()
        if title_base and existing_base == title_base:
            return {
                'reason': 'recorded_product_quantity_conflict',
                'existing_product_title': item.get('product_title'),
                'existing_price_text': item.get('price_text'),
            }
    return None


def record_product(payload: dict[str, Any]) -> dict[str, Any]:
    record, reason = validate_record(_payload_with_current_page_fact_screenshot(payload if isinstance(payload, dict) else {}))
    if not record:
        return {'ok': False, 'recorded': False, 'reason': reason}
    from qq_agent_service.app import arsenal_catalog_update_runner
    pending_validation = arsenal_catalog_update_runner.validate_recording_product_against_awaiting(
        str(record.get('run_id') or ''),
        record,
    )
    if not pending_validation.get('ok'):
        return {'ok': False, 'recorded': False, **pending_validation}
    path = _record_path(str(record.get('run_id') or ''))
    data = _read_json(path, {'version': 1, 'records': []})
    records = data.get('records') if isinstance(data, dict) and isinstance(data.get('records'), list) else []
    conflict = _same_run_record_conflict(records, record)
    if conflict:
        return {'ok': False, 'recorded': False, **conflict}
    records.append(record)
    data = {'version': 1, 'run_id': record['run_id'], 'updated_at': beijing_iso(), 'records': records}
    _write_json(path, data)
    try:
        arsenal_catalog_update_runner.clear_awaiting_product_recording(str(record.get('run_id') or ''), record)
    except Exception:
        pass
    return {
        'ok': True,
        'recorded': True,
        'run_id': record['run_id'],
        'record_count': len(records),
        'product_title': record['product_title'],
        'source_category': record['source_category'],
        'expires_at': record.get('expires_at') or '',
    }


def recorded_source_categories(run_id: str) -> list[str]:
    path = _record_path(run_id)
    data = _read_json(path, {})
    records = data.get('records') if isinstance(data, dict) and isinstance(data.get('records'), list) else []
    categories = {
        _source_category(item.get('source_category'))
        for item in records
        if isinstance(item, dict) and _source_category(item.get('source_category')) in RECORDED_SOURCE_CATEGORIES
    }
    return sorted(categories)


def run_already_recorded_product(run_id: str, *, product_title: Any, price_text: Any) -> bool:
    """Return whether this run already recorded the same visible title and cash price."""
    title = re.sub(r'\s+', ' ', str(product_title or '').strip()).casefold()
    price = _price_fact(price_text)
    if not title or price is None:
        return False
    data = _read_json(_record_path(run_id), {})
    records = data.get('records') if isinstance(data, dict) and isinstance(data.get('records'), list) else []
    for item in records:
        if not isinstance(item, dict):
            continue
        recorded_title = re.sub(r'\s+', ' ', str(item.get('product_title') or '').strip()).casefold()
        if recorded_title == title and _price_matches(item.get('price_text'), price_text):
            return True
    return False


def recorded_run_product_summaries(run_id: str) -> list[dict[str, str]]:
    data = _read_json(_record_path(run_id), {})
    records = data.get('records') if isinstance(data, dict) and isinstance(data.get('records'), list) else []
    return [
        {
            'product_title': str(item.get('product_title') or '').strip(),
            'price_text': str(item.get('price_text') or '').strip(),
        }
        for item in records
        if isinstance(item, dict) and str(item.get('product_title') or '').strip()
    ]


def find_existing_product(*, product_title: Any, price_text: Any, source_category: Any) -> dict[str, Any] | None:
    title = str(product_title or '').strip()
    price = _price_fact(price_text)
    category = _source_category(source_category)
    if not title or price is None or category not in TARGET_SOURCE_CATEGORIES:
        return None
    usd = float(price.get('usd_price') or 0)
    eur = price.get('eur_price')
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
        if eur is not None:
            try:
                item_eur = float(item.get('eur_price') or 0)
            except (TypeError, ValueError):
                item_eur = 0
            if item_eur and abs(item_eur - float(eur)) < 0.005:
                return dict(item)
        if abs(item_usd - usd) < 0.005:
            return dict(item)
    for item in products:
        if not isinstance(item, dict):
            continue
        if str(item.get('status') or 'available') == 'retired':
            continue
        if str(item.get('category') or '').strip() not in TARGET_SOURCE_CATEGORIES:
            continue
        if str(item.get('name') or '').strip() != title:
            continue
        try:
            item_usd = float(item.get('usd_price') or 0)
        except (TypeError, ValueError):
            item_usd = 0
        if eur is not None:
            try:
                item_eur = float(item.get('eur_price') or 0)
            except (TypeError, ValueError):
                item_eur = 0
            if item_eur and abs(item_eur - float(eur)) < 0.005:
                return dict(item)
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
    text = EUR_PRICE_RE.sub('', text).strip()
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


def _recorded_image_paths(*, detail_screenshot_path: str, image_owner_key: str) -> list[str]:
    source = Path(str(detail_screenshot_path or '').strip()).expanduser()
    if not source.is_file() or source.suffix.lower() not in PRODUCT_IMAGE_SUFFIXES:
        return []
    suffix = source.suffix.lower()
    destination = ARSENAL_PRODUCT_IMAGE_ROOT / f'{_slugify(image_owner_key)}_detail{suffix}'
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
    expires_at: str = '',
    series_key: str = '',
    family_label: str = '',
    source_price_currency: str = 'USD',
    eur_price: float | None = None,
    ebay_listing_price_eur: float | None = None,
    image_owner_key: str = '',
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
        'source_price_currency': source_price_currency,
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
    if source_category == PUSH_SOURCE_CATEGORY:
        row['ingame_shop_category_hint'] = 'push'
        row['shop_category_candidates'] = ['push']
        row['show_in_shop_front'] = True
    if expires_at:
        row['expires_at'] = expires_at
    image_paths = _recorded_image_paths(
        detail_screenshot_path=detail_screenshot_path,
        image_owner_key=image_owner_key or sku,
    )
    if image_paths:
        row['image_paths'] = image_paths
    if series_key:
        row['series_key'] = series_key
    if family_label:
        row['family_label'] = family_label
    if eur_price is not None:
        row['eur_price'] = eur_price
    if ebay_listing_price_eur is not None:
        row['ebay_listing_price_eur'] = ebay_listing_price_eur
    return row


def _products_from_record(record: dict[str, Any]) -> list[dict[str, Any]]:
    title = str(record.get('product_title') or '').strip()
    source_category = str(record.get('source_category') or '').strip()
    labels = [str(item or '').strip() for item in record.get('labels') if str(item or '').strip()] if isinstance(record.get('labels'), list) else []
    explicit_contents = [str(item or '').strip() for item in record.get('contents') if str(item or '').strip()] if isinstance(record.get('contents'), list) else []
    detail_screenshot_path = _recorded_screenshot_path(record.get('detail_screenshot_path'))
    remaining_delist_time = str(record.get('remaining_delist_time') or '').strip()
    expires_at = str(record.get('expires_at') or '').strip()
    family_members = record.get('family_members') if isinstance(record.get('family_members'), list) else []
    if bool(record.get('is_family_product')) and family_members:
        rows: list[dict[str, Any]] = []
        family_label = re.sub(r'\s*x\d+\s*$', '', title, flags=re.I).strip() or title
        series_key = _slugify(family_label)
        for member in family_members:
            if isinstance(member, dict):
                member_title = str(member.get('title') or '').strip()
                member_price = _price_fact(member.get('price_text'))
                member_labels = [
                    str(item or '').strip()
                    for item in (member.get('labels') if isinstance(member.get('labels'), list) else [])
                    if str(item or '').strip()
                ]
                member_contents = [
                    str(item or '').strip()
                    for item in (member.get('contents') if isinstance(member.get('contents'), list) else [])
                    if str(item or '').strip()
                ]
                member_screenshot = _recorded_screenshot_path(member.get('screenshot_path'))
                member_remaining = str(member.get('remaining_delist_time') or '').strip()
                member_expires_at = _expires_at_from_delist_text(member_remaining) or expires_at
            else:
                member_title = _record_member_title(member)
                member_price = _price_fact(member)
                member_labels = labels
                member_contents = explicit_contents
                member_screenshot = detail_screenshot_path
                member_remaining = remaining_delist_time
                member_expires_at = expires_at
            if not member_title or member_price is None:
                raise ValueError('invalid_family_member_in_recording')
            member_usd = float(member_price.get('usd_price') or 0)
            member_eur = member_price.get('eur_price')
            member_ebay_eur = member_price.get('ebay_listing_price_eur')
            rows.append(_recorded_product_row(
                title=member_title,
                usd=member_usd,
                source_category=source_category,
                labels=member_labels,
                explicit_contents=member_contents,
                detail_screenshot_path=member_screenshot,
                remaining_delist_time=member_remaining,
                expires_at=member_expires_at,
                series_key=series_key,
                family_label=f'{family_label}系列',
                source_price_currency=str(member_price.get('source_currency') or 'USD'),
                eur_price=float(member_eur) if member_eur is not None else None,
                ebay_listing_price_eur=float(member_ebay_eur) if member_ebay_eur is not None else None,
                image_owner_key=(f'wotb_auto_family_{series_key}_usd' if not isinstance(member, dict) else ''),
            ))
        return rows
    usd = float(record.get('usd_price') or 0)
    eur_price = record.get('eur_price')
    ebay_listing_price_eur = record.get('ebay_listing_price_eur')
    return [_recorded_product_row(
        title=title,
        usd=usd,
        source_category=source_category,
        labels=labels,
        explicit_contents=explicit_contents,
        detail_screenshot_path=detail_screenshot_path,
        remaining_delist_time=remaining_delist_time,
        expires_at=expires_at,
        source_price_currency=str(record.get('source_price_currency') or 'USD'),
        eur_price=float(eur_price) if eur_price is not None else None,
        ebay_listing_price_eur=float(ebay_listing_price_eur) if ebay_listing_price_eur is not None else None,
    )]


def _identity_key(product: dict[str, Any]) -> tuple[str, str, float]:
    return (
        str(product.get('category') or '').strip(),
        _normalize_title(product.get('name')),
        round(_float_price(product.get('usd_price')), 2),
    )


def _global_identity_key(product: dict[str, Any]) -> tuple[str, float]:
    return (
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


def _family_presence_key(product: dict[str, Any]) -> tuple[str, str]:
    series = str(product.get('series_key') or '').strip()
    if series:
        return ('series_key', series)
    label = str(product.get('family_label') or product.get('family_name') or product.get('family_key') or '').strip()
    if label:
        return ('family_label', label)
    return ('', '')


def _merge_existing_delist_timer(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """Own the expires_at/remaining_delist_time pair during catalog merges."""
    row = dict(incoming)
    remaining = str(incoming.get('remaining_delist_time') or '').strip()
    expires = str(incoming.get('expires_at') or '').strip()
    if not remaining and not expires:
        for key in ('remaining_delist_time', 'expires_at', 'expired_at'):
            if key in existing and existing.get(key) not in (None, ''):
                row[key] = existing[key]
        return row
    # A fresh remaining timer is the primary fact; always derive its expiry
    # counterpart so the pair cannot drift. Explicit expiry alone clears the
    # display string rather than leaving stale countdown text behind.
    if remaining:
        row['remaining_delist_time'] = remaining
        row['expires_at'] = expires or _expires_at_from_delist_text(remaining)
        row.pop('expired_at', None)
    else:
        row['remaining_delist_time'] = ''
        row['expires_at'] = expires
        row.pop('expired_at', None)
    return row


def _refresh_observed_existing_product(product: dict[str, Any], *, now_iso: str) -> dict[str, Any]:
    # observed_existing_skus is an explicit fresh-observation writeback: clear
    # the complete timer pair atomically so stale countdown text cannot survive.
    row = dict(product)
    row['status'] = 'available'
    row['updated_at'] = now_iso
    row['last_observed_existing_at'] = now_iso
    row.pop('expires_at', None)
    row.pop('expired_at', None)
    row.pop('remaining_delist_time', None)
    return row


def _dedupe_target_products_by_global_identity(products: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    deduped: list[dict[str, Any]] = []
    seen: set[tuple[str, float]] = set()
    removed_skus: list[str] = []
    for product in products:
        category = str(product.get('category') or '').strip()
        status = str(product.get('status') or 'available')
        if category in TARGET_SOURCE_CATEGORIES and status != 'retired':
            key = _global_identity_key(product)
            if key in seen:
                sku = str(product.get('sku') or '').strip()
                if sku:
                    removed_skus.append(sku)
                continue
            seen.add(key)
        deduped.append(product)
    return deduped, removed_skus


def apply_recorded_run(run_id: str, *, scanned_categories: list[str] | None = None, observed_existing_skus: list[str] | None = None) -> dict[str, Any]:
    path = _record_path(run_id)
    data = _read_json(path, {})
    records = data.get('records') if isinstance(data, dict) and isinstance(data.get('records'), list) else []
    observed_existing = {str(sku or '').strip() for sku in (observed_existing_skus or []) if str(sku or '').strip()}
    categories = tuple(
        category
        for category in (_source_category(item) for item in (scanned_categories or list(TARGET_SOURCE_CATEGORIES)))
        if category in TARGET_SOURCE_CATEGORIES
    )
    if not categories:
        categories = tuple(TARGET_SOURCE_CATEGORIES)
    if not records and not observed_existing and not scanned_categories:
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
    now_iso = beijing_iso()
    payload = arsenal_catalog.shop_front_config()
    products = payload.get('products') if isinstance(payload.get('products'), list) else []
    existing = [dict(item) for item in products if isinstance(item, dict)]
    existing_by_sku = {str(item.get('sku') or '').strip(): item for item in existing if str(item.get('sku') or '').strip()}
    existing_by_identity: dict[tuple[str, str, float], str] = {}
    existing_by_global_identity: dict[tuple[str, float], str] = {}
    for item in existing:
        sku = str(item.get('sku') or '').strip()
        if sku and str(item.get('status') or 'available') != 'retired':
            existing_by_identity.setdefault(_identity_key(item), sku)
            existing_by_global_identity.setdefault(_global_identity_key(item), sku)
    recorded_products: dict[str, dict[str, Any]] = {}
    recorded_by_global_identity: dict[tuple[str, float], str] = {}
    observed_categories: set[str] = set()
    filtered_existing_skus: list[str] = []
    filtered_existing_keys: list[str] = []
    record_source_categories = set(categories)
    record_source_categories.add(PUSH_SOURCE_CATEGORY)
    for item in records:
        if not isinstance(item, dict):
            continue
        record_source_category = _source_category(item.get('source_category'))
        if record_source_category not in record_source_categories:
            continue
        for product in _products_from_record(item):
            category = str(product.get('category') or '').strip()
            if category not in (*TARGET_SOURCE_CATEGORIES, 'push'):
                continue
            observed_categories.add(record_source_category)
            global_key = _global_identity_key(product)
            matched_sku = (
                existing_by_global_identity.get(global_key)
                or existing_by_identity.get(_identity_key(product))
                or recorded_by_global_identity.get(global_key)
            )
            if matched_sku:
                existing_product = existing_by_sku.get(matched_sku) or recorded_products.get(matched_sku) or {}
                product = _preserve_existing_family_metadata(product, existing_product)
                product['sku'] = matched_sku
                # Existing products are filtered at finalization unless the
                # completed detail record carries a fresh timer update.
                if not str(product.get('remaining_delist_time') or '').strip() and not str(product.get('expires_at') or '').strip():
                    filtered_existing_skus.append(matched_sku)
                    filtered_existing_keys.append(f'{_normalize_title(product.get("name"))}|{_float_price(product.get("usd_price")):.2f}')
                    # Keep a matched existing entry live for category pruning;
                    # filtering means no write, not disappearance.
                    continue
            recorded_products[str(product.get('sku') or '')] = product
            recorded_by_global_identity[global_key] = str(product.get('sku') or '').strip()
    updated_skus: list[str] = []
    added_skus: list[str] = []
    seen_live_skus: set[str] = set(observed_existing) | set(filtered_existing_skus)
    observed_existing_categories = {
        str(existing_by_sku[sku].get('category') or '').strip()
        for sku in observed_existing
        if sku in existing_by_sku
    }
    observed_family_keys = {
        _family_presence_key(existing_by_sku[sku])
        for sku in observed_existing
        if sku in existing_by_sku and _family_presence_key(existing_by_sku[sku]) != ('', '')
    }
    if observed_family_keys:
        for sku, product in existing_by_sku.items():
            if _family_presence_key(product) in observed_family_keys:
                seen_live_skus.add(sku)
    next_products: list[dict[str, Any]] = []
    for product in existing:
        sku = str(product.get('sku') or '').strip()
        if sku in recorded_products:
            incoming = recorded_products.pop(sku)
            # The merge owner returns the complete row; replacing avoids
            # resurrecting expired_at from the pre-merge destination.
            updated = _merge_existing_delist_timer(product, incoming)
            next_products.append(updated)
            updated_skus.append(sku)
            if sku:
                seen_live_skus.add(sku)
            continue
        if sku in seen_live_skus and str(product.get('category') or '').strip() in set(categories):
            next_products.append(_refresh_observed_existing_product(product, now_iso=now_iso))
            continue
        next_products.append(product)
    for sku, product in recorded_products.items():
        if sku in existing_by_sku:
            updated = dict(existing_by_sku[sku])
            updated.update(product)
            next_products.append(updated)
            updated_skus.append(sku)
            if sku:
                seen_live_skus.add(sku)
            continue
        next_products.append(product)
        added_skus.append(sku)
        if sku:
            seen_live_skus.add(sku)
    next_products, deduped_skus = _dedupe_target_products_by_global_identity(next_products)
    added_skus = [sku for sku in added_skus if sku not in set(deduped_skus)]
    updated_skus = [sku for sku in updated_skus if sku not in set(deduped_skus)]
    # A SKU has one finalization outcome: a later fresh timed update wins over
    # an earlier filtered observation in the same run.
    filtered_existing_skus = [sku for sku in filtered_existing_skus if sku not in set(updated_skus)]
    filtered_existing_keys = [key for key in filtered_existing_keys if not any(key.startswith(f'{_normalize_title(product.get("name"))}|{_float_price(product.get("usd_price")):.2f}') for product in next_products if str(product.get('sku') or '') in set(updated_skus))]
    removed_skus: list[str] = []
    categories_set = set(categories)
    prune_categories = categories_set & (observed_categories | observed_existing_categories)
    skipped_prune_categories = sorted(categories_set - prune_categories)
    retained_products: list[dict[str, Any]] = []
    for product in next_products:
        sku = str(product.get('sku') or '').strip()
        category = str(product.get('category') or '').strip()
        status = str(product.get('status') or 'available')
        if category in prune_categories and status != 'retired' and sku and sku not in seen_live_skus:
            removed_skus.append(sku)
            continue
        retained_products.append(product)
    next_products = retained_products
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
        'deduped_skus': deduped_skus,
        'filtered_existing_skus': sorted(set(filtered_existing_skus)),
        'filtered_existing_keys': sorted(set(filtered_existing_keys)),
        'observed_existing_skus': sorted(observed_existing),
        'skipped_prune_categories': skipped_prune_categories,
    }
    arsenal_catalog._write_shop_front_payload(payload)
    arsenal_catalog._self_heal_shop_front_from_live_catalog()
    final_product_count = len(arsenal_catalog.shop_front_config().get('products') or [])
    return {
        'ok': True,
        'run_id': _safe_id(run_id),
        'record_count': len(records),
        'removed_skus': removed_skus,
        'added_skus': added_skus,
        'updated_skus': updated_skus,
        'deduped_skus': deduped_skus,
        'filtered_existing_skus': sorted(set(filtered_existing_skus)),
        'filtered_existing_keys': sorted(set(filtered_existing_keys)),
        'skipped_prune_categories': skipped_prune_categories,
        'product_count': final_product_count,
    }
