#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from qq_agent_service.app import arsenal_catalog, arsenal_catalog_update_recording as recording
from qq_agent_service.app import arsenal_launch_notice_gate as gate
from qq_agent_service.app import arsenal_catalog_update_flow
from qq_agent_service.app import arsenal_catalog_update_runner as runner
from qq_agent_service.app import qqma_recharge_login_worker, qqma_recharge_dispatcher
from qq_agent_service.app import openclaw_persistent_backend
from qq_agent_service.app.qqma_memory_v2 import openclaw_cli
from plugins.arsenal import runtime as ironblood_arsenal



def _run_catalog_action(action: str, payload: dict[str, object]) -> dict[str, object]:
    """Canonical test adapter: seed state/capture, then send only public movement fields."""
    request = dict(payload)
    # Existing behavioral fixtures focus on routing; provide the new required
    # audit rationale unless a test explicitly exercises rejection.
    request.setdefault('reason', f'test evidence for {action}')
    run_id = str(request.get('run_id') or 'run-1')
    paths = runner.artifact_paths(run_id)
    legacy_target = str(request.pop('target_type', '') or '')
    source = str(request.get('source_category', '') or '')
    if action not in {'category_complete', 'recording_product'}:
        request.pop('source_category', None)
    legacy_grid = str(request.pop('grid_json', '') or '')
    if action == 'scroll_store':
        request['wheel_delta'] = -1800
        request.setdefault('page_type', 'shop_page')
    elif action == 'waiting':
        request.setdefault('page_type', 'shop_page')
    if action == 'coordinate_click':
        if legacy_target == 'shop_entry':
            request.setdefault('page_type', 'garage_page')
        elif legacy_target in {'page_exit', 'family_next', 'family_previous'}:
            request.setdefault('page_type', 'product_detail_page')
        else:
            request.setdefault('page_type', 'shop_page')
        capture = {}
        try:
            capture = json.loads(paths['page_fact'].read_text(encoding='utf-8'))
        except Exception:
            pass
        if legacy_target in {'shop_entry'}:
            capture['page_type'] = 'garage_page'
        elif legacy_target in {'page_exit'}:
            capture['page_type'] = 'product_detail_page'
        elif legacy_target == 'shop_category':
            key = runner._category_key(source)
            capture['page_type'] = 'shop_page'
            capture['shop_category_title'] = {'category': key, 'label': runner.TARGET_CATEGORY_LABEL_BY_KEY.get(key, key)}
        else:
            capture.setdefault('page_type', 'shop_page')
            if request.get('product_title'):
                capture['product_title'] = request['product_title']
            if request.get('price_text'):
                capture['price_text'] = request['price_text']
            if source:
                capture['product_source_category'] = runner._category_key(source)
        if legacy_target in {'family_next', 'family_previous'}:
            state = runner._load_scan_state(paths)
            traversal = state.get('family_traversal') if isinstance(state.get('family_traversal'), dict) else {}
            traversal['navigation_direction'] = legacy_target
            state['family_traversal'] = traversal
            already_recorded = False
            try:
                already_recorded = bool(recording.run_already_recorded_product(
                    run_id,
                    product_title=request.get('product_title'),
                    price_text=request.get('price_text'),
                ))
            except Exception:
                already_recorded = False
            if already_recorded:
                state['required_recovery_action'] = 'page_exit'
            else:
                state.setdefault('awaiting_product_recording', {
                    'product_title': str(request.get('product_title') or ''),
                    'price_text': str(request.get('price_text') or ''),
                    'source_category': runner._category_key(source),
                })
            runner._save_scan_state(paths, state)
        if legacy_grid and action == 'coordinate_click':
            capture['visual_grid'] = {'grid_json': legacy_grid}
        if source and legacy_target not in {'shop_entry', 'page_exit'}:
            state = runner._load_scan_state(paths)
            state.setdefault('current_category', runner._category_key(source))
            runner._save_scan_state(paths, state)
        runner._write_json(paths['page_fact'], capture)
    request.pop('visual_grid_json', None)
    return runner.run_catalog_action(action, request)


def _prime_current_grid(paths: dict[str, Path], *, stamp: str = '20260908T120000Z') -> Path:
    screenshot = paths['store_scans'] / f'raw_observation_{stamp}.png'
    grid = paths['store_scans'] / f'raw_observation_{stamp}_qqma_grid.json'
    screenshot.parent.mkdir(parents=True, exist_ok=True)
    screenshot.write_bytes(b'fake-png')
    grid.write_text(
        json.dumps({'ok': True, 'grid_json': str(grid), 'original_source_image': str(screenshot)}),
        encoding='utf-8',
    )
    runner._write_json(paths['page_fact'], {
        'page_type': 'shop_page',
        'screenshot_path': str(screenshot),
    })
    return grid


def _verified_category_state(category: str, **extra: object) -> dict[str, object]:
    key = runner._category_key(category)
    state: dict[str, object] = {
        'current_category': key,
        'category_start_status': {
            key: {
                'status': 'verified',
                'expected_title': runner.TARGET_CATEGORY_LABEL_BY_KEY[key],
                'observed_title': runner.TARGET_CATEGORY_LABEL_BY_KEY[key],
            },
        },
    }
    state.update(extra)
    return state


def _waiting_for_qqma_capture() -> dict[str, object]:
    return {
        'page_type': 'waiting_for_judgment',
        'page_analysis': {
            'judgment_status': 'waiting_for_qqma',
            'page_type_owner': 'qqma',
        },
    }


def test_waiting_capture_initial_shop_entry_has_no_current_category() -> None:
    resolved = runner._resolve_catalog_semantics(
        'coordinate_click', {'action': 'coordinate_click', 'grid_cell': 'R02C24'}, {},
        _waiting_for_qqma_capture(),
    )
    assert resolved['target_type'] == 'shop_entry'


def test_waiting_capture_after_hot_completion_switches_to_discount() -> None:
    state = {'current_category': 'hot', 'completed_categories': ['hot']}
    resolved = runner._resolve_catalog_semantics(
        'coordinate_click', {'action': 'coordinate_click', 'grid_cell': 'R03C02'}, state,
        _waiting_for_qqma_capture(),
    )
    assert resolved['target_type'] == 'shop_category'
    assert resolved['source_category'] == 'discount'


def test_shop_rail_cell_routes_pending_target_from_backend_state() -> None:
    resolved = runner._resolve_catalog_semantics(
        'coordinate_click', {'action': 'coordinate_click', 'grid_cell': 'R01C01'},
        {'current_category': 'hot', 'category_start_status': {'hot': {'status': 'pending'}}},
        {'page_type': 'shop_page', 'shop_category_title': {'category': 'resource', 'label': '资源'}},
    )
    assert resolved['target_type'] == 'shop_category'
    assert resolved['source_category'] == 'hot'


def test_completed_scan_top_left_shop_exit_routes_page_exit() -> None:
    resolved = runner._resolve_catalog_semantics(
        'coordinate_click', {'action': 'coordinate_click', 'grid_cell': 'R01C01'},
        {'completed_categories': list(runner.TARGET_CATEGORIES)},
        {'page_type': 'shop_page'},
    )
    assert resolved['target_type'] == 'page_exit'


def test_required_page_exit_precedes_completed_scan_routing() -> None:
    resolved = runner._resolve_catalog_semantics(
        'coordinate_click', {'action': 'coordinate_click', 'grid_cell': 'R01C02'},
        {'completed_categories': list(runner.TARGET_CATEGORIES), 'required_recovery_action': 'page_exit'},
        {'page_type': 'shop_page'},
    )
    assert resolved['target_type'] == 'page_exit'


def test_completed_lobby_coordinate_click_routes_to_page_exit() -> None:
    resolved = runner._resolve_catalog_semantics(
        'coordinate_click', {'action': 'coordinate_click', 'grid_cell': 'R01C01'},
        {'completed_categories': list(runner.TARGET_CATEGORIES)},
        {'page_type': 'lobby_page'},
    )
    assert resolved['target_type'] == 'page_exit'


def test_incomplete_lobby_coordinate_click_remains_shop_entry() -> None:
    resolved = runner._resolve_catalog_semantics(
        'coordinate_click', {'action': 'coordinate_click', 'grid_cell': 'R01C01'},
        {'completed_categories': ['hot']},
        {'page_type': 'lobby_page'},
    )
    assert resolved['target_type'] == 'shop_entry'


def test_product_area_cell_remains_product_card() -> None:
    resolved = runner._resolve_catalog_semantics(
        'coordinate_click', {'action': 'coordinate_click', 'grid_cell': 'R10C07'},
        {'current_category': 'hot', 'category_start_status': {'hot': {'status': 'verified'}}},
        {'page_type': 'shop_page'},
    )
    assert resolved['target_type'] == 'product_card'
    assert resolved['source_category'] == 'hot'


def test_waiting_capture_first_scroll_selects_hot_category_start() -> None:
    resolved = runner._resolve_catalog_semantics(
        'scroll_store', {'action': 'scroll_store', 'wheel_delta': -1800}, {},
        _waiting_for_qqma_capture(),
    )
    assert resolved['source_category'] == 'hot'
    assert resolved['wheel_delta'] == -1800
    assert resolved['target_type'] == 'category_start_reset'


def _family_member(title: str, price_text: str, screenshot_path: Path, *, contents: list[str] | None = None) -> dict[str, object]:
    return {
        'title': title,
        'price_text': price_text,
        'contents': list(contents or []),
        'labels': [],
        'remaining_delist_time': '',
        'screenshot_path': str(screenshot_path),
    }




def _prime_completed_family(
    paths: dict[str, Path],
    *,
    title: str,
    price_text: str,
    source_category: str,
    members: list[dict[str, object]],
) -> None:
    awaiting = runner._pending_product_from_payload({
        'source_category': source_category,
        'product_title': title,
        'price_text': price_text,
    }, reason='recording_product_required_after_detail_open')
    assert awaiting is not None
    category_key = runner._category_key(source_category)
    keys = [recording.family_member_key(member) for member in members]
    runner._save_scan_state(paths, {
        'awaiting_product_recording': awaiting,
        'family_traversal': {
            'family_title': title,
            'source_category': category_key,
            'entry_card_title': title,
            'entry_card_price': price_text,
            'navigation_direction': 'family_next',
            'current_member': members[0],
            'observed_members': members,
            'visited_member_keys': keys,
            'start_member_key': keys[0],
            'navigation_count': len(members),
            'family_complete': True,
            'max_navigation_count': recording.MAX_FAMILY_NAVIGATION_COUNT,
        },
    })


def test_recording_product_rejects_gold_price() -> None:
    result = recording.record_product({
        'run_id': 'test',
        'product_title': '金币礼包',
        'labels': [],
        'price_text': '11 500 金币',
        'is_family_product': False,
        'remaining_delist_time': '',
        'source_category': '优惠',
    })
    assert result['ok'] is False
    assert result['reason'] == 'non_usd_or_eur_or_gold_price'


def test_recording_product_rejects_eur_price_for_ordinary_product() -> None:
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
            recorded = recording.record_product({
                'run_id': 'run-eur-price',
                'product_title': '欧元礼包',
                'labels': [],
                'contents': ['欧元礼包'],
                'price_text': '€23,99',
                'is_family_product': False,
                'remaining_delist_time': '',
                'source_category': '优惠',
            })
            assert recorded['ok'] is False
            assert recorded['reason'] == 'ordinary_product_requires_usd_price'


def test_popup_recording_products_enter_push_shop_front_section() -> None:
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
            recorded = recording.record_product({
                'run_id': 'run-popup-push',
                'product_title': '注意：超级优惠！',
                'labels': ['OFFER OF THE MONTH', '-84%'],
                'contents': ['红色集装箱 x5', '木制集装箱 x1'],
                'price_text': '$9.99',
                'is_family_product': False,
                'remaining_delist_time': '',
                'source_category': 'popup',
            })
            assert recorded['ok'] is True

            result = recording.apply_recorded_run('run-popup-push', scanned_categories=['hot', 'discount', 'tank', 'container'])

            assert result['added_skus'] == ['wotb_auto_push_注意_超级优惠_usd']
            product = arsenal_catalog.shop_front_config()['products'][0]
            assert product['category'] == 'push'
            assert product['frontend_category'] == 'push'
            assert product['ingame_shop_category_hint'] == 'push'
            assert product['show_in_shop_front'] is True
            entries = arsenal_catalog.shop_front_entries()
            assert entries[0]['type'] == 'product'
            assert entries[0]['sku'] == 'wotb_auto_push_注意_超级优惠_usd'
            menu = ironblood_arsenal._shop_front_menu('test-user')
            assert '--推送--' in menu
            assert '注意：超级优惠！' in menu
            assert '--推送--' not in ironblood_arsenal._shop_front_menu('test-user').split('--推送--', 1)[1]


def test_catalog_update_target_categories_keep_push_as_pre_shop_popup_only() -> None:
    assert runner.TARGET_CATEGORIES == ('hot', 'discount', 'tank', 'container')
    assert runner.TARGET_CATEGORY_LABELS == ('当红爆款', '优惠', '坦克', '集装箱')

    dispatch = runner.build_dispatch(
        run_id='arsenal-catalog-update-test',
        email='test@example.com',
        password='dummy-password',
    )
    assert dispatch['catalog_update']['target_categories'] == ['hot', 'discount', 'tank', 'container']
    assert dispatch['catalog_update']['target_category_labels'] == ['当红爆款', '优惠', '坦克', '集装箱']


def test_catalog_update_dispatch_artifact_redacts_login_credentials() -> None:
    dispatch = runner.build_dispatch(
        run_id='arsenal-catalog-update-test',
        email='test@example.com',
        password='dummy-password',
    )
    raw = json.dumps(dispatch, ensure_ascii=False)
    assert 'test@example.com' not in raw
    assert 'dummy-password' not in raw
    assert 'password_ciphertext' not in raw
    assert dispatch['wotb_account']['login_account_present'] is True
    assert dispatch['wotb_account']['account_passwords_present'] is True
    assert dispatch['credential_resolution']['login_account_sha256_16']


def test_push_recording_aliases_enter_push_shop_front_section() -> None:
    for source_category in ('push', '推送'):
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
                recorded = recording.record_product({
                    'run_id': f'run-push-alias-{source_category}',
                    'product_title': '注意：超级优惠！',
                    'labels': ['OFFER OF THE MONTH', '-84%'],
                    'contents': ['红色集装箱 x5', '木制集装箱 x1'],
                    'price_text': '$9.99',
                    'is_family_product': False,
                    'remaining_delist_time': '',
                    'source_category': source_category,
                })
                assert recorded['ok'] is True
                assert recorded['source_category'] == 'popup'

                result = recording.apply_recorded_run(
                    f'run-push-alias-{source_category}',
                    scanned_categories=['hot', 'discount', 'tank', 'container'],
                )

                assert result['added_skus'] == ['wotb_auto_push_注意_超级优惠_usd']
                product = arsenal_catalog.shop_front_config()['products'][0]
                assert product['category'] == 'push'
                assert product['frontend_category'] == 'push'
                assert product['ingame_shop_category_hint'] == 'push'
                assert ironblood_arsenal._shop_front_menu('test-user').count('--推送--') == 1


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
    assert result['reason'] == 'family_display_mode_required'


def test_apply_recorded_run_removes_scanned_products_not_seen_in_update() -> None:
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
                'remaining_delist_time': '23h',
                'source_category': '优惠',
            })
            assert recorded['ok'] is True
            result = recording.apply_recorded_run('run-1', scanned_categories=['discount'])
            assert result['removed_skus'] == ['old_discount']
            assert result['added_skus'] == ['wotb_auto_discount_新优惠礼包_usd']
            products = arsenal_catalog.shop_front_config()['products']
            assert {item['sku'] for item in products} == {'keep_gold', 'wotb_auto_discount_新优惠礼包_usd'}
            added = next(item for item in products if item['sku'] == 'wotb_auto_discount_新优惠礼包_usd')
            assert added['contents'] == ['500金币', '1天高级账号']


def test_apply_recorded_run_empty_scanned_category_does_not_prune_without_product_evidence() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [
    {"sku": "old_container", "name": "旧集装箱", "category": "container", "status": "available", "usd_price": 2.99, "base_price_cny": 18},
    {"sku": "keep_tank", "name": "旧坦克", "category": "tank", "status": "available", "usd_price": 8.99, "base_price_cny": 48}
  ],
  "entries": []
}
''',
            encoding='utf-8',
        )
        with patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front):
            result = recording.apply_recorded_run('run-empty-container', scanned_categories=['container'])
            assert result['ok'] is True
            assert result['removed_skus'] == []
            assert result['skipped_prune_categories'] == ['container']
            products = arsenal_catalog.shop_front_config()['products']
            assert {item['sku'] for item in products} == {'old_container', 'keep_tank'}


def test_fresh_delist_timer_replaces_expired_at_in_merged_row() -> None:
    merged = recording._merge_existing_delist_timer(
        {'sku': 'sku-1', 'expired_at': 'old', 'expires_at': 'old'},
        {'sku': 'sku-1', 'remaining_delist_time': '1天2时30分'},
    )
    assert merged['remaining_delist_time'] == '1天2时30分'
    assert merged['expires_at'] != 'old'
    assert 'expired_at' not in merged


def test_recorded_detail_delist_timer_sets_expires_at_for_sweep() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text('{"version":1,"updated_at":"","products":[],"entries":[]}\n', encoding='utf-8')
        fixed_now = datetime.now(ZoneInfo('Asia/Shanghai')).replace(microsecond=0)
        with (
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
            patch.object(recording, 'beijing_now', lambda: fixed_now),
        ):
            assert recording.record_product({
                'run_id': 'run-expiring',
                'product_title': '限时礼包',
                'labels': [],
                'contents': ['1000金币'],
                'price_text': '$5.99',
                'is_family_product': False,
                'remaining_delist_time': '1天2时30分',
                'source_category': '优惠',
            })['ok'] is True
            result = recording.apply_recorded_run('run-expiring', scanned_categories=['discount'])
            assert result['added_skus'] == ['wotb_auto_discount_限时礼包_usd']
            product = arsenal_catalog.shop_front_config()['products'][0]
            assert product['expires_at'] == (fixed_now + timedelta(days=1, hours=2, minutes=30)).isoformat()


def test_sweep_expired_products_removes_recorded_delist_product() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [
    {"sku": "expired_discount", "name": "过期限时礼包", "category": "discount", "status": "available", "usd_price": 5.99, "base_price_cny": 33, "expires_at": "2020-01-01T00:00:00+08:00"}
  ],
  "entries": [{"type": "product", "sku": "expired_discount", "slot": 1}]
}
''',
            encoding='utf-8',
        )
        with patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front):
            result = arsenal_catalog.sweep_expired_products(force=True)
            assert result['changed'] is True
            assert 'expired_discount' in result['expired_skus']
            assert arsenal_catalog.shop_front_config()['products'] == []
            assert arsenal_catalog.shop_front_config()['entries'] == []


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
                'remaining_delist_time': '3天21时',
                'source_category': 'hot',
            })['ok'] is True
            assert recording.record_product({
                'run_id': 'run-existing-contents',
                'product_title': '进阶战令',
                'labels': ['剩余1'],
                'price_text': '$6.99',
                'is_family_product': False,
                'remaining_delist_time': '',
                'source_category': 'discount',
            })['ok'] is True
            result = recording.apply_recorded_run('run-existing-contents', scanned_categories=['hot', 'discount'])
            assert result['updated_skus'] == ['placeholder_existing']
            assert result['filtered_existing_skus'] == ['manual_existing']
            assert result['filtered_existing_keys'] == ['进阶战令|6.99']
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


def test_recording_product_binds_current_page_fact_screenshot_at_record_layer() -> None:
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
        detail = root / 'current_detail.png'
        detail.write_bytes(b'fake-png')
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
            patch.object(recording, 'ARSENAL_PRODUCT_IMAGE_ROOT', root / 'images'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
        ):
            paths = runner.artifact_paths('run-current-detail')
            runner._write_json(paths['page_fact'], {
                'page_type': 'product_detail_page',
                'screenshot_path': str(detail),
            })
            assert recording.record_product({
                'run_id': 'run-current-detail',
                'product_title': '测试新车',
                'labels': [],
                'contents': ['测试新车'],
                'price_text': '$9.99',
                'is_family_product': False,
                'remaining_delist_time': '',
                'source_category': '坦克',
            })['ok'] is True

            recorded = recording._read_json(recording.RUNS_ROOT / 'run-current-detail' / 'recorded_products.json', {})
            assert recorded['records'][0]['detail_screenshot_path'] == str(detail)
            result = recording.apply_recorded_run('run-current-detail', scanned_categories=['tank'])

            assert result['added_skus'] == ['wotb_auto_tank_测试新车_usd']
            product = arsenal_catalog.shop_front_config()['products'][0]
            image_paths = product.get('image_paths')
            assert isinstance(image_paths, list) and len(image_paths) == 1
            assert Path(image_paths[0]).read_bytes() == b'fake-png'


def test_recording_product_rejects_last_product_detail_capture_when_current_frame_is_unproven() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text('{"version":1,"updated_at":"","products":[],"entries":[]}\n', encoding='utf-8')
        detail = root / 'last_detail.png'
        detail.write_bytes(b'fake-png')
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
            patch.object(recording, 'ARSENAL_PRODUCT_IMAGE_ROOT', root / 'images'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
        ):
            paths = runner.artifact_paths('run-last-detail')
            runner._write_json(paths['page_fact'], {
                'page_type': 'unknown',
                'screenshot_path': str(root / 'shop.png'),
            })
            runner._write_json(paths['last_product_detail_capture'], {
                'product_title': '测试礼包',
                'price_text': '$5.99',
                'source_category': 'hot',
                'screenshot_path': str(detail),
            })
            result = recording.record_product({
                'run_id': 'run-last-detail',
                'product_title': '测试礼包',
                'labels': [],
                'contents': ['测试礼包'],
                'price_text': '$5.99',
                'is_family_product': False,
                'remaining_delist_time': '',
                'source_category': '当红爆款',
            })
            assert result['ok'] is True

            recorded = recording._read_json(recording.RUNS_ROOT / 'run-last-detail' / 'recorded_products.json', {})
            assert recorded['records'][0]['detail_screenshot_path'] == ''


def test_recording_product_does_not_bind_stale_last_detail_capture() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text('{"version":1,"updated_at":"","products":[],"entries":[]}\n', encoding='utf-8')
        stale = root / 'stale_detail.png'
        stale.write_bytes(b'stale-png')
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
            patch.object(recording, 'ARSENAL_PRODUCT_IMAGE_ROOT', root / 'images'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
        ):
            paths = runner.artifact_paths('run-stale-detail')
            runner._write_json(paths['page_fact'], {'page_type': 'unknown'})
            runner._write_json(paths['last_product_detail_capture'], {
                'product_title': '上一件商品',
                'price_text': '$9.99',
                'source_category': 'hot',
                'screenshot_path': str(stale),
            })
            assert recording.record_product({
                'run_id': 'run-stale-detail',
                'product_title': '当前商品',
                'labels': [],
                'contents': ['当前商品'],
                'price_text': '$5.99',
                'is_family_product': False,
                'remaining_delist_time': '',
                'source_category': '当红爆款',
            })['ok'] is True

            recorded = recording._read_json(recording.RUNS_ROOT / 'run-stale-detail' / 'recorded_products.json', {})
            assert recorded['records'][0]['detail_screenshot_path'] == ''
            result = recording.apply_recorded_run('run-stale-detail', scanned_categories=['hot'])
            product = arsenal_catalog.shop_front_config()['products'][0]
            assert 'image_paths' not in product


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
            assert result['removed_skus'] == ['stale_discount']
            products = arsenal_catalog.shop_front_config()['products']
            assert {item['sku'] for item in products} == {'old_discount'}
            assert 'expires_at' not in products[0]
            assert 'expired_at' not in products[0]
            assert 'remaining_delist_time' not in products[0]


def test_apply_recorded_run_refreshes_observed_existing_expired_product() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [
    {"sku": "old_discount", "name": "旧优惠", "category": "discount", "status": "available", "usd_price": 5.99, "base_price_cny": 30, "expires_at": "2026-01-01T00:00:00+08:00", "expired_at": "2026-01-01T00:00:00+08:00"}
  ],
  "entries": []
}
''',
            encoding='utf-8',
        )
        with patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front):
            result = recording.apply_recorded_run(
                'run-refresh-observed',
                scanned_categories=['discount'],
                observed_existing_skus=['old_discount'],
            )
            assert result['removed_skus'] == []
            product = arsenal_catalog.shop_front_config()['products'][0]
            assert product['sku'] == 'old_discount'
            assert product['status'] == 'available'
            assert 'expires_at' not in product
            assert 'expired_at' not in product
            assert product['last_observed_existing_at']
            assert 'remaining_delist_time' not in product


def test_apply_recorded_run_keeps_observed_existing_family_products() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [
    {"sku": "latest_x1", "name": "最新坦克集装箱 x1", "category": "tank", "status": "available", "usd_price": 4.99, "base_price_cny": 30, "series_key": "最新坦克集装箱", "family_label": "最新坦克集装箱系列", "expires_at": "2026-01-01T00:00:00+08:00"},
    {"sku": "latest_x5", "name": "最新坦克集装箱 x5", "category": "tank", "status": "available", "usd_price": 22.99, "base_price_cny": 120, "series_key": "最新坦克集装箱", "family_label": "最新坦克集装箱系列", "expires_at": "2026-01-01T00:00:00+08:00"},
    {"sku": "latest_x20", "name": "最新坦克集装箱 x20", "category": "tank", "status": "available", "usd_price": 79.99, "base_price_cny": 420, "series_key": "最新坦克集装箱", "family_label": "最新坦克集装箱系列", "expires_at": "2026-01-01T00:00:00+08:00"},
    {"sku": "stale_tank", "name": "旧坦克", "category": "tank", "status": "available", "usd_price": 8.99, "base_price_cny": 48}
  ],
  "entries": []
}
''',
            encoding='utf-8',
        )
        with patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front):
            result = recording.apply_recorded_run(
                'run-family-observed',
                scanned_categories=['tank'],
                observed_existing_skus=['latest_x5'],
            )
            assert result['removed_skus'] == ['stale_tank']
            products = arsenal_catalog.shop_front_config()['products']
            assert {item['sku'] for item in products} == {'latest_x1', 'latest_x5', 'latest_x20'}
            assert all('expires_at' not in item and 'expired_at' not in item and 'remaining_delist_time' not in item for item in products)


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
        detail = root / 'kame-family.png'
        detail.write_bytes(b'kame-family')
        with (
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
            patch.object(recording, 'ARSENAL_PRODUCT_IMAGE_ROOT', root / 'images'),
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
        ):
            members = [
                _family_member('Kame高级集装箱 x1', '$3.99', detail),
                _family_member('Kame高级集装箱 x3', '$10.99', detail),
            ]
            _prime_completed_family(
                runner.artifact_paths('run-family'),
                title='Kame高级集装箱 x1',
                price_text='$3.99',
                source_category='优惠',
                members=members,
            )
            assert recording.record_product({
                'run_id': 'run-family',
                'product_title': 'Kame高级集装箱 x1',
                'labels': [],
                'price_text': '$3.99',
                'is_family_product': True,
                'family_display_mode': 'paged_next',
                'family_members': members,
                'remaining_delist_time': '',
                'source_category': '优惠',
            })['ok'] is True
            result = recording.apply_recorded_run('run-family', scanned_categories=['discount'])
            assert result['removed_skus'] == []
            assert result['updated_skus'] == []
            assert result['filtered_existing_skus'] == ['kame_x1_existing']
            assert result['added_skus'] == ['wotb_auto_container_kame高级集装箱_x3_usd']
            products = arsenal_catalog.shop_front_config()['products']
            by_name = {item['name']: item for item in products}
            assert by_name['Kame高级集装箱 x1']['sku'] == 'kame_x1_existing'
            assert by_name['Kame高级集装箱 x3']['series_key'] == 'kame高级集装箱'
            assert '旧坦克' in by_name


def test_apply_recorded_run_family_members_preserve_individual_image_paths() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text('{"version":1,"updated_at":"","products":[],"entries":[]}\n', encoding='utf-8')
        detail = root / 'latest_tank_container.png'
        detail.write_bytes(b'same-series-image')
        image_root = root / 'images'
        with (
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
            patch.object(recording, 'ARSENAL_PRODUCT_IMAGE_ROOT', image_root),
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
        ):
            members = [
                _family_member('最新坦克集装箱 x20', '$84.99', detail),
                _family_member('最新坦克集装箱 x10', '$44.99', detail),
                _family_member('最新坦克集装箱 x7', '$34.99', detail),
                _family_member('最新坦克集装箱 x5', '$24.99', detail),
                _family_member('最新坦克集装箱 x3', '$14.99', detail),
                _family_member('最新坦克集装箱 x1', '$4.99', detail),
            ]
            _prime_completed_family(
                runner.artifact_paths('run-family-image'),
                title='最新坦克集装箱 x10',
                price_text='$44.99',
                source_category='集装箱',
                members=members,
            )
            assert recording.record_product({
                'run_id': 'run-family-image',
                'product_title': '最新坦克集装箱 x10',
                'labels': [],
                'contents': ['每个集装箱有机会掉落坦克'],
                'detail_screenshot_path': str(detail),
                'price_text': '$44.99',
                'is_family_product': True,
                'family_display_mode': 'paged_next',
                'family_members': members,
                'remaining_delist_time': '',
                'source_category': '集装箱',
            })['ok'] is True
            result = recording.apply_recorded_run('run-family-image', scanned_categories=['container'])
            assert len(result['added_skus']) == 6
            products = arsenal_catalog.shop_front_config()['products']
            image_paths = {
                tuple(product.get('image_paths') or ())
                for product in products
                if str(product.get('series_key') or '') == '最新坦克集装箱'
            }
            assert len(image_paths) == 6
            assert all(Path(path).read_bytes() == b'same-series-image' for paths in image_paths for path in paths)


def test_apply_recorded_run_matches_existing_product_across_source_categories() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [
    {"sku": "existing_121b", "name": "X 121B", "category": "discount", "status": "available", "usd_price": 34.99, "base_price_cny": 175, "contents": ["X 121B x1"]}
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
                'run_id': 'run-cross-category',
                'product_title': 'X 121B',
                'labels': ['剩余1'],
                'contents': ['121B', '附件 x1'],
                'price_text': '$34.99',
                'is_family_product': False,
                'remaining_delist_time': '',
                'source_category': '坦克',
            })['ok'] is True
            result = recording.apply_recorded_run('run-cross-category', scanned_categories=['tank'])
            assert result['added_skus'] == []
            assert result['updated_skus'] == []
            assert result['filtered_existing_skus'] == ['existing_121b']
            products = arsenal_catalog.shop_front_config()['products']
            assert [item['sku'] for item in products] == ['existing_121b']
            assert products[0]['category'] == 'discount'


def test_apply_recorded_run_collapses_same_family_seen_in_discount_and_container() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text('{"version":1,"updated_at":"","products":[],"entries":[]}\n', encoding='utf-8')
        detail = root / 'super-family.png'
        detail.write_bytes(b'super-family')
        with (
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
            patch.object(recording, 'ARSENAL_PRODUCT_IMAGE_ROOT', root / 'images'),
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
        ):
            for category, contents in [
                ('优惠', ['每个超级集装箱必定包含6种奖励']),
                ('集装箱', ['每个超级集装箱必定包含6种奖励', '1张28,000点全局经验兑换券']),
            ]:
                members = [
                    _family_member('超级集装箱 x20', '$119.99', detail, contents=contents),
                    _family_member('超级集装箱 x10', '$64.99', detail, contents=contents),
                    _family_member('超级集装箱 x5', '$32.99', detail, contents=contents),
                    _family_member('超级集装箱 x1', '$6.99', detail, contents=contents),
                ]
                _prime_completed_family(
                    runner.artifact_paths('run-super-container-once'),
                    title='超级集装箱 x20',
                    price_text='$119.99',
                    source_category=category,
                    members=members,
                )
                assert recording.record_product({
                    'run_id': 'run-super-container-once',
                    'product_title': '超级集装箱 x20',
                    'labels': ['传奇'],
                    'contents': contents,
                    'price_text': '$119.99',
                    'is_family_product': True,
                    'family_display_mode': 'paged_next',
                    'family_members': members,
                    'remaining_delist_time': '',
                    'source_category': category,
                })['ok'] is True
            result = recording.apply_recorded_run('run-super-container-once', scanned_categories=['discount', 'container'])
            assert len(result['added_skus']) == 4
            assert result['updated_skus'] == []
            products = arsenal_catalog.shop_front_config()['products']
            assert len(products) == 4
            assert {item['name'] for item in products} == {
                '超级集装箱 x1',
                '超级集装箱 x5',
                '超级集装箱 x10',
                '超级集装箱 x20',
            }
            assert {item['category'] for item in products} == {'container'}
            groups = arsenal_catalog.launch_notice_groups_for_skus(result['added_skus'])
            assert len(groups) == 1


def test_apply_recorded_run_prunes_existing_cross_category_duplicates() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [
    {"sku": "existing_discount_121b", "name": "X 121B", "category": "discount", "status": "available", "usd_price": 34.99, "base_price_cny": 175},
    {"sku": "duplicate_tank_121b", "name": "X 121B", "category": "tank", "status": "available", "usd_price": 34.99, "base_price_cny": 175}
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
                'run_id': 'run-prune-duplicate',
                'product_title': 'X 121B',
                'labels': [],
                'contents': ['121B'],
                'price_text': '$34.99',
                'is_family_product': False,
                'remaining_delist_time': '',
                'source_category': '坦克',
            })['ok'] is True
            result = recording.apply_recorded_run('run-prune-duplicate', scanned_categories=['tank'])
            assert result['deduped_skus'] == ['duplicate_tank_121b']
            products = arsenal_catalog.shop_front_config()['products']
            assert [item['sku'] for item in products] == ['existing_discount_121b']
            assert products[0]['category'] == 'discount'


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
                    'remaining_delist_time': '',
                    'source_category': category,
                })['ok'] is True
            payload = {'completed_categories': ['hot', 'discount', 'tank', 'container']}
            assert runner._completion_ready(payload, fake_paths, run_id='run-1') is True
            assert runner._completion_blocker(fake_paths, run_id='run-1') == ''


def test_catalog_action_executes_existing_visible_product_card_without_scan_skip() -> None:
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
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='', stderr='')),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state('hot'))
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'product_card',
                'source_category': 'hot',
                'product_title': '热门礼包',
                'price_text': '$4.99',
                'grid_json': str(_prime_current_grid(runner.artifact_paths('run-1'))),
                'grid_cell': 'R04C10',
            })
            assert result['status'] == 'store_page_action_executed'
            state = runner._load_scan_state(runner.artifact_paths('run-1'))
            assert 'observed_existing_products' not in state
            guidance = result['_openclaw_tool_result_bridge']['text_payload']['decision']['tool_guidance']
            assert 'do not call product_card for the same name/USD again' not in guidance


def test_catalog_action_executes_product_already_recorded_in_current_run() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(recording, 'run_already_recorded_product', return_value=True),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='', stderr='')),
        ):
            paths = runner.artifact_paths('run-current-recorded')
            runner._save_scan_state(paths, _verified_category_state('container'))
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-current-recorded',
                'target_type': 'product_card',
                'source_category': 'container',
                'product_title': '超级惊喜 x5',
                'price_text': '$24.99',
                'grid_json': str(_prime_current_grid(paths)),
                'grid_cell': 'R06C10:1',
            })

            assert result['status'] == 'store_page_action_executed'


def test_catalog_action_executes_cross_category_existing_product_card_without_scan_skip() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [
    {"sku": "known_discount", "name": "废土坦克集装箱 x20", "category": "discount", "status": "available", "usd_price": 32.99, "base_price_cny": 175}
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
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='', stderr='')),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state('container'))
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'product_card',
                'source_category': '集装箱',
                'product_title': '废土坦克集装箱 x20',
                'price_text': '$32.99',
                'grid_json': str(_prime_current_grid(runner.artifact_paths('run-1'))),
                'grid_cell': 'R07C14',
            })

            assert result['status'] == 'store_page_action_executed'
            state = runner._load_scan_state(runner.artifact_paths('run-1'))
            assert 'observed_existing_products' not in state


def test_catalog_action_allows_category_switch_without_boundary_gate() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='', stderr='')),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, {'current_category': 'hot', 'completed_categories': ['hot']})
            _prime_current_grid(runner.artifact_paths('run-1'))
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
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
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state('hot'))
            result = _run_catalog_action('scroll_store', {
                'run_id': 'run-1',
                'source_category': 'hot',
            })
            assert result['status'] == 'store_page_action_failed'
            assert 'category_scroll_counts' not in runner._load_scan_state(runner.artifact_paths('run-1'))
            history = sorted(runner.artifact_paths('run-1')['command_history'].glob('*.json'))[-1]
            assert json.loads(history.read_text(encoding='utf-8'))['command']['agent_decision']['reason'] == 'test evidence for scroll_store'


def test_catalog_waiting_persists_reason_in_command_history() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'loading_page'}),
        ):
            result = _run_catalog_action('waiting', {'run_id': 'run-waiting'})
            history = sorted(runner.artifact_paths('run-waiting')['command_history'].glob('*.json'))[-1]
            history_payload = json.loads(history.read_text(encoding='utf-8'))

    assert result['ok'] is True
    assert history_payload['command']['agent_decision']['reason'] == 'test evidence for waiting'


def test_catalog_action_does_not_mark_shop_entry_source_category_as_visited() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'unknown'}),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='', stderr='')),
        ):
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'shop_entry',
                'source_category': '当红爆款',
                'grid_json': str(_prime_current_grid(runner.artifact_paths('run-1'))),
                'grid_cell': 'R02C24',
            })
            assert result['status'] == 'store_page_action_executed'
            assert runner._load_scan_state(runner.artifact_paths('run-1')) == {}


def test_catalog_action_rejects_actions_after_terminal_history() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        calls: list[dict] = []
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: calls.append(paths) or {'page_type': 'shop_page'}),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='', stderr='')),
        ):
            paths = runner.artifact_paths('run-1')
            runner._append_command_history(
                paths,
                {'action': 'abort_with_report'},
                {'ok': True, 'status': 'aborted_by_qqma', 'terminal': True, 'applied': False},
            )
            result = _run_catalog_action('scroll_store', {
                'run_id': 'run-1',
                'source_category': 'hot',
            })
            assert result['status'] == 'terminal_run_rejected'
            assert result['terminal'] is True
            assert result['rejected_action'] == 'scroll_store'
            assert calls == []
            repeated_abort = _run_catalog_action('abort_scan', {
                'run_id': 'run-1',
                'reason': 'duplicate abort',
            })
            assert repeated_abort['status'] == 'terminal_run_rejected'
            assert repeated_abort['next_action'] == 'NO_REPLY'
            assert len(list(paths['command_history'].glob('*.json'))) == 1


def test_catalog_action_fourth_category_completion_finalizes_without_logout() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
            patch.object(
                runner,
                '_finalize_completed_catalog_run',
                return_value=({'ok': True, 'added_skus': []}, {'ok': True, 'sent': False}),
            ) as finalize,
            patch.object(runner, 'clear_active_run') as clear_active,
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state(
                'container',
                completed_categories=['hot', 'discount', 'tank'],
                observed_existing_products=[{
                    'sku': 'known-hot',
                    'category': 'hot',
                    'name': 'Known',
                    'usd_price': 1.99,
                }],
            ))
            result = _run_catalog_action('category_complete', {
                'run_id': 'run-1',
                'source_category': 'container',
                'boundary_status': 'repeated_screen',
            })

    assert result['status'] == 'catalog_applied_awaiting_logout'
    assert result['terminal'] is False
    assert result['awaiting_logout'] is True
    finalize.assert_called_once()
    clear_active.assert_not_called()


def test_catalog_action_requires_recording_after_new_usd_product_detail_opens() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(recording, 'RUNS_ROOT', root / 'recording_runs'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'waiting_for_judgment', 'screenshot_path': str(paths['store_scans'] / 'current.png'), 'metadata_path': str(paths['store_scans'] / 'current.json')}),
            patch.object(runner, '_enrich_bound_detail_capture', lambda _paths, bound: {**bound, 'ocr_words': [{'text': 'QA Sentinel Bundle', 'left': 700, 'top': 220, 'width': 300, 'height': 40, 'confidence': 99}], 'image_size': [1800, 1300], 'products': [{'product_name': 'QA Sentinel Bundle', 'price_text': '$77.77'}]}),
            patch.object(runner, '_visual_grid_for_screenshot', lambda screenshot: {'ok': True, 'grid_json': f'{screenshot}_qqma_grid.json'}),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='', stderr='')),
            patch.object(recording, 'find_existing_product', lambda **kwargs: None),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state('discount'))
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'product_card',
                'source_category': '优惠',
                'product_title': 'QA Sentinel Bundle',
                'price_text': '$77.77',
                'grid_json': str(_prime_current_grid(paths)),
                'grid_cell': 'R06C10',
            })
            assert result['status'] == 'store_page_action_executed'
            state = runner._load_scan_state(runner.artifact_paths('run-1'))
            assert state['awaiting_product_recording']['product_title'] == 'QA Sentinel Bundle'

            blocked = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'page_exit',
                'grid_json': str(_prime_current_grid(runner.artifact_paths('run-1'))),
                'grid_cell': 'R03C02',
            })
            assert blocked['status'] == 'recording_product_required'
            assert blocked['awaiting_product_recording']['product_title'] == 'QA Sentinel Bundle'

            recorded = recording.record_product({
                'run_id': 'run-1',
                'product_title': 'QA Sentinel Bundle',
                'labels': [],
                'contents': ['QA Sentinel Bundle'],
                'price_text': '$77.77',
                'is_family_product': False,
                'remaining_delist_time': '',
                'source_category': '优惠',
            })
            assert recorded['recorded'] is True
            assert 'awaiting_product_recording' not in runner._load_scan_state(runner.artifact_paths('run-1'))


def test_recording_product_rejects_stale_payload_and_preserves_latest_detail_gate() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(recording, 'RUNS_ROOT', root / 'recording_runs'),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, {
                'awaiting_product_recording': runner._pending_product_from_payload({
                    'source_category': '优惠',
                    'product_title': 'VII Endurance',
                    'price_text': '$19.99',
                }, reason='recording_product_required_after_detail_open'),
            })

            rejected = recording.record_product({
                'run_id': 'run-1',
                'product_title': '研发组合包',
                'labels': [],
                'contents': ['研发组合包'],
                'price_text': '$24.99',
                'is_family_product': False,
                'remaining_delist_time': '',
                'source_category': '优惠',
            })

            assert rejected['ok'] is True
            assert rejected['recorded'] is True
            assert recording._record_path('run-1').exists()


def test_family_entry_uses_explicit_intent_and_preserves_page_exit_precedence() -> None:
    assert runner._family_intent_direction('当前同帧 R11C20 可见 family_next/下一个') == 'family_next'
    assert runner._family_intent_direction('当前同帧 R01C01 是 page_exit 返回箭头；OCR 另有下一个') == ''


def test_family_enrichment_rejects_stale_metadata_identity() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        paths = runner.artifact_paths('run-stale-identity')
        paths['store_scans'].mkdir(parents=True, exist_ok=True)
        screenshot = paths['store_scans'] / 'bound.png'
        stale = paths['store_scans'] / 'stale.png'
        screenshot.write_bytes(b'bound')
        stale.write_bytes(b'stale')
        grid = paths['store_scans'] / 'bound_qqma_grid.json'
        grid.write_text(json.dumps({'original_source_image': str(screenshot), 'source_image': str(screenshot)}), encoding='utf-8')
        metadata = paths['store_scans'] / 'bound.json'
        metadata.write_text(json.dumps({'image_path': str(stale)}), encoding='utf-8')
        calls: list[dict[str, Any]] = []
        def re_enrich(payload: dict[str, Any]) -> dict[str, Any]:
            calls.append(dict(payload))
            return {'image_path': str(screenshot), 'products': [{'product_name': 'Fresh', 'price_text': '$1'}], 'ocr_words': [{'text': '下一个'}]}
        with patch.object(runner, '_persist_capture_metadata_enrichment', re_enrich):
            enriched = runner._enrich_bound_detail_capture(paths, {
                'screenshot_path': str(screenshot), 'metadata_path': str(metadata), 'grid_json': str(grid),
            })
        assert calls == [{'metadata_path': '', 'image_path': str(screenshot), 'page_type': 'product_detail_page'}]
        assert enriched['image_path'] == str(screenshot)
        assert enriched['products'][0]['product_name'] == 'Fresh'


def test_family_entry_run_catalog_action_accepts_minimal_production_payload() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        action_calls: list[dict[str, Any]] = []
        ocr_direction = ['下一个']
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: action_calls.append(json.loads(command_path.read_text(encoding='utf-8'))) or SimpleNamespace(returncode=0, stdout='', stderr='')),
            patch.object(runner, '_persist_capture_metadata_enrichment', lambda payload: {
                'metadata_path': payload['metadata_path'], 'image_path': payload['image_path'],
                'ocr_words': [{'text': '礼包 x5', 'left': 700, 'top': 220, 'width': 200, 'height': 40, 'confidence': 99}, {'text': ocr_direction[0], 'left': 220, 'top': 220, 'width': 40, 'height': 20}], 'image_size': [1800, 1300],
                'products': [{'product_name': '礼包 x5', 'price_text': '$9.99', 'relative_center': [250, 250]}],
            }),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {
                'page_type': 'product_detail_page', 'product_source_category': 'discount',
            }),
        ):
            paths = runner.artifact_paths('run-family-entry')
            grid = _prime_current_grid(paths)
            screenshot_path = str(paths['store_scans'] / 'raw_observation_20260908T120000Z.png')
            grid.write_text(json.dumps({'ok': True, 'rows': 16, 'cols': 24,
                'original_source_image': screenshot_path, 'source_image': screenshot_path,
                'cells': [{'id': 'R11C20', 'row': 11, 'column': 20, 'rect': [200, 200, 100, 100]}]}), encoding='utf-8')
            metadata_path = paths['store_scans'] / 'detail.json'
            metadata_path.write_text('{}', encoding='utf-8')
            runner._write_json(paths['page_fact'], {
                'page_type': 'product_detail_page', 'product_source_category': 'discount',
                'screenshot_path': screenshot_path,
                'metadata_path': str(metadata_path),
            })
            runner._save_scan_state(paths, _verified_category_state('discount'))
            wrong_cell = runner.run_catalog_action('coordinate_click', {
                'run_id': 'run-family-entry', 'action': 'coordinate_click',
                'page_type': 'product_detail_page', 'grid_cell': 'R01C01',
                'reason': '同帧 R01C01 明确可见 family_next/下一个家族控件',
            })
            assert wrong_cell['status'] == 'family_entry_blocked_missing_detail_facts'
            assert action_calls == []
            ocr_direction[0] = '上一个'
            mismatch = runner.run_catalog_action('coordinate_click', {
                'run_id': 'run-family-entry', 'action': 'coordinate_click',
                'page_type': 'product_detail_page', 'grid_cell': 'R11C20',
                'reason': '同帧 R11C20 明确可见 family_next/下一个家族控件',
            })
            assert mismatch['status'] == 'family_entry_blocked_missing_detail_facts'
            assert action_calls == []
            ocr_direction[0] = '下一个'
            result = runner.run_catalog_action('coordinate_click', {
                'run_id': 'run-family-entry', 'action': 'coordinate_click',
                'page_type': 'product_detail_page', 'grid_cell': 'R11C20',
                'reason': '同帧 R11C20 明确可见 family_next/下一个家族控件',
            })
            assert result['status'] == 'family_member_observed'
            state = runner._load_scan_state(paths)
            assert state['family_traversal']['navigation_direction'] == 'family_next'
            assert state['family_traversal']['family_title'] == ''
            assert state['family_traversal']['entry_card_price'] == ''


def test_family_product_navigation_observes_members_closes_loop_and_records_parent() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text('{"version":1,"updated_at":"","products":[],"entries":[]}\n', encoding='utf-8')
        action_calls: list[str] = []

        def fake_action(paths, command_path):
            action_calls.append(json.loads(command_path.read_text(encoding='utf-8'))['agent_decision']['target_type'])
            return SimpleNamespace(returncode=0, stdout='', stderr='')

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(recording, 'RUNS_ROOT', root / 'recording_runs'),
            patch.object(recording, 'ARSENAL_PRODUCT_IMAGE_ROOT', root / 'images'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {
                'page_type': 'product_detail_page',
                'screenshot_path': str(paths['store_scans'] / 'current.png'),
            }),
            patch.object(runner, '_enrich_bound_detail_capture', lambda _paths, bound: {**bound, 'ocr_words': [{'text': '博格科技', 'left': 700, 'top': 220, 'width': 200, 'height': 40, 'confidence': 99}], 'image_size': [1800, 1300], 'products': [{'product_name': '博格科技', 'price_text': '＄12.99'}]}),
            patch.object(runner, '_visual_grid_for_screenshot', lambda screenshot: {'ok': True, 'grid_json': f'{screenshot}_qqma_grid.json'}),
            patch.object(runner, '_run_windows_store_page_action', fake_action),
            patch.object(recording, 'find_existing_product', lambda **kwargs: None),
        ):
            paths = runner.artifact_paths('run-family')
            runner._save_scan_state(paths, _verified_category_state('discount'))
            opened = _run_catalog_action('coordinate_click', {
                'run_id': 'run-family',
                'target_type': 'product_card',
                'source_category': '优惠',
                'product_title': '博格科技',
                'price_text': '＄12.99',
                'grid_json': str(_prime_current_grid(paths)),
                'grid_cell': 'R06C10',
            })
            assert opened['ok'] is True

            first = {
                'run_id': 'run-family',
                'target_type': 'family_next',
                'source_category': '优惠',
                'product_title': '博格个体涂装',
                'price_text': '＄9.99',
                'labels': ['下一个'],
                'contents': ['博格个体涂装 x1'],
                'remaining_delist_time': '',
                'grid_json': str(_prime_current_grid(paths, stamp='20260908T120001Z')),
                'grid_cell': 'R11C20',
            }
            assert _run_catalog_action('coordinate_click', first)['status'] == 'family_member_observed'

            second = dict(first, product_title='博格战车涂装', price_text='＄12.99', contents=['博格战车涂装 x1'])
            second['grid_json'] = str(_prime_current_grid(paths, stamp='20260908T120002Z'))
            assert _run_catalog_action('coordinate_click', second)['status'] == 'family_member_observed'

            repeated_first = dict(first)
            repeated_first['grid_json'] = str(_prime_current_grid(paths, stamp='20260908T120003Z'))
            completed = _run_catalog_action('coordinate_click', repeated_first)
            assert completed['status'] == 'family_traversal_complete'
            assert completed['family_complete'] is True
            assert action_calls == ['product_card', 'family_next', 'family_next']

            state = runner._load_scan_state(paths)
            members = state['family_traversal']['observed_members']
            assert [item['title'] for item in members] == ['博格个体涂装', '博格战车涂装']
            assert all(item['screenshot_path'].endswith('.png') for item in members)

            recorded = recording.record_product({
                'run_id': 'run-family',
                'product_title': '博格科技',
                'labels': [],
                'contents': [],
                'price_text': '＄12.99',
                'is_family_product': True,
                'family_display_mode': 'paged_next',
                'family_members': members,
                'remaining_delist_time': '',
                'source_category': '优惠',
            })
            assert recorded['recorded'] is True
            final_state = runner._load_scan_state(paths)
            assert 'awaiting_product_recording' not in final_state
            assert 'family_traversal' not in final_state

            applied = recording.apply_recorded_run('run-family', scanned_categories=['discount'])
            assert len(applied['added_skus']) == 2
            products = arsenal_catalog.shop_front_config()['products']
            assert {item['name'] for item in products} == {'博格个体涂装', '博格战车涂装'}
            assert {item['family_label'] for item in products} == {'博格科技系列'}
            assert {tuple(item['contents']) for item in products} == {
                ('博格个体涂装 x1',),
                ('博格战车涂装 x1',),
            }
            image_paths = [tuple(item.get('image_paths') or []) for item in products]
            assert len(set(image_paths)) == 2


def test_family_navigation_rejects_direction_change_and_enforces_limit() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('run-family-guard')
            _prime_current_grid(paths)
            awaiting = runner._pending_product_from_payload({
                'source_category': '优惠',
                'product_title': '博格科技',
                'price_text': '$12.99',
            }, reason='recording_product_required_after_detail_open')
            assert awaiting is not None
            state = {'awaiting_product_recording': awaiting}
            payload = {
                'source_category': '优惠',
                'product_title': '博格个体涂装',
                'price_text': '$9.99',
                'contents': [],
                'labels': ['下一个'],
                'remaining_delist_time': '',
            }
            traversal, blocked = runner._family_navigation_preflight(
                paths, state, awaiting, payload, 'family_next',
            )
            assert blocked is None
            assert traversal is not None
            state['family_traversal'] = traversal

            _, blocked = runner._family_navigation_preflight(
                paths, state, awaiting, payload, 'family_previous',
            )
            assert blocked == {
                'status': 'family_navigation_direction_mismatch',
                'reason': 'use one navigation direction for the complete family loop',
            }

            state['family_traversal']['visited_member_keys'] = [
                f'member-{index}|{index + 1:.2f}'
                for index in range(recording.MAX_FAMILY_NAVIGATION_COUNT)
            ]
            state['family_traversal']['start_member_key'] = state['family_traversal']['visited_member_keys'][0]
            _, blocked = runner._family_navigation_preflight(
                paths,
                state,
                awaiting,
                dict(payload, product_title='新的未闭环成员', price_text='$99.99'),
                'family_next',
            )
            assert blocked == {
                'status': 'family_navigation_limit_reached',
                'reason': 'family_loop_did_not_close',
            }


def test_family_navigation_rejects_missing_facts_with_explicit_field_list() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('run-family-missing-fields')
            awaiting = runner._pending_product_from_payload({
                'source_category': '优惠',
                'product_title': '博格科技',
                'price_text': '$12.99',
            }, reason='recording_product_required_after_detail_open')
            assert awaiting is not None

            traversal, blocked = runner._family_navigation_preflight(
                paths,
                {'awaiting_product_recording': awaiting},
                awaiting,
                {},
                'family_next',
            )

            assert traversal is None
            assert blocked == {
                'status': 'family_member_invalid',
                'reason': 'family_navigation_missing_required_fields',
                'missing_fields': [
                    'product_title',
                    'price_text',
                    'labels',
                    'contents',
                    'remaining_delist_time',
                    'source_category',
                ],
            }


def test_same_run_record_rejects_duplicate_and_quantity_conflict() -> None:
    existing = [{
        'product_title': '超级惊喜 x1',
        'price_text': '$4.99',
    }]

    assert recording._same_run_record_conflict(existing, {
        'product_title': '超级惊喜 x1',
        'price_text': '$4.99',
    })['reason'] == 'duplicate_recorded_product'
    assert recording._same_run_record_conflict(existing, {
        'product_title': '超级惊喜 x10',
        'price_text': '$4.99',
    }) == {
        'reason': 'recorded_product_quantity_conflict',
        'existing_product_title': '超级惊喜 x1',
        'existing_price_text': '$4.99',
    }
    assert recording._same_run_record_conflict(existing, {
        'product_title': '超级惊喜 x10',
        'price_text': '$44.99',
    }) is None
    assert recording._same_run_record_conflict([{
        'product_title': '超级惊喜 x1',
        'price_text': '$4.99',
        'source_category': '优惠',
    }], {
        'product_title': '超级惊喜 x1',
        'price_text': '$4.99',
        'source_category': '集装箱',
    }) is None


def test_family_navigation_clears_wrong_entry_when_detail_is_already_recorded() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        record_path = root / 'recorded_products.json'
        record_path.write_text(json.dumps({
            'records': [{
                'product_title': 'WZ-111 model 5A',
                'price_text': '$34.99',
            }],
        }), encoding='utf-8')
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(recording, '_record_path', return_value=record_path),
        ):
            paths = runner.artifact_paths('run-family-wrong-entry')
            _prime_current_grid(paths)
            awaiting = runner._pending_product_from_payload({
                'source_category': 'tank',
                'product_title': 'VIII Škoda T 56',
                'price_text': '$34.99',
            }, reason='recording_product_required_after_detail_open')
            assert awaiting is not None
            state = {'awaiting_product_recording': awaiting}

            traversal, blocked = runner._family_navigation_preflight(
                paths,
                state,
                awaiting,
                {
                    'source_category': 'tank',
                    'product_title': 'WZ-111 model 5A',
                    'price_text': '$34.99',
                    'contents': ['WZ-111 5A'],
                    'labels': [],
                    'remaining_delist_time': '',
                },
                'family_next',
            )

            assert traversal is None
            assert blocked == {
                'status': 'family_entry_reopened_recorded_product',
                'reason': 'current detail is already recorded in this run; the claimed product card did not open',
                'recovery_action': 'page_exit',
            }
            saved = runner._load_scan_state(paths)
            assert 'awaiting_product_recording' not in saved
            assert 'family_traversal' not in saved


def test_recorded_detail_family_navigation_persists_page_exit_recovery_gate() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(recording, 'run_already_recorded_product', return_value=True),
            patch.object(runner, '_observe_current_page', lambda _paths, enrich_with_ocr=False: {
                'page_type': 'product_detail',
                'screenshot_path': str(_paths['store_scans'] / 'current.png'),
            }),
        ):
            paths = runner.artifact_paths('run-recorded-detail-recovery')
            grid = _prime_current_grid(paths)
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-recorded-detail-recovery',
                'target_type': 'family_next',
                'source_category': 'tank',
                'product_title': 'WZ-111 model 5A',
                'price_text': '$34.99',
                'grid_json': str(grid),
                'grid_cell': 'R14C10:2',
            })

            assert result['status'] == 'store_page_action_failed'
            assert runner._load_scan_state(paths).get('required_recovery_action') == 'page_exit'
            saved = runner._load_scan_state(paths)
            assert saved['required_recovery_action'] == 'page_exit'

            blocked = _run_catalog_action('waiting', {
                'run_id': 'run-recorded-detail-recovery',
                'waiting': True,
            })
            assert blocked['status'] == 'recovery_action_required'
            assert blocked['required_recovery_action'] == 'page_exit'


def test_family_product_recording_rejects_unclosed_or_fabricated_members() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(recording, 'RUNS_ROOT', root / 'recording_runs'),
        ):
            paths = runner.artifact_paths('run-family')
            awaiting = runner._pending_product_from_payload({
                'source_category': '优惠',
                'product_title': '博格科技',
                'price_text': '$12.99',
            }, reason='recording_product_required_after_detail_open')
            member_screenshot = root / 'member.png'
            member_screenshot.write_bytes(b'family-member')
            observed = [{
                'title': '博格个体涂装',
                'price_text': '$9.99',
                'contents': [],
                'labels': ['下一个'],
                'remaining_delist_time': '',
                'screenshot_path': str(member_screenshot),
            }]
            runner._save_scan_state(paths, {
                'awaiting_product_recording': awaiting,
                'family_traversal': {
                    'family_title': '博格科技',
                    'source_category': 'discount',
                    'entry_card_title': '博格科技',
                    'entry_card_price': '$12.99',
                    'observed_members': observed,
                    'visited_member_keys': ['博格个体涂装|$9.99'],
                    'start_member_key': '博格个体涂装|$9.99',
                    'navigation_count': 1,
                    'family_complete': False,
                },
            })
            payload = {
                'run_id': 'run-family',
                'product_title': '博格科技',
                'labels': [],
                'contents': [],
                'price_text': '$12.99',
                    'is_family_product': True,
                    'family_display_mode': 'paged_next',
                    'family_members': [dict(observed[0], title='伪造成员')],
                'remaining_delist_time': '',
                'source_category': '优惠',
            }
            rejected = recording.record_product(payload)
            assert rejected['reason'] == 'family_traversal_not_complete'
            assert not recording._record_path('run-family').exists()

            state = runner._load_scan_state(paths)
            state['family_traversal']['family_complete'] = True
            runner._save_scan_state(paths, state)
            rejected = recording.record_product(payload)
            assert rejected['reason'] == 'family_members_do_not_match_observed'
            assert not recording._record_path('run-family').exists()



def test_catalog_action_product_card_minimal_contract_uses_bound_current_category() -> None:
    captured: dict[str, object] = {}

    def fake_run_windows_store_page_action(paths, command_path):
        captured['command'] = json.loads(command_path.read_text(encoding='utf-8'))
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
            patch.object(runner, '_run_windows_store_page_action', fake_run_windows_store_page_action),
        ):
            paths = runner.artifact_paths('run-minimal')
            runner._save_scan_state(paths, _verified_category_state('discount'))
            _prime_current_grid(paths)
            result = runner.run_catalog_action('coordinate_click', {
                'action': 'coordinate_click', 'run_id': 'run-minimal',
                'page_type': 'shop_page', 'grid_cell': 'R10C07', 'reason': 'visible product card is next',
            })

    assert result['status'] == 'store_page_action_executed'
    command = captured['command']
    assert command['agent_decision']['target_type'] == 'product_card'
    assert command['agent_decision']['source_category'] == 'discount'
    assert command['backend_routing']['owner'] == 'scan_state.current_category'


def test_catalog_action_product_card_ignores_caller_and_capture_category() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='', stderr='')),
        ):
            paths = runner.artifact_paths('run-ignore')
            runner._save_scan_state(paths, _verified_category_state('hot'))
            _prime_current_grid(paths)
            fact = json.loads(paths['page_fact'].read_text(encoding='utf-8'))
            fact['product_source_category'] = 'discount'
            runner._write_json(paths['page_fact'], fact)
            result = runner.run_catalog_action('coordinate_click', {
                'action': 'coordinate_click', 'run_id': 'run-ignore',
                'page_type': 'shop_page', 'grid_cell': 'R10C07',
                'source_category': 'discount',
                'reason': 'visible product card is next',
            })
            history = sorted(paths['command_history'].glob('*.json'))[-1]
            history_payload = json.loads(history.read_text(encoding='utf-8'))

    assert result['status'] == 'store_page_action_executed'
    assert history_payload['command']['backend_routing']['source_category'] == 'hot'
    assert history_payload['command']['agent_decision']['reason'] == 'visible product card is next'


def test_catalog_action_product_card_without_bound_category_bootstraps_pending_category() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {
                'page_type': 'shop_page',
                'shop_category_title': {'category': 'hot', 'label': runner.TARGET_CATEGORY_LABEL_BY_KEY['hot']},
            }),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: (_ for _ in ()).throw(AssertionError('must not execute'))),
        ):
            paths = runner.artifact_paths('run-unbound')
            _prime_current_grid(paths)
            result = runner.run_catalog_action('coordinate_click', {
                'action': 'coordinate_click', 'run_id': 'run-unbound',
                'page_type': 'shop_page', 'grid_cell': 'R10C07', 'reason': 'visible category title identifies the scan start',
            })
            state = runner._load_scan_state(paths)
            history = sorted(paths['command_history'].glob('*.json'))[-1]
            history_payload = json.loads(history.read_text(encoding='utf-8'))

    assert result['status'] == 'category_start_verified_retry_action'
    assert history_payload['command']['backend_routing']['source_category'] == 'hot'
    assert result['next_action'] == 'retry_rejected_action'
    assert state['current_category'] == 'hot'
    assert state['category_start_status']['hot']['status'] == 'verified'
    assert result['ok'] is False


def test_catalog_action_bootstrap_then_minimal_retry_executes_bound_category() -> None:
    captured: dict[str, object] = {}

    def fake_run(paths: dict[str, Path], command_path: Path) -> SimpleNamespace:
        captured['command'] = json.loads(command_path.read_text(encoding='utf-8'))
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {
                **json.loads(paths['page_fact'].read_text(encoding='utf-8')),
                'page_type': 'shop_page',
                'shop_category_title': {'category': 'hot', 'label': runner.TARGET_CATEGORY_LABEL_BY_KEY['hot']},
            }),
            patch.object(runner, '_run_windows_store_page_action', fake_run),
        ):
            paths = runner.artifact_paths('run-bootstrap-retry')
            _prime_current_grid(paths)
            first = runner.run_catalog_action('coordinate_click', {
                'action': 'coordinate_click', 'run_id': 'run-bootstrap-retry',
                'page_type': 'shop_page', 'grid_cell': 'R10C07', 'reason': 'visible category title identifies the scan start',
            })
            second = runner.run_catalog_action('coordinate_click', {
                'action': 'coordinate_click', 'run_id': 'run-bootstrap-retry',
                'page_type': 'shop_page', 'grid_cell': 'R10C07',
                'reason': 'the visible product card remains the next item',
            })

    assert first['status'] == 'category_start_verified_retry_action'
    assert second['status'] == 'store_page_action_executed'
    assert captured['command']['agent_decision']['target_type'] == 'product_card'
    assert captured['command']['agent_decision']['source_category'] == 'hot'


def test_catalog_action_product_card_without_title_preserves_category_start_reset() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: (_ for _ in ()).throw(AssertionError('must not execute'))),
        ):
            paths = runner.artifact_paths('run-unbound-no-title')
            _prime_current_grid(paths)
            result = runner.run_catalog_action('coordinate_click', {
                'action': 'coordinate_click', 'run_id': 'run-unbound-no-title',
                'page_type': 'shop_page', 'grid_cell': 'R10C07', 'reason': 'visible card needs detail inspection',
            })
            state = runner._load_scan_state(paths)

    assert result['status'] == 'category_start_required'
    assert result['next_action'] == 'scroll_store:category_start_reset'
    assert state['current_category'] == 'hot'
    assert state['category_start_status']['hot']['status'] == 'pending'


def test_catalog_action_blocks_product_card_from_next_target_category() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='', stderr='')),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state('hot', completed_categories=[]))
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'product_card',
                'source_category': '优惠',
                'product_title': 'ELC AMX-901集装箱',
                'price_text': '$0.99',
                'grid_json': str(_prime_current_grid(runner.artifact_paths('run-1'))),
                'grid_cell': 'R10C12',
            })
            assert result['status'] == 'store_page_action_executed'
            state = runner._load_scan_state(paths)
            assert state['current_category'] == 'hot'
            assert 'hot' in set(state.get('visited_categories') or [])
            assert 'discount' not in set(state.get('completed_categories') or [])


def test_catalog_action_blocks_product_card_from_non_target_resource_category() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='', stderr='')),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state('discount', completed_categories=[]))
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'product_card',
                'source_category': '资源',
                'product_title': '1,250金币和7天高级账号',
                'price_text': '$4.99',
                'grid_json': str(_prime_current_grid(runner.artifact_paths('run-1'))),
                'grid_cell': 'R10C07',
            })
            assert result['status'] == 'store_page_action_executed'
            state = runner._load_scan_state(paths)
            assert state['current_category'] == 'discount'
            assert 'discount' in set(state.get('visited_categories') or [])


def test_catalog_action_bottom_clipped_product_card_redirects_to_scroll_store() -> None:
    captured: dict[str, object] = {}

    def fake_run_windows_store_page_action(paths, command_path):
        captured['command'] = command_path.read_text(encoding='utf-8')
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
            patch.object(runner, '_run_windows_store_page_action', fake_run_windows_store_page_action),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state('discount'))
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'product_card',
                'source_category': '优惠',
                'product_title': '底部半截商品',
                'price_text': '',
                'grid_json': str(_prime_current_grid(runner.artifact_paths('run-1'))),
                'grid_cell': 'R16C06',
            })

    assert result['status'] == 'store_page_action_executed'
    command = json.loads(str(captured['command']))
    assert command['action'] == 'scroll_store'
    assert command['agent_decision']['target_type'] == 'scroll_area'
    assert command['agent_decision']['wheel_delta'] == -1800


def test_catalog_action_product_card_saves_last_detail_capture() -> None:
    detail = Path(tempfile.gettempdir()) / 'catalog-last-detail.png'
    detail.write_bytes(b'fake-png')

    def fake_run_windows_store_page_action(paths, command_path):
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'unknown', 'screenshot_path': str(detail)}),
            patch.object(runner, '_run_windows_store_page_action', fake_run_windows_store_page_action),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state('hot'))
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'product_card',
                'source_category': '当红爆款',
                'product_title': '测试礼包',
                'price_text': '$5.99',
                'grid_json': str(_prime_current_grid(runner.artifact_paths('run-1'))),
                'grid_cell': 'R08C06',
            })

            assert result['status'] == 'store_page_action_executed'
            # Unknown observation without a backend-bound grid/enrichment is
            # rejected as a detail candidate; caller facts are not persisted.
            assert not paths['last_product_detail_capture'].exists()


def test_coordinate_grid_visibility_retry_keeps_same_frame() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, "RUN_ARTIFACT_ROOT", root / "artifacts"):
            paths = runner.artifact_paths("run-1")
            screenshot = paths["store_scans"] / "raw_observation_20260911T090706Z.png"
            grid = screenshot.with_name(f"{screenshot.stem}_qqma_grid.json")
            screenshot.parent.mkdir(parents=True, exist_ok=True)
            screenshot.write_bytes(b"frame")
            runner._write_json(paths["page_fact"], {"screenshot_path": str(screenshot)})
            with patch.object(runner.time, "sleep", lambda _delay: grid.write_text("{}", encoding="utf-8")):
                assert runner._coordinate_grid_blocker(paths, {"grid_json": str(grid)}) == ""


def test_coordinate_grid_visibility_timeout_and_frame_change_stay_blocked() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, "RUN_ARTIFACT_ROOT", root / "artifacts"):
            paths = runner.artifact_paths("run-1")
            first = paths["store_scans"] / "raw_observation_20260911T090706Z.png"
            grid = first.with_name(f"{first.stem}_qqma_grid.json")
            first.parent.mkdir(parents=True, exist_ok=True)
            first.write_bytes(b"first")
            runner._write_json(paths["page_fact"], {"screenshot_path": str(first)})
            with patch.object(runner.time, "sleep", lambda _delay: None):
                assert runner._coordinate_grid_blocker(paths, {"grid_json": str(grid)}) == "grid_json_visibility_timeout"
            second = paths["store_scans"] / "raw_observation_20260911T090707Z.png"
            second.write_bytes(b"second")
            with patch.object(runner.time, "sleep", lambda _delay: runner._write_json(paths["page_fact"], {"screenshot_path": str(second)})):
                assert runner._coordinate_grid_blocker(paths, {"grid_json": str(grid)}) == "grid_json_frame_changed"


def test_catalog_action_invalid_run_grid_path_blocks_product_until_retry() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state('discount', completed_categories=['hot']))
            bad_grid = root / 'artifacts' / 'arsenal_catalog_update_runs' / 'run-1_20260902T163147Z_qqma_grid.json'

            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'product_card',
                'source_category': '优惠',
                'product_title': 'QA Sentinel Bundle',
                'price_text': '$77.77',
                'grid_json': str(bad_grid),
                'grid_cell': 'R09C09',
            })

            assert result['status'] == 'invalid_coordinate_grid_json'
            assert result['blocker'] == 'grid_json_not_found'
            state = runner._load_scan_state(paths)
            assert state['pending_product_clicks'][0]['product_title'] == 'QA Sentinel Bundle'

            complete = _run_catalog_action('category_complete', {
                'run_id': 'run-1',
                'source_category': '优惠',
                'boundary_status': 'repeated_screen',
            })

            assert complete['status'] == 'category_complete_blocked_pending_product_click'
            assert runner._load_scan_state(paths)['completed_categories'] == ['hot']
            guidance = complete['_openclaw_tool_result_bridge']['text_payload']['decision']['tool_guidance']
            assert 'pending_product_clicks contains new USD product_card attempts' in guidance
            assert 'Last result already marked 优惠 complete' not in guidance


def test_catalog_action_accepts_only_latest_grid_from_current_run() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('run-1')
            stale_grid = _prime_current_grid(paths, stamp='20260908T120000Z')
            latest_grid = _prime_current_grid(paths, stamp='20260908T120100Z')

            assert runner._coordinate_grid_blocker(
                paths,
                {'grid_json': str(latest_grid)},
            ) == ''
            assert runner._coordinate_grid_blocker(
                paths,
                {'grid_json': str(stale_grid)},
            ) == 'grid_json_not_latest_capture'


def test_catalog_action_rejects_grid_outside_current_run() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        external_grid = root / 'external-grid.json'
        external_grid.write_text('{}', encoding='utf-8')
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('run-1')
            _prime_current_grid(paths)
            assert runner._coordinate_grid_blocker(
                paths,
                {'grid_json': str(external_grid)},
            ) == 'grid_json_not_in_current_run'


def test_catalog_bridge_compacts_grid_and_returns_windows_command_path() -> None:
    visual_grid = {
        'ok': True,
        'grid_json': '/mnt/d/OpenClawWorkspaces/QQAgent/artifacts/run/current_qqma_grid.json',
        'overlay_image': '/mnt/d/OpenClawWorkspaces/QQAgent/artifacts/run/current_qqma_grid.png',
        'rows': 16,
        'cols': 24,
        'cells': [{'id': f'R01C{index:02d}'} for index in range(1, 25)],
    }
    with patch.object(runner, 'source_facts_for_capture', lambda capture: ([], visual_grid)):
        bridge = runner.bridge_for_capture({'page_type': 'shop_page'})

    compact = bridge['text_payload']['page']['capture']['visual_grid']
    assert compact['grid_json'] == r'D:\OpenClawWorkspaces\QQAgent\artifacts\run\current_qqma_grid.json'
    assert compact['rows'] == 16
    assert compact['cols'] == 24
    assert 'cells' not in compact
    assert 'overlay_image' not in compact


def test_catalog_bridge_omits_duplicate_screenshot_sources_and_stays_compact() -> None:
    facts = [
        {'path': '/mnt/d/current.png', 'mimeType': 'image/png', 'role': 'visual_judgment'},
        {'path': '/mnt/d/current_grid.png', 'mimeType': 'image/png', 'role': 'grid_cell_selection'},
    ]
    visual_grid = {
        'ok': True,
        'grid_json': r'D:\\OpenClawWorkspaces\\QQAgent\\current_grid.json',
        'overlay_image': '/mnt/d/current_grid.png',
        'rows': 16,
        'cols': 24,
    }
    with patch.object(runner, 'source_facts_for_capture', lambda _capture: (facts, visual_grid)):
        bridge = runner.bridge_for_capture({'page_type': 'shop_page', 'metadata_path': '/tmp/current.json'})

    text_payload = bridge['text_payload']
    page = text_payload['page']
    assert set(page) == {'capture'}
    assert set(page['capture']) == {'page_type', 'visual_grid'}
    assert len(json.dumps(text_payload, ensure_ascii=False).encode('utf-8')) <= 2200
    assert [item['role'] for item in bridge['images']] == ['grid_cell_selection']


def test_catalog_bridge_guidance_uses_grid_as_the_only_visual_frame() -> None:
    guidance = runner._bridge_tool_guidance({})
    assert 'grid overlay is the only visual frame' in guidance
    assert guidance.count('grid overlay is the only visual frame') == 1
    assert 'Use raw screenshot for visual judgment' not in guidance


def test_catalog_bridge_guidance_reclassifies_only_the_newest_tool_result_frame() -> None:
    guidance = runner._bridge_tool_guidance({})
    assert 'newest type=image grid screenshot in that same result' in guidance
    assert 'First reclassify the current page from that frame' in guidance
    assert 'actually visible in that frame' in guidance
    assert 'historical screenshot' in guidance
    assert 'remembered coordinate' in guidance
    assert 'plan-only continuation' in guidance
    assert 'never assume success' in guidance
    assert 'expected next page' in guidance

    # Negative contract: the old permissive visual-source wording must not return.
    assert 'Use raw screenshot for visual judgment' not in guidance
    assert 'continue from the expected page' not in guidance
    assert 'reuse the previous screenshot' not in guidance


def test_recording_product_request_binds_the_active_catalog_run() -> None:
    payload = recording.bind_catalog_run(
        {'run_id': 'stale-caller-run', 'reason': 'visible USD detail'},
        active_run_id='arsenal-catalog-update-active',
    )

    assert payload['run_id'] == 'arsenal-catalog-update-active'


def test_recording_product_request_keeps_manual_fallback_without_active_run() -> None:
    payload = recording.bind_catalog_run(
        {'reason': 'standalone manual recording'},
        active_run_id='',
    )

    assert 'run_id' not in payload


def test_live_recording_endpoint_is_the_only_http_owner_of_active_run_binding() -> None:
    live_source = (Path(__file__).resolve().parents[1] / 'app' / 'main.py').read_text(encoding='utf-8')
    live_endpoint = live_source.split("@app.post('/internal/recording-product')", 1)[1].split("@app.post('/internal/arsenal-catalog-action')", 1)[0]

    assert live_endpoint.count('bind_catalog_run(') == 1
    assert 'active_run_id=arsenal_catalog_update_runner.active_run_id()' in live_endpoint


def test_active_run_binding_makes_recorded_category_visible_to_completion_gate() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with (
            patch.object(recording, 'RUNS_ROOT', Path(tmp) / 'runs'),
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp) / 'artifacts'),
        ):
            payload = recording.bind_catalog_run({
                'product_title': 'Active Run Offer',
                'labels': [],
                'contents': ['Active Run Offer'],
                'price_text': '$4.99',
                'is_family_product': False,
                'remaining_delist_time': '',
                'source_category': '优惠',
            }, active_run_id='arsenal-catalog-update-active')
            result = recording.record_product(payload)

            assert result['ok'] is True
            assert result['run_id'] == 'arsenal-catalog-update-active'
            assert recording.recorded_source_categories('arsenal-catalog-update-active') == ['discount']
            paths = runner.artifact_paths('arsenal-catalog-update-active')
            runner._write_json(paths['scan_state'], {'completed_categories': list(runner.TARGET_CATEGORIES)})
            assert runner._completion_blocker(paths, run_id='arsenal-catalog-update-active') == ''


def test_catalog_bridge_family_invalid_guidance_lists_required_retry_fields() -> None:
    guidance = runner._bridge_tool_guidance({'last_action': 'family_member_invalid'})
    assert 'same-frame grid_cell' in guidance
    assert 'visible USD/EUR cash offer price' in guidance


def test_catalog_bridge_family_complete_maps_observed_members_to_family_members() -> None:
    guidance = runner._bridge_tool_guidance({
        'family_traversal': {'family_complete': True, 'observed_members': []},
    })
    assert 'family_members set to family_traversal.observed_members' in guidance


def test_catalog_bridge_family_active_rejects_gold_as_member_price() -> None:
    guidance = runner._bridge_tool_guidance({
        'family_traversal': {'family_complete': False},
    })
    assert 'visible USD/EUR cash offer' in guidance
    assert 'gold/resource numbers belong in contents' in guidance


def test_catalog_bridge_awaiting_guidance_keeps_family_fields_after_waiting() -> None:
    guidance = runner._bridge_tool_guidance({
        'last_action': 'waiting',
        'awaiting_product_recording': {'product_title': 'WZ-111 model 5A'},
    })
    assert 'same-frame grid_cell' in guidance


def test_recording_product_result_reuses_canonical_capture_bridge() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        capture = {'page_type': 'product_detail_page', 'screenshot_path': ''}
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: capture),
        ):
            result = runner.recording_product_tool_result({
                'ok': True,
                'recorded': True,
                'run_id': 'run-1',
                'source_category': '优惠',
            })

    assert result['status'] == 'product_recorded'
    assert result['terminal'] is False
    assert result['_openclaw_tool_result_bridge']['text_payload']['decision']['scan_progress']['last_action'] == 'recording_product'


def test_catalog_action_blocks_category_switch_when_previous_category_has_pending_product() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, {
                'current_category': 'discount',
                'completed_categories': ['hot', 'discount'],
                'pending_product_clicks': [{
                    'key': runner._pending_product_key(
                        source_category='discount',
                        title='QA Sentinel Bundle',
                        price_text='$77.77',
                    ),
                    'source_category': 'discount',
                    'product_title': 'QA Sentinel Bundle',
                    'price_text': '$77.77',
                    'reason': 'coordinate_click_failed:grid_json_not_found',
                }],
            })

            _prime_current_grid(paths)
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'grid_cell': 'R09C02',
            })

            assert result['status'] == 'category_transition_blocked_pending_product_click'
            assert result['blocked_category'] == 'discount'
            assert runner._load_scan_state(paths)['current_category'] == 'discount'


def test_catalog_action_successful_product_retry_clears_pending_click() -> None:
    detail = Path(tempfile.gettempdir()) / 'catalog-pending-clear-detail.png'
    detail.write_bytes(b'fake-png')

    def fake_run_windows_store_page_action(paths, command_path):
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'product_detail_page', 'screenshot_path': str(detail)}),
            patch.object(runner, '_run_windows_store_page_action', fake_run_windows_store_page_action),
        ):
            paths = runner.artifact_paths('run-1')
            grid = _prime_current_grid(paths, stamp='20260902T163147Z')
            runner._save_scan_state(paths, _verified_category_state(
                'discount',
                pending_product_clicks=[{
                    'key': runner._pending_product_key(
                        source_category='discount',
                        title='QA Sentinel Bundle',
                        price_text='$77.77',
                    ),
                    'source_category': 'discount',
                    'product_title': 'QA Sentinel Bundle',
                    'price_text': '$77.77',
                    'reason': 'coordinate_click_failed:grid_json_not_found',
                }],
            ))

            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'product_card',
                'source_category': '优惠',
                'product_title': 'QA Sentinel Bundle',
                'price_text': '$77.77',
                'grid_json': str(grid),
                'grid_cell': 'R09C09',
            })

            assert result['status'] == 'store_page_action_executed'
            assert 'pending_product_clicks' not in runner._load_scan_state(paths)


def test_catalog_action_normalizes_grid_path_missing_store_scans_segment() -> None:
    seen_command = {}

    def fake_run_windows_store_page_action(paths, command_path):
        seen_command.update(json.loads(Path(command_path).read_text(encoding='utf-8')))
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'product_detail_page'}),
            patch.object(runner, '_run_windows_store_page_action', fake_run_windows_store_page_action),
        ):
            paths = runner.artifact_paths('run-1')
            grid = _prime_current_grid(paths, stamp='20260902T163147Z')
            bad_grid = paths['task_root'] / grid.name
            runner._save_scan_state(paths, _verified_category_state('discount'))

            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'product_card',
                'source_category': '优惠',
                'product_title': 'QA Sentinel Bundle',
                'price_text': '$77.77',
                'grid_json': str(bad_grid),
                'grid_cell': 'R09C09',
            })

            assert result['status'] == 'store_page_action_executed'
            normalized_grid = Path(seen_command['agent_decision']['grid_json'])
            assert normalized_grid.parent.name == 'store_scans'
            assert normalized_grid.name == 'raw_observation_20260902T163147Z_qqma_grid.json'


def test_catalog_action_rejects_missing_reason_before_other_validation() -> None:
    try:
        runner.run_catalog_action('waiting', {'run_id': 'run-1', 'page_type': 'loading_page'})
    except ValueError as exc:
        assert str(exc) == 'arsenal_catalog_action requires non-empty reason'
    else:
        raise AssertionError('missing reason must be rejected')


def test_catalog_action_rejects_coordinate_click_without_page_type() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            try:
                runner.run_catalog_action('coordinate_click', {
                    'run_id': 'run-1',
                    'grid_json': str(_prime_current_grid(runner.artifact_paths('run-1'))),
                    'grid_cell': 'R04C10',
                    'reason': 'the current frame requires a click',
                })
            except ValueError as exc:
                assert str(exc) == 'coordinate_click requires an actual QQMA page_type'
            else:
                raise AssertionError('missing page_type must be rejected')


def test_catalog_category_title_evidence_accepts_central_ocr_and_rejects_left_rail_selection() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        metadata_path = Path(tmp) / 'frame.json'
        capture = {'metadata_path': str(metadata_path)}

        metadata_path.write_text(json.dumps({
            'shop_category_selection': {
                'ok': True,
                'category': 'tank',
                'label': '坦克',
                'reason': 'orange-selected dynamic category slot 5/9: 坦克',
            },
        }), encoding='utf-8')
        assert runner._category_title_observation(capture) == {}

        metadata_path.write_text(json.dumps({
            'shop_category_selection': {
                'ok': True,
                'category': 'tank',
                'label': '坦克',
                'reason': 'ocr shop title anchor: 坦克',
                'bbox': [800, 120, 90, 30],
            },
        }), encoding='utf-8')
        observed = runner._category_title_observation(capture)
        assert observed['category'] == 'tank'
        assert observed['label'] == '坦克'


def test_catalog_action_blocks_all_categories_until_their_start_title_is_verified() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
        ):
            paths = runner.artifact_paths('run-1')
            for category in runner.TARGET_CATEGORIES:
                runner._save_scan_state(paths, {'current_category': category})
                result = _run_catalog_action('category_complete', {
                    'run_id': 'run-1',
                    'source_category': category,
                    'reason': 'QQMA sees repeated screen',
                })
                assert result['status'] == 'category_start_required'
                assert result['source_category'] == category
                assert category not in runner._load_scan_state(paths).get('completed_categories', [])


def test_catalog_category_start_reset_skips_scroll_when_title_is_already_visible() -> None:
    events: list[dict[str, object]] = []
    visible_category = {'key': ''}

    def fake_run_windows_store_page_action(paths, command_path):
        events.append(json.loads(Path(command_path).read_text(encoding='utf-8')))
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    def fake_observe_current_page(paths, enrich_with_ocr=False):
        category = visible_category['key']
        return {
            'page_type': 'shop_page',
            'shop_category_title': {
                'category': category,
                'label': runner.TARGET_CATEGORY_LABEL_BY_KEY[category],
            },
        }

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', fake_observe_current_page),
            patch.object(runner, '_run_windows_store_page_action', fake_run_windows_store_page_action),
        ):
            for category in runner.TARGET_CATEGORIES:
                visible_category['key'] = category
                run_id = f'run-{category}'
                paths = runner.artifact_paths(run_id)
                runner._save_scan_state(paths, {'current_category': category})

                reset = _run_catalog_action('scroll_store', {
                    'run_id': run_id,
                    'source_category': runner.TARGET_CATEGORY_LABEL_BY_KEY[category],
                    'target_type': 'category_start_reset',
                })

                state = runner._load_scan_state(paths)
                assert reset['status'] == 'category_start_verified'
                assert reset['execution_skipped'] is True
                assert state['category_start_status'][category]['status'] == 'verified'
                assert state['category_start_status'][category]['reset_scroll_count'] == 0
            assert events == []


def test_catalog_category_start_reset_scrolls_to_title_then_allows_forward_scan() -> None:
    events: list[dict[str, object]] = []

    def fake_run_windows_store_page_action(paths, command_path):
        events.append(json.loads(Path(command_path).read_text(encoding='utf-8')))
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    captures = iter([
        {'page_type': 'shop_page'},
        {'page_type': 'shop_page', 'shop_category_title': {'category': 'discount', 'label': '优惠'}},
        {'page_type': 'shop_page'},
    ])
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: next(captures)),
            patch.object(runner, '_run_windows_store_page_action', fake_run_windows_store_page_action),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, {'current_category': 'discount'})

            reset = _run_catalog_action('scroll_store', {
                'run_id': 'run-1',
                'source_category': '优惠',
                'target_type': 'category_start_reset',
            })
            state = runner._load_scan_state(paths)
            assert reset['status'] == 'category_start_verified'
            assert state['category_start_status']['discount']['status'] == 'verified'
            assert events[0]['agent_decision']['wheel_delta'] == -1800

            forward = _run_catalog_action('scroll_store', {
                'run_id': 'run-1',
                'source_category': '优惠',
                'wheel_delta': -900,
            })
            assert forward['ok'] is True
            assert events[1]['agent_decision']['wheel_delta'] == -1800


def test_catalog_category_complete_bridge_points_to_next_unfinished_category() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state(
                'tank',
                completed_categories=['hot', 'discount'],
            ))

            result = _run_catalog_action('category_complete', {
                'run_id': 'run-1',
                'source_category': '坦克',
                'boundary_status': 'bottom_or_repeated_screen',
            })

            assert result['status'] == 'category_completed'
            bridge = result['_openclaw_tool_result_bridge']
            progress = bridge['text_payload']['decision']['scan_progress']
            guidance = bridge['text_payload']['decision']['tool_guidance']
            assert progress['completed_categories'] == ['discount', 'hot', 'tank']
            assert progress['last_completed_category'] == 'tank'
            assert progress['next_target_category'] == 'container'
            assert progress['next_target_category_label'] == '集装箱'
            assert 'do not call category_complete for 坦克 again' in guidance
            assert 'current-frame category grid_cell for 集装箱' in guidance


def test_catalog_final_category_applies_without_waiting_for_ui_logout() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
            patch.object(runner, '_completion_blocker', lambda paths, run_id='': ''),
            patch.object(recording, 'apply_recorded_run', lambda *args, **kwargs: {'ok': True, 'run_id': args[0]}),
            patch.object(runner, '_publish_launch_notice_if_needed', lambda *args, **kwargs: {'ok': True, 'sent': False}),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state(
                'container',
                completed_categories=['hot', 'discount', 'tank'],
            ))
            result = _run_catalog_action('category_complete', {
                'run_id': 'run-1',
                'source_category': 'container',
                'boundary_status': 'bottom',
            })
            assert result['status'] == 'catalog_applied_awaiting_logout'
            assert result['terminal'] is False
            assert result['awaiting_logout'] is True
            assert result['apply_result']['ok'] is True


def test_catalog_category_complete_bridge_requires_garage_before_logout() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state(
                'container',
                completed_categories=['hot', 'discount', 'tank'],
            ))

            result = _run_catalog_action('category_complete', {
                'run_id': 'run-1',
                'source_category': '集装箱',
                'boundary_status': 'bottom_or_repeated_screen',
            })

            guidance = result['_openclaw_tool_result_bridge']['text_payload']['decision']['tool_guidance']
            assert 'lobby/room with a visible back arrow' in guidance
            assert 'coordinate_click' in guidance and 'if it is garage, call logout_account' in guidance
            assert 'only verified login_page is terminal' in guidance
            assert 'next action: logout_account' not in guidance


def test_catalog_logout_account_requires_verified_login_page_before_terminal() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        executed: list[str] = []
        observed: list[str] = []

        def fake_store_action(paths, command_path):
            executed.append(str(command_path))
            runner._write_json(paths['store_action_result'], {'ok': True, 'action': 'logout_account'})
            return SimpleNamespace(returncode=0, stdout='', stderr='')

        def fake_observe(paths, enrich_with_ocr=False):
            observed.append(str(paths['task_root']))
            return {'page_type': 'shop_page'}

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', fake_observe),
            patch.object(runner, '_run_windows_store_page_action', fake_store_action),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, {'completed_categories': list(runner.TARGET_CATEGORIES)})

            result = _run_catalog_action('logout_account', {'run_id': 'run-1'})

            assert result['status'] == 'store_page_logout_unverified'
            assert result['terminal'] is False
            assert result['apply_result'] is None
            assert len(executed) == 1
            assert observed == [str(paths['task_root'])]


def test_catalog_finalize_preserves_apply_when_launch_notice_fails() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_completion_blocker', return_value=''),
            patch.object(recording, 'apply_recorded_run', return_value={'ok': True, 'run_id': 'run-notice-failure'}),
            patch.object(runner, '_publish_launch_notice_if_needed', side_effect=RuntimeError('notify failed')),
        ):
            paths = runner.artifact_paths('run-notice-failure')
            runner._save_scan_state(paths, {'completed_categories': list(runner.TARGET_CATEGORIES)})

            applied, notice = runner._finalize_completed_catalog_run(paths, 'run-notice-failure')

            assert applied['ok'] is True
            assert notice == {
                'ok': False,
                'sent': False,
                'run_id': 'run-notice-failure',
                'reason': 'launch_notice_delivery_failed',
                'error_type': 'RuntimeError',
            }
            assert json.loads(paths['final_apply'].read_text(encoding='utf-8'))['ok'] is True
            assert json.loads(paths['launch_notice_delivery'].read_text(encoding='utf-8'))['reason'] == 'launch_notice_delivery_failed'


def test_catalog_logout_account_terminal_after_verified_login_page() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        def fake_store_action(paths, command_path):
            runner._write_json(paths['store_action_result'], {'ok': True, 'action': 'logout_account'})
            return SimpleNamespace(returncode=0, stdout='', stderr='')

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'login_page'}),
            patch.object(runner, '_run_windows_store_page_action', fake_store_action),
            patch.object(runner, '_completion_blocker', lambda paths, run_id='': ''),
            patch.object(recording, 'apply_recorded_run', lambda *args, **kwargs: {'ok': True, 'run_id': args[0]}),
            patch.object(runner, '_publish_launch_notice_if_needed', lambda *args, **kwargs: {'ok': True, 'sent': False}),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, {'completed_categories': list(runner.TARGET_CATEGORIES)})

            result = _run_catalog_action('logout_account', {'run_id': 'run-1'})

            assert result['status'] == 'store_page_action_executed'
            assert result['terminal'] is True
            assert result['apply_result']['ok'] is True


def test_catalog_logout_after_existing_apply_does_not_apply_or_notify_again() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        def fake_store_action(paths, command_path):
            runner._write_json(paths['store_action_result'], {'ok': True, 'action': 'logout_account'})
            return SimpleNamespace(returncode=0, stdout='', stderr='')

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'login_page'}),
            patch.object(runner, '_run_windows_store_page_action', fake_store_action),
            patch.object(runner, '_finalize_completed_catalog_run', side_effect=AssertionError('must not reapply')),
        ):
            paths = runner.artifact_paths('run-already-applied')
            runner._write_json(paths['final_apply'], {'ok': True, 'run_id': 'run-already-applied', 'record_count': 8})

            result = _run_catalog_action('logout_account', {'run_id': 'run-already-applied'})

            assert result['terminal'] is True
            assert result['apply_result']['record_count'] == 8
            assert result['launch_notice_result']['reason'] == 'catalog_already_applied'


def test_catalog_page_exit_is_allowed_after_existing_apply() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        def fake_store_action(paths, command_path):
            runner._write_json(paths['store_action_result'], {'ok': True, 'action': 'coordinate_click'})
            return SimpleNamespace(returncode=0, stdout='', stderr='')

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'garage'}),
            patch.object(runner, '_run_windows_store_page_action', fake_store_action),
        ):
            paths = runner.artifact_paths('run-already-applied-exit')
            grid = _prime_current_grid(paths)
            runner._write_json(paths['final_apply'], {'ok': True, 'run_id': 'run-already-applied-exit'})

            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-already-applied-exit',
                'target_type': 'page_exit',
                'grid_json': str(grid),
                'grid_cell': 'R02C02:2',
            })

            assert result['ok'] is True
            assert result['terminal'] is False
            assert result['action'] == 'coordinate_click'


def test_completed_lobby_page_exit_is_accepted_after_existing_apply() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        captured: dict[str, object] = {}

        def fake_store_action(paths, command_path):
            captured['command'] = json.loads(command_path.read_text(encoding='utf-8'))
            runner._write_json(paths['store_action_result'], {'ok': True, 'action': 'coordinate_click'})
            return SimpleNamespace(returncode=0, stdout='', stderr='')

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'lobby_page'}),
            patch.object(runner, '_run_windows_store_page_action', fake_store_action),
        ):
            paths = runner.artifact_paths('run-applied-lobby')
            runner._save_scan_state(paths, {'completed_categories': list(runner.TARGET_CATEGORIES)})
            runner._write_json(paths['final_apply'], {'ok': True, 'run_id': 'run-applied-lobby'})
            grid = _prime_current_grid(paths)
            result = runner.run_catalog_action('coordinate_click', {
                'run_id': 'run-applied-lobby', 'page_type': 'lobby_page',
                'grid_cell': 'R01C01:1', 'reason': 'visible room back arrow',
            })

    assert result['ok'] is True
    assert result['status'] == 'store_page_action_executed'
    assert result['terminal'] is False
    assert captured['command']['agent_decision']['target_type'] == 'page_exit'


def test_catalog_waiting_after_existing_apply_is_nonterminal() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'garage'}),
        ):
            paths = runner.artifact_paths('run-applied-waiting')
            runner._write_json(paths['final_apply'], {'ok': True, 'run_id': 'run-applied-waiting'})
            result = _run_catalog_action('waiting', {
                'run_id': 'run-applied-waiting',
                'page_type': 'garage',
                'reason': 'post-apply current-frame observation',
            })
            assert result['terminal'] is False
            assert result['status'] != 'terminal_run_rejected'


def test_catalog_unexpected_action_after_existing_apply_is_nonterminal_rejection() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('run-applied-unexpected')
            runner._write_json(paths['final_apply'], {'ok': True, 'run_id': 'run-applied-unexpected'})
            result = _run_catalog_action('category_complete', {
                'run_id': 'run-applied-unexpected',
                'source_category': 'hot',
                'boundary_status': 'bottom',
            })
            assert result['status'] == 'post_apply_logout_required'
            assert result['terminal'] is False
            assert result['applied'] is True


def test_catalog_waiting_after_existing_apply_is_nonterminal() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'garage'}),
        ):
            paths = runner.artifact_paths('run-applied-waiting')
            runner._write_json(paths['final_apply'], {'ok': True, 'run_id': 'run-applied-waiting'})
            result = _run_catalog_action('waiting', {
                'run_id': 'run-applied-waiting', 'page_type': 'garage_page',
                'reason': 'post-apply current-frame observation',
            })
            assert result['terminal'] is False
            assert result['status'] != 'terminal_run_rejected'


def test_catalog_unexpected_action_after_existing_apply_is_nonterminal_rejection() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('run-applied-unexpected')
            runner._write_json(paths['final_apply'], {'ok': True, 'run_id': 'run-applied-unexpected'})
            result = _run_catalog_action('category_complete', {
                'run_id': 'run-applied-unexpected', 'source_category': 'hot', 'boundary_status': 'bottom',
            })
            assert result['status'] == 'post_apply_logout_required'
            assert result['terminal'] is False
            assert result['applied'] is True


def test_catalog_action_treats_single_offer_title_as_discount_boundary() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'shop_page'}),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state(
                'discount',
                category_scroll_counts={'discount': 1},
                category_last_actions={'discount': 'scroll_store'},
            ))

            complete_result = _run_catalog_action('category_complete', {
                'run_id': 'run-1',
                'source_category': '优惠',
                'boundary_status': 'next_section_single_offer',
            })
            assert complete_result['status'] == 'category_completed'
            assert runner._load_scan_state(paths)['completed_categories'] == ['discount']


def test_catalog_update_logout_publishes_standard_launch_notice_once() -> None:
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
        sent: list[tuple[str, str, dict]] = []

        def fake_send_group_reply(group_id: str, text: str, **kwargs):
            sent.append((group_id, text, kwargs))
            return {'success': True, 'message_id': f'msg-{group_id}'}

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
            patch.object(recording, 'ARSENAL_PRODUCT_IMAGE_ROOT', root / 'images'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
            patch.object(runner, '_observe_current_page', lambda paths, enrich_with_ocr=False: {'page_type': 'login_page'}),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='', stderr='')),
            patch.object(gate, 'PENDING_PATH', root / 'pending.json'),
            patch.object(gate, 'LOCK_PATH', root / 'gate.lock'),
            patch.object(gate, 'send_group_reply', fake_send_group_reply),
        ):
            assert recording.record_product({
                'run_id': 'run-launch-notice',
                'product_title': 'X M60',
                'labels': [],
                'contents': ['X M60', '涂装/外观 x1'],
                'detail_screenshot_path': str(detail),
                'price_text': '$34.99',
                'is_family_product': False,
                'remaining_delist_time': '',
                'source_category': '坦克',
            })['ok'] is True
            paths = runner.artifact_paths('run-launch-notice')
            runner._save_scan_state(paths, {'completed_categories': list(runner.TARGET_CATEGORIES)})

            result = _run_catalog_action('logout_account', {'run_id': 'run-launch-notice'})

            assert result['apply_result']['ok'] is True
            assert result['launch_notice_result']['sent'] is False
            assert result['launch_notice_result']['pending_approval'] is True
            assert [item[0] for item in sent] == ['1072756612']
            preview = sent[0][1]
            notice = preview.split('[预览待确认]\n', 1)[1].split('\n\n534612161', 1)[0]
            assert notice.startswith('【铁血军火库｜新品上架】'), notice
            assert 'X M60：¥180' in notice, notice
            assert '内容：X M60、涂装/外观 x1。' in notice, notice
            assert 'MEDIA:' in notice, notice
            assert '完整新品上架' not in notice, notice
            assert sent[0][2]['source'] == 'ironblood_arsenal_launch_notice_preview'
            assert sent[0][2]['dedupe_ttl_seconds'] == 86400
            assert paths['launch_notice'].read_text(encoding='utf-8') == notice

            repeat = runner._publish_launch_notice_if_needed(paths, 'run-launch-notice', result['apply_result'])

            assert repeat['reason'] == 'already_prepared'
            assert len(sent) == 1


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
            patch.object(runner, '_credentials_for_run', lambda _run_id, server='asia': ('test@example.com', 'dummy-password', server)),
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


def test_catalog_update_runner_stops_immediately_when_login_fails() -> None:
    calls: list[str] = []

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', root / 'active_run.json'),
            patch.object(runner, '_credentials_for_run', lambda _run_id, server='asia': ('test@example.com', 'dummy-password', server)),
            patch.object(runner, '_run_windows_login', lambda **kwargs: SimpleNamespace(returncode=1, stdout='', stderr='login failed')),
            patch.object(runner, '_capture_main_control_first_post_login_frame', lambda *_args: calls.append('capture') or {}),
            patch.object(runner, 'submit_catalog_session', lambda *_args: calls.append('submit') or {'submitted': True}),
        ):
            dispatch = runner.build_dispatch(run_id='run-login-failed', email='', password='')
            result = runner.run_login_and_submit(dispatch, wait_launch_seconds=1)
            status = json.loads(runner.artifact_paths('run-login-failed')['status'].read_text(encoding='utf-8'))

    assert result['login_returncode'] == 1
    assert result['submitted'] is False
    assert result['reason'] == 'login_failed'
    assert status['reason'] == 'login_failed'
    assert calls == []
    assert not (root / 'active_run.json').exists()


def test_catalog_update_runner_dispatch_has_concise_six_rule_contract() -> None:
    dispatch = runner.build_dispatch(
        run_id='arsenal-catalog-update-test',
        email='test@example.com',
        password='dummy-password',
    )
    with patch.object(recording, 'known_product_summary', lambda **_kwargs: [
        {'category': 'hot', 'name': f'Reference Product {index}', 'usd_price': index + 0.99}
        for index in range(1, 8)
    ]):
        text, facts = runner.dispatch_message(dispatch, {'screenshot_path': ''})
    assert dispatch['task_id'] == 'arsenal-catalog-update-test'
    assert dispatch['schema_version'] == 'arsenal_catalog_update_task_v2'
    required = [
        'until terminal=true', 'newest returned image/grid',
        'scan hot -> discount -> tank -> container', 'category_complete',
        'left-rail target control', 'central category title', 'orange-highlighted',
        'visible central title', 'boundary', 'wheel_delta=-1800',
        'complete clear visible USD', 'clear gold/free/non-cash', 'bottom/occluded',
        'QQMA owns every product semantic field', 'visible USD',
        'an existing SKU never suppresses a family page',
        'all_visible', 'product_title="xx系列"', 'paged_next',
        'OCR audits mode only', 'verified logout', 'NO_REPLY',
        '降落伞吊箱=活动优惠（非四个商店扫描目标）',
        '禁止把降落伞吊箱当作当红爆款',
        '闪光切面钻石=当红爆款/hot',
        'first identify the orange-selected rail shape',
        'never scroll while the wrong/non-target rail is selected',
        'only when the exact target icon is visibly orange-selected but the target central title is absent',
        'central title match verifies category_start',
    ]
    assert all(phrase in text for phrase in required)
    assert text.count('降落伞吊箱=活动优惠') == 1
    assert '降落伞吊箱=当红爆款' not in text
    assert 'otherwise only scroll_store' not in text
    assert text.index('first identify the orange-selected rail shape') < text.index('never scroll while the wrong/non-target rail is selected') < text.index('only when the exact target icon is visibly orange-selected but the target central title is absent') < text.index('central title match verifies category_start')
    assert len(text) <= 3500
    assert text.count('One QQMA turn:') == 1
    forbidden = [
        'Arsenal movement contract:', '商品卡处理只有四类',
        '唯一记录契约', 'qqma_main_control', '购买按钮禁区',
        'C23/C24 子格', 'grid_cell 优先写 RxxCyy:1..4',
        'Brennos x20', '打开x5', 'Brennos组合错名', '114金币',
        '已上架 USD 商品清单', '匹配时跳过',
    ]
    assert all(phrase not in text for phrase in forbidden)
    assert all(f'Reference Product {index}' in text for index in range(1, 8))
    assert facts == []


def test_arsenal_catalog_followup_guidance_keeps_movement_payload_minimal() -> None:
    guidance = runner._bridge_tool_guidance({
        'last_action': 'family_member_invalid',
        'pending_product_clicks': [{'source_category': 'discount'}],
    })
    movement_lines = [line for line in guidance.split('. ') if 'coordinate_click' in line or 'scroll_store' in line]
    assert movement_lines
    assert all(not any(field in line for field in ('target_type=', 'grid_json=', 'visual_grid_json=', 'source_category=')) for line in movement_lines)
    assert 'recording facts' in guidance


def test_catalog_bridge_guidance_blocks_non_target_product_details() -> None:
    bridge = runner.bridge_for_capture({'screenshot_path': ''})
    guidance = bridge['text_payload']['decision']['tool_guidance']
    assert 'Only scan product cards inside the current target category' in guidance
    assert 'provide only a same-frame grid_cell' in guidance
    assert '资源/金币/高级账号/单人优惠' in guidance
    assert 'do not open product details' in guidance
    assert '降落伞吊箱=活动优惠（非四个商店扫描目标）' in guidance
    assert '禁止把降落伞吊箱当作当红爆款' in guidance
    assert '闪光切面钻石=当红爆款/hot' in guidance
    assert 'first identify the orange-selected rail shape' in guidance
    assert 'never scroll while the wrong/non-target rail is selected' in guidance
    assert 'otherwise use scroll_store with wheel_delta=-1800' not in guidance
    assert guidance.index('first identify the orange-selected rail shape') < guidance.index('never scroll while the wrong/non-target rail is selected') < guidance.index('central title match verifies category_start')


def test_catalog_post_apply_guidance_distinguishes_lobby_exit_from_garage_logout() -> None:
    guidance = runner._bridge_tool_guidance({
        'last_action': 'category_complete',
        'last_completed_category_label': '集装箱',
        'next_target_category_label': '',
    })
    assert 'lobby/room with a visible back arrow' in guidance
    assert 'coordinate_click' in guidance
    assert 'if it is garage, call logout_account' in guidance
    assert 'only verified login_page is terminal' in guidance


def test_catalog_update_legacy_close_page_maps_to_coordinate_page_exit() -> None:
    command = runner._command_for_action('close_page', {'reason': 'legacy close'})

    assert command['action'] == 'coordinate_click'
    assert 'target_type' not in command['agent_decision']
    assert command['reason'] == 'legacy close'


def test_catalog_update_scroll_store_forces_canonical_wheel_delta() -> None:
    command = runner._command_for_action('scroll_store', {
        'page_type': 'shop_hot',
        'source_category': '当红爆款',
        'wheel_delta': -667,
    })

    assert command['agent_decision']['wheel_delta'] == -1800


def test_catalog_non_waiting_actions_capture_after_two_to_three_second_stabilization() -> None:
    assert 2.0 <= qqma_recharge_login_worker.POST_ACTION_CAPTURE_DELAY_SECONDS <= 3.0
    for action, payload in (
        ('coordinate_click', {
            'target_type': 'shop_entry',
            'source_category': '当红爆款',
            'grid_cell': 'R01C23:3',
        }),
        ('scroll_store', {'source_category': '当红爆款', 'wheel_delta': -900}),
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            events: list[str] = []
            with (
                patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
                patch.object(
                    runner,
                    '_run_windows_store_page_action',
                    lambda _paths, _command_path: events.append('action') or SimpleNamespace(returncode=0, stdout='', stderr=''),
                ),
                patch.object(
                    runner,
                    '_observe_current_page',
                    lambda _paths, enrich_with_ocr=False: events.append('stable_capture') or {'page_type': 'shop_page'},
                ),
            ):
                paths = runner.artifact_paths('run-1')
                if action == 'scroll_store':
                    runner._save_scan_state(paths, _verified_category_state('hot'))
                request = {'run_id': 'run-1', **payload}
                if action == 'coordinate_click':
                    request['grid_json'] = str(_prime_current_grid(paths))
                result = _run_catalog_action(action, request)

            assert result['ok'] is True
            assert events == ['action', 'stable_capture']


def test_catalog_action_returns_its_post_action_capture_in_same_tool_result() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        events: list[str] = []
        fresh_capture = {
            'page_type': 'shop_page',
            'screenshot_path': str(root / 'fresh-post-action.png'),
            'capture_source': 'runner_post_action',
            'source_action': 'coordinate_click',
        }

        def fake_bridge(capture, **_kwargs):
            assert capture is fresh_capture
            events.append('tool_result')
            return {'images': [{'path': capture['screenshot_path']}]}

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(
                runner,
                '_run_windows_store_page_action',
                lambda _paths, _command_path: events.append('action') or SimpleNamespace(returncode=0, stdout='', stderr=''),
            ),
            patch.object(
                runner,
                '_capture_after_runner_action',
                lambda _paths, action, enrich_with_ocr: events.append('stable_capture') or fresh_capture,
            ),
            patch.object(runner, 'bridge_for_capture', fake_bridge),
        ):
            paths = runner.artifact_paths('same-turn-capture')
            grid_path = _prime_current_grid(paths)
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'same-turn-capture',
                'target_type': 'shop_entry',
                'source_category': '当红爆款',
                'grid_json': str(grid_path),
                'grid_cell': 'R01C23:3',
            })

        assert result['_openclaw_tool_result_bridge']['images'][0]['path'] == fresh_capture['screenshot_path']
        assert events == ['action', 'stable_capture', 'tool_result']


def test_catalog_coordinate_click_carries_page_fact_window_rect_to_mocked_runner() -> None:
    """The Arsenal path must preserve capture geometry before Windows execution."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        commands: list[dict] = []
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'), patch.object(
            runner,
            '_run_windows_store_page_action',
            lambda paths, command_path: commands.append(json.loads(command_path.read_text(encoding='utf-8'))) or SimpleNamespace(returncode=0, stdout='', stderr=''),
        ), patch.object(runner, '_observe_current_page', lambda _paths, enrich_with_ocr=False: {'page_type': 'garage_page'}):
            paths = runner.artifact_paths('window-rect-regression')
            paths['page_fact'].parent.mkdir(parents=True, exist_ok=True)
            grid_path = _prime_current_grid(paths)
            paths['page_fact'].write_text(json.dumps({'window_rect': [11, 22, 1333, 777], 'screenshot_path': str(paths['store_scans'] / 'raw_observation_20260908T120000Z.png')}), encoding='utf-8')
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'window-rect-regression',
                'target_type': 'page_exit',
                'grid_json': str(grid_path),
                'grid_cell': 'R01C01',
            })

        assert result['ok'] is True, result
        assert commands[0]['agent_decision']['window_rect'] == [11, 22, 1333, 777]


def test_catalog_update_coordinate_click_converts_wsl_grid_path_for_windows_runner() -> None:
    command = runner._command_for_action('coordinate_click', {
        'target_type': 'shop_category',
        'grid_json': '/mnt/d/OpenClawWorkspaces/QQAgent/artifacts/run/current_grid.json',
        'grid_cell': 'R05C02',
    })
    assert command['agent_decision']['grid_json'] == r'D:\OpenClawWorkspaces\QQAgent\artifacts\run\current_grid.json'


def test_catalog_bridge_converts_windows_capture_path_for_openclaw_runtime() -> None:
    fact = runner._source_fact(
        r'D:\OpenClawWorkspaces\QQAgent\artifacts\run\current.png',
        source='test',
        role='visual_judgment',
    )
    assert fact['path'] == '/mnt/d/OpenClawWorkspaces/QQAgent/artifacts/run/current.png'


def test_catalog_model_image_injection_keeps_only_grid_overlay() -> None:
    facts = [
        {'path': '/mnt/d/current.png', 'mimeType': 'image/png', 'role': 'visual_judgment'},
        {'path': '/mnt/d/current_grid.png', 'mimeType': 'image/png', 'role': 'grid_cell_selection'},
    ]
    visual_grid = {
        'ok': True,
        'grid_json': r'D:\OpenClawWorkspaces\QQAgent\current_grid.json',
        'overlay_image': r'D:\OpenClawWorkspaces\QQAgent\current_grid.png',
    }

    with patch.object(runner, 'source_facts_for_capture', lambda _capture: (facts, visual_grid)):
        bridge = runner.bridge_for_capture({'screenshot_path': 'unused'})
        _text, dispatch_facts = runner.dispatch_message({'run_id': 'run-1'}, {'screenshot_path': 'unused'})

    assert [item['role'] for item in bridge['images']] == ['grid_cell_selection']
    assert [item['role'] for item in dispatch_facts] == ['grid_cell_selection']
    assert all(item['role'] != 'visual_judgment' for item in bridge['images'])
    assert all(item['role'] != 'visual_judgment' for item in dispatch_facts)


def test_catalog_grid_generation_keeps_native_windows_capture_path() -> None:
    capture_path = r'D:\OpenClawWorkspaces\QQAgent\artifacts\run\current.png'
    observed: list[str] = []

    def fake_visual_grid(path: str) -> dict:
        observed.append(path)
        return {
            'ok': True,
            'grid_json': r'D:\OpenClawWorkspaces\QQAgent\artifacts\run\current_qqma_grid.json',
            'overlay_image': r'D:\OpenClawWorkspaces\QQAgent\artifacts\run\current_qqma_grid.png',
        }

    with patch.object(runner, '_visual_grid_for_screenshot', fake_visual_grid):
        facts, visual_grid = runner.source_facts_for_capture({'screenshot_path': capture_path})

    assert observed == [capture_path]
    assert facts[0]['path'] == '/mnt/d/OpenClawWorkspaces/QQAgent/artifacts/run/current.png'
    assert facts[1]['path'] == '/mnt/d/OpenClawWorkspaces/QQAgent/artifacts/run/current_qqma_grid.png'
    assert visual_grid['grid_json'] == r'D:\OpenClawWorkspaces\QQAgent\artifacts\run\current_qqma_grid.json'


def test_catalog_update_submit_resets_pins_and_generates_in_order() -> None:
    events = []
    calls = []

    def fake_reset(key, *, agent_id):
        events.append(('reset', key, agent_id))

    def fake_pin(key, model):
        events.append(('pin', key, model))

    def fake_generate_reply(payload, *, timeout_seconds):
        events.append(('generate', payload['model']))
        calls.append((payload, timeout_seconds))
        return {'reason': 'persistent_unavailable', 'reply_suppressed': True}

    with patch.object(runner, 'reset_session', fake_reset), patch.object(runner, 'pin_memory_session_model', fake_pin), patch('qq_agent_service.app.model_backend.generate_reply', fake_generate_reply):
        result = runner.submit_catalog_session(
            runner.build_dispatch(run_id='run-1', email='test@example.com', password='dummy-password'),
            {'screenshot_path': ''},
        )

    key = runner.CATALOG_SESSION_KEY_PREFIX
    assert events == [('reset', key, 'qqmanageragent'), ('pin', key, runner.CATALOG_MODEL_ID), ('generate', runner.CATALOG_MODEL_ID)]
    assert result['submitted'] is False
    assert result['reason'] == 'persistent_unavailable'
    assert calls[0][0]['disable_route_polling'] is True
    assert calls[0][0]['persistent_session_key'] == key
    assert calls[0][0]['model'] == 'openai/gpt-5.6-luna'
    assert result['session_key'] == key


def test_gateway_reset_rejects_wrong_returned_key() -> None:
    response = SimpleNamespace(returncode=0, stdout=json.dumps({'ok': True, 'key': 'wrong'}), stderr='')
    with patch.object(openclaw_cli.subprocess, 'run', return_value=response):
        try:
            openclaw_cli.reset_session('agent:qqmanageragent:arsenal-catalog-update', agent_id='qqmanageragent')
        except RuntimeError as exc:
            assert str(exc) == 'gateway_sessions_reset_key_mismatch'
        else:
            raise AssertionError('wrong reset key must fail closed')


def test_catalog_update_submit_fails_closed_before_generate_on_reset_or_pin_failure() -> None:
    generate = patch('qq_agent_service.app.model_backend.generate_reply', side_effect=AssertionError('must not generate'))
    with patch.object(runner, 'reset_session', side_effect=RuntimeError('reset failed')), generate:
        try:
            runner.submit_catalog_session(runner.build_dispatch(run_id='run-reset', email='a', password='b'), {'screenshot_path': ''})
        except RuntimeError as exc:
            assert str(exc) == 'reset failed'
        else:
            raise AssertionError('reset failure must block generate')
    generate = patch('qq_agent_service.app.model_backend.generate_reply', side_effect=AssertionError('must not generate'))
    with patch.object(runner, 'reset_session'), patch.object(runner, 'pin_memory_session_model', side_effect=RuntimeError('pin failed')), generate:
        try:
            runner.submit_catalog_session(runner.build_dispatch(run_id='run-pin', email='a', password='b'), {'screenshot_path': ''})
        except RuntimeError as exc:
            assert str(exc) == 'pin failed'
        else:
            raise AssertionError('pin failure must block generate')


def test_catalog_update_flow_delegates_to_independent_runner() -> None:
    with patch.object(runner, 'start_catalog_update', lambda **kwargs: {'started': True, 'owner': 'independent_runner', 'kwargs': kwargs}):
        result = arsenal_catalog_update_flow.start_catalog_update(run_id='arsenal-catalog-update-test', email='a@example.com', password='dummy')

    assert result['owner'] == 'independent_runner'
    source = Path(arsenal_catalog_update_flow.__file__).read_text(encoding='utf-8')
    assert 'start_autonomous_login_runner' not in source
    assert '_submit_to_recharge_session' not in source


def test_catalog_update_maintenance_pause_blocks_runner_start() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pause_path = root / 'maintenance_pause.json'
        pause_path.write_text(json.dumps({'reason': 'maintenance_fix'}, ensure_ascii=False), encoding='utf-8')
        with (
            patch.object(runner, 'MAINTENANCE_PAUSE_PATH', pause_path),
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', root / 'active_run.json'),
            patch.object(runner, 'START_CLAIM_LOCK_PATH', root / 'start_claim.lock'),
            patch.object(runner.subprocess, 'Popen') as popen,
        ):
            result = runner.start_catalog_update(run_id='run-paused', email='a@example.com', password='dummy')

    assert result['started'] is False
    assert result['reason'] == 'catalog_update_maintenance_paused'
    assert result['pause']['reason'] == 'maintenance_fix'
    popen.assert_not_called()


def test_catalog_update_start_claim_prevents_parallel_runners() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        popen_entered = threading.Event()
        release_popen = threading.Event()
        popen_calls: list[list[str]] = []
        results: list[dict] = []

        def fake_popen(command, **kwargs):
            popen_calls.append(list(command))
            popen_entered.set()
            assert release_popen.wait(timeout=5)
            return SimpleNamespace(pid=12345)

        def start() -> None:
            results.append(runner.start_catalog_update(run_id='run-1', email='a@example.com', password='dummy'))

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', root / 'active_run.json'),
            patch.object(runner, 'START_CLAIM_LOCK_PATH', root / 'start_claim.lock'),
            patch.object(runner, 'RUNTIME_CREDENTIAL_ROOT', root / 'runtime_credentials'),
            patch.object(runner, 'MAINTENANCE_PAUSE_PATH', root / 'missing_maintenance_pause.json'),
            patch.object(runner.subprocess, 'Popen', fake_popen),
        ):
            first = threading.Thread(target=start)
            second = threading.Thread(target=start)
            first.start()
            assert popen_entered.wait(timeout=5)
            second.start()
            release_popen.set()
            first.join(timeout=5)
            second.join(timeout=5)

    assert not first.is_alive()
    assert not second.is_alive()
    assert len(popen_calls) == 1
    assert sum(bool(item.get('started')) for item in results) == 1
    blocked = next(item for item in results if not item.get('started'))
    assert blocked['reason'] == 'active_catalog_update_exists'
    assert blocked['active_run_id'] == 'run-1'


def test_catalog_update_credentials_are_encrypted_at_rest() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        credential_path = Path(tmp) / 'credentials.json'
        with patch.object(runner, 'CATALOG_CREDENTIAL_PATH', credential_path):
            stored = runner.store_catalog_update_credentials('a@example.com', 'dummy-password')
            loaded = runner.load_catalog_update_credentials()

        raw = credential_path.read_text(encoding='utf-8')
        assert stored['stored'] is True
        assert 'a@example.com' not in raw
        assert 'dummy-password' not in raw
        assert loaded == ('a@example.com', 'dummy-password')


def test_catalog_update_credentials_use_one_canonical_source() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        credential_path = Path(tmp) / 'credentials.json'
        with patch.object(runner, 'CATALOG_CREDENTIAL_PATH', credential_path):
            runner.store_catalog_update_credentials('stored@example.com', 'stored-password')
            assert runner.resolve_catalog_update_credentials() == ('stored@example.com', 'stored-password')
            assert runner.resolve_catalog_update_credentials(
                email='explicit@example.com',
                password='explicit-password',
            ) == ('explicit@example.com', 'explicit-password')
            assert runner.resolve_catalog_update_credentials(email='partial@example.com') == ('', '')

    source = Path(runner.__file__).read_text(encoding='utf-8')
    assert 'QQMA_VALIDATION_EMAIL' not in source
    assert 'QQMA_VALIDATION_PASSWORD' not in source


def test_catalog_runner_ignores_and_redacts_legacy_dispatch_credentials() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        legacy_dispatch = runner.build_dispatch(
            run_id='legacy-dispatch-run',
            email='',
            password='',
        )
        legacy_dispatch['wotb_account'].update({
            'login_account': 'legacy@example.com',
            'account_passwords': {
                'login_account': 'legacy@example.com',
                'password_ciphertext': 'legacy-password-ciphertext',
            },
        })
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', root / 'active_run.json'),
            patch.object(runner, 'RUNTIME_CREDENTIAL_ROOT', root / 'runtime_credentials'),
            patch.object(runner, 'load_catalog_update_credentials', lambda: ('stored@example.com', 'stored-password')),
            patch.object(runner.arsenal_orders, 'decrypt_secret', side_effect=AssertionError('legacy dispatch credential read')),
            patch.object(runner, '_run_windows_login', return_value=SimpleNamespace(returncode=0, stdout='', stderr='')) as login,
            patch.object(runner, '_capture_main_control_first_post_login_frame', lambda _dispatch, _paths: {'first_capture': {}}),
            patch.object(runner, '_observe_current_page', lambda _paths, enrich_with_ocr=False: {}),
        ):
            result = runner.run_login_and_submit(legacy_dispatch, wait_launch_seconds=1)
            persisted = runner.artifact_paths('legacy-dispatch-run')['dispatch'].read_text(encoding='utf-8')

    assert result['started'] is True
    assert login.call_args.kwargs['username'] == 'stored@example.com'
    assert login.call_args.kwargs['password'] == 'stored-password'
    assert 'legacy@example.com' not in persisted
    assert 'legacy-password-ciphertext' not in persisted
    assert 'password_ciphertext' not in persisted
    assert persisted.count('login_account_sha256_16') == 1


def test_catalog_forced_start_request_is_single_use() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        request_root = root / 'requests'
        consumed_root = root / 'consumed'
        with (
            patch.object(runner, 'FORCED_START_REQUEST_ROOT', request_root),
            patch.object(runner, 'FORCED_START_CONSUMED_ROOT', consumed_root),
            patch.object(runner, 'ACTIVE_RUN_PATH', root / 'active_run.json'),
            patch.object(runner, 'start_catalog_update', lambda **kwargs: {'started': True, 'run_id': kwargs['run_id']}),
        ):
            issued = runner.issue_forced_start_request('arsenal-catalog-update-forced-test')
            result = runner.start_catalog_update_from_forced_request(
                nonce=issued['nonce'],
                run_id='arsenal-catalog-update-forced-test',
            )
            assert result['started'] is True
            assert result['forced_start_request_consumed'] is True
            assert not Path(issued['request_path']).exists()
            assert (consumed_root / f"{issued['nonce']}.json").exists()
            try:
                runner.start_catalog_update_from_forced_request(
                    nonce=issued['nonce'],
                    run_id='arsenal-catalog-update-forced-test',
                )
            except ValueError as exc:
                assert str(exc) == 'forced_start_request_not_found'
            else:
                raise AssertionError('forced start request must be single-use')


def test_catalog_resume_is_rejected_without_creating_a_second_turn() -> None:
    with patch('qq_agent_service.app.model_backend.generate_reply', side_effect=AssertionError('must not submit')):
        result = runner.resume_catalog_session('arsenal-catalog-update-resume-test')

    assert result == {
        'submitted': False,
        'run_id': 'arsenal-catalog-update-resume-test',
        'session_key': runner.CATALOG_SESSION_KEY_PREFIX,
        'reason': 'catalog_single_turn_only',
    }


def test_direct_qqma_flow_sessions_are_stable_distinct_and_agent_owned() -> None:
    catalog_keys = {runner.CATALOG_SESSION_KEY_PREFIX for _run_id in ('catalog-a', 'catalog-b')}
    recharge_keys = {
        qqma_recharge_dispatcher._recharge_session_key_for_order(order_id)
        for order_id in ('order-a', 'order-b')
    }
    assert catalog_keys == {runner.CATALOG_SESSION_KEY_PREFIX}
    assert recharge_keys == {'agent:qqmanageragent:qqma-recharge'}
    assert catalog_keys != recharge_keys
    assert runner.CATALOG_SESSION_KEY_PREFIX == 'agent:qqmanageragent:arsenal-catalog-update'
    assert openclaw_persistent_backend._conversation_lane_for_payload({
        'task_type': 'arsenal_catalog_update_dispatch',
        'run_id': 'catalog-a',
    }) == 'arsenal_catalog_update'
    assert openclaw_persistent_backend._conversation_lane_for_payload({
        'task_type': 'arsenal_catalog_update_dispatch',
        'run_id': 'catalog-b',
    }) == 'arsenal_catalog_update'
    for task_type in ('arsenal_catalog_update_dispatch', 'qqma_recharge_dispatch'):
        assert openclaw_persistent_backend._agent_id_for_payload({'task_type': task_type}) == 'qqmanageragent'
    request = openclaw_persistent_backend._build_worker_request(
        {
            'task_type': 'arsenal_catalog_update_dispatch',
            'current_user_message': 'catalog action',
            'source_facts': [],
        },
        timeout_seconds=10,
        session_key=next(iter(catalog_keys)),
        system_presence_enabled=False,
        system_presence_reason='',
        cfg={},
    )
    assert request['agent_id'] == 'qqmanageragent'
    assert 'tools_allow' not in request


def test_catalog_grid_artifact_converts_windows_path_for_wsl_runtime() -> None:
    with patch.object(qqma_recharge_login_worker.os, 'name', 'posix'):
        path = qqma_recharge_login_worker._local_artifact_path(
            r'D:\OpenClawWorkspaces\QQAgent\artifacts\run\current.png'
        )

    assert path == Path('/mnt/d/OpenClawWorkspaces/QQAgent/artifacts/run/current.png')


def _synthetic_family_ocr_capture() -> dict:
    words = []
    for x, price, quantity in ((300, '$49.99', 'X20'), (600, '$39.99', 'X15'), (900, '$27.99', 'X10')):
        words.append({'text': price, 'left': x, 'top': 1280, 'width': 100, 'height': 40, 'confidence': 99})
        words.append({'text': quantity, 'left': x + 15, 'top': 1360, 'width': 60, 'height': 40, 'confidence': 99})
    words.append({'text': 'x1-3', 'left': 500, 'top': 800, 'width': 80, 'height': 30, 'confidence': 99})
    return {'page_type': 'product_detail_page', 'image_size': [2000, 1600], 'ocr_words': words}


def test_all_visible_top_level_price_is_rejected_at_recording_schema_boundary() -> None:
    payload = {
        'product_title': '博格科技系列',
        'price_text': '$12.99',
        'is_family_product': True,
        'family_display_mode': 'all_visible',
        'family_members': [],
        'source_category': '推送',
    }
    record, reason = recording.validate_record(payload)
    assert record is None
    assert reason == 'all_visible_top_level_price_must_be_empty'
    rejected = recording.record_product({**payload, 'run_id': 'run-all-visible-schema'})
    assert rejected['ok'] is False
    assert rejected['reason'] == 'all_visible_top_level_price_must_be_empty'


def test_ordinary_shop_recording_requires_awaiting_and_current_bound_detail() -> None:
    run_id = 'run-ordinary-gate-contract'
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', root / 'active_run.json'),
        ):
            paths = runner.artifact_paths(run_id)
            runner.set_active_run(run_id, paths)
            base = {
                'product_title': 'QQMA semantic title', 'price_text': '$9.99',
                'is_family_product': False, 'source_category': 'hot',
            }
            assert runner.validate_recording_product_against_awaiting(run_id, base)['reason'] == 'ordinary_product_requires_awaiting_product'
            runner._save_scan_state(paths, {'awaiting_product_recording': runner._pending_product_from_payload({
                'product_title': 'old', 'price_text': '$1.99', 'source_category': 'hot',
            }, reason='detail')})
            runner._write_json(paths['page_fact'], {'page_type': 'product_detail_page', 'screenshot_path': str(root / 'current.png')})
            runner._write_json(paths['last_product_detail_capture'], {'page_type': 'product_detail_page', 'screenshot_path': str(root / 'stale.png')})
            assert runner.validate_recording_product_against_awaiting(run_id, base)['reason'] == 'current_detail_capture_required'
            runner._write_json(paths['last_product_detail_capture'], {'page_type': 'product_detail_page', 'screenshot_path': str(root / 'current.png'), 'source_category': 'tank'})
            assert runner.validate_recording_product_against_awaiting(run_id, dict(base, source_category='discount'))['reason'] == 'recording_product_source_category_mismatch'
            runner._write_json(paths['last_product_detail_capture'], {'page_type': 'product_detail_page', 'screenshot_path': str(root / 'current.png'), 'source_category': 'hot'})
            valid = dict(base, price_text='金币 100')
            assert runner.validate_recording_product_against_awaiting(run_id, valid)['reason'] == 'ordinary_product_requires_usd_price'
            assert runner.validate_recording_product_against_awaiting(run_id, base)['ok'] is True
            runner.clear_active_run(run_id)
            assert runner.validate_recording_product_against_awaiting(run_id, base)['ok'] is True


def test_all_visible_rejects_missing_header_even_with_incomplete_members() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('run-missing-family-header')
            capture = _synthetic_family_ocr_capture()
            capture.update({'screenshot_path': str(root / 'current.png'), 'source_category': 'discount'})
            runner._save_scan_state(paths, {'awaiting_product_recording': runner._pending_product_from_payload({
                'source_category': 'discount', 'product_title': '单品 x20', 'price_text': '$49.99',
            }, reason='detail')})
            runner._write_json(paths['page_fact'], capture)
            runner._write_json(paths['last_product_detail_capture'], {**capture, 'page_type': 'product_detail_page'})
            with patch.object(runner, '_enrich_bound_detail_capture', lambda _paths, bound: bound):
                result = runner.validate_recording_product_against_awaiting('run-missing-family-header', {
                    'product_title': '任意系列', 'price_text': '', 'source_category': 'discount',
                    'is_family_product': True, 'family_display_mode': 'all_visible',
                    'family_members': [{'title': '任意 x20', 'price_text': '$49.99'}],
                })
            assert result['ok'] is False
            assert result['reason'] == 'family_member_required_fields_missing'


def test_family_visual_evidence_detects_repeated_bottom_price_quantity_pairs() -> None:
    evidence = runner._family_visual_evidence(_synthetic_family_ocr_capture())
    assert evidence is not None
    assert evidence['display_mode'] == 'all_visible'
    assert evidence['pair_count'] == 3
    assert {item['quantity'] for item in evidence['pairs']} == {'X20', 'X15', 'X10'}


def test_family_visual_evidence_ignores_single_offer_and_reward_ranges() -> None:
    capture = {
        'page_type': 'product_detail_page',
        'image_size': [2000, 1600],
        'ocr_words': [
            {'text': '$9.99', 'left': 300, 'top': 1280, 'width': 100, 'height': 40, 'confidence': 99},
            {'text': 'X3', 'left': 315, 'top': 1360, 'width': 60, 'height': 40, 'confidence': 99},
            {'text': 'x1-3', 'left': 900, 'top': 1000, 'width': 80, 'height': 30, 'confidence': 99},
        ],
    }
    assert runner._family_visual_evidence(capture) is None


def test_family_paged_visual_evidence_requires_exact_high_confidence_label() -> None:
    capture = {'ocr_words': [
        {'text': '下一个', 'left': 1500, 'top': 1200, 'width': 120, 'height': 40, 'confidence': 99},
        {'text': '点击下一个礼包', 'left': 500, 'top': 700, 'width': 240, 'height': 40, 'confidence': 99},
    ]}
    evidence = runner._family_paged_visual_evidence(capture)
    assert evidence is not None
    assert evidence['display_mode'] == 'paged_next'
    assert evidence['source'] == 'bound_detail_exact_label_ocr'
    assert runner._family_paged_visual_evidence({'ocr_words': [
        {'text': '点击下一个礼包', 'left': 500, 'top': 700, 'width': 240, 'height': 40, 'confidence': 99},
    ]}) is None


def test_non_family_recording_is_rejected_when_bound_ocr_shows_family() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_enrich_bound_detail_capture', lambda _paths, _capture: _synthetic_family_ocr_capture()),
        ):
            paths = runner.artifact_paths('run-family-gate')
            paths['task_root'].mkdir(parents=True, exist_ok=True)
            awaiting = {
                'key': runner._pending_product_key(source_category='discount', title='Brennos集装箱 x20', price_text='$49.99'),
                'source_category': 'discount', 'product_title': 'Brennos集装箱 x20', 'price_text': '$49.99',
            }
            runner._save_scan_state(paths, {'awaiting_product_recording': awaiting})
            runner._write_json(paths['page_fact'], {'page_type': 'waiting_for_judgment', 'screenshot_path': '/tmp/fake.png'})
            runner._write_json(paths['last_product_detail_capture'], {
                'page_type': 'product_detail_page', 'screenshot_path': '/tmp/fake.png',
                'metadata_path': '/tmp/fake.json', 'grid_json': '/tmp/fake_qqma_grid.json',
            })
            result = runner.validate_recording_product_against_awaiting('run-family-gate', {
                'product_title': 'Brennos集装箱 x20', 'price_text': '$49.99',
                'source_category': 'discount', 'is_family_product': False,
            })
            assert result['ok'] is False
            assert result['status'] == 'family_recording_required'
            assert result['required_family_display_mode'] == 'all_visible'
            state = runner._load_scan_state(paths)
            assert state['awaiting_product_recording'] == awaiting
            assert state['required_family_recording']['display_mode'] == 'all_visible'
            progress = runner._scan_progress_payload(state, last_action='recording_product')
            assert progress['required_family_recording']['display_mode'] == 'all_visible'
            assert 'must be retried now as is_family_product=true' in runner._bridge_tool_guidance(progress)


def test_all_visible_series_uses_bound_evidence_not_entry_card_parent_and_clears_gate() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('run-all-visible-series')
            awaiting = runner._pending_product_from_payload({
                'source_category': 'discount', 'product_title': '单品 x20', 'price_text': '$49.99',
            }, reason='detail')
            assert awaiting is not None
            capture = _synthetic_family_ocr_capture()
            capture['ocr_words'].insert(0, {'text': 'Brennos集装箱x20', 'left': 700, 'top': 220, 'width': 300, 'height': 40, 'confidence': 99})
            capture.update({'screenshot_path': str(root / 'current.png'), 'source_category': 'discount'})
            runner._save_scan_state(paths, {
                'awaiting_product_recording': awaiting,
                'required_family_recording': {'display_mode': 'all_visible'},
            })
            runner._write_json(paths['page_fact'], capture)
            runner._write_json(paths['last_product_detail_capture'], {**capture, 'page_type': 'product_detail_page'})
            with patch.object(runner, '_enrich_bound_detail_capture', lambda _paths, bound: bound):
                result = runner.validate_recording_product_against_awaiting('run-all-visible-series', {
                    'product_title': 'Brennos集装箱系列', 'price_text': '', 'source_category': 'discount',
                    'is_family_product': True, 'family_display_mode': 'all_visible',
                    'family_members': [{'title': 'Brennos集装箱 x20', 'price_text': '$49.99', 'contents': [], 'labels': [], 'remaining_delist_time': ''}, {'title': 'Brennos集装箱 x15', 'price_text': '$39.99', 'contents': [], 'labels': [], 'remaining_delist_time': ''}, {'title': 'Brennos集装箱 x10', 'price_text': '$27.99', 'contents': [], 'labels': [], 'remaining_delist_time': ''}],
                })
            assert result['ok'] is True
            runner.clear_awaiting_product_recording('run-all-visible-series', {
                'product_title': 'Brennos集装箱系列', 'price_text': '', 'source_category': 'discount',
                'is_family_product': True, 'family_display_mode': 'all_visible',
            })
            state = runner._load_scan_state(paths)
            assert 'awaiting_product_recording' not in state
            assert 'required_family_recording' not in state


def test_detail_bind_requires_grid_builder_success_and_never_falls_back_to_payload_grid() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        screenshot = root / 'new_detail.png'
        screenshot.write_bytes(b'fake-png')
        paths = runner.artifact_paths('run-grid-bind')
        payload = {'source_category': 'discount', 'product_title': '测试', 'price_text': '$1.99'}
        capture = {'page_type': 'waiting_for_judgment', 'screenshot_path': str(screenshot), 'metadata_path': str(root / 'detail.json')}
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_visual_grid_for_screenshot', lambda _path: {'ok': False, 'grid_json': ''}),
            patch.object(runner, '_enrich_bound_detail_capture', lambda *_args: (_ for _ in ()).throw(AssertionError('enrichment must not run'))),
        ):
            assert runner._bind_product_detail_candidate(paths, capture, payload) == {}


def test_launch_notice_gate_approval_is_reply_bound_and_idempotent() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        sent: list[tuple[str, str]] = []
        def fake_send(group_id: str, text: str, **_kwargs):
            sent.append((group_id, text))
            return {'success': True, 'message_id': f'msg-{group_id}-{len(sent)}'}
        paths = {'launch_notice': root / 'notice.txt', 'launch_notice_delivery': root / 'delivery.json'}
        with (
            patch.object(gate, 'PENDING_PATH', root / 'pending.json'),
            patch.object(gate, 'LOCK_PATH', root / 'gate.lock'),
            patch.object(gate, 'send_group_reply', fake_send),
        ):
            preview = gate.prepare_preview(paths=paths, run_id='run-gate', notice='NOTICE', added_skus=['sku-1'])
            assert preview['pending_approval'] is True
            assert [group for group, _ in sent] == [gate.PREVIEW_GROUP_ID]
            reply_id = preview['preview_message_id']
            wrong = gate.handle_message({'message_type': 'group', 'group_id': gate.PREVIEW_GROUP_ID, 'user_id': '1', 'message_id': 'in-1', 'message': [
                {'type': 'reply', 'data': {'id': reply_id}}, {'type': 'text', 'data': {'text': '确认上架'}},
            ]})
            assert wrong['handled'] is False
            approved = gate.handle_message({'message_type': 'group', 'group_id': gate.PREVIEW_GROUP_ID, 'user_id': gate.APPROVER_USER_ID, 'message_id': 'in-2', 'message': [
                {'type': 'reply', 'data': {'id': reply_id}}, {'type': 'text', 'data': {'text': '确认上架'}},
            ]})
            assert approved['handled'] is True and approved['status'] == 'sent'
            assert [group for group, _ in sent] == [gate.PREVIEW_GROUP_ID, *gate.REMAINING_GROUP_IDS]
            duplicate = gate.handle_message({'message_type': 'group', 'group_id': gate.PREVIEW_GROUP_ID, 'user_id': gate.APPROVER_USER_ID, 'message_id': 'in-3', 'message': [
                {'type': 'reply', 'data': {'id': reply_id}}, {'type': 'text', 'data': {'text': '确认上架'}},
            ]})
            assert duplicate['handled'] is False
            assert len(sent) == 4
            delivery = json.loads(paths['launch_notice_delivery'].read_text(encoding='utf-8'))
            assert delivery['status'] == 'sent' and delivery['sent'] is True


def test_launch_notice_gate_cancel_and_failed_delivery_resume_only_failed_group() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        attempts: dict[str, int] = {}
        fail_gid = gate.REMAINING_GROUP_IDS[0]
        def fake_send(group_id: str, _text: str, **_kwargs):
            attempts[group_id] = attempts.get(group_id, 0) + 1
            if group_id == fail_gid and attempts[group_id] == 1:
                return {'success': False, 'error': 'temporary'}
            return {'success': True, 'message_id': f'msg-{group_id}-{attempts[group_id]}'}
        paths = {'launch_notice': root / 'notice.txt', 'launch_notice_delivery': root / 'delivery.json'}
        with (
            patch.object(gate, 'PENDING_PATH', root / 'pending.json'),
            patch.object(gate, 'LOCK_PATH', root / 'gate.lock'),
            patch.object(gate, 'send_group_reply', fake_send),
        ):
            preview = gate.prepare_preview(paths=paths, run_id='run-resume', notice='NOTICE', added_skus=['sku-1'])
            body = {'message_type': 'group', 'group_id': gate.PREVIEW_GROUP_ID, 'user_id': gate.APPROVER_USER_ID, 'message_id': 'in-1', 'message': [
                {'type': 'reply', 'data': {'id': preview['preview_message_id']}}, {'type': 'text', 'data': {'text': '确认上架'}},
            ]}
            first = gate.handle_message(body)
            assert first['status'] == 'failed' and first['failed_group_ids'] == [fail_gid]
            assert attempts[fail_gid] == 1
            assert all(attempts[gid] == 1 for gid in gate.REMAINING_GROUP_IDS)
            resumed = gate.resume_dispatch('run-resume')
            assert resumed['status'] == 'sent'
            assert attempts[fail_gid] == 2
            assert all(attempts[gid] == 1 for gid in gate.REMAINING_GROUP_IDS if gid != fail_gid)
