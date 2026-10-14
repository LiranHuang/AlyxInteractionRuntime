from __future__ import annotations

import json
import tempfile
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import patch

from qq_agent_service.app import arsenal_catalog, arsenal_catalog_update_recording as recording
from qq_agent_service.app import arsenal_catalog_update_runner as runner
from qq_agent_service.app.time_service import beijing_now


@contextmanager
def isolated_catalog_state() -> Iterator[Path]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        originals: list[tuple[Any, str, Any]] = []

        def patch(module: Any, name: str, value: Any) -> None:
            originals.append((module, name, getattr(module, name)))
            setattr(module, name, value)

        patch(arsenal_catalog, 'ARSENAL_DIR', root / 'arsenal')
        patch(arsenal_catalog, 'SHOP_FRONT_PATH', root / 'arsenal' / 'shop_front.json')
        patch(arsenal_catalog, 'PAYMENT_QR_PATH', root / 'arsenal' / 'payment_qr.json')
        patch(arsenal_catalog, 'OBSOLETE_CATALOG_PATH', root / 'arsenal' / 'catalog.json')
        patch(arsenal_catalog, 'CATALOG_PATH', root / 'arsenal' / 'shop_front.json')
        patch(recording, 'RECORDING_ROOT', root / 'recording')
        patch(recording, 'RUNS_ROOT', root / 'recording' / 'runs')
        patch(recording, 'ARSENAL_PRODUCT_IMAGE_ROOT', root / 'arsenal' / 'images')
        patch(runner, 'artifact_paths', lambda run_id: {'run_id': run_id})
        patch(runner, '_load_scan_state', lambda paths: {})
        patch(runner, '_save_scan_state', lambda paths, state: None)
        try:
            arsenal_catalog._write_json(arsenal_catalog.SHOP_FRONT_PATH, {'version': 1, 'products': [], 'entries': []})
            yield root
        finally:
            for module, name, value in reversed(originals):
                setattr(module, name, value)


def _record(run_id: str, source_category: str, title: str, price_text: str) -> dict[str, Any]:
    result = recording.record_product({
        'run_id': run_id,
        'source_category': source_category,
        'product_title': title,
        'price_text': price_text,
        'remaining_delist_time': '',
    })
    assert result['ok'] and result['recorded'], result
    return result


def _product(sku: str) -> dict[str, Any]:
    rows = arsenal_catalog.shop_front_config().get('products') or []
    return next(row for row in rows if row.get('sku') == sku)


def _products_named(title: str, usd_price: float) -> list[dict[str, Any]]:
    return [
        row for row in (arsenal_catalog.shop_front_config().get('products') or [])
        if row.get('name') == title and row.get('usd_price') == usd_price
    ]


def test_activity_offer_and_push_are_canonical_recording_categories() -> None:
    assert recording.TARGET_SOURCE_CATEGORIES == ('activity_offer', 'hot', 'discount', 'tank', 'container')
    assert recording._source_category('活动优惠') == 'activity_offer'
    assert recording._source_category('popup') == 'push'
    assert recording._source_category('推送') == 'push'
    assert arsenal_catalog.category_label('activity_offer') == '活动优惠'

    with isolated_catalog_state():
        arsenal_catalog._write_json(arsenal_catalog.SHOP_FRONT_PATH, {
            'version': 1,
            'entries': [],
            'products': [{
                'sku': 'gold-unchanged',
                'name': '250金币',
                'category': 'gold',
                'price_currency': 'CNY',
                'base_price_cny': 6,
                'status': 'available',
            }],
        })
        run_id = 'activity-and-push'
        _record(run_id, '活动优惠', '活动礼包', '$8.00')
        _record(run_id, 'popup', '登录推送礼包', '$20.00')
        result = recording.apply_recorded_run(run_id, scanned_categories=['activity_offer'])
        assert result['ok'], result
        activity = _product('wotb_auto_activity_offer_活动礼包_usd')
        push = _product('wotb_auto_push_登录推送礼包_usd')
        assert activity['category'] == 'activity_offer'
        assert push['category'] == 'push'
        assert push['source'] == 'qqma_recording_product'
        gold = _product('gold-unchanged')
        assert gold['category'] == 'gold'
        assert gold['base_price_cny'] == 6


def test_push_expiry_is_observation_bound_and_missing_later_popup_does_not_delist() -> None:
    with isolated_catalog_state():
        run_id = 'push-expiry'
        _record(run_id, 'push', '24小时推送礼包', '$8.00')
        first = recording.apply_recorded_run(run_id, scanned_categories=['activity_offer'])
        assert first['ok'], first
        sku = 'wotb_auto_push_24小时推送礼包_usd'
        push = _product(sku)
        record_data = json.loads(recording._record_path(run_id).read_text(encoding='utf-8'))
        recorded_at = record_data['records'][0]['recorded_at']
        assert push['expires_at'] == recording._push_expires_at(recorded_at)
        expires_at = arsenal_catalog._parse_expires_at(push['expires_at'])
        observed_at = arsenal_catalog._parse_expires_at(recorded_at)
        assert expires_at is not None
        assert observed_at is not None
        assert recording.PUSH_EXPIRY_HOURS == 24
        assert expires_at - observed_at == timedelta(hours=24)
        assert arsenal_catalog.product_is_available(push, expires_at - timedelta(seconds=1))
        assert not arsenal_catalog.product_is_available(push, expires_at)

        # Re-applying the same run and a later scan without a popup cannot
        # move its observation deadline or remove the push product.
        second = recording.apply_recorded_run(run_id, scanned_categories=['hot'])
        assert second['ok'], second
        assert _product(sku)['expires_at'] == push['expires_at']

        payload = arsenal_catalog.shop_front_config()
        for row in payload['products']:
            if row.get('sku') == sku:
                row['expires_at'] = (beijing_now() - timedelta(seconds=1)).isoformat(timespec='seconds')
        arsenal_catalog._write_json(arsenal_catalog.SHOP_FRONT_PATH, payload)
        sweep = arsenal_catalog.sweep_expired_products(force=True)
        assert sku in sweep['expired_skus'], sweep
        assert arsenal_catalog.get_product(sku) is None


def test_duplicate_push_recording_preserves_the_first_24_hour_deadline() -> None:
    with isolated_catalog_state():
        title = '固定生命周期推送礼包'
        first_at = beijing_now().replace(microsecond=0)
        with patch.object(recording, 'beijing_now', lambda: first_at):
            _record('push-first', 'push', title, '$8.00')
        assert recording.apply_recorded_run('push-first', scanned_categories=['activity_offer'])['ok']
        sku = 'wotb_auto_push_固定生命周期推送礼包_usd'
        first_expiry = _product(sku)['expires_at']

        with patch.object(recording, 'beijing_now', lambda: first_at + timedelta(days=1)):
            _record('push-repeat', 'push', title, '$8.00')
        assert recording.apply_recorded_run('push-repeat', scanned_categories=['activity_offer'])['ok']
        assert _product(sku)['expires_at'] == first_expiry


def test_push_and_activity_same_identity_stay_in_separate_lifecycles() -> None:
    with isolated_catalog_state():
        run_id = 'same-run-lifecycles'
        _record(run_id, 'push', '同名礼包', '$8.00')
        _record(run_id, 'activity_offer', '同名礼包', '$8.00')
        result = recording.apply_recorded_run(run_id, scanned_categories=['activity_offer'])
        assert result['ok'], result
        push = _product('wotb_auto_push_同名礼包_usd')
        activity = _product('wotb_auto_activity_offer_同名礼包_usd')
        assert push['category'] == 'push'
        assert push.get('expires_at')
        assert activity['category'] == 'activity_offer'
        assert 'expires_at' not in activity


def test_existing_push_does_not_migrate_or_extend_for_new_activity_identity() -> None:
    with isolated_catalog_state():
        title = '跨运行同名礼包'
        _record('push-run', 'push', title, '$8.00')
        assert recording.apply_recorded_run('push-run', scanned_categories=['activity_offer'])['ok']
        push_sku = 'wotb_auto_push_跨运行同名礼包_usd'
        push_before = _product(push_sku)
        expiry_before = push_before['expires_at']

        _record('activity-run', 'activity_offer', title, '$8.00')
        result = recording.apply_recorded_run('activity-run', scanned_categories=['activity_offer'])
        assert result['ok'], result
        push_after = _product(push_sku)
        activity = _product('wotb_auto_activity_offer_跨运行同名礼包_usd')
        assert push_after['category'] == 'push'
        assert push_after['expires_at'] == expiry_before
        assert activity['category'] == 'activity_offer'


def test_nonpush_categories_still_dedupe_same_title_and_usd_price() -> None:
    with isolated_catalog_state():
        run_id = 'shop-dedupe'
        _record(run_id, 'activity_offer', '共享商店礼包', '$8.00')
        _record(run_id, 'hot', '共享商店礼包', '$8.00')
        result = recording.apply_recorded_run(run_id, scanned_categories=['activity_offer', 'hot'])
        assert result['ok'], result
        rows = _products_named('共享商店礼包', 8.0)
        assert len(rows) == 1
        assert rows[0]['category'] in {'activity_offer', 'hot'}
