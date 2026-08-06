#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace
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


def test_apply_recorded_run_upserts_without_pruning_scanned_categories() -> None:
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
                'contents': ['500金币', '1天高级账号'],
                'price_text': '$5.99',
                'is_family_product': False,
                'family_members': [],
                'remaining_delist_time': '23h',
                'source_category': '优惠',
            })
            assert recorded['ok'] is True
            result = recording.apply_recorded_run('run-1', scanned_categories=['discount'])
            assert result['removed_skus'] == []
            assert result['added_skus'] == ['wotb_auto_discount_新优惠礼包_usd']
            products = arsenal_catalog.shop_front_config()['products']
            assert {item['sku'] for item in products} == {'old_discount', 'keep_gold', 'wotb_auto_discount_新优惠礼包_usd'}
            added = next(item for item in products if item['sku'] == 'wotb_auto_discount_新优惠礼包_usd')
            assert added['contents'] == ['500金币', '1天高级账号']


def test_apply_recorded_run_does_not_invent_contents_from_labels_or_timer() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [],
  "entries": []
}
''',
            encoding='utf-8',
        )
        with (
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
        ):
            assert recording.record_product({
                'run_id': 'run-no-contents',
                'product_title': '丰厚优惠',
                'labels': ['-85%', '剩余1'],
                'price_text': '$5.99',
                'is_family_product': False,
                'family_members': [],
                'remaining_delist_time': '3天21时',
                'source_category': '当红爆款',
            })['ok'] is True
            result = recording.apply_recorded_run('run-no-contents', scanned_categories=['hot'])
            assert result['added_skus'] == ['wotb_auto_hot_丰厚优惠_usd']
            product = arsenal_catalog.shop_front_config()['products'][0]
            assert product['contents'] == []
            assert 'WoT Blitz 店内限时美元商品' not in str(product)
            assert '店内标签：' not in str(product)
            assert '下架倒计时：' not in str(product)


def test_apply_recorded_run_clears_old_generated_placeholder_contents_but_preserves_real_existing_contents() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [
    {"sku": "placeholder_existing", "name": "丰厚优惠", "category": "hot", "status": "available", "usd_price": 5.99, "base_price_cny": 33, "contents": ["WoT Blitz 店内限时美元商品", "店内标签：-85%、剩余1"]},
    {"sku": "manual_existing", "name": "进阶战令", "category": "discount", "status": "available", "usd_price": 6.99, "base_price_cny": 38, "contents": ["解锁主要行动奖励，包含金币、高级账号、收藏战车、头像、涂装及主题资料背景"]}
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
            assert recording.record_product({
                'run_id': 'run-existing-contents',
                'product_title': '丰厚优惠',
                'labels': ['-85%', '剩余1'],
                'price_text': '$5.99',
                'is_family_product': False,
                'family_members': [],
                'remaining_delist_time': '3天21时',
                'source_category': 'hot',
            })['ok'] is True
            assert recording.record_product({
                'run_id': 'run-existing-contents',
                'product_title': '进阶战令',
                'labels': ['剩余1'],
                'price_text': '$6.99',
                'is_family_product': False,
                'family_members': [],
                'remaining_delist_time': '',
                'source_category': 'discount',
            })['ok'] is True
            result = recording.apply_recorded_run('run-existing-contents', scanned_categories=['hot', 'discount'])
            assert set(result['updated_skus']) == {'placeholder_existing', 'manual_existing'}
            by_sku = {item['sku']: item for item in arsenal_catalog.shop_front_config()['products']}
            assert by_sku['placeholder_existing']['contents'] == []
            assert by_sku['manual_existing']['contents'] == ['解锁主要行动奖励，包含金币、高级账号、收藏战车、头像、涂装及主题资料背景']


def test_apply_recorded_run_copies_detail_screenshot_to_product_image_paths() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [],
  "entries": []
}
''',
            encoding='utf-8',
        )
        detail = root / 'detail.png'
        detail.write_bytes(b'fake-png')
        image_root = root / 'images'
        with (
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
            patch.object(recording, 'ARSENAL_PRODUCT_IMAGE_ROOT', image_root),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
        ):
            assert recording.record_product({
                'run_id': 'run-image',
                'product_title': '必备礼包',
                'labels': [],
                'contents': ['1天高级账号', '金币 550', '银币 250,000'],
                'detail_screenshot_path': str(detail),
                'price_text': '$0.99',
                'is_family_product': False,
                'family_members': [],
                'remaining_delist_time': '',
                'source_category': 'hot',
            })['ok'] is True
            result = recording.apply_recorded_run('run-image', scanned_categories=['hot'])
            assert result['added_skus'] == ['wotb_auto_hot_必备礼包_usd']
            product = arsenal_catalog.shop_front_config()['products'][0]
            image_paths = product.get('image_paths')
            assert isinstance(image_paths, list) and len(image_paths) == 1
            copied = Path(image_paths[0])
            assert copied.parent == image_root
            assert copied.name == 'wotb_auto_hot_必备礼包_usd_detail.png'
            assert copied.read_bytes() == b'fake-png'


def test_recording_product_payload_injects_current_page_fact_screenshot() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        detail = root / 'current_detail.png'
        detail.write_bytes(b'fake-png')
        payload = recording.payload_with_detail_screenshot({
            'run_id': 'run-current-page',
            'product_title': '必备礼包',
        }, str(detail))
        assert payload['detail_screenshot_path'] == str(detail)


def test_apply_recorded_run_keeps_observed_existing_product() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [
    {"sku": "old_discount", "name": "旧优惠", "category": "discount", "status": "available", "usd_price": 5.99, "base_price_cny": 30},
    {"sku": "stale_discount", "name": "下架优惠", "category": "discount", "status": "available", "usd_price": 1.99, "base_price_cny": 12}
  ],
  "entries": []
}
''',
            encoding='utf-8',
        )
        with patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front):
            result = recording.apply_recorded_run('run-1', scanned_categories=['discount'], observed_existing_skus=['old_discount'])
            assert result['removed_skus'] == []
            products = arsenal_catalog.shop_front_config()['products']
            assert {item['sku'] for item in products} == {'old_discount', 'stale_discount'}


def test_apply_recorded_run_expands_family_members_and_preserves_existing_skus() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [
    {"sku": "kame_x1_existing", "name": "Kame高级集装箱 x1", "category": "discount", "status": "available", "usd_price": 3.99, "base_price_cny": 20},
    {"sku": "keep_tank", "name": "旧坦克", "category": "tank", "status": "available", "usd_price": 8.99, "base_price_cny": 48}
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
            assert recording.record_product({
                'run_id': 'run-family',
                'product_title': 'Kame高级集装箱 x1',
                'labels': [],
                'price_text': '$3.99',
                'is_family_product': True,
                'family_members': ['Kame高级集装箱 x1 $3.99', 'Kame高级集装箱 x3 $10.99'],
                'remaining_delist_time': '',
                'source_category': '优惠',
            })['ok'] is True
            result = recording.apply_recorded_run('run-family', scanned_categories=['discount'])
            assert result['removed_skus'] == []
            assert result['updated_skus'] == ['kame_x1_existing']
            assert result['added_skus'] == ['wotb_auto_discount_kame高级集装箱_x3_usd']
            products = arsenal_catalog.shop_front_config()['products']
            by_name = {item['name']: item for item in products}
            assert by_name['Kame高级集装箱 x1']['sku'] == 'kame_x1_existing'
            assert by_name['Kame高级集装箱 x3']['series_key'] == 'kame高级集装箱'
            assert '旧坦克' in by_name


def test_catalog_update_logout_requires_completed_categories_before_apply() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        paths = runner.artifact_paths('arsenal-catalog-update-test')
        fake_paths = dict(paths)
        fake_paths['task_root'] = root
        fake_paths['scan_state'] = root / 'scan_state.json'
        with patch.object(recording, 'RUNS_ROOT', root / 'runs'):
            runner._save_scan_state(fake_paths, {'completed_categories': ['hot', 'discount', 'tank']})
            assert runner._completion_ready({'completed_categories': ['hot', 'discount', 'tank']}, fake_paths) is False
            assert runner._completion_blocker(fake_paths, run_id='run-1') == 'scan_incomplete'
            runner._save_scan_state(fake_paths, {'completed_categories': ['hot', 'discount', 'tank', 'container']})
            assert runner._completion_ready({'completed_categories': ['hot', 'discount', 'tank', 'container']}, fake_paths, run_id='run-1') is False
            assert runner._completion_blocker(fake_paths, run_id='run-1') == 'no_recorded_products'


def test_catalog_update_logout_allows_completed_category_without_usd_product() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        paths = runner.artifact_paths('arsenal-catalog-update-test')
        fake_paths = dict(paths)
        fake_paths['task_root'] = root
        fake_paths['scan_state'] = root / 'scan_state.json'
        runner._save_scan_state(fake_paths, {'completed_categories': ['hot', 'discount', 'tank', 'container']})
        with patch.object(recording, 'RUNS_ROOT', root / 'runs'):
            for category in ['hot', 'discount', 'tank']:
                assert recording.record_product({
                    'run_id': 'run-1',
                    'product_title': f'{category} product',
                    'labels': [],
                    'price_text': '$1.99',
                    'is_family_product': False,
                    'family_members': [],
                    'remaining_delist_time': '',
                    'source_category': category,
                })['ok'] is True
            payload = {'completed_categories': ['hot', 'discount', 'tank', 'container']}
            assert runner._completion_ready(payload, fake_paths, run_id='run-1') is True
            assert runner._completion_blocker(fake_paths, run_id='run-1') == ''


def test_catalog_action_skips_existing_visible_product_card_without_clicking() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [
    {"sku": "known_hot", "name": "热门礼包", "category": "hot", "status": "available", "usd_price": 4.99, "base_price_cny": 27}
  ],
  "entries": []
}
''',
            encoding='utf-8',
        )
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
        ):
            result = runner.run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'product_card',
                'source_category': 'hot',
                'product_title': '热门礼包',
                'price_text': '$4.99',
                'grid_json': '/tmp/grid.json',
                'grid_cell': 'R04C10',
            })
            assert result['status'] == 'existing_product_observed_skipped'
            state = runner._load_scan_state(runner.artifact_paths('run-1'))
            assert state['observed_existing_products'][0]['sku'] == 'known_hot'


def test_catalog_action_allows_category_switch_without_boundary_gate() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='', stderr='')),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, {'current_category': 'hot', 'completed_categories': []})
            result = runner.run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'shop_category',
                'source_category': 'discount',
                'grid_json': '/tmp/grid.json',
                'grid_cell': 'R05C02',
            })
            assert result['status'] == 'store_page_action_executed'
            state = runner._load_scan_state(paths)
            assert state['current_category'] == 'discount'
            assert 'discount' in set(state.get('visited_categories') or [])


def test_catalog_action_does_not_count_failed_scroll_as_boundary_progress() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'unknown'}),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=2, stdout='', stderr='')),
        ):
            result = runner.run_catalog_action('scroll_store', {
                'run_id': 'run-1',
                'source_category': 'hot',
            })
            assert result['status'] == 'store_page_action_failed'
            assert runner._load_scan_state(runner.artifact_paths('run-1')) == {}


def test_catalog_action_does_not_mark_shop_entry_source_category_as_visited() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'unknown'}),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='', stderr='')),
        ):
            result = runner.run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'shop_entry',
                'source_category': '当红爆款',
                'grid_json': '/tmp/grid.json',
                'grid_cell': 'R02C24',
            })
            assert result['status'] == 'store_page_action_executed'
            assert runner._load_scan_state(runner.artifact_paths('run-1')) == {}


def test_catalog_action_allows_product_card_from_qqma_source_category() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='', stderr='')),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, {'current_category': 'hot', 'completed_categories': []})
            result = runner.run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'product_card',
                'source_category': '优惠',
                'product_title': 'ELC AMX-901集装箱',
                'price_text': '$0.99',
                'grid_json': '/tmp/grid.json',
                'grid_cell': 'R10C12',
            })
            assert result['status'] == 'store_page_action_executed'
            state = runner._load_scan_state(paths)
            assert state['current_category'] == 'discount'
            assert 'discount' in set(state.get('visited_categories') or [])


def test_catalog_action_rejects_coordinate_click_without_target_type() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            try:
                runner.run_catalog_action('coordinate_click', {
                    'run_id': 'run-1',
                    'grid_json': '/tmp/grid.json',
                    'grid_cell': 'R04C10',
                })
            except ValueError as exc:
                assert str(exc) == 'coordinate_click requires target_type'
            else:
                raise AssertionError('coordinate_click without target_type should fail')


def test_catalog_action_accepts_qqma_category_complete_without_boundary_gate() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
        ):
            result = runner.run_catalog_action('category_complete', {
                'run_id': 'run-1',
                'source_category': 'hot',
                'reason': 'QQMA sees repeated screen',
            })
            assert result['status'] == 'category_completed'
            assert runner._load_scan_state(runner.artifact_paths('run-1'))['completed_categories'] == ['hot']


def test_catalog_action_treats_single_offer_title_as_discount_boundary() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, {
                'current_category': 'discount',
                'category_scroll_counts': {'discount': 1},
                'category_last_actions': {'discount': 'scroll_store'},
            })

            complete_result = runner.run_catalog_action('category_complete', {
                'run_id': 'run-1',
                'source_category': '优惠',
                'boundary_status': 'next_section_single_offer',
            })
            assert complete_result['status'] == 'category_completed'
            assert runner._load_scan_state(paths)['completed_categories'] == ['discount']


def test_catalog_update_runner_uses_main_control_first_capture_before_submit() -> None:
    calls: list[str] = []

    def fake_main_control_first_capture(_dispatch, _paths):
        calls.append('capture_main_control_first_post_login_frame')
        return {
            'awaiting_same_session_tool': True,
            'ready_for_first_qqma_decision': True,
            'first_capture': {'page_type': 'waiting_for_judgment', 'screenshot_path': '/tmp/post-login.png'},
        }

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', root / 'active_run.json'),
            patch.object(runner, '_run_windows_login', lambda **kwargs: SimpleNamespace(returncode=0, stdout='', stderr='')),
            patch.object(runner, '_capture_main_control_first_post_login_frame', fake_main_control_first_capture),
            patch.object(runner, 'submit_catalog_session', lambda _dispatch, _capture: calls.append('submit_catalog_session') or {'submitted': True, 'reason': 'submitted_to_qqma_session'}),
        ):
            dispatch = runner.build_dispatch(
                run_id='run-1',
                email='test@example.com',
                password='dummy-password',
            )
            paths = runner.artifact_paths('run-1')
            paths['task_root'].mkdir(parents=True, exist_ok=True)
            result = runner.run_login_and_submit(dispatch, wait_launch_seconds=1)

    assert result['submitted'] is True
    assert calls == [
        'capture_main_control_first_post_login_frame',
        'submit_catalog_session',
    ]


def test_catalog_update_runner_dispatch_has_no_purchase_contract() -> None:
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
        assert 'current_grid_source 网格图是唯一真实界面参考' in text
        assert 'shop_entry 只能是右上角绿色底白色购物车按钮' in text
        assert 'R02C24' in text
        assert '单人优惠不属于优惠栏目商品' in text
        assert text.count('boundary_status=next_section_single_offer') == 1
        assert '商品卡处理只有三类' in text
        assert '无价格下标、价格被遮挡、未完整露出、或无法确定 USD/金币/免费：必须先点击详情页确认' in text
        assert 'price_text=""' in text
        assert '详情页确认 USD 后，下一次工具调用必须是 recording_product' in text
        assert 'contents 只写详情页可见商品内容/奖励行' in text
        assert '不能写折扣、剩余、倒计时或“店内限时商品”这类标签说明' in text
        assert '系统会自动把当前详情页截图绑定为商品展示图，不要手填图片路径' in text
        assert '不能只在 arsenal_catalog_action 的 reason 中写“已记录”' in text
        assert 'target_type=shop_category' in text
        assert 'source_category=目标栏目' in text
        assert '目标栏目左侧栏可见按钮格子' in text
        assert text.count('商品卡处理只有三类') == 1
        assert text.count('下一次工具调用必须是 recording_product') == 1
        assert '商品卡必须同时看清标题和 USD 价格才可点进详情' not in text
        assert '继续下滑确认' not in text
        assert 'qqma_recharge_action' not in text
        assert 'target_product' not in text
        assert '购买' not in text
        assert '授权' not in text


def test_catalog_update_submit_retries_persistent_unavailable() -> None:
    calls = []

    def fake_generate_reply(payload, *, timeout_seconds):
        calls.append((payload, timeout_seconds))
        if len(calls) == 1:
            return {'reason': 'persistent_unavailable', 'reply_suppressed': True}
        return {
            'reason': 'submitted_to_qqma_session',
            'run_id': 'qqagent-test-run',
            'session_key': 'agent:qqmanageragent:arsenal-catalog-update:test',
        }

    with (
        patch('qq_agent_service.app.model_backend.generate_reply', fake_generate_reply),
        patch.object(runner, '_pin_recharge_session_direct_image_model', lambda session_key: None),
        patch.object(runner, 'CATALOG_SESSION_PERSISTENT_UNAVAILABLE_RETRY_DELAY_SECONDS', 0),
    ):
        result = runner.submit_catalog_session(
            runner.build_dispatch(run_id='run-1', email='test@example.com', password='dummy-password'),
            {'screenshot_path': ''},
        )

    assert result['submitted'] is True
    assert result['run_id'] == 'qqagent-test-run'
    assert len(calls) == 2


def test_catalog_update_flow_delegates_to_independent_runner() -> None:
    with patch.object(runner, 'start_catalog_update', lambda **kwargs: {'started': True, 'owner': 'independent_runner', 'kwargs': kwargs}):
        result = arsenal_catalog_update_flow.start_catalog_update(run_id='arsenal-catalog-update-test', email='a@example.com', password='dummy')

    assert result['owner'] == 'independent_runner'
    source = Path(arsenal_catalog_update_flow.__file__).read_text(encoding='utf-8')
    assert 'start_autonomous_login_runner' not in source
    assert '_submit_to_recharge_session' not in source
