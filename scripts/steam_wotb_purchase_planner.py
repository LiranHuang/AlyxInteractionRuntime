#!/usr/bin/env python3
"""Plan guarded WOTB store and payment-page actions from observed metadata.

This planner never clicks. It turns runner observations into a constrained
decision packet for QQMA: scan more store columns, select a matched USD
product, pause for master, or abort with evidence.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SHOP_COLUMNS = (
    '当红爆款',
    '优惠',
    '单人优惠',
    '资源',
    '坦克',
    '金币',
    '高级账号',
    '集装箱',
)
SKIPPED_SHOP_COLUMNS = {'联赛'}
PAYMENT_HOLD_ACTION = 'logout_account'
PAYMENT_EXECUTE_ACTION = 'confirm_payment'
PRICE_RE = re.compile(r'(?:US\$|\$|USD\s*)(\d+(?:\.\d{1,2})?)|(\d+(?:\.\d{1,2})?)\s*(?:USD|美元)', re.I)
PURCHASE_PAGE_MARKER_RE = re.compile(r'(?<!\d)([1-9])\s*/\s*([2-9])(?!\d)')
LUCKY_VARIANT_FAMILY = 'lucky_tier_container'
LUCKY_VARIANT_TARGETS = ('幸运V级', '幸运VI级', '幸运VII级', '幸运VIII级')
LUCKY_VARIANT_RANKS = ('VIII', 'VII', 'VI', 'V')
UNICODE_ROMAN_MAP = str.maketrans({
    'Ⅴ': 'V',
    'Ⅵ': 'VI',
    'Ⅶ': 'VII',
    'Ⅷ': 'VIII',
    'ⅴ': 'V',
    'ⅵ': 'VI',
    'ⅶ': 'VII',
    'ⅷ': 'VIII',
})


@dataclass
class ProductCandidate:
    product_name: str
    price_usd: float | None
    source: str
    raw_text: str
    name_signal: bool
    price_signal: bool
    relative_center: list[int] | None = None
    purchase_page_marker: str | None = None
    variant_inspection_signal: bool = False
    variant_family_entry_signal: bool = False
    title_visible_signal: bool = False
    variant_family: str | None = None
    inferred_target_variant: str | None = None
    variant_family_reason: str | None = None


@dataclass
class PurchasePlan:
    ok: bool
    screen_id: str
    next_command: str
    reason: str
    candidates: list[ProductCandidate] = field(default_factory=list)
    matched_candidate: ProductCandidate | None = None
    blockers: list[str] = field(default_factory=list)
    payment_gate_policy: str = 'qqma_verified_confirm_payment_required'
    planned_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding='utf-8'))


def normalize_text(value: object) -> str:
    return re.sub(r'\s+', ' ', str(value or '').strip()).lower()


def normalize_gold_amount_text(value: object) -> str:
    text = normalize_text(value)
    return re.sub(r'(?<=\d)[,\s](?=\d)', '', text)


def gold_amount_label(value: object) -> str | None:
    text = normalize_gold_amount_text(value)
    match = re.search(r'(?<!\d)(\d{3,6})\s*金币(?!\w)', text)
    if not match:
        return None
    return f'{int(match.group(1))}金币'


def normalize_lucky_text(value: object) -> str:
    text = str(value or '').translate(UNICODE_ROMAN_MAP)
    return re.sub(r'\s+', '', text).upper()


def lucky_variant_from_text(value: object) -> str | None:
    text = normalize_lucky_text(value)
    if '幸运' not in str(value or '') and '幸运' not in text:
        return None
    for rank in LUCKY_VARIANT_RANKS:
        if f'幸运{rank}级' in text:
            return f'幸运{rank}级'
    return None


def product_name_matches(target_name: str, observed_name: str) -> bool:
    target_variant = lucky_variant_from_text(target_name)
    observed_variant = lucky_variant_from_text(observed_name)
    if target_variant or observed_variant:
        return bool(target_variant and observed_variant and target_variant == observed_variant)
    target_gold = gold_amount_label(target_name)
    observed_gold = gold_amount_label(observed_name)
    if target_gold or observed_gold:
        return bool(target_gold and observed_gold and target_gold == observed_gold)
    target = normalize_text(target_name)
    observed = normalize_text(observed_name)
    return bool(target and observed and (target in observed or observed in target))


def parse_max_usd(value: object) -> float | None:
    text = str(value or '').strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        match = PRICE_RE.search(text)
        return float(match.group(1) or match.group(2)) if match else None


def metadata_text(metadata: dict[str, Any]) -> str:
    fields = [
        metadata.get('screen_id'),
        metadata.get('note'),
        metadata.get('ocr_text'),
        metadata.get('product_name'),
        metadata.get('price_text'),
        metadata.get('currency'),
        metadata.get('payment_currency'),
    ]
    products = metadata.get('products')
    if isinstance(products, list):
        fields.extend(json.dumps(item, ensure_ascii=False) for item in products if isinstance(item, dict))
    return ' '.join(str(field) for field in fields if field is not None)


def extract_price_usd(text: str) -> float | None:
    match = PRICE_RE.search(text)
    if not match:
        return None
    return float(match.group(1) or match.group(2))


def extract_purchase_page_marker(value: object) -> str | None:
    text = str(value or '')
    match = PURCHASE_PAGE_MARKER_RE.search(text)
    if not match:
        return None
    current, total = int(match.group(1)), int(match.group(2))
    if current > total:
        return None
    return f'{current}/{total}'


def record_purchase_page_marker(record: dict[str, Any]) -> str | None:
    for key in ('purchase_page_marker', 'page_marker', 'variant_page_marker', 'switch_page_marker'):
        marker = extract_purchase_page_marker(record.get(key))
        if marker:
            return marker
    for key in ('has_purchase_page_switcher', 'has_purchase_variant_switcher', 'has_purchase_pages', 'has_page_switcher'):
        if record.get(key) is True:
            return 'switcher'
    return extract_purchase_page_marker(json.dumps(record, ensure_ascii=False))


def lucky_variant_target(target_name: str) -> str | None:
    return lucky_variant_from_text(target_name)


def lucky_variant_family_entry(record: dict[str, Any], target_name: str, page_marker: str | None) -> dict[str, str] | None:
    inferred_target = lucky_variant_target(target_name)
    if not inferred_target or not page_marker:
        return None
    marker_total = page_marker.split('/', 1)[1] if '/' in page_marker else ''
    if marker_total != '4':
        return None
    raw = json.dumps(record, ensure_ascii=False)
    if '幸运' not in raw:
        return None
    return {
        'variant_family': LUCKY_VARIANT_FAMILY,
        'inferred_target_variant': inferred_target,
        'variant_family_reason': f'{page_marker} page marker plus 幸运 keyword matches Lucky V/VI/VII/VIII variant family',
    }


def candidate_from_record(record: dict[str, Any], source: str, target_name: str, max_usd_price: float | None) -> ProductCandidate | None:
    raw = json.dumps(record, ensure_ascii=False)
    name = str(record.get('product_name') or record.get('name') or record.get('title') or '').strip()
    price = parse_max_usd(record.get('price_usd') or record.get('usd_price') or record.get('price_text') or record.get('price'))
    name_signal = product_name_matches(target_name, name)
    price_signal = price is not None and max_usd_price is not None and price <= max_usd_price
    page_marker = record_purchase_page_marker(record)
    variant_inspection_signal = bool(name_signal and price is None and page_marker)
    title_visible_signal = bool(name_signal and record.get('target_title_visible') is True)
    family_entry = lucky_variant_family_entry(record, target_name, page_marker)
    if not name and not family_entry:
        return None
    if not price_signal and not variant_inspection_signal and not title_visible_signal and not family_entry:
        return None
    return ProductCandidate(
        product_name=name or family_entry['variant_family'],
        price_usd=price,
        source=source,
        raw_text=raw,
        name_signal=name_signal,
        price_signal=price_signal,
        relative_center=record_relative_center(record),
        purchase_page_marker=page_marker,
        variant_inspection_signal=variant_inspection_signal,
        variant_family_entry_signal=bool(family_entry),
        title_visible_signal=title_visible_signal,
        variant_family=family_entry.get('variant_family') if family_entry else None,
        inferred_target_variant=family_entry.get('inferred_target_variant') if family_entry else None,
        variant_family_reason=family_entry.get('variant_family_reason') if family_entry else None,
    )


def record_relative_center(record: dict[str, Any]) -> list[int] | None:
    for key in ('relative_center', 'center', 'click_point', 'point'):
        value = record.get(key)
        if isinstance(value, list) and len(value) == 2:
            return [int(value[0]), int(value[1])]
    rect = record.get('rect') or record.get('bbox')
    if isinstance(rect, list) and len(rect) >= 4:
        return [round(int(rect[0]) + int(rect[2]) / 2), round(int(rect[1]) + int(rect[3]) / 2)]
    return None


def extract_usd_candidates(metadata: dict[str, Any], *, target_name: str, max_usd_price: float | None) -> list[ProductCandidate]:
    candidates: list[ProductCandidate] = []
    products = metadata.get('products')
    if isinstance(products, list):
        for index, item in enumerate(products):
            if isinstance(item, dict):
                candidate = candidate_from_record(item, f'products[{index}]', target_name, max_usd_price)
                if candidate:
                    candidates.append(candidate)
    candidates.extend(title_visible_candidates_from_ocr_words(metadata, target_name=target_name))

    product_name = str(metadata.get('product_name') or '').strip()
    price = parse_max_usd(metadata.get('price_usd') or metadata.get('usd_price') or metadata.get('price_text'))
    page_marker = record_purchase_page_marker(metadata)
    if product_name and (price is not None or page_marker):
        name_signal = product_name_matches(target_name, product_name)
        family_entry = lucky_variant_family_entry(metadata, target_name, page_marker)
        candidates.append(ProductCandidate(
            product_name=product_name,
            price_usd=price,
            source='metadata',
            raw_text=metadata_text(metadata),
            name_signal=name_signal,
            price_signal=price is not None and max_usd_price is not None and price <= max_usd_price,
            relative_center=record_relative_center(metadata),
            purchase_page_marker=page_marker,
            variant_inspection_signal=bool(name_signal and price is None and page_marker),
            variant_family_entry_signal=bool(family_entry),
            variant_family=family_entry.get('variant_family') if family_entry else None,
            inferred_target_variant=family_entry.get('inferred_target_variant') if family_entry else None,
            variant_family_reason=family_entry.get('variant_family_reason') if family_entry else None,
        ))
    elif page_marker:
        family_entry = lucky_variant_family_entry(metadata, target_name, page_marker)
        if family_entry:
            candidates.append(ProductCandidate(
                product_name=family_entry['variant_family'],
                price_usd=price,
                source='metadata',
                raw_text=metadata_text(metadata),
                name_signal=False,
                price_signal=False,
                relative_center=record_relative_center(metadata),
                purchase_page_marker=page_marker,
                variant_family_entry_signal=True,
                variant_family=family_entry['variant_family'],
                inferred_target_variant=family_entry['inferred_target_variant'],
                variant_family_reason=family_entry['variant_family_reason'],
            ))
    return candidates


def ocr_word_text(word: dict[str, Any]) -> str:
    return re.sub(r'\s+', '', str(word.get('text') or '')).strip()


def ocr_word_rect(word: dict[str, Any]) -> tuple[int, int, int, int] | None:
    try:
        left = int(float(word.get('left') or 0))
        top = int(float(word.get('top') or 0))
        width = int(float(word.get('width') or 0))
        height = int(float(word.get('height') or 0))
    except (TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    return left, top, left + width, top + height


def title_visible_candidates_from_ocr_words(metadata: dict[str, Any], *, target_name: str) -> list[ProductCandidate]:
    words = metadata.get('ocr_words')
    if not isinstance(words, list):
        return []
    if gold_amount_label(target_name):
        return []
    target = re.sub(r'\s+', '', str(target_name or ''))
    if not target:
        return []
    best: tuple[int, ProductCandidate] | None = None
    usable = [word for word in words if isinstance(word, dict) and ocr_word_text(word)]
    for start in range(len(usable)):
        combined = ''
        rects: list[tuple[int, int, int, int]] = []
        for end in range(start, min(len(usable), start + 8)):
            text = ocr_word_text(usable[end])
            rect = ocr_word_rect(usable[end])
            if rect is None:
                continue
            combined += text
            rects.append(rect)
            if len(combined) < len(target):
                continue
            if target not in combined:
                if len(combined) > len(target) + 6:
                    break
                continue
            left = min(rect[0] for rect in rects)
            top = min(rect[1] for rect in rects)
            right = max(rect[2] for rect in rects)
            bottom = max(rect[3] for rect in rects)
            center_x = round((left + right) / 2)
            center_y = round(bottom + max(72, (bottom - top) * 3))
            image_size = metadata.get('image_size')
            if isinstance(image_size, list) and len(image_size) == 2:
                center_y = min(center_y, int(image_size[1]) - 32)
            score = abs(len(combined) - len(target)) * 10 + (end - start)
            candidate = ProductCandidate(
                product_name=target_name,
                price_usd=None,
                source='ocr_words_target_title',
                raw_text=combined,
                name_signal=True,
                price_signal=False,
                relative_center=[center_x, center_y],
                title_visible_signal=True,
            )
            if best is None or score < best[0]:
                best = (score, candidate)
    return [best[1]] if best else []


def matched_candidate(candidates: list[ProductCandidate]) -> ProductCandidate | None:
    for candidate in candidates:
        if candidate.name_signal and candidate.price_signal:
            return candidate
    return None


def variant_inspection_candidate(candidates: list[ProductCandidate]) -> ProductCandidate | None:
    for candidate in candidates:
        if candidate.variant_inspection_signal:
            return candidate
    return None


def variant_family_entry_candidate(candidates: list[ProductCandidate]) -> ProductCandidate | None:
    for candidate in candidates:
        if candidate.variant_family_entry_signal:
            return candidate
    return None


def title_visible_candidate(candidates: list[ProductCandidate]) -> ProductCandidate | None:
    for candidate in candidates:
        if candidate.title_visible_signal and candidate.name_signal and candidate.relative_center:
            return candidate
    return None


def payment_execution_authorized(dispatch: dict[str, Any]) -> bool:
    confirmation = dispatch.get('payment_confirmation')
    authorization = dispatch.get('order_authorization')
    final_execution = dispatch.get('final_purchase_execution')
    return (
        isinstance(confirmation, dict)
        and confirmation.get('confirmed') is True
        and isinstance(authorization, dict)
        and authorization.get('authorized') is True
        and isinstance(final_execution, dict)
        and final_execution.get('authorized') is True
        and final_execution.get('mode') == 'live'
    )


def next_shop_column(metadata: dict[str, Any]) -> str | None:
    scanned = metadata.get('scanned_columns')
    scanned_set = {str(item) for item in scanned} if isinstance(scanned, list) else set()
    current = str(metadata.get('shop_column') or '').strip()
    if current:
        scanned_set.add(current)
    for column in SHOP_COLUMNS:
        if column not in scanned_set:
            return column
    return None


def build_plan(dispatch: dict[str, Any], metadata: dict[str, Any]) -> PurchasePlan:
    screen_id = str(metadata.get('screen_id') or 'unknown')
    target_name = str(dispatch.get('target_product_name') or '').strip()
    max_usd_price = parse_max_usd(dispatch.get('max_usd_price'))
    blockers: list[str] = []
    if not target_name:
        blockers.append('target_product_name missing')
    if max_usd_price is None:
        blockers.append('max_usd_price missing or invalid')

    candidates = extract_usd_candidates(metadata, target_name=target_name, max_usd_price=max_usd_price)
    match = matched_candidate(candidates)

    if screen_id == 'payment_page':
        if match:
            if payment_execution_authorized(dispatch):
                return PurchasePlan(
                    ok=True,
                    screen_id=screen_id,
                    next_command=PAYMENT_EXECUTE_ACTION,
                    reason='payment_page verified by product name and USD price; live final purchase execution authorized',
                    candidates=candidates,
                    matched_candidate=match,
                    payment_gate_policy='auto_after_dual_signal_order_authorization_and_live_final_execution',
                )
            return PurchasePlan(
                ok=True,
                screen_id=screen_id,
                next_command=PAYMENT_HOLD_ACTION,
                reason='payment_page verified by product name and USD price; live final purchase execution not authorized, so verified logout is required',
                candidates=candidates,
                matched_candidate=match,
            )
        return PurchasePlan(
            ok=False,
            screen_id=screen_id,
            next_command=PAYMENT_HOLD_ACTION,
            reason='payment_page visible but product/price dual-signal verification failed, so verified logout is required',
            candidates=candidates,
            blockers=blockers or ['payment page dual-signal mismatch'],
        )

    if screen_id in {'shop_page', 'product_page', 'product_detail_page', 'product_popup'}:
        if match:
            return PurchasePlan(
                ok=True,
                screen_id=screen_id,
                next_command='click_product_buy' if screen_id == 'product_popup' else 'select_product',
                reason='product popup matches order target and USD price' if screen_id == 'product_popup' else 'authorized USD product matched by name and price',
                candidates=candidates,
                matched_candidate=match,
            )
        if screen_id == 'product_popup':
            return PurchasePlan(
                ok=False,
                screen_id=screen_id,
                next_command='pause_for_master',
                reason='product popup visible but order target/USD price comparison did not match',
                candidates=candidates,
                blockers=blockers or ['product popup dual-signal mismatch'],
            )
        family_entry = variant_family_entry_candidate(candidates)
        if family_entry:
            return PurchasePlan(
                ok=False,
                screen_id=screen_id,
                next_command='pause_for_master',
                reason='related variant family entry found; agent intervention required before selecting Lucky V/VI/VII/VIII variant',
                candidates=candidates,
                matched_candidate=family_entry,
                blockers=['related variant family entry needs QQMA inspection'],
            )
        inspect_variant = variant_inspection_candidate(candidates)
        if inspect_variant:
            return PurchasePlan(
                ok=True,
                screen_id=screen_id,
                next_command='select_product',
                reason='target card has non-USD price but purchase page switcher is visible; open detail to inspect cash/gold purchase variants',
                candidates=candidates,
                matched_candidate=inspect_variant,
            )
        visible_title = title_visible_candidate(candidates)
        if visible_title:
            return PurchasePlan(
                ok=True,
                screen_id=screen_id,
                next_command='select_product',
                reason='target title is visible in current viewport; open detail to verify USD price before payment gate',
                candidates=candidates,
                matched_candidate=visible_title,
            )
        next_column = next_shop_column(metadata)
        if next_column:
            return PurchasePlan(
                ok=True,
                screen_id=screen_id,
                next_command='continue_to_shop',
                reason=f'scan next shop column: {next_column}',
                candidates=candidates,
                blockers=blockers,
            )
        return PurchasePlan(
            ok=False,
            screen_id=screen_id,
            next_command='pause_for_master',
            reason='no authorized USD product matched after shop columns exhausted',
            candidates=candidates,
            blockers=blockers or ['no dual-signal product match'],
        )

    return PurchasePlan(
        ok=False,
        screen_id=screen_id,
        next_command='pause_for_master',
        reason=f'unsupported screen for purchase planning: {screen_id}',
        candidates=candidates,
        blockers=blockers or ['unsupported screen'],
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Plan guarded WOTB purchase command from dispatch and observation metadata.')
    parser.add_argument('--dispatch', required=True)
    parser.add_argument('--metadata', required=True)
    parser.add_argument('--output')
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    plan = build_plan(load_json(Path(args.dispatch)), load_json(Path(args.metadata)))
    payload = asdict(plan)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text + '\n', encoding='utf-8')
    print(text)
    return 0 if plan.ok else 2


if __name__ == '__main__':
    raise SystemExit(main())
