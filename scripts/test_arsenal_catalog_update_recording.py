#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from plugins.arsenal import arsenal_catalog, arsenal_catalog_update_recording as recording
from plugins.arsenal import launch_notice_gate as gate
from plugins.arsenal import catalog_update_flow as arsenal_catalog_update_flow
from plugins.arsenal import arsenal_catalog_update_runner as runner
from plugins.arsenal import qqma_recharge_login_worker, qqma_recharge_dispatcher
from alyx_interaction_runtime.app import openclaw_persistent_backend
from alyx_interaction_runtime.app import alyx_session_cli as session_cli
from plugins.arsenal import runtime as ironblood_arsenal


@pytest.fixture(autouse=True)
def _isolate_arsenal_session_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / 'session_lifecycle'
    monkeypatch.setattr(runner.arsenal_session_lifecycle, 'LIFECYCLE_ROOT', root)
    monkeypatch.setattr(runner.arsenal_session_lifecycle, 'LEASE_PATH', root / 'fixed_session_lease.json')
    monkeypatch.setattr(runner.arsenal_session_lifecycle, 'LOCK_PATH', root / 'coordinator.lock')
    monkeypatch.setattr(runner.arsenal_session_lifecycle, 'ACTIVE_RUN_PATH', tmp_path / 'active_run.json')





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
    runner._write_json(runner._ledger_frame_path(paths, str(screenshot)), {
        'ok': True, 'screenshot_path': str(screenshot), 'image_size': [2000, 1600], 'words': [],
    })
    return grid


def _post_action_capture(paths: dict[str, Path], *, page_type: str = 'shop_page') -> dict[str, object]:
    """Return a valid same-frame grid capture for successful action mocks."""
    capture = runner._load_current_page_fact(paths)
    grid = runner._current_capture_grid_path(paths)
    capture['page_type'] = page_type
    if grid:
        capture['visual_grid'] = {'ok': True, 'grid_json': str(grid)}
    return capture


def _recording_layout(payload: dict[str, object]) -> dict[str, object]:
    if payload.get('is_family_product') and payload.get('family_display_mode') == 'all_visible':
        members = payload.get('family_members') if isinstance(payload.get('family_members'), list) else []
        options = [
            {'title': item.get('title'), 'price_text': item.get('price_text')}
            for item in members if isinstance(item, dict)
        ]
        return {'visible_usd_options': options, 'visible_family_controls': []}
    option = {'title': payload.get('product_title'), 'price_text': payload.get('price_text')}
    controls = ['下一个'] if payload.get('is_family_product') else []
    return {'visible_usd_options': [option], 'visible_family_controls': controls}


def _run_catalog_action(action: str, payload: dict[str, object]) -> dict[str, object]:
    request = dict(payload)
    request.setdefault('reason', f'test evidence for {action}')
    if action == 'recording_product':
        request.setdefault('page_type', 'product_detail_page')
        request.setdefault('layout_evidence', _recording_layout(request))
    if action == 'open_product_detail':
        request['click_subject'] = {
            'kind': 'product_card',
            'product_title': request.pop('product_title'),
            'price_text': request.pop('price_text'),
        }
        action = 'coordinate_click'
    if action in {'coordinate_click', 'scroll_store', 'waiting'}:
        request.setdefault('page_type', 'shop_page')
    if action == 'logout_account':
        request.setdefault('page_type', 'garage_page')
    if action == 'coordinate_click' and request.get('target_type') in {'shop_entry', 'page_exit'}:
        request['page_type'] = 'garage_page'
    if action == 'scroll_store':
        request.setdefault('wheel_delta', -1800)
    return runner.run_catalog_action(action, request)




def _verified_category_state(category: str, **extra: object) -> dict[str, object]:
    completed = list(extra.pop('completed_categories', []) or [])
    if category != 'activity_offer' and 'activity_offer' not in completed:
        completed.insert(0, 'activity_offer')
    state = {
        'current_category': category,
        'completed_categories': completed,
        'visited_categories': sorted(set([category, *completed])),
        # Legacy completion fixtures represent a scanned category; tests of
        # missing/reverse movement override this execution provenance explicitly.
        'category_last_scroll_delta': {category: -1800},
    }
    state.update(extra)
    return state


def _selected_product(
    paths: dict[str, Path], *, category: str, title: str, price_text: str,
    grid_cell: str, disposition: str = 'requires_detail',
) -> dict[str, str]:
    # Model declares only the selected product, never a viewport inventory.
    return {'product_title': title, 'price_text': price_text}


def test_native_schema_retires_product_click_subject() -> None:
    schema_path = Path(runner.__file__).resolve().parents[2] / 'alyx_interaction_runtime' / 'native_owner' / 'action_schemas.json'
    schema = json.loads(schema_path.read_text(encoding='utf-8'))['arsenal_catalog_update_dispatch']
    assert 'open_product_detail' not in schema['properties']['action']['enum']
    branches = schema['allOf'][0]['anyOf']
    product_clicks = [
        branch for branch in branches
        if branch.get('properties', {}).get('action', {}).get('const') == 'coordinate_click'
        and 'click_subject' in branch.get('properties', {})
    ]
    assert product_clicks == []


def test_plain_card_click_executes_without_product_binding(tmp_path: Path) -> None:
    calls = []
    def execute(paths, command_path):
        calls.append(json.loads(command_path.read_text(encoding='utf-8')))
        return SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')
    with (patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts'),
          patch.object(runner, '_observe_current_page', lambda paths: _post_action_capture(paths)),
          patch.object(runner, '_run_windows_store_page_action', execute)):
        paths = runner.artifact_paths('plain-card')
        runner._save_scan_state(paths, _verified_category_state('hot'))
        _prime_current_grid(paths)
        result = runner.run_catalog_action('coordinate_click', {
            'run_id': 'plain-card', 'page_type': 'shop_page', 'grid_cell': 'R10C07',
            'reason': '当红爆款中可见美元商品卡',
        })
        assert result['status'] == 'store_page_action_executed'
        assert len(calls) == 1
        assert 'click_subject' not in calls[0].get('agent_decision', {})
        assert not runner._load_scan_state(paths).get('active_ledger_product')
        with pytest.raises(ValueError, match='click_subject'):
            runner.run_catalog_action('coordinate_click', {
                'run_id': 'plain-card', 'page_type': 'shop_page', 'grid_cell': 'R10C07',
                'reason': '当红爆款', 'click_subject': {'kind': 'product_card'},
            })
        assert len(calls) == 1


def test_new_shop_frame_reconciles_only_previously_recorded_detail(tmp_path: Path) -> None:
    with patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path):
        paths = runner.artifact_paths('recorded-frame')
        state = _verified_category_state('hot', verified_categories=['hot'], backend_usd_ledger=[{
            'source_category': 'hot', 'disposition': 'recorded',
            'confirmed_product_title': '礼包', 'confirmed_price_text': '$5.99',
        }])
        frame = {'ok': True, 'screenshot_path': 'new.png', 'image_size': [100, 100]}
        groups = [{'price_text': '$5.99', 'ocr_title_candidates': ['礼包'], 'bbox': [10, 20, 5, 5]}]
        with (patch.object(runner, '_capture_backend_ledger_frame', return_value=frame),
              patch.object(runner, '_ledger_price_groups', return_value=groups)):
            runner._update_backend_shop_ledger(paths, state, 'recorded-frame', 'hot')
        assert state['backend_usd_ledger'][-1]['disposition'] == 'recorded'

        fresh = _verified_category_state('hot', verified_categories=['hot'])
        with (patch.object(runner, '_capture_backend_ledger_frame', return_value=frame),
              patch.object(runner, '_ledger_price_groups', return_value=groups),
              patch.object(recording, 'find_existing_product', side_effect=AssertionError('premature catalog lookup'))):
            runner._update_backend_shop_ledger(paths, fresh, 'recorded-frame', 'hot')
        assert fresh['backend_usd_ledger'][-1]['disposition'] == 'requires_detail'


def test_shop_ledger_waits_for_category_confirmation_and_respects_headings(tmp_path: Path) -> None:
    with patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path):
        paths = runner.artifact_paths('pending-category')
        state = {'current_category': 'activity_offer', 'completed_categories': []}
        frame = {'ok': True, 'screenshot_path': 'first.png', 'image_size': [1000, 1000], 'words': []}
        groups = [
            {'price_text': '$1.99', 'ocr_title_candidates': ['上个栏目'], 'bbox': [500, 50, 50, 20]},
            {'price_text': '$5.99', 'ocr_title_candidates': ['战略选择'], 'bbox': [500, 400, 50, 20]},
            {'price_text': '$7.99', 'ocr_title_candidates': ['下个商品'], 'bbox': [500, 800, 50, 20]},
        ]
        headings = [{'label': '当红爆款', 'bbox': [500, 100, 100, 40]},
                    {'label': '优惠', 'bbox': [500, 700, 100, 40]}]
        with (patch.object(runner, '_capture_backend_ledger_frame', return_value=frame),
              patch.object(runner, '_ledger_price_groups', return_value=groups),
              patch.object(runner, '_ledger_category_headings', return_value=headings)):
            runner._update_backend_shop_ledger(paths, state, 'pending-category', 'activity_offer')
            assert [row['source_category'] for row in state['backend_usd_ledger']] == ['', '', '']
            assert all(row['category_status'] == 'pending' for row in state['backend_usd_ledger'])
            state.update(current_category='hot', verified_categories=['hot'])
            runner._update_backend_shop_ledger(paths, state, 'pending-category', 'hot')
        before, first, second = state['backend_usd_ledger']
        assert before['source_category'] == '' and before['pending_after_boundary'] is True
        assert (first['source_category'], first['category_status']) == ('hot', 'confirmed')
        assert second['source_category'] == '' and second['category_status'] == 'pending'
        assert second['pending_after_boundary'] is True
        blocker, rows = runner._backend_ledger_gate(state, 'hot')
        assert blocker == 'backend_ledger_unresolved' and rows == [first]


def test_usd_title_candidates_never_use_side_below_or_distant_text() -> None:
    frame = {'image_size': [1000, 1000], 'words': [
        {'text': '$5.99', 'left': 480, 'top': 700, 'width': 60, 'height': 20},
        {'text': '旁边商品名称', 'left': 820, 'top': 500, 'width': 100, 'height': 20},
        {'text': '下方商品名称', 'left': 480, 'top': 750, 'width': 100, 'height': 20},
        {'text': '远处商品名称', 'left': 480, 'top': 30, 'width': 100, 'height': 20},
    ]}
    group, = runner._ledger_price_groups(frame)
    assert group['ocr_title_candidates'] == []
    frame['words'].append({'text': '正上方商品', 'left': 480, 'top': 300, 'width': 100, 'height': 20})
    group, = runner._ledger_price_groups(frame)
    assert group['ocr_title_candidates'] == ['正上方商品']


def test_unavailable_confirmation_attributes_pending_same_frame(tmp_path: Path) -> None:
    with patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path):
        paths = runner.artifact_paths('unavailable-confirmed-frame')
        _prime_current_grid(paths)
        screenshot = runner._current_capture_path(paths)
        state = {'current_category': 'activity_offer'}
        runner._save_scan_state(paths, state)
        frame = {'ok': True, 'screenshot_path': screenshot, 'image_size': [1000, 1000], 'words': []}
        group = {'price_text': '$5.99', 'ocr_title_candidates': ['战略选择'], 'bbox': [500, 500, 50, 20]}
        headings = [{'label': '当红爆款', 'bbox': [500, 100, 100, 40]}]
        with (patch.object(runner, '_capture_backend_ledger_frame', return_value=frame),
              patch.object(runner, '_ledger_price_groups', return_value=[group]),
              patch.object(runner, '_ledger_category_headings', return_value=headings)):
            runner._update_backend_shop_ledger(paths, state, 'unavailable-confirmed-frame', 'activity_offer')
            assert state['backend_usd_ledger'][0]['source_category'] == ''
            result = runner._category_unavailable_result(paths, state, 'unavailable-confirmed-frame', 'activity_offer', {
                'visible_central_title': '当红爆款', 'reason': '当前标题已确认',
                'observed_rail_icon_semantics': '没有活动优惠入口',
            })
        assert result['status'] == 'category_unavailable_accepted'
        saved = runner._load_scan_state(paths)
        assert saved['current_category'] == 'hot'
        assert saved['backend_usd_ledger'][0]['source_category'] == 'hot'
        assert runner._backend_ledger_gate(saved, 'hot')[0] == 'backend_ledger_unresolved'


def test_initial_dispatch_is_compact_and_retains_core_scan_contract() -> None:
    message, _ = runner.dispatch_message({'run_id': 'test-run'}, {})
    assert len(message) < 1000
    for required in ('initialize', 'terminal=true', 'category_unavailable', 'category_complete',
                     'coordinate_click', 'recording_product', 'push_product_page',
                     'all_visible_family', 'paged_family', 'single_product', 'R01C01'):
        assert required in message


def test_recording_layout_rejects_black_box_multi_price_as_ordinary() -> None:
    payload = {
        'product_title': '黑箱子 x2',
        'price_text': '$1.99',
        'recording_structure': 'single_product',
        'remaining_delist_time': '',
        'reason': '多档美元报价，属于数量选项家族',
    }
    assert runner._derive_internal_family_fields(payload) == ''
    assert payload['is_family_product'] is False
    assert runner._recording_layout_evidence_error(payload) == 'recording_layout_evidence_required'
    payload['layout_evidence'] = {
        'visible_usd_options': [
            {'title': '黑箱子 x2', 'price_text': '$1.99'},
            {'title': '黑箱子 x6', 'price_text': '$5.99'},
            {'title': '黑箱子 x20', 'price_text': '$19.99'},
        ],
        'visible_family_controls': [],
    }
    assert runner._recording_layout_evidence_error(payload) == (
        'ordinary_recording_requires_one_usd_option_and_no_family_controls'
    )


def test_recording_layout_accepts_matching_all_visible_family_and_requires_chinese_paged_control() -> None:
    members = [
        {'title': '黑箱子 x2', 'price_text': '$1.99'},
        {'title': '黑箱子 x5', 'price_text': '$5.99'},
        {'title': '黑箱子 x10', 'price_text': '$19.99'},
        {'title': '黑箱子 x12', 'price_text': '$15.99'},
        {'title': '黑箱子 x20', 'price_text': '$35.99'},
        {'title': '黑箱子 x60', 'price_text': '$99.99'},
    ]
    all_visible = {
        'product_title': '黑箱子 x2', 'family_title': '黑箱子系列',
        'family_base_title': '黑箱子', 'price_text': '',
        'recording_structure': 'all_visible_family', 'family_members': members,
        'layout_evidence': {'visible_usd_options': members, 'visible_family_controls': []},
    }
    assert runner._derive_internal_family_fields(all_visible) == ''
    assert all_visible['is_family_product'] is True
    assert all_visible['family_display_mode'] == 'all_visible'
    assert runner._recording_layout_evidence_error(all_visible) == ''
    wrong_family = {**all_visible, 'family_base_title': '不相关商品'}
    assert runner._recording_layout_evidence_error(wrong_family) == (
        'all_visible_family_title_must_match_base'
    )
    suffixed_base = {**all_visible, 'family_title': '黑箱子系列系列', 'family_base_title': '黑箱子系列'}
    assert runner._recording_layout_evidence_error(suffixed_base) == (
        'all_visible_family_base_title_must_not_end_with_series'
    )
    wrong_family = {**all_visible, 'family_title': '不相关商品系列', 'family_base_title': '不相关商品'}
    assert runner._recording_layout_evidence_error(wrong_family) == (
        'all_visible_family_members_must_share_base'
    )
    paged = {
        'product_title': '恶意保险箱的恶意钥匙 x10', 'price_text': '$27.99',
        'recording_structure': 'paged_family',
        'layout_evidence': {
            'visible_usd_options': [{
                'title': '恶意保险箱的恶意钥匙 x10', 'price_text': '$27.99',
            }],
            'visible_family_controls': [],
        },
    }
    assert runner._derive_internal_family_fields(paged) == ''
    assert paged['family_display_mode'] == 'paged_next'
    assert runner._recording_layout_evidence_error(paged) == 'paged_next_requires_visible_family_controls'
    paged['layout_evidence']['visible_family_controls'] = ['下一个']
    assert runner._recording_layout_evidence_error(paged) == ''


def test_catalog_owner_repairs_only_legacy_double_series_suffix_pair() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        shop_front = Path(tmp) / 'shop_front.json'
        shop_front.write_text(json.dumps({
            'version': 1,
            'updated_at': '',
            'entries': [{
                'slot': 1, 'type': 'series', 'series_key': '黑箱子系列',
                'title': '黑箱子系列', 'skus': ['black_box_x2'],
            }],
            'products': [{
                'sku': 'black_box_x2', 'name': '黑箱子 x2', 'category': 'discount',
                'status': 'available', 'usd_price': 1.99, 'base_price_cny': 12,
                'series_key': '黑箱子系列', 'family_label': '黑箱子系列系列',
            }, {
                'sku': 'legacy_intentional', 'name': 'Legacy x1', 'category': 'discount',
                'status': 'available', 'usd_price': 2.99, 'base_price_cny': 18,
                'series_key': 'legacy系列', 'family_label': 'Legacy系列',
            }],
        }, ensure_ascii=False), encoding='utf-8')
        with patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front):
            config = arsenal_catalog.shop_front_config()
        products = {row['sku']: row for row in config['products']}
        assert products['black_box_x2']['series_key'] == '黑箱子'
        assert products['black_box_x2']['family_label'] == '黑箱子系列'
        assert products['legacy_intentional']['series_key'] == 'legacy系列'
        assert products['legacy_intentional']['family_label'] == 'Legacy系列'
        assert config['entries'][0]['series_key'] == '黑箱子'
        assert config['entries'][0]['title'] == '黑箱子系列'
        persisted = json.loads(shop_front.read_text(encoding='utf-8'))
        assert persisted['entries'][0]['series_key'] == '黑箱子'


def _waiting_for_qqma_capture() -> dict[str, object]:
    return {
        'page_type': 'waiting_for_judgment',
        'page_analysis': {
            'judgment_status': 'waiting_for_qqma',
            'page_type_owner': 'qqma',
        },
    }


def test_catalog_retry_suppression_requires_matching_run_identity(tmp_path: Path) -> None:
    with patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path):
        paths = runner.artifact_paths('run-requested')
        paths['status'].parent.mkdir(parents=True, exist_ok=True)
        paths['status'].write_text(json.dumps({
            'run_id': 'run-foreign',
            'terminal': True,
            'status': 'aborted_by_qqma',
        }), encoding='utf-8')
        assert runner.catalog_run_retry_suppressed('run-requested') is False

        paths['status'].write_text(json.dumps({
            'run_id': 'run-requested',
            'terminal': True,
            'status': 'aborted_by_qqma',
        }), encoding='utf-8')
        assert runner.catalog_run_retry_suppressed('run-requested') is True


def test_family_recording_observations_commit_on_declared_final_member_without_wrap() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('family-ledger')
            runner._save_scan_state(paths, {'active_ledger_product': {'purchase_count_text': '2/2'}})
            first = {'title': '成员A', 'price_text': '$1.00', 'contents': [], 'labels': [], 'screenshot_path': 'a.png'}
            second = {**first, 'title': '成员B', 'price_text': '$2.00', 'screenshot_path': 'b.png'}
            record = {}
            collect = lambda member: runner._collect_paged_family_recording(paths, 'family-ledger', record, member)
            assert collect(first)['recording_pending'] is True
            assert collect(first)['status'] == 'family_recording_same_frame'
            assert collect({**first, 'screenshot_path': 'miss.png'})['status'] == 'family_member_unchanged'
            assert len(runner._load_scan_state(paths)['family_traversal']['observed_members']) == 1
            assert collect({**first, 'screenshot_path': 'miss-again.png'})['status'] == 'family_navigation_retry_exhausted'
            record['family_collection_complete'] = True
            assert collect(second) == {'ok': True}
            assert record['family_members'] == [first, second]
            traversal = runner._load_scan_state(paths)['family_traversal']
            assert traversal['completion_member_key'] == recording.family_member_key(second)
            assert traversal['completion_pending_commit'] is True


def test_family_recording_rejects_nonfirst_cycles_and_member_limit() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)):
        paths = runner.artifact_paths('family-limit')
        member = lambda title: {'title': title, 'price_text': '$1.00', 'screenshot_path': title + '.png'}
        for title in ('A', 'B', 'C'):
            assert runner._collect_paged_family_recording(paths, 'family-limit', {}, member(title))['ok']
        repeated_b = {**member('B'), 'screenshot_path': 'new-b.png'}
        assert runner._collect_paged_family_recording(paths, 'family-limit', {}, repeated_b)['status'] == 'family_recording_repeated_member'
        with patch.object(recording, 'MAX_FAMILY_NAVIGATION_COUNT', 3):
            assert runner._collect_paged_family_recording(paths, 'family-limit', {}, member('D'))['status'] == 'family_traversal_limit_exceeded'
        incomplete_record = {}
        assert runner._collect_paged_family_recording(paths, 'family-limit', incomplete_record, {**member('A'), 'screenshot_path': 'back-a.png'})['ok'] is False
        assert 'family_members' not in incomplete_record
        assert runner._load_scan_state(paths)['family_traversal']['unrecorded_member']['title'] == 'D'
        corrected_b = {**member('B'), 'screenshot_path': 'D.png'}
        correction = runner._collect_paged_family_recording(paths, 'family-limit', {}, corrected_b)
        assert correction['status'] == 'family_recording_repeated_member'
        assert correction['required_action'] == 'abort_scan'
        assert 'completion had to be declared on the prior final member' in correction['reason']
        assert 'revisited member as closure proof' in correction['recovery_hint']
        assert 'unrecorded_member' not in runner._load_scan_state(paths)['family_traversal']
        complete_record = {'family_collection_complete': True}
        completed = runner._collect_paged_family_recording(
            paths, 'family-limit', complete_record, {**member('C'), 'screenshot_path': 'C.png'})
        assert completed['ok'] is True
        assert len(complete_record['family_members']) == 3


def test_mixed_currency_paged_family_counts_non_usd_visited_page_without_recording_it() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)):
        paths = runner.artifact_paths('mixed-family')
        runner._save_scan_state(paths, {
            'pre_record_family_frame_digests': ['gold-sibling', 'usd-first'],
        })
        first = {
            'title': '强力组合', 'price_text': '$34.99', 'screenshot_path': 'first.png',
            '_frame_digest': 'usd-first',
        }
        payload = {'family_collection_complete': True}
        assert runner._collect_paged_family_recording(paths, 'mixed-family', payload, first) == {'ok': True}
        assert payload['family_members'] == [first]


def test_pre_record_family_navigation_counts_gold_page_without_catalog_member() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp) / 'artifacts'):
        paths = runner.artifact_paths('mixed-family-navigation')
        gold = paths['store_scans'] / 'gold.png'
        usd = paths['store_scans'] / 'usd.png'
        gold.parent.mkdir(parents=True, exist_ok=True)
        gold.write_bytes(b'gold-member')
        usd.write_bytes(b'usd-member')
        runner._save_scan_state(paths, {
            'active_ledger_product': {'purchase_count_text': '1/2'},
        })
        state = runner._load_scan_state(paths)
        runner._note_family_navigation_frame(state, {'screenshot_path': str(gold)})
        runner._note_family_navigation_frame(state, {'screenshot_path': str(usd)})
        runner._save_scan_state(paths, state)
        first = {
            'title': 'M60 Rocketeer', 'price_text': '$34.99',
            'screenshot_path': str(usd), '_frame_digest': runner._screenshot_digest(usd),
        }
        payload = {'family_collection_complete': True}
        assert runner._collect_paged_family_recording(
            paths, 'mixed-family-navigation', payload, first) == {'ok': True}
        assert [member['title'] for member in payload['family_members']] == ['M60 Rocketeer']


def test_waiting_capture_initial_shop_entry_has_no_current_category() -> None:
    resolved = runner._resolve_catalog_semantics(
        'coordinate_click', {'action': 'coordinate_click', 'grid_cell': 'R02C24'}, {},
        _waiting_for_qqma_capture(),
    )
    assert resolved['target_type'] == 'shop_entry'


def test_waiting_capture_after_hot_completion_switches_to_discount() -> None:
    state = {'current_category': 'hot', 'completed_categories': ['activity_offer', 'hot']}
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
        {'completed_categories': ['activity_offer', 'hot']},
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
            assert 'frontend_category' not in product
            assert product['ingame_shop_category_hint'] == 'push'
            assert product['show_in_shop_front'] is True
            entries = arsenal_catalog.shop_front_entries()
            assert entries[0]['type'] == 'product'
            assert entries[0]['sku'] == 'wotb_auto_push_注意_超级优惠_usd'
            menu = ironblood_arsenal._shop_front_menu('test-user')
            assert '--推送--' in menu
            assert '注意：超级优惠！' in menu
            assert '--推送--' not in ironblood_arsenal._shop_front_menu('test-user').split('--推送--', 1)[1]


def test_verified_shop_record_promotes_same_offer_out_of_provisional_push() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [
    {"sku": "wotb_auto_push_丰厚优惠_usd", "name": "丰厚优惠", "category": "push", "status": "available", "usd_price": 5.99, "base_price_cny": 33, "expires_at": "2026-10-16T21:12:45+00:00"}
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
            common = {
                'run_id': 'run-push-promotion',
                'product_title': '丰厚优惠',
                'labels': [],
                'contents': ['I级黑箱子 x5'],
                'price_text': '$5.99',
                'is_family_product': False,
                'remaining_delist_time': '6天9时',
            }
            assert recording.record_product({**common, 'source_category': 'push'})['ok'] is True
            assert recording.record_product({**common, 'source_category': 'hot'})['ok'] is True

            result = recording.apply_recorded_run(
                'run-push-promotion', scanned_categories=['hot'])

            products = arsenal_catalog.shop_front_config()['products']
            assert result['reclassified_push_skus'] == ['wotb_auto_push_丰厚优惠_usd']
            assert [item['category'] for item in products if item['name'] == '丰厚优惠'] == ['hot']
            promoted, = [item for item in products if item['name'] == '丰厚优惠']
            assert promoted['sku'] == 'wotb_auto_hot_丰厚优惠_usd'
            assert promoted['remaining_delist_time'] == '6天9时'
            assert promoted['expires_at'] != '2026-10-16T21:12:45+00:00'


def test_catalog_update_target_categories_keep_push_as_pre_shop_popup_only() -> None:
    assert runner.TARGET_CATEGORIES == ('activity_offer', 'hot', 'discount', 'tank', 'container')
    assert runner.TARGET_CATEGORY_LABELS == ('活动优惠', '当红爆款', '优惠', '坦克', '集装箱')

    dispatch = runner.build_dispatch(
        run_id='arsenal-catalog-update-test',
        email='test@example.com',
        password='dummy-password',
    )
    assert dispatch['catalog_update']['target_categories'] == ['activity_offer', 'hot', 'discount', 'tank', 'container']
    assert dispatch['catalog_update']['target_category_labels'] == ['活动优惠', '当红爆款', '优惠', '坦克', '集装箱']


def test_successful_catalog_run_dedupe_uses_post_schedule_start_window(tmp_path: Path) -> None:
    with patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path):
        for run_id in (
            'arsenal-catalog-update-20260726T211000Z',  # 05:10 Beijing
            'arsenal-catalog-update-20260727T071100Z',  # 15:11 Beijing
        ):
            paths = runner.artifact_paths(run_id)
            runner._write_json(paths['final_apply'], {'ok': True, 'run_id': run_id})
            runner._write_json(paths['status'], {
                'ok': True, 'terminal': True, 'action': 'logout_account', 'run_id': run_id,
            })

        assert runner.successful_catalog_run_for_beijing_date('2026-07-27') == (
            'arsenal-catalog-update-20260727T071100Z')
        assert runner.successful_catalog_run_for_beijing_date(
            '2026-07-27', not_before_hour=15, not_before_minute=10) == (
                'arsenal-catalog-update-20260727T071100Z')
        assert runner.successful_catalog_run_for_beijing_date(
            '2026-07-27', not_before_hour=15, not_before_minute=12) == ''


def test_pre_shop_push_recording_needs_no_entry_binding() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)):
        paths = runner.artifact_paths('popup-frame')
        grid = _prime_current_grid(paths)
        current = runner._load_current_page_fact(paths)
        grid_payload = json.loads(grid.read_text(encoding='utf-8'))
        grid_payload['source_image'] = current['screenshot_path']
        runner._write_json(grid, grid_payload)
        current['page_type'] = 'waiting_for_judgment'
        current['visual_grid'] = {'ok': True, 'grid_json': str(grid)}
        runner._write_json(paths['page_fact'], current)
        facts = {'product_title': '新边界', 'price_text': '$9.99',
                 'is_family_product': False, 'remaining_delist_time': '',
                 'reason': 'one USD popup offer visible'}
        facts['layout_evidence'] = _recording_layout(facts)

        rejected = runner.validate_recording_product_against_current_detail('popup-frame', dict(facts))
        assert rejected['ok'] is False
        assert rejected['reason'] == 'recording_product_requires_model_declared_product_page'

        payload = {**facts, 'page_type': 'push_product_page'}
        result = runner.validate_recording_product_against_current_detail('popup-frame', payload)
        assert result['ok'] is True, result
        assert payload['source_category'] == 'push'
        assert payload['detail_screenshot_path'] == current['screenshot_path']
        assert runner._load_scan_state(paths) == {}
        assert not paths['last_product_detail_capture'].exists()


def test_shop_recording_does_not_require_card_to_detail_binding() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)):
        paths = runner.artifact_paths('shop-frame')
        _prime_current_grid(paths)
        runner._save_scan_state(paths, _verified_category_state('activity_offer'))
        payload = {'product_title': '新边界', 'price_text': '$9.99',
                   'is_family_product': False, 'remaining_delist_time': '', 'reason': 'one USD offer visible',
                   'page_type': 'product_detail_page'}
        payload['layout_evidence'] = _recording_layout(payload)
        result = runner.validate_recording_product_against_current_detail('shop-frame', payload)
        assert result['ok'] is True, result
        assert payload['source_category'] == 'activity_offer'
        assert not paths['last_product_detail_capture'].exists()


def test_native_recording_persists_without_prior_card_binding(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.native_owner import desktop

    monkeypatch.setattr(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts')
    monkeypatch.setattr(recording, 'RUNS_ROOT', tmp_path / 'records')
    monkeypatch.setattr(arsenal_catalog, 'SHOP_FRONT_PATH', tmp_path / 'shop_front.json')
    monkeypatch.setattr(desktop, 'active_run_id', lambda: 'direct-run')
    paths = runner.artifact_paths('direct-run')
    _prime_current_grid(paths)
    state = _verified_category_state('hot')
    state['active_ledger_product'] = {'source_category': 'hot', 'declared_product_title': '旧卡片',
                                      'declared_price_text': '$9.99'}
    runner._save_scan_state(paths, state)
    result = desktop.run_catalog_native_action({
        '_native_task_id': 'direct-run', '_native_business_id': 'direct-run',
        '_native_run_id': 'direct-run', 'action': 'recording_product',
        'page_type': 'product_detail_page', 'product_title': '直接录入礼包',
        'price_text': '$1.99', 'contents': ['金币 500'], 'labels': [],
        'remaining_delist_time': '', 'source_category': 'hot',
        'recording_structure': 'single_product',
        'layout_evidence': {'visible_usd_options': [{'title': '直接录入礼包', 'price_text': '$1.99'}],
                            'visible_family_controls': []},
        'reason': '详情页可见标题和美元价格',
    })
    assert result['recorded'] is True, result
    records = json.loads(recording._record_path('direct-run').read_text(encoding='utf-8'))['records']
    assert [(r['product_title'], r['price_text'], r['source_category']) for r in records] == [
        ('直接录入礼包', '$1.99', 'hot')]
    assert result['status'] == 'product_recorded'
    assert 'active_ledger_product' not in runner._load_scan_state(paths)
    assert not paths['last_product_detail_capture'].exists()


def test_category_contract_forbids_clicks_below_other_headings() -> None:
    contract = runner.CATALOG_CATEGORY_PROGRESS_CONTRACT
    assert 'Until the current category is complete' in contract
    assert 'never click any area below a different central category heading' in contract
    assert 'cards, controls, and blank space' in contract
    prompt, _ = runner.dispatch_message({'run_id': 'contract-test'}, {})
    assert contract in prompt


def test_popup_close_contract_prefers_verified_r01c01() -> None:
    contract = runner.CATALOG_POPUP_CONTRACT
    assert 'first inspect R01C01' in contract
    assert 'only if its actual click point is inside that X' in contract
    assert 'R01C01:4' in contract
    assert 'locate the X in its actual cell on the newest grid' in contract
    assert 'never repeat a failed point' in contract
    prompt, _ = runner.dispatch_message({'run_id': 'popup-contract-test'}, {})
    assert contract in prompt


def test_timed_popup_contract_and_native_recording_to_push(tmp_path, monkeypatch) -> None:
    from alyx_interaction_runtime.native_owner import desktop

    prompt, _ = runner.dispatch_message({'run_id': 'timed-popup'}, {})
    for phrase in ('23时59分', 'page_type=push_product_page', 'source_category=push',
                   'remaining_delist_time', '录入成功后再关闭弹窗'):
        assert phrase in runner.CATALOG_POPUP_CONTRACT
        assert phrase in prompt
    monkeypatch.setattr(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts')
    monkeypatch.setattr(recording, 'RUNS_ROOT', tmp_path / 'records')
    monkeypatch.setattr(arsenal_catalog, 'SHOP_FRONT_PATH', tmp_path / 'shop_front.json')
    monkeypatch.setattr(desktop, 'active_run_id', lambda: 'timed-popup')
    paths = runner.artifact_paths('timed-popup')
    _prime_current_grid(paths)
    runner._save_scan_state(paths, _verified_category_state('hot'))
    result = desktop.run_catalog_native_action({
        '_native_task_id': 'timed-popup', '_native_business_id': 'timed-popup',
        '_native_run_id': 'timed-popup', 'action': 'recording_product',
        'page_type': 'push_product_page', 'product_title': '限时礼包',
        'price_text': '$1.99', 'contents': ['金币 1500'], 'labels': [],
        'remaining_delist_time': '23时59分', 'source_category': 'push',
        'recording_structure': 'single_product',
        'layout_evidence': {'visible_usd_options': [{'title': '限时礼包', 'price_text': '$1.99'}],
                            'visible_family_controls': []},
        'reason': '限时弹窗显示美元价格和倒计时',
    })
    assert result['recorded'] is True, result
    row = json.loads(recording._record_path('timed-popup').read_text(encoding='utf-8'))['records'][0]
    assert (row['source_category'], row['remaining_delist_time']) == ('push', '23时59分')


@pytest.mark.parametrize('state', [
    {'completed_categories': ['activity_offer']},
    {'current_category': 'discount', 'completed_categories': ['activity_offer']},
    {'current_category': 'hot', 'completed_categories': ['activity_offer', 'hot']},
])
def test_shop_recording_requires_acquired_first_unfinished_category(tmp_path, monkeypatch, state) -> None:
    monkeypatch.setattr(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts')
    paths = runner.artifact_paths('category-record-gate')
    runner._save_scan_state(paths, state)
    payload = {'page_type': 'product_detail_page', 'source_category': 'discount',
               'product_title': '测试商品', 'price_text': '$1.99', 'remaining_delist_time': '',
               'recording_structure': 'single_product'}
    result = runner.validate_recording_product_against_current_detail('category-record-gate', payload)
    assert result['reason'] == 'recording_requires_current_unfinished_category'


def test_shop_recording_rejects_other_category_without_detail_binding(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts')
    paths = runner.artifact_paths('category-mismatch')
    runner._save_scan_state(paths, _verified_category_state('hot'))
    payload = {'page_type': 'product_detail_page', 'source_category': 'discount',
               'product_title': '测试商品', 'price_text': '$1.99', 'remaining_delist_time': '',
               'recording_structure': 'single_product'}
    assert runner.validate_recording_product_against_current_detail('category-mismatch', payload)['reason'] == 'recording_category_must_match_current_category'


def test_unfinished_category_blocks_next_rail_and_unacquired_completion(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts')
    monkeypatch.setattr(runner, '_run_windows_store_page_action', lambda *_: pytest.fail('must not click next category'))
    paths = runner.artifact_paths('category-switch-gate')
    _prime_current_grid(paths)
    runner._save_scan_state(paths, _verified_category_state('hot'))
    result = _run_catalog_action('coordinate_click', {
        'run_id': 'category-switch-gate', 'page_type': 'shop_page', 'grid_cell': 'R04C02',
        'reason': '点击优惠栏目',
    })
    assert result['executed'] is False
    assert result['first_unsettled_category'] == 'hot'
    runner._save_scan_state(paths, {'completed_categories': ['activity_offer'], 'current_category': 'discount'})
    result = _run_catalog_action('category_complete', {
        'run_id': 'category-switch-gate', 'source_category': 'hot',
        'boundary_status': 'bottom', 'reason': '尝试完成当红爆款',
    })
    assert result['status'] == 'category_complete_requires_current_category'
    assert runner._load_scan_state(paths)['completed_categories'] == ['activity_offer']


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
                assert recorded['source_category'] == 'push'

                result = recording.apply_recorded_run(
                    f'run-push-alias-{source_category}',
                    scanned_categories=['hot', 'discount', 'tank', 'container'],
                )

                assert result['added_skus'] == ['wotb_auto_push_注意_超级优惠_usd']
                product = arsenal_catalog.shop_front_config()['products'][0]
                assert product['category'] == 'push'
                assert 'frontend_category' not in product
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


def test_apply_recorded_run_retains_scanned_products_not_seen_in_update_for_review() -> None:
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
            assert result['removed_skus'] == []
            assert result['retained_unobserved_skus'] == ['old_discount']
            assert result['added_skus'] == ['wotb_auto_discount_新优惠礼包_usd']
            products = arsenal_catalog.shop_front_config()['products']
            assert {item['sku'] for item in products} == {'old_discount', 'keep_gold', 'wotb_auto_discount_新优惠礼包_usd'}
            assert arsenal_catalog.shop_front_config()['last_recording_product_run']['retained_unobserved_skus'] == ['old_discount']
            added = next(item for item in products if item['sku'] == 'wotb_auto_discount_新优惠礼包_usd')
            assert added['contents'] == ['500金币', '1天高级账号']


def test_apply_recorded_run_empty_scanned_category_retains_missing_products_for_review() -> None:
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
            assert result['retained_unobserved_skus'] == ['old_container']
            products = arsenal_catalog.shop_front_config()['products']
            assert {item['sku'] for item in products} == {'old_container', 'keep_tank'}


def test_fresh_delist_timer_replaces_expired_at_in_merged_row() -> None:
    merged = recording._merge_existing_delist_timer(
        {'sku': 'sku-1', 'expired_at': 'old', 'expires_at': 'old'},
        {'sku': 'sku-1', 'remaining_delist_time': '1天2时30分', 'expires_at': '2030-01-02T02:30:00+08:00'},
    )
    assert merged['remaining_delist_time'] == '1天2时30分'
    assert merged['expires_at'] == '2030-01-02T02:30:00+08:00'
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


def test_passive_ocr_timer_updates_exact_existing_family_without_establishing_presence() -> None:
    # Keep the timer safely in the future so catalog availability filtering
    # cannot make this focused overlay test depend on the wall clock.
    observed = datetime(2036, 10, 11, 23, 16, tzinfo=ZoneInfo('Asia/Shanghai'))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(json.dumps({
            'version': 1, 'updated_at': '', 'entries': [
                {'slot': 1, 'type': 'series', 'series_key': 'strv-k',
                 'title': 'Strv K集装箱', 'skus': ['strv-x1', 'strv-x3']},
                {'slot': 2, 'type': 'product', 'sku': 'other', 'title': '其他礼包'},
            ], 'products': [
                {'sku': 'strv-x1', 'name': 'Strv K集装箱 x1', 'category': 'discount',
                 'status': 'available', 'usd_price': .99, 'series_key': 'strv-k'},
                {'sku': 'strv-x3', 'name': 'Strv K集装箱 x3', 'category': 'discount',
                 'status': 'available', 'usd_price': 2.99, 'series_key': 'strv-k'},
                {'sku': 'other', 'name': '其他礼包', 'category': 'discount',
                 'status': 'available', 'usd_price': .99},
            ],
        }, ensure_ascii=False), encoding='utf-8')
        with (
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
            patch.object(recording, 'beijing_now', return_value=observed),
        ):
            result = recording.apply_recorded_run(
                'passive-timer-family', scanned_categories=['discount'],
                observed_existing_skus=['strv-x1', 'strv-x3', 'other'],
                passive_delist_observations=[{
                    'source': 'backend_ocr_ledger', 'source_category': 'discount',
                    'product_title': 'Strv K集装箱 x1', 'price_text': '$0.99',
                    'remaining_delist_time': '9时', 'observed_at': observed.isoformat(),
                }],
            )
            assert result['passive_delist_updated_skus'] == ['strv-x1', 'strv-x3']
            products = {item['sku']: item for item in arsenal_catalog.shop_front_config()['products']}
            expected = (observed + timedelta(hours=9)).isoformat()
            assert products['strv-x1']['remaining_delist_time'] == '9时'
            assert products['strv-x1']['expires_at'] == expected
            assert products['strv-x3']['remaining_delist_time'] == '9时'
            assert products['strv-x3']['expires_at'] == expected
            assert 'remaining_delist_time' not in products['other']
            assert 'expires_at' not in products['other']


def test_recording_requires_string_remaining_delist_time_but_allows_empty() -> None:
    base = {
        'run_id': 'remaining-required', 'product_title': '限时礼包', 'price_text': '$5.99',
        'is_family_product': False, 'source_category': 'discount',
    }
    assert recording.validate_record(base)[1] == 'remaining_delist_time_required'
    assert recording.validate_record({**base, 'remaining_delist_time': 5})[1] == 'remaining_delist_time_must_be_string'
    record, reason = recording.validate_record({**base, 'remaining_delist_time': ''})
    assert reason == ''
    assert record and record['remaining_delist_time'] == ''

    family = {
        'run_id': 'family-remaining-required', 'product_title': '限时礼包 x1',
        'family_title': '限时礼包系列', 'family_base_title': '限时礼包', 'price_text': '',
        'is_family_product': True, 'family_display_mode': 'all_visible', 'remaining_delist_time': '',
        'source_category': 'discount', 'family_members': [
            {'title': '限时礼包 x1', 'price_text': '$5.99'},
            {'title': '限时礼包 x5', 'price_text': '$9.99', 'remaining_delist_time': ''},
        ],
    }
    assert recording.validate_record(family)[1] == 'family_member_remaining_delist_time_required'
    family['family_members'][0]['remaining_delist_time'] = 5
    assert recording.validate_record(family)[1] == 'family_member_remaining_delist_time_must_be_string'
    family['family_members'][0]['remaining_delist_time'] = ''
    assert recording.validate_record(family)[1] == ''


def test_family_member_deadlines_anchor_to_each_recorded_observation_and_replay() -> None:
    first = datetime(2026, 10, 4, 10, 0, tzinfo=ZoneInfo('Asia/Shanghai'))
    second = datetime(2026, 10, 5, 10, 0, tzinfo=ZoneInfo('Asia/Shanghai'))
    payload = {
        'run_id': 'family-anchored-expiry', 'product_title': '限时系列', 'price_text': '',
        'is_family_product': True, 'family_display_mode': 'paged_next', 'remaining_delist_time': '',
        'source_category': 'discount',
        'family_members': [
            {'title': '限时礼包 x1', 'price_text': '$5.99', 'remaining_delist_time': '1天',
             'recorded_at': first.astimezone(ZoneInfo('UTC')).isoformat(timespec='seconds')},
            {'title': '限时礼包 x5', 'price_text': '$9.99', 'remaining_delist_time': '2天',
             'recorded_at': second.astimezone(ZoneInfo('UTC')).isoformat(timespec='seconds')},
        ],
    }
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text('{"version":1,"updated_at":"","products":[],"entries":[]}\n', encoding='utf-8')
        with (
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
            patch.object(recording, 'beijing_now', lambda: datetime(2026, 11, 1, tzinfo=ZoneInfo('Asia/Shanghai'))),
        ):
            assert recording.record_product(payload)['ok']
            saved = json.loads(recording._record_path('family-anchored-expiry').read_text(encoding='utf-8'))['records'][0]
            members = saved['family_members']
            assert members[0]['expires_at'] == (first + timedelta(days=1)).isoformat()
            assert members[1]['expires_at'] == (second + timedelta(days=2)).isoformat()
            assert recording.apply_recorded_run('family-anchored-expiry', scanned_categories=['discount'])['ok']
            expires_before = {row['name']: row['expires_at'] for row in arsenal_catalog.shop_front_config()['products']}
            assert recording.apply_recorded_run('family-anchored-expiry', scanned_categories=['discount'])['ok']
            assert {row['name']: row['expires_at'] for row in arsenal_catalog.shop_front_config()['products']} == expires_before


def test_family_member_unknown_timer_never_inherits_parent_deadline() -> None:
    observed = datetime(2026, 10, 4, 10, 0, tzinfo=ZoneInfo('Asia/Shanghai'))
    for mode in ('all_visible', 'paged_next'):
        for unknown_timer in ('', '未显示'):
            payload = {
                'run_id': 'family-unknown-expiry',
                'product_title': '限时礼包 未知期限档位' if mode == 'all_visible' else '限时系列',
                'price_text': '', 'source_category': 'discount',
                'is_family_product': True, 'family_display_mode': mode,
                'remaining_delist_time': '2天',
                'family_members': [
                    {'title': '限时礼包 未知期限档位' if mode == 'all_visible' else '未知期限档位', 'price_text': '$5.99',
                     'remaining_delist_time': unknown_timer},
                    {'title': '限时礼包 已知期限档位' if mode == 'all_visible' else '已知期限档位', 'price_text': '$9.99',
                     'remaining_delist_time': '1天'},
                ],
            }
            if mode == 'all_visible':
                payload.update(family_title='限时礼包系列', family_base_title='限时礼包')
            with patch.object(recording, 'beijing_now', return_value=observed):
                record, error = recording.validate_record(payload)
            assert not error, error
            assert record['expires_at'] == (observed + timedelta(days=2)).isoformat()
            assert record['family_members'][0]['expires_at'] == ''
            with patch.object(recording, 'beijing_now', return_value=observed + timedelta(days=10)):
                for _ in range(2):
                    rows = recording._products_from_record(record)
                    assert rows[0]['remaining_delist_time'] == unknown_timer
                    assert 'expires_at' not in rows[0]
                    assert rows[1]['expires_at'] == (observed + timedelta(days=1)).isoformat()


def test_known_skip_preserves_future_timer_but_clears_stale_timer_on_positive_observation() -> None:
    now = datetime(2026, 10, 4, 10, 0, tzinfo=ZoneInfo('Asia/Shanghai'))
    future = (now + timedelta(days=1)).isoformat()
    stale = (now - timedelta(seconds=1)).isoformat()
    future_row = recording._refresh_observed_existing_product(
        {'sku': 'future', 'status': 'available', 'expires_at': future, 'remaining_delist_time': '1天'},
        now_iso=now.isoformat(),
    )
    assert future_row['expires_at'] == future
    assert future_row['remaining_delist_time'] == '1天'
    stale_row = recording._refresh_observed_existing_product(
        {'sku': 'stale', 'status': 'available', 'expires_at': stale, 'remaining_delist_time': '已过期'},
        now_iso=now.isoformat(),
    )
    assert 'expires_at' not in stale_row
    assert stale_row['remaining_delist_time'] == ''


def test_legacy_persisted_records_without_the_new_required_field_stay_readable() -> None:
    rows = recording._products_from_record({
        'product_title': '旧记录礼包', 'source_category': 'discount', 'price_text': '$5.99',
        'source_price_currency': 'USD', 'usd_price': 5.99,
        'remaining_delist_time': '1天',
    })
    assert len(rows) == 1
    assert rows[0]['remaining_delist_time'] == '1天'
    assert 'expires_at' not in rows[0]


def test_malformed_legacy_recorded_at_never_creates_or_extends_expiry_on_replay() -> None:
    ordinary = {
        'product_title': '损坏锚点礼包', 'source_category': 'discount', 'price_text': '$5.99',
        'source_price_currency': 'USD', 'usd_price': 5.99,
        'remaining_delist_time': '1天', 'recorded_at': 'not-an-iso-timestamp',
    }
    family = {
        'product_title': '损坏锚点系列', 'source_category': 'discount', 'price_text': '',
        'is_family_product': True, 'family_display_mode': 'paged_next',
        'remaining_delist_time': '', 'recorded_at': 'also-not-an-iso-timestamp',
        'family_members': [{
            'title': '损坏锚点礼包 x1', 'price_text': '$5.99',
            'remaining_delist_time': '1天', 'recorded_at': 'still-not-an-iso-timestamp',
        }],
    }
    for record in (ordinary, family):
        first = recording._products_from_record(record)
        replay = recording._products_from_record(record)
        assert len(first) == len(replay) == 1
        assert 'expires_at' not in first[0]
        assert 'expires_at' not in replay[0]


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
            assert result['updated_skus'] == ['placeholder_existing', 'manual_existing']
            assert result['notification_skus'] == []
            assert result['filtered_existing_skus'] == []
            assert result['filtered_existing_keys'] == []
            by_sku = {item['sku']: item for item in arsenal_catalog.shop_front_config()['products']}
            assert by_sku['placeholder_existing']['contents'] == []
            assert by_sku['manual_existing']['contents'] == ['解锁主要行动奖励，包含金币、高级账号、收藏战车、头像、涂装及主题资料背景']


def test_apply_refreshes_same_price_details_without_timer_but_keeps_observation_only_contents() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        fresh = [
            ('hot', '优选礼包', 2.99, ['赛季坦克集装箱 x2', '万花筒集装箱 x2', '金币 800']),
            ('hot', '独家特供', 1.99, ['I级黑箱子 x2', '重拳集装箱 x1']),
            ('hot', '必备礼包', 0.99, ['“全收集！”集装箱 x2', '金币 200']),
            ('discount', '普通礼包', 7.99, ['金币 2200']),
        ]
        previous_contents = [
            ['派对集装箱 x2', '超级惊喜集装箱 x1'],
            ['高级账号 5天', '金币 1000', 'x5经验 x5', '普通银币强化器 x5'],
            ['I级黑箱子 x2', '金币 200'],
            ['金币 1000'],
        ]
        products = [
            {'sku': f'existing_{index}', 'name': title, 'category': category,
             'status': 'available', 'usd_price': price, 'base_price_cny': 20,
             'contents': previous_contents[index], 'image_paths': ['/existing-detail.png']}
            for index, (category, title, price, _) in enumerate(fresh)
        ]
        products.append({'sku': 'observed_only', 'name': '已知礼包', 'category': 'discount',
                         'status': 'available', 'usd_price': 8.99, 'base_price_cny': 50,
                         'contents': ['仅观察，不替换详情']})
        shop_front.write_text(json.dumps({'version': 1, 'products': products, 'entries': []}), encoding='utf-8')
        with (
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
        ):
            for category, title, price, contents in fresh:
                assert recording.record_product({
                    'run_id': 'run-fresh-details', 'product_title': title,
                    'source_category': category, 'price_text': f'${price:.2f}',
                    'contents': contents, 'is_family_product': False,
                    'labels': [], 'remaining_delist_time': '',
                })['ok'] is True
            result = recording.apply_recorded_run(
                'run-fresh-details', scanned_categories=['hot', 'discount'],
                observed_existing_skus=['observed_only'],
            )
            assert set(result['updated_skus']) == {f'existing_{index}' for index in range(4)}
            assert result['added_skus'] == result['removed_skus'] == result['filtered_existing_skus'] == []
            assert set(result['relaunched_skus']) == {f'existing_{index}' for index in range(4)}
            assert set(result['notification_skus']) == {f'existing_{index}' for index in range(4)}
            by_sku = {row['sku']: row for row in arsenal_catalog.shop_front_config()['products']}
            assert len(by_sku) == 5
            for index, (_, _, _, contents) in enumerate(fresh):
                assert by_sku[f'existing_{index}']['contents'] == contents
                assert by_sku[f'existing_{index}']['image_paths'] == ['/existing-detail.png']
            assert by_sku['observed_only']['contents'] == ['仅观察，不替换详情']


def test_apply_does_not_notify_for_content_order_whitespace_or_metadata_only_refresh() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(json.dumps({
            'version': 1,
            'products': [{
                'sku': 'existing_bundle', 'name': '优选礼包', 'category': 'hot',
                'status': 'available', 'usd_price': 2.99, 'base_price_cny': 18,
                'contents': ['金币 800', '赛季坦克集装箱 x2'],
                'remaining_delist_time': '2天', 'image_paths': ['/old.png'],
            }],
            'entries': [],
        }, ensure_ascii=False), encoding='utf-8')
        with (
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
        ):
            assert recording.record_product({
                'run_id': 'run-metadata-only', 'product_title': '优选礼包',
                'source_category': 'hot', 'price_text': '$2.99',
                'contents': [' 赛季坦克集装箱   x2 ', '金币 800'],
                'is_family_product': False, 'labels': ['剩余1'],
                'remaining_delist_time': '1天',
            })['ok'] is True

            result = recording.apply_recorded_run('run-metadata-only', scanned_categories=['hot'])

            assert result['updated_skus'] == ['existing_bundle']
            assert result['relaunched_skus'] == []
            assert result['notification_skus'] == []


def test_launch_notice_transport_consumes_canonical_notification_skus() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        captured: dict[str, object] = {}

        def fake_groups(skus: list[str]) -> list[dict[str, object]]:
            captured['skus'] = skus
            return [{'title': '优选礼包'}]

        def fake_preview(**kwargs):
            captured['preview'] = kwargs
            return {'ok': True, 'sent': False, 'pending_approval': True}

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(arsenal_catalog, 'launch_notice_groups_for_skus', fake_groups),
            patch.object(arsenal_catalog, 'format_launch_notice', lambda groups, include_media=True: 'NOTICE'),
            patch.object(runner, 'prepare_preview', fake_preview),
        ):
            paths = runner.artifact_paths('run-content-rotation')
            result = runner._publish_launch_notice_if_needed(paths, 'run-content-rotation', {
                'ok': True,
                'added_skus': [],
                'updated_skus': ['existing_bundle', 'metadata_only'],
                'relaunched_skus': ['existing_bundle'],
                'notification_skus': ['existing_bundle'],
            })

            assert captured['skus'] == ['existing_bundle']
            assert captured['preview']['added_skus'] == ['existing_bundle']
            assert result['notification_skus'] == ['existing_bundle']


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
            assert result['removed_skus'] == []
            assert result['retained_unobserved_skus'] == ['stale_discount']
            products = arsenal_catalog.shop_front_config()['products']
            assert {item['sku'] for item in products} == {'old_discount', 'stale_discount'}
            assert 'expires_at' not in products[0]
            assert 'expired_at' not in products[0]
            assert 'remaining_delist_time' not in products[0]


def test_apply_recorded_run_keeps_repeated_absence_on_same_beijing_date() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [
    {"sku": "stale_discount", "name": "待复核优惠", "category": "discount", "status": "available", "usd_price": 1.99, "base_price_cny": 12}
  ],
  "entries": [{"slot": 1, "type": "product", "sku": "stale_discount"}],
  "last_recording_product_run": {
    "run_id": "run-first",
    "applied_at": "2026-10-05T15:20:00+08:00",
    "scan_date": "2026-10-05",
    "retained_unobserved_skus": ["stale_discount"]
  }
}
''',
            encoding='utf-8',
        )
        with (
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
            patch.object(recording, 'beijing_iso', lambda: '2026-10-05T18:00:00+08:00'),
        ):
            result = recording.apply_recorded_run('run-same-day', scanned_categories=['discount'])
            assert result['removed_skus'] == []
            assert result['retained_unobserved_skus'] == ['stale_discount']
            assert arsenal_catalog.get_product('stale_discount') is not None


def test_apply_recorded_run_auto_delists_repeated_absence_on_later_beijing_date() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(
            '''{
  "version": 1,
  "updated_at": "",
  "products": [
    {"sku": "stale_discount", "name": "确认下架优惠", "category": "discount", "status": "available", "usd_price": 1.99, "base_price_cny": 12},
    {"sku": "live_discount", "name": "仍在售优惠", "category": "discount", "status": "available", "usd_price": 2.99, "base_price_cny": 18}
  ],
  "entries": [
    {"slot": 1, "type": "product", "sku": "stale_discount"},
    {"slot": 2, "type": "product", "sku": "live_discount"}
  ],
  "last_recording_product_run": {
    "run_id": "run-first",
    "applied_at": "2026-10-05T15:20:00+08:00",
    "scan_date": "2026-10-05",
    "retained_unobserved_skus": ["stale_discount"]
  }
}
''',
            encoding='utf-8',
        )
        with (
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
            patch.object(recording, 'beijing_iso', lambda: '2026-10-06T15:20:00+08:00'),
        ):
            result = recording.apply_recorded_run(
                'run-next-date',
                scanned_categories=['discount'],
                observed_existing_skus=['live_discount'],
            )
            assert result['removed_skus'] == ['stale_discount']
            assert result['retained_unobserved_skus'] == []
            assert arsenal_catalog.get_product('stale_discount') is None
            assert arsenal_catalog.get_product('live_discount') is not None
            entries = arsenal_catalog.shop_front_config()['entries']
            assert all(str(item.get('sku') or '') != 'stale_discount' for item in entries)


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
            assert product['remaining_delist_time'] == ''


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
            assert result['removed_skus'] == []
            assert result['retained_unobserved_skus'] == ['stale_tank']
            products = arsenal_catalog.shop_front_config()['products']
            assert {item['sku'] for item in products} == {'latest_x1', 'latest_x5', 'latest_x20', 'stale_tank'}
            assert all('expires_at' not in item and 'expired_at' not in item for item in products)
            assert all(item.get('remaining_delist_time') == '' for item in products if item['sku'].startswith('latest_'))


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
            assert result['updated_skus'] == ['kame_x1_existing']
            assert result['filtered_existing_skus'] == []
            assert result['added_skus'] == ['wotb_auto_discount_kame高级集装箱_x3_usd']
            products = arsenal_catalog.shop_front_config()['products']
            by_name = {item['name']: item for item in products}
            assert by_name['Kame高级集装箱 x1']['sku'] == 'kame_x1_existing'
            assert by_name['Kame高级集装箱 x3']['series_key'] == 'kame高级集装箱'
            for name in ('Kame高级集装箱 x1', 'Kame高级集装箱 x3'):
                assert by_name[name]['category'] == 'discount'
                assert by_name[name]['ingame_shop_category_hint'] == 'discount'
                assert by_name[name]['shop_category_candidates'] == ['discount']
                assert 'frontend_category' not in by_name[name]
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
            assert result['updated_skus'] == ['existing_121b']
            assert result['filtered_existing_skus'] == []
            products = arsenal_catalog.shop_front_config()['products']
            assert [item['sku'] for item in products] == ['existing_121b']
            assert products[0]['category'] == 'tank'
            assert products[0]['ingame_shop_category_hint'] == 'tank'
            assert products[0]['contents'] == ['121B', '附件 x1']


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
            assert products[0]['category'] == 'tank'
            assert products[0]['ingame_shop_category_hint'] == 'tank'
            assert products[0]['shop_category_candidates'] == ['tank']


def test_catalog_update_logout_requires_completed_categories_before_apply() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        paths = runner.artifact_paths('arsenal-catalog-update-test')
        fake_paths = dict(paths)
        fake_paths['task_root'] = root
        fake_paths['scan_state'] = root / 'scan_state.json'
        with patch.object(recording, 'RUNS_ROOT', root / 'runs'):
            runner._save_scan_state(fake_paths, {'completed_categories': ['activity_offer', 'hot', 'discount', 'tank']})
            assert runner._completion_ready({'completed_categories': ['activity_offer', 'hot', 'discount', 'tank']}, fake_paths) is False
            assert runner._completion_blocker(fake_paths, run_id='run-1') == 'scan_incomplete'
            runner._save_scan_state(fake_paths, {'completed_categories': ['activity_offer', 'hot', 'discount', 'tank', 'container']})
            assert runner._completion_ready({'completed_categories': ['activity_offer', 'hot', 'discount', 'tank', 'container']}, fake_paths, run_id='run-1') is False
            assert runner._completion_blocker(fake_paths, run_id='run-1') == 'no_recorded_products'


def test_catalog_update_logout_allows_completed_category_without_usd_product() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        paths = runner.artifact_paths('arsenal-catalog-update-test')
        fake_paths = dict(paths)
        fake_paths['task_root'] = root
        fake_paths['scan_state'] = root / 'scan_state.json'
        runner._save_scan_state(fake_paths, {'completed_categories': ['activity_offer', 'hot', 'discount', 'tank', 'container']})
        with patch.object(recording, 'RUNS_ROOT', root / 'runs'):
            for category, title in [('hot', '优选礼包'), ('hot', '独家特供'), ('hot', '必备礼包'), ('discount', 'discount product'), ('tank', 'tank product')]:
                assert recording.record_product({
                    'run_id': 'run-1',
                    'product_title': title,
                    'labels': [],
                    'price_text': '$1.99',
                    'is_family_product': False,
                    'remaining_delist_time': '',
                    'source_category': category,
                })['ok'] is True
            payload = {'completed_categories': ['activity_offer', 'hot', 'discount', 'tank', 'container']}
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
                patch.object(runner, '_observe_current_page', lambda paths: _post_action_capture(paths)),
                patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state('hot'))
            _prime_current_grid(paths)
            capture = runner._load_current_page_fact(paths)
            capture['visual_grid'] = {'ok': True, 'grid_json': str(paths['store_scans'] / 'raw_observation_20260908T120000Z_qqma_grid.json')}
            runner._write_json(paths['page_fact'], capture)
            stale = runner._bind_product_detail_candidate(paths, capture, {'source_category': 'hot'})
            runner._save_last_product_detail_capture(paths, {'source_category': 'hot'}, stale)
            assert paths['last_product_detail_capture'].exists()
            key = _selected_product(
                paths, category='hot', title='热门礼包', price_text='$4.99',
                grid_cell='R04C10', disposition='requires_detail',
            )
            result = _run_catalog_action('open_product_detail', {
                'run_id': 'run-1',
                'grid_cell': 'R04C10',
                **key,
            })
            assert result['status'] == 'existing_product_observed'
            assert result['skipped_click'] is True
            assert result['executed'] is False and result['terminal'] is False
            assert 'No detail click was executed' in result['recovery_hint']
            assert not paths['last_product_detail_capture'].exists()
            # A stale candidate cannot be revived by relabelling the unchanged
            # shop capture as a detail after the known-card skip.
            with patch.object(runner, '_observe_current_page', return_value=runner._load_current_page_fact(paths)):
                refreshed = _run_catalog_action('waiting', {
                    'run_id': 'run-1', 'page_type': 'product_detail_page',
                    'reason': 'mislabelled unchanged shop as detail must not bind it',
                })
            assert refreshed['ok'] is True
            assert not paths['last_product_detail_capture'].exists()
            assert runner.validate_recording_product_against_current_detail('run-1', {
                'product_title': '热门礼包', 'price_text': '$4.99', 'is_family_product': False,
                'remaining_delist_time': '', 'reason': 'must remain shop after known skip',
            })['reason'] == 'current_detail_capture_required'
            state = runner._load_scan_state(runner.artifact_paths('run-1'))
            assert state['observed_existing_products'][0]['sku'] == 'known_hot'


def test_catalog_action_executes_product_already_recorded_in_current_run() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(recording, 'run_already_recorded_product', return_value=True),
            patch.object(runner, '_observe_current_page', lambda paths: _post_action_capture(paths, page_type='shop_page')),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')),
        ):
            paths = runner.artifact_paths('run-current-recorded')
            runner._save_scan_state(paths, _verified_category_state('container'))
            _prime_current_grid(paths)
            key = _selected_product(
                paths, category='container', title='超级惊喜 x5', price_text='$24.99',
                grid_cell='R06C10:1', disposition='requires_detail',
            )
            result = _run_catalog_action('open_product_detail', {
                'run_id': 'run-current-recorded',
                'grid_cell': 'R06C10:1',
                **key,
            })

            assert result['status'] == 'existing_product_already_recorded'
            assert result['skipped_click'] is True
            assert result['executed'] is False and result['terminal'] is False
            assert 'No detail click was executed' in result['recovery_hint']


def test_catalog_action_does_not_skip_cross_category_same_title_and_price() -> None:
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
                patch.object(runner, '_observe_current_page', lambda paths: _post_action_capture(paths)),
                patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state('container'))
            _prime_current_grid(paths)
            key = _selected_product(
                paths, category='container', title='废土坦克集装箱 x20', price_text='$32.99',
                grid_cell='R07C14', disposition='requires_detail',
            )
            result = _run_catalog_action('open_product_detail', {
                'run_id': 'run-1',
                'grid_cell': 'R07C14',
                **key,
            })

            assert result['status'] == 'store_page_action_executed'
            state = runner._load_scan_state(runner.artifact_paths('run-1'))
            assert not state.get('observed_existing_products')


def test_catalog_action_allows_category_switch_without_boundary_gate() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths: _post_action_capture(paths)),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, {'current_category': 'hot', 'completed_categories': ['activity_offer', 'hot'],
                                            'category_last_scroll_delta': {'discount': -1800}})
            _prime_current_grid(runner.artifact_paths('run-1'))
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'grid_cell': 'R05C02',
            })
            assert result['status'] == 'store_page_action_executed'
            state = runner._load_scan_state(paths)
            assert state['current_category'] == 'discount'
            assert 'discount' in set(state.get('visited_categories') or [])
            assert 'discount' not in state['category_last_scroll_delta']


@patch.object(runner, '_capture_backend_ledger_frame', new=lambda paths, capture: {'ok': True, 'screenshot_path': 'unit-frame', 'image_size': [2000, 1600], 'words': []})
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
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: _post_action_capture(paths, page_type='loading_page')),
        ):
            _prime_current_grid(runner.artifact_paths('run-waiting'))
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
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: _post_action_capture(paths, page_type='unknown')),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')),
        ):
            result = _run_catalog_action('coordinate_click', {
                'run_id': 'run-1',
                'target_type': 'shop_entry',
                'source_category': '当红爆款',
                'grid_json': str(_prime_current_grid(runner.artifact_paths('run-1'))),
                'grid_cell': 'R02C24',
            })
            assert result['status'] == 'store_page_action_executed'
            assert runner._load_scan_state(runner.artifact_paths('run-1'))['shop_entry_click_count'] == 1


def test_catalog_action_rejects_exhausted_entry_cell_but_allows_another_route() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        movements: list[str] = []
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', root / 'active.json'),
            patch.object(runner, '_run_windows_store_page_action', lambda _paths, _command_path: movements.append('moved') or SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')),
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: _post_action_capture(paths, page_type='waiting_for_judgment')),
        ):
            paths = runner.artifact_paths('duplicate-shop-entry')
            runner.set_active_run('duplicate-shop-entry', paths)
            grid_path = _prime_current_grid(paths)
            first = _run_catalog_action('coordinate_click', {
                'run_id': 'duplicate-shop-entry', 'page_type': 'garage_page',
                'grid_json': str(grid_path), 'grid_cell': 'R01C24',
            })
            second = _run_catalog_action('coordinate_click', {
                'run_id': 'duplicate-shop-entry', 'page_type': 'garage_page',
                'grid_json': str(grid_path), 'grid_cell': 'R01C24:2',
            })
            third = _run_catalog_action('coordinate_click', {
                'run_id': 'duplicate-shop-entry', 'page_type': 'garage_page',
                'grid_json': str(grid_path), 'grid_cell': 'R01C24:1',
            })
            assert (root / 'active.json').exists()
            alternate = _run_catalog_action('coordinate_click', {
                'run_id': 'duplicate-shop-entry', 'page_type': 'garage_page',
                'grid_json': str(grid_path), 'grid_cell': 'R01C18',
                'reason': 'latest image shows a different visible shop route',
            })
    assert first['ok'] is True
    assert second['ok'] is True
    assert second['terminal'] is False
    assert third['status'] == 'shop_entry_retry_exhausted'
    assert third['terminal'] is False
    assert third['executed'] is False
    assert alternate['ok'] is True
    assert movements == ['moved', 'moved', 'moved']


def test_catalog_bridge_exposes_no_backend_page_type_to_qqma() -> None:
    with patch.object(runner, 'source_facts_for_capture', return_value=([], {'ok': True, 'rows': 16, 'cols': 24})):
        bridge = runner.bridge_for_capture({'page_type': 'waiting_for_judgment'}, state={})
    capture = bridge['text_payload']['page']['capture']
    assert 'page_type' not in capture
    assert capture['page_type_owner'] == 'qqma_current_image'
    assert 'text has no page_type' in bridge['text_payload']['decision']['tool_guidance']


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
            assert 'next_action' not in repeated_abort
            assert 'tool_guidance' not in repeated_abort
            assert len(list(paths['command_history'].glob('*.json'))) == 1


def test_rejected_category_completion_cannot_be_promoted_to_terminal_abort() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner.arsenal_session_lifecycle, 'hold_run') as hold_run,
            patch.object(runner, 'source_facts_for_capture', return_value=([], {'ok': True})),
        ):
            paths = runner.artifact_paths('recoverable-category-rejection')
            _prime_current_grid(paths)
            screenshot = runner._current_capture_path(paths)
            runner._save_scan_state(paths, _verified_category_state(
                'hot',
                backend_usd_ledger=[],
                ledger_current_shop_frame={
                    'screenshot_path': screenshot,
                    'source_category': 'hot',
                    'viewport_generation': 2,
                },
                ledger_viewport_generation=2,
            ))
            runner._append_command_history(
                paths,
                {'action': 'category_complete', 'agent_decision': {
                    'source_category': 'hot', 'boundary_status': 'next_category_visible',
                }},
                {
                    'ok': False, 'status': 'backend_ledger_unresolved',
                    'source_category': 'hot', 'terminal': False, 'executed': False,
                },
            )

            result = _run_catalog_action('abort_scan', {
                'run_id': 'recoverable-category-rejection',
                'reason': 'the earlier backend refusal left no safe action',
            })

    assert result['status'] == 'recoverable_rejection_requires_continuation'
    assert result['terminal'] is False and result['executed'] is False
    assert result['prior_rejection_status'] == 'backend_ledger_unresolved'
    assert result['current_backend_ledger_status'] == ''
    assert result['required_action'] == 'category_complete_or_continue_scan'
    assert 'retry category_complete' in result['recovery_hint']
    hold_run.assert_not_called()


def test_rejected_category_completion_allows_abort_after_executed_recovery() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner.arsenal_session_lifecycle, 'hold_run') as hold_run,
        ):
            paths = runner.artifact_paths('recovered-category-rejection')
            _prime_current_grid(paths)
            runner._save_scan_state(paths, _verified_category_state('discount'))
            runner._append_command_history(
                paths,
                {'action': 'category_complete', 'agent_decision': {
                    'source_category': 'discount', 'boundary_status': 'next_category_visible',
                }},
                {
                    'ok': False, 'status': 'backend_ledger_unresolved',
                    'source_category': 'discount', 'terminal': False, 'executed': False,
                },
            )
            runner._append_command_history(
                paths,
                {'action': 'scroll_store', 'agent_decision': {
                    'source_category': 'discount', 'wheel_delta': 240,
                }},
                {
                    'ok': True, 'status': 'store_page_action_executed',
                    'source_category': 'discount', 'terminal': False, 'executed': True,
                },
            )

            result = _run_catalog_action('abort_scan', {
                'run_id': 'recovered-category-rejection',
                'reason': 'a later visible recovery was executed and no safe alternative remains',
            })

    assert result['status'] == 'aborted_by_qqma'
    assert result['terminal'] is True and result['applied'] is False
    hold_run.assert_called_once_with(
        'recovered-category-rejection',
        reason='a later visible recovery was executed and no safe alternative remains',
        state='BUSINESS_FAILED',
    )


def test_inflight_action_cannot_revive_abort_terminal_or_apply_after_return() -> None:
    """An abort may arrive while the prior Windows action is still returning."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner.arsenal_session_lifecycle, 'hold_run') as hold_run,
            patch.object(runner, '_capture_after_runner_action', side_effect=AssertionError('late action must not capture')) as capture,
            patch.object(runner, '_advance_ledger_viewport_generation') as advance_viewport,
            patch.object(runner, '_finalize_completed_catalog_run') as finalize,
        ):
            paths = runner.artifact_paths('inflight-abort')
            _prime_current_grid(paths)
            runner._save_scan_state(paths, _verified_category_state('discount'))

            def complete_late_action(_paths, _command_path):
                aborted = _run_catalog_action('abort_scan', {
                    'run_id': 'inflight-abort',
                    'reason': 'operator aborted while an action was in flight',
                })
                assert aborted['terminal'] is True
                return SimpleNamespace(returncode=0, stdout='late-success', stderr='')

            with patch.object(runner, '_run_windows_store_page_action', side_effect=complete_late_action):
                result = _run_catalog_action('scroll_store', {
                    'run_id': 'inflight-abort', 'page_type': 'shop_page', 'wheel_delta': -240,
                })

            assert result['status'] == 'aborted_by_qqma'
            assert result['terminal'] is True
            persisted = json.loads(paths['status'].read_text(encoding='utf-8'))
            assert persisted['status'] == 'aborted_by_qqma'
            assert persisted['terminal'] is True
            stale_terminal = runner.write_runner_status(paths['status'], {
                'run_id': 'inflight-abort', 'terminal': True, 'status': 'store_page_logout_verified',
            })
            assert stale_terminal['status'] == 'aborted_by_qqma'
            assert json.loads(paths['status'].read_text(encoding='utf-8'))['status'] == 'aborted_by_qqma'
            capture.assert_not_called()
            advance_viewport.assert_not_called()
            finalize.assert_not_called()
            hold_run.assert_called_once()
            history = [
                json.loads(path.read_text(encoding='utf-8'))
                for path in paths['command_history'].glob('*.json')
            ]
            late = [
                item['result'] for item in history
                if item['command'].get('action') == 'scroll_store'
            ]
            assert len(late) == 1
            assert late[0]['status'] == 'late_action_result_discarded_after_terminal'
            assert late[0]['terminal'] is False
            assert late[0]['discarded_after_terminal'] is True


def test_terminal_commit_lock_serializes_abort_against_a_stale_status_write() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        stale_entered = threading.Event()
        release_stale = threading.Event()
        abort_done = threading.Event()
        errors: list[BaseException] = []
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('terminal-lock')
            real_write = runner._write_runner_status

            def delayed_write(path, payload):
                if payload.get('status') == 'stale_nonterminal':
                    stale_entered.set()
                    assert release_stale.wait(timeout=2)
                return real_write(path, payload)

            def stale_commit() -> None:
                try:
                    runner.write_runner_status(paths['status'], {
                        'run_id': 'terminal-lock', 'terminal': False, 'status': 'stale_nonterminal',
                    })
                except BaseException as exc:  # propagate thread failures to the assertion below
                    errors.append(exc)

            def abort_commit() -> None:
                try:
                    result = {
                        'run_id': 'terminal-lock', 'terminal': True,
                        'status': 'aborted_by_qqma', 'applied': False,
                    }
                    runner._append_command_history(paths, {'action': 'abort_with_report'}, result)
                    runner.write_runner_status(paths['status'], result)
                    abort_done.set()
                except BaseException as exc:
                    errors.append(exc)

            with patch.object(runner, '_write_runner_status', side_effect=delayed_write):
                stale = threading.Thread(target=stale_commit)
                stale.start()
                assert stale_entered.wait(timeout=2)
                abort = threading.Thread(target=abort_commit)
                abort.start()
                assert not abort_done.wait(timeout=.1)
                release_stale.set()
                stale.join(timeout=2)
                abort.join(timeout=2)

        assert not stale.is_alive() and not abort.is_alive()
        assert not errors
        persisted = json.loads(paths['status'].read_text(encoding='utf-8'))
        assert persisted['status'] == 'aborted_by_qqma'
        assert persisted['terminal'] is True


def test_abort_during_capture_prevents_late_catalog_side_effects() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        capture_entered = threading.Event()
        release_capture = threading.Event()
        outcome: dict[str, object] = {}
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner.arsenal_session_lifecycle, 'hold_run'),
            patch.object(runner, '_advance_ledger_viewport_generation') as advance_viewport,
            patch.object(runner, '_finalize_completed_catalog_run') as finalize,
            patch.object(runner, '_run_windows_store_page_action', return_value=SimpleNamespace(returncode=0, stdout='', stderr='')),
        ):
            paths = runner.artifact_paths('abort-during-capture')
            _prime_current_grid(paths)
            runner._save_scan_state(paths, _verified_category_state('discount'))

            def blocked_capture(_paths, *, action):
                capture_entered.set()
                assert release_capture.wait(timeout=2)
                return {'page_type': 'shop_page'}

            def run_late_scroll() -> None:
                outcome['result'] = _run_catalog_action('scroll_store', {
                    'run_id': 'abort-during-capture', 'page_type': 'shop_page', 'wheel_delta': -240,
                })

            with patch.object(runner, '_capture_after_runner_action', side_effect=blocked_capture):
                worker = threading.Thread(target=run_late_scroll)
                worker.start()
                assert capture_entered.wait(timeout=2)
                aborted = _run_catalog_action('abort_scan', {
                    'run_id': 'abort-during-capture', 'reason': 'operator stopped during capture',
                })
                assert aborted['terminal'] is True
                release_capture.set()
                worker.join(timeout=2)

            assert not worker.is_alive()
            result = outcome['result']
            assert isinstance(result, dict) and result['status'] == 'aborted_by_qqma'
            assert advance_viewport.call_count == 0
            assert finalize.call_count == 0
            history = [json.loads(path.read_text(encoding='utf-8')) for path in paths['command_history'].glob('*.json')]
            late = [item['result'] for item in history if item['command'].get('action') == 'scroll_store']
            assert late[0]['discarded_stage'] == 'after_capture'


def test_final_catalog_commit_linearizes_abort_between_check_and_apply() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        apply_entered = threading.Event()
        release_apply = threading.Event()
        abort_done = threading.Event()
        errors: list[BaseException] = []
        outcome: dict[str, object] = {}
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'):
            paths = runner.artifact_paths('commit-lock')

            def blocked_finalize(_paths, _run_id):
                apply_entered.set()
                assert release_apply.wait(timeout=2)
                return ({'ok': True, 'applied': True}, {'ok': True, 'sent': False})

            def commit_business() -> None:
                try:
                    outcome['commit'] = runner._commit_final_catalog_business(paths, 'commit-lock')
                except BaseException as exc:
                    errors.append(exc)

            def commit_abort() -> None:
                try:
                    terminal = {
                        'run_id': 'commit-lock', 'terminal': True,
                        'status': 'aborted_by_qqma', 'applied': False,
                    }
                    runner._append_command_history(paths, {'action': 'abort_with_report'}, terminal)
                    runner.write_runner_status(paths['status'], terminal)
                    abort_done.set()
                except BaseException as exc:
                    errors.append(exc)

            with patch.object(runner, '_finalize_completed_catalog_run', side_effect=blocked_finalize) as finalize:
                business = threading.Thread(target=commit_business)
                business.start()
                assert apply_entered.wait(timeout=2)
                abort = threading.Thread(target=commit_abort)
                abort.start()
                assert not abort_done.wait(timeout=.1)
                release_apply.set()
                business.join(timeout=2)
                abort.join(timeout=2)
                assert not business.is_alive() and not abort.is_alive()
                assert not errors
                terminal, apply_result, _notice = outcome['commit']
                assert terminal is None
                assert apply_result == {'ok': True, 'applied': True}
                assert finalize.call_count == 1

                terminal, apply_result, notice = runner._commit_final_catalog_business(paths, 'commit-lock')
                assert terminal and terminal['status'] == 'aborted_by_qqma'
                assert apply_result is None and notice is None
                assert finalize.call_count == 1


@patch.object(runner, '_capture_backend_ledger_frame', new=lambda paths, capture: {'ok': True, 'screenshot_path': 'unit-frame', 'image_size': [2000, 1600], 'words': []})
def test_catalog_action_fourth_category_completion_finalizes_without_logout() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths: {'page_type': 'shop_page'}),
            patch.object(
                runner,
                '_finalize_completed_catalog_run',
                return_value=({'ok': True, 'added_skus': []}, {'ok': True, 'sent': False}),
            ) as finalize,
            patch.object(runner, '_completion_blocker', return_value=''),
            patch.object(runner, 'clear_active_run') as clear_active,
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state(
                'container',
                completed_categories=['activity_offer', 'hot', 'discount', 'tank'],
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
        return SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths: _post_action_capture(paths, page_type='shop_page')),
            patch.object(runner, '_run_windows_store_page_action', fake_run_windows_store_page_action),
        ):
            paths = runner.artifact_paths('run-minimal')
            runner._save_scan_state(paths, _verified_category_state('discount'))
            _prime_current_grid(paths)
            key = _selected_product(
                paths, category='discount', title='最小契约商品', price_text='$9.99', grid_cell='R10C07',
            )
            result = runner.run_catalog_action('open_product_detail', {
                'action': 'open_product_detail', 'run_id': 'run-minimal',
                'page_type': 'shop_page', 'grid_cell': 'R10C07', 'reason': 'visible product card is next',
                **key,
            })

    assert result['status'] == 'store_page_action_executed'
    command = captured['command']
    assert command['agent_decision']['target_type'] == 'product_card'
    assert command['agent_decision']['source_category'] == 'discount'
    assert command['backend_routing']['source_category'] == 'discount'


def test_catalog_action_product_card_ignores_caller_and_capture_category() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths: _post_action_capture(paths, page_type='shop_page')),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')),
        ):
            paths = runner.artifact_paths('run-ignore')
            runner._save_scan_state(paths, _verified_category_state('hot'))
            _prime_current_grid(paths)
            fact = json.loads(paths['page_fact'].read_text(encoding='utf-8'))
            fact['product_source_category'] = 'discount'
            runner._write_json(paths['page_fact'], fact)
            key = _selected_product(
                paths, category='hot', title='后端绑定商品', price_text='$5.99', grid_cell='R10C07',
            )
            result = runner.run_catalog_action('open_product_detail', {
                'action': 'open_product_detail', 'run_id': 'run-ignore',
                'page_type': 'shop_page', 'grid_cell': 'R10C07',
                'source_category': 'discount',
                **key,
                'reason': 'visible product card is next',
            })
            history = sorted(paths['command_history'].glob('*.json'))[-1]
            history_payload = json.loads(history.read_text(encoding='utf-8'))

    assert result['status'] == 'store_page_action_executed'
    assert history_payload['command']['backend_routing']['source_category'] == 'hot'
    assert history_payload['command']['agent_decision']['reason'] == 'visible product card is next'
    assert history_payload['model_declaration'] == {
        'action': 'open_product_detail', 'page_type': 'shop_page', 'grid_cell': 'R10C07',
        'product_title': '后端绑定商品', 'price_text': '$5.99', 'reason': 'visible product card is next',
    }
    assert history_payload['command']['action'] == 'coordinate_click'
    assert 'product_title' not in history_payload['command']['agent_decision']
    assert 'model_declaration' not in history_payload['command']








def test_generic_shop_coordinate_click_is_not_forced_into_product_detail() -> None:
    state = _verified_category_state('hot', completed_categories=[])
    resolved = runner._resolve_catalog_semantics('coordinate_click', {
        'page_type': 'shop_page',
        'target_type': 'product_card',
        'source_category': '优惠',
        'grid_cell': 'R10C12',
        'reason': 'click the visible ordinary control',
    }, state, {})
    assert 'target_type' not in resolved
    assert resolved['source_category'] == 'hot'
    assert '_generic_shop_click_blocker' not in resolved


def test_generic_shop_coordinate_click_ignores_caller_product_routing() -> None:
    state = _verified_category_state('discount', completed_categories=[])
    resolved = runner._resolve_catalog_semantics('coordinate_click', {
        'page_type': 'shop_page',
        'target_type': 'product_card',
        'source_category': '资源',
        'grid_cell': 'R10C07',
    }, state, {})
    assert 'target_type' not in resolved
    assert resolved['source_category'] == 'discount'


def test_completed_category_does_not_rewrite_product_click_to_category_switch() -> None:
    state = _verified_category_state('hot', completed_categories=['activity_offer', 'hot'])
    resolved = runner._resolve_catalog_semantics('coordinate_click', {
        'page_type': 'shop_page', 'target_type': 'product_card', 'source_category': 'discount',
        'grid_cell': 'R13C14',
    }, state, {})
    assert 'target_type' not in resolved
    assert resolved['source_category'] == 'hot'


def test_non_rail_click_never_becomes_category_switch_from_stale_or_observed_state() -> None:
    stale = {'current_category': 'hot', 'completed_categories': ['activity_offer', 'hot']}
    payload = {'action': 'coordinate_click', 'page_type': 'shop_page', 'grid_cell': 'R13C14', 'reason': 'open product detail'}
    for capture in (
        {'page_type': 'shop_page'},
        {'page_type': 'shop_page', 'shop_category_title': {'category': 'discount', 'label': '优惠'}},
    ):
        resolved = runner._resolve_catalog_semantics('coordinate_click', payload, stale, capture)
        assert 'target_type' not in resolved
        assert resolved['source_category'] == 'hot'


def test_visible_product_card_in_bottom_row_is_not_rewritten_to_scroll() -> None:
    captured: dict[str, object] = {}

    def fake_run_windows_store_page_action(paths, command_path):
        captured['command'] = command_path.read_text(encoding='utf-8')
        return SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths: _post_action_capture(paths, page_type='shop_page')),
            patch.object(runner, '_run_windows_store_page_action', fake_run_windows_store_page_action),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state('discount'))
            _prime_current_grid(paths)
            key = _selected_product(
                paths, category='discount', title='底部可见商品', price_text='$0.99', grid_cell='R16C06',
            )
            result = _run_catalog_action('open_product_detail', {
                'run_id': 'run-1',
                'grid_cell': 'R16C06',
                **key,
            })

    assert result['status'] == 'store_page_action_executed'
    command = json.loads(captured['command'])
    assert command['action'] == 'coordinate_click'
    assert command['agent_decision']['grid_cell'] == 'R16C06'
    assert 'wheel_delta' not in command['agent_decision']


def test_catalog_action_product_card_saves_last_detail_capture() -> None:
    detail = Path(tempfile.gettempdir()) / 'catalog-last-detail.png'
    detail.write_bytes(b'fake-png')

    def fake_run_windows_store_page_action(paths, command_path):
        return SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: _post_action_capture(paths, page_type='unknown')),
            patch.object(runner, '_run_windows_store_page_action', fake_run_windows_store_page_action),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state('hot'))
            _prime_current_grid(paths)
            key = _selected_product(
                paths, category='hot', title='测试礼包', price_text='$5.99', grid_cell='R08C06',
            )
            result = _run_catalog_action('open_product_detail', {
                'run_id': 'run-1',
                'grid_cell': 'R08C06',
                **key,
            })

            assert result['status'] == 'store_page_action_executed'
            # A successful open binds its fresh same-frame grid, even when
            # the page classifier remains conservative.
            assert paths['last_product_detail_capture'].exists()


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
        'grid_json': '/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/run/current_qqma_grid.json',
        'overlay_image': '/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/run/current_qqma_grid.png',
        'rows': 16,
        'cols': 24,
        'cells': [{'id': f'R01C{index:02d}'} for index in range(1, 25)],
    }
    with patch.object(runner, 'source_facts_for_capture', lambda capture: ([], visual_grid)):
        bridge = runner.bridge_for_capture({'page_type': 'shop_page'})

    compact = bridge['text_payload']['page']['capture']['visual_grid']
    assert compact['grid_json'] == r'D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\run\current_qqma_grid.json'
    assert compact['rows'] == 16
    assert compact['cols'] == 24
    assert 'cells' not in compact
    assert 'overlay_image' not in compact


def test_catalog_bridge_emits_only_the_current_grid_and_stays_compact() -> None:
    facts = [
        {'path': '/mnt/d/current.png', 'mimeType': 'image/png', 'role': 'legacy_clean'},
        {'path': '/mnt/d/current_grid.png', 'mimeType': 'image/png', 'role': 'grid_cell_selection'},
    ]
    visual_grid = {
        'ok': True,
        'grid_json': r'D:\\OpenClawWorkspaces\\AlyxInteractionRuntime\\current_grid.json',
        'overlay_image': '/mnt/d/current_grid.png',
        'rows': 16,
        'cols': 24,
    }
    with patch.object(runner, 'source_facts_for_capture', lambda _capture: (facts, visual_grid)):
        bridge = runner.bridge_for_capture({'page_type': 'shop_page', 'metadata_path': '/tmp/current.json'})

    text_payload = bridge['text_payload']
    page = text_payload['page']
    assert set(page) == {'capture'}
    assert set(page['capture']) == {'page_type_owner', 'visual_grid'}
    assert page['capture']['page_type_owner'] == 'qqma_current_image'
    assert len(json.dumps(text_payload, ensure_ascii=False).encode('utf-8')) <= 2500
    assert [item['role'] for item in bridge['images']] == ['grid_cell_selection']
    assert bridge['images'][0]['path'] == '/mnt/d/current_grid.png'



def test_catalog_bridge_guidance_uses_grid_as_the_only_visual_frame() -> None:
    guidance = runner._bridge_tool_guidance({})
    assert 'only the newest same-frame grid image for visible text, quantities, page classification, and coordinates' in guidance
    assert 'visual_judgment' not in guidance
    assert 'grid_cell_selection' not in guidance
    assert 'clean image' not in guidance


def test_catalog_bridge_guidance_reclassifies_only_the_newest_tool_result_frame() -> None:
    guidance = runner._bridge_tool_guidance({})
    assert 'newest same-frame grid image' in guidance
    assert 'QQMA classifies the image' in guidance
    assert 'same-frame visible controls' in guidance
    assert 'old frame' in guidance
    assert 'remembered coordinate' in guidance
    assert 'or plan' in guidance
    assert 'retry ONCE in this turn' in guidance
    assert 'Do not abort after the first miss' in guidance
    assert 'unchanged page: re-locate' in guidance
    assert 'Wrong detail: skip known, else record' in guidance
    assert 'rebind title to artwork BELOW it' in guidance
    assert 'does not reset the retry budget' in guidance
    assert 'not the nearest label' in guidance
    assert 'Never retry the disproved card association' in guidance
    assert 'Nonterminal refusal: follow recovery_hint using another safe strategy' in guidance
    assert 'No repeated failed points, bypass, payment or duplicate recording' in guidance
    assert 'Abort if the retry also fails' not in guidance
    assert 'Never retry purchase/recording' not in guidance
    assert 'abort_scan only if no safe alternative remains' in guidance
    assert guidance.count(runner.CATALOG_CLICK_RECOVERY_CONTRACT) == 1
    assert 'If a click fails its intended transition, abort_scan' not in guidance
    assert 'never repeat the click' not in guidance
    assert 'expected page' in guidance

    # Negative contract: the old permissive visual-source wording must not return.
    assert 'Use raw screenshot for visual judgment' not in guidance
    assert 'continue from the expected page' not in guidance
    assert 'reuse the previous screenshot' not in guidance


@pytest.mark.parametrize('last_action', ['open_product_detail', 'recording_product', 'coordinate_click', 'scroll_store', 'waiting'])
def test_catalog_active_category_guidance_cannot_advance_from_card_or_rail(last_action: str) -> None:
    state = {'current_category': 'discount', 'completed_categories': ['activity_offer', 'hot']}
    progress = runner._scan_progress_payload(state, last_action=last_action)
    guidance = runner._bridge_tool_guidance(progress)
    assert progress['next_target_category'] == 'discount'
    assert 'Unfinished scan target remains 优惠/discount' in guidance
    assert 'Only category_complete or evidenced category_unavailable advances it' in guidance
    assert 'reacquire this unfinished target' in guidance
    assert 'Manual rail jump is not evidence' in guidance
    assert 'category_start_order:' not in guidance
    assert guidance.count(runner.CATALOG_CATEGORY_PROGRESS_CONTRACT) == 1
    # The repair does not guess the clicked icon or add a special navigation action.
    payload = {'page_type': 'shop_page', 'grid_cell': 'R10C1', 'reason': '点击优惠/discount栏目'}
    resolved = runner._resolve_catalog_semantics('coordinate_click', payload, state, {})
    assert resolved['source_category'] == 'discount'
    assert resolved['target_type'] == 'shop_category'
    assert state == {'current_category': 'discount', 'completed_categories': ['activity_offer', 'hot']}


def test_catalog_phase_guidance_advances_only_with_completed_state() -> None:
    progress = runner._scan_progress_payload(
        {'completed_categories': ['activity_offer', 'hot', 'discount']},
        last_action='category_complete', source_category='discount',
    )
    guidance = runner._bridge_tool_guidance(progress)
    assert 'Acquire the first unsettled target 坦克/tank' in guidance
    assert 'category_start_order:' in guidance
    assert 'Only when the exact target icon is orange-selected' in guidance
    assert 'a matching title verifies category_start' in guidance
    assert 'Unfinished scan target remains' not in guidance
    # A wrong-rail OCR title is advisory, never a state transition or permission to scan it.
    state = {'current_category': 'discount', 'completed_categories': ['activity_offer', 'hot'],
             'backend_category_ledger': [{'ok': True, 'headings': [{'label': '坦克'}]}]}
    guidance = runner._bridge_tool_guidance(runner._scan_progress_payload(state, last_action='coordinate_click'))
    assert 'Unfinished scan target remains 优惠/discount' in guidance
    assert 'Manual rail jump is not evidence' in guidance
    assert 'advisory, not automatic completion or navigation' in guidance


def test_dynamic_activity_offer_can_be_visually_refuted_without_binding_another_category(tmp_path: Path) -> None:
    with patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts'):
        paths = runner.artifact_paths('activity-unavailable')
        _prime_current_grid(paths)
        runner._save_scan_state(paths, {'current_category': 'activity_offer'})
        result = _run_catalog_action('category_unavailable', {
            'run_id': 'activity-unavailable',
            'page_type': 'shop_page',
            'source_category': '活动优惠',
            'activity_offer_icon_present': False,
            'observed_rail_icon_semantics': 'visible diamond, percent, tank and cube icons; no parachute-suspended box',
            'visible_central_title': '当红爆款',
            'reason': 'newest frame has no activity icon and its central heading is hot',
        })
    assert result['status'] == 'category_unavailable_accepted'
    assert result['executed'] is False and result['terminal'] is False
    state = runner._load_scan_state(paths)
    assert state['completed_categories'] == ['activity_offer']
    assert state.get('current_category') == 'hot'
    assert 'hot' in state.get('verified_categories', [])
    assert state.get('visited_categories') in (None, [])
    evidence, = state['unavailable_categories']
    assert evidence['source_category'] == 'activity_offer'
    assert evidence['activity_offer_icon_present'] is False
    assert evidence['visible_central_title'] == '当红爆款'
    progress = result['_openclaw_tool_result_bridge']['text_payload']['decision']['scan_progress']
    guidance = result['_openclaw_tool_result_bridge']['text_payload']['decision']['tool_guidance']
    assert progress['next_target_category'] == 'hot'
    assert progress['last_unavailable_category'] == 'activity_offer'
    assert 'do not search for or bind another category to it' in guidance
    assert '当红爆款' in guidance


def test_category_unavailable_rejects_weak_or_wrong_category_evidence(tmp_path: Path) -> None:
    with patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts'):
        paths = runner.artifact_paths('activity-unavailable-invalid')
        _prime_current_grid(paths)
        runner._save_scan_state(paths, {})
        base = {
            'run_id': 'activity-unavailable-invalid', 'page_type': 'shop_page',
            'source_category': 'activity_offer', 'activity_offer_icon_present': False,
            'observed_rail_icon_semantics': 'diamond and tank; no parachute-box',
            'visible_central_title': '当红爆款', 'reason': 'same-frame visual contradiction',
        }
        for override, message in [
            ({'activity_offer_icon_present': True}, 'activity_offer_icon_present=false'),
            ({'observed_rail_icon_semantics': ''}, 'observed_rail_icon_semantics'),
            ({'visible_central_title': '活动优惠'}, 'visible non-activity central title'),
            ({'source_category': 'hot'}, 'only for dynamic activity_offer'),
        ]:
            with pytest.raises(ValueError, match=message):
                runner.run_catalog_action('category_unavailable', {**base, **override})

        runner._save_scan_state(paths, _verified_category_state(
            'hot', completed_categories=['activity_offer']))
        wrong_order = runner.run_catalog_action('category_unavailable', base)
        assert wrong_order['status'] == 'category_unavailable_wrong_order'
        assert wrong_order['terminal'] is False and wrong_order['executed'] is False


def test_dynamic_activity_offer_absence_accepts_visible_non_target_shop_title(tmp_path: Path) -> None:
    with patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts'):
        paths = runner.artifact_paths('activity-unavailable-resource')
        _prime_current_grid(paths)
        runner._save_scan_state(paths, {'current_category': 'activity_offer'})
        result = _run_catalog_action('category_unavailable', {
            'run_id': 'activity-unavailable-resource',
            'page_type': 'shop_page',
            'source_category': 'activity_offer',
            'activity_offer_icon_present': False,
            'observed_rail_icon_semantics': 'selected coin/resource icon; diamond, percent, tank and cube are visible; no parachute-box',
            'visible_central_title': '资源',
            'reason': 'same frame visibly shows the resource section and no activity-offer icon',
        })
    assert result['status'] == 'category_unavailable_accepted'
    assert result['unavailable_evidence']['visible_central_title'] == '资源'
    assert result['_openclaw_tool_result_bridge']['text_payload']['decision']['scan_progress']['next_target_category'] == 'hot'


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


def test_arsenal_plugin_is_the_only_owner_of_active_run_binding() -> None:
    root = Path(__file__).resolve().parents[1]
    framework_source = (root / 'app' / 'main.py').read_text(encoding='utf-8')
    plugin_source = (root / 'plugins' / 'arsenal' / 'plugin.py').read_text(encoding='utf-8')

    assert '/internal/recording-product' not in framework_source
    assert '/internal/arsenal-catalog-action' not in framework_source
    assert plugin_source.count('bind_catalog_run(') == 1
    assert 'active_catalog_run_id = arsenal_catalog_update_runner.active_run_id()' in plugin_source
    assert 'active_run_id=active_catalog_run_id' in plugin_source
    assert 'validate_recording_product_against_current_detail(active_catalog_run_id, payload)' in plugin_source
    assert 'return arsenal_catalog_update_runner.recording_product_tool_result(result)' in plugin_source
    assert "gate.get('recording_pending')" in plugin_source
    assert "'status': 'invalid_recording_product'" in plugin_source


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
        return SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: _post_action_capture(paths, page_type='product_detail_page')),
            patch.object(runner, '_run_windows_store_page_action', fake_run_windows_store_page_action),
        ):
            paths = runner.artifact_paths('run-1')
            grid = _prime_current_grid(paths, stamp='20260902T163147Z')
            bad_grid = paths['task_root'] / grid.name
            runner._save_scan_state(paths, _verified_category_state('discount'))
            key = _selected_product(
                paths, category='discount', title='QA Sentinel Bundle', price_text='$77.77', grid_cell='R09C09',
            )
            result = _run_catalog_action('open_product_detail', {
                'run_id': 'run-1',
                'grid_json': str(bad_grid),
                'grid_cell': 'R09C09',
                **key,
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










@patch.object(runner, '_capture_backend_ledger_frame', new=lambda paths, capture: {'ok': True, 'screenshot_path': 'unit-frame', 'image_size': [2000, 1600], 'words': []})
def test_catalog_category_complete_bridge_points_to_next_unfinished_category() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths: {'page_type': 'shop_page'}),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state(
                'tank',
                completed_categories=['activity_offer', 'hot', 'discount'],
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
            assert progress['completed_categories'] == ['activity_offer', 'discount', 'hot', 'tank']
            assert progress['last_completed_category'] == 'tank'
            assert progress['next_target_category'] == 'container'
            assert progress['next_target_category_label'] == '集装箱'
            assert 'do not call category_complete for 坦克 again' in guidance
            assert 'current-frame category grid_cell for 集装箱' in guidance


@patch.object(runner, '_capture_backend_ledger_frame', new=lambda paths, capture: {'ok': True, 'screenshot_path': 'unit-frame', 'image_size': [2000, 1600], 'words': []})
def test_catalog_final_category_applies_without_waiting_for_ui_logout() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths: {'page_type': 'shop_page'}),
            patch.object(runner, '_completion_blocker', lambda paths, run_id='': ''),
                patch.object(recording, 'apply_recorded_run', lambda *args, **kwargs: {'ok': True, 'run_id': args[0]}),
                patch.object(runner, '_publish_launch_notice_if_needed', lambda *args, **kwargs: {'ok': True, 'sent': False}),
                patch.object(runner.arsenal_session_lifecycle, 'mark_business_durable'),
            ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state(
                'container',
                completed_categories=['activity_offer', 'hot', 'discount', 'tank'],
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


@patch.object(runner, '_capture_backend_ledger_frame', new=lambda paths, capture: {'ok': True, 'screenshot_path': 'unit-frame', 'image_size': [2000, 1600], 'words': []})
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
                completed_categories=['activity_offer', 'hot', 'discount', 'tank'],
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
            runner._write_json(paths['store_action_result'], {'ok': True, 'action': 'logout_account', 'executed': True})
            return SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')

        def fake_observe(paths, _unused=False):
            observed.append(str(paths['task_root']))
            return _post_action_capture(paths, page_type='shop_page')

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', fake_observe),
            patch.object(runner, '_run_windows_store_page_action', fake_store_action),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, {'completed_categories': list(runner.TARGET_CATEGORIES)})
            _prime_current_grid(paths)

            result = _run_catalog_action('logout_account', {'run_id': 'run-1'})

            assert result['status'] == 'store_page_logout_unverified'
            assert result['terminal'] is False
            assert result['apply_result'] is None
            assert len(executed) == 1
            assert observed == [str(paths['task_root'])]


def test_catalog_logout_rejects_incomplete_scan_and_requires_activity_unavailable() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(
                runner, '_run_windows_store_page_action',
                side_effect=AssertionError('incomplete scan must not execute logout'),
            ),
        ):
            paths = runner.artifact_paths('run-incomplete-activity')
            runner._save_scan_state(paths, {
                'current_category': 'hot',
                'completed_categories': [],
            })
            _prime_current_grid(paths)

            result = _run_catalog_action('logout_account', {
                'run_id': 'run-incomplete-activity',
                'reason': 'activity offer absent so stop the scan',
            })

            assert result['status'] == 'catalog_logout_before_completion'
            assert result['terminal'] is False
            assert result['executed'] is False
            assert result['required_action'] == 'category_unavailable'
            assert result['first_unsettled_category'] == 'activity_offer'


def test_catalog_logout_rejects_incomplete_static_category_scan() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(
                runner, '_run_windows_store_page_action',
                side_effect=AssertionError('incomplete scan must not execute logout'),
            ),
        ):
            paths = runner.artifact_paths('run-incomplete-discount')
            runner._save_scan_state(paths, {
                'current_category': 'discount',
                'completed_categories': ['activity_offer', 'hot'],
            })
            _prime_current_grid(paths)

            result = _run_catalog_action('logout_account', {
                'run_id': 'run-incomplete-discount',
                'reason': 'stop before discount completes',
            })

            assert result['status'] == 'catalog_logout_before_completion'
            assert result['terminal'] is False
            assert result['executed'] is False
            assert result['required_action'] == 'category_complete_or_continue_scan'
            assert result['first_unsettled_category'] == 'discount'


def test_hot_rail_click_cannot_be_rebound_to_unsettled_activity_offer() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(
                runner, '_run_windows_store_page_action',
                side_effect=AssertionError('wrong-category rail click must not execute'),
            ),
        ):
            paths = runner.artifact_paths('rail-refutes-candidate')
            runner._save_scan_state(paths, {})
            _prime_current_grid(paths)

            result = _run_catalog_action('coordinate_click', {
                'run_id': 'rail-refutes-candidate',
                'page_type': 'shop_page',
                'grid_cell': 'R02C02',
                'reason': '点击闪光切面钻石，当红爆款/hot 栏目',
            })

            assert result['status'] == 'category_unavailable_required_before_other_category'
            assert result['executed'] is False
            assert result['required_action'] == 'category_unavailable'
            assert result['first_unsettled_category'] == 'activity_offer'
            assert result['declared_category'] == 'hot'
            persisted = runner._load_scan_state(paths)
            assert persisted.get('current_category') is None
            assert persisted['required_next_action'] == 'category_unavailable'

            for blocked_action, payload in (
                ('waiting', {'run_id': 'rail-refutes-candidate', 'reason': 'wait instead'}),
                ('logout_account', {'run_id': 'rail-refutes-candidate', 'reason': 'logout instead'}),
                ('coordinate_click', {
                    'run_id': 'rail-refutes-candidate',
                    'page_type': 'shop_page',
                    'grid_cell': 'R02C02',
                    'reason': '再次点击当红爆款/hot 栏目',
                }),
            ):
                blocked = _run_catalog_action(blocked_action, payload)
                assert blocked['status'] == 'required_next_action_pending'
                assert blocked['required_action'] == 'category_unavailable'
                assert blocked['executed'] is False

            unavailable = _run_catalog_action('category_unavailable', {
                'run_id': 'rail-refutes-candidate',
                'page_type': 'shop_page',
                'source_category': 'activity_offer',
                'activity_offer_icon_present': False,
                'observed_rail_icon_semantics': '左栏仅见闪光切面钻石，没有降落伞箱图标',
                'visible_central_title': '社区俱乐部',
                'reason': '当前商店中间标题为社区俱乐部，左栏没有活动优惠的降落伞箱图标。',
            })
            assert unavailable['status'] == 'category_unavailable_accepted'
            assert 'required_next_action' not in runner._load_scan_state(paths)


def test_product_open_is_blocked_when_model_declares_a_different_visible_category() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(
                runner, '_run_windows_store_page_action',
                side_effect=AssertionError('wrong-category product must not open'),
            ),
        ):
            paths = runner.artifact_paths('product-refutes-owner')
            runner._save_scan_state(paths, {
                'current_category': 'activity_offer',
                'completed_categories': [],
            })
            _prime_current_grid(paths)

            result = _run_catalog_action('open_product_detail', {
                'run_id': 'product-refutes-owner',
                'page_type': 'shop_page',
                'grid_cell': 'R07C13',
                'product_title': '战略选择',
                'price_text': '$5.99',
                'reason': '在当红爆款/hot 分类下打开战略选择商品',
            })

            assert result['status'] == 'model_category_declaration_mismatch'
            assert result['executed'] is False
            assert result['required_action'] == 'category_unavailable'
            assert result['current_category'] == 'activity_offer'
            assert result['declared_category'] == 'hot'


def test_logout_guidance_does_not_invent_failure_from_action_name() -> None:
    guidance = runner._bridge_tool_guidance({'last_action': 'logout_account'})
    assert 'terminal=true confirms verified logout' in guidance
    assert 'If terminal=false' in guidance
    assert 'did not reach a verified login_page' not in guidance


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
            runner._write_json(paths['store_action_result'], {'ok': True, 'action': 'logout_account', 'executed': True})
            return SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: _post_action_capture(paths, page_type='login_page')),
            patch.object(runner, '_run_windows_store_page_action', fake_store_action),
            patch.object(runner, '_completion_blocker', lambda paths, run_id='': ''),
            patch.object(recording, 'apply_recorded_run', lambda *args, **kwargs: {'ok': True, 'run_id': args[0]}),
            patch.object(runner, '_publish_launch_notice_if_needed', lambda *args, **kwargs: {'ok': True, 'sent': False}),
            patch.object(runner.arsenal_session_lifecycle, 'mark_business_durable'),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, {'completed_categories': list(runner.TARGET_CATEGORIES)})
            _prime_current_grid(paths)

            result = _run_catalog_action('logout_account', {'run_id': 'run-1'})

            assert result['status'] == 'store_page_action_executed'
            assert result['terminal'] is True
            assert result['apply_result']['ok'] is True


def test_catalog_logout_after_existing_apply_retries_only_launch_notice() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        def fake_store_action(paths, command_path):
            runner._write_json(paths['store_action_result'], {'ok': True, 'action': 'logout_account', 'executed': True})
            return SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')

        notice_calls: list[tuple[str, dict[str, object]]] = []

        def fake_publish(paths, run_id, apply_result):
            notice_calls.append((run_id, dict(apply_result)))
            return {'ok': True, 'sent': False, 'pending_approval': True, 'status': 'pending'}

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: _post_action_capture(paths, page_type='login_page')),
            patch.object(runner, '_run_windows_store_page_action', fake_store_action),
            patch.object(runner, '_finalize_completed_catalog_run', side_effect=AssertionError('must not reapply')),
            patch.object(runner, '_publish_launch_notice_if_needed', fake_publish),
            patch.object(runner.arsenal_session_lifecycle, 'mark_business_durable'),
        ):
            paths = runner.artifact_paths('run-already-applied')
            runner._write_json(paths['final_apply'], {'ok': True, 'run_id': 'run-already-applied', 'record_count': 8})
            _prime_current_grid(paths)

            result = _run_catalog_action('logout_account', {'run_id': 'run-already-applied'})

            assert result['terminal'] is True
            assert result['apply_result']['record_count'] == 8
            assert result['launch_notice_result']['status'] == 'pending'
            assert notice_calls == [('run-already-applied', {
                'ok': True,
                'run_id': 'run-already-applied',
                'record_count': 8,
            })]


def test_catalog_page_exit_is_allowed_after_existing_apply() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        def fake_store_action(paths, command_path):
            runner._write_json(paths['store_action_result'], {'ok': True, 'action': 'coordinate_click', 'executed': True})
            return SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: _post_action_capture(paths, page_type='garage')),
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
            runner._write_json(paths['store_action_result'], {'ok': True, 'action': 'coordinate_click', 'executed': True})
            return SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: _post_action_capture(paths, page_type='lobby_page')),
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


@patch.object(runner, '_capture_backend_ledger_frame', new=lambda paths, capture: {'ok': True, 'screenshot_path': 'unit-frame', 'image_size': [2000, 1600], 'words': []})
def test_catalog_action_accepts_end_of_results_for_discount_boundary() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
                patch.object(runner, '_observe_current_page', lambda paths: _post_action_capture(paths, page_type='shop_page')),
        ):
            paths = runner.artifact_paths('run-1')
            runner._save_scan_state(paths, _verified_category_state(
                'discount', completed_categories=['activity_offer', 'hot'],
                category_scroll_counts={'discount': 1},
                category_last_actions={'discount': 'scroll_store'},
            ))

            complete_result = _run_catalog_action('category_complete', {
                'run_id': 'run-1',
                'source_category': '优惠',
                'boundary_status': 'end_of_results',
            })
            assert complete_result['status'] == 'category_completed'
            assert runner._load_scan_state(paths)['completed_categories'] == ['activity_offer', 'discount', 'hot']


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
            patch.object(runner, '_observe_current_page', lambda paths, _unused=False: _post_action_capture(paths, page_type='login_page')),
            patch.object(runner, '_run_windows_store_page_action', lambda paths, command_path: SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')),
            patch.object(gate, 'PENDING_PATH', root / 'pending.json'),
                patch.object(gate, 'LOCK_PATH', root / 'gate.lock'),
                patch.object(gate, 'send_group_reply', fake_send_group_reply),
                patch.object(runner.arsenal_session_lifecycle, 'mark_business_durable'),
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
                    'run_id': 'run-launch-notice', 'product_title': title, 'labels': [], 'contents': [],
                    'price_text': price, 'is_family_product': False, 'remaining_delist_time': '', 'source_category': 'hot',
                })['ok'] is True
            paths = runner.artifact_paths('run-launch-notice')
            runner._save_scan_state(paths, {'completed_categories': list(runner.TARGET_CATEGORIES)})
            _prime_current_grid(paths)

            result = _run_catalog_action('logout_account', {'run_id': 'run-launch-notice'})

            assert result['apply_result']['ok'] is True
            assert result['launch_notice_result']['sent'] is False
            assert result['launch_notice_result']['pending_approval'] is True
            assert [item[0] for item in sent] == ['1072756612']
            preview = sent[0][1]
            notice = preview.split('[预览待确认]\n', 1)[1].split('\n\n534612161', 1)[0]
            assert notice.startswith('【铁血军火库｜新品上架】'), notice
            assert 'X M60：¥196' in notice, notice
            assert '内容：X M60、涂装/外观 x1。' in notice, notice
            assert 'MEDIA:' in notice, notice
            assert '完整新品上架' not in notice, notice
            assert sent[0][2]['source'] == 'ironblood_arsenal_launch_notice_preview'
            assert sent[0][2]['dedupe_ttl_seconds'] == 86400
            assert paths['launch_notice'].read_text(encoding='utf-8') == notice

            repeat = runner._publish_launch_notice_if_needed(paths, 'run-launch-notice', result['apply_result'])

            assert repeat['reason'] == 'already_prepared'
            assert len(sent) == 1


def test_catalog_update_runner_submits_before_any_windows_desktop_effect() -> None:
    calls: list[str] = []

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', root / 'active_run.json'),
            patch.object(runner, '_run_windows_login', side_effect=AssertionError('AIR must not login')),
            patch.object(runner, '_capture_main_control_first_post_login_frame', side_effect=AssertionError('AIR must not capture')),
            patch.object(runner, 'submit_catalog_session', lambda _dispatch, capture: calls.append('submit_catalog_session') or {'submitted': True, 'reason': 'submitted_to_air_mcp'} if capture == {} else (_ for _ in ()).throw(AssertionError('first capture must be empty'))),
        ):
            dispatch = runner.build_dispatch(
                run_id='run-1', email='test@example.com', password='dummy-password',
            )
            paths = runner.artifact_paths('run-1')
            paths['task_root'].mkdir(parents=True, exist_ok=True)
            result = runner.run_login_and_submit(dispatch, wait_launch_seconds=1)
            status = json.loads(paths['status'].read_text(encoding='utf-8'))

    assert result['submitted'] is True
    assert result['desktop_bootstrap_owner'] == 'windows_native_owner'
    assert status['first_capture_ready'] is False
    assert calls == ['submit_catalog_session']


def test_catalog_submit_timeout_preserves_binding_for_late_gateway_acceptance() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', root / 'active_run.json'),
            patch.object(runner, '_credentials_for_run', lambda _run_id, server='asia': ('test@example.com', 'dummy-password', server)),
            patch.object(runner, '_run_windows_login', lambda **kwargs: SimpleNamespace(returncode=0, stdout='', stderr='')),
            patch.object(runner, '_capture_main_control_first_post_login_frame', lambda *_args: {'first_capture': {'screenshot_path': '/tmp/late.png'}}),
            patch.object(runner, '_save_catalog_capture'),
            patch.object(runner, 'submit_catalog_session', return_value={
                'submitted': False,
                'submission_state': 'unconfirmed',
                'reason': 'persistent_unavailable',
                'candidate_run_id': 'turn-late-submit',
            }),
        ):
            paths = runner.artifact_paths('late-submit')
            paths['task_root'].mkdir(parents=True, exist_ok=True)
            runner.arsenal_session_lifecycle.acquire_run(
                'late-submit', artifact_root=paths['task_root'])
            runner.arsenal_session_lifecycle.bind_session_identity('late-submit', {
                'exists': True,
                'key': runner.CATALOG_SESSION_KEY_PREFIX,
                'agentId': 'qqmanageragent',
                'sessionId': 'session-late',
                'lifecycleRevision': 'revision-late',
            })
            result = runner.run_login_and_submit(runner.build_dispatch(run_id='late-submit', email='a', password='b'))
            assert result['submitted'] is False
            assert result['session']['submission_state'] == 'unconfirmed'
            assert runner.active_run_id() == 'late-submit'
            lifecycle_record = runner.arsenal_session_lifecycle.load_record('late-submit')
            assert lifecycle_record['state'] == 'TURN_RUNNING'
            assert lifecycle_record['openclaw_run_id'] == 'turn-late-submit'
            assert lifecycle_record['turn']['submission_state'] == 'unconfirmed'
            assert 'failure_reason' not in lifecycle_record
            status = json.loads(runner.artifact_paths('late-submit')['status'].read_text())
            assert not status.get('terminal')
            # A terminal action, not the missing acknowledgement, releases it.
            runner.clear_active_run('another-run')
            assert runner.active_run_id() == 'late-submit'
            runner.clear_active_run('late-submit')
            assert runner.active_run_id() == ''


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
    assert text.count(runner.CATALOG_CATEGORY_PROGRESS_CONTRACT) == 1
    required = [
        'until terminal=true', 'newest same-frame grid image',
        'settle activity_offer -> hot -> discount -> tank -> container', 'category_complete',
        'left-rail target control', 'central category title', 'orange-highlighted',
        'popup must be resolved before any shop action',
        'no visible price means unknown currency',
        'non-payment view/details control',
        'provisional 推送/push',
        'Push never settles a matching shop card',
        'Explicit non-USD/gold/free or news/task popup: close X',
        'Never click or scroll the page behind it',
        'Verify the orange rail/category', 'boundary', 'wheel_delta=-1800',
        'small positive steps (e.g. +240)',
        'coordinate_click with click_subject.kind=product_card',
        'Hot: only a SAME-CARD VISIBLE USD 优选礼包/独家特供/必备礼包',
        'recording_product 只能抄录最新详情图本身',
        '金币/免费成员只算已遍历位置，绝不写入目录',
        'recording_structure', 'all_visible_family', 'paged_family',
        'verified logout',
        '降落伞吊箱=活动优惠/activity_offer',
        '禁止把降落伞吊箱当作当红爆款',
        '闪光切面钻石=当红爆款/hot',
    ]
    assert all(phrase in text for phrase in required)
    assert 'NO_REPLY' not in text
    assert text.count('降落伞吊箱=活动优惠') == 1
    assert '降落伞吊箱=当红爆款' not in text
    assert 'otherwise only scroll_store' not in text
    assert 'ordinary uses is_family_product=false and title+USD' not in text
    assert 'this is model judgment' in text
    assert 'backend OCR gate' not in text
    assert len(text) <= 5500
    assert text.count(runner.CATALOG_CLICK_RECOVERY_CONTRACT) == 1
    assert text.count('One QQMA turn:') == 1
    assert 'open_product_detail' not in text
    assert 'its own price BELOW the artwork' not in text
    assert 'A price ABOVE a title belongs to the PREVIOUS card' not in text
    assert 'Complete = title plus own below-title status visible' not in text
    assert 'Bottom-clipped/occluded => scroll_store' not in text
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
    assert 'Use coordinate_click for controls' in guidance
    assert 'model-selected rail icon' in guidance
    assert 'open_product_detail for cards' in guidance
    assert "finish this page's current-category USD cards, then category_complete" in guidance
    assert 'do not open next-section cards' in guidance
    assert '降落伞吊箱=活动优惠/activity_offer' in guidance
    assert '禁止把降落伞吊箱当作当红爆款' in guidance
    assert '闪光切面钻石=当红爆款/hot' in guidance
    assert 'otherwise use scroll_store with wheel_delta=-1800' not in guidance


def test_catalog_system_prompt_uses_only_the_restored_action_protocol() -> None:
    prompt = openclaw_persistent_backend._extra_system_prompt_for_payload({
        'task_type': 'arsenal_catalog_update_dispatch',
    })
    assert 'observe_shop_viewport' not in prompt
    assert 'wheel_delta=-1800' in prompt
    assert 'nonzero integer wheel_delta within [-1800,1800]' in prompt
    assert 'small positive steps (e.g. +240)' in prompt
    assert 'Reverse recovery remains available while the ledger is unresolved' in prompt
    assert 'scroll_store accepts action+page_type+wheel_delta=-1800+reason' not in prompt
    assert 'one continuous turn' in prompt
    assert 'orange-selected rail icon and central category title' in prompt
    for removed in ('select_category', 'confirm_category', 'inventory_viewport', 'resolve_non_usd_detail', 'wheel_delta=-900'):
        assert removed not in prompt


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
    screenshot = r'D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\run\detail.png'
    capture = {'screenshot_path': screenshot, 'metadata_path': 'detail.json'}
    with (
        patch.object(runner, '_visual_grid_for_screenshot', return_value={'ok': True, 'grid_json': 'detail_grid.json'}),
    ):
        bound = runner._bind_product_detail_candidate({}, capture, {'source_category': '优惠'})

    assert bound['screenshot_path'] == screenshot
    assert bound['grid_json'] == 'detail_grid.json'
    assert bound['page_type'] == 'product_detail_page'
    assert bound['source_category'] == 'discount'


def test_catalog_update_scroll_store_normalizes_tiny_forward_delta_at_action_owner() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)):
        paths = runner.artifact_paths('scroll-normalized')
        _prime_current_grid(paths)
        runner._save_scan_state(paths, _verified_category_state('hot'))
        captured: dict[str, object] = {}

        def execute(_paths: dict[str, Path], command_path: Path) -> SimpleNamespace:
            captured.update(json.loads(command_path.read_text(encoding='utf-8')))
            return SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')

        with (
            patch.object(runner, '_run_windows_store_page_action', execute),
            patch.object(runner, '_observe_current_page', lambda *_args, **_kwargs: _post_action_capture(paths, page_type='shop_page')),
            patch.object(runner, '_capture_backend_ledger_frame', return_value={
                'ok': True, 'screenshot_path': 'scroll-frame.png',
                'image_size': [1280, 960], 'words': [],
            }),
        ):
            result = runner.run_catalog_action('scroll_store', {
                'run_id': 'scroll-normalized', 'page_type': 'shop_page',
                'wheel_delta': -240, 'reason': 'scan forward',
            })

        assert result['ok'] is True
        assert captured['agent_decision']['wheel_delta'] == -1800
        assert runner._load_scan_state(paths)['category_last_scroll_delta']['hot'] == -1800


@patch.object(runner, '_capture_backend_ledger_frame', new=lambda paths, capture: {'ok': True, 'screenshot_path': 'unit-frame', 'image_size': [2000, 1600], 'words': []})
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
                    lambda _paths, _command_path: events.append('action') or SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr=''),
                ),
                patch.object(
                    runner,
                    '_observe_current_page',
                    lambda _paths, _unused=False: events.append('stable_capture') or _post_action_capture(paths, page_type='shop_page'),
                ),
            ):
                paths = runner.artifact_paths('run-1')
                _prime_current_grid(paths)
                if action == 'scroll_store':
                    runner._save_scan_state(paths, _verified_category_state('hot'))
                request = {'run_id': 'run-1', **payload}
                if action == 'coordinate_click':
                    request['grid_json'] = str(runner._current_capture_grid_path(paths))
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
            'visual_grid': {'ok': True, 'grid_json': str(root / 'fresh-post-action_qqma_grid.json')},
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
                lambda _paths, _command_path: events.append('action') or SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr=''),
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
            lambda paths, command_path: commands.append(json.loads(command_path.read_text(encoding='utf-8'))) or SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr=''),
        ), patch.object(runner, '_observe_current_page', lambda _paths, _unused=False: _post_action_capture(_paths, page_type='garage_page')):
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
        'grid_json': '/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/run/current_grid.json',
        'grid_cell': 'R05C02',
    })
    assert command['agent_decision']['grid_json'] == r'D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\run\current_grid.json'


def test_catalog_bridge_converts_windows_capture_path_for_openclaw_runtime() -> None:
    fact = runner._source_fact(
        r'D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\run\current.png',
        source='test',
        role='grid_cell_selection',
    )
    assert fact['path'] == '/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/run/current.png'


def test_catalog_model_image_injection_uses_only_the_current_grid_from_same_capture() -> None:
    facts = [
        {'path': '/mnt/d/current.png', 'mimeType': 'image/png', 'role': 'legacy_clean'},
        {'path': '/mnt/d/current_grid.png', 'mimeType': 'image/png', 'role': 'grid_cell_selection'},
    ]
    visual_grid = {
        'ok': True,
        'grid_json': r'D:\OpenClawWorkspaces\AlyxInteractionRuntime\current_grid.json',
        'overlay_image': r'D:\OpenClawWorkspaces\AlyxInteractionRuntime\current_grid.png',
    }

    with patch.object(runner, 'source_facts_for_capture', lambda _capture: (facts, visual_grid)):
        bridge = runner.bridge_for_capture({'screenshot_path': 'unused'})
        _text, dispatch_facts = runner.dispatch_message({'run_id': 'run-1'}, {'screenshot_path': 'unused'})

    assert [item['role'] for item in bridge['images']] == ['grid_cell_selection']
    assert [item['role'] for item in dispatch_facts] == ['grid_cell_selection']
    assert bridge['images'][0]['path'] == '/mnt/d/current_grid.png'
    assert dispatch_facts[0]['path'] == '/mnt/d/current_grid.png'


def test_catalog_normal_rejected_and_recording_bridges_emit_one_grid_image() -> None:
    capture = {
        'screenshot_path': '/mnt/d/current.png',
        'visual_grid': {
            'ok': True,
            'source_image': '/mnt/d/current_clean.png',
            'overlay_image': '/mnt/d/current_grid.png',
        },
    }
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)):
        paths = runner.artifact_paths('one-grid')
        runner._write_json(paths['page_fact'], capture)
        normal = runner.bridge_for_capture(capture)
        rejected = runner.recording_product_tool_result({'run_id': 'one-grid', 'ok': False, 'recorded': False})
        recorded = runner.recording_product_tool_result({'run_id': 'one-grid', 'ok': True, 'recorded': True})

    bridges = [normal, rejected['_openclaw_tool_result_bridge'], recorded['_openclaw_tool_result_bridge']]
    for bridge in bridges:
        assert [image['role'] for image in bridge['images']] == ['grid_cell_selection']
        assert [image['path'] for image in bridge['images']] == ['/mnt/d/current_grid.png']


def test_model_grid_image_keeps_clean_and_raw_capture_private() -> None:
    capture = {'screenshot_path': '/mnt/d/window.png', 'visual_grid': {
        'ok': True, 'original_source_image': '/mnt/d/window.png',
        'source_image': '/mnt/d/window_qqma_client.png',
        'overlay_image': '/mnt/d/window_qqma_grid.png',
        'coordinate_origin_offset': [13, 58],
    }}
    facts, _ = runner.source_facts_for_capture(capture)
    assert [fact['path'] for fact in facts] == ['/mnt/d/window_qqma_grid.png']
    assert capture['visual_grid']['original_source_image'] == '/mnt/d/window.png'
    assert capture['visual_grid']['source_image'] == '/mnt/d/window_qqma_client.png'
    del capture['visual_grid']['source_image']
    facts, _ = runner.source_facts_for_capture(capture)
    assert [fact['path'] for fact in facts] == ['/mnt/d/window_qqma_grid.png']


def test_catalog_grid_generation_keeps_native_windows_capture_path() -> None:
    capture_path = r'D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\run\current.png'
    observed: list[str] = []

    def fake_visual_grid(path: str) -> dict:
        observed.append(path)
        return {
            'ok': True,
            'grid_json': r'D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\run\current_qqma_grid.json',
            'overlay_image': r'D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\run\current_qqma_grid.png',
        }

    with patch.object(runner, '_visual_grid_for_screenshot', fake_visual_grid):
        facts, visual_grid = runner.source_facts_for_capture({'screenshot_path': capture_path})

    assert observed == [capture_path]
    assert [fact['path'] for fact in facts] == ['/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/run/current_qqma_grid.png']
    assert visual_grid['grid_json'] == r'D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\run\current_qqma_grid.json'


def test_catalog_submit_uses_air_mcp_and_retains_backend_session() -> None:
    bound: list[dict[str, str]] = []
    submitted: list[dict] = []

    def submit(payload: dict, **route) -> dict:
        submitted.append({'payload': dict(payload), **route})
        return {'task_id': 'air-task-catalog-1', 'status': {'state': 'pending'}}

    with (
        patch.object(runner.arsenal_session_lifecycle, 'bind_session_identity', side_effect=lambda run_id, identity: (bound.append(identity) or {'session_key': runner.arsenal_session_lifecycle.session_key_for_run(run_id)})),
        patch.object(runner.arsenal_session_lifecycle, 'mark_turn_submitted'),
        patch.object(runner, 'dispatch_message', return_value=('scan catalog', [])),
        patch.object(runner, '_terminal_result_from_history', return_value={}),
        patch.object(runner, 'active_snowluma_account_id', return_value='10001') as active_account,
        patch.object(runner, 'submit_air_model_task_via_mcp', side_effect=submit),
    ):
        result = runner.submit_catalog_session(
            runner.build_dispatch(run_id='run-1', email='test@example.com', password='dummy-password'),
            {'screenshot_path': ''},
        )
    assert bound == [{'backend': 'air_mcp'}]
    active_account.assert_called_once_with(require_ready=False)
    assert result['submitted'] is True
    assert result['run_id'] == 'air-task-catalog-1'
    assert submitted[0]['session_id'] == f'{runner.CATALOG_SESSION_KEY_PREFIX}:run-1'
    assert result['session_key'] == f'{runner.CATALOG_SESSION_KEY_PREFIX}:run-1'
    assert submitted[0]['message_id'] == 'arsenal-catalog:run-1'
    assert 'persistent_session_key' not in submitted[0]['payload']
    assert 'model' not in submitted[0]['payload']


def test_gateway_reset_waits_for_one_authoritative_ack() -> None:
    key = 'agent:qqmanageragent:arsenal-catalog-update'
    response = SimpleNamespace(returncode=0, stdout=json.dumps({'ok': True, 'key': key}), stderr='')
    with patch.object(session_cli.subprocess, 'run', return_value=response) as rpc:
        assert session_cli.reset_session(key, agent_id='qqmanageragent')['key'] == key
    rpc.assert_called_once()
    args = rpc.call_args.args[0]
    assert args[args.index('--timeout') + 1] == '300000'
    assert rpc.call_args.kwargs['timeout'] == 330


def test_catalog_abort_before_air_mcp_submit_prevents_late_model_submission() -> None:
    terminal = {'ok': True, 'status': 'aborted_by_qqma', 'terminal': True}
    with patch.object(runner, '_terminal_result_from_history', side_effect=[None, terminal]), \
            patch.object(runner.arsenal_session_lifecycle, 'bind_session_identity') as bind, \
            patch.object(runner, 'submit_air_model_task_via_mcp') as submit:
        try:
            runner.submit_catalog_session(runner.build_dispatch(run_id='cancelled-run', email='a', password='b'), {'screenshot_path': ''})
        except RuntimeError as exc:
            assert str(exc) == 'catalog_session_bootstrap_cancelled'
        else:
            raise AssertionError('aborted bootstrap must not submit a new model turn')
    bind.assert_called_once_with('cancelled-run', {'backend': 'air_mcp'})
    submit.assert_not_called()


def test_catalog_bootstrap_exception_preserves_existing_abort_without_logout() -> None:
    terminal = {'ok': True, 'status': 'aborted_by_qqma', 'terminal': True}
    with tempfile.TemporaryDirectory() as tmp, \
            patch.object(runner, '_terminal_result_from_history', return_value=terminal), \
            patch.object(runner, '_run_windows_store_page_action') as execute:
        paths = {'status': Path(tmp) / 'status.json'}
        result = runner._bootstrap_failure(paths, 'cancelled-run', stage='session_bootstrap',
                                           exc=RuntimeError('catalog_session_bootstrap_cancelled'), login_succeeded=True)
        assert result == terminal
        assert json.loads(paths['status'].read_text()) == terminal
        execute.assert_not_called()


def test_bootstrap_failure_never_clicks_logout_from_loading_or_unknown_page() -> None:
    for page_type in ('loading_page', 'unknown'):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(runner, '_terminal_result_from_history', return_value={}), \
                patch.object(runner, '_observe_current_page', return_value={'page_type': page_type}), \
                patch.object(runner, '_save_catalog_capture'), \
                patch.object(runner, '_run_windows_store_page_action') as execute, \
                patch.object(runner, '_finish_pre_submit_lifecycle', return_value=True), \
                patch.object(runner, 'clear_active_run'), \
                patch.object(runner, 'write_runner_status', side_effect=lambda _path, value: dict(value)) as write_status:
            root = Path(tmp)
            paths = {'status': root / 'runner_status.json', 'command': root / 'command.json'}
            runner._bootstrap_failure(paths, 'run-unsafe-page', stage='session_bootstrap',
                                      exc=RuntimeError('failed'), login_succeeded=True)
            status = write_status.call_args.args[1]
        execute.assert_not_called()
        assert status['verified_logout']['attempted'] is False
        assert status['verified_logout']['precondition_page_type'] == page_type
        assert status['verified_logout']['skipped_reason'] == 'logout_requires_verified_stable_home_page'


def test_gateway_reset_lost_ack_is_ambiguous_and_never_retried() -> None:
    key = 'agent:qqmanageragent:arsenal-catalog-update'
    failures = [
        SimpleNamespace(returncode=1, stdout='', stderr='gateway timeout after 300000ms'),
        session_cli.subprocess.TimeoutExpired('openclaw', 330),
    ]
    for failure in failures:
        kwargs = {'side_effect': failure} if isinstance(failure, Exception) else {'return_value': failure}
        with patch.object(session_cli.subprocess, 'run', **kwargs) as rpc:
            try:
                session_cli.reset_session(key, agent_id='qqmanageragent')
            except RuntimeError as exc:
                assert 'gateway_sessions_reset_ambiguous_commit' in str(exc)
                assert 'do not retry reset' in str(exc)
            else:
                raise AssertionError('lost reset acknowledgement must block continuation')
        rpc.assert_called_once()


def test_gateway_reset_rejects_wrong_returned_key() -> None:
    response = SimpleNamespace(returncode=0, stdout=json.dumps({'ok': True, 'key': 'wrong'}), stderr='')
    with patch.object(session_cli.subprocess, 'run', return_value=response):
        try:
            session_cli.reset_session('agent:qqmanageragent:arsenal-catalog-update', agent_id='qqmanageragent')
        except RuntimeError as exc:
            assert str(exc) == 'gateway_sessions_reset_key_mismatch'
        else:
            raise AssertionError('wrong reset key must fail closed')


def test_catalog_update_submit_fails_closed_on_air_mcp_failure() -> None:
    with patch.object(runner, '_terminal_result_from_history', return_value={}), \
            patch.object(runner.arsenal_session_lifecycle, 'bind_session_identity'), \
            patch.object(runner, 'active_snowluma_account_id', return_value='10001'), \
            patch.object(runner, 'submit_air_model_task_via_mcp', side_effect=RuntimeError('mcp failed')):
        try:
            runner.submit_catalog_session(runner.build_dispatch(run_id='run-mcp', email='a', password='b'), {'screenshot_path': ''})
        except RuntimeError as exc:
            assert str(exc) == 'mcp failed'
        else:
            raise AssertionError('AIR MCP failure must block catalog continuation')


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


def test_catalog_update_active_marker_persists_epoch_and_runner_identity() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        active = root / 'active_run.json'
        lifecycle_root = root / 'lifecycle'
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', active),
            patch.object(runner.arsenal_session_lifecycle, 'ACTIVE_RUN_PATH', active),
            patch.object(runner.arsenal_session_lifecycle, 'LIFECYCLE_ROOT', lifecycle_root),
            patch.object(runner.arsenal_session_lifecycle, 'LEASE_PATH', lifecycle_root / 'lease.json'),
            patch.object(runner.arsenal_session_lifecycle, 'LOCK_PATH', lifecycle_root / 'lock'),
        ):
            record = runner.arsenal_session_lifecycle.acquire_run('run-identity')
            paths = runner.artifact_paths('run-identity')
            runner.set_active_run('run-identity', paths)
            identity = runner.arsenal_session_lifecycle.bootstrap_process_identity()
            runner.arsenal_session_lifecycle.register_bootstrap_process('run-identity', identity=identity)
            marker = json.loads(active.read_text(encoding='utf-8'))

    assert marker['run_id'] == 'run-identity'
    assert marker['lifecycle_epoch'] == record['lifecycle_epoch']
    assert marker['runner_process']['pid'] == identity['pid']
    assert marker['runner_process']['start_ticks'] == identity['start_ticks']
    assert marker['runner_process']['boot_id'] == identity['boot_id']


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
    run_id = 'arsenal-catalog-update-resume-test'
    persisted_key = f'{runner.CATALOG_SESSION_KEY_PREFIX}:{run_id}'
    with (
        patch.object(runner.arsenal_session_lifecycle, 'load_record', return_value={'session_key': persisted_key}),
        patch('alyx_interaction_runtime.app.model_backend.generate_reply', side_effect=AssertionError('must not submit')),
    ):
        result = runner.resume_catalog_session(run_id)

    assert result == {
        'submitted': False,
        'run_id': 'arsenal-catalog-update-resume-test',
        'session_key': f'{runner.CATALOG_SESSION_KEY_PREFIX}:arsenal-catalog-update-resume-test',
        'reason': 'catalog_single_turn_only',
    }


def test_direct_qqma_flow_sessions_are_fresh_distinct_and_agent_owned() -> None:
    catalog_keys = {
        runner.arsenal_session_lifecycle.session_key_for_run(run_id)
        for run_id in ('catalog-a', 'catalog-b')
    }
    recharge_keys = {
        qqma_recharge_dispatcher._recharge_session_key_for_order(order_id)
        for order_id in ('order-a', 'order-b')
    }
    assert catalog_keys == {
        f'{runner.CATALOG_SESSION_KEY_PREFIX}:catalog-a',
        f'{runner.CATALOG_SESSION_KEY_PREFIX}:catalog-b',
    }
    assert recharge_keys == {'agent:qqmanageragent:qqma-recharge'}
    assert catalog_keys.isdisjoint(recharge_keys)
    assert runner.CATALOG_SESSION_KEY_PREFIX == 'agent:qqmanageragent:arsenal-catalog-update-v2'
    assert all(key.startswith('agent:qqmanageragent:') for key in catalog_keys)


def test_catalog_grid_artifact_converts_windows_path_for_wsl_runtime() -> None:
    with patch.object(qqma_recharge_login_worker.os, 'name', 'posix'), \
            patch.object(qqma_recharge_login_worker, 'Path', PurePosixPath):
        path = qqma_recharge_login_worker._local_artifact_path(
            r'D:\OpenClawWorkspaces\AlyxInteractionRuntime\artifacts\run\current.png'
        )

    assert str(path) == '/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/artifacts/run/current.png'


def test_catalog_grid_artifact_remaps_host_path_to_container_artifact_root() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        artifact_root = Path(tmp) / 'artifacts'
        expected = artifact_root / 'qqma_recharge_runs' / 'task' / 'frame.png'
        expected.parent.mkdir(parents=True)
        expected.write_bytes(b'png')
        with patch.object(qqma_recharge_login_worker, 'get_artifact_root', lambda: artifact_root):
            path = qqma_recharge_login_worker._local_artifact_path(
                r'Z:\missing-instance\artifacts\qqma_recharge_runs\task\frame.png'
            )

    assert path == expected


def _synthetic_family_ocr_capture() -> dict:
    words = []
    for x, price, quantity in ((300, '$49.99', 'X20'), (600, '$39.99', 'X15'), (900, '$27.99', 'X10')):
        words.append({'text': price, 'left': x, 'top': 1280, 'width': 100, 'height': 40, 'confidence': 99})
        words.append({'text': quantity, 'left': x + 15, 'top': 1360, 'width': 60, 'height': 40, 'confidence': 99})
    words.append({'text': 'x1-3', 'left': 500, 'top': 800, 'width': 80, 'height': 30, 'confidence': 99})
    return {'page_type': 'product_detail_page', 'image_size': [2000, 1600], 'ocr_words': words}


def test_brennos_all_visible_eight_usd_members_commit_and_settle_matching_ledger() -> None:
    # Model-transcribed facts from run 004209Z / detail 005216Z. No OCR family classifier.
    tiers = [(1, '$2.99'), (2, '$5.99'), (3, '$8.99'), (5, '$9.99'),
             (7, '$19.99'), (10, '$27.99'), (15, '$39.99'), (20, '$49.99')]
    members = [{'title': f'Brennos集装箱 x{quantity}', 'price_text': price, 'remaining_delist_time': ''}
               for quantity, price in tiers]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
              patch.object(recording, 'RUNS_ROOT', root / 'records')):
            paths = runner.artifact_paths('brennos-all-visible')
            ledger = [{'key': f'discount|tier-{index}', 'evidence_id': f'tier-{index}',
                       'source_category': 'discount', 'price_text': member['price_text'],
                       'ocr_title_candidates': [member['title']], 'disposition': 'requires_detail',
                       'screenshots': ['shop.png']} for index, member in enumerate(members)]
            ledger.append({'key': 'discount|other', 'evidence_id': 'other',
                           'source_category': 'discount', 'price_text': '$8.99',
                           'ocr_title_candidates': ['同价其他商品'], 'disposition': 'requires_detail',
                           'screenshots': ['shop.png']})
            runner._save_scan_state(paths, _verified_category_state('discount', backend_usd_ledger=ledger))
            result = recording.record_product({
                'run_id': 'brennos-all-visible', 'source_category': 'discount',
                'product_title': 'Brennos集装箱 x1',
                'family_title': 'Brennos集装箱系列', 'family_base_title': 'Brennos集装箱',
                'is_family_product': True,
                'family_display_mode': 'all_visible', 'family_members': members, 'remaining_delist_time': '',
                'reason': 'Eight simultaneous visible quantity selectors and USD prices; header defaults to x1.',
            })
            assert result['recorded'] is True
            assert len(result['confirmed_family_members']) == 8
            runner.recording_product_tool_result(result)
            state = runner._load_scan_state(paths)
            assert [row['disposition'] for row in state['backend_usd_ledger']] == ['recorded'] * 8 + ['requires_detail']
            for member in members:
                assert recording.run_already_recorded_product(
                    'brennos-all-visible', source_category='discount',
                    product_title=member['title'], price_text=member['price_text'])
            assert not recording.run_already_recorded_product(
                'brennos-all-visible', source_category='discount',
                product_title='Brennos集装箱 x3', price_text='$49.99')


def test_all_visible_top_level_price_is_rejected_at_recording_schema_boundary() -> None:
    payload = {
        'product_title': '博格科技系列',
        'price_text': '$12.99',
        'is_family_product': True,
        'family_display_mode': 'all_visible',
        'family_members': [],
        'remaining_delist_time': '',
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
            payload = {
                'source_category': 'discount', 'product_title': '普通商品', 'price_text': '$8.99', 'remaining_delist_time': '',
            }
            payload['layout_evidence'] = _recording_layout(payload)
            result = runner.validate_recording_product_against_current_detail('run-family', payload)
    assert result == {'ok': True}


def test_recording_category_is_bound_by_backend_and_conflicts_are_rejected():
    with tempfile.TemporaryDirectory() as tmp:
        paths, capture = _family_detail_fixture(Path(tmp))
        runner._write_json(paths['page_fact'], capture)
        runner._write_json(paths['last_product_detail_capture'], capture)
        with patch.object(runner, 'artifact_paths', return_value=paths):
            payload = {'product_title': '普通商品', 'price_text': '$8.99', 'remaining_delist_time': ''}
            payload['layout_evidence'] = _recording_layout(payload)
            assert runner.validate_recording_product_against_current_detail('run-family', payload) == {'ok': True}
            assert payload['source_category'] == 'discount'
            payload['source_category'] = 'tank'
            assert runner.validate_recording_product_against_current_detail('run-family', payload) == {
                'ok': False, 'reason': 'recording_category_must_match_bound_detail',
            }
    resolved = runner._resolve_catalog_semantics('coordinate_click', {
        'page_type': 'product_detail_page', 'grid_cell': 'R08C20:2',
    }, {'current_category': 'discount'}, {})
    assert resolved['source_category'] == 'discount'


def test_catalog_family_recording_does_not_read_capture_text():
    capture = {'ocr_words': [{'text': '$8.99'}]}
    assert 'ocr_words' not in capture or capture['ocr_words']


def test_catalog_detail_click_does_not_infer_family_from_reason_or_state():
    capture = {'page_type': 'product_detail_page'}
    state: dict[str, object] = {}
    result = runner._resolve_catalog_semantics('coordinate_click', {
        'page_type': 'product_detail_page', 'grid_cell': 'R02C02',
        'reason': 'family_next',
    }, state, capture)
    assert 'target_type' not in result
    assert '_family_control_blocker' not in result
    assert state == {}


def test_pending_family_blocks_category_exit_even_with_legacy_complete_flag() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_run_windows_store_page_action', side_effect=AssertionError('blocked exit must not click')),
        ):
            for complete, expected in ((False, 'family_recording_incomplete'), (True, 'family_recording_incomplete')):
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
                result = runner.run_catalog_action('category_complete', {
                    'run_id': run_id, 'source_category': 'discount',
                    'boundary_status': 'end_of_store', 'reason': 'exit with unfinished family',
                })
                assert result['status'] == expected


def test_successful_scan_action_tracks_only_category_progress() -> None:
    state: dict[str, object] = {}
    runner._mark_successful_category_scroll(state, 'discount', -1800)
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
        state = {'current_category': 'hot', 'completed_categories': [], 'visited_categories': ['activity_offer', 'hot']}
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
        state = {'current_category': 'container', 'completed_categories': ['activity_offer', 'hot', 'discount', 'tank']}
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



def test_required_hot_products_bypass_exact_match_without_invented_bottom_row_blocker() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        calls: list[str] = []
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(recording, 'run_already_recorded_product', return_value=True),
            patch.object(recording, 'find_existing_product', return_value={'sku': 'hot', 'name': '优选礼包', 'usd_price': 2.99}),
            patch.object(runner, '_observe_current_page', lambda _paths: _post_action_capture(_paths, page_type='product_detail_page')),
            patch.object(runner, '_run_windows_store_page_action', lambda _paths, _command: calls.append('clicked') or SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')),
        ):
            paths = runner.artifact_paths('required-hot')
            runner._save_scan_state(paths, _verified_category_state('hot'))
            _prime_current_grid(paths)
            selected_key = _selected_product(
                paths, category='hot', title='优选礼包', price_text='$2.99', grid_cell='R04C06', disposition='forced_detail',
            )
            clicked = _run_catalog_action('open_product_detail', {'run_id': 'required-hot', **selected_key, 'grid_cell': 'R04C06'})
            _prime_current_grid(paths, stamp='20260908T120001Z')
            required_key = _selected_product(
                paths, category='hot', title='必备礼包', price_text='$0.99', grid_cell='R15C06', disposition='forced_detail',
            )
            blocked = _run_catalog_action('open_product_detail', {'run_id': 'required-hot', **required_key, 'grid_cell': 'R15C06'})
    assert clicked['status'] == 'store_page_action_executed'
    assert calls == ['clicked', 'clicked']
    assert blocked['status'] == 'store_page_action_executed'


def test_hot_completion_does_not_require_names_that_may_be_non_usd() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        paths = runner.artifact_paths('hot-completion')
        paths['task_root'].mkdir(parents=True, exist_ok=True)
        with patch.object(recording, 'RUNS_ROOT', root / 'runs'):
            runner._save_scan_state(paths, {'completed_categories': list(runner.TARGET_CATEGORIES), 'observed_existing_products': [{'sku': 'seen', 'category': 'hot'}]})
            assert runner._completion_blocker(paths, run_id='hot-completion') == ''


@patch.object(runner, '_capture_backend_ledger_frame', new=lambda paths, capture: {'ok': True, 'screenshot_path': 'unit-frame', 'image_size': [2000, 1600], 'words': []})
def test_hot_completion_is_not_blocked_by_unseen_static_product_names() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        run_id = 'hot-missing-detail'
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(recording, 'RUNS_ROOT', root / 'runs'),
        ):
            paths = runner.artifact_paths(run_id)
            runner._save_scan_state(paths, _verified_category_state(
                'hot',
                completed_categories=['activity_offer'],
                observed_existing_products=[{
                    'sku': 'known-required-hot',
                    'category': 'hot',
                    'name': '必备礼包',
                    'usd_price': 0.99,
                }],
                category_last_scroll_delta={'hot': -1800},
            ))
            for title, price in [('优选礼包', '$2.99'), ('独家特供', '$1.99')]:
                assert recording.record_product({
                    'run_id': run_id,
                    'product_title': title,
                    'labels': [],
                    'contents': [],
                    'price_text': price,
                    'is_family_product': False,
                    'remaining_delist_time': '',
                    'source_category': 'hot',
                })['ok']

            result = _run_catalog_action('category_complete', {
                'run_id': run_id,
                'source_category': 'hot',
                'boundary_status': 'bottom',
            })

            assert runner._completion_blocker(paths, run_id=run_id) == 'scan_incomplete'
            assert result['status'] == 'category_completed'
            assert 'required_hot_detail_progress' not in result['_openclaw_tool_result_bridge']['text_payload']['decision']['scan_progress']


def test_hot_required_names_only_bypass_skip_after_visible_usd_open_selection() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        run_id = 'hot-detail-identity'
        with patch.object(recording, 'RUNS_ROOT', root / 'runs'):
            for title, price, category in [
                ('优选礼包', '$2.99', 'hot'),
                ('独家特供', '$1.99', 'hot'),
                ('必备礼包订阅', '$0.99', 'hot'),
                ('必备礼包', '$0.99', 'discount'),
            ]:
                assert recording.record_product({
                    'run_id': run_id,
                    'product_title': title,
                    'labels': [],
                    'contents': [],
                    'price_text': price,
                    'is_family_product': False,
                    'remaining_delist_time': '',
                    'source_category': category,
                })['ok']

            assert runner.HOT_REQUIRED_DETAIL_PRODUCTS == {'优选礼包', '独家特供', '必备礼包'}
            assert 'same-card visible usd' in runner.dispatch_message(
                {'run_id': run_id}, {'source_facts': [], 'visual_grid': {}}
            )[0].casefold()


def test_bootstrap_failure_and_spawn_failure_write_terminal_status_and_clear_only_own_claim() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'), patch.object(runner, 'ACTIVE_RUN_PATH', root / 'active.json'),
            patch.object(runner, '_credentials_for_run', return_value=('a', 'b', 'asia')),
            patch.object(runner, '_run_windows_login', return_value=SimpleNamespace(returncode=0, stdout='', stderr='')),
            patch.object(runner, '_capture_main_control_first_post_login_frame', side_effect=RuntimeError('capture failed')),
            patch.object(runner, '_observe_current_page', return_value={'page_type': 'garage_page'}),
            patch.object(runner, '_save_catalog_capture'),
            patch.object(runner, '_run_windows_store_page_action', return_value=SimpleNamespace(returncode=0, stdout='', stderr='')),
            patch.object(runner, '_capture_after_runner_action', return_value={'page_type': 'login_page'}),
        ):
            failed = runner.run_login_and_submit(runner.build_dispatch(run_id='bootstrap', email='a', password='b'))
            status = json.loads(runner.artifact_paths('bootstrap')['status'].read_text())
        assert failed['stage'] == 'session_bootstrap' and status['terminal'] is True and status['verified_logout']['verified'] is True
        assert not (root / 'active.json').exists()
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'), patch.object(runner, 'ACTIVE_RUN_PATH', root / 'active.json'),
            patch.object(runner, 'START_CLAIM_LOCK_PATH', root / 'claim.lock'), patch.object(runner, 'RUNTIME_CREDENTIAL_ROOT', root / 'credentials'),
            patch.object(runner, 'MAINTENANCE_PAUSE_PATH', root / 'no-pause.json'), patch.object(runner.subprocess, 'Popen', side_effect=OSError('spawn failed')),
        ):
            spawned = runner.start_catalog_update(run_id='spawn', email='a', password='b')
            spawn_status = json.loads(runner.artifact_paths('spawn')['status'].read_text())
        assert spawned['reason'] == 'catalog_runner_spawn_failed' and spawn_status['terminal'] is True
        assert not (root / 'active.json').exists()



def test_click_grid_validation_is_identical_for_all_pages() -> None:
    with patch.object(runner, 'artifact_paths', side_effect=AssertionError('invalid input must not bind state')):
        for cell in ('invalid', 'R03C02:0', 'R03C02:9'):
            try:
                runner.run_catalog_action('coordinate_click', {
                    'page_type': 'product_detail_page', 'grid_cell': cell, 'reason': 'close visible X',
                })
            except ValueError as exc:
                assert 'optional quadrant :1..4' in str(exc)
            else:
                raise AssertionError('invalid grid point accepted')


def test_action_business_fields_rejected_before_any_state_or_click() -> None:
    calls = [
        ('coordinate_click', {'page_type': 'product_detail_page', 'grid_cell': 'R03C02', 'family_navigation_direction': 'family_previous'}),
        ('coordinate_click', {'page_type': 'product_detail_page', 'grid_cell': 'R03C02:1', 'product_title': 'offer'}),
        ('waiting', {'page_type': 'loading_page', 'contents': ['reward']}),
        ('scroll_store', {'page_type': 'shop_page', 'wheel_delta': -1800, 'price_text': '$2.99'}),
        ('open_product_detail', {'page_type': 'shop_page', 'grid_cell': 'R06C14', 'product_title': 'offer', 'labels': []}),
        ('logout_account', {'page_type': 'garage_page', 'family_navigation_direction': 'family_previous'}),
        ('abort_scan', {'product_title': 'offer'}),
    ]
    with patch.object(runner, 'artifact_paths', side_effect=AssertionError('foreign fields must not access state')):
        for action, fields in calls:
            try:
                runner.run_catalog_action(action, {**fields, 'reason': 'visible evidence'})
            except ValueError as exc:
                assert 'fields owned by another action' in str(exc)
            else:
                raise AssertionError(f'{action} accepted foreign business fields')


def test_declared_family_wrap_click_is_blocked_before_execution() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', root / 'active.json'),
            patch.object(runner, '_run_windows_store_page_action', side_effect=AssertionError('wrap click must not execute')),
        ):
            paths = runner.artifact_paths('family-wrap-guard')
            _prime_current_grid(paths)
            runner._write_json(root / 'active.json', {'run_id': 'family-wrap-guard'})
            runner._save_scan_state(paths, _verified_category_state('discount', family_traversal={
                'first_member_key': 'a|6.99',
                'current_member_key': 'b|7.99',
                'observed_members': [
                    {'title': 'A', 'price_text': '$6.99'},
                    {'title': 'B', 'price_text': '$7.99'},
                ],
                'entry_product': {'source_category': 'discount', 'declared_product_title': 'A'},
            }))
            result = runner.run_catalog_action('coordinate_click', {
                'run_id': 'family-wrap-guard',
                'page_type': 'product_detail_page',
                'grid_cell': 'R15C12',
                'reason': '当前是第2页，继续点击下个返回首个已见成员以闭合家族',
            })
        assert result['status'] == 'family_completion_required_before_wrap'
        assert result['terminal'] is False and result['executed'] is False
        assert result['required_action'] == 'recording_product'
        assert 'family_collection_complete=true' in result['recovery_hint']

        for reason in ('点击下个回到已见成员', 'revisit the first member', 'cycle back for closure'):
            blocked = runner.run_catalog_action('coordinate_click', {
                'run_id': 'family-wrap-guard',
                'page_type': 'product_detail_page',
                'grid_cell': 'R15C12',
                'reason': reason,
            })
            assert blocked['status'] == 'family_completion_required_before_wrap'
            assert blocked['executed'] is False


def test_paged_recording_gate_commits_declared_last_member_without_first_page_replay() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'), patch.object(recording, 'RUNS_ROOT', root / 'records'):
            paths = runner.artifact_paths('paged-gate')
            runner._save_scan_state(paths, {'active_ledger_product': {'purchase_count_text': '2/2'}})
            first_path = ''
            for index, title in enumerate(('A', 'B')):
                grid = _prime_current_grid(paths, stamp=f'20261002T13000{index}Z')
                capture = runner._load_current_page_fact(paths)
                capture.update(page_type='product_detail_page', page_type_owner='qqma_current_image', source_category='discount')
                capture['grid_json'] = str(grid)
                capture['visual_grid'] = {'ok': True, 'grid_json': str(grid)}
                grid_data = json.loads(grid.read_text())
                grid_data['source_image'] = capture['screenshot_path']
                runner._write_json(grid, grid_data)
                runner._write_json(paths['last_product_detail_capture'], capture)
                payload = recording.bind_catalog_run({
                    'page_type': 'product_detail_page',
                    'product_title': title, 'price_text': '$1.00', 'is_family_product': True,
                    'family_display_mode': 'paged_next', 'remaining_delist_time': '', 'reason': 'current visible member',
                    **({'family_collection_complete': True} if index == 1 else {}),
                }, active_run_id='paged-gate')
                payload['layout_evidence'] = _recording_layout(payload)
                gate_result = runner.validate_recording_product_against_current_detail('paged-gate', payload)
                assert gate_result['ok'] is True, gate_result
                if index == 0:
                    assert gate_result['recording_pending'] is True and gate_result['recorded'] is False
                    assert not recording._record_path('paged-gate').exists()
                    first_path = capture['screenshot_path']
                    assert runner._load_scan_state(paths)['family_traversal']['first_member_frame_digest']
                else:
                    assert gate_result == {'ok': True}
                    assert [item['title'] for item in payload['family_members']] == ['A', 'B']
                    assert payload['family_members'][0]['screenshot_path'] == first_path
                    result = recording.record_product(payload)
                    assert result['recorded'] is True
                    assert not runner._load_scan_state(paths).get('family_traversal')
                    saved = json.loads(recording._record_path('paged-gate').read_text())['records']
                    assert len(saved) == 1 and len(saved[0]['family_members']) == 2


def test_paged_family_cannot_complete_before_entry_marker_member_count() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'), patch.object(recording, 'RUNS_ROOT', root / 'records'):
            paths = runner.artifact_paths('paged-minimum-count')
            runner._save_scan_state(paths, {
                'active_ledger_product': {
                    'source_category': 'tank',
                    'declared_product_title': 'M60 Rocketeer',
                    'declared_price_text': '$34.99',
                    'purchase_count_text': '1/2',
                },
            })
            grid = _prime_current_grid(paths, stamp='20261105T041203Z')
            capture = runner._load_current_page_fact(paths)
            capture.update(page_type='product_detail_page', page_type_owner='qqma_current_image', source_category='tank', grid_json=str(grid))
            capture['visual_grid'] = {'ok': True, 'grid_json': str(grid)}
            grid_data = json.loads(grid.read_text())
            grid_data['source_image'] = capture['screenshot_path']
            runner._write_json(grid, grid_data)
            runner._write_json(paths['last_product_detail_capture'], capture)
            payload = recording.bind_catalog_run({
                'page_type': 'product_detail_page',
                'product_title': 'M60 Rocketeer', 'price_text': '$34.99',
                'is_family_product': True, 'family_display_mode': 'paged_next',
                'remaining_delist_time': '', 'reason': '当前详情可见下一个和两个页码圆点',
                'family_collection_complete': True,
            }, active_run_id='paged-minimum-count')
            payload['layout_evidence'] = _recording_layout(payload)
            rejected = runner.validate_recording_product_against_current_detail(
                'paged-minimum-count', payload)
            assert rejected['ok'] is False
            assert rejected['status'] == 'family_collection_incomplete'
            assert rejected['observed_member_count'] == 1
            assert rejected['expected_member_count'] == 2
            assert not recording._record_path('paged-minimum-count').exists()


def test_mismatched_carousel_detail_cannot_inherit_clicked_card_price() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'), patch.object(recording, 'RUNS_ROOT', root / 'records'):
            paths = runner.artifact_paths('carousel-title-mismatch')
            runner._save_scan_state(paths, {
                'current_category': 'tank',
                'active_ledger_product': {
                    'source_category': 'tank',
                    'declared_product_title': 'M60 Rocketeer',
                    'declared_price_text': '$34.99',
                    'purchase_count_text': '1/2',
                },
            })
            grid = _prime_current_grid(paths, stamp='20261105T041203Z')
            capture = runner._load_current_page_fact(paths)
            capture.update(page_type='product_detail_page', page_type_owner='qqma_current_image', source_category='tank', grid_json=str(grid))
            capture['visual_grid'] = {'ok': True, 'grid_json': str(grid)}
            grid_data = json.loads(grid.read_text())
            grid_data['source_image'] = capture['screenshot_path']
            runner._write_json(grid, grid_data)
            runner._write_json(paths['last_product_detail_capture'], capture)
            payload = recording.bind_catalog_run({
                'page_type': 'product_detail_page',
                'product_title': 'VII Super Hellcat', 'price_text': '$34.99',
                'is_family_product': True, 'family_display_mode': 'paged_next',
                'remaining_delist_time': '6天 2时',
                'reason': '错误地沿用商品卡价格',
            }, active_run_id='carousel-title-mismatch')
            payload['layout_evidence'] = _recording_layout(payload)
            rejected = runner.validate_recording_product_against_current_detail(
                'carousel-title-mismatch', payload)
            assert rejected['ok'] is False
            assert rejected['reason'] == 'product_detail_identity_must_match_clicked_card'
            assert rejected['required_action'] == 'coordinate_click'
            assert not recording._record_path('carousel-title-mismatch').exists()


def test_completed_paged_family_cycle_is_retryable_until_commit_then_releases() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'), patch.object(recording, 'RUNS_ROOT', root / 'records'):
            paths = runner.artifact_paths('paged-completion-release')
            runner._save_scan_state(paths, {'active_ledger_product': {'purchase_count_text': '2/2'}})
            payload = None
            for index, title in enumerate(('A', 'B')):
                grid = _prime_current_grid(paths, stamp=f'20261028T13000{index}Z')
                capture = runner._load_current_page_fact(paths)
                capture.update(page_type='product_detail_page', source_category='discount')
                capture['grid_json'] = str(grid)
                capture['visual_grid'] = {'ok': True, 'grid_json': str(grid)}
                grid_data = json.loads(grid.read_text())
                grid_data['source_image'] = capture['screenshot_path']
                runner._write_json(grid, grid_data)
                runner._write_json(paths['last_product_detail_capture'], capture)
                payload = recording.bind_catalog_run({
                    'product_title': title, 'price_text': '$1.00', 'is_family_product': True,
                    'family_display_mode': 'paged_next', 'remaining_delist_time': '',
                    'reason': 'current visible member',
                    **({'family_collection_complete': True} if index == 1 else {}),
                }, active_run_id='paged-completion-release')
                payload['layout_evidence'] = _recording_layout(payload)
                gate = runner.validate_recording_product_against_current_detail(
                    'paged-completion-release', payload)
                assert gate['ok'] is True, gate

            state = runner._load_scan_state(paths)
            assert state['family_traversal']['completion_pending_commit'] is True
            assert state['family_traversal']['completed_member_keys'] == ['a|1.00', 'b|1.00']

            retry_payload = recording.bind_catalog_run({
                'product_title': 'B', 'price_text': '$1.00', 'is_family_product': True,
                'family_display_mode': 'paged_next',
                'remaining_delist_time': '', 'reason': 'retry final-member atomic commit',
            }, active_run_id='paged-completion-release')
            retry_payload['layout_evidence'] = _recording_layout(retry_payload)
            retry = runner.validate_recording_product_against_current_detail(
                'paged-completion-release', retry_payload)
            assert retry == {'ok': True}
            assert [item['title'] for item in retry_payload['family_members']] == ['A', 'B']

            result = recording.record_product(retry_payload)
            assert result['recorded'] is True
            assert not runner._load_scan_state(paths).get('family_traversal')


def test_incomplete_family_allows_scroll_recovery_but_still_blocks_category_exit() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp) / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', Path(tmp) / 'active.json'),
            patch.object(runner, '_run_windows_store_page_action', return_value=SimpleNamespace(
                returncode=0, stdout='{"executed": true}', stderr='')) as move,
            patch.object(runner, '_capture_after_runner_action', side_effect=lambda paths, *, action: _post_action_capture(
                paths, page_type='shop_page')),
        ):
            paths = runner.artifact_paths('family-scroll-recovery')
            _prime_current_grid(paths)
            traversal = {
                'first_member_key': 'a|9.99', 'current_member_key': 'a|9.99',
                'observed_members': [{'title': 'A', 'price_text': '$9.99'}],
                'entry_product': {
                    'source_category': 'discount', 'declared_product_title': 'A',
                    'declared_price_text': '$9.99',
                },
            }
            runner._save_scan_state(paths, _verified_category_state('discount', family_traversal=traversal))

            scrolled = _run_catalog_action('scroll_store', {
                'run_id': 'family-scroll-recovery', 'wheel_delta': 500,
                'reason': 'scroll upward to recover the original family card',
            })
            assert scrolled['ok'] is True
            move.assert_called_once()
            assert runner._load_scan_state(paths)['family_traversal'] == traversal

            blocked = _run_catalog_action('category_complete', {
                'run_id': 'family-scroll-recovery', 'source_category': 'discount',
                'boundary_status': 'end_of_store', 'reason': 'attempt exit while family remains incomplete',
            })
            assert blocked['status'] == 'family_recording_incomplete'
            assert blocked['terminal'] is False


def test_only_chinese_family_navigation_controls_add_navigation_frame_evidence() -> None:
    state = {'family_traversal': {'navigation_frame_digests': []}}
    assert runner._is_family_navigation_control_click({'reason': '点击可见的下一个控件'}) is True
    assert runner._is_family_navigation_control_click({'reason': '点击上个商品'}) is True
    assert runner._is_family_navigation_control_click({'reason': 'click next'}) is False
    assert runner._is_family_navigation_control_click({'reason': '点击左上角关闭 X'}) is False


def test_category_ledger_recognizes_headings_not_product_names_or_card_contents() -> None:
    frame = {'ok': True, 'image_size': [2074, 1607], 'words': [
        {'text': '当红爆款', 'left': 1063, 'top': 172, 'width': 255, 'height': 64},
        {'text': '优 惠', 'left': 1120, 'top': 1140, 'width': 138, 'height': 74},
        {'text': '活动优惠', 'left': 1061, 'top': 235, 'width': 257, 'height': 64},
        {'text': '社区俱乐部', 'left': 1050, 'top': 900, 'width': 330, 'height': 65},
        {'text': 'Brennos集装箱 x1', 'left': 1000, 'top': 300, 'width': 400, 'height': 70},
        {'text': '独家优惠', 'left': 1000, 'top': 450, 'width': 200, 'height': 70},
        {'text': '金币', 'left': 1300, 'top': 800, 'width': 90, 'height': 35},
        {'text': '坦克', 'left': 30, 'top': 600, 'width': 80, 'height': 65},
    ]}
    headings = runner._ledger_category_headings(frame)
    assert [item['label'] for item in headings] == ['当红爆款', '活动优惠', '社区俱乐部', '优惠']
    assert runner._ledger_category_headings({**frame, 'ok': False}) == []
    assert runner._ledger_category_headings({**frame, 'image_size': []}) == []


def test_every_captured_action_returns_category_boundary_advisory_without_rerouting() -> None:
    # Includes waiting, product open, detail close, scroll, rail selection and a
    # failed logout. All use the one capture->ledger->native result path.
    requests = [
        ('waiting', {'page_type': 'shop_page'}),
        ('open_product_detail', {'page_type': 'shop_page', 'grid_cell': 'R07C10', 'product_title': '测试商品', 'price_text': '$6.99'}),
        ('coordinate_click', {'page_type': 'product_detail_page', 'grid_cell': 'R03C02'}),
        ('coordinate_click', {'page_type': 'shop_page', 'grid_cell': 'R05C02'}),
        ('scroll_store', {'page_type': 'shop_page'}),
        ('logout_account', {'page_type': 'garage_page'}),
    ]
    for index, (action, payload) in enumerate(requests):
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)), \
                patch.object(runner, 'source_facts_for_capture', return_value=([], {})), \
                patch.object(recording, 'find_existing_product', return_value=None), \
                patch.object(recording, 'run_already_recorded_product', return_value=False), \
                patch.object(runner, '_run_windows_store_page_action', return_value=SimpleNamespace(returncode=1 if action == 'logout_account' else 0, stdout='{"executed": true}', stderr='')) as execute:
            run_id = f'category-advisory-{index}'
            paths = runner.artifact_paths(run_id)
            _prime_current_grid(paths)
            state = _verified_category_state('hot')
            runner._save_scan_state(paths, state)

            def capture_after(*args, **kwargs):
                _prime_current_grid(paths, stamp='20261003T021241Z')
                capture = runner._load_current_page_fact(paths)
                capture['visual_grid'] = {'ok': True, 'grid_json': str(runner._current_capture_grid_path(paths))}
                runner._write_json(runner._ledger_frame_path(paths, capture['screenshot_path']), {
                    'ok': True, 'screenshot_path': capture['screenshot_path'], 'image_size': [2074, 1607],
                    'words': [{'text': '优惠', 'left': 1120, 'top': 165, 'width': 138, 'height': 74}],
                })
                return capture

            with patch.object(runner, '_observe_current_page', capture_after), \
                    patch.object(runner, '_capture_after_runner_action', capture_after):
                result = _run_catalog_action(action, {'run_id': run_id, **payload})
            decision = result['_openclaw_tool_result_bridge']['text_payload']['decision']
            observation = decision['scan_progress']['category_observation']
            assert observation == {'source': 'backend_ocr_ledger', 'advisory_only': True,
                                   'ocr_available': True, 'visible_category_titles': ['优惠'],
                                   'other_category_titles': ['优惠']}
            assert '扫描完当前页属于本栏目的 USD 商品后执行 category_complete' in decision['tool_guidance']
            assert result['terminal'] is False
            state = runner._load_scan_state(paths)
            assert state['current_category'] == 'hot'
            assert state['completed_categories'] == ['activity_offer']
            assert len(state['backend_category_ledger']) == 1
            assert execute.call_count == (0 if action == 'waiting' else 1)
            assert 'ocr_title_candidates' not in json.dumps(decision)


def test_category_observation_refresh_clears_stale_hint_and_tracks_expected_category() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)):
        paths = runner.artifact_paths('category-freshness')
        state = _verified_category_state('hot')
        frame = {'ok': True, 'image_size': [2074, 1607], 'words': [
            {'text': '优惠', 'left': 1120, 'top': 165, 'width': 138, 'height': 74}]}
        with patch.object(runner, '_capture_backend_ledger_frame', return_value=frame) as ocr:
            runner._save_catalog_capture(paths, {'screenshot_path': 'first.png'}, state=state)
            runner._save_catalog_capture(paths, {'screenshot_path': 'first.png'}, state=state)
            assert len(state['backend_category_ledger']) == 1
            assert runner._scan_progress_payload(state)['category_observation']['other_category_titles'] == ['优惠']
            # Recording can return the same capture and must retain the reminder.
            with patch.object(runner, 'source_facts_for_capture', return_value=([], {})):
                result = runner.recording_product_tool_result({'run_id': 'category-freshness', 'recorded': False})
            assert result['_openclaw_tool_result_bridge']['text_payload']['decision']['scan_progress']['category_observation']['other_category_titles'] == ['优惠']
            state['current_category'] = 'discount'
            assert runner._scan_progress_payload(state)['category_observation']['other_category_titles'] == []
            state.pop('current_category')
            assert runner._scan_progress_payload(state)['category_observation']['other_category_titles'] == []
            state['current_category'] = 'hot'
            ocr.return_value = {**frame, 'words': []}
            runner._save_catalog_capture(paths, {'screenshot_path': 'second.png'}, state=state)
            assert runner._scan_progress_payload(state)['category_observation']['visible_category_titles'] == []
            ocr.return_value = {'ok': False, 'reason': 'ledger_ocr_failed'}
            runner._save_catalog_capture(paths, {'screenshot_path': 'third.png'}, state=state)
            observation = runner._scan_progress_payload(state)['category_observation']
            assert observation['ocr_available'] is False and observation['other_category_titles'] == []
            assert len(state['backend_category_ledger']) == 3
            assert state['current_category'] == 'hot' and state['completed_categories'] == ['activity_offer']


def test_detail_close_retry_uses_newest_frame_and_model_relocalized_cell() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        commands: list[dict] = []
        root = Path(tmp)

        def execute(_paths, command_path):
            commands.append(json.loads(command_path.read_text()))
            return SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')

        def capture_after(paths, *, action):
            grid = _prime_current_grid(paths, stamp=f'20261002T12000{len(commands)}Z')
            fact = json.loads(paths['page_fact'].read_text())
            fact['visual_grid'] = {'ok': True, 'grid_json': str(grid)}
            return fact

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root),
            patch.object(runner, '_run_windows_store_page_action', execute),
            patch.object(runner, '_capture_after_runner_action', capture_after),
            patch.object(runner, 'source_facts_for_capture', return_value=([], {})),
        ):
            paths = runner.artifact_paths('close-retry')
            _prime_current_grid(paths, stamp='20261002T120000Z')
            for cell in ('R03C02', 'R03C02:2'):
                result = runner.run_catalog_action('coordinate_click', {
                    'run_id': 'close-retry', 'page_type': 'product_detail_page',
                    'grid_cell': cell, 'reason': 're-located X in current returned frame',
                })
                assert result['ok'] is True and result['terminal'] is False
        assert [item['agent_decision']['grid_cell'] for item in commands] == ['R03C02', 'R03C02:2']
        assert commands[0]['agent_decision']['grid_json'].endswith('20261002T120000Z_qqma_grid.json')
        assert commands[1]['agent_decision']['grid_json'].endswith('20261002T120001Z_qqma_grid.json')
        assert all('target_type' not in item['agent_decision'] for item in commands)
        assert all(set(item.get('backend_routing') or {}).issubset({'target_type', 'source_category'}) for item in commands)
        assert not runner._load_scan_state(paths).get('family_traversal')






def test_generic_shop_click_executes_without_product_detail_intercept() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_run_windows_store_page_action', return_value=SimpleNamespace(
                returncode=0, stdout='{"executed": true}', stderr='')),
        ):
            paths = runner.artifact_paths('generic-shop-click')
            runner._save_scan_state(paths, _verified_category_state('discount', completed_categories=['activity_offer', 'hot']))
            grid = _prime_current_grid(paths)
            capture = runner._load_current_page_fact(paths)
            capture['visual_grid'] = {'ok': True, 'grid_json': str(grid)}
            with patch.object(runner, '_capture_after_runner_action', return_value=capture):
                result = _run_catalog_action('coordinate_click', {
                    'run_id': 'generic-shop-click', 'page_type': 'shop_page',
                    'grid_cell': 'R06C08', 'reason': 'click a visible ordinary shop control',
                })
            assert result['status'] == 'store_page_action_executed'
            assert result['ok'] is True





def test_catalog_observation_policy_cannot_reenable_ocr() -> None:
    capture_process = SimpleNamespace(returncode=0, stdout='{}', stderr='')
    with (
        patch.object(qqma_recharge_login_worker, 'wait_pre_capture_stabilize'),
        patch.object(qqma_recharge_login_worker, '_run_windows_capture_current_page', return_value=capture_process),
        patch.object(qqma_recharge_login_worker, '_capture_payload', return_value={
            'ok': True, 'returncode': 0, 'image_path': '/tmp/current.png',
            'page_type': 'waiting_for_judgment', 'page_type_owner': 'qqma',
        }) as capture_payload,
    ):
        observation = qqma_recharge_login_worker._observe_current_page(
            {'_catalog_model_only_evidence': True}, enrich_with_ocr=True,
        )
    assert observation['screenshot_path'] == '/tmp/current.png'
    assert capture_payload.call_args.kwargs['enrich_with_ocr'] is False


def test_model_presence_ledger_retains_every_observed_existing_product() -> None:
    state = {}
    for index in range(125):
        runner._observe_existing_product(state, {'sku': f'product-{index}', 'usd_price': 1.99}, 'discount')
    runner._observe_existing_product(state, {'sku': 'product-0', 'usd_price': 1.99}, 'tank')
    assert len(state['observed_existing_products']) == 125
    assert state['observed_existing_products'][0]['sku'] == 'product-0'


def test_final_apply_uses_model_presence_even_when_old_ocr_ledger_disagrees() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shop_front = root / 'shop_front.json'
        shop_front.write_text(json.dumps({
            'version': 1,
            'products': [
                {'sku': 'ocr-seen', 'name': 'OCR已出现', 'category': 'discount', 'status': 'available', 'usd_price': 5.99},
                {'sku': 'ocr-absent', 'name': 'OCR未出现', 'category': 'discount', 'status': 'available', 'usd_price': 6.99},
            ],
            'entries': [],
        }, ensure_ascii=False), encoding='utf-8')
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(arsenal_catalog, 'SHOP_FRONT_PATH', shop_front),
            patch.object(runner, '_completion_blocker', return_value=''),
            patch.object(recording, 'apply_recorded_run', return_value={'ok': True, 'added_skus': []}) as apply_run,
            patch.object(runner, '_publish_launch_notice_if_needed', return_value={'ok': True, 'sent': False}),
        ):
            paths = runner.artifact_paths('ocr-finalize')
            runner._save_scan_state(paths, {
                'observed_existing_products': [
                    {'sku': 'ocr-seen', 'category': 'discount'},
                    {'sku': 'ocr-absent', 'category': 'discount'},
                ],
            })
            runner._write_json(paths['task_root'] / 'private_ocr_ledger.json', {
                'categories': {'discount': {'seen_product_names': ['OCR已出现']}},
            })
            runner._finalize_completed_catalog_run(paths, 'ocr-finalize')
    assert apply_run.call_args.kwargs['observed_existing_skus'] == ['ocr-absent', 'ocr-seen']


def test_private_ocr_ledger_pairs_sale_price_below_title_not_next_title() -> None:
    frame = {'image_size': [2000, 1600], 'words': [
        {'text': '必备礼包', 'left': 330, 'top': 210, 'width': 140},
        {'text': '100000', 'left': 400, 'top': 750, 'width': 100},
        {'text': '剩余1', 'left': 400, 'top': 880, 'width': 100},
        {'text': '$5.00 $0.99', 'left': 450, 'top': 970, 'width': 225},
        {'text': '下一商品标题', 'left': 330, 'top': 1100, 'width': 140},
    ]}
    assert [(group['ocr_title_hint'], group['price_text']) for group in runner._ledger_price_groups(frame)] == [('必备礼包', '$0.99')]


def test_private_ocr_ledger_handles_wide_banner_and_multicolumn_cards() -> None:
    frame = {'image_size': [2000, 1600], 'words': [
        {'text': '宽幅商品标题', 'left': 350, 'top': 800, 'width': 350},
        {'text': '$30.75 $19.99', 'left': 990, 'top': 1025, 'width': 260},
        {'text': '下一行商品', 'left': 350, 'top': 1120, 'width': 150},
    ]}
    # A wide layout cannot justify binding a title outside the price column.
    assert [(group['ocr_title_hint'], group['price_text']) for group in runner._ledger_price_groups(frame)] == [('', '$19.99')]
    assert runner._ledger_price_groups(frame)[0]['ocr_title_candidates'] == []
    frame['words'] = [
        {'text': '左侧商品标题', 'left': 350, 'top': 200, 'width': 150},
        {'text': '右侧商品标题', 'left': 1000, 'top': 205, 'width': 150},
        {'text': '$9.99', 'left': 450, 'top': 900, 'width': 100},
        {'text': '$6.99', 'left': 1100, 'top': 902, 'width': 100},
    ]
    assert [(group['ocr_title_hint'], group['price_text']) for group in runner._ledger_price_groups(frame)] == [
        ('左侧商品标题', '$9.99'),
        ('右侧商品标题', '$6.99'),
    ]


def test_lone_usd_group_uses_large_same_column_banner_title() -> None:
    # Reduced geometry from 20261005T061943Z.  IS-6 is an unrelated compact
    # card above the wide 辉煌战士 banner whose sale price sits in the right half.
    frame = {'image_size': [2074, 1607], 'words': [
        {'text': 'VIII IS-6', 'left': 394, 'top': 221, 'width': 179, 'height': 38},
        {'text': '辉煌战士', 'left': 917, 'top': 760, 'width': 257, 'height': 64},
        {'text': '剩余1', 'left': 1815, 'top': 775, 'width': 97, 'height': 41},
        {'text': '$55.36  $34.99', 'left': 1263, 'top': 969, 'width': 273, 'height': 49},
        {'text': 'X Kampfpanzer 50 t', 'left': 995, 'top': 1071, 'width': 338, 'height': 38},
    ]}
    group, = runner._ledger_price_groups(frame)
    assert group['price_text'] == '$34.99'
    assert group['ocr_title_hint'] == '辉煌战士'
    assert group['ocr_title_candidates'] == ['辉煌战士']


def test_backend_ledger_updates_without_model_submission_and_never_moves() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)),
            patch.object(runner, '_run_windows_store_page_action', side_effect=AssertionError('OCR cannot move')),
        ):
            paths = runner.artifact_paths('backend-ledger')
            _prime_current_grid(paths)
            screenshot = runner._current_capture_path(paths)
            runner._write_json(runner._ledger_frame_path(paths, str(screenshot)), {
                'ok': True, 'screenshot_path': str(screenshot), 'image_size': [2000, 1600], 'words': [
                    {'text': '已有商品', 'left': 320, 'top': 200, 'width': 140},
                    {'text': '全新商品', 'left': 1000, 'top': 200, 'width': 140},
                    {'text': '$6.99', 'left': 450, 'top': 900, 'width': 80},
                    {'text': '$9.99', 'left': 1120, 'top': 900, 'width': 80},
                ],
            })
            state = _verified_category_state('discount')
            runner._update_backend_shop_ledger(paths, state, 'backend-ledger', 'discount')
            assert [row['disposition'] for row in state['backend_usd_ledger']] == ['requires_detail', 'requires_detail']
            assert [row['price_text'] for row in state['backend_usd_ledger']] == ['$6.99', '$9.99']
            assert state['current_category'] == 'discount'
            assert runner._backend_ledger_gate(state, 'discount')[0] == 'backend_ledger_unresolved'
            assert all('evidence_id' in row and row['usd_tokens'] for row in state['backend_usd_ledger'])


def test_private_exact_raw_candidate_automatically_skips_known_catalog_product() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        def exact_existing(*, product_title: object, price_text: object, source_category: object) -> dict[str, object] | None:
            if (str(product_title), str(price_text), str(source_category)) == ('可靠已知商品', '$6.99', 'discount'):
                return {'sku': 'known-discount', 'name': '可靠已知商品', 'category': 'discount', 'usd_price': 6.99}
            return None

        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)),
            patch.object(recording, 'run_already_recorded_product', return_value=False),
            patch.object(recording, 'find_existing_product', side_effect=exact_existing),
        ):
            paths = runner.artifact_paths('private-known')
            _prime_current_grid(paths)
            screenshot = runner._current_capture_path(paths)
            runner._write_json(runner._ledger_frame_path(paths, str(screenshot)), {
                'ok': True, 'screenshot_path': str(screenshot), 'image_size': [2000, 1600], 'words': [
                    {'text': '可靠已知商品', 'left': 320, 'top': 200, 'width': 160},
                    {'text': '$6.99', 'left': 450, 'top': 900, 'width': 80},
                ],
            })
            state = _verified_category_state('discount')
            runner._update_backend_shop_ledger(paths, state, 'private-known', 'discount')
            row = state['backend_usd_ledger'][0]
            assert row['disposition'] == 'existing_catalog'
            assert row['confirmed_product_title'] == '可靠已知商品'
            assert state['observed_existing_products'][0]['sku'] == 'known-discount'


def test_removed_model_inventory_action_is_rejected() -> None:
    try:
        runner.run_catalog_action('observe_shop_viewport', {'reason': 'obsolete action'})
    except ValueError:
        pass
    else:
        raise AssertionError('model inventory action still public')


def test_backend_ledger_failure_is_not_empty_inventory() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        paths = runner.artifact_paths('missing-ledger-frame')
        state = _verified_category_state('discount')
        with patch.object(runner, '_capture_backend_ledger_frame', return_value={'ok': False, 'reason': 'ledger_ocr_failed:RuntimeError'}), patch.object(runner, '_save_scan_state'):
            runner._update_backend_shop_ledger(paths, state, 'missing-ledger-frame', 'discount')
        assert runner._backend_ledger_gate(state, 'discount')[0] == 'ledger_ocr_failed:RuntimeError'


def test_verified_category_keeps_unresolved_usd_and_marker_obligations_across_viewports() -> None:
    state = _verified_category_state(
        'tank',
        verified_categories=['tank'],
        ledger_viewport_generation=9,
        ledger_current_shop_frame={
            'screenshot_path': 'viewport-9.png',
            'source_category': 'tank',
            'viewport_generation': 9,
        },
        backend_usd_ledger=[
            {
                'source_category': 'tank', 'viewport_generation': 7,
                'screenshots': ['viewport-7.png'], 'price_text': '$29.99',
                'ocr_title_candidates': ['精英小队'], 'price_bbox': [500, 800, 90, 30],
                'disposition': 'requires_detail',
            },
            {
                'source_category': 'tank', 'viewport_generation': 8,
                'screenshots': ['viewport-8.png'], 'price_text': '',
                'ocr_title_candidates': ['Caernarvon Action X'],
                'purchase_count_text': '1/2',
                'requires_detail_reason': 'purchase_count_marker',
                'price_bbox': [650, 700, 50, 30], 'disposition': 'requires_detail',
            },
            {
                'source_category': 'tank', 'viewport_generation': 9,
                'screenshots': ['viewport-9.png'], 'price_text': '$34.99',
                'ocr_title_candidates': ['X Lion'], 'price_bbox': [800, 650, 90, 30],
                'disposition': 'existing_catalog',
            },
        ],
    )
    status, unresolved = runner._backend_ledger_gate(state, 'tank', boundary_y=600)
    assert status == 'backend_ledger_unresolved'
    assert [(row['viewport_generation'], row.get('price_text')) for row in unresolved] == [
        (7, '$29.99'), (8, ''),
    ]


def test_model_confirmed_alias_settles_historical_duplicate_viewports_only() -> None:
    state = {
        'backend_usd_ledger': [
            {
                'source_category': 'discount', 'evidence_id': 'old',
                'observation_id': 'old:1', 'viewport_generation': 1,
                'price_text': '$14.99', 'ocr_title_candidates': ['Vll Vindicator Ultra...'],
                'disposition': 'requires_detail',
            },
            {
                'source_category': 'discount', 'evidence_id': 'current',
                'observation_id': 'current:4', 'viewport_generation': 4,
                'price_text': '$14.99', 'ocr_title_candidates': ['Vll Vindicator Ultra...'],
                'disposition': 'requires_detail',
            },
            {
                'source_category': 'discount', 'evidence_id': 'neighbour',
                'observation_id': 'neighbour:2', 'viewport_generation': 2,
                'price_text': '$14.99', 'ocr_title_candidates': ['VII Predator Ultramarines'],
                'disposition': 'requires_detail',
            },
        ],
    }

    assert runner._resolve_bound_ledger_evidence(
        state,
        {
            'source_category': 'discount', 'evidence_id': 'current',
            'observation_id': 'current:4',
        },
        'recorded',
        confirmed_title='VII Vindicator Ultramarines',
        confirmed_price_text='$14.99',
    ) is True

    old, current, neighbour = state['backend_usd_ledger']
    assert current['disposition'] == 'recorded'
    assert old['disposition'] == 'recorded'
    assert old['confirmed_product_title'] == 'VII Vindicator Ultramarines'
    assert old['resolution_source'] == 'model_confirmed_alias_across_viewports'
    assert neighbour['disposition'] == 'requires_detail'


def test_unverified_category_still_limits_ledger_gate_to_current_viewport() -> None:
    state = _verified_category_state(
        'tank',
        ledger_viewport_generation=9,
        ledger_current_shop_frame={
            'screenshot_path': 'viewport-9.png',
            'source_category': 'tank',
            'viewport_generation': 9,
        },
        backend_usd_ledger=[{
            'source_category': 'tank', 'viewport_generation': 7,
            'screenshots': ['viewport-7.png'], 'price_text': '$29.99',
            'ocr_title_candidates': ['精英小队'], 'disposition': 'requires_detail',
        }],
    )
    assert runner._backend_ledger_gate(state, 'tank') == ('', [])


def test_scroll_preserves_model_viewport_control_despite_unresolved_ocr_ledger() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)),
            patch.object(
                runner,
                '_run_windows_store_page_action',
                return_value=SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr=''),
            ) as move,
            patch.object(
                runner,
                '_capture_after_runner_action',
                side_effect=lambda paths, *, action: _post_action_capture(paths, page_type='shop_page'),
            ),
        ):
            paths = runner.artifact_paths('backend-scroll')
            _prime_current_grid(paths)
            screenshot = runner._current_capture_path(paths)
            runner._save_scan_state(paths, _verified_category_state('discount', backend_usd_ledger=[{
                'key': 'discount|evidence', 'evidence_id': 'evidence', 'source_category': 'discount',
                'price_text': '$9.99', 'ocr_title_candidates': ['全新商品'],
                'disposition': 'requires_detail', 'screenshots': [str(screenshot)],
            }]))
            result = _run_catalog_action('scroll_store', {
                'run_id': 'backend-scroll', 'wheel_delta': -500,
                'reason': 'small model-selected viewport adjustment reveals the next heading',
            })
            assert result['status'] == 'store_page_action_executed'
            assert result['store_action_result']['executed'] is True
            move.assert_called_once()
            command = json.loads(paths['command'].read_text(encoding='utf-8'))
            assert command['agent_decision']['wheel_delta'] == -500


def test_forward_scroll_reveals_incomplete_purchase_marker_card_regardless_of_badge_position() -> None:
    with tempfile.TemporaryDirectory() as tmp, \
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)), \
            patch.object(runner, '_run_windows_store_page_action',
                         return_value=SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')) as move, \
            patch.object(runner, '_capture_after_runner_action',
                         side_effect=lambda paths, *, action: _post_action_capture(paths, page_type='shop_page')):
        paths = runner.artifact_paths('bottom-marker-forward')
        _prime_current_grid(paths)
        screenshot = str(runner._current_capture_path(paths))
        runner._save_scan_state(paths, _verified_category_state(
            'discount', ledger_viewport_generation=4,
            ledger_current_shop_frame={
                'screenshot_path': screenshot,
                'source_category': 'discount',
                'viewport_generation': 4,
            },
            backend_usd_ledger=[{
                'source_category': 'discount', 'viewport_generation': 4,
                'screenshots': [screenshot], 'evidence_id': 'bottom-marker',
                'observation_id': 'bottom-marker:4', 'price_text': '',
                'ocr_title_candidates': ['Obj. 777 II集装箱 x11'],
                # The badge itself is in the middle of a tall card while the
                # card's price remains below the viewport.  Badge position is
                # not evidence that the whole card is visible.
                'price_bbox': [595, 553, 55, 30], 'image_size': [1335, 1024],
                'purchase_count_text': '3/3',
                'requires_detail_reason': 'purchase_count_marker',
                'disposition': 'requires_detail',
            }],
        ))
        result = _run_catalog_action('scroll_store', {
            'run_id': 'bottom-marker-forward', 'wheel_delta': -480,
            'reason': 'Reveal the artwork and price below the clipped marker title',
        })
        assert result['ok'] is True
        assert result['status'] == 'store_page_action_executed'
        move.assert_called_once()
        command = json.loads(paths['command'].read_text(encoding='utf-8'))
        assert command['agent_decision']['wheel_delta'] == -480


@pytest.mark.parametrize('delta', [-1800, -240, 240])
def test_clipped_title_allows_model_selected_scroll_without_resolving_or_discarding_ledger(delta: int) -> None:
    with tempfile.TemporaryDirectory() as tmp, \
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)), \
            patch.object(recording, 'find_existing_product', return_value=None), \
            patch.object(recording, 'run_already_recorded_product', return_value=False), \
            patch.object(runner, '_run_windows_store_page_action', return_value=SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')) as move, \
            patch.object(runner, '_capture_after_runner_action', side_effect=lambda paths, *, action: _post_action_capture(paths, page_type='shop_page')):
        paths = runner.artifact_paths('clipped-title-reverse')
        _prime_current_grid(paths)
        screenshot = str(runner._current_capture_path(paths))
        runner._write_json(runner._ledger_frame_path(paths, screenshot), {
            'ok': True, 'screenshot_path': screenshot, 'image_size': [2000, 1600], 'words': [
                {'text': '$49.99', 'left': 530, 'top': 930, 'width': 100, 'height': 30},
            ],
        })
        runner._save_scan_state(paths, _verified_category_state('discount'))
        result = _run_catalog_action('scroll_store', {
            'run_id': 'clipped-title-reverse', 'wheel_delta': delta,
            'reason': 'Price-only fragment cannot identify a product; adjust the viewport using visual evidence',
        })
        assert result['ok'] is True
        move.assert_called_once()
        command = json.loads(paths['command'].read_text(encoding='utf-8'))
        assert command['agent_decision']['wheel_delta'] == delta
        rows = runner._load_scan_state(paths)['backend_usd_ledger']
        assert len(rows) == 1 and rows[0]['disposition'] == 'requires_detail'
        assert rows[0]['price_text'] == '$49.99'
        assert rows[0]['ocr_title_candidates'] == []


def test_price_fragments_remain_unresolved_but_do_not_create_product_obligations() -> None:
    # Regression: after recording the hot cards, scrolling clipped their titles
    # but left $2.99/$1.99 on screen. A new screenshot must not create two
    # unidentifiable mandatory visits, nor resolve them by matching price alone.
    rows = [{
        'source_category': 'hot', 'screenshots': ['current.png'],
        'viewport_generation': 3, 'price_text': price,
        'ocr_title_candidates': [], 'ocr_title_hint': 'weak nearby label',
        'disposition': 'requires_detail',
    } for price in ('$2.99', '$1.99')]
    state = _verified_category_state('hot', backend_usd_ledger=rows,
        ledger_current_shop_frame={'screenshot_path': 'current.png',
                                   'source_category': 'hot', 'viewport_generation': 3})
    original = json.dumps(state, sort_keys=True)
    assert runner._backend_ledger_gate(state, 'hot') == ('', [])
    assert json.dumps(state, sort_keys=True) == original
    # Identifiable unknowns still block. This is not a known-price exemption.
    rows[0]['ocr_title_candidates'] = ['另一个同价商品']
    status, unresolved = runner._backend_ledger_gate(state, 'hot')
    assert status == 'backend_ledger_unresolved' and unresolved == [rows[0]]


def test_numeric_currency_ocr_debris_cannot_become_a_product_title() -> None:
    assert runner._ledger_product_title_candidate('1063 750 ≥') is False
    assert runner._ledger_product_title_candidate('750') is False
    assert runner._ledger_product_title_candidate('Concept 1B') is True
    assert runner._ledger_product_title_candidate('最美好的时刻') is True
    group, = runner._ledger_price_groups({'image_size': [1298, 1007], 'words': [
        {'text': '1063 750 ≥', 'left': 280, 'top': 610, 'width': 155, 'height': 30},
        {'text': '$16.75 $1.99', 'left': 282, 'top': 762, 'width': 153, 'height': 25},
    ]})
    assert group['price_text'] == '$1.99'
    assert group['ocr_title_candidates'] == []


def test_category_end_requires_executed_forward_not_reverse_or_missing_scroll() -> None:
    with tempfile.TemporaryDirectory() as tmp, \
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)), \
            patch.object(runner, '_category_boundary_result', return_value={'status': 'category_completed'}) as complete:
        paths = runner.artifact_paths('boundary-provenance')
        grid = _prime_current_grid(paths)
        grid_data = json.loads(grid.read_text(encoding='utf-8'))
        grid_data['cells'] = [{'id': 'R08C12', 'center': [1000, 700]}]
        runner._write_json(grid, grid_data)
        # Match a real published capture: its grid is already attached. Without
        # this metadata, rejection rendering tries to regenerate our fake PNG
        # and overwrites the synthetic geometry before the final assertion.
        capture = runner._load_current_page_fact(paths)
        capture['visual_grid'] = grid_data
        runner._write_json(paths['page_fact'], capture)
        for directions in ({}, {'discount': 240}, {'discount': 480}):
            state = _verified_category_state('discount', completed_categories=['activity_offer', 'hot'],
                                             category_last_scroll_delta=directions)
            runner._save_scan_state(paths, state)
            for boundary in ('bottom', 'end_of_results', 'duplicate_page', 'bottom_or_repeated_screen', 'repeated_screen'):
                result = _run_catalog_action('category_complete', {
                    'run_id': 'boundary-provenance', 'source_category': 'discount', 'boundary_status': boundary,
                })
                assert result['status'] == 'category_boundary_requires_forward_evidence'
                assert result['terminal'] is False and result['executed'] is False
                assert 'discount' not in runner._load_scan_state(paths)['completed_categories']
            complete.assert_not_called()
        # Visual section-boundary evidence does not require an unnecessary scroll.
        result = _run_catalog_action('category_complete', {
            'run_id': 'boundary-provenance', 'source_category': 'discount',
            'boundary_status': 'next_category_visible', 'boundary_grid_cell': 'R08C12',
            'reason': 'Community club section heading visible after the final card',
        })
        assert result['status'] == 'category_completed'
        complete.reset_mock()
        runner._mark_successful_category_scroll(state, 'discount', -240)
        runner._save_scan_state(paths, state)
        result = _run_catalog_action('category_complete', {
            'run_id': 'boundary-provenance', 'source_category': 'discount', 'boundary_status': 'bottom',
        })
        assert result['status'] == 'category_completed'
        complete.assert_called_once()


@pytest.mark.parametrize('unfinished_above', [False, True])
def test_model_section_boundary_scopes_ledger_without_reclassifying_next_cards(unfinished_above: bool) -> None:
    with tempfile.TemporaryDirectory() as tmp, \
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)), \
            patch.object(runner, '_run_windows_store_page_action', side_effect=AssertionError('completion is not navigation')):
        paths = runner.artifact_paths('model-section-boundary')
        grid = _prime_current_grid(paths)
        screenshot = str(runner._current_capture_path(paths))
        runner._write_json(grid, {'coordinate_origin_offset': [10, 20],
            'cells': [{'id': 'R08C12', 'rect': [950, 650, 100, 100]}]})
        rows = [{
            'source_category': 'discount', 'screenshots': [screenshot],
            'price_text': '$19.99', 'ocr_title_candidates': ['下一栏商品'],
            'price_bbox': [900, 1000, 150, 35], 'disposition': 'requires_detail',
        }, {
            'source_category': 'discount', 'screenshots': [screenshot],
            'price_text': '$4.99', 'ocr_title_candidates': ['本栏商品'],
            'price_bbox': [300, 450, 150, 35],
            'disposition': 'requires_detail' if unfinished_above else 'recorded',
        }]
        state = _verified_category_state('discount', completed_categories=['activity_offer', 'hot'],
                                         backend_usd_ledger=rows)
        runner._save_scan_state(paths, state)
        result = _run_catalog_action('category_complete', {
            'run_id': 'model-section-boundary', 'source_category': 'discount',
            'boundary_status': 'next_category_visible', 'boundary_grid_cell': 'R08C12:2',
            'reason': 'Different central section heading below completed current-section cards',
        })
        assert result['status'] == ('backend_ledger_unresolved' if unfinished_above else 'category_completed')
        after = runner._load_scan_state(paths)
        assert after['backend_usd_ledger'][0]['source_category'] == ''
        assert after['backend_usd_ledger'][0]['category_status'] == 'pending'
        assert after['backend_usd_ledger'][0]['pending_after_boundary'] is True
        assert after['backend_usd_ledger'][1] == rows[1]
        assert ('discount' in after['completed_categories']) is not unfinished_above
        if unfinished_above:
            assert [item['ocr_title_candidates'] for item in result['unresolved_backend_usd_ledger']] == [['本栏商品']]


def test_section_boundary_requires_current_grid_location_and_rejects_field_leakage() -> None:
    with patch.object(runner, 'artifact_paths', side_effect=AssertionError('invalid schema must not touch state')):
        for cell in (None, '', 'R2', 'R02C02:5'):
            with pytest.raises(ValueError, match='requires boundary_grid_cell'):
                _run_catalog_action('category_complete', {'source_category': 'discount',
                    'boundary_status': 'next_category_visible', 'boundary_grid_cell': cell})
        with pytest.raises(ValueError, match='belongs only'):
            _run_catalog_action('category_complete', {'source_category': 'discount',
                'boundary_status': 'bottom', 'boundary_grid_cell': 'R08C12'})
        with pytest.raises(ValueError, match='owned by another action'):
            _run_catalog_action('coordinate_click', {'grid_cell': 'R02C02', 'boundary_grid_cell': 'R08C12'})
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)):
        paths = runner.artifact_paths('missing-boundary-location')
        _prime_current_grid(paths)  # no such cell in the current grid
        runner._save_scan_state(paths, _verified_category_state('discount', completed_categories=['activity_offer', 'hot']))
        result = _run_catalog_action('category_complete', {'run_id': 'missing-boundary-location',
            'source_category': 'discount', 'boundary_status': 'next_category_visible', 'boundary_grid_cell': 'R08C12'})
        assert result['status'] == 'category_boundary_grid_unavailable'
        assert result['terminal'] is False and result['executed'] is False
        assert 'discount' not in runner._load_scan_state(paths)['completed_categories']


def test_catalog_no_new_products_is_not_a_boundary() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)):
        paths = runner.artifact_paths('no-new-is-not-end')
        _prime_current_grid(paths)
        runner._save_scan_state(paths, _verified_category_state('discount'))
        try:
            _run_catalog_action('category_complete', {
                'run_id': 'no-new-is-not-end', 'source_category': 'discount', 'boundary_status': 'no_new_products',
            })
        except ValueError as exc:
            assert 'valid boundary_status' in str(exc)
        else:
            raise AssertionError('known/recorded items must not prove category exhaustion')


def test_catalog_scroll_rejects_invalid_deltas_before_any_action() -> None:
    for delta in (0, -1801, 1801, True, 240.5, '240', None):
        try:
            runner.run_catalog_action('scroll_store', {
                'page_type': 'shop_page', 'wheel_delta': delta, 'reason': 'invalid scroll test',
            })
        except ValueError as exc:
            assert 'nonzero integer wheel_delta' in str(exc)
        else:
            raise AssertionError(f'invalid delta accepted: {delta!r}')


def test_incomplete_price_observations_do_not_block_revealing_scroll() -> None:
    with tempfile.TemporaryDirectory() as tmp, \
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)), \
            patch.object(recording, 'find_existing_product', return_value=None), \
            patch.object(recording, 'run_already_recorded_product', return_value=False), \
            patch.object(runner, '_run_windows_store_page_action', return_value=SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')) as move, \
            patch.object(runner, '_capture_after_runner_action', side_effect=lambda paths, *, action: _post_action_capture(paths, page_type='shop_page')):
        for index, price in enumerate(('', '$4.', '$4.9', '$44599', '$44.999')):
            run_id = f'partial-price-{index}'
            paths = runner.artifact_paths(run_id)
            _prime_current_grid(paths)
            screenshot = runner._current_capture_path(paths)
            words = [{'text': '待确认商品', 'left': 330, 'top': 240, 'width': 140}]
            if price:
                words.append({'text': price, 'left': 530, 'top': 930, 'width': 100, 'height': 30})
            runner._write_json(runner._ledger_frame_path(paths, screenshot), {
                'ok': True, 'screenshot_path': screenshot, 'image_size': [2000, 1600], 'words': words,
            })
            runner._save_scan_state(paths, _verified_category_state('discount'))
            rejected = _run_catalog_action('open_product_detail', {
                'run_id': run_id, 'grid_cell': 'R14C07', 'product_title': '待确认商品', 'price_text': price,
            })
            assert rejected['status'] == 'open_product_detail_requires_visible_usd'
            assert rejected['executed'] is False
            assert rejected['terminal'] is False
            result = _run_catalog_action('scroll_store', {'run_id': run_id})
            assert result['status'] == 'store_page_action_executed'
            rows = runner._load_scan_state(paths).get('backend_usd_ledger') or []
            assert [row['price_text'] for row in rows] == ([price] if price else [])
        assert move.call_count == 5


def test_latest_shop_frame_replaces_carousel_gate_without_forging_old_resolutions() -> None:
    with tempfile.TemporaryDirectory() as tmp, \
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)), \
            patch.object(recording, 'run_already_recorded_product', return_value=False), \
            patch.object(recording, 'find_existing_product', side_effect=lambda **kw: {'sku': 'known'} if kw['product_title'] == 'Brennos集装箱x15' and kw['price_text'] == '$39.99' else None):
        paths = runner.artifact_paths('carousel-refresh')
        state = _verified_category_state('discount', ledger_viewport_generation=4)
        frames = [('x10', '$2.99'), ('x2', '$2.99'), ('x20', '$2.94'), ('x15', '$39.99')]
        for index, (quantity, price) in enumerate(frames):
            _prime_current_grid(paths, stamp=f'frame-{index}')
            screenshot = runner._current_capture_path(paths)
            runner._write_json(runner._ledger_frame_path(paths, screenshot), {
                'ok': True, 'screenshot_path': screenshot, 'image_size': [2000, 1600], 'words': [
                    {'text': 'Brennos集装箱' + quantity, 'left': 330, 'top': 240, 'width': 240},
                    {'text': price, 'left': 530, 'top': 930, 'width': 100, 'height': 30},
                ],
            })
            runner._update_backend_shop_ledger(paths, state, 'carousel-refresh', 'discount')
            status, pending = runner._backend_ledger_gate(state, 'discount')
            assert status == ('' if index == 3 else 'backend_ledger_unresolved')
            assert len(pending) == (0 if index == 3 else 1)
        assert [row['disposition'] for row in state['backend_usd_ledger']] == [
            'requires_detail', 'requires_detail', 'requires_detail', 'existing_catalog',
        ]
        # An empty-price row cannot block even if supplied by a future producer.
        state['backend_usd_ledger'].append({
            'source_category': 'discount', 'viewport_generation': 4, 'screenshots': [screenshot],
            'product_title': '下一商品', 'price_text': '', 'disposition': 'requires_detail',
        })
        assert runner._backend_ledger_gate(state, 'discount') == ('', [])
        # A real current-frame unknown USD card still must be handled.
        state['backend_usd_ledger'][-1]['price_text'] = '$9.99'
        assert runner._backend_ledger_gate(state, 'discount')[0] == 'backend_ledger_unresolved'


def test_category_switch_never_attributes_pre_switch_frame_to_destination() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)),
            patch.object(runner, '_update_backend_shop_ledger', side_effect=AssertionError('pre-switch frame must not be rebound')),
            patch.object(runner, '_run_windows_store_page_action', return_value=SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')),
            patch.object(runner, '_capture_after_runner_action', side_effect=lambda paths, *, action: _post_action_capture(paths, page_type='shop_page')),
        ):
            paths = runner.artifact_paths('ledger-rail')
            _prime_current_grid(paths)
            runner._save_scan_state(paths, _verified_category_state('discount', completed_categories=['activity_offer', 'hot']))
            result = _run_catalog_action('coordinate_click', {'run_id': 'ledger-rail', 'grid_cell': 'R05C02'})
            assert result['ok'] is True
            command = json.loads(paths['command'].read_text(encoding='utf-8'))
            assert command['agent_decision']['grid_cell'] == 'R05C02'
            assert command['agent_decision']['source_category'] == 'discount'
            assert runner._load_scan_state(paths)['ledger_viewport_generation'] == 1


def test_ledger_title_pairing_ignores_neighbouring_card_reward_labels() -> None:
    frame = {'image_size': [2074, 1607], 'words': [
        {'text': '进阶战令', 'left': 330, 'top': 220, 'width': 139},
        {'text': '旁边抽奖标题', 'left': 893, 'top': 221, 'width': 269},
        {'text': '最大奖励:', 'left': 1038, 'top': 887, 'width': 154},
        {'text': '$6.99', 'left': 522, 'top': 972, 'width': 101},
        {'text': '下一行商品', 'left': 333, 'top': 1068, 'width': 171},
    ]}
    assert [(group['ocr_title_hint'], group['price_text']) for group in runner._ledger_price_groups(frame)] == [('进阶战令', '$6.99')]


def test_selected_product_with_correct_model_facts_is_not_vetoed_by_ocr_title_hint() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)),
            patch.object(runner, 'ACTIVE_RUN_PATH', Path(tmp) / 'active.json'),
            patch.object(runner, '_run_windows_store_page_action', return_value=SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')) as move,
            patch.object(runner, '_capture_after_runner_action', side_effect=lambda paths, *, action: _post_action_capture(paths, page_type='shop_page')),
        ):
            paths = runner.artifact_paths('intent-conflict')
            runner.set_active_run('intent-conflict', paths)
            _prime_current_grid(paths)
            screenshot = runner._current_capture_path(paths)
            runner._save_scan_state(paths, _verified_category_state('discount', backend_usd_ledger=[{
                'key': 'discount|evidence-left', 'evidence_id': 'evidence-left', 'source_category': 'discount',
                'product_title': '上一卡', 'price_text': '$6.99', 'disposition': 'requires_detail',
                'screenshots': [screenshot], 'price_bbox': [500, 900, 80, 20],
            }]))
            result = _run_catalog_action('open_product_detail', {
                'run_id': 'intent-conflict', 'grid_cell': 'R07C07', 'product_title': '下一卡', 'price_text': '$6.99',
            })
            assert result['ok'] is True
            move.assert_called_once()
            assert runner.ACTIVE_RUN_PATH.exists()
            command = json.loads(paths['command'].read_text(encoding='utf-8'))
            assert command['agent_decision']['grid_cell'] == 'R07C07'


def test_frozen_live_style_price_groups_keep_sale_tokens_and_neighbour_cards_separate() -> None:
    # Raw text/geometry from the cached 20261002T230727Z frame. Preserve both
    # the real headers and the misleading body text, not an invented header.
    frame = {'image_size': [2074, 1607], 'words': [
        {'text': '钢铁捕食者', 'left': 333, 'top': 168, 'width': 171, 'height': 39},
        {'text': '集装箱、金币和铁杯订阅', 'left': 885, 'top': 171, 'width': 375, 'height': 35},
        {'text': 'Brennos集装箱 x10', 'left': 1436, 'top': 168, 'width': 302, 'height': 37},
        {'text': '2122232425ZU', 'left': 1063, 'top': 350, 'width': 220, 'height': 60},
        {'text': '可能包含', 'left': 1444, 'top': 752, 'width': 130, 'height': 39},
        {'text': '$58.75', 'left': 1000, 'top': 920, 'width': 136, 'height': 44},
        {'text': '$7.99', 'left': 1120, 'top': 922, 'width': 129, 'height': 40},
        {'text': '$29.90', 'left': 1542, 'top': 920, 'width': 137, 'height': 44},
        {'text': '-$27.99', 'left': 1658, 'top': 924, 'width': 149, 'height': 36},
    ]}
    groups = runner._ledger_price_groups(frame)
    assert len(groups) == 2
    assert [group['price_text'] for group in groups] == ['$7.99', '$27.99']
    assert [[token['price_text'] for token in group['usd_tokens']] for group in groups] == [
        ['$58.75', '$7.99'], ['$29.90', '$27.99'],
    ]
    assert groups[0]['bbox'] != groups[1]['bbox']
    assert [group['ocr_title_candidates'] for group in groups] == [
        ['集装箱、金币和铁杯订阅'], ['Brennos集装箱 x10'],
    ]
    # Test the full producer->known and producer->committed paths. A catalog
    # name coinciding with OCR body text must never settle either USD group.
    rows = [dict(group, source_category='discount', disposition='requires_detail') for group in groups]
    with patch.object(recording, 'run_already_recorded_product', return_value=False), \
            patch.object(recording, 'find_existing_product', side_effect=lambda **kw: {'sku': 'body'} if kw['product_title'] in {'可能包含', '2122232425ZU'} else None):
        assert all(runner._private_known_ledger_match('fixture', 'discount', row) == ('', '') for row in rows)
    state = {'backend_usd_ledger': rows}
    runner._reconcile_committed_ledger_facts(state, 'discount', [('可能包含', '$27.99'), ('2122232425ZU', '$7.99')])
    assert all(row['disposition'] == 'requires_detail' for row in rows)
    with patch.object(recording, 'run_already_recorded_product', return_value=False), \
            patch.object(recording, 'find_existing_product', side_effect=lambda **kw: {'sku': 'subscription'} if (kw['product_title'], kw['price_text']) == ('集装箱、金币和铁杯订阅', '$7.99') else None):
        assert runner._private_known_ledger_match('fixture', 'discount', rows[0]) == ('existing_catalog', '集装箱、金币和铁杯订阅')
        assert runner._private_known_ledger_match('fixture', 'discount', rows[1]) == ('', '')
    runner._reconcile_committed_ledger_facts(state, 'discount', [('集装箱、金币和铁杯订阅', '$7.99')])
    assert [row['disposition'] for row in rows] == ['recorded', 'requires_detail']


def test_ledger_header_candidates_do_not_cross_previous_price_row_or_ambiguous_header() -> None:
    frame = {'image_size': [2000, 1600], 'words': [
        {'text': '上一商品标题', 'left': 400, 'top': 200, 'width': 160},
        {'text': '$7.99', 'left': 500, 'top': 500, 'width': 80, 'height': 30},
        {'text': '下一商品标题', 'left': 400, 'top': 650, 'width': 160},
        {'text': '商品内容说明', 'left': 400, 'top': 1000, 'width': 160},
        {'text': '$7.99', 'left': 500, 'top': 1200, 'width': 80, 'height': 30},
    ]}
    assert [g['ocr_title_candidates'] for g in runner._ledger_price_groups(frame)] == [['上一商品标题'], ['下一商品标题']]
    frame['words'].append({'text': '另一候选标题', 'left': 600, 'top': 660, 'width': 160})
    assert runner._ledger_price_groups(frame)[1]['ocr_title_candidates'] == []


def test_lone_usd_group_keeps_its_header_among_non_usd_neighbours() -> None:
    # Frozen 20261003T000821Z raw OCR: USD count is not card count. The
    # adjacent headers belong to cards priced in shards and gold, not USD.
    words = [
        {'text': '进阶战令', 'left': 330, 'top': 220, 'width': 139, 'height': 40},
        {'text': '“花费碎片！”抽奖', 'left': 895, 'top': 221, 'width': 267, 'height': 38},
        {'text': 'KJPZ Tll Jager抽奖', 'left': 1436, 'top': 222, 'width': 305, 'height': 38},
        {'text': '$6.99', 'left': 522, 'top': 972, 'width': 101, 'height': 44},
        {'text': '钢铁捕食者', 'left': 333, 'top': 1068, 'width': 171, 'height': 39},
    ]
    frame = {'image_size': [2074, 1607], 'words': words}
    group, = runner._ledger_price_groups(frame)
    assert group['ocr_title_candidates'] == ['进阶战令']
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)), \
            patch.object(recording, 'find_existing_product', return_value=None), \
            patch.object(recording, 'run_already_recorded_product', return_value=False) as recorded:
        paths = runner.artifact_paths('mixed-currency-header')
        _prime_current_grid(paths, stamp='20261003T000821Z')
        screenshot = runner._current_capture_path(paths)
        runner._write_json(runner._ledger_frame_path(paths, screenshot), {
            **frame, 'ok': True, 'screenshot_path': screenshot,
        })
        state = _verified_category_state('discount')
        runner._update_backend_shop_ledger(paths, state, 'mixed-currency-header', 'discount')
        row, = state['backend_usd_ledger']
        state['active_ledger_product'] = {
            'source_category': 'discount', 'evidence_id': row['evidence_id'],
            'observation_id': row['observation_id'],
            'declared_product_title': '钢铁捕食者', 'declared_price_text': '$6.99',
        }
        runner._save_scan_state(paths, state)
        outcome = runner.recording_product_tool_result({
            'run_id': 'mixed-currency-header', 'recorded': True,
            'product_title': '进阶战令', 'confirmed_price_text': '$6.99', 'source_category': 'discount',
        })
        assert outcome['recorded'] is True
        assert outcome['terminal'] is False
        assert outcome['status'] == 'product_recorded_declaration_mismatch'
        assert '钢铁捕食者' in outcome['reason'] and '进阶战令' in outcome['reason']
        assert '$6.99' in outcome['reason']
        assert 'do not resubmit' in outcome['recovery_hint']
        assert 'Close the recorded detail using ordinary coordinate_click' in outcome['recovery_hint']
        assert 'Continue this turn' in outcome['recovery_hint']
        assert 'ocr_title_candidates' not in outcome['reason']
        assert 'grid_cell' not in outcome['reason']
        state = runner._load_scan_state(paths)
        assert runner._backend_ledger_gate(state, 'discount') == ('', [])
        assert state['backend_usd_ledger'][0]['confirmed_product_title'] == '进阶战令'
        # No declared-title override: only the independent exact raw header +
        # committed detail fact resolved it. A fresh frame reuses those facts.
        assert state['active_ledger_product']['reconciliation_mismatch'] is True
        recorded.side_effect = lambda run_id, **kw: (kw['product_title'], kw['price_text']) == ('进阶战令', '$6.99')
        _prime_current_grid(paths, stamp='20261003T000858Z')
        screenshot = runner._current_capture_path(paths)
        runner._write_json(runner._ledger_frame_path(paths, screenshot), {
            **frame, 'ok': True, 'screenshot_path': screenshot,
        })
        runner._update_backend_shop_ledger(paths, state, 'mixed-currency-header', 'discount')
        assert len(state['backend_usd_ledger']) == 2
        assert runner._backend_ledger_gate(state, 'discount') == ('', [])
    # Two competing headers in the actual price column must stay ambiguous.
    words.append({'text': '另一候选标题', 'left': 630, 'top': 225, 'width': 150, 'height': 38})
    assert runner._ledger_price_groups(frame)[0]['ocr_title_candidates'] == []


def test_recording_feedback_distinguishes_contradictions_from_missing_entry_price_and_family_label() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)):
        paths = runner.artifact_paths('model-comparison')
        for entry_title, entry_price, detail_title, detail_price, members, mismatch in [
            ('同一商品', '$6.99', '同一商品', '$6.99', [], False),
            ('同一商品', '', '同一商品', '$6.99', [], False),
            ('同一商品', '$6.99', '同一商品', '$7.99', [], False),
            ('Brennos集装箱 x3', '$8.99', 'Brennos集装箱系列', '',
             [{'title': 'Brennos集装箱 x1', 'price_text': '$2.99'},
              {'title': 'Brennos集装箱 x3', 'price_text': '$8.99'}], False),
            ('Brennos集装箱 x3', '', 'Brennos集装箱系列', '',
             [{'title': 'Brennos集装箱 x3', 'price_text': '$8.99'}], False),
            ('其他商品', '$8.99', 'Brennos集装箱系列', '',
             [{'title': 'Brennos集装箱 x3', 'price_text': '$8.99'}], True),
        ]:
            runner._save_scan_state(paths, _verified_category_state('discount', active_ledger_product={
                'source_category': 'discount', 'declared_product_title': entry_title,
                'declared_price_text': entry_price,
            }))
            result = runner.recording_product_tool_result({
                'ok': True, 'recorded': True, 'run_id': 'model-comparison',
                'product_title': detail_title, 'confirmed_price_text': detail_price,
                'confirmed_family_members': members, 'source_category': 'discount',
            })
            assert result['ok'] is True and result['recorded'] is True and result['terminal'] is False
            expected_status = 'product_recorded_declaration_mismatch' if mismatch else 'product_recorded'
            if entry_title == detail_title and entry_price and detail_price and entry_price != detail_price:
                expected_status = 'product_recorded_price_corrected'
            assert result['status'] == expected_status
            if not mismatch:
                assert 'recovery_hint' not in result
        rejected = runner.recording_product_tool_result({
            'ok': False, 'recorded': False, 'run_id': 'model-comparison',
            'reason': 'current_detail_capture_required',
        })
        assert rejected['status'] == 'product_recording_rejected'
        assert rejected['reason'] == 'current_detail_capture_required'
        assert rejected['terminal'] is False


def test_lone_usd_ambiguous_first_row_never_falls_through_to_body_text() -> None:
    frame = {'image_size': [2000, 1600], 'words': [
        {'text': '左边商品标题', 'left': 300, 'top': 220, 'width': 120},
        {'text': '右边商品标题', 'left': 1600, 'top': 222, 'width': 120},
        {'text': '可能包含', 'left': 950, 'top': 800, 'width': 100},
        {'text': '$7.99', 'left': 970, 'top': 1000, 'width': 100, 'height': 30},
    ]}
    assert runner._ledger_price_groups(frame)[0]['ocr_title_candidates'] == []


def test_hot_section_heading_never_reopens_recorded_product_obligations() -> None:
    # Real raw coordinates from 20261002T234654Z: the center section heading
    # precedes the product's header in the same price column.
    words = [
        {'text': '当红爆款', 'left': 1063, 'top': 172, 'width': 255, 'height': 64},
        {'text': '优选礼包', 'left': 883, 'top': 270, 'width': 142, 'height': 43},
        {'text': '独家特供', 'left': 1435, 'top': 272, 'width': 142, 'height': 40},
        {'text': '$10.00  $2.99', 'left': 1000, 'top': 1025, 'width': 248, 'height': 42},
        {'text': '$13.40  $1.99', 'left': 1552, 'top': 1024, 'width': 248, 'height': 42},
    ]
    groups = runner._ledger_price_groups({'image_size': [2074, 1607], 'words': words})
    assert {g['price_text']: g['ocr_title_candidates'] for g in groups} == {
        '$2.99': ['优选礼包'], '$1.99': ['独家特供'],
    }
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)), \
            patch.object(recording, 'run_already_recorded_product', side_effect=lambda run_id, **kw: kw['product_title'] in {'优选礼包', '独家特供'}), \
            patch.object(recording, 'find_existing_product', return_value=None):
        paths = runner.artifact_paths('hot-header-refresh')
        state = _verified_category_state('hot')
        for stamp in ('20261002T234654Z', '20261002T234726Z'):
            _prime_current_grid(paths, stamp=stamp)
            screenshot = runner._current_capture_path(paths)
            runner._write_json(runner._ledger_frame_path(paths, screenshot), {
                'ok': True, 'screenshot_path': screenshot, 'image_size': [2074, 1607], 'words': words,
            })
            runner._update_backend_shop_ledger(paths, state, 'hot-header-refresh', 'hot')
            assert runner._backend_ledger_gate(state, 'hot') == ('', [])
        assert len(state['backend_usd_ledger']) == 4


def test_existing_product_lookup_rejects_ambiguous_skus_and_other_category() -> None:
    product = {'sku': 'one', 'name': '同名商品', 'category': 'discount', 'usd_price': 7.99}
    with patch.object(arsenal_catalog, 'shop_front_config', return_value={'products': [product, {**product, 'sku': 'two'}]}):
        assert recording.find_existing_product(product_title='同名商品', price_text='$7.99', source_category='discount') is None
    with patch.object(arsenal_catalog, 'shop_front_config', return_value={'products': [product, {**product, 'sku': 'tank', 'category': 'tank'}]}):
        assert recording.find_existing_product(product_title='同名商品', price_text='$7.99', source_category='discount')['sku'] == 'one'


def test_known_product_skip_resolves_only_grid_bound_evidence_group() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)),
            patch.object(runner, 'ACTIVE_RUN_PATH', Path(tmp) / 'active.json'),
            patch.object(recording, 'find_existing_product', return_value={'sku': 'known'}),
            patch.object(recording, 'run_already_recorded_product', return_value=False),
            patch.object(runner, '_run_windows_store_page_action', side_effect=AssertionError('known product must skip click')),
        ):
            paths = runner.artifact_paths('known-group')
            runner.set_active_run('known-group', paths)
            grid_path = _prime_current_grid(paths)
            screenshot = runner._current_capture_path(paths)
            grid = json.loads(grid_path.read_text(encoding='utf-8'))
            grid.update({'coordinate_origin_offset': [13, 58], 'cells': [
                {'id': 'R07C07', 'center': [530, 842]},
                {'id': 'R07C14', 'center': [1460, 842]},
            ]})
            runner._write_json(grid_path, grid)
            runner._save_scan_state(paths, _verified_category_state('discount', backend_usd_ledger=[
                {'key': 'discount|left', 'evidence_id': 'left', 'source_category': 'discount', 'price_text': '$7.99', 'price_bbox': [530, 900, 80, 24], 'disposition': 'requires_detail', 'screenshots': [screenshot]},
                {'key': 'discount|right', 'evidence_id': 'right', 'source_category': 'discount', 'price_text': '$7.99', 'price_bbox': [1460, 900, 80, 24], 'disposition': 'requires_detail', 'screenshots': [screenshot]},
            ]))
            result = _run_catalog_action('open_product_detail', {
                'run_id': 'known-group', 'grid_cell': 'R07C07', 'product_title': '已知商品', 'price_text': '$7.99',
            })
            assert result['status'] == 'existing_product_observed'
            rows = runner._load_scan_state(paths)['backend_usd_ledger']
            assert [row['disposition'] for row in rows] == ['existing_catalog', 'requires_detail']


def test_model_known_selection_corrects_only_same_card_stale_price_evidence() -> None:
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)),
        patch.object(runner, 'ACTIVE_RUN_PATH', Path(tmp) / 'active.json'),
        patch.object(recording, 'find_existing_product', return_value={'sku': 'steel'}),
        patch.object(recording, 'run_already_recorded_product', return_value=False),
        patch.object(runner, '_run_windows_store_page_action', side_effect=AssertionError('known must skip')),
    ):
        paths = runner.artifact_paths('stale-model-selection')
        runner.set_active_run('stale-model-selection', paths)
        grid_path = _prime_current_grid(paths)
        screenshot = runner._current_capture_path(paths)
        grid = json.loads(grid_path.read_text(encoding='utf-8'))
        grid['cells'] = [{'id': 'R07C07', 'center': [560, 700]}]
        runner._write_json(grid_path, grid)
        old = {'evidence_id': 'old', 'observation_id': 'old:5', 'source_category': 'discount',
               'viewport_generation': 5, 'image_size': [2000, 1600],
               'price_text': '$15', 'price_bbox': [500, 900, 150, 40],
               'ocr_title_candidates': ['钢铁捕食者'], 'disposition': 'requires_detail',
               'screenshots': ['transition.png']}
        current = {**old, 'evidence_id': 'current', 'observation_id': 'current:5',
                   'price_text': '$44.99', 'screenshots': [screenshot]}
        controls = [
            {**old, 'evidence_id': 'neighbour', 'price_bbox': [1200, 900, 150, 40]},
            {**old, 'evidence_id': 'other-title', 'ocr_title_candidates': ['其他商品']},
            {**old, 'evidence_id': 'other-category', 'source_category': 'tank'},
            {**old, 'evidence_id': 'other-viewport', 'viewport_generation': 4},
            {**old, 'evidence_id': 'other-size', 'image_size': [1000, 800]},
            {**old, 'evidence_id': 'same-frame', 'screenshots': [screenshot]},
            {**old, 'evidence_id': 'ambiguous-title', 'ocr_title_candidates': ['钢铁捕食者', '其他商品']},
        ]
        runner._save_scan_state(paths, _verified_category_state(
            'discount', ledger_viewport_generation=5, backend_usd_ledger=[old, current, *controls]))
        result = _run_catalog_action('open_product_detail', {
            'run_id': 'stale-model-selection', 'grid_cell': 'R07C07',
            'product_title': '钢铁捕食者', 'price_text': '$44.99',
        })
        assert result['status'] == 'existing_product_observed'
        rows = runner._load_scan_state(paths)['backend_usd_ledger']
        assert [row['disposition'] for row in rows] == ['existing_catalog'] * 2 + ['requires_detail'] * len(controls)
        assert rows[0]['price_text'] == '$15'  # original evidence remains auditable
        assert rows[0]['confirmed_price_text'] == '$44.99'
        assert rows[0]['superseded_by_observation_id'] == 'current:5'


def test_same_product_saved_detail_price_supersedes_provisional_entry_price() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)):
        paths = runner.artifact_paths('detail-price-correction')
        for family in (False, True):
            title = 'Brennos集装箱 x10' if family else '普通商品'
            row = {'evidence_id': 'selected', 'observation_id': 'selected:5',
                   'source_category': 'discount', 'price_text': '$29.99',
                   'disposition': 'requires_detail', 'screenshots': ['transition.png']}
            runner._save_scan_state(paths, _verified_category_state('discount', backend_usd_ledger=[
                row, {**row, 'evidence_id': 'neighbour', 'observation_id': 'neighbour:5'},
            ], active_ledger_product={
                'source_category': 'discount', 'evidence_id': 'selected', 'observation_id': 'selected:5',
                'declared_product_title': title, 'declared_price_text': '$29.99',
            }))
            result = runner.recording_product_tool_result({
                'ok': True, 'recorded': True, 'run_id': 'detail-price-correction',
                'source_category': 'discount', 'product_title': 'Brennos系列' if family else title,
                'confirmed_price_text': '' if family else '$27.99',
                'confirmed_family_members': [{'title': title, 'price_text': '$27.99'}] if family else [],
            })
            state = runner._load_scan_state(paths)
            assert result['status'] == 'product_recorded_price_corrected'
            assert state['backend_usd_ledger'][0]['confirmed_product_title'] == title
            assert state['backend_usd_ledger'][0]['confirmed_price_text'] == '$27.99'
            assert state['backend_usd_ledger'][1]['disposition'] == 'requires_detail'
            assert 'active_ledger_product' not in state


def test_category_completion_ledger_rejection_exposes_fallible_candidates_and_current_frame_recovery() -> None:
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)),
        patch.object(runner, 'ACTIVE_RUN_PATH', Path(tmp) / 'active.json'),
        patch.object(runner, '_run_windows_store_page_action', side_effect=AssertionError('missing USD must block')),
    ):
        paths = runner.artifact_paths('ledger-recovery-contract')
        runner.set_active_run('ledger-recovery-contract', paths)
        _prime_current_grid(paths)
        runner._save_scan_state(paths, _verified_category_state('discount', completed_categories=['activity_offer', 'hot'], backend_usd_ledger=[{
            'source_category': 'discount', 'price_text': '$15.00', 'disposition': 'requires_detail',
            'ocr_title_candidates': ['钢铁捕食者'], 'screenshots': [runner._current_capture_path(paths)],
        }]))
        result = _run_catalog_action('category_complete', {
            'run_id': 'ledger-recovery-contract',
            'source_category': 'discount',
            'boundary_status': 'bottom',
        })
        assert result['status'] == 'backend_ledger_unresolved'
        assert result['terminal'] is False and result['executed'] is False
        assert result['unresolved_backend_usd_ledger'][0]['ocr_title_candidates'] == ['钢铁捕食者']
        assert 'fallible OCR observations' in result['recovery_hint']
        assert 'OCR ledger never vetoes scroll_store' in result['recovery_hint']
        assert 'CURRENT visible card' in result['recovery_hint']


def test_open_ledger_binding_requires_grid_geometry_and_a_unique_nearest_group() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)):
        paths = runner.artifact_paths('binding-ambiguity')
        grid_path = _prime_current_grid(paths)
        screenshot = runner._current_capture_path(paths)
        state = _verified_category_state('discount', backend_usd_ledger=[
            {'key': 'discount|a', 'evidence_id': 'a', 'source_category': 'discount', 'price_text': '$7.99',
             'price_bbox': [80, 90, 20, 20], 'disposition': 'requires_detail', 'screenshots': [screenshot]},
            {'key': 'discount|b', 'evidence_id': 'b', 'source_category': 'discount', 'price_text': '$7.99',
             'price_bbox': [100, 90, 20, 20], 'disposition': 'requires_detail', 'screenshots': [screenshot]},
        ])
        payload = {'grid_cell': 'R07C07', 'product_title': '模型选择', 'price_text': '$7.99'}
        assert runner._bind_open_to_ledger_evidence(paths, state, 'discount', payload) == {}
        grid = json.loads(grid_path.read_text(encoding='utf-8'))
        grid['cells'] = [{'id': 'R07C07', 'center': [100, 100]}]
        runner._write_json(grid_path, grid)
        assert runner._bind_open_to_ledger_evidence(paths, state, 'discount', payload) == {}


def test_committed_detail_reconciles_only_bound_group_and_preserves_wrong_or_same_price_neighbour() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)):
        paths = runner.artifact_paths('reconcile-group')
        runner._save_scan_state(paths, _verified_category_state('discount', backend_usd_ledger=[
            {'key': 'discount|left', 'evidence_id': 'left', 'source_category': 'discount', 'price_text': '$7.99', 'disposition': 'requires_detail', 'screenshots': ['shop.png']},
            {'key': 'discount|right', 'evidence_id': 'right', 'source_category': 'discount', 'price_text': '$7.99', 'disposition': 'requires_detail', 'screenshots': ['shop.png']},
        ], active_ledger_product={
            'source_category': 'discount', 'evidence_id': 'left', 'declared_product_title': '正确商品', 'declared_price_text': '$7.99',
        }))
        runner.recording_product_tool_result({
            'run_id': 'reconcile-group', 'recorded': True, 'product_title': '错误详情',
            'confirmed_price_text': '$7.99', 'source_category': 'discount',
        })
        wrong = runner._load_scan_state(paths)
        assert [row['disposition'] for row in wrong['backend_usd_ledger']] == ['requires_detail', 'requires_detail']
        assert wrong['active_ledger_product']['reconciliation_mismatch'] is True
        wrong['active_ledger_product']['declared_product_title'] = '正确商品'
        wrong['active_ledger_product'].pop('reconciliation_mismatch', None)
        runner._save_scan_state(paths, wrong)
        runner.recording_product_tool_result({
            'run_id': 'reconcile-group', 'recorded': True, 'product_title': '正确商品',
            'confirmed_price_text': '$7.99', 'source_category': 'discount',
        })
        assert [row['disposition'] for row in runner._load_scan_state(paths)['backend_usd_ledger']] == ['recorded', 'requires_detail']


def test_committed_family_members_reconcile_bound_price_group_only() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)):
        paths = runner.artifact_paths('family-group')
        runner._save_scan_state(paths, _verified_category_state('discount', backend_usd_ledger=[
            {'key': 'discount|family', 'evidence_id': 'family', 'source_category': 'discount', 'price_text': '$7.99', 'disposition': 'requires_detail', 'screenshots': ['shop.png']},
            {'key': 'discount|other', 'evidence_id': 'other', 'source_category': 'discount', 'price_text': '$27.99', 'disposition': 'requires_detail', 'screenshots': ['shop.png']},
        ], active_ledger_product={
            'source_category': 'discount', 'evidence_id': 'family', 'declared_product_title': '订阅系列', 'declared_price_text': '$7.99',
        }))
        runner.recording_product_tool_result({
            'run_id': 'family-group', 'recorded': True, 'product_title': '订阅系列', 'source_category': 'discount',
            'confirmed_price_text': '', 'confirmed_family_members': [{'title': '铁杯订阅', 'price_text': '$7.99'}],
        })
        mismatched = runner._load_scan_state(paths)
        assert [row['disposition'] for row in mismatched['backend_usd_ledger']] == ['requires_detail', 'requires_detail']
        assert mismatched['active_ledger_product']['reconciliation_mismatch'] is True
        mismatched['active_ledger_product']['declared_product_title'] = '铁杯订阅'
        mismatched['active_ledger_product'].pop('reconciliation_mismatch', None)
        runner._save_scan_state(paths, mismatched)
        runner.recording_product_tool_result({
            'run_id': 'family-group', 'recorded': True, 'product_title': '订阅系列', 'source_category': 'discount',
            'confirmed_price_text': '', 'confirmed_family_members': [{'title': '铁杯订阅', 'price_text': '$7.99'}],
        })
        assert [row['disposition'] for row in runner._load_scan_state(paths)['backend_usd_ledger']] == ['recorded', 'requires_detail']


def test_committed_exact_fact_reconciles_only_matching_historical_evidence() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)):
        paths = runner.artifact_paths('historical-reconcile')
        runner._save_scan_state(paths, _verified_category_state('discount', backend_usd_ledger=[
            {'key': 'discount|old', 'evidence_id': 'old', 'source_category': 'discount', 'price_text': '$7.99',
             'ocr_title_candidates': ['已录历史商品'], 'disposition': 'requires_detail', 'screenshots': ['old.png']},
            {'key': 'discount|other', 'evidence_id': 'other', 'source_category': 'discount', 'price_text': '$7.99',
             'ocr_title_candidates': ['同价其他商品'], 'disposition': 'requires_detail', 'screenshots': ['old.png']},
            {'key': 'discount|active', 'evidence_id': 'active', 'source_category': 'discount', 'price_text': '$7.99',
             'disposition': 'requires_detail', 'screenshots': ['new.png']},
        ], active_ledger_product={
            'source_category': 'discount', 'evidence_id': 'active', 'declared_product_title': '不同点击意图', 'declared_price_text': '$7.99',
        }))
        runner.recording_product_tool_result({
            'run_id': 'historical-reconcile', 'recorded': True, 'product_title': '已录历史商品',
            'confirmed_price_text': '$7.99', 'source_category': 'discount',
        })
        state = runner._load_scan_state(paths)
        assert [row['disposition'] for row in state['backend_usd_ledger']] == ['recorded', 'requires_detail', 'requires_detail']
        assert state['active_ledger_product']['reconciliation_mismatch'] is True


def test_exact_private_record_match_resolves_fresh_same_viewport_evidence() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)), \
            patch.object(recording, 'run_already_recorded_product', return_value=True), \
            patch.object(recording, 'find_existing_product', return_value=None):
        paths = runner.artifact_paths('signature-recapture')
        first = paths['store_scans'] / 'raw_observation_first.png'
        second = paths['store_scans'] / 'raw_observation_second.png'
        first.parent.mkdir(parents=True, exist_ok=True)
        first.write_bytes(b'first')
        second.write_bytes(b'second')
        words = [{'text': '精确已录商品', 'left': 330, 'top': 240, 'width': 140}, {'text': '$7.99', 'left': 530, 'top': 930, 'width': 80}]
        runner._write_json(runner._ledger_frame_path(paths, str(first)), {'ok': True, 'screenshot_path': str(first), 'image_size': [2074, 1607], 'words': words})
        runner._write_json(runner._ledger_frame_path(paths, str(second)), {'ok': True, 'screenshot_path': str(second), 'image_size': [2074, 1607], 'words': words})
        state = _verified_category_state('discount')
        runner._write_json(paths['page_fact'], {'screenshot_path': str(first)})
        runner._update_backend_shop_ledger(paths, state, 'signature-recapture', 'discount')
        runner._write_json(paths['page_fact'], {'screenshot_path': str(second)})
        runner._update_backend_shop_ledger(paths, state, 'signature-recapture', 'discount')
        assert len(state['backend_usd_ledger']) == 2
        assert [row['disposition'] for row in state['backend_usd_ledger']] == ['recorded', 'recorded']
        assert state['backend_usd_ledger'][0]['evidence_id'] != state['backend_usd_ledger'][1]['evidence_id']


def test_geometry_and_price_do_not_resolve_new_viewport_evidence_after_scroll() -> None:
    with tempfile.TemporaryDirectory() as tmp, patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp)), \
            patch.object(recording, 'run_already_recorded_product', return_value=False), \
            patch.object(recording, 'find_existing_product', return_value=None):
        paths = runner.artifact_paths('signature-scroll')
        first = paths['store_scans'] / 'raw_observation_first.png'
        second = paths['store_scans'] / 'raw_observation_second.png'
        first.parent.mkdir(parents=True, exist_ok=True)
        first.write_bytes(b'first')
        second.write_bytes(b'second')
        words = [{'text': '未知商品', 'left': 330, 'top': 240, 'width': 140}, {'text': '$7.99', 'left': 530, 'top': 930, 'width': 80}]
        runner._write_json(runner._ledger_frame_path(paths, str(first)), {'ok': True, 'screenshot_path': str(first), 'image_size': [2074, 1607], 'words': words})
        runner._write_json(runner._ledger_frame_path(paths, str(second)), {'ok': True, 'screenshot_path': str(second), 'image_size': [2074, 1607], 'words': words})
        state = _verified_category_state('discount')
        runner._write_json(paths['page_fact'], {'screenshot_path': str(first)})
        runner._update_backend_shop_ledger(paths, state, 'signature-scroll', 'discount')
        state['backend_usd_ledger'][0]['disposition'] = 'recorded'
        runner._advance_ledger_viewport_generation(state)
        runner._write_json(paths['page_fact'], {'screenshot_path': str(second)})
        runner._update_backend_shop_ledger(paths, state, 'signature-scroll', 'discount')
        assert [row['disposition'] for row in state['backend_usd_ledger']] == ['recorded', 'requires_detail']


def test_run_recorded_lookup_includes_exact_family_member_within_category() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        record_path = Path(tmp) / 'record.json'
        runner._write_json(record_path, {'records': [{
            'source_category': 'discount', 'product_title': '订阅系列', 'price_text': '',
            'family_members': [{'title': '铁杯订阅', 'price_text': '$7.99'}],
        }]})
        with patch.object(recording, '_record_path', return_value=record_path):
            assert recording.run_already_recorded_product(
                'family-history', product_title='铁杯订阅', price_text='$7.99', source_category='discount')
            assert not recording.run_already_recorded_product(
                'family-history', product_title='铁杯订阅', price_text='$7.99', source_category='hot')


def test_pending_family_reopens_only_original_entry_without_losing_members() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp) / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', Path(tmp) / 'active.json'),
            patch.object(runner, '_run_windows_store_page_action', return_value=SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')) as move,
            patch.object(runner, '_capture_after_runner_action', side_effect=lambda paths, *, action: _post_action_capture(paths, page_type='product_detail_page')),
        ):
            paths = runner.artifact_paths('family-reopen')
            _prime_current_grid(paths)
            traversal = {
                'first_member_key': 'a|9.99', 'current_member_key': 'b|19.99',
                'observed_members': [{'title': 'A', 'price_text': '$9.99'}, {'title': 'B', 'price_text': '$19.99'}],
                'entry_product': {'source_category': 'discount', 'product_title': '系列入口', 'price_text': '$9.99'},
            }
            runner._save_scan_state(paths, _verified_category_state('discount', family_traversal=traversal))
            rejected = _run_catalog_action('open_product_detail', {
                'run_id': 'family-reopen', 'grid_cell': 'R06C07', 'product_title': '其他商品', 'price_text': '$9.99',
            })
            assert rejected['status'] == 'family_recording_incomplete'
            assert rejected['terminal'] is False
            assert rejected['required_action'] == 'open_product_detail'
            move.assert_not_called()
            assert runner._load_scan_state(paths)['family_traversal'] == traversal
            recovered = _run_catalog_action('open_product_detail', {
                'run_id': 'family-reopen', 'grid_cell': 'R14C07', 'product_title': '系列入口',
                'price_text': '$9.99', 'reason': 'reopen the original family card with its own visible USD price',
            })
            assert recovered['ok'] is True
            move.assert_called_once()
            assert runner._load_scan_state(paths)['family_traversal'] == traversal


def test_pending_family_reopen_accepts_current_rotated_quantity_and_price() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp) / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', Path(tmp) / 'active.json'),
            patch.object(runner, '_run_windows_store_page_action', return_value=SimpleNamespace(
                returncode=0, stdout='{"executed": true}', stderr='')) as move,
            patch.object(runner, '_capture_after_runner_action', side_effect=lambda paths, *, action: _post_action_capture(
                paths, page_type='product_detail_page')),
        ):
            paths = runner.artifact_paths('family-rotated-reopen')
            _prime_current_grid(paths)
            traversal = {
                'first_member_key': '恶意保险箱的恶意钥匙x20|49.99',
                'current_member_key': '恶意保险箱的恶意钥匙x20|49.99',
                'observed_members': [{'title': '恶意保险箱的恶意钥匙 x20', 'price_text': '$49.99'}],
                'entry_product': {
                    'source_category': 'discount',
                    'declared_product_title': '恶意保险箱的恶意钥匙 x20',
                    'declared_price_text': '$49.99',
                },
            }
            runner._save_scan_state(paths, _verified_category_state('discount', family_traversal=traversal))

            recovered = _run_catalog_action('open_product_detail', {
                'run_id': 'family-rotated-reopen', 'grid_cell': 'R14C07',
                'product_title': '恶意保险箱的恶意钥匙 x5', 'price_text': '$9.99',
                'reason': 'reopen the same visible family card at its current rotated member',
            })

            assert recovered['ok'] is True
            move.assert_called_once()
            assert runner._load_scan_state(paths)['family_traversal'] == traversal


def test_uncertain_family_next_preserves_fresh_detail_for_one_model_recording() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp) / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', Path(tmp) / 'active.json'),
            patch.object(runner, '_run_windows_store_page_action', return_value=SimpleNamespace(
                returncode=0, stdout='{"executed": false, "status": "store_page_action_execution_unknown"}', stderr='')) as move,
            patch.object(recording, 'RUNS_ROOT', Path(tmp) / 'records'),
        ):
            paths = runner.artifact_paths('family-uncertain-next')
            initial_grid = _prime_current_grid(paths, stamp='20261027T080800Z')
            initial = runner._load_current_page_fact(paths)
            initial.update(page_type='product_detail_page', source_category='discount',
                           visual_grid={'ok': True, 'grid_json': str(initial_grid)})
            initial_grid_data = json.loads(initial_grid.read_text(encoding='utf-8'))
            initial_grid_data['source_image'] = initial['screenshot_path']
            runner._write_json(initial_grid, initial_grid_data)
            runner._write_json(paths['page_fact'], initial)
            runner._save_last_product_detail_capture(paths, {'source_category': 'discount'}, initial)
            first_member = {
                'title': '恶意保险箱的恶意钥匙 x1', 'price_text': '$1.99',
                'contents': [], 'labels': [], 'remaining_delist_time': '',
                'screenshot_path': initial['screenshot_path'],
                '_frame_digest': runner._screenshot_digest(initial['screenshot_path']),
            }
            traversal = {
                'first_member_key': recording.family_member_key(first_member),
                'current_member_key': recording.family_member_key(first_member),
                'observed_members': [first_member], 'unchanged_count': 0,
                'last_recorded_frame': initial['screenshot_path'],
                'entry_product': {'source_category': 'discount', 'declared_product_title': first_member['title'],
                                  'declared_price_text': first_member['price_text']},
            }
            runner._save_scan_state(paths, _verified_category_state('discount', family_traversal=traversal))

            fresh_grid = _prime_current_grid(paths, stamp='20261027T080801Z')
            fresh = runner._load_current_page_fact(paths)
            fresh.update(page_type='product_detail_page', source_category='discount',
                         visual_grid={'ok': True, 'grid_json': str(fresh_grid)})
            fresh_grid_data = json.loads(fresh_grid.read_text(encoding='utf-8'))
            fresh_grid_data['source_image'] = fresh['screenshot_path']
            runner._write_json(fresh_grid, fresh_grid_data)
            runner._write_json(paths['page_fact'], initial)

            with patch.object(runner, '_capture_after_runner_action', return_value=fresh):
                result = _run_catalog_action('coordinate_click', {
                    'run_id': 'family-uncertain-next', 'page_type': 'product_detail_page',
                    'grid_cell': 'R14C18', 'reason': 'visible 下一个 control',
                })

            assert result['status'] == 'store_page_action_execution_unknown'
            assert result['required_action'] == 'recording_product'
            assert move.call_count == 1
            assert runner._current_bound_detail_capture(paths)['screenshot_path'] == fresh['screenshot_path']
            assert len(runner._load_scan_state(paths)['family_traversal']['observed_members']) == 1

            unrelated = recording.bind_catalog_run({
                'product_title': '无关商品', 'price_text': '$9.99',
                'is_family_product': True, 'family_display_mode': 'paged_next',
                'remaining_delist_time': '', 'reason': 'must not enter the pending family',
            }, active_run_id='family-uncertain-next')
            unrelated['layout_evidence'] = _recording_layout(unrelated)
            rejected = runner.validate_recording_product_against_current_detail(
                'family-uncertain-next', unrelated)
            assert rejected['reason'] == 'uncertain_family_member_identity_mismatch'
            assert len(runner._load_scan_state(paths)['family_traversal']['observed_members']) == 1

            with patch.object(runner, '_capture_after_runner_action', return_value=fresh):
                waited = _run_catalog_action('waiting', {
                    'run_id': 'family-uncertain-next', 'page_type': 'product_detail_page',
                    'reason': 'refresh the uncertain family detail without another click',
                })
            assert waited['status'] == 'observed'
            rejected_after_wait = runner.validate_recording_product_against_current_detail(
                'family-uncertain-next', unrelated)
            assert rejected_after_wait['reason'] == 'uncertain_family_member_identity_mismatch'
            assert len(runner._load_scan_state(paths)['family_traversal']['observed_members']) == 1

            payload = recording.bind_catalog_run({
                'product_title': '恶意保险箱的恶意钥匙 x5', 'price_text': '$9.99',
                'is_family_product': True, 'family_display_mode': 'paged_next',
                'remaining_delist_time': '', 'reason': 'current visible member after uncertain next',
            }, active_run_id='family-uncertain-next')
            payload['layout_evidence'] = _recording_layout(payload)
            accepted = runner.validate_recording_product_against_current_detail('family-uncertain-next', payload)
            assert accepted['recording_pending'] is True
            members = runner._load_scan_state(paths)['family_traversal']['observed_members']
            assert [(item['title'], item['price_text']) for item in members] == [
                ('恶意保险箱的恶意钥匙 x1', '$1.99'),
                ('恶意保险箱的恶意钥匙 x5', '$9.99'),
            ]

            bad_screenshot = paths['store_scans'] / 'raw_observation_20261027T080802Z.png'
            bad_screenshot.write_bytes(b'partial-png')
            bad_capture = {
                'page_type': 'product_detail_page', 'source_category': 'discount',
                'screenshot_path': str(bad_screenshot),
                'visual_grid': {'ok': False, 'blockers': ['OSError: unrecognized data stream contents']},
            }
            with (
                patch.object(runner, '_capture_after_runner_action', return_value=bad_capture) as recapture,
                patch.object(runner, '_visual_grid_for_screenshot', return_value=bad_capture['visual_grid']),
            ):
                failed_capture = _run_catalog_action('coordinate_click', {
                    'run_id': 'family-uncertain-next', 'page_type': 'product_detail_page',
                    'grid_cell': 'R14C18', 'reason': 'visible 下一个 control after x5',
                })
            assert failed_capture['status'] == 'capture_grid_unavailable'
            assert recapture.call_count == 3
            assert len(runner._load_scan_state(paths)['family_traversal']['observed_members']) == 2
            retained = json.loads(paths['last_product_detail_capture'].read_text(encoding='utf-8'))
            assert retained['screenshot_path'] == fresh['screenshot_path']


def test_pending_family_reopens_original_ledger_bound_entry_fields() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp) / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', Path(tmp) / 'active.json'),
            patch.object(runner, '_run_windows_store_page_action', return_value=SimpleNamespace(
                returncode=0, stdout='{"executed": true}', stderr='')) as move,
            patch.object(runner, '_capture_after_runner_action', side_effect=lambda paths, *, action: _post_action_capture(
                paths, page_type='product_detail_page')),
        ):
            paths = runner.artifact_paths('family-ledger-reopen')
            _prime_current_grid(paths)
            traversal = {
                'first_member_key': '强力组合|34.99',
                'current_member_key': '强力组合|34.99',
                'observed_members': [{'title': '强力组合', 'price_text': '$34.99'}],
                'entry_product': {
                    'source_category': 'discount',
                    'declared_product_title': '强力组合',
                    'declared_price_text': '',
                    'requires_detail_reason': 'purchase_count_marker',
                },
            }
            runner._save_scan_state(paths, _verified_category_state('discount', family_traversal=traversal))
            recovered = _run_catalog_action('open_product_detail', {
                'run_id': 'family-ledger-reopen', 'grid_cell': 'R08C19',
                'product_title': '强力组合', 'price_text': '$34.99',
                'reason': 'reopen the ledger-bound original family entry',
            })
            assert recovered['ok'] is True
            move.assert_called_once()
            assert runner._load_scan_state(paths)['family_traversal'] == traversal


def test_bound_detail_recording_can_refresh_frame_then_record_without_clicking() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp) / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', Path(tmp) / 'active.json'),
            patch.object(runner, '_run_windows_store_page_action', side_effect=AssertionError('frame refresh must not click')),
        ):
            paths = runner.artifact_paths('detail-refresh')
            grid = _prime_current_grid(paths)
            grid_data = json.loads(grid.read_text(encoding='utf-8'))
            grid_data['source_image'] = grid_data['original_source_image']
            runner._write_json(grid, grid_data)
            runner._save_scan_state(paths, _verified_category_state('discount'))
            payload = {'page_type': 'product_detail_page', 'product_title': '新商品', 'price_text': '$9.99', 'is_family_product': False,
                       'remaining_delist_time': '', 'reason': 'current detail'}
            payload['layout_evidence'] = _recording_layout(payload)
            capture = runner._load_current_page_fact(paths)
            capture['page_type'] = 'product_detail_page'
            capture['page_type_owner'] = 'qqma_current_image'
            capture['visual_grid'] = {'ok': True, 'grid_json': str(grid)}
            runner._write_json(paths['page_fact'], capture)
            candidate = runner._bind_product_detail_candidate(
                paths, capture, {'source_category': 'discount', **payload})
            assert candidate
            runner._save_last_product_detail_capture(paths, payload, candidate)
            assert runner.validate_recording_product_against_current_detail('detail-refresh', dict(payload)) == {'ok': True}
            with patch.object(runner, '_observe_current_page', return_value=capture):
                observed = _run_catalog_action('waiting', {
                    'run_id': 'detail-refresh', 'page_type': 'product_detail_page',
                    'reason': 'rejection requires a fresh frame; current pixels show the detail',
                })
            assert observed['ok'] is True
            accepted = runner.validate_recording_product_against_current_detail('detail-refresh', payload)
            assert accepted['ok'] is True, accepted
            assert payload['source_category'] == 'discount'
            assert json.loads(paths['command'].read_text(encoding='utf-8'))['action'] == 'waiting'


def test_waiting_and_coordinate_click_cannot_forge_detail_entry_provenance() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', Path(tmp) / 'artifacts'),
            patch.object(runner, 'ACTIVE_RUN_PATH', Path(tmp) / 'active.json'),
            patch.object(runner, '_run_windows_store_page_action', return_value=SimpleNamespace(returncode=0, stdout='{"executed": true}', stderr='')),
        ):
            paths = runner.artifact_paths('forged-detail')
            grid = _prime_current_grid(paths)
            grid_data = json.loads(grid.read_text(encoding='utf-8'))
            grid_data['source_image'] = grid_data['original_source_image']
            runner._write_json(grid, grid_data)
            runner._save_scan_state(paths, _verified_category_state('discount'))
            capture = runner._load_current_page_fact(paths)
            capture['visual_grid'] = {'ok': True, 'grid_json': str(grid)}
            runner._write_json(paths['page_fact'], capture)
            with patch.object(runner, '_observe_current_page', return_value=capture):
                waiting = _run_catalog_action('waiting', {
                    'run_id': 'forged-detail', 'page_type': 'product_detail_page',
                    'reason': 'model label alone must not create detail provenance',
                })
            assert waiting['ok'] is True
            assert not paths['last_product_detail_capture'].exists()
            rejected = runner.validate_recording_product_against_current_detail('forged-detail', {
                'page_type': 'product_detail_page', 'product_title': '未知商品', 'price_text': '$9.99', 'is_family_product': False,
                'remaining_delist_time': '', 'reason': 'must not record from shop',
            })
            assert rejected['reason'] == 'current_detail_capture_required'
            assert 'required_action' not in rejected
            assert 'cannot enter a detail' in rejected['recovery_hint']
            assert 'known/already recorded' in rejected['recovery_hint']

            runner._write_json(paths['store_action_result'], {'ok': True, 'executed': True})
            with patch.object(runner, '_capture_after_runner_action', return_value=capture):
                clicked = _run_catalog_action('coordinate_click', {
                    'run_id': 'forged-detail', 'page_type': 'product_detail_page', 'grid_cell': 'R03C03',
                    'reason': 'a generic detail control cannot establish entry provenance',
                })
            assert clicked['ok'] is True
            assert not paths['last_product_detail_capture'].exists()


def test_bound_detail_can_continue_through_loading_but_loading_cannot_create_entry(tmp_path: Path) -> None:
    with (
        patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts'),
        patch.object(runner, 'ACTIVE_RUN_PATH', tmp_path / 'active.json'),
        patch.object(runner, '_run_windows_store_page_action', side_effect=AssertionError('waiting must not click')),
    ):
        def prepared_capture(paths: dict[str, Path], stamp: str, page_type: str) -> dict[str, object]:
            grid = _prime_current_grid(paths, stamp=stamp)
            grid_data = json.loads(grid.read_text(encoding='utf-8'))
            grid_data['source_image'] = grid_data['original_source_image']
            runner._write_json(grid, grid_data)
            capture = runner._load_current_page_fact(paths)
            capture.update(page_type=page_type, visual_grid={'ok': True, 'grid_json': str(grid)})
            return capture

        paths = runner.artifact_paths('loading-continuation')
        runner._save_scan_state(paths, _verified_category_state('discount'))
        entry = prepared_capture(paths, 'entry', 'product_detail_page')
        runner._write_json(paths['page_fact'], entry)
        payload = {'source_category': 'discount', 'product_title': '已执行入口', 'price_text': '$9.99'}
        bound = runner._bind_product_detail_candidate(paths, entry, payload)
        runner._save_last_product_detail_capture(paths, payload, bound)
        assert runner._current_bound_detail_capture(paths)

        loading = prepared_capture(paths, 'loading', 'loading_page')
        runner._write_json(paths['page_fact'], entry)
        with patch.object(runner, '_observe_current_page', return_value=loading):
            observed = _run_catalog_action('waiting', {
                'run_id': 'loading-continuation', 'page_type': 'loading_page',
                'reason': 'the executed detail is still loading',
            })
        assert observed['ok'] is True
        retained = json.loads(paths['last_product_detail_capture'].read_text(encoding='utf-8'))
        assert retained['loading_continuation_screenshot_path'] == loading['screenshot_path']
        assert not runner._current_bound_detail_capture(paths)

        detail = prepared_capture(paths, 'detail', 'product_detail_page')
        runner._write_json(paths['page_fact'], loading)
        with patch.object(runner, '_observe_current_page', return_value=detail):
            refreshed = _run_catalog_action('waiting', {
                'run_id': 'loading-continuation', 'page_type': 'product_detail_page',
                'reason': 'the same executed detail is visible after loading',
            })
        assert refreshed['ok'] is True
        assert runner._current_bound_detail_capture(paths)['screenshot_path'] == detail['screenshot_path']

        shop = prepared_capture(paths, 'shop-exit', 'shop_page')
        runner._write_json(paths['page_fact'], detail)
        with patch.object(runner, '_observe_current_page', return_value=shop):
            left_detail = _run_catalog_action('waiting', {
                'run_id': 'loading-continuation', 'page_type': 'shop_page',
                'reason': 'the model explicitly returned to the shop',
            })
        assert left_detail['ok'] is True
        assert not paths['last_product_detail_capture'].exists()

        unbound_paths = runner.artifact_paths('loading-without-entry')
        runner._save_scan_state(unbound_paths, _verified_category_state('discount'))
        no_entry_loading = prepared_capture(unbound_paths, 'no-entry-loading', 'loading_page')
        with patch.object(runner, '_observe_current_page', return_value=no_entry_loading):
            _run_catalog_action('waiting', {
                'run_id': 'loading-without-entry', 'page_type': 'loading_page',
                'reason': 'loading alone has no product-detail entry',
            })
        no_entry_detail = prepared_capture(unbound_paths, 'no-entry-detail', 'product_detail_page')
        runner._write_json(unbound_paths['page_fact'], no_entry_loading)
        with patch.object(runner, '_observe_current_page', return_value=no_entry_detail):
            _run_catalog_action('waiting', {
                'run_id': 'loading-without-entry', 'page_type': 'product_detail_page',
                'reason': 'a later label cannot create the missing entry',
            })
        assert not unbound_paths['last_product_detail_capture'].exists()


@pytest.mark.parametrize('executed', [False, True])
def test_open_product_detail_binds_only_when_executor_reports_executed(tmp_path: Path, executed: bool) -> None:
    with (
        patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts'),
        patch.object(runner, 'ACTIVE_RUN_PATH', tmp_path / 'active.json'),
        patch.object(recording, 'find_existing_product', return_value=None),
        patch.object(recording, 'run_already_recorded_product', return_value=False),
        patch.object(runner, '_run_windows_store_page_action', side_effect=lambda *_args: SimpleNamespace(returncode=0, stdout=json.dumps({'executed': executed}), stderr='')),
    ):
        paths = runner.artifact_paths(f'open-executed-{executed}')
        grid = _prime_current_grid(paths)
        grid_data = json.loads(grid.read_text(encoding='utf-8'))
        grid_data['source_image'] = grid_data['original_source_image']
        runner._write_json(grid, grid_data)
        runner._save_scan_state(paths, _verified_category_state('discount'))
        capture = runner._load_current_page_fact(paths)
        capture.update(page_type='product_detail_page', visual_grid={'ok': True, 'grid_json': str(grid)})
        with patch.object(runner, '_capture_after_runner_action', return_value=capture):
            result = _run_catalog_action('open_product_detail', {
                'run_id': f'open-executed-{executed}', 'grid_cell': 'R06C06',
                'product_title': '未知商品', 'price_text': '$9.99',
                'reason': 'same-card visible USD product',
            })
        assert result['ok'] is executed
        bound = runner._current_bound_detail_capture(paths)
        assert not bound
        if executed:
            pending = json.loads(paths['last_product_detail_capture'].read_text(encoding='utf-8'))
            assert pending['page_type'] == 'waiting_for_judgment'
            assert pending['detail_entry_executed'] is True
            payload = {
                'page_type': 'product_detail_page', 'product_title': '未知商品',
                'price_text': '$9.99', 'is_family_product': False,
                'remaining_delist_time': '', 'reason': 'newest matching detail',
            }
            payload['layout_evidence'] = _recording_layout(payload)
            accepted = runner.validate_recording_product_against_current_detail(
                f'open-executed-{executed}', payload,
            )
            assert accepted == {'ok': True}
            bound = runner._current_bound_detail_capture(paths)
            assert bound['source_category'] == 'discount'
            assert bound['grid_json'] == str(grid)


def test_bound_family_control_refresh_and_pre_shop_push_exception_preserve_provenance(tmp_path: Path) -> None:
    with (
        patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts'),
        patch.object(runner, 'ACTIVE_RUN_PATH', tmp_path / 'active.json'),
        patch.object(runner, '_run_windows_store_page_action', return_value=SimpleNamespace(returncode=0, stdout='', stderr='')),
    ):
        family_paths = runner.artifact_paths('family-detail-refresh')
        grid = _prime_current_grid(family_paths)
        grid_data = json.loads(grid.read_text(encoding='utf-8'))
        grid_data['source_image'] = grid_data['original_source_image']
        runner._write_json(grid, grid_data)
        runner._save_scan_state(family_paths, _verified_category_state('discount', family_traversal={
            'entry_product': {'source_category': 'discount', 'product_title': '系列', 'price_text': '$9.99'},
        }))
        capture = runner._load_current_page_fact(family_paths)
        capture.update(page_type='product_detail_page', visual_grid={'ok': True, 'grid_json': str(grid)})
        runner._write_json(family_paths['page_fact'], capture)
        original = runner._bind_product_detail_candidate(family_paths, capture, {
            'page_type': 'product_detail_page', 'source_category': 'discount',
        })
        runner._save_last_product_detail_capture(family_paths, {'source_category': 'discount'}, original)
        runner._write_json(family_paths['store_action_result'], {'ok': True, 'executed': True})
        with patch.object(runner, '_capture_after_runner_action', return_value=capture):
            _run_catalog_action('coordinate_click', {
                'run_id': 'family-detail-refresh', 'page_type': 'product_detail_page', 'grid_cell': 'R04C04',
                'reason': 'visible family next control on already bound detail',
            })
        assert runner._current_bound_detail_capture(family_paths)['source_category'] == 'discount'

        push_paths = runner.artifact_paths('push-pre-shop')
        push_grid = _prime_current_grid(push_paths)
        push_grid_data = json.loads(push_grid.read_text(encoding='utf-8'))
        push_grid_data['source_image'] = push_grid_data['original_source_image']
        runner._write_json(push_grid, push_grid_data)
        push_capture = runner._load_current_page_fact(push_paths)
        push_capture['visual_grid'] = {'ok': True, 'grid_json': str(push_grid)}
        runner._write_json(push_paths['page_fact'], push_capture)
        runner._save_scan_state(push_paths, {})
        push_payload = {
            'product_title': '推送礼包', 'price_text': '$1.99', 'is_family_product': False,
            'remaining_delist_time': '', 'reason': 'login popup detail',
            'page_type': 'push_product_page',
        }
        push_payload['layout_evidence'] = _recording_layout(push_payload)
        accepted = runner.validate_recording_product_against_current_detail('push-pre-shop', push_payload)
        assert accepted == {'ok': True}


def test_push_usd_close_is_blocked_until_same_frame_recorded() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(runner, 'RUN_ARTIFACT_ROOT', root / 'artifacts'),
            patch.object(runner, '_capture_backend_ledger_frame', return_value={
                'ok': True,
                'screenshot_path': str(root / 'placeholder.png'),
                'image_size': [2000, 1600],
                'words': [
                    {'text': '史无前例的优惠！', 'left': 720, 'top': 360, 'width': 420, 'height': 70},
                    {'text': '$6.99', 'left': 940, 'top': 1320, 'width': 120, 'height': 50},
                ],
            }) as ledger,
            patch.object(
                runner, '_run_windows_store_page_action',
                side_effect=AssertionError('unrecorded USD push must not execute close'),
            ),
        ):
            paths = runner.artifact_paths('push-close-gate')
            grid = _prime_current_grid(paths)
            current = runner._load_current_page_fact(paths)
            grid_payload = json.loads(grid.read_text(encoding='utf-8'))
            grid_payload['source_image'] = current['screenshot_path']
            runner._write_json(grid, grid_payload)
            ledger.return_value['screenshot_path'] = current['screenshot_path']

            blocked = _run_catalog_action('coordinate_click', {
                'run_id': 'push-close-gate',
                'page_type': 'push_product_page',
                'grid_cell': 'R02C02',
                'reason': 'close the visible pre-shop offer',
            })

            assert blocked['status'] == 'push_usd_recording_required_before_close'
            assert blocked['executed'] is False
            assert blocked['required_action'] == 'recording_product'
            assert blocked['unresolved_push_observation']['product_facts_owner'] == 'qqma_current_grid_image'

            state = runner._load_scan_state(paths)
            state['recorded_push_frame_digests'] = [runner._screenshot_digest(current['screenshot_path'])]
            runner._save_scan_state(paths, state)
            assert runner._unrecorded_push_usd_observation(paths, state) == {}


def test_generic_card_body_label_never_becomes_blocking_title_candidate() -> None:
    frame = {'image_size': [1298, 1007], 'words': [
        {'text': '可能包含：', 'left': 260, 'top': 325, 'width': 135, 'height': 25},
        {'text': '$11.10', 'left': 282, 'top': 432, 'width': 76, 'height': 25},
        {'text': '$9.99', 'left': 371, 'top': 432, 'width': 64, 'height': 25},
    ]}
    group, = runner._ledger_price_groups(frame)
    assert group['price_text'] == '$9.99'
    assert group['ocr_title_candidates'] == []
    state = _verified_category_state('discount', backend_usd_ledger=[{
        **group, 'source_category': 'discount', 'disposition': 'requires_detail',
        'screenshots': ['current.png'], 'viewport_generation': 3,
    }], ledger_current_shop_frame={
        'screenshot_path': 'current.png', 'source_category': 'discount', 'viewport_generation': 3,
    }, ledger_viewport_generation=3)
    assert runner._backend_ledger_gate(state, 'discount') == ('', [])


def test_model_confirmed_raw_alias_resolves_same_product_in_later_viewport(tmp_path: Path) -> None:
    with (
        patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts'),
        patch.object(recording, 'run_already_recorded_product', return_value=False),
        patch.object(recording, 'find_existing_product', return_value=None),
    ):
        paths = runner.artifact_paths('model-confirmed-alias')
        first = paths['store_scans'] / 'raw_observation_first.png'
        second = paths['store_scans'] / 'raw_observation_second.png'
        first.parent.mkdir(parents=True, exist_ok=True)
        first.write_bytes(b'first')
        second.write_bytes(b'second')
        words = [
            {'text': 'w Vlll Kampfpanzer O7 RH', 'left': 690, 'top': 290, 'width': 420, 'height': 42},
            {'text': '$87.28', 'left': 798, 'top': 730, 'width': 78, 'height': 28},
            {'text': '$8.99', 'left': 889, 'top': 730, 'width': 65, 'height': 28},
        ]
        for screenshot in (first, second):
            runner._write_json(runner._ledger_frame_path(paths, str(screenshot)), {
                'ok': True, 'screenshot_path': str(screenshot), 'image_size': [1298, 1007], 'words': words,
            })
        state = _verified_category_state('discount')
        runner._write_json(paths['page_fact'], {'screenshot_path': str(first)})
        runner._update_backend_shop_ledger(paths, state, 'model-confirmed-alias', 'discount')
        first_row = state['backend_usd_ledger'][0]
        assert first_row['disposition'] == 'requires_detail'
        assert runner._resolve_bound_ledger_evidence(state, {
            'source_category': 'discount', 'evidence_id': first_row['evidence_id'],
            'observation_id': first_row['observation_id'],
        }, 'existing_catalog', confirmed_title='VIII Kampfpanzer 07 RH', confirmed_price_text='$8.99')
        assert first_row['resolution_source'] == 'model_confirmed_selection'

        runner._advance_ledger_viewport_generation(state)
        runner._write_json(paths['page_fact'], {'screenshot_path': str(second)})
        runner._update_backend_shop_ledger(paths, state, 'model-confirmed-alias', 'discount')
        second_row = state['backend_usd_ledger'][-1]
        assert second_row['viewport_generation'] == 1
        assert second_row['disposition'] == 'existing_catalog'
        assert second_row['confirmed_product_title'] == 'VIII Kampfpanzer 07 RH'
        assert runner._backend_ledger_gate(state, 'discount') == ('', [])


def test_model_confirmed_alias_never_resolves_ambiguous_or_different_raw_title() -> None:
    base = {
        'source_category': 'discount', 'price_text': '$8.99',
        'ocr_title_candidates': ['w Vlll Kampfpanzer O7 RH'],
        'disposition': 'existing_catalog', 'resolution_source': 'model_confirmed_selection',
        'confirmed_price_text': '$8.99',
    }
    target = {
        'source_category': 'discount', 'price_text': '$8.99',
        'ocr_title_candidates': ['w Vlll Kampfpanzer O7 RH'], 'disposition': 'requires_detail',
    }
    ambiguous = {'backend_usd_ledger': [
        {**base, 'confirmed_product_title': 'VIII Kampfpanzer 07 RH'},
        {**base, 'confirmed_product_title': 'Another Product'},
        target,
    ]}
    assert runner._model_confirmed_ledger_alias_match(ambiguous, 'discount', target) == ('', '')
    distinct = {'backend_usd_ledger': [
        {**base, 'confirmed_product_title': 'VIII Kampfpanzer 07 RH'},
        {**target, 'ocr_title_candidates': ['A genuinely different product']},
    ]}
    assert runner._model_confirmed_ledger_alias_match(
        distinct, 'discount', distinct['backend_usd_ledger'][-1]) == ('', '')


def test_purchase_count_marker_creates_concept_1b_detail_obligation_without_usd() -> None:
    frame = {'image_size': [1298, 1007], 'words': [
        {'text': 'W IX WZ-114', 'left': 247, 'top': 104, 'width': 154, 'height': 27},
        {'text': 'W VIII Object 252U', 'left': 592, 'top': 104, 'width': 206, 'height': 29},
        {'text': 'W X Concept 1B', 'left': 936, 'top': 106, 'width': 178, 'height': 26},
        {'text': '1/2', 'left': 899, 'top': 141, 'width': 56, 'height': 30},
        {'text': '保底奖励0/30', 'left': 168, 'top': 707, 'width': 145, 'height': 24},
        {'text': '10 000', 'left': 306, 'top': 578, 'width': 78, 'height': 24},
        {'text': '7 500', 'left': 655, 'top': 573, 'width': 93, 'height': 33},
        {'text': '16500', 'left': 995, 'top': 576, 'width': 93, 'height': 27},
    ]}
    group, = runner._ledger_price_groups(frame)
    assert group['ocr_title_candidates'] == ['W X Concept 1B']
    assert group['purchase_count_text'] == '1/2'
    assert group['requires_detail_reason'] == 'purchase_count_marker'
    assert group['price_text'] == '' and group['usd_tokens'] == []


def test_card_countdown_ocr_binds_to_same_strv_card_without_creating_a_gate() -> None:
    frame = {'image_size': [1298, 1007], 'words': [
        {'text': 'Strv K集装箱 x1', 'left': 580, 'top': 131, 'width': 190, 'height': 28},
        {'text': '1/3', 'left': 555, 'top': 169, 'width': 56, 'height': 30},
        {'text': '①9时', 'left': 555, 'top': 467, 'width': 65, 'height': 28},
        {'text': '$0.99', 'left': 673, 'top': 610, 'width': 62, 'height': 25},
        # A navigation/header duration cannot bind to the product card.
        {'text': '0天', 'left': 805, 'top': 55, 'width': 48, 'height': 24},
    ]}
    group, = runner._ledger_price_groups(frame)
    assert group['remaining_delist_time'] == '9时'
    assert group['remaining_delist_bbox'] == [555.0, 467.0, 65.0, 28.0]
    assert group['purchase_count_text'] == '1/3'
    state = {
        'ledger_current_shop_frame': {
            'screenshot_path': 'same.png', 'source_category': 'discount', 'viewport_generation': 0,
        },
        'backend_usd_ledger': [{
            **group, 'source_category': 'discount', 'viewport_generation': 0,
            'screenshots': ['same.png'], 'disposition': 'existing_catalog',
        }],
    }
    assert runner._backend_ledger_gate(state, 'discount') == ('', [])


def test_countdown_without_price_or_purchase_marker_creates_no_ledger_product() -> None:
    frame = {'image_size': [1298, 1007], 'words': [
        {'text': '普通金币商品', 'left': 580, 'top': 131, 'width': 190, 'height': 28},
        {'text': '2天', 'left': 555, 'top': 467, 'width': 65, 'height': 28},
    ]}
    assert runner._ledger_price_groups(frame) == []


def test_secondary_purchase_marker_ocr_recovers_split_fraction(tmp_path: Path) -> None:
    from PIL import Image, ImageDraw

    image_path = tmp_path / 'shop.png'
    image = Image.new('RGB', (1298, 1007), 'black')
    ImageDraw.Draw(image).rectangle((203, 553, 226, 594), fill=(30, 150, 145))
    image.save(image_path)
    fake_ocr = SimpleNamespace(ocr_words_from_image=lambda _path: [
        {'text': '1', 'left': 87, 'top': 88, 'width': 63, 'height': 80, 'confidence': 99},
        {'text': '/6', 'left': 149, 'top': 77, 'width': 148, 'height': 101, 'confidence': 95},
    ])
    with patch.object(runner, '_CATALOG_LEDGER_OCR', fake_ocr):
        words = runner._augment_purchase_marker_ocr(str(image_path), [
            {'text': '6', 'left': 213, 'top': 563, 'width': 17, 'height': 19},
        ], [1298, 1007])
    recovered = words[-1]
    assert recovered['text'] == '1/6'
    assert recovered['top'] == 553
    assert recovered['source'] == 'secondary_purchase_marker_ocr'


def test_hero_purchase_marker_above_title_marks_usd_group() -> None:
    frame = {'image_size': [1298, 1007], 'words': [
        {'text': '1/6', 'left': 203, 'top': 203, 'width': 67, 'height': 41},
        {'text': 'Ambassador高级集装箱 x20', 'left': 228, 'top': 485, 'width': 485, 'height': 39},
        {'text': '$79.84', 'left': 618, 'top': 641, 'width': 85, 'height': 27},
        {'text': '$64.99', 'left': 703, 'top': 641, 'width': 85, 'height': 27},
    ]}
    group, = runner._ledger_price_groups(frame)
    assert group['ocr_title_candidates'] == ['Ambassador高级集装箱 x20']
    assert group['price_text'] == '$64.99'
    assert group['purchase_count_text'] == '1/6'
    assert group['requires_detail_reason'] == 'purchase_count_marker'


def test_purchase_count_marker_overrides_existing_catalog_skip(tmp_path: Path) -> None:
    with (
        patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts'),
        patch.object(recording, 'run_already_recorded_product', return_value=False),
        patch.object(recording, 'find_existing_product', return_value={
            'sku': 'concept', 'name': 'W X Concept 1B', 'category': 'tank', 'usd_price': 34.99,
        }),
    ):
        paths = runner.artifact_paths('purchase-marker-existing')
        _prime_current_grid(paths)
        screenshot = runner._current_capture_path(paths)
        runner._write_json(runner._ledger_frame_path(paths, screenshot), {
            'ok': True, 'screenshot_path': screenshot, 'image_size': [1298, 1007], 'words': [
                {'text': 'W X Concept 1B', 'left': 936, 'top': 106, 'width': 178, 'height': 26},
                {'text': '1/2', 'left': 899, 'top': 141, 'width': 56, 'height': 30},
                {'text': '$34.99', 'left': 995, 'top': 576, 'width': 93, 'height': 27},
            ],
        })
        state = _verified_category_state('tank')
        runner._update_backend_shop_ledger(paths, state, 'purchase-marker-existing', 'tank')
        row, = state['backend_usd_ledger']
        assert row['price_text'] == '$34.99'
        assert row['purchase_count_text'] == '1/2'
        assert row['disposition'] == 'requires_detail'
        assert runner._backend_ledger_gate(state, 'tank') == ('backend_ledger_unresolved', [row])


def test_purchase_count_marker_does_not_reopen_exact_family_member_recorded_this_run(tmp_path: Path) -> None:
    with (
        patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts'),
        patch.object(runner, '_grid_cell_raw_point', return_value=[650.0, 600.0]),
        patch.object(recording, 'run_already_recorded_product', return_value=True),
        patch.object(recording, 'find_existing_product', return_value=None),
        patch.object(runner, '_run_windows_store_page_action',
                     side_effect=AssertionError('same-run family member must not reopen')) as move,
    ):
        paths = runner.artifact_paths('purchase-marker-family-member-recorded')
        _prime_current_grid(paths)
        screenshot = runner._current_capture_path(paths)
        runner._write_json(runner._ledger_frame_path(paths, screenshot), {
            'ok': True, 'screenshot_path': str(screenshot), 'image_size': [1335, 992], 'words': [
                {'text': 'Obj. 777 II集装箱 x11', 'left': 595, 'top': 510, 'width': 270, 'height': 28},
                {'text': '3/3', 'left': 595, 'top': 548, 'width': 56, 'height': 30},
                {'text': '$9.99', 'left': 760, 'top': 810, 'width': 80, 'height': 27},
            ],
        })
        runner._save_scan_state(paths, _verified_category_state('discount'))
        result = _run_catalog_action('open_product_detail', {
            'run_id': 'purchase-marker-family-member-recorded',
            'grid_cell': 'R10C13',
            'product_title': 'Obj. 777 II集装箱 x11',
            'price_text': '$9.99',
        })
        assert result['status'] == 'existing_product_already_recorded'
        assert result['skipped_click'] is True
        move.assert_not_called()
        saved = runner._load_scan_state(paths)
        row, = saved['backend_usd_ledger']
        assert row['disposition'] == 'recorded'


def test_purchase_count_marker_does_not_reopen_same_run_member_repeated_under_another_category(tmp_path: Path) -> None:
    lookups: list[str] = []

    def recorded_in_run(_run_id: str, *, product_title: object, price_text: object,
                        source_category: object = '') -> bool:
        lookups.append(str(source_category))
        return str(source_category) == ''

    with (
        patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts'),
        patch.object(runner, '_grid_cell_raw_point', return_value=[700.0, 680.0]),
        patch.object(recording, 'run_already_recorded_product', side_effect=recorded_in_run),
        patch.object(recording, 'find_existing_product', return_value=None),
        patch.object(runner, '_run_windows_store_page_action',
                     side_effect=AssertionError('cross-category repeated member must not reopen')) as move,
    ):
        paths = runner.artifact_paths('purchase-marker-cross-category-recorded')
        _prime_current_grid(paths)
        screenshot = runner._current_capture_path(paths)
        runner._write_json(runner._ledger_frame_path(paths, screenshot), {
            'ok': True, 'screenshot_path': str(screenshot), 'image_size': [1335, 992], 'words': [
                {'text': 'Obj. 777 II集装箱 x1', 'left': 600, 'top': 580, 'width': 260, 'height': 28},
                {'text': '1/3', 'left': 600, 'top': 615, 'width': 56, 'height': 30},
                {'text': '$0.99', 'left': 770, 'top': 860, 'width': 80, 'height': 27},
            ],
        })
        runner._save_scan_state(paths, _verified_category_state('container'))
        result = _run_catalog_action('open_product_detail', {
            'run_id': 'purchase-marker-cross-category-recorded',
            'grid_cell': 'R12C14',
            'product_title': 'Obj. 777 II集装箱 x1',
            'price_text': '$0.99',
        })
        assert result['status'] == 'existing_product_already_recorded'
        assert result['skipped_click'] is True
        assert '' in lookups
        move.assert_not_called()


def test_marker_card_without_usd_blocks_forward_progress_but_unmarked_title_does_not() -> None:
    current = {'screenshot_path': 'current.png', 'source_category': 'tank', 'viewport_generation': 4}
    marker = {
        'source_category': 'tank', 'viewport_generation': 4, 'screenshots': ['current.png'],
        'price_text': '', 'ocr_title_candidates': ['W X Concept 1B'],
        'purchase_count_text': '2/2', 'requires_detail_reason': 'purchase_count_marker',
        'disposition': 'requires_detail',
    }
    unmarked = {
        'source_category': 'tank', 'viewport_generation': 4, 'screenshots': ['current.png'],
        'price_text': '', 'ocr_title_candidates': ['W IX WZ-114'], 'disposition': 'requires_detail',
    }
    state = _verified_category_state(
        'tank', backend_usd_ledger=[marker, unmarked], ledger_current_shop_frame=current,
        ledger_viewport_generation=4,
    )
    assert runner._backend_ledger_gate(state, 'tank') == ('backend_ledger_unresolved', [marker])


def test_open_product_detail_allows_empty_price_only_for_bound_purchase_marker(tmp_path: Path) -> None:
    calls = []
    with (
        patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts'),
        patch.object(runner, '_grid_cell_raw_point', return_value=[1020.0, 300.0]),
        patch.object(runner, '_observe_current_page', lambda paths: _post_action_capture(paths, page_type='product_detail_page')),
        patch.object(runner, '_run_windows_store_page_action',
                     lambda _paths, _command: calls.append('clicked') or SimpleNamespace(
                         returncode=0, stdout='{"executed": true}', stderr='')),
    ):
        paths = runner.artifact_paths('purchase-marker-open')
        _prime_current_grid(paths)
        screenshot = runner._current_capture_path(paths)
        runner._write_json(runner._ledger_frame_path(paths, screenshot), {
            'ok': True, 'screenshot_path': screenshot, 'image_size': [1298, 1007], 'words': [
                {'text': 'W X Concept 1B', 'left': 936, 'top': 106, 'width': 178, 'height': 26},
                {'text': '1/2', 'left': 899, 'top': 141, 'width': 56, 'height': 30},
            ],
        })
        runner._save_scan_state(paths, _verified_category_state('tank'))
        result = _run_catalog_action('open_product_detail', {
            'run_id': 'purchase-marker-open', 'grid_cell': 'R05C19',
            'product_title': 'Concept 1B', 'price_text': '',
        })
        assert result['status'] == 'store_page_action_executed'
        assert calls == ['clicked']
        active = runner._load_scan_state(paths)['active_ledger_product']
        assert active['requires_detail_reason'] == 'purchase_count_marker'
        assert active['purchase_count_text'] == '1/2'
        saved_state = runner._load_scan_state(paths)
        resolved = next(row for row in saved_state['backend_usd_ledger']
                        if row.get('evidence_id') == active.get('evidence_id')
                        and row.get('observation_id') == active.get('observation_id'))
        assert resolved['disposition'] == 'detail_opened'
        verified, = saved_state['verified_purchase_marker_families']
        assert verified['source_category'] == 'tank'
        assert verified['family_key'] == 'concept1b'
        assert verified['model_confirmed_title'] == 'Concept 1B'
        _, unresolved = runner._backend_ledger_gate(saved_state, 'tank')
        assert all(row.get('observation_id') != resolved.get('observation_id') for row in unresolved)

        _prime_current_grid(paths, stamp='20260908T120001Z')
        rejected = _run_catalog_action('open_product_detail', {
            'run_id': 'purchase-marker-open', 'grid_cell': 'R05C08',
            'product_title': 'W IX WZ-114', 'price_text': '',
        })
        assert rejected['status'] == 'open_product_detail_requires_visible_usd'
        assert rejected['executed'] is False
        assert rejected['terminal'] is False
        assert calls == ['clicked']


def test_verified_purchase_marker_family_does_not_reopen_after_carousel_refresh(tmp_path: Path) -> None:
    with (
        patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts'),
        patch.object(recording, 'run_already_recorded_product', return_value=False),
        patch.object(recording, 'find_existing_product', return_value=None),
    ):
        paths = runner.artifact_paths('purchase-marker-carousel')
        screenshot = paths['store_scans'] / 'raw_observation_carousel.png'
        screenshot.parent.mkdir(parents=True, exist_ok=True)
        screenshot.write_bytes(b'carousel')
        runner._write_json(paths['page_fact'], {'screenshot_path': str(screenshot)})
        runner._write_json(runner._ledger_frame_path(paths, str(screenshot)), {
            'ok': True, 'screenshot_path': str(screenshot), 'image_size': [1298, 1007], 'words': [
                {'text': 'Ambassador集装箱 x5', 'left': 247, 'top': 104, 'width': 220, 'height': 27},
                {'text': '1/3', 'left': 203, 'top': 141, 'width': 56, 'height': 30},
                {'text': 'Ambassador高级集装箱 x7', 'left': 592, 'top': 104, 'width': 260, 'height': 29},
                {'text': '3/6', 'left': 548, 'top': 141, 'width': 56, 'height': 30},
            ],
        })
        state = _verified_category_state('discount', verified_purchase_marker_families=[{
            'source_category': 'discount', 'family_key': 'ambassador集装箱',
            'model_confirmed_title': 'Ambassador集装箱 x1',
        }])
        runner._update_backend_shop_ledger(paths, state, 'purchase-marker-carousel', 'discount')
        rows = state['backend_usd_ledger']
        ordinary = next(row for row in rows if row['ocr_title_candidates'] == ['Ambassador集装箱 x5'])
        premium = next(row for row in rows if row['ocr_title_candidates'] == ['Ambassador高级集装箱 x7'])
        assert ordinary['disposition'] == 'detail_opened'
        assert ordinary['resolution_source'] == 'prior_model_confirmed_marker_family_open'
        assert premium['disposition'] == 'requires_detail'
        assert runner._backend_ledger_gate(state, 'discount') == ('backend_ledger_unresolved', [premium])
        assert runner._bind_open_to_ledger_evidence(paths, state, 'discount', {
            'product_title': 'Ambassador集装箱 x5', 'price_text': '', 'grid_cell': 'R05C05',
        }) == {}


@pytest.mark.parametrize('ocr_title', [
    'Obj. 777 II集装箱 x1',
    'Obj.777 Il集装箱 x3',
    'Obj. 777 I1集装箱 x11',
    'Obj.777 l1集装箱 x3',
    'Obj. 777 11集装箱 x1',
    'Obj.777 ll集装箱 x7',
])
def test_purchase_marker_family_folds_bounded_roman_two_ocr_confusions(ocr_title: str) -> None:
    assert runner._purchase_marker_family_key(ocr_title) == 'obj777ii集装箱'


def test_purchase_marker_family_roman_fold_does_not_merge_unbounded_numbers() -> None:
    assert runner._purchase_marker_family_key('Project 11 Bundle x3') == 'project11bundle'
    assert runner._purchase_marker_family_key('T-44-100集装箱 x1') == 't44100集装箱'


def test_verified_roman_two_family_settles_confusable_ocr_marker() -> None:
    state = _verified_category_state('discount', verified_purchase_marker_families=[{
        'source_category': 'discount',
        'family_key': runner._purchase_marker_family_key('Obj. 777 II集装箱 x3'),
        'model_confirmed_title': 'Obj. 777 II集装箱 x3',
    }])
    row = {
        'ocr_title_candidates': ['Obj.777 l1集装箱 x1'],
        'requires_detail_reason': 'purchase_count_marker',
        'purchase_count_text': '1/3',
    }
    assert runner._purchase_marker_family_already_verified(state, 'discount', row) is True


def test_purchase_marker_binding_outranks_split_price_evidence(tmp_path: Path) -> None:
    with (
        patch.object(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts'),
        patch.object(runner, '_grid_cell_raw_point', return_value=[1020.0, 300.0]),
    ):
        paths = runner.artifact_paths('purchase-marker-split')
        _prime_current_grid(paths)
        screenshot = runner._current_capture_path(paths)
        state = _verified_category_state(
            'discount', ledger_viewport_generation=6,
            backend_usd_ledger=[
                {
                    'source_category': 'discount', 'viewport_generation': 6,
                    'screenshots': [screenshot], 'evidence_id': 'marker',
                    'observation_id': 'marker:6', 'price_text': '',
                    'ocr_title_candidates': ['强力组合'], 'price_bbox': [898, 138, 58, 31],
                    'purchase_count_text': '2/2',
                    'requires_detail_reason': 'purchase_count_marker',
                    'disposition': 'requires_detail',
                },
                {
                    'source_category': 'discount', 'viewport_generation': 6,
                    'screenshots': [screenshot], 'evidence_id': 'price',
                    'observation_id': 'price:6', 'price_text': '$34.99',
                    'ocr_title_candidates': ['强力组合'], 'price_bbox': [961, 567, 172, 34],
                    'purchase_count_text': '', 'requires_detail_reason': '',
                    'disposition': 'requires_detail',
                },
            ],
        )
        binding = runner._bind_open_to_ledger_evidence(paths, state, 'discount', {
            'grid_cell': 'R05C20', 'product_title': '强力组合', 'price_text': '$34.99',
        })
        assert binding['evidence_id'] == 'marker'
        assert binding['requires_detail_reason'] == 'purchase_count_marker'
        assert binding['purchase_count_text'] == '2/2'


def test_visual_purchase_badge_blocks_discount_completion_when_fraction_ocr_fails(tmp_path: Path) -> None:
    frame = {
        'ok': True,
        'image_size': [1298, 1007],
        'words': [
            {'text': '恶意保险箱的恶意钥匙', 'left': 898, 'top': 634, 'width': 217, 'height': 27},
            {'text': '__purchase_count_badge__', 'left': 894, 'top': 668, 'width': 28, 'height': 40,
             'source': 'purchase_count_badge_visual'},
        ],
    }
    groups = runner._ledger_price_groups(frame)
    marker, = [group for group in groups if group.get('requires_detail_reason') == 'purchase_count_marker']
    assert marker['ocr_title_candidates'] == ['恶意保险箱的恶意钥匙']
    assert marker['purchase_count_text'] == 'badge_detected'
    state = _verified_category_state(
        'discount', ledger_viewport_generation=5,
        ledger_current_shop_frame={'screenshot_path': 'discount.png', 'source_category': 'discount',
                                   'viewport_generation': 5},
        backend_usd_ledger=[{
            **marker, 'source_category': 'discount', 'viewport_generation': 5,
            'screenshots': ['discount.png'], 'disposition': 'requires_detail',
        }],
    )
    status, unresolved = runner._backend_ledger_gate(state, 'discount')
    assert status == 'backend_ledger_unresolved'
    assert unresolved[0]['ocr_title_candidates'] == ['恶意保险箱的恶意钥匙']


def test_category_completion_requires_direct_next_rail_click(tmp_path: Path) -> None:
    state = _verified_category_state('discount', completed_categories=['activity_offer', 'hot'])
    paths = runner.artifact_paths('direct-next-rail')
    with patch.object(runner, '_completion_blocker', return_value='tank'):
        completed = runner._category_boundary_result(
            paths, state, 'direct-next-rail', 'discount', 'next_category_visible',
            {'action': 'category_complete', 'agent_decision': {'source_category': 'discount'}},
        )
    assert completed['status'] == 'category_completed'
    persisted = runner._load_scan_state(paths)
    assert persisted['required_next_category'] == 'tank'
    with patch.object(runner, '_load_current_page_fact', return_value={}):
        blocked = runner.run_catalog_action('scroll_store', {
            'run_id': 'direct-next-rail', 'page_type': 'shop_page', 'wheel_delta': -1800,
            'reason': 'attempting a detour before selecting tank',
        })
    assert blocked['status'] == 'next_category_acquisition_required'
    assert blocked['required_next_category'] == 'tank'


def test_required_next_rail_is_not_cleared_without_matching_central_heading(tmp_path: Path) -> None:
    paths = runner.artifact_paths('verify-next-rail-heading')
    state = _verified_category_state(
        '', completed_categories=['activity_offer', 'hot', 'discount'],
        required_next_category='tank', ledger_viewport_generation=4,
    )
    runner._save_scan_state(paths, state)
    _prime_current_grid(paths)
    capture = {'screenshot_path': str(paths['store_scans'] / 'still-discount.png')}
    fake_process = SimpleNamespace(returncode=0, stdout='', stderr='')
    fake_step = {
        'process': fake_process, 'action_result': {'executed': True}, 'capture': capture,
        'timings': {'windows_store_action_ms': 1, 'post_action_capture_ms': 1,
                    'grid_build_ms': 1, 'total_ms': 3},
    }
    with (
        patch.object(runner, '_prepare_catalog_desktop_command', return_value={'action': 'click_grid_cell'}),
        patch.object(runner, '_execute_desktop_step', return_value=fake_step),
        patch.object(runner, '_capture_grid_failure', return_value=''),
        patch.object(runner, '_save_catalog_capture'),
        patch.object(runner, '_capture_backend_ledger_frame', return_value={
            'ok': True, 'image_size': [1298, 1007],
            'words': [{'text': '社区俱乐部', 'left': 700, 'top': 90, 'width': 180, 'height': 42}],
        }),
        patch.object(runner, '_append_command_history'),
        patch.object(runner, 'write_runner_status'),
    ):
        result = runner.run_catalog_action('coordinate_click', {
            'run_id': 'verify-next-rail-heading', 'page_type': 'shop_page',
            'grid_cell': 'R05C02', 'reason': 'select visible tank rail icon',
        })
    assert result['status'] == 'next_category_acquisition_unverified'
    persisted = runner._load_scan_state(paths)
    assert persisted['required_next_category'] == 'tank'
    assert persisted.get('current_category', '') == ''
    assert persisted['failed_next_category_clicks'] == [{
        'source_category': 'tank', 'grid_cell': 'R05C02',
        'observed_central_titles': ['社区俱乐部'],
    }]

    with (
        patch.object(runner, '_load_current_page_fact', return_value=capture),
        patch.object(runner, '_append_command_history'),
        patch.object(runner, 'write_runner_status'),
    ):
        rejected = runner.run_catalog_action('coordinate_click', {
            'run_id': 'verify-next-rail-heading', 'page_type': 'shop_page',
            'grid_cell': 'R05C02', 'reason': 'repeat the same failed tank rail point',
        })
    assert rejected['status'] == 'next_category_same_point_retry_exhausted'
    assert rejected['executed'] is False
    assert rejected['rejected_grid_cell'] == 'R05C02'
    assert rejected['forbidden_base_grid_cells'] == ['R05C02']
    assert 'DIFFERENT base RxxCyy cell' in rejected['recovery_hint']
    assert 'R05C02:1/:2/:3/:4' in rejected['recovery_hint']
    assert 'or quarter' not in rejected['recovery_hint']

    with (
        patch.object(runner, '_load_current_page_fact', return_value=capture),
        patch.object(runner, '_append_command_history'),
        patch.object(runner, 'write_runner_status'),
    ):
        quarter_rejected = runner.run_catalog_action('coordinate_click', {
            'run_id': 'verify-next-rail-heading', 'page_type': 'shop_page',
                'grid_cell': 'R05C02:3',
                'reason': 'try another quarter of the disproved cell for the tank rail',
        })
        abort_rejected = runner.run_catalog_action('abort_scan', {
            'run_id': 'verify-next-rail-heading',
            'reason': 'stop after one disproved rail candidate',
        })
    assert quarter_rejected['status'] == 'next_category_same_point_retry_exhausted'
    assert quarter_rejected['rejected_grid_cell'] == 'R05C02'
    assert quarter_rejected['forbidden_base_grid_cells'] == ['R05C02']
    assert abort_rejected['status'] == 'next_category_alternative_required_before_abort'
    assert abort_rejected['terminal'] is False
    assert abort_rejected['disproved_grid_cells'] == ['R05C02']


def test_first_category_click_requires_matching_central_heading_before_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts')
    paths = runner.artifact_paths('verify-first-rail-heading')
    runner._save_scan_state(paths, {
        'current_category': '', 'completed_categories': [],
        'visited_categories': [], 'category_last_scroll_delta': {},
    })
    _prime_current_grid(paths)
    capture = {'screenshot_path': str(paths['store_scans'] / 'discount-instead.png')}
    fake_step = {
        'process': SimpleNamespace(returncode=0, stdout='', stderr=''),
        'action_result': {'executed': True},
        'capture': capture,
        'timings': {'windows_store_action_ms': 1, 'post_action_capture_ms': 1,
                    'grid_build_ms': 1, 'total_ms': 3},
    }
    with (
        patch.object(runner, '_prepare_catalog_desktop_command', return_value={'action': 'click_grid_cell'}),
        patch.object(runner, '_execute_desktop_step', return_value=fake_step),
        patch.object(runner, '_capture_grid_failure', return_value=''),
        patch.object(runner, '_save_catalog_capture'),
        patch.object(runner, '_capture_backend_ledger_frame', return_value={
            'ok': True, 'image_size': [1298, 1007],
            'words': [{'text': '优惠', 'left': 700, 'top': 90, 'width': 88, 'height': 48}],
        }),
        patch.object(runner, '_append_command_history'),
        patch.object(runner, 'write_runner_status'),
    ):
        result = runner.run_catalog_action('coordinate_click', {
            'run_id': 'verify-first-rail-heading', 'page_type': 'shop_page',
            'grid_cell': 'R05C02', 'reason': '点击活动优惠降落伞箱图标',
        })
    assert result['status'] == 'next_category_acquisition_unverified'
    assert result['required_next_category'] == 'activity_offer'
    assert result['observed_central_titles'] == ['优惠']
    assert 'category_unavailable' in result['recovery_hint']
    persisted = runner._load_scan_state(paths)
    assert persisted.get('current_category', '') == ''
    assert persisted.get('verified_categories', []) == []


def test_activity_offer_declaration_does_not_also_declare_discount_suffix() -> None:
    assert runner._model_declared_categories('点击活动优惠降落伞箱图标') == ['activity_offer']
    assert runner._model_declared_categories('点击优惠双标签图标') == ['discount']
    assert runner._model_declared_categories('活动优惠缺失，当前中央标题是优惠') == [
        'activity_offer', 'discount',
    ]


def test_pending_detail_requires_exact_model_declared_current_frame(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts')
    paths = runner.artifact_paths('pending-owner')
    first = paths['store_scans'] / 'first.png'
    first.parent.mkdir(parents=True, exist_ok=True)
    first.write_bytes(b'first')
    pending_capture = {
        'page_type': 'waiting_for_judgment',
        'screenshot_path': str(first),
        'image_path': str(first),
    }
    runner._write_json(paths['page_fact'], pending_capture)
    runner._save_pending_product_detail_capture(
        paths,
        {'source_category': 'discount', 'product_title': '优选礼包', 'price_text': '$2.99'},
        pending_capture,
    )

    assert runner._promote_pending_product_detail_capture(paths, 'shop_page') == {}
    saved = json.loads(paths['last_product_detail_capture'].read_text(encoding='utf-8'))
    assert saved['page_type'] == 'waiting_for_judgment'
    assert saved['page_type_owner'] == 'backend_pending_entry'
    assert saved['detail_entry_executed'] is True

    other = paths['store_scans'] / 'other.png'
    other.write_bytes(b'other')
    runner._write_json(paths['page_fact'], {
        'page_type': 'waiting_for_judgment',
        'screenshot_path': str(other),
        'image_path': str(other),
    })
    assert runner._promote_pending_product_detail_capture(paths, 'product_detail_page') == {}

    runner._write_json(paths['page_fact'], pending_capture)
    promoted = runner._promote_pending_product_detail_capture(paths, 'product_detail_page')
    assert promoted['page_type'] == 'product_detail_page'
    assert promoted['page_type_owner'] == 'qqma_current_image'
    assert runner._current_bound_detail_capture(paths)['screenshot_path'] == str(first)


def test_pending_detail_uses_post_action_grid_not_stale_entry_grid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'artifacts')
    paths = runner.artifact_paths('pending-post-action-grid')
    stale_grid = _prime_current_grid(paths, stamp='20261104T220000Z')
    current_grid = _prime_current_grid(paths, stamp='20261104T220001Z')
    capture = runner._load_current_page_fact(paths)
    current_grid_payload = json.loads(current_grid.read_text(encoding='utf-8'))
    current_grid_payload['source_image'] = capture['screenshot_path']
    current_grid_payload['original_source_image'] = capture['screenshot_path']
    runner._write_json(current_grid, current_grid_payload)
    capture['grid_json'] = str(stale_grid)
    capture['visual_grid'] = {'ok': True, 'grid_json': str(current_grid)}
    runner._write_json(paths['page_fact'], capture)

    runner._save_pending_product_detail_capture(paths, {
        'source_category': 'hot', 'product_title': '优选礼包', 'price_text': '$2.99',
    }, capture)

    pending = json.loads(paths['last_product_detail_capture'].read_text(encoding='utf-8'))
    assert pending['grid_json'] == str(current_grid)
    promoted = runner._promote_pending_product_detail_capture(paths, 'product_detail_page')
    assert promoted['grid_json'] == str(current_grid)
    assert runner._bound_grid_matches_screenshot(promoted, capture['screenshot_path'])
