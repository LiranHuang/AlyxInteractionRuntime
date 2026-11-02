#!/usr/bin/env python3
from __future__ import annotations

from alyx_interaction_runtime.app.config_service import load_runtime_config
from alyx_interaction_runtime.app.group_registry import get_group_config, get_groups_for_feature, is_feature_enabled
from plugins.pocket_palou import runtime as pocket_palou


def test_group_766842021_is_allowed_and_has_enabled_local_games():
    cfg = load_runtime_config()
    allowed_groups = {str(item).strip() for item in (cfg.get('acl') or {}).get('allowed_groups') or []}

    assert '766842021' in allowed_groups
    assert is_feature_enabled('766842021', 'pocket_palou') is True
    assert is_feature_enabled('766842021', 'deer_checkin') is True
    assert is_feature_enabled('766842021', 'niuniu_duel') is True


def test_excluded_groups_use_the_single_pocket_palou_feature_authority():
    target_group_ids = ('1138387946', '572532390')
    control_group_id = '111840729'
    notification_key = 'pocket_palou' + '_notifications'
    notification_helper = 'is_pocket_palou' + '_notification_enabled'
    enabled_groups = get_groups_for_feature(pocket_palou.FEATURE_NAME)

    for target_group_id in target_group_ids:
        target = get_group_config(target_group_id)
        assert target['features']['pocket_palou'] is False
        assert notification_key not in target['features']
        assert is_feature_enabled(target_group_id, pocket_palou.FEATURE_NAME) is False
        assert target_group_id not in enabled_groups
        assert pocket_palou.try_handle('帕佬帮助', {'scene': 'group', 'group_id': target_group_id, 'user_id': 'u1'}) is None

    assert is_feature_enabled(control_group_id, pocket_palou.FEATURE_NAME) is True
    assert control_group_id in enabled_groups
    assert not hasattr(pocket_palou, notification_helper)
