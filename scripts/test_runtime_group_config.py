#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.app.config_service import load_runtime_config
from qq_agent_service.app.group_registry import is_feature_enabled
from plugins.pocket_palou import runtime as pocket_palou


def test_group_766842021_is_allowed_and_has_enabled_local_games():
    cfg = load_runtime_config()
    allowed_groups = {str(item).strip() for item in (cfg.get('acl') or {}).get('allowed_groups') or []}

    assert '766842021' in allowed_groups
    assert is_feature_enabled('766842021', 'pocket_palou') is True
    assert is_feature_enabled('766842021', 'deer_checkin') is True
    assert is_feature_enabled('766842021', 'niuniu_duel') is True


def test_pocket_palou_notification_flag_defaults_to_command_feature(monkeypatch):
    monkeypatch.setattr(pocket_palou, 'get_group_config', lambda _gid: {'enabled': True, 'features': {'pocket_palou': True}})
    monkeypatch.setattr(pocket_palou, 'is_feature_enabled', lambda _gid, feature: feature == 'pocket_palou')
    assert pocket_palou.is_pocket_palou_notification_enabled('enabled-by-legacy-default') is True


def test_pocket_palou_notification_flag_can_suppress_without_disabling_commands(monkeypatch):
    monkeypatch.setattr(pocket_palou, 'get_group_config', lambda _gid: {'enabled': True, 'features': {'pocket_palou': True, 'pocket_palou_notifications': False}})
    assert pocket_palou.is_pocket_palou_notification_enabled('1138387946') is False
    assert pocket_palou.is_feature_enabled('1138387946', 'pocket_palou') is True
