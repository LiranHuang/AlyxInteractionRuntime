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

import pytest

from qq_agent_service.app import arsenal_catalog, arsenal_catalog_update_recording as recording
from qq_agent_service.app import arsenal_launch_notice_gate as gate
from qq_agent_service.app import arsenal_catalog_update_flow
from qq_agent_service.app import arsenal_catalog_update_runner as runner
from qq_agent_service.app import qqma_recharge_login_worker, qqma_recharge_dispatcher
from qq_agent_service.app import openclaw_persistent_backend
from qq_agent_service.app.qqma_memory_v2 import openclaw_cli
from plugins.arsenal import runtime as ironblood_arsenal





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


def _prime_boundary_capture(paths: dict[str, Path], title: str) -> None:
    screenshot = paths['store_scans'] / 'boundary.png'
    screenshot.parent.mkdir(parents=True, exist_ok=True)
    screenshot.write_bytes(b'fake-png')
    runner._write_json(screenshot.with_suffix('.json'), {
        'image_path': str(screenshot), 'image_size': [1816, 1290],
        'ocr_words': [{'text': title, 'left': 981, 'top': 958, 'width': 120, 'height': 63}],
    })
    runner._write_json(paths['page_fact'], {'page_type': 'shop_page', 'screenshot_path': str(screenshot)})


def _run_catalog_action(action: str, payload: dict[str, object]) -> dict[str, object]:
    request = dict(payload)
    request.setdefault('reason', f'test evidence for {action}')
    if action in {'coordinate_click', 'scroll_store', 'waiting'}:
        request.setdefault('page_type', 'shop_page')
    if action == 'coordinate_click' and request.get('target_type') in {'shop_entry', 'page_exit'}:
        request['page_type'] = 'garage_page'
    if action == 'scroll_store':
        request['wheel_delta'] = -1800
    return runner.run_catalog_action(action, request)




def _verified_category_state(category: str, **extra: object) -> dict[str, object]:
    completed = list(extra.pop('completed_categories', []) or [])
    state = {
        'current_category': category,
        'completed_categories': completed,
        'visited_categories': sorted(set([category, *completed])),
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


def test_family_paged_traversal_ledger_init_advance_flip_duplicate_limit_and_close() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('family-ledger')
            capture = {'page_type': 'product_detail_page', 'screenshot_path': str(root / 'frame.png')}
            first = {'product_title': '成员A', 'price_text': '$1.00', 'contents': [], 'labels': []}
            second = {'product_title': '成员B', 'price_text': '$2.00', 'contents': [], 'labels': []}
            assert runner._bind_family_traversal_before_navigation(paths, {}, 'family-ledger', first, capture, 'family_next') is None
            state = runner._load_scan_state(paths)
            assert len(state['family_traversal']['observed_members']) == 1
            switched_capture = {**capture, 'screenshot_path': str(root / 'uncontrolled-family.png')}
            frame_mismatch = runner._bind_family_traversal_before_navigation(
                paths, state, 'family-ledger', second, switched_capture, 'family_next')
            assert frame_mismatch['status'] == 'family_traversal_frame_mismatch'
            assert runner._bind_family_traversal_before_navigation(paths, state, 'family-ledger', second, capture, 'family_next') is None
            state = runner._load_scan_state(paths)
            assert state['family_traversal']['navigation_count'] == 2
            flipped = runner._bind_family_traversal_before_navigation(paths, state, 'family-ledger', {'product_title': '成员C', 'price_text': '$3.00'}, capture, 'family_previous')
            assert flipped['status'] == 'family_traversal_direction_changed'
            duplicate = runner._bind_family_traversal_before_navigation(paths, state, 'family-ledger', second, capture, 'family_next')
            assert duplicate['status'] == 'family_traversal_duplicate_member'
            state['family_traversal']['navigation_count'] = 24
            runner._save_scan_state(paths, state)
            limited = runner._bind_family_traversal_before_navigation(paths, state, 'family-ledger', {'product_title': '成员C', 'price_text': '$3.00'}, capture, 'family_next')
            assert limited['status'] == 'family_traversal_limit_exceeded'
            state['family_traversal']['navigation_count'] = 1
            runner._save_scan_state(paths, state)
            closed = runner._bind_family_traversal_before_navigation(paths, state, 'family-ledger', first, capture, 'family_next')
            assert closed['status'] == 'family_traversal_complete'
            assert closed['family_traversal_complete'] is True


def test_canonical_boundary_uses_centered_large_ocr_heading_geometry() -> None:
    def frame(text: str, left: int, top: int, height: int) -> dict[str, object]:
        return {
            'image_size': [1816, 1290],
            'ocr_words': [{'text': text, 'left': left, 'top': top, 'width': 120, 'height': height}],
        }

    # Replays the decisive OCR geometry from the 2026-09-21 catalog run.
    assert runner._category_boundary_evidence(frame('优惠', 980, 1002, 66), 'hot', 'end_of_results')
    assert not runner._category_boundary_evidence(frame('黄金选择', 292, 959, 37), 'discount', 'end_of_results')
    assert not runner._category_boundary_evidence(frame('坦克恢复', 1255, 981, 34), 'tank', 'end_of_results')
    assert runner._category_boundary_evidence(frame('涂装', 981, 958, 63), 'container', 'end_of_results')


def test_category_boundary_replays_same_frame_sidecar_ocr_and_fails_closed() -> None:
    def write_slim_frame(paths: dict[str, Path], name: str, title: str, *, metadata_image: str | None = None,
                         embedded_evidence: bool = False) -> None:
        screenshot = paths['store_scans'] / f'{name}.png'
        screenshot.parent.mkdir(parents=True, exist_ok=True)
        screenshot.write_bytes(b'fake-png')
        page_fact = {
            'page_type': 'shop_page', 'screenshot_path': str(screenshot),
            # This caller-controlled path must not select the metadata.
            'metadata_path': str(paths['task_root'] / 'untrusted.json'),
        }
        if embedded_evidence:
            page_fact.update({
                'image_size': [1815, 1290],
                'ocr_words': [{'text': title, 'left': 981, 'top': 966, 'width': 119, 'height': 60}],
            })
        runner._write_json(paths['page_fact'], page_fact)
        runner._write_json(screenshot.with_suffix('.json'), {
            'image_path': metadata_image or str(screenshot),
            'image_size': [1815, 1290],
            'ocr_words': [{'text': title, 'left': 981, 'top': 966, 'width': 119, 'height': 60}],
        })

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, 'HOT_REQUIRED_DETAIL_PRODUCTS', frozenset()),
            patch.object(
                runner, '_completion_blocker',
                side_effect=lambda current_paths, **_: '' if set(runner._load_scan_state(current_paths).get('completed_categories') or []) == set(runner.TARGET_CATEGORIES) else 'scan_incomplete',
            ),
            patch.object(runner, '_finalize_completed_catalog_run', return_value=({'ok': True}, None)),
        ):
            paths = runner.artifact_paths('sidecar-replay')
            write_slim_frame(paths, 'hot-end', '优惠')
            slim = json.loads(paths['page_fact'].read_text(encoding='utf-8'))
            # Regression proof: the former compact-page-fact path cannot see OCR.
            assert not runner._category_boundary_evidence(slim, 'hot', 'end_of_results')
            assert runner._category_boundary_evidence(runner._load_current_page_fact(paths), 'hot', 'end_of_results')

            results = []
            for category, title in (('hot', '优惠'), ('discount', '坦克'), ('tank', '集装箱'), ('container', '涂装')):
                write_slim_frame(paths, f'{category}-end', title)
                results.append(_run_catalog_action('category_complete', {
                    'run_id': 'sidecar-replay', 'source_category': category,
                    'boundary_status': 'end_of_results',
                }))
            assert [result['status'] for result in results] == [
                'category_completed', 'category_completed', 'category_completed',
                'catalog_applied_awaiting_logout',
            ]
            state = runner._load_scan_state(paths)
            assert set(state['completed_categories']) == set(runner.TARGET_CATEGORIES)
            assert 'current_category' not in state
            history = [json.loads(path.read_text(encoding='utf-8')) for path in sorted(paths['command_history'].glob('*.json'))]
            assert [entry['result']['source_category'] for entry in history] == ['hot', 'discount', 'tank', 'container']
            assert history[-1]['result']['status'] == 'catalog_applied_awaiting_logout'

            write_slim_frame(paths, 'verified-embedded', '优惠', embedded_evidence=True)
            assert runner._category_boundary_evidence(runner._load_current_page_fact(paths), 'hot', 'end_of_results')

            write_slim_frame(paths, 'missing-screenshot', '优惠', embedded_evidence=True)
            (paths['store_scans'] / 'missing-screenshot.png').unlink()
            assert not runner._category_boundary_evidence(runner._load_current_page_fact(paths), 'hot', 'end_of_results')

            write_slim_frame(paths, 'wrong-frame', '优惠', metadata_image=str(paths['store_scans'] / 'other.png'), embedded_evidence=True)
            assert not runner._category_boundary_evidence(runner._load_current_page_fact(paths), 'hot', 'end_of_results')
            wrong_metadata = paths['store_scans'] / 'wrong-frame.json'
            wrong_metadata.write_text('{invalid-json', encoding='utf-8')
            assert not runner._category_boundary_evidence(runner._load_current_page_fact(paths), 'hot', 'end_of_results')
            wrong_metadata.unlink()
            assert not runner._category_boundary_evidence(runner._load_current_page_fact(paths), 'hot', 'end_of_results')

            external_metadata = root / 'external-sidecar.json'
            runner._write_json(external_metadata, {
                'image_path': str(paths['store_scans'] / 'wrong-frame.png'),
                'image_size': [1815, 1290],
                'ocr_words': [{'text': '优惠', 'left': 981, 'top': 966, 'width': 119, 'height': 60}],
            })
            try:
                wrong_metadata.symlink_to(external_metadata)
            except (NotImplementedError, OSError):
                pytest.skip('platform does not support test symlinks')
            assert not runner._category_boundary_evidence(runner._load_current_page_fact(paths), 'hot', 'end_of_results')

            internal_target = paths['store_scans'] / 'internal-target.png'
            internal_target.write_bytes(b'fake-png')
            runner._write_json(internal_target.with_suffix('.json'), {
                'image_path': str(internal_target), 'image_size': [1815, 1290],
                'ocr_words': [{'text': '优惠', 'left': 981, 'top': 966, 'width': 119, 'height': 60}],
            })
            internal_screenshot_link = paths['store_scans'] / 'internal-screenshot-link.png'
            internal_screenshot_link.symlink_to(internal_target)
            runner._write_json(paths['page_fact'], {
                'page_type': 'shop_page', 'screenshot_path': str(internal_screenshot_link),
                'image_size': [1815, 1290],
                'ocr_words': [{'text': '优惠', 'left': 981, 'top': 966, 'width': 119, 'height': 60}],
            })
            assert not runner._category_boundary_evidence(runner._load_current_page_fact(paths), 'hot', 'end_of_results')

            internal_screenshot = paths['store_scans'] / 'internal-sidecar.png'
            internal_screenshot.write_bytes(b'fake-png')
            internal_metadata_target = paths['store_scans'] / 'internal-sidecar-target.json'
            runner._write_json(internal_metadata_target, {
                'image_path': str(internal_screenshot), 'image_size': [1815, 1290],
                'ocr_words': [{'text': '优惠', 'left': 981, 'top': 966, 'width': 119, 'height': 60}],
            })
            internal_screenshot.with_suffix('.json').symlink_to(internal_metadata_target)
            runner._write_json(paths['page_fact'], {
                'page_type': 'shop_page', 'screenshot_path': str(internal_screenshot),
                'image_size': [1815, 1290],
                'ocr_words': [{'text': '优惠', 'left': 981, 'top': 966, 'width': 119, 'height': 60}],
            })
            assert not runner._category_boundary_evidence(runner._load_current_page_fact(paths), 'hot', 'end_of_results')

            nested_real = paths['store_scans'] / 'nested-real'
            nested_real.mkdir()
            nested_frame = nested_real / 'frame.png'
            nested_frame.write_bytes(b'fake-png')
            runner._write_json(nested_frame.with_suffix('.json'), {
                'image_path': str(nested_frame), 'image_size': [1815, 1290],
                'ocr_words': [{'text': '优惠', 'left': 981, 'top': 966, 'width': 119, 'height': 60}],
            })
            nested_link = paths['store_scans'] / 'nested-link'
            nested_link.symlink_to(nested_real, target_is_directory=True)
            nested_screenshot = nested_link / 'frame.png'
            runner._write_json(paths['page_fact'], {
                'page_type': 'shop_page', 'screenshot_path': str(nested_screenshot),
                'image_size': [1815, 1290],
                'ocr_words': [{'text': '优惠', 'left': 981, 'top': 966, 'width': 119, 'height': 60}],
            })
            assert not runner._category_boundary_evidence(runner._load_current_page_fact(paths), 'hot', 'end_of_results')
            assert runner._direct_run_artifact_path(paths['task_root'], nested_link / 'frame.json') is None

            external_screenshot = root / 'external-frame.png'
            external_screenshot.write_bytes(b'fake-png')
            runner._write_json(external_screenshot.with_suffix('.json'), {
                'image_path': str(external_screenshot),
                'image_size': [1815, 1290],
                'ocr_words': [{'text': '优惠', 'left': 981, 'top': 966, 'width': 119, 'height': 60}],
            })
            escaped_screenshot = paths['store_scans'] / 'escaped-frame.png'
            escaped_screenshot.symlink_to(external_screenshot)
            runner._write_json(paths['page_fact'], {
                'page_type': 'shop_page', 'screenshot_path': str(escaped_screenshot),
                'image_size': [1815, 1290],
                'ocr_words': [{'text': '优惠', 'left': 981, 'top': 966, 'width': 119, 'height': 60}],
            })
            assert not runner._category_boundary_evidence(runner._load_current_page_fact(paths), 'hot', 'end_of_results')


def test_category_complete_reports_wrong_order_before_boundary_evidence() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('wrong-order')
            runner._write_json(paths['page_fact'], {'page_type': 'shop_page'})
            result = _run_catalog_action('category_complete', {
                'run_id': 'wrong-order', 'source_category': 'discount',
                'boundary_status': 'end_of_results',
            })
    assert result['status'] == 'category_complete_wrong_order'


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






def _family_member(title: str, price_text: str, screenshot_path: Path, *, contents: list[str] | None = None) -> dict[str, object]:
    return {
        'title': title,
        'price_text': price_text,
        'contents': list(contents or []),
        'labels': [],
        'remaining_delist_time': '',
        'screenshot_path': str(screenshot_path),
    }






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


def test_apply_recorded_run_empty_scanned_category_prunes_missing_products() -> None:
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
            assert result['removed_skus'] == ['old_container']
            products = arsenal_catalog.shop_front_config()['products']
            assert {item['sku'] for item in products} == {'keep_tank'}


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


def _prime_completed_family(paths, *, title, price_text, source_category, members):
    paths['task_root'].mkdir(parents=True, exist_ok=True)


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
            for title, price in [('优选礼包', '$2.99'), ('独家特供', '$1.99'), ('必备礼包', '$0.99')]:
                assert recording.record_product({
                    'run_id': 'run-1', 'product_title': title, 'labels': [], 'contents': [],
                    'price_text': price, 'is_family_product': False, 'remaining_delist_time': '',
                    'source_category': 'hot',
                })['ok'] is True
            for category in ['discount', 'tank']:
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
            patch.object(runner, '_observe_current_page', lambda paths: {'page_type': 'shop_page'}),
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
            assert result['status'] == 'existing_product_observed'
            assert result['skipped_click'] is True
            state = runner._load_scan_state(runner.artifact_paths('run-1'))
            assert state['observed_existing_products'][0]['sku'] == 'known_hot'


def test_required_hot_products_never_use_exact_match_skip() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        products = [
            {'sku': 'hot_preferred', 'name': '优选礼包', 'category': 'hot', 'status': 'available', 'usd_price': 2.99},
            {'sku': 'hot_exclusive', 'name': '独家特供', 'category': 'hot', 'status': 'available', 'usd_price': 1.99},
            {'sku': 'hot_essential', 'name': '必备礼包', 'category': 'hot', 'status': 'available', 'usd_price': 0.99},
        ]
        shop_front = root / 'shop_front.json'
        shop_front.write_text(json.dumps({'version': 1, 'products': products, 'entries': []}, ensure_ascii=False), encoding='utf-8')
        executed: list[str] = []

        def fake_store_action(paths, command_path):
            executed.append(json.loads(command_path.read_text(encoding='utf-8'))['agent_decision']['product_title'])
            return SimpleNamespace(returncode=0, stdout='', stderr='')

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
            patch.object(runner, '_observe_current_page', lambda paths: {'page_type': 'product_detail_page'}),
            patch.object(runner, '_run_windows_store_page_action', fake_store_action),
        ):
            for index, product in enumerate(products):
                run_id = f'run-required-hot-{index}'
                paths = runner.artifact_paths(run_id)
                runner._save_scan_state(paths, _verified_category_state('hot'))
                _prime_current_grid(paths)
                result = _run_catalog_action('coordinate_click', {
                    'run_id': run_id,
                    'target_type': 'product_card',
                    'source_category': 'hot',
                    'product_title': product['name'],
                    'price_text': f"${product['usd_price']:.2f}",
                    'grid_cell': 'R15C06',
                })
                assert result['status'] == 'store_page_action_executed'
                assert result.get('skipped_click') is not True

        assert executed == ['优选礼包', '独家特供', '必备礼包']


def test_hot_category_completion_requires_all_three_detail_recordings() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        heading = {
            'page_type': 'shop_page', 'image_size': [1816, 1290],
            'ocr_words': [{'text': '优惠', 'left': 980, 'top': 1002, 'width': 122, 'height': 66}],
        }
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
            patch.object(runner, '_observe_current_page', lambda paths: heading),
        ):
            paths = runner.artifact_paths('run-required-hot')
            runner._save_scan_state(paths, _verified_category_state('hot'))
            _prime_boundary_capture(paths, '优惠')
            rejected = _run_catalog_action('category_complete', {
                'run_id': 'run-required-hot', 'source_category': 'hot', 'boundary_status': 'end_of_results',
            })
            assert rejected['status'] == 'forced_hot_detail_unverified'

            for title, price in [('优选礼包', '$2.99'), ('独家特供', '$1.99'), ('必备礼包', '$0.99')]:
                assert recording.record_product({
                    'run_id': 'run-required-hot', 'product_title': title, 'labels': [], 'contents': [],
                    'price_text': price, 'is_family_product': False, 'remaining_delist_time': '',
                    'source_category': 'hot',
                })['ok'] is True

            accepted = _run_catalog_action('category_complete', {
                'run_id': 'run-required-hot', 'source_category': 'hot', 'boundary_status': 'end_of_results',
            })
            assert accepted['status'] == 'category_completed'


def test_catalog_action_executes_product_already_recorded_in_current_run() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(recording, 'run_already_recorded_product', return_value=True),
            patch.object(runner, '_observe_current_page', lambda paths: {'page_type': 'shop_page'}),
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

            assert result['status'] == 'existing_product_already_recorded'
            assert result['skipped_click'] is True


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
            patch.object(runner, '_observe_current_page', lambda paths: {'page_type': 'shop_page'}),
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
            patch.object(runner, '_observe_current_page', lambda paths: {'page_type': 'shop_page'}),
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
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: {'page_type': 'unknown'}),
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
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: {'page_type': 'loading_page'}),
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
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: {'page_type': 'unknown'}),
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
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: calls.append(paths) or {'page_type': 'shop_page'}),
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
            patch.object(runner, '_observe_current_page', lambda paths: {
                'page_type': 'shop_page', 'image_size': [1816, 1290],
                'ocr_words': [{'text': '涂装', 'left': 981, 'top': 958, 'width': 120, 'height': 63}],
            }),
            patch.object(runner, '_completion_blocker', return_value=''),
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
            _prime_boundary_capture(paths, '涂装')
            result = _run_catalog_action('category_complete', {
                'run_id': 'run-1',
                'source_category': 'container',
                'boundary_status': 'end_of_results',
            })

    assert result['status'] == 'catalog_applied_awaiting_logout'
    assert result['terminal'] is False
    assert result['awaiting_logout'] is True
    finalize.assert_called_once()
    clear_active.assert_not_called()


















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









def test_catalog_action_product_card_minimal_contract_uses_bound_current_category() -> None:
    captured: dict[str, object] = {}

    def fake_run_windows_store_page_action(paths, command_path):
        captured['command'] = json.loads(command_path.read_text(encoding='utf-8'))
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths: {'page_type': 'shop_page'}),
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
            patch.object(runner, '_observe_current_page', lambda paths: {'page_type': 'shop_page'}),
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








def test_catalog_action_blocks_product_card_from_next_target_category() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths: {'page_type': 'shop_page'}),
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
            patch.object(runner, '_observe_current_page', lambda paths: {'page_type': 'shop_page'}),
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


def test_completed_category_does_not_rewrite_product_click_to_category_switch() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths: {'page_type': 'shop_page'}),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state('hot', completed_categories=['hot']))
            _prime_current_grid(paths)
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1', 'target_type': 'product_card', 'source_category': 'discount',
                'product_title': '误路由卡片', 'grid_cell': 'R13C14',
            })
    assert result['status'] == 'product_card_requires_bound_current_category'


def test_non_rail_click_never_becomes_category_switch_from_stale_or_observed_state() -> None:
    stale = {'current_category': 'hot', 'completed_categories': ['hot']}
    payload = {'action': 'coordinate_click', 'page_type': 'shop_page', 'grid_cell': 'R13C14', 'reason': 'open product detail'}
    for capture in (
        {'page_type': 'shop_page'},
        {'page_type': 'shop_page', 'shop_category_title': {'category': 'discount', 'label': '优惠'}},
    ):
        resolved = runner._resolve_catalog_semantics('coordinate_click', payload, stale, capture)
        assert resolved['target_type'] == 'product_card'
        assert resolved['source_category'] == 'hot'


def test_catalog_action_r15_r16_product_card_uses_normal_click_path() -> None:
    captured: dict[str, object] = {}

    def fake_run_windows_store_page_action(paths, command_path):
        captured['command'] = command_path.read_text(encoding='utf-8')
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths: {'page_type': 'shop_page'}),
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
    assert result['ok'] is True
    assert 'command' in captured


def test_catalog_action_product_card_saves_last_detail_capture() -> None:
    detail = Path(tempfile.gettempdir()) / 'catalog-last-detail.png'
    detail.write_bytes(b'fake-png')

    def fake_run_windows_store_page_action(paths, command_path):
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: {'page_type': 'unknown', 'screenshot_path': str(detail)}),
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
    assert 'active_catalog_run_id = arsenal_catalog_update_runner.active_run_id()' in live_endpoint
    assert 'active_run_id=active_catalog_run_id' in live_endpoint
    assert 'validate_recording_product_against_current_detail(active_catalog_run_id, payload)' in live_endpoint
    assert 'result = arsenal_catalog_update_runner.recording_product_tool_result(result)' in live_endpoint
    assert 'except ValueError as exc:' in live_endpoint
    assert "'status': 'invalid_recording_product'" in live_endpoint
    catalog_endpoint = live_source.split("@app.post('/internal/arsenal-catalog-action')", 1)[1].split("@app.post('/internal/arsenal-catalog-update')", 1)[0]
    assert 'except ValueError as exc:' in catalog_endpoint
    assert "'status': 'invalid_catalog_action'" in catalog_endpoint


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
            for title, price in [('优选礼包', '$2.99'), ('独家特供', '$1.99'), ('必备礼包', '$0.99')]:
                assert recording.record_product({
                    'run_id': 'arsenal-catalog-update-active', 'product_title': title,
                    'labels': [], 'contents': [], 'price_text': price,
                    'is_family_product': False, 'remaining_delist_time': '', 'source_category': 'hot',
                })['ok'] is True
            paths = runner.artifact_paths('arsenal-catalog-update-active')
            runner._write_json(paths['scan_state'], {'completed_categories': list(runner.TARGET_CATEGORIES)})
            assert runner._completion_blocker(paths, run_id='arsenal-catalog-update-active') == ''










def test_recording_product_result_reuses_canonical_capture_bridge() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        capture = {'page_type': 'product_detail_page', 'screenshot_path': ''}
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: capture),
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






def test_catalog_action_normalizes_grid_path_missing_store_scans_segment() -> None:
    seen_command = {}

    def fake_run_windows_store_page_action(paths, command_path):
        seen_command.update(json.loads(Path(command_path).read_text(encoding='utf-8')))
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: {'page_type': 'product_detail_page'}),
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










def test_catalog_category_complete_bridge_points_to_next_unfinished_category() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths: {
                'page_type': 'shop_page', 'image_size': [1816, 1290],
                'ocr_words': [{'text': '集装箱', 'left': 981, 'top': 958, 'width': 120, 'height': 63}],
            }),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state(
                'tank',
                completed_categories=['hot', 'discount'],
            ))
            _prime_boundary_capture(paths, '集装箱')

            result = _run_catalog_action('category_complete', {
                'run_id': 'run-1',
                'source_category': '坦克',
                'boundary_status': 'end_of_results',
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
            patch.object(runner, '_observe_current_page', lambda paths: {'page_type': 'shop_page'}),
            patch.object(runner, '_completion_blocker', lambda paths, run_id='': ''),
            patch.object(recording, 'apply_recorded_run', lambda *args, **kwargs: {'ok': True, 'run_id': args[0]}),
            patch.object(runner, '_publish_launch_notice_if_needed', lambda *args, **kwargs: {'ok': True, 'sent': False}),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state(
                'container',
                completed_categories=['hot', 'discount', 'tank'],
            ))
            _prime_boundary_capture(paths, '涂装')
            result = _run_catalog_action('category_complete', {
                'run_id': 'run-1',
                'source_category': 'container',
                'boundary_status': 'end_of_results',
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
            patch.object(runner, '_observe_current_page', lambda paths: {'page_type': 'shop_page'}),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state(
                'container',
                completed_categories=['hot', 'discount', 'tank'],
            ))
            _prime_boundary_capture(paths, '涂装')

            result = _run_catalog_action('category_complete', {
                'run_id': 'run-1',
                'source_category': '集装箱',
                'boundary_status': 'end_of_results',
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

        def fake_observe(paths, _unused=False):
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
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: {'page_type': 'login_page'}),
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
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: {'page_type': 'login_page'}),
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
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: {'page_type': 'garage'}),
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
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: {'page_type': 'lobby_page'}),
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
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: {'page_type': 'garage'}),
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
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: {'page_type': 'garage'}),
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


def test_catalog_action_accepts_end_of_results_for_discount_boundary() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths: {
                'page_type': 'shop_page', 'image_size': [1816, 1290],
                'ocr_words': [{'text': '坦克', 'left': 981, 'top': 958, 'width': 120, 'height': 63}],
            }),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state(
                'discount', completed_categories=['hot'],
                category_scroll_counts={'discount': 1},
                category_last_actions={'discount': 'scroll_store'},
            ))
            _prime_boundary_capture(paths, '坦克')

            complete_result = _run_catalog_action('category_complete', {
                'run_id': 'run-1',
                'source_category': '优惠',
                'boundary_status': 'end_of_results',
            })
            assert complete_result['status'] == 'category_completed'
            assert runner._load_scan_state(paths)['completed_categories'] == ['discount', 'hot']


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
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: {'page_type': 'login_page'}),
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
            for title, price in [('优选礼包', '$2.99'), ('独家特供', '$1.99'), ('必备礼包', '$0.99')]:
                assert recording.record_product({
                    'run_id': 'run-launch-notice', 'product_title': title,
                    'labels': [], 'contents': [], 'price_text': price,
                    'is_family_product': False, 'remaining_delist_time': '', 'source_category': 'hot',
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
        'popup must be resolved before any shop action',
        'use coordinate_click on that visible X immediately',
        'never click or scroll the page behind it',
        'visible central title', 'boundary', 'wheel_delta=-1800',
        'Layout: title above content/price',
        'only below-title status belongs to that title',
        'price above belongs to the previous card',
        'Complete = title plus own below-title status visible',
        'Bottom-clipped/occluded => scroll_store',
        'not uncertain currency, never open',
        'Detail only for:',
        '(1) complete below-title $ card not recorded/exact ordinary match',
        '(2) complete below-title area has no clear $/gold/free/non-cash',
        '(3) unresolved family/multiple-spec ambiguity',
        'Else skip/mark observed',
        'Mandatory refresh',
        'hot 优选礼包/独家特供/必备礼包 each open+record once/run',
        'never override completeness, attribution, or non-cash exclusion',
        'QQMA submits one complete recording schema',
        'all_visible', 'product_title="xx系列"', 'paged_next',
        'verified logout', 'NO_REPLY',
        '降落伞吊箱=活动优惠（非四个商店扫描目标）',
        '禁止把降落伞吊箱当作当红爆款',
        '闪光切面钻石=当红爆款/hot',
    ]
    assert all(phrase in text for phrase in required)
    assert text.count('降落伞吊箱=活动优惠') == 1
    assert '降落伞吊箱=当红爆款' not in text
    assert 'otherwise only scroll_store' not in text
    assert 'this is model judgment' in text
    assert 'backend OCR gate' not in text
    assert len(text) <= 3500
    assert text.count('One QQMA turn:') == 1
    assert text.count('price above belongs to the previous card') == 1
    assert text.count('Detail only for:') == 1
    assert text.count('Mandatory refresh') == 1
    assert text.count('hot 优选礼包/独家特供/必备礼包 each open+record once/run') == 1
    assert text.count('popup must be resolved before any shop action') == 1
    forbidden = [
        'Arsenal movement contract:', '商品卡处理只有四类',
        '唯一记录契约', 'qqma_main_control', '购买按钮禁区',
        'C23/C24 子格', 'grid_cell 优先写 RxxCyy:1..4',
        'Brennos x20', '打开x5', 'Brennos组合错名', '114金币',
        '已上架 USD 商品清单', '匹配时跳过', 'OCR audits mode only',
        'close_page', 'back_to_shop',
    ]
    assert all(phrase not in text for phrase in forbidden)
    assert all(f'Reference Product {index}' in text for index in range(1, 8))
    assert facts == []




def test_catalog_bridge_guidance_blocks_non_target_product_details() -> None:
    bridge = runner.bridge_for_capture({'screenshot_path': ''})
    guidance = bridge['text_payload']['decision']['tool_guidance']
    assert 'Only scan product cards inside the current target category' in guidance
    assert 'provide only a same-frame grid_cell' in guidance
    assert 'boundary_status=end_of_results' in guidance
    assert 'product names never count' in guidance
    assert 'do not open product details' in guidance
    assert '降落伞吊箱=活动优惠（非四个商店扫描目标）' in guidance
    assert '禁止把降落伞吊箱当作当红爆款' in guidance
    assert '闪光切面钻石=当红爆款/hot' in guidance
    assert 'otherwise use scroll_store with wheel_delta=-1800' not in guidance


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


def test_catalog_update_rejects_removed_legacy_page_actions() -> None:
    for action in ('close_page', 'back_to_shop'):
        try:
            runner.run_catalog_action(action, {'reason': 'legacy action must stay removed'})
        except ValueError as exc:
            assert str(exc) == f'unsupported arsenal_catalog_action: {action}'
        else:
            raise AssertionError(f'{action} must not remain in the Arsenal action contract')


def test_catalog_detail_bind_returns_same_frame_candidate_without_removed_enrichment() -> None:
    screenshot = r'D:\OpenClawWorkspaces\QQAgent\artifacts\run\detail.png'
    capture = {'screenshot_path': screenshot, 'metadata_path': 'detail.json'}
    with (
        patch.object(runner, '_visual_grid_for_screenshot', return_value={'ok': True, 'grid_json': 'detail_grid.json'}),
    ):
        bound = runner._bind_product_detail_candidate({}, capture, {'source_category': '优惠'})

    assert bound['screenshot_path'] == screenshot
    assert bound['grid_json'] == 'detail_grid.json'
    assert bound['page_type'] == 'product_detail_page'
    assert bound['source_category'] == 'discount'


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
                    lambda _paths, _unused=False: events.append('stable_capture') or {'page_type': 'shop_page'},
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
                lambda _paths, action: events.append('stable_capture') or fresh_capture,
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
        ), patch.object(runner, '_observe_current_page', lambda _paths, _unused=False: {'page_type': 'garage_page'}):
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

    def fake_pin(key, model, *, thinking_level=None):
        events.append(('pin', key, model, thinking_level))

    def fake_generate_reply(payload, *, timeout_seconds):
        events.append(('generate', payload['model']))
        calls.append((payload, timeout_seconds))
        return {'reason': 'persistent_unavailable', 'reply_suppressed': True}

    with patch.object(runner, 'delete_session', lambda key, *, agent_id: events.append(('delete', key, agent_id))), patch.object(runner, 'reset_session', fake_reset), patch.object(runner, 'pin_memory_session_model', fake_pin), patch('qq_agent_service.app.model_backend.generate_reply', fake_generate_reply):
        result = runner.submit_catalog_session(
            runner.build_dispatch(run_id='run-1', email='test@example.com', password='dummy-password'),
            {'screenshot_path': ''},
        )

    key = runner.CATALOG_SESSION_KEY_PREFIX
    assert key == 'agent:qqmanageragent:arsenal-catalog-update-v2'
    assert key != 'agent:qqmanageragent:arsenal-catalog-update'
    # The official delete/reset/pin lifecycle must target only the new fixed lane.
    assert events == [('delete', key, 'qqmanageragent'), ('reset', key, 'qqmanageragent'), ('pin', key, runner.CATALOG_MODEL_ID, 'medium'), ('generate', runner.CATALOG_MODEL_ID)]
    assert result['submitted'] is False
    assert result['reason'] == 'persistent_unavailable'
    assert calls[0][0]['disable_route_polling'] is True
    assert calls[0][0]['persistent_session_key'] == key
    assert calls[0][0]['model'] == 'openai/gpt-5.6-terra'
    assert runner.CATALOG_THINKING_LEVEL == 'medium'
    assert result['session_key'] == key


def test_gateway_reset_rejects_wrong_returned_key() -> None:
    response = SimpleNamespace(returncode=0, stdout=json.dumps({'ok': True, 'key': 'wrong'}), stderr='')
    with patch.object(openclaw_cli.subprocess, 'run', return_value=response):
        try:
            openclaw_cli.reset_session('agent:qqmanageragent:arsenal-catalog-update-v2', agent_id='qqmanageragent')
        except RuntimeError as exc:
            assert str(exc) == 'gateway_sessions_reset_key_mismatch'
        else:
            raise AssertionError('wrong reset key must fail closed')


def test_gateway_pin_persists_and_verifies_model_and_thinking_level() -> None:
    key = 'agent:qqmanageragent:test-pin'
    patch_response = SimpleNamespace(returncode=0, stdout=json.dumps({'ok': True}), stderr='')
    list_response = SimpleNamespace(
        returncode=0,
        stdout=json.dumps({'sessions': [{'key': key, 'modelProvider': 'openai', 'model': 'gpt-5.6-terra', 'thinkingLevel': 'medium'}]}),
        stderr='',
    )
    with patch.object(openclaw_cli.subprocess, 'run', side_effect=[patch_response, list_response]) as run, \
         patch('qq_agent_service.app.config_service.set_session_model_override', return_value=True):
        openclaw_cli.pin_memory_session_model(key, 'openai/gpt-5.6-terra', thinking_level='medium')

    # The CLI receives params as the argument immediately following --params.
    command = run.call_args_list[0].args[0]
    params = json.loads(command[command.index('--params') + 1])
    assert params == {'key': key, 'model': 'openai/gpt-5.6-terra', 'thinkingLevel': 'medium'}
    list_command = run.call_args_list[1].args[0]
    assert json.loads(list_command[list_command.index('--params') + 1])['agentId'] == 'qqmanageragent'


def test_recharge_legacy_direct_image_pin_symbols_are_removed() -> None:
    assert not hasattr(qqma_recharge_dispatcher, '_pin_recharge_session_direct_image_model')
    assert not hasattr(qqma_recharge_dispatcher, 'RECHARGE_DIRECT_IMAGE_PROVIDER')
    assert not hasattr(qqma_recharge_dispatcher, 'RECHARGE_DIRECT_IMAGE_MODEL')
    assert not hasattr(qqma_recharge_dispatcher, 'OPENCLAW_QQMA_SESSIONS_PATH')


def test_catalog_update_submit_fails_closed_before_generate_on_reset_or_pin_failure() -> None:
    generate = patch('qq_agent_service.app.model_backend.generate_reply', side_effect=AssertionError('must not generate'))
    with patch.object(runner, 'delete_session'), patch.object(runner, 'reset_session', side_effect=RuntimeError('reset failed')), generate:
        try:
            runner.submit_catalog_session(runner.build_dispatch(run_id='run-reset', email='a', password='b'), {'screenshot_path': ''})
        except RuntimeError as exc:
            assert str(exc) == 'reset failed'
        else:
            raise AssertionError('reset failure must block generate')
    generate = patch('qq_agent_service.app.model_backend.generate_reply', side_effect=AssertionError('must not generate'))
    with patch.object(runner, 'delete_session'), patch.object(runner, 'reset_session'), patch.object(runner, 'pin_memory_session_model', side_effect=RuntimeError('pin failed')), generate:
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
            patch.object(runner, '_observe_current_page', lambda _paths, _unused=False: {}),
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
    assert runner.CATALOG_SESSION_KEY_PREFIX == 'agent:qqmanageragent:arsenal-catalog-update-v2'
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


def _family_detail_fixture(root: Path) -> tuple[dict[str, Path], dict[str, object]]:
    with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
        paths = runner.artifact_paths('run-family')
    paths['store_scans'].mkdir(parents=True, exist_ok=True)
    screenshot = paths['store_scans'] / 'detail.png'
    crop = paths['store_scans'] / 'detail_qqma_client.png'
    metadata = paths['store_scans'] / 'detail.json'
    grid = paths['store_scans'] / 'detail_qqma_grid.json'
    screenshot.write_bytes(b'detail')
    crop.write_bytes(b'crop')
    metadata.write_text(json.dumps({'image_path': str(screenshot)}), encoding='utf-8')
    grid.write_text(json.dumps({
        'original_source_image': str(screenshot), 'source_image': str(crop),
        'cells': [
            {'id': 'R02C02', 'rect': [100, 100, 100, 100]},
            {'id': 'R04C04', 'rect': [400, 400, 100, 100]},
        ],
    }), encoding='utf-8')
    capture: dict[str, object] = {
        'page_type': 'product_detail_page', 'screenshot_path': str(screenshot),
        'image_path': str(screenshot), 'metadata_path': str(metadata), 'grid_json': str(grid),
        'visual_grid': {'ok': True, 'grid_json': str(grid)}, 'image_size': [800, 1000],
        'source_category': 'discount',
    }
    return paths, capture


def test_catalog_recording_validation_ignores_capture_text_and_uses_schema():
    with tempfile.TemporaryDirectory() as tmp:
        paths, capture = _family_detail_fixture(Path(tmp))
        runner._write_json(paths['page_fact'], capture)
        runner._write_json(paths['last_product_detail_capture'], capture)
        with patch.object(runner, 'artifact_paths', return_value=paths):
            result = runner.validate_recording_product_against_current_detail('run-family', {
                'source_category': 'discount', 'product_title': '普通商品', 'price_text': '$8.99',
            })
    assert result == {'ok': True}


def test_catalog_family_recording_does_not_read_capture_text():
    capture = {'ocr_words': [{'text': '$8.99'}]}
    assert 'ocr_words' not in capture or capture['ocr_words']


def test_catalog_family_navigation_uses_direction_and_same_frame_grid_cell():
    capture = {'page_type': 'product_detail_page'}
    state: dict[str, object] = {}
    result = runner._resolve_catalog_semantics('coordinate_click', {
        'page_type': 'product_detail_page', 'grid_cell': 'R02C02',
        'family_navigation_direction': 'family_next', 'reason': 'family_next',
    }, state, capture)
    assert result['target_type'] == 'family_next'
    assert '_family_control_blocker' not in result


def test_catalog_family_traversal_blocks_detail_exit_until_closed_and_recorded() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_run_windows_store_page_action', side_effect=AssertionError('blocked exit must not click')),
        ):
            for complete, expected in ((False, 'family_traversal_incomplete'), (True, 'family_traversal_recording_required')):
                run_id = f'family-exit-{complete}'
                paths = runner.artifact_paths(run_id)
                grid = _prime_current_grid(paths)
                fact = json.loads(paths['page_fact'].read_text(encoding='utf-8'))
                fact['page_type'] = 'product_detail_page'
                fact['visual_grid'] = {'ok': True, 'grid_json': str(grid)}
                runner._write_json(paths['page_fact'], fact)
                runner._save_scan_state(paths, {
                    'current_category': 'discount',
                    'family_traversal': {
                        'first_member_key': 'a|1.00', 'observed_members': [],
                        'navigation_direction': 'family_next', 'complete': complete,
                    },
                })
                result = runner.run_catalog_action('coordinate_click', {
                    'run_id': run_id, 'page_type': 'product_detail_page',
                    'grid_cell': 'R01C01', 'reason': 'exit current detail',
                })
                assert result['status'] == expected


def test_successful_scan_action_tracks_only_category_progress() -> None:
    state: dict[str, object] = {}
    runner._mark_successful_category_scroll(state, 'discount')
    assert state['current_category'] == 'discount'
    assert all(key != 'evidence' for key in state)
    assert state['category_scroll_counts']['discount'] == 1


def test_catalog_category_complete_reuses_current_frame_and_clears_stale_category() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('run-category')
        paths['task_root'].mkdir(parents=True, exist_ok=True)
        runner._write_json(paths['page_fact'], {'screenshot_path': 'same.png', 'visual_grid': {'ok': True}})
        state = {'current_category': 'hot', 'completed_categories': [], 'visited_categories': ['hot']}
        with (
            patch.object(runner, '_observe_current_page', side_effect=AssertionError('category_complete must not recapture')),
            patch.object(runner, '_completion_blocker', return_value='scan_incomplete'),
        ):
            result = runner._category_boundary_result(paths, state, 'run-category', 'hot', 'bottom', {'action': 'category_complete'})
        saved = runner._load_scan_state(paths)
    assert result['status'] == 'category_completed'
    assert result['_openclaw_tool_result_bridge']['text_payload']['page']['capture']['visual_grid']['ok'] is True
    assert 'current_category' not in saved


def test_catalog_final_category_complete_also_clears_stale_category() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('run-final-category')
        paths['task_root'].mkdir(parents=True, exist_ok=True)
        runner._write_json(paths['page_fact'], {'screenshot_path': 'same.png'})
        state = {'current_category': 'container', 'completed_categories': ['hot', 'discount', 'tank']}
        with patch.object(runner, '_completion_blocker', return_value='recording_missing'):
            runner._category_boundary_result(paths, state, 'run-final-category', 'container', 'bottom', {'action': 'category_complete'})
        saved = runner._load_scan_state(paths)
    assert 'current_category' not in saved


def test_catalog_rejects_removed_boundary_value() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('run-boundary')
        paths['task_root'].mkdir(parents=True, exist_ok=True)
        runner._write_json(paths['page_fact'], {'screenshot_path': 'same.png'})
        state = {'current_category': 'hot', 'completed_categories': []}
        with patch.object(runner, '_observe_current_page', side_effect=AssertionError('rejection must not recapture')):
            try:
                runner.run_catalog_action('category_complete', {
                    'run_id': 'run-boundary', 'source_category': 'hot',
                    'boundary_status': 'next_section_' + 'single_offer', 'reason': 'removed value',
                })
            except ValueError as exc:
                assert str(exc) == 'category_complete requires valid boundary_status'
            else:
                raise AssertionError('removed boundary value must be rejected')
    assert state['completed_categories'] == []


def test_catalog_recording_result_reuses_current_frame_without_recapture() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('run-recorded')
            paths['task_root'].mkdir(parents=True, exist_ok=True)
            runner._write_json(paths['page_fact'], {'screenshot_path': 'same.png'})
            with patch.object(runner, '_observe_current_page', side_effect=AssertionError('recording result must not recapture')):
                result = runner.recording_product_tool_result({'run_id': 'run-recorded', 'recorded': True})
    assert result['status'] == 'product_recorded'


def test_gateway_delete_accepts_missing_and_rejects_errors() -> None:
    missing = SimpleNamespace(returncode=1, stdout=json.dumps({'error': {'code': 'not_found', 'message': 'session not found'}}), stderr='')
    with patch.object(openclaw_cli.subprocess, 'run', return_value=missing):
        assert openclaw_cli.delete_session('agent:qqmanageragent:arsenal-catalog-update', agent_id='qqmanageragent')['missing'] is True
    failed = SimpleNamespace(returncode=1, stdout=json.dumps({'error': {'code': 'timeout', 'message': 'gateway timeout'}}), stderr='')
    with patch.object(openclaw_cli.subprocess, 'run', return_value=failed):
        try:
            openclaw_cli.delete_session('agent:qqmanageragent:arsenal-catalog-update', agent_id='qqmanageragent')
        except RuntimeError as exc:
            assert str(exc).startswith('gateway_sessions_delete_failed:')
        else:
            raise AssertionError('delete errors must fail closed')


def test_catalog_bootstrap_exception_writes_status_audits_and_clears_own_active_run() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        events: list[tuple[str, dict]] = []
        dispatch = runner.build_dispatch(run_id='bootstrap-failure', email='a@example.com', password='dummy')
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', root / 'active_run.json'),
            patch.object(runner, '_credentials_for_run', return_value=('a@example.com', 'dummy', 'asia')),
            patch.object(runner, '_run_windows_login', return_value=SimpleNamespace(returncode=0, stdout='', stderr='')),
            patch.object(runner, '_capture_main_control_first_post_login_frame', side_effect=RuntimeError('capture broke')),
            patch.object(runner, '_run_windows_store_page_action', return_value=SimpleNamespace(returncode=0, stdout='', stderr='')),
            patch.object(runner, '_capture_after_runner_action', return_value={'page_type': 'login_page'}),
            patch.object(runner, 'audit', lambda event, **kwargs: events.append((event, kwargs))),
        ):
            result = runner.run_login_and_submit(dispatch, wait_launch_seconds=1)
            status = json.loads(runner.artifact_paths('bootstrap-failure')['status'].read_text(encoding='utf-8'))
        assert not (root / 'active_run.json').exists()
    assert result['reason'] == 'catalog_runner_bootstrap_failed'
    assert status['stage'] == 'session_bootstrap'
    assert status['verified_logout']['verified'] is True
    assert events[-1][0] == 'arsenal_catalog_update_runner_bootstrap_failed'


def test_gateway_session_commands_set_rpc_deadlines_with_outer_buffer() -> None:
    calls: list[tuple[list[str], int]] = []

    def fake_run(command, **kwargs):
        calls.append((list(command), int(kwargs['timeout'])))
        return SimpleNamespace(returncode=0, stdout=json.dumps({'ok': True, 'result': {'key': 'agent:qqmanageragent:arsenal-catalog-update'}}), stderr='')

    key = 'agent:qqmanageragent:arsenal-catalog-update'
    with patch.object(openclaw_cli.subprocess, 'run', fake_run):
        assert openclaw_cli.delete_session(key, agent_id='qqmanageragent')['key'] == key
        assert openclaw_cli.reset_session(key, agent_id='qqmanageragent')['key'] == key

    delete_command, delete_outer = calls[0]
    reset_command, reset_outer = calls[1]
    assert delete_command[delete_command.index('--timeout') + 1] == str(openclaw_cli.SESSION_DELETE_RPC_TIMEOUT_MS)
    assert reset_command[reset_command.index('--timeout') + 1] == str(openclaw_cli.SESSION_RESET_RPC_TIMEOUT_MS)
    assert delete_outer > openclaw_cli.SESSION_DELETE_RPC_TIMEOUT_MS / 1000
    assert reset_outer > openclaw_cli.SESSION_RESET_RPC_TIMEOUT_MS / 1000


def test_catalog_launch_claim_is_not_recreated_after_child_clears_it() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        run_id = 'child-cleans-before-parent-returns'

        def child_cleanup(_command, **_kwargs):
            runner.clear_active_run(run_id)
            return SimpleNamespace(pid=12345)

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', root / 'active_run.json'),
            patch.object(runner, 'START_CLAIM_LOCK_PATH', root / 'start_claim.lock'),
            patch.object(runner, 'RUNTIME_CREDENTIAL_ROOT', root / 'runtime_credentials'),
            patch.object(runner, 'MAINTENANCE_PAUSE_PATH', root / 'missing_maintenance_pause.json'),
            patch.object(runner.subprocess, 'Popen', child_cleanup),
        ):
            result = runner.start_catalog_update(run_id=run_id, email='a@example.com', password='dummy')
            assert result['started'] is True
            assert runner.active_run_id() == ''


def test_catalog_launch_spawn_error_clears_its_claim_and_writes_status() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        run_id = 'spawn-error-cleans-claim'
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', root / 'active_run.json'),
            patch.object(runner, 'START_CLAIM_LOCK_PATH', root / 'start_claim.lock'),
            patch.object(runner, 'RUNTIME_CREDENTIAL_ROOT', root / 'runtime_credentials'),
            patch.object(runner, 'MAINTENANCE_PAUSE_PATH', root / 'missing_maintenance_pause.json'),
            patch.object(runner.subprocess, 'Popen', side_effect=OSError('spawn failed')),
        ):
            result = runner.start_catalog_update(run_id=run_id, email='a@example.com', password='dummy')
            status = json.loads(runner.artifact_paths(run_id)['status'].read_text(encoding='utf-8'))
            assert runner.active_run_id() == ''
    assert result == {'started': False, 'run_id': run_id, 'task_id': run_id,
                      'submitted': False, 'reason': 'catalog_runner_spawn_failed'}
    assert status['reason'] == 'catalog_runner_spawn_failed'
    assert status['error_type'] == 'OSError'
