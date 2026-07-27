#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import patch

from qq_agent_service.app import arsenal_catalog, arsenal_catalog_update_recording as recording
from qq_agent_service.app import arsenal_catalog_update_flow
from qq_agent_service.app import arsenal_catalog_update_runner as runner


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


def test_catalog_update_logout_requires_completed_categories_before_apply() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        paths = runner.artifact_paths('arsenal-catalog-update-test')
        fake_paths = dict(paths)
        fake_paths['task_root'] = root
        fake_paths['scan_state'] = root / 'scan_state.json'
        assert runner._completion_ready({'completed_categories': ['hot', 'discount', 'tank']}, fake_paths) is False
        assert runner._completion_ready({'completed_categories': ['hot', 'discount', 'tank', 'container']}, fake_paths) is True


def test_catalog_update_runner_dispatch_has_no_recharge_contract() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        _ = tmp
        dispatch = runner.build_dispatch(
            run_id='arsenal-catalog-update-test',
            email='test@example.com',
            password='dummy-password',
        )
        text = runner.dispatch_message(dispatch, {'screenshot_path': ''})[0]
        assert dispatch['task_id'] == 'arsenal-catalog-update-test'
        assert dispatch['schema_version'] == 'arsenal_catalog_update_task_v2'
        assert 'arsenal_catalog_action, recording_product' in text
        assert 'qqma_recharge_action' not in text
        assert 'target_product' not in text
        assert '购买' not in text
        assert '授权' not in text


def test_catalog_update_flow_delegates_to_independent_runner() -> None:
    with patch.object(runner, 'start_catalog_update', lambda **kwargs: {'started': True, 'owner': 'independent_runner', 'kwargs': kwargs}):
        result = arsenal_catalog_update_flow.start_catalog_update(run_id='arsenal-catalog-update-test', email='a@example.com', password='dummy')

    assert result['owner'] == 'independent_runner'
    source = Path(arsenal_catalog_update_flow.__file__).read_text(encoding='utf-8')
    assert 'start_autonomous_login_runner' not in source
    assert '_submit_to_recharge_session' not in source
