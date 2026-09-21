from __future__ import annotations

from qq_agent_service.app import arsenal_catalog_update_recording as recording


def _ordinary(source_category='hot'):
    return {'product_title': 'Bundle', 'price_text': '$10.00', 'source_category': source_category}


def _member(title='Member', price='$10.00'):
    return {'title': title, 'price_text': price, 'contents': [], 'labels': [], 'remaining_delist_time': ''}


def test_validate_record_accepts_ordinary_schema() -> None:
    record, reason = recording.validate_record(_ordinary())
    assert reason == ''
    assert record and record['usd_price'] == 10.0


def test_validate_record_accepts_all_visible_schema() -> None:
    payload = {'product_title': 'Bundle 系列', 'price_text': '', 'source_category': 'hot', 'is_family_product': True, 'family_display_mode': 'all_visible', 'family_members': [_member(), _member('Member 2', '$20.00')]}
    record, reason = recording.validate_record(payload)
    assert reason == ''
    assert record and len(record['family_members']) == 2


def test_validate_record_accepts_paged_next_schema() -> None:
    payload = {'product_title': 'Bundle 系列', 'price_text': '', 'source_category': 'hot', 'is_family_product': True, 'family_display_mode': 'paged_next', 'family_members': [_member(), _member('Member 2', '$20.00')]}
    record, reason = recording.validate_record(payload)
    assert reason == ''
    assert record and record['family_display_mode'] == 'paged_next'


def test_family_schema_requires_members_and_empty_parent_price() -> None:
    payload = {'product_title': 'Bundle 系列', 'price_text': '$10.00', 'source_category': 'hot', 'is_family_product': True, 'family_display_mode': 'all_visible', 'family_members': [_member()]}
    _, reason = recording.validate_record(payload)
    assert reason == 'all_visible_top_level_price_must_be_empty'
