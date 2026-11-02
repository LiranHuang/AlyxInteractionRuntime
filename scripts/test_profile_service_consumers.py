from plugins.persona_progression import profile_state
from plugins.persona_progression.profile_service import PersonaProfileService
from plugins.farm import runtime as farm
from plugins.pocket_palou import runtime as palou


def test_display_name_preferences_and_disabled_provider(monkeypatch):
    profile = {
        'groups_seen': {'group': {'nickname': 'GroupNick'}},
        'display_name': '',
        'nickname': 'GlobalNick',
        'card_history': ['OldCard'],
        'nickname_history': ['OldNick'],
    }
    monkeypatch.setattr(profile_state, 'load_user_profile', lambda _uid: profile)
    service = PersonaProfileService()
    old_farm, old_palou = farm._PROFILE_SERVICE, palou._PROFILE_SERVICE
    try:
        farm.configure_profile_service(service)
        palou.configure_profile_service(service)
        assert farm._profile_display_name('12345', 'group') == 'OldCard'
        assert palou._profile_display_name('12345', 'group') == 'GroupNick'
        farm.configure_profile_service(None)
        palou.configure_profile_service(None)
        assert farm._profile_display_name('12345', 'group') == ''
        assert palou._profile_display_name('12345', 'group') == ''
    finally:
        farm.configure_profile_service(old_farm)
        palou.configure_profile_service(old_palou)


def test_plugin_setup_resolves_enabled_profile_service(monkeypatch):
    from plugins.farm import plugin as farm_plugin
    from plugins.pocket_palou import plugin as palou_plugin
    from alyx_plugin_sdk import PluginServices

    service = object()
    found = []
    monkeypatch.setattr(farm, 'configure_profile_service', lambda value: found.append(('farm', value)))
    monkeypatch.setattr(palou, 'configure_profile_service', lambda value: found.append(('palou', value)))
    monkeypatch.setattr(farm, 'configure_framework_bridge', lambda _value: None)
    monkeypatch.setattr(palou, 'configure_framework_bridge', lambda _value: None)
    services = PluginServices(framework=object(), service_lookup=lambda name: service if name == 'persona_progression' else None)
    farm_plugin.FarmPlugin(services=services).setup(services)
    palou_plugin.PocketPalouPlugin(services=services).setup(services)
    assert ('farm', service) in found
    assert ('palou', service) in found
