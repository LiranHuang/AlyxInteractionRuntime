from alyx_plugin_sdk.manifest import PluginManifest


def test_display_name_is_presentation_only_and_strict() -> None:
    raw = {'name': 'persona_progression', 'module': 'plugins.persona_progression.plugin', 'display_name': 'Alyx好感度系统插件'}
    manifest = PluginManifest.from_dict(raw)
    assert manifest.name == 'persona_progression'
    assert manifest.display_name == 'Alyx好感度系统插件'
    assert PluginManifest.from_dict({'name': 'plain', 'module': 'plugins.plain.plugin'}).display_name == ''
    for invalid in (None, '', '   ', '\n', 7):
        try:
            PluginManifest.from_dict({'name': 'bad', 'module': 'plugins.bad.plugin', 'display_name': invalid})
        except ValueError:
            continue
        raise AssertionError(f'invalid display_name accepted: {invalid!r}')


if __name__ == '__main__':
    test_display_name_is_presentation_only_and_strict()
    print('OK: strict plugin display names passed')
