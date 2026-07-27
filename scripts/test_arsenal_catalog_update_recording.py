#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import patch

from qq_agent_service.app import arsenal_catalog, arsenal_catalog_update_recording as recording
from qq_agent_service.app import qqma_session_mirror as mirror


def test_recording_product_rejects_gold_price() -> None:
    result = recording.record_product({
        'run_id': 'test',
        'product_title': '金币礼包',
        'labels': [],
        'price_text': '11 500 金币',
        'is_family_product': False,
        'family_members': [],
        'remaining_delist_time': '',
        'source_category': '优惠',
    })
    assert result['ok'] is False
    assert result['reason'] == 'non_usd_or_gold_price'


def test_recording_product_requires_family_members() -> None:
    result = recording.record_product({
        'run_id': 'test',
        'product_title': '家族礼包',
        'labels': [],
        'price_text': 'US$5.99',
        'is_family_product': True,
        'family_members': [],
        'remaining_delist_time': '',
        'source_category': '优惠',
    })
    assert result['ok'] is False
    assert result['reason'] == 'family_members_required'


def test_apply_recorded_run_reconciles_only_scanned_categories() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [
    {"sku": "old_discount", "name": "旧优惠", "category": "discount", "status": "available", "base_price_cny": 30},
    {"sku": "keep_gold", "name": "金币", "category": "gold", "status": "available", "base_price_cny": 68}
  ],
  "entries": []
}
''',
            encoding='utf-8',
        )
        with (
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
        ):
            recorded = recording.record_product({
                'run_id': 'run-1',
                'product_title': '新优惠礼包',
                'labels': ['限时'],
                'price_text': '$5.99',
                'is_family_product': False,
                'family_members': [],
                'remaining_delist_time': '23h',
                'source_category': '优惠',
            })
            assert recorded['ok'] is True
            result = recording.apply_recorded_run('run-1', scanned_categories=['discount'])
            assert result['removed_skus'] == ['old_discount']
            assert result['added_skus'] == ['wotb_auto_discount_新优惠礼包_usd']
            products = arsenal_catalog.shop_front_config()['products']
            assert {item['sku'] for item in products} == {'keep_gold', 'wotb_auto_discount_新优惠礼包_usd'}


def test_catalog_update_final_requires_logout_completion_before_apply() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        history = root / 'history'
        history.mkdir()
        (history / '001_recording.json').write_text('{"action":"coordinate_click"}', encoding='utf-8')
        with patch.object(mirror, 'artifact_paths', lambda task_id: {'command_history': history}):
            assert mirror._arsenal_catalog_update_completion_action('arsenal-catalog-update-test') == 'coordinate_click'
            ret = mirror._handle_arsenal_catalog_update_final(
                {'session_id': 'agent:qqmanageragent:recharge:arsenal-catalog-update-test'},
                {'task_type': 'arsenal_catalog_update_dispatch'},
            )
        assert ret['applied'] is False
        assert ret['reason'] == 'catalog_update_not_completed_by_logout'


def test_catalog_update_completion_allows_logout_completed_run() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        history = root / 'history'
        history.mkdir()
        (history / '001_recording.json').write_text('{"action":"coordinate_click"}', encoding='utf-8')
        (history / '002_logout.json').write_text('{"action":"logout_account"}', encoding='utf-8')
        with patch.object(mirror, 'artifact_paths', lambda task_id: {'command_history': history}):
            assert mirror._arsenal_catalog_update_completion_action('arsenal-catalog-update-test') == 'logout_account'
