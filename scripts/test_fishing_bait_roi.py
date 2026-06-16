#!/usr/bin/env python3
from __future__ import annotations

import json

from qq_agent_service.skills import ironblood_farm as farm


def _quality_weights(level: int = 0, bonus: int = 0) -> dict[str, float]:
    level_tier = min(8, max(0, int(level or 0)) // 2)
    extra_tier = min(10, max(0, int(bonus or 0)) // 2)
    normal_drop = level_tier * 3 + extra_tier * 5
    weights = {
        '普通': max(24, 90 - normal_drop),
        '优质': 8 + level_tier * 2 + extra_tier * 4,
        '精品': 1 + level_tier + max(0, extra_tier - 1) * 2,
        '极品': max(1, 1 + (level_tier // 3) + (extra_tier // 2)),
    }
    total = float(sum(weights.values()) or 1)
    return {key: value / total for key, value in weights.items()}


def _expected_quality_value(name: str, base_value: int, *, level: int = 0, bonus: int = 0) -> float:
    total = 0.0
    for quality, probability in _quality_weights(level, bonus).items():
        item_name = name if quality == '普通' else f'{quality}{name}'
        total += probability * farm._quality_value(item_name, base_value)
    return total


def _weighted_average(items: list[dict], weights: list[float], value_fn) -> float:
    total_weight = float(sum(weights) or 1.0)
    return sum(float(weight) * float(value_fn(item)) for item, weight in zip(items, weights)) / total_weight


def _expected_bait_roi(spot_name: str, bait_name: str, *, level: int = 0, chum_name: str = '') -> float:
    spot = farm.FISHING_SPOTS[farm._normalize_fishing_spot(spot_name)]
    bait_spec = farm._fishing_bait_spec(bait_name, spot_name)
    chum_spec = farm._fishing_chum_spec(chum_name, spot_name) if chum_name else {}
    bonus = int(spot.get('bonus') or 0) + level // 3 + int(bait_spec.get('bonus') or 0)
    line_break = farm._fish_line_break_chance(bonus, True, level)
    empty_rate = farm._fish_empty_rate(bait_name=bait_name, chum_spec=chum_spec)
    king_chance = min(
        float(chum_spec.get('king_cap') or 0.08),
        farm.FISH_KING_CHANCE * float(bait_spec.get('king_mult') or 1.0) * float(chum_spec.get('king_mult') or 1.0) * (1.0 + max(0, bonus) * 0.08),
    )
    junk_rate = max(
        0.03,
        min(0.35, 0.22 - bonus * 0.025 + float(spot.get('junk_delta') or 0.0) + float(bait_spec.get('junk_delta') or 0.0)),
    )
    if chum_spec:
        junk_rate = max(0.03, junk_rate + float(chum_spec.get('junk_delta') or 0.0))
    pool = farm._common_fish_pool() if bool(bait_spec.get('common_fish_pool')) else farm._spot_fish_pool(spot)
    rare_bonus = bonus + level // 5 + int(bait_spec.get('rare_bonus') or 0) + int(chum_spec.get('rare_bonus') or 0)
    weights: list[float] = []
    rare_weight_mult = max(0.01, float(bait_spec.get('rare_weight_mult') or 1.0))
    for item in pool:
        weight = float(item.get('weight') or 1.0)
        if float(item.get('base_weight', item.get('weight') or 1.0)) <= 4:
            weight = (weight + max(0, rare_bonus)) * rare_weight_mult
        weights.append(max(0.01, weight))
    quality_bonus = max(0, bonus // 4) + int(bait_spec.get('quality_bonus') or 0) + int(chum_spec.get('quality_bonus') or 0)
    fish_value = _weighted_average(
        pool,
        weights,
        lambda item: _expected_quality_value(str(item['name']), int(item['value']), level=level, bonus=quality_bonus),
    )
    junk_value = _weighted_average(farm.JUNK, [float(item.get('weight') or 1.0) for item in farm.JUNK], lambda item: int(item['value']))
    catch_value = king_chance * 90 + (1.0 - king_chance) * ((1.0 - junk_rate) * fish_value + junk_rate * junk_value)
    gross = (1.0 - line_break) * (1.0 - empty_rate) * catch_value
    cost = int(farm.FISHING_BAITS[bait_name]['price']) / farm.FISHING_BAIT_EFFECT_USES
    if chum_name:
        cost += int(farm.FISHING_BAITS[chum_name]['price']) / farm.FISH_CHUM_USES
    return (gross - cost) / cost


def _expected_common_fish_share(spot_name: str, bait_name: str, *, level: int = 0) -> float:
    spot = farm.FISHING_SPOTS[farm._normalize_fishing_spot(spot_name)]
    bait_spec = farm._fishing_bait_spec(bait_name, spot_name)
    bonus = int(spot.get('bonus') or 0) + level // 3 + int(bait_spec.get('bonus') or 0)
    rare_bonus = bonus + level // 5 + int(bait_spec.get('rare_bonus') or 0)
    rare_weight_mult = max(0.01, float(bait_spec.get('rare_weight_mult') or 1.0))
    rare_weight = 0.0
    total_weight = 0.0
    pool = farm._common_fish_pool() if bool(bait_spec.get('common_fish_pool')) else farm._spot_fish_pool(spot)
    for item in pool:
        is_rare = float(item.get('base_weight', item.get('weight') or 1.0)) <= 4
        weight = float(item.get('weight') or 1.0)
        if is_rare:
            weight = (weight + max(0, rare_bonus)) * rare_weight_mult
            rare_weight += weight
        total_weight += weight
    return 1.0 - (rare_weight / float(total_weight or 1.0))


def run() -> dict:
    scenarios = [
        ('普通鱼饵', '池塘'),
        ('高级鱼饵', '河湾'),
        ('军需鱼饵', '废弃码头'),
        ('夜光鱼饵', '深水区'),
    ]
    roi = {bait: _expected_bait_roi(spot, bait) for bait, spot in scenarios}
    ordered = [roi[bait] for bait, _spot in scenarios]
    assert ordered == sorted(ordered), roi
    assert ordered[0] < ordered[1] < ordered[2] < ordered[3], roi
    for spot in ('池塘', '河湾', '废弃码头', '深水区'):
        normal_roi = _expected_bait_roi(spot, '普通鱼饵')
        advanced_roi = _expected_bait_roi(spot, '高级鱼饵')
        assert normal_roi < advanced_roi, (spot, normal_roi, advanced_roi)
    assert farm.FISHING_EMPTY_RATE_BAIT_MULTIPLIERS['普通鱼饵'] > farm.FISHING_EMPTY_RATE_BAIT_MULTIPLIERS['高级鱼饵']
    assert farm.FISHING_EMPTY_RATE_BAIT_MULTIPLIERS['高级鱼饵'] > farm.FISHING_EMPTY_RATE_BAIT_MULTIPLIERS['军需鱼饵']
    assert farm.FISHING_EMPTY_RATE_BAIT_MULTIPLIERS['军需鱼饵'] > farm.FISHING_EMPTY_RATE_BAIT_MULTIPLIERS['夜光鱼饵']
    for spot in ('池塘', '河湾', '废弃码头', '深水区'):
        assert _expected_common_fish_share(spot, '普通鱼饵') >= 0.90
    chum_roi = {bait: _expected_bait_roi(spot, bait, chum_name=bait) for bait, spot in scenarios}
    for bait, spot in scenarios:
        assert chum_roi[bait] >= roi[bait] * 1.10, (bait, roi[bait], chum_roi[bait])
    chum_ordered = [chum_roi[bait] for bait, _spot in scenarios]
    assert chum_ordered[0] < chum_ordered[1] < chum_ordered[2] < chum_ordered[3], chum_roi
    assert _quality_weights(0, 0)['普通'] >= 0.90
    return {'roi_percent': {bait: round(value * 100, 1) for bait, value in roi.items()}, 'chum_roi_percent': {bait: round(value * 100, 1) for bait, value in chum_roi.items()}, '普通鱼饵池塘普通鱼占比': round(_expected_common_fish_share('池塘', '普通鱼饵') * 100, 1), '普通品质占比': round(_quality_weights(0, 0)['普通'] * 100, 1), 'passed': True}


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
