#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import yaml

from alyx_plugin_runtime import PluginRuntime
from alyx_plugin_sdk import PluginServices
from alyx_interaction_runtime.app import admin_console, audit_logger
from plugins.arsenal.plugin import ArsenalPlugin
from plugins.niuniu import runtime as niuniu_runtime
from plugins.niuniu.plugin import NiuniuPlugin
from plugins.wotb import runtime as wotb_runtime
from plugins.wotb.plugin import WotbPlugin


def _config(path: Path) -> None:
    path.write_text(yaml.safe_dump({
        'plugins': [{
            'name': 'multimodal_companion',
            'module': 'plugins.multimodal_companion.plugin',
            'factory': 'create_plugin',
            'priority': 46,
            'enabled': False,
            'permissions': ['multimodal.manage'],
            'state_dir': str(path.parent / 'state'),
            'config': {
                'scope': {'default': 'disabled', 'enabled_groups': [], 'disabled_groups': []},
                'memory': {'enabled': True, 'l2_top_k': 4, 'l3_top_k': 3},
            },
        }],
    }, allow_unicode=True, sort_keys=False), encoding='utf-8')


def main() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        config_path = root / 'plugins.yaml'
        _config(config_path)
        blocked_runtime = PluginRuntime(
            config_path=config_path,
            services=PluginServices(logger=lambda event, payload: None),
        )
        try:
            admin_console.update_plugin(blocked_runtime, 'multimodal_companion', {'enabled': True})
        except ValueError as exc:
            assert str(exc) == 'plugin_not_ready_for_activation'
        else:
            raise AssertionError('unconfigured plugin activation must fail closed')

        runtime = PluginRuntime(
            config_path=config_path,
            services=PluginServices(logger=lambda event, payload: None, multimodal=object()),
        )
        catalog = admin_console.plugin_catalog(runtime)
        assert catalog['summary'] == {'configured': 1, 'enabled': 0, 'disabled': 1, 'schema_driven': 1}

        result = admin_console.update_plugin(runtime, 'multimodal_companion', {
            'enabled': True,
            'priority': 47,
            'settings': {
                'scope.default': 'enabled',
                'scope.enabled_groups': ['10001'],
                'memory.enabled': False,
                'memory.l2_top_k': 2,
                'memory.l3_top_k': 1,
            },
        }, actor='test')
        assert result['success'] is True
        updated = yaml.safe_load(config_path.read_text(encoding='utf-8'))['plugins'][0]
        assert updated['enabled'] is True
        assert updated['priority'] == 47
        assert updated['config']['scope']['enabled_groups'] == ['10001']

        try:
            admin_console.update_plugin(runtime, 'multimodal_companion', {'settings': {'unknown.path': 'x'}})
        except ValueError as exc:
            assert str(exc).startswith('unknown_setting:')
        else:
            raise AssertionError('unknown schema setting must fail closed')

        prefs_path = root / 'preferences.json'
        original_preferences = admin_console.PREFERENCES_PATH
        admin_console.PREFERENCES_PATH = prefs_path
        try:
            assert admin_console.load_preferences() == {
                'theme': 'light',
                'accent': 'cyan',
                'density': 'comfortable',
                'compact': False,
                'panels': {'latency': True, 'recent': True},
            }
            saved = admin_console.save_preferences({
                'theme': 'dark',
                'accent': 'violet',
                'density': 'compact',
                'panels': {'latency': False, 'recent': True},
            }, actor='test')
            assert saved['theme'] == 'dark'
            assert saved['accent'] == 'violet'
            assert saved['density'] == 'compact'
            assert saved['compact'] is True
            assert admin_console.load_preferences() == saved
            for bad in (
                {'theme': 'neon'},
                {'accent': 'script'},
                {'density': 'tiny'},
                {'panels': {'unknown': True}},
            ):
                try:
                    admin_console.save_preferences(bad, actor='test')
                except ValueError:
                    pass
                else:
                    raise AssertionError(f'preferences must fail closed: {bad}')
        finally:
            admin_console.PREFERENCES_PATH = original_preferences

    original_wotb = (wotb_runtime.QUERY_PROVIDER, wotb_runtime.CACHE_TTL_SECONDS)
    original_prices = dict(niuniu_runtime.SHOP_ITEM_PRICES)
    original_balance = (
        niuniu_runtime.NIUNIU_USER_COOLDOWN_SECONDS,
        niuniu_runtime.DUEL_BASE_WIN_RATE,
        niuniu_runtime.DUEL_ADVANTAGE_RATE_PER_LENGTH,
        niuniu_runtime.DUEL_ADVANTAGE_CAP,
    )
    try:
        wotb = WotbPlugin({'query_provider': 'api_plus_frontend', 'player_cache_ttl_seconds': 321})
        assert wotb_runtime.QUERY_PROVIDER == 'api_plus_frontend'
        assert wotb_runtime.CACHE_TTL_SECONDS == 321
        assert wotb.admin_action('inspect_binding_health').keys() == {'scopes', 'bindings'}
        assert {'inspect_identity_gate', 'repair_user_binding'} <= {item['key'] for item in wotb.admin_schema()['actions']}
        niuniu = NiuniuPlugin({
            'economy': {'item_prices': {'viagra': 7}},
            'balance': {'user_cooldown_seconds': 9, 'base_win_rate': 55, 'advantage_rate_per_length': 0.4, 'advantage_cap': 25},
        })
        assert niuniu_runtime.SHOP_ITEM_PRICES['viagra'] == 7
        assert niuniu_runtime.NIUNIU_USER_COOLDOWN_SECONDS == 9
        assert niuniu_runtime.DUEL_BASE_WIN_RATE == 55
        assert niuniu.admin_action('inspect_niuniu_state')['state_health'] in {'ok', 'FileNotFoundError'}
    finally:
        analysis = niuniu.admin_action('simulate_balance', {'rounds': 1000})
        assert analysis['rounds_per_scenario'] == 1000
        assert len(analysis['scenarios']) == 11
        assert next(row for row in analysis['scenarios'] if row['length_gap'] == 0)['win_rate_percent'] == 55
        assert 'catalog_live_update' in ArsenalPlugin().admin_schema()['status']
        wotb_runtime.QUERY_PROVIDER, wotb_runtime.CACHE_TTL_SECONDS = original_wotb
        niuniu_runtime.SHOP_ITEM_PRICES.clear()
        niuniu_runtime.SHOP_ITEM_PRICES.update(original_prices)
        (
            niuniu_runtime.NIUNIU_USER_COOLDOWN_SECONDS,
            niuniu_runtime.DUEL_BASE_WIN_RATE,
            niuniu_runtime.DUEL_ADVANTAGE_RATE_PER_LENGTH,
            niuniu_runtime.DUEL_ADVANTAGE_CAP,
        ) = original_balance

    class DeclaredOnlyPlugin:
        def admin_schema(self):
            return {'actions': [{'key': 'never_runs'}], 'status': {}}

    manifest = SimpleNamespace(
        name='declared_only', module='tests.declared_only', factory='create_plugin', enabled=True,
        priority=1, permissions=[], state_dir='', config={},
    )
    original_loader = admin_console.load_plugin_manifests
    original_instance = admin_console._plugin_instance
    admin_console.load_plugin_manifests = lambda path: [manifest]
    admin_console._plugin_instance = lambda runtime, item: DeclaredOnlyPlugin()
    try:
        sanitized = admin_console.plugin_catalog(SimpleNamespace(config_path='unused', host=lambda: None))['plugins'][0]
        assert sanitized['action_handler'] is False
        assert sanitized['schema']['actions'] == []
        assert sanitized['schema']['status']['admin_actions'] == 'handler_missing'
    finally:
        admin_console.load_plugin_manifests = original_loader
        admin_console._plugin_instance = original_instance

    class ParameterActionPlugin:
        def admin_schema(self):
            return {'actions': [{
                'key': 'simulate',
                'fields': [
                    {'key': 'rounds', 'type': 'number', 'min': 100, 'max': 1000, 'required': True},
                    {'key': 'label', 'type': 'string', 'required': True},
                ],
            }]}

        def admin_action(self, action, params):
            assert action == 'simulate'
            return {'rounds': params['rounds']}

    manifest = SimpleNamespace(
        name='parameter_action', module='tests.parameter_action', factory='create_plugin', enabled=True,
        priority=1, permissions=[], state_dir='', config={},
    )
    original_loader = admin_console.load_plugin_manifests
    original_instance = admin_console._plugin_instance
    admin_console.load_plugin_manifests = lambda path: [manifest]
    admin_console._plugin_instance = lambda runtime, item: ParameterActionPlugin()
    try:
        action_result = admin_console.run_plugin_action(
            SimpleNamespace(config_path='unused'), 'parameter_action', 'simulate',
            params={'rounds': 500, 'label': 'baseline'}, actor='test'
        )
        assert action_result['result'] == {'rounds': 500}
        for params, expected in (
            ({}, 'missing_action_param:rounds'),
            ({'rounds': 500, 'label': '   '}, 'empty_action_param:label'),
            ({'rounds': 50, 'label': 'baseline'}, 'below_minimum'),
            ({'rounds': 500, 'label': 'baseline', 'extra': 1}, 'unknown_action_param:extra'),
        ):
            try:
                admin_console.run_plugin_action(
                    SimpleNamespace(config_path='unused'), 'parameter_action', 'simulate', params=params, actor='test'
                )
            except ValueError as exc:
                assert str(exc) == expected
            else:
                raise AssertionError(f'action params must fail closed: {params}')
    finally:
        admin_console.load_plugin_manifests = original_loader
        admin_console._plugin_instance = original_instance

    html = (admin_console.CONSOLE_ROOT / 'index.html').read_text(encoding='utf-8')
    js = (admin_console.CONSOLE_ROOT / 'app.js').read_text(encoding='utf-8')
    css = (admin_console.CONSOLE_ROOT / 'styles.css').read_text(encoding='utf-8')
    assert '<html lang="zh-CN" data-theme="light"' in html
    assert '/admin/assets/app.js' in html
    assert '专属工作台' in html and '外观与显示' in html
    assert '/admin/api/plugins' in js
    assert 'X-AlyxInteractionRuntime-Admin-Token' in js
    assert 'innerHTML' not in js
    assert 'data-accent' in html and '--accent-rgb' in css
    assert 'data-density' in html and 'accent-choices' in css

    main_source = (admin_console.PROJECT_ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    assert "@app.get('/admin')" in main_source
    assert "RedirectResponse('/admin', status_code=308)" in main_source
    assert 'action.fields' in js
    assert 'confirm(' in js
    assert "@app.get('/admin/console/assets/{asset_name}')" in main_source
    assert 'ADMIN_FEATURES' not in main_source
    assert "response_class=HTMLResponse" not in main_source
    assert '<!doctype html>' not in main_source
    assert "return await asyncio.to_thread(admin_recent_dispatches, limit)" in main_source
    assert "with AUDIT_PATH.open('a'" not in main_source
    assert "read_log_tail_lines(path" in main_source

    featured = {}
    for plugin_name in ('wotb', 'niuniu', 'arsenal'):
        source = (admin_console.PROJECT_ROOT / 'plugins' / plugin_name / 'plugin.py').read_text(encoding='utf-8')
        assert "'featured': True" in source
        assert "'page': {" in source
        featured[plugin_name] = source
    assert "'resources': [" in featured['arsenal']
    assert "'read_action': 'catalog_get'" in featured['arsenal']
    assert "'editable': True" in featured['arsenal']
    assert "'save_action': 'product_save'" in featured['arsenal']
    assert "'delete_action': 'product_delete'" in featured['arsenal']
    assert '/admin/api/arsenal/' not in featured['arsenal']
    assert 'pluginAction(plugin,action,params={})' in js
    assert 'resource.read_action' in js and 'resource.save_action' in js and 'resource.delete_action' in js
    assert 'readResourceForm' in js and 'resource-editor' in css

    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        audit_path = root / 'audit.jsonl'
        with audit_path.open('w', encoding='utf-8') as stream:
            for index in range(30_000):
                stream.write(json.dumps({
                    'event_type': 'plugin_dispatch_handled',
                    'timestamp_ms': index,
                    'payload': {'plugin': f'plugin-{index}', 'duration_ms': index % 50},
                }) + '\n')
        original_audit_path = admin_console.AUDIT_PATH
        admin_console.AUDIT_PATH = audit_path
        admin_console._DISPATCH_CACHE.update({'expires_at': 0.0, 'limit': 0, 'value': None})
        try:
            started = time.perf_counter()
            dispatches = admin_console.recent_dispatches(80)
            assert time.perf_counter() - started < 0.5
            assert len(dispatches['dispatches']) == 80
            assert dispatches['dispatches'][0]['plugin'] == 'plugin-29999'
            audit_path.unlink()
            assert admin_console.recent_dispatches(80) is dispatches
        finally:
            admin_console.AUDIT_PATH = original_audit_path
            admin_console._DISPATCH_CACHE.update({'expires_at': 0.0, 'limit': 0, 'value': None})

        original_rotation = (
            audit_logger.AUDIT_PATH,
            audit_logger._AUDIT_PROCESS_LOCK_PATH,
            audit_logger._AUDIT_MAX_BYTES,
            audit_logger._AUDIT_BACKUP_COUNT,
        )
        audit_logger.AUDIT_PATH = root / 'rotate.jsonl'
        audit_logger._AUDIT_PROCESS_LOCK_PATH = root / 'rotate.jsonl.lock'
        audit_logger._AUDIT_MAX_BYTES = 1024 * 1024
        audit_logger._AUDIT_BACKUP_COUNT = 2
        try:
            audit_logger.AUDIT_PATH.write_bytes(b'x' * (1024 * 1024 + 1))
            assert audit_logger.rotate_audit_log_if_needed() is True
            assert audit_logger.AUDIT_PATH.with_name('rotate.jsonl.1').stat().st_size == 1024 * 1024 + 1
            audit_logger.audit('rotation_probe', ok=True)
            assert audit_logger.flush_audit()
            assert 'rotation_probe' in audit_logger.AUDIT_PATH.read_text(encoding='utf-8')
        finally:
            (
                audit_logger.AUDIT_PATH,
                audit_logger._AUDIT_PROCESS_LOCK_PATH,
                audit_logger._AUDIT_MAX_BYTES,
                audit_logger._AUDIT_BACKUP_COUNT,
            ) = original_rotation

    admin_source = Path(admin_console.__file__).read_text(encoding='utf-8')
    assert ".read_text(encoding='utf-8', errors='replace').splitlines()" not in admin_source
    load_all = js[js.index('async function loadAll'):js.index('async function login')]
    assert '/admin/api/dispatches' not in load_all
    assert 'void loadDispatches()' in load_all

    print('PASS: Stage 8 replaces /admin, renders schema workspaces, and loads bounded dispatch history independently')


if __name__ == '__main__':
    main()
