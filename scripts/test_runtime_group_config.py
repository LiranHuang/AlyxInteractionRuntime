#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.app.config_service import load_runtime_config
from qq_agent_service.app.group_registry import is_feature_enabled


def test_group_766842021_is_allowed_and_has_enabled_local_games():
    cfg = load_runtime_config()
    allowed_groups = {str(item).strip() for item in (cfg.get('acl') or {}).get('allowed_groups') or []}

    assert '766842021' in allowed_groups
    assert is_feature_enabled('766842021', 'pocket_palou') is True
    assert is_feature_enabled('766842021', 'deer_checkin') is True
    assert is_feature_enabled('766842021', 'niuniu_duel') is True
