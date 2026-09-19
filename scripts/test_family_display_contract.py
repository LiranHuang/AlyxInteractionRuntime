from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from qq_agent_service.app import arsenal_catalog_update_recording as recording
from qq_agent_service.app import arsenal_catalog_update_runner as runner


def _paths(tmp_path: Path) -> dict[str, Path]:
    return {key: tmp_path / key for key in ('scan_state', 'page_fact', 'task_root')}


def _payload(screenshot: Path, **extra: object) -> dict[str, object]:
    payload: dict[str, object] = {
        'run_id': 'family-contract-test',
        'product_title': 'Family Entry',
        'price_text': '$10.00',
        'labels': [],
        'contents': [],
        'remaining_delist_time': '',
        'source_category': 'hot',
        'is_family_product': True,
        'family_display_mode': 'all_visible',
        'family_members': [
            {'title': 'Family x1', 'price_text': '$10.00', 'contents': [], 'labels': [], 'remaining_delist_time': ''},
            {'title': 'Family x5', 'price_text': '$20.00', 'contents': [], 'labels': [], 'remaining_delist_time': ''},
        ],
        'detail_screenshot_path': str(screenshot),
    }
    payload.update(extra)
    return payload


def test_all_visible_binds_every_member_to_current_detail_without_traversal(tmp_path: Path) -> None:
    screenshot = tmp_path / 'detail.png'
    screenshot.write_bytes(b'png')
    record, reason = recording.validate_record(_payload(screenshot))
    assert reason == ''
    assert record is not None
    assert {member['screenshot_path'] for member in record['family_members']} == {str(screenshot)}


def test_record_product_all_visible_overwrites_stale_caller_screenshot_with_fresh_page_fact(tmp_path: Path) -> None:
    stale = tmp_path / 'stale.png'
    fresh = tmp_path / 'fresh.png'
    stale.write_bytes(b'stale')
    fresh.write_bytes(b'fresh')
    paths = _paths(tmp_path)
    paths['page_fact'].write_text(json.dumps({'page_type': 'product_detail_page', 'screenshot_path': str(fresh)}))
    paths['scan_state'].write_text(json.dumps({'awaiting_product_recording': {
        'product_title': 'Family Entry', 'price_text': '$10.00', 'source_category': 'hot',
    }}))
    with patch.object(runner, 'artifact_paths', lambda _run_id: paths), patch.object(recording, 'RUNS_ROOT', tmp_path / 'runs'):
        result = recording.record_product(_payload(stale, family_display_mode='all_visible', detail_screenshot_path=str(stale)))
    assert result['recorded'] is True
    record = json.loads((tmp_path / 'runs' / 'family-contract-test' / 'recorded_products.json').read_text())['records'][0]
    assert record['detail_screenshot_path'] == str(fresh)
    assert all(member['screenshot_path'] == str(fresh) for member in record['family_members'])
    assert str(stale) not in json.dumps(record)


def test_all_visible_with_traversal_is_rejected(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    paths['scan_state'].write_text(json.dumps({
        'awaiting_product_recording': {'product_title': 'Family Entry', 'price_text': '$10.00', 'source_category': 'hot'},
        'family_traversal': {'family_title': 'Family Entry', 'family_complete': False},
    }))
    with patch.object(runner, 'artifact_paths', lambda _run_id: paths):
        result = runner.validate_recording_product_against_awaiting('family-contract-test', _payload(tmp_path / 'detail.png'))
    assert result == {'ok': False, 'reason': 'all_visible_must_not_use_family_traversal'}


def test_paged_next_requires_closed_exact_observed_members(tmp_path: Path) -> None:
    screenshot = tmp_path / 'detail.png'
    screenshot.write_bytes(b'png')
    payload = _payload(screenshot, family_display_mode='paged_next')
    member = dict(payload['family_members'][0])
    member['screenshot_path'] = str(screenshot)
    payload['family_members'] = [member]
    paths = _paths(tmp_path)
    base = {'product_title': 'Family Entry', 'price_text': '$10.00', 'source_category': 'hot'}
    paths['scan_state'].write_text(json.dumps({**{'awaiting_product_recording': base}, 'family_traversal': {
        'family_title': 'Family Entry', 'entry_card_price': '$10.00', 'source_category': 'hot',
        'family_complete': False, 'observed_members': [member],
    }}))
    with patch.object(runner, 'artifact_paths', lambda _run_id: paths):
        assert runner.validate_recording_product_against_awaiting('family-contract-test', payload)['reason'] == 'family_traversal_not_complete'
    paths['scan_state'].write_text(json.dumps({**{'awaiting_product_recording': base}, 'family_traversal': {
        'family_title': 'Family Entry', 'entry_card_price': '$10.00', 'source_category': 'hot',
        'family_complete': True, 'observed_members': [member],
    }}))
    with patch.object(runner, 'artifact_paths', lambda _run_id: paths):
        assert runner.validate_recording_product_against_awaiting('family-contract-test', payload)['ok'] is True


def test_family_mode_is_required_and_non_family_cannot_carry_family_fields(tmp_path: Path) -> None:
    screenshot = tmp_path / 'detail.png'
    screenshot.write_bytes(b'png')
    missing = _payload(screenshot)
    missing.pop('family_display_mode')
    assert recording.validate_record(missing)[1] == 'family_display_mode_required'
    non_family = _payload(screenshot, is_family_product=False, family_display_mode='all_visible')
    assert recording.validate_record(non_family)[1] == 'family_display_mode_for_non_family'
    non_family.pop('family_display_mode')
    assert recording.validate_record(non_family)[1] == 'family_members_for_non_family'


def test_dispatch_has_one_canonical_two_mode_contract_without_legacy_phrases() -> None:
    text = runner.dispatch_message(runner.build_dispatch(run_id='prompt-test', email='x', password='x'), {'screenshot_path': ''})[0]
    assert 'all_visible' in text and 'paged_next' in text
    assert text.count('唯一记录契约') == 1
    assert 'traverse a visible family control before recording' not in text
    assert '购买' not in text
