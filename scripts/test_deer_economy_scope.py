from plugins.deer import plugin as deer_plugin, runtime as deer
from alyx_plugin_sdk import PluginContext, PluginServices
import pytest


def test_economy_scope_is_derived_from_enabled_plugin(monkeypatch):
    seen = []
    monkeypatch.setattr(deer_plugin, '_looks_like_deer', lambda *_: True)
    monkeypatch.setattr(deer, 'configure_wotb_service', lambda _value: None)
    monkeypatch.setattr(deer, 'try_handle', lambda _text, ctx: seen.append(ctx['_deer_economy_enabled']) or {'handled': True, 'reply': 'ok'})
    class Economy:
        def group_enabled(self, group):
            return group == 'on'
    plugin = deer_plugin.DeerPlugin(services=PluginServices(service_lookup=lambda name: Economy() if name == 'economy' else object()))
    for group in ('off', 'on'):
        plugin.on_message(PluginContext.from_legacy('🦌', {'scene': 'group', 'group_id': group, 'user_id': '12345'}))
    assert seen == [False, True]
    def unavailable(_name):
        raise RuntimeError('unavailable')
    plugin.services.service_lookup = unavailable
    plugin.on_message(PluginContext.from_legacy('🦌', {'scene': 'group', 'group_id': 'on', 'user_id': '12345'}))
    assert seen[-1] is None


def test_disabled_economy_does_not_read_or_mutate_assets(monkeypatch, tmp_path):
    monkeypatch.setattr(deer, 'STATE_PATH', tmp_path / 'deer.json')
    monkeypatch.setattr(deer, 'LOCK_PATH', tmp_path / 'deer.lock')
    monkeypatch.setattr(deer, '_now', lambda: deer.datetime(2026, 7, 7, 12))
    def unexpected(*_args, **_kwargs):
        raise AssertionError('economy operation in disabled group')
    monkeypatch.setattr(deer, '_asset_has_deer_merit_grant', unexpected)
    monkeypatch.setattr(deer, '_asset_has_deer_monthly_full_attendance_grant', unexpected)
    monkeypatch.setattr(deer, 'fund_grant_user', unexpected)
    monkeypatch.setattr(deer, 'fund_receive_user', unexpected)
    reply = deer._sign('off', '12345', 'A', '12345', 'A', is_help=False, economy_enabled=False)
    assert '签到' in reply and '功勋' not in reply
    reply = deer._makeup('off', '12345', 'A', 6, economy_enabled=False)
    assert '补鹿成功' in reply and '功勋' not in reply


def test_deer_duplicate_checks_use_economy_owned_asset_service(monkeypatch):
    from contextlib import nullcontext
    from plugins.economy.plugin import EconomyPlugin
    from plugins.economy.state import asset_service

    rows = [
        {'user_id': '12345', 'type': 'checkin', 'created_at': '2026-07-07T12:00', 'reason': '鹿管每日签到：每月全勤'},
        {'user_id': '99999', 'type': 'checkin', 'created_at': '2026-07-08T12:00', 'reason': '鹿管每日签到'},
    ]
    monkeypatch.setattr(asset_service, 'AssetLock', nullcontext)
    monkeypatch.setattr(asset_service, 'load_unlocked', lambda: {'transactions': rows})
    previous = deer._ECONOMY_SERVICE
    try:
        deer.configure_economy_service(EconomyPlugin())
        assert deer._asset_has_deer_merit_grant('12345', '2026-07-07')
        assert not deer._asset_has_deer_merit_grant('12345', '2026-07-08')
        assert deer._asset_has_deer_monthly_full_attendance_grant('12345', '2026-07')
        assert not deer._asset_has_deer_monthly_full_attendance_grant('99999', '2026-07')
    finally:
        deer.configure_economy_service(previous)


@pytest.mark.parametrize('monthly_due', [False, True])
def test_failed_duplicate_lookup_preserves_checkin_without_grant(monkeypatch, tmp_path, monthly_due):
    monkeypatch.setattr(deer, 'STATE_PATH', tmp_path / 'deer.json')
    monkeypatch.setattr(deer, 'LOCK_PATH', tmp_path / 'deer.lock')
    monkeypatch.setattr(deer, '_now', lambda: deer.datetime(2026, 7, 7, 12))
    monkeypatch.setattr(deer, '_has_month_full_attendance', lambda *_: monthly_due)
    monkeypatch.setattr(deer, 'audit', lambda *_args, **_kwargs: None)
    class UnavailableEconomy:
        def has_asset_transaction(self, *_args, **_kwargs):
            raise RuntimeError('lookup unavailable')
    monkeypatch.setattr(deer, '_ECONOMY_SERVICE', UnavailableEconomy())
    def unexpected_grant(*_args, **_kwargs):
        raise AssertionError('must not grant without duplicate verification')
    monkeypatch.setattr(deer, 'fund_grant_user', unexpected_grant)
    reply = deer._sign('on', '12345', 'A', '12345', 'A', is_help=False, economy_enabled=True)
    assert '签到' in reply and '功勋核验暂不可用' in reply
    assert '12345' in deer.STATE_PATH.read_text(encoding='utf-8')
    assert '已经鹿过' in deer._sign('on', '12345', 'A', '12345', 'A', is_help=False, economy_enabled=True)
