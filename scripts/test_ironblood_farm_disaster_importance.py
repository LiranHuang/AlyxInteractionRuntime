#!/usr/bin/env python3
from __future__ import annotations

from datetime import timedelta

from plugins.farm import runtime as farm


def test_growth_disaster_makes_growth_and_care_matter_more() -> None:
    original_disaster = farm._daily_disaster
    try:
        farm._daily_disaster = lambda uid, today=None: {'kind': 'growth_slow', 'name': '旱情', 'weather': '晴天'}
        user = {'buildings': {}, 'insurance_date': ''}
        assert farm._growth_minutes_for_user('小麦', 0, 'u1', user) == 37

        planted = farm.beijing_now()
        field_normal = {'slot': 1, 'crop': '小麦', 'planted_at': planted.isoformat(timespec='seconds'), 'ready_at': (planted + timedelta(minutes=100)).isoformat(timespec='seconds')}
        field_disaster = dict(field_normal)
        normal = farm._apply_care_speedups_to_field(field_normal, ['浇水'], planted, speedup_multiplier=1.0)
        slow = farm._apply_care_speedups_to_field(field_disaster, ['浇水'], planted, speedup_multiplier=farm.DISASTER_EFFECTS['growth_slow']['care_speedup_multiplier'])
        assert normal['changed'] and slow['changed']
        assert farm._parse_beijing_iso(field_disaster['ready_at']) > farm._parse_beijing_iso(field_normal['ready_at'])

        insured = {'buildings': {}, 'insurance_date': farm._today()}
        assert farm._growth_minutes_for_user('小麦', 0, 'u1', insured) == 30
    finally:
        farm._daily_disaster = original_disaster


def test_harvest_disaster_has_real_yield_penalty() -> None:
    adds, counts, disease_hit, mutations, continuous_penalty, disaster_penalty = farm._crop_harvest_items('小麦', 0, 0, disease_chance=0.0, disaster_yield_penalty=1)
    assert adds == {}
    assert counts == {}
    assert disease_hit is False
    assert mutations == []
    assert continuous_penalty == 0
    assert disaster_penalty == 1
    assert farm._yield_penalty_text(continuous_penalty, disaster_penalty) == '（虫害减产-1份）'


def test_harvest_penalty_sources_are_reported_separately() -> None:
    assert farm._yield_penalty_text(1, 0) == '（连作减产-1份）'
    assert farm._yield_penalty_text(1, 1) == '（虫害减产-1份）（连作减产-1份）'


def test_fishing_disaster_effect_constants_are_stronger_than_old_penalty() -> None:
    effect = farm.DISASTER_EFFECTS['fish_penalty']
    assert effect['fish_bonus_delta'] == -4
    assert effect['fish_empty_rate_add'] == 0.12
    base_empty = farm._fish_empty_rate(bait_name='', chum_spec={})
    disaster_empty = min(0.90, base_empty + effect['fish_empty_rate_add'])
    assert disaster_empty > base_empty


if __name__ == '__main__':
    test_growth_disaster_makes_growth_and_care_matter_more()
    test_harvest_disaster_has_real_yield_penalty()
    test_harvest_penalty_sources_are_reported_separately()
    test_fishing_disaster_effect_constants_are_stronger_than_old_penalty()
    print('OK: ironblood farm disaster importance verified')
