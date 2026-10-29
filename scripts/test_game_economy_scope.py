import pytest
from contextlib import nullcontext

from plugins.farm import plugin as farm_plugin, runtime as farm
from plugins.pocket_palou import plugin as palou_plugin, runtime as palou
from qqa_plugin_sdk import PluginContext, PluginServices


@pytest.mark.parametrize('kind,command', [
    ('farm', '农场币充值 1'), ('farm', '农场币提现 1'),
    ('palou', '帕佬币充值 1'), ('palou', '帕佬币提现 1'),
])
def test_disabled_group_cannot_touch_exchange_state(monkeypatch, kind, command):
    module = farm if kind == 'farm' else palou
    monkeypatch.setattr(module, 'is_feature_enabled', lambda *_: True)
    def unexpected():
        raise AssertionError('exchange attempted to access state')
    monkeypatch.setattr(module, '_StateLock', unexpected)
    ctx = {'scene': 'group', 'group_id': 'off', 'user_id': '12345'}
    result = module.try_handle(command, ctx)
    assert '未开启经济插件' in result['reply']


@pytest.mark.parametrize('kind,command,key', [
    ('farm', '农场币充值 1', '_farm_economy_enabled'),
    ('palou', '帕佬币充值 1', '_palou_economy_enabled'),
])
def test_plugin_passes_economy_owner_scope(monkeypatch, kind, command, key):
    module = farm if kind == 'farm' else palou
    wrapper = farm_plugin.FarmPlugin if kind == 'farm' else palou_plugin.PocketPalouPlugin
    calls = []
    monkeypatch.setattr(module, 'try_handle', lambda _text, ctx: calls.append(ctx[key]) or {'handled': True, 'reply': 'ok'})
    class Economy:
        def group_enabled(self, group_id):
            return group_id == 'on'
    plugin = wrapper(services=PluginServices(service_lookup=lambda name: Economy() if name == 'economy' else None))
    for group in ('off', 'on'):
        plugin.on_message(PluginContext.from_legacy(command, {'scene': 'group', 'group_id': group, 'user_id': '12345'}))
    assert calls == [False, True]


@pytest.mark.parametrize('kind,command,key', [
    ('farm', '农场币充值 1', '_farm_economy_enabled'),
    ('palou', '帕佬币充值 1', '_palou_economy_enabled'),
])
def test_enabled_group_reaches_existing_exchange(monkeypatch, kind, command, key):
    module = farm if kind == 'farm' else palou
    monkeypatch.setattr(module, 'is_feature_enabled', lambda *_: True)
    monkeypatch.setattr(module, '_StateLock', nullcontext)
    if kind == 'farm':
        monkeypatch.setattr(farm, '_load', lambda: {'users': {'12345': {'farm_initialized': True}}})
        monkeypatch.setattr(farm, '_save', lambda _data: None)
        monkeypatch.setattr(farm, '_user', lambda data, uid, _name: data['users'][uid])
        monkeypatch.setattr(farm, '_recharge', lambda *_: 'exchange reached')
    else:
        monkeypatch.setattr(palou, '_load_unlocked', lambda: {})
        monkeypatch.setattr(palou, '_save_unlocked', lambda _data: None)
        monkeypatch.setattr(palou, '_ensure_starter_items', lambda *_: None)
        monkeypatch.setattr(palou, '_recharge_reply', lambda *_: 'exchange reached')
    result = module.try_handle(command, {'scene': 'group', 'group_id': 'on', 'user_id': '12345', key: True})
    assert result['reply'] == 'exchange reached'
