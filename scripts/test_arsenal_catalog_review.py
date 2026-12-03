from __future__ import annotations

import hashlib
import json

import pytest
from PIL import Image

from plugins.arsenal import arsenal_catalog as catalog, arsenal_catalog_review as review


RUN_ID = 'arsenal-catalog-update-review-test'


@pytest.fixture
def completed_scan(tmp_path, monkeypatch):
    monkeypatch.setattr(review.runner, 'RUN_ARTIFACT_ROOT', tmp_path / 'arsenal_catalog_update_runs')
    lifecycle = {'state': 'COMPLETE', 'lease': {'released_at': '2026-12-03T12:00:00Z'}}
    monkeypatch.setattr(review.arsenal_session_lifecycle, 'load_record', lambda run_id: lifecycle)
    monkeypatch.setattr(catalog, 'SHOP_FRONT_PATH', tmp_path / 'shop_front.json')
    paths = review.runner.artifact_paths(RUN_ID)
    paths['store_scans'].mkdir(parents=True)
    paths['command_history'].mkdir()
    write = review.runner._write_json
    write(paths['final_apply'], {'ok': True, 'run_id': RUN_ID})
    write(paths['dispatch'], {'wotb_account': {'server': 'asia'}})
    write(paths['scan_state'], {'completed_categories': review.runner.TARGET_CATEGORIES,
                                'unavailable_categories': [{'source_category': 'activity_offer'}]})
    actions = [
        ('waiting', '', 1),
        ('coordinate_click', 'garage_page', 2),
        ('coordinate_click', 'shop_page', 3),
        ('scroll_store', 'shop_page', 5),
        ('category_complete', '', 5),
        ('logout_account', 'garage_page', 6),
    ]
    for index in range(1, 7):
        Image.new('RGB', (20, 10), (index, 0, 0)).save(
            paths['store_scans'] / f'raw_observation_20261203T1200{index:02}Z.png',
        )
    for index, (action, page, frame) in enumerate(actions):
        grid = paths['store_scans'] / f'raw_observation_20261203T1200{frame:02}Z_qqma_grid.png'
        write(paths['command_history'] / f'{index}.json', {
            'command': {'action': action}, 'model_declaration': {'page_type': page},
            'result': {'run_id': RUN_ID, 'ok': True, '_openclaw_tool_result_bridge': {
                'images': [{'path': str(grid)}],
            }},
        })
    products = [
        {'sku': sku, 'name': sku, 'category': category, 'usd_price': 4.99,
         'base_price_cny': 28, 'status': 'available', 'server_scope': ['asia'],
         'source': 'qqma_recording_product'}
        for sku, category in [('gone', 'hot'), ('recorded', 'hot'), ('still-visible', 'discount'),
                              ('push', 'push'), ('unavailable', 'activity_offer')]
    ]
    write(catalog.SHOP_FRONT_PATH, {
        'products': products,
        'entries': [{'kind': 'product', 'sku': row['sku']} for row in products],
        'last_recording_product_run': {'run_id': RUN_ID, 'retained_unobserved_skus': [
            'gone', 'still-visible', 'push', 'unavailable',
        ]},
    })
    return paths, lifecycle


def reply(request, *, sku='gone'):
    return {
        'accepted': True, 'session_id': 'arsenal-review-fixture', 'run_id': RUN_ID,
        'model': review.MODEL, 'frame_count': len(request['frames']),
        'output': json.dumps({'reviewed_frames': len(request['frames']),
                              'fully_covered_categories': ['hot'],
                              'delist': [{'sku': sku, 'frames': [1, 4], 'reason': 'Section fully shown.'}]}),
    }


@pytest.mark.parametrize('discover_first', [False, True])
def test_review_uses_all_shop_frames_and_delists_only_approved_sku(completed_scan, discover_first):
    paths, _ = completed_scan
    if discover_first:
        opening = paths['command_history'] / '2.json'
        row = review._read_object(opening)
        row['model_declaration'] = {'action': 'discover_category', 'stage': 'open', 'grid_cell': 'R05C02'}
        review.runner._write_json(opening, row)

    def submit(request):
        assert [frame['name'] for frame in request['frames']] == [
            f'raw_observation_20261203T1200{index:02}Z.jpg' for index in range(2, 6)
        ]
        assert {item['sku'] for item in request['candidates']} == {'gone', 'still-visible'}
        for frame in request['frames']:
            jpg = paths['task_root'] / request['staging'] / frame['name']
            assert hashlib.sha256(jpg.read_bytes()).hexdigest() == frame['sha256']
        return reply(request)

    receipt = review.review_completed_run(RUN_ID, submit)
    assert receipt['removed_skus'] == ['gone']
    result = review._read_object(catalog.SHOP_FRONT_PATH)
    assert {row['sku'] for row in result['products']} == {'recorded', 'still-visible', 'push', 'unavailable'}
    assert 'gone' not in {row.get('sku') for row in result['entries']}
    assert review._read_object(paths['task_root'] / 'catalog_review.json')['removed_products'][0]['sku'] == 'gone'
    assert not list(paths['task_root'].glob('catalog-review-*'))
    assert review.review_completed_run(RUN_ID, lambda _: pytest.fail('already committed')) == receipt


def test_review_rejects_incomplete_scan_or_missing_frame(completed_scan):
    paths, lifecycle = completed_scan
    lifecycle['state'] = 'HELD_AMBIGUOUS'
    with pytest.raises(ValueError, match='catalog_review_scan_not_complete'):
        review.review_completed_run(RUN_ID, lambda _: pytest.fail('scan incomplete'))
    lifecycle['state'] = 'COMPLETE'
    (paths['store_scans'] / 'raw_observation_20261203T120003Z.png').unlink()
    with pytest.raises(ValueError, match='catalog_review_frame_missing'):
        review.review_completed_run(RUN_ID, lambda _: pytest.fail('frame missing'))


@pytest.mark.parametrize('sku', ['recorded', 'push', 'unavailable', 'still-visible'])
def test_review_cannot_delist_a_protected_sku(completed_scan, sku):
    snapshot = catalog.SHOP_FRONT_PATH.read_bytes()
    with pytest.raises(ValueError, match='catalog_review_invalid_decisions'):
        review.review_completed_run(RUN_ID, lambda request: reply(request, sku=sku))
    assert catalog.SHOP_FRONT_PATH.read_bytes() == snapshot


def test_review_refuses_a_stale_catalog_snapshot(completed_scan):
    updated = catalog.SHOP_FRONT_PATH.read_bytes() + b' '

    def submit(request):
        catalog.SHOP_FRONT_PATH.write_bytes(updated)
        return reply(request)

    with pytest.raises(ValueError, match='catalog_review_catalog_changed'):
        review.review_completed_run(RUN_ID, submit)
    assert catalog.SHOP_FRONT_PATH.read_bytes() == updated
