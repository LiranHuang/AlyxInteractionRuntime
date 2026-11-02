#!/usr/bin/env python3
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.arsenal.plugin import ArsenalPlugin
from plugins.weekly_legion_report import runtime as weekly_runtime
from plugins.weekly_legion_report.plugin import WeeklyLegionReportPlugin
from alyx_interaction_runtime.app import admin_console
from alyx_plugin_sdk import PluginServices


def test_plugin_owned_resource_actions() -> None:
    arsenal = ArsenalPlugin(services=PluginServices())
    catalog = {'products': [{'sku': 'a-1'}], 'shop_front': {'version': 1}}
    arsenal.service.admin_catalog = lambda: dict(catalog)
    arsenal.service.save_admin_product = lambda value: {
        'ok': True, 'sku': value['sku'], 'replaced': False, 'product': dict(value),
    }
    arsenal.service.delete_admin_product = lambda sku: {'ok': True, 'sku': sku, 'removed': True}
    assert arsenal.admin_action('catalog_get') == catalog
    assert arsenal.admin_action('product_save', {'sku': 'a-2', 'name': 'A', 'category': 'tank'})['sku'] == 'a-2'
    assert arsenal.admin_action('product_delete', {'sku': 'a-2'}) == {'ok': True, 'sku': 'a-2', 'removed': True}
    schema = arsenal.admin_schema()
    resource = schema['page']['resources'][0]
    assert resource['read_action'] == 'catalog_get'
    assert resource['save_action'] == 'product_save'
    assert resource['delete_action'] == 'product_delete'
    assert 'endpoint' not in resource and 'save_endpoint' not in resource and 'delete_endpoint' not in resource

    original_status = weekly_runtime.legacy_admin_status
    try:
        weekly_runtime.legacy_admin_status = lambda: {
            'status': 'ready', 'pending_download_count': 1, 'rejected_invalid_image': 0, 'subgroups': [],
        }
        weekly = WeeklyLegionReportPlugin(services=PluginServices())
        assert weekly.admin_action('inspect_weekly_report_state')['status'] == 'ready'
        assert [item['key'] for item in weekly.admin_schema()['actions']] == ['inspect_weekly_report_state']
    finally:
        weekly_runtime.legacy_admin_status = original_status


def test_resource_schema_requires_declared_generic_actions() -> None:
    schema = {
        'actions': [{'key': 'read'}, {'key': 'save'}],
        'page': {'resources': [
            {'key': 'valid', 'title': 'Valid', 'read_action': 'read', 'save_action': 'save', 'editable': True},
            {'key': 'invalid', 'title': 'Invalid', 'read_action': 'missing'},
        ]},
    }
    resources = admin_console._schema_resources(schema, {'read', 'save'})['page']['resources']
    assert [item['key'] for item in resources] == ['valid']


def test_generic_actions_require_an_enabled_plugin_and_preserve_failure_classes() -> None:
    manifest = SimpleNamespace(name='arsenal', enabled=False)
    original_loader = admin_console.load_plugin_manifests
    try:
        admin_console.load_plugin_manifests = lambda _path: [manifest]
        runtime = SimpleNamespace(config_path='unused', host=lambda: (_ for _ in ()).throw(AssertionError('disabled plugin must not load')))
        try:
            admin_console.run_plugin_action(runtime, 'arsenal', 'product_save', params={'sku': 'blocked'})
            raise AssertionError('disabled plugin action must be unavailable')
        except admin_console.PluginActionUnavailableError:
            pass
    finally:
        admin_console.load_plugin_manifests = original_loader

    manifest = SimpleNamespace(name='arsenal', enabled=True)
    original_loader = admin_console.load_plugin_manifests
    try:
        admin_console.load_plugin_manifests = lambda _path: [manifest]
        runtime = SimpleNamespace(config_path='unused', host=lambda: SimpleNamespace(get_plugin=lambda _name: (_ for _ in ()).throw(RuntimeError('load failed'))))
        try:
            admin_console.run_plugin_action(runtime, 'arsenal', 'product_save', params={'sku': 'blocked'})
            raise AssertionError('target-load failure must be unavailable')
        except admin_console.PluginActionUnavailableError:
            pass
    finally:
        admin_console.load_plugin_manifests = original_loader

    class FailedPlugin:
        def admin_schema(self):
            return {'actions': [{'key': 'inspect'}]}

        def admin_action(self, _action, _params):
            raise RuntimeError('domain failure')

    manifest = SimpleNamespace(name='weekly_legion_report', enabled=True)
    original_loader = admin_console.load_plugin_manifests
    try:
        admin_console.load_plugin_manifests = lambda _path: [manifest]
        runtime = SimpleNamespace(config_path='unused', host=lambda: SimpleNamespace(get_plugin=lambda _name: FailedPlugin()))
        try:
            admin_console.run_plugin_action(runtime, 'weekly_legion_report', 'inspect')
            raise AssertionError('plugin execution failure must be typed')
        except admin_console.PluginActionExecutionError:
            pass
    finally:
        admin_console.load_plugin_manifests = original_loader

    class BadSchemaPlugin:
        def admin_schema(self):
            raise RuntimeError('schema failure')

        def admin_action(self, _action, _params):
            raise AssertionError('action must not run after schema failure')

    manifest = SimpleNamespace(name='weekly_legion_report', enabled=True)
    original_loader = admin_console.load_plugin_manifests
    try:
        admin_console.load_plugin_manifests = lambda _path: [manifest]
        runtime = SimpleNamespace(config_path='unused', host=lambda: SimpleNamespace(get_plugin=lambda _name: BadSchemaPlugin()))
        try:
            admin_console.run_plugin_action(runtime, 'weekly_legion_report', 'inspect')
            raise AssertionError('schema failure must be typed')
        except admin_console.PluginActionExecutionError:
            pass
    finally:
        admin_console.load_plugin_manifests = original_loader

    from app import main
    from fastapi import HTTPException

    class RequestWithBody:
        client = SimpleNamespace(host='test')

        async def json(self):
            return {'params': {}}

    original_ensure = main.ensure_admin_request
    original_run = main.admin_run_plugin_action
    try:
        main.ensure_admin_request = lambda _request: None
        main.admin_run_plugin_action = lambda *_args, **_kwargs: (_ for _ in ()).throw(admin_console.PluginActionUnavailableError())
        try:
            asyncio.run(main.admin_plugin_action('arsenal', 'product_save', RequestWithBody()))
            raise AssertionError('unavailable plugin must map to 503')
        except HTTPException as exc:
            assert exc.status_code == 503 and exc.detail == 'plugin_unavailable'
        main.admin_run_plugin_action = lambda *_args, **_kwargs: (_ for _ in ()).throw(admin_console.PluginActionExecutionError())
        try:
            asyncio.run(main.admin_plugin_action('weekly_legion_report', 'inspect_weekly_report_state', RequestWithBody()))
            raise AssertionError('plugin execution failure must map to 502')
        except HTTPException as exc:
            assert exc.status_code == 502 and exc.detail == 'plugin_action_failed'
    finally:
        main.ensure_admin_request = original_ensure
        main.admin_run_plugin_action = original_run


def test_legacy_main_admin_routes_are_absent_and_ui_uses_plugin_actions() -> None:
    main_source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    for retired in (
        "/admin/api/arsenal/catalog",
        "/admin/api/arsenal/products",
        "/admin/api/weekly-report",
        '_arsenal_admin_catalog_decision',
        '_arsenal_admin_product_delete_decision',
        '_arsenal_admin_product_save_decision',
        '_weekly_legion_report_admin_status_decision',
    ):
        assert retired not in main_source
    ui_source = (ROOT / 'admin_ui' / 'app.js').read_text(encoding='utf-8')
    assert 'async function pluginAction(plugin,action,params={})' in ui_source
    assert 'resource.read_action' in ui_source
    assert 'resource.save_action' in ui_source
    assert 'resource.delete_action' in ui_source
    assert 'resource.endpoint' not in ui_source
    assert 'resource.save_endpoint' not in ui_source
    assert 'resource.delete_endpoint' not in ui_source


def main() -> None:
    test_plugin_owned_resource_actions()
    test_resource_schema_requires_declared_generic_actions()
    test_generic_actions_require_an_enabled_plugin_and_preserve_failure_classes()
    test_legacy_main_admin_routes_are_absent_and_ui_uses_plugin_actions()
    print('OK: generic plugin admin resources own former framework-specific admin routes')


if __name__ == '__main__':
    main()
