#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.adapters.snowluma_adapter import SnowlumaAdapter
from alyx_plugin_runtime import PluginHost
from alyx_plugin_runtime.plugin_host import ConfiguredPluginPublicAssetError
from alyx_plugin_sdk import PluginManifest


def _manifest(*, enabled: bool = True, roots: list[dict] | None = None) -> PluginManifest:
    return PluginManifest(
        name='weekly_legion_report',
        module='plugins.weekly_legion_report.plugin',
        enabled=enabled,
        public_asset_roots=roots if roots is not None else [{
            'name': 'weekly-reports',
            'root': 'assets/reports',
            'public_path': 'weekly_reports',
            'outbound': True,
        }],
    )


def test_public_assets_resolve_once_and_fail_closed() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        old_root = os.environ.get('ALYX_REPO_ROOT')
        os.environ['ALYX_REPO_ROOT'] = str(root)
        try:
            report_root = root / 'assets/reports'
            report_root.mkdir(parents=True)
            report = report_root / '2026-W18/final.png'
            report.parent.mkdir()
            report.write_bytes(b'png')
            host = PluginHost([_manifest()])
            assert host.resolve_configured_public_asset('weekly_reports', '2026-W18/final.png') == report.resolve()
            assert host.outbound_public_asset_url(str(report), 'http://host.docker.internal:18910') == 'http://host.docker.internal:18910/static/weekly_reports/2026-W18/final.png'
            for forbidden in ('../outside.png', '%2e%2e/outside.png', '/etc/passwd', '2026-W18\\final.png', '2026-W18/missing.png'):
                assert host.resolve_configured_public_asset('weekly_reports', forbidden) is None
            outside = root / 'outside.png'
            outside.write_bytes(b'outside')
            escape = report_root / 'escape.png'
            try:
                escape.symlink_to(outside)
            except OSError:
                pass
            else:
                assert host.resolve_configured_public_asset('weekly_reports', 'escape.png') is None
            assert host.outbound_public_asset_url(str(outside), 'http://host.docker.internal:18910') is None
            assert host.outbound_public_asset_url(str(report), 'file:///tmp') is None
            assert host.outbound_public_asset_url(str(report), 'http://host.docker.internal:18910/path') is None
        finally:
            if old_root is None:
                os.environ.pop('ALYX_REPO_ROOT', None)
            else:
                os.environ['ALYX_REPO_ROOT'] = old_root


def test_disabled_duplicate_and_overlapping_asset_roots_fail_closed() -> None:
    disabled = PluginHost([_manifest(enabled=False)])
    assert disabled.resolve_configured_public_asset('weekly_reports', 'nope.png') is None
    duplicate = _manifest(roots=[
        {'name': 'one', 'root': 'assets/one', 'public_path': 'one', 'outbound': True},
        {'name': 'two', 'root': 'assets/one/child', 'public_path': 'two', 'outbound': True},
    ])
    try:
        PluginHost([duplicate]).configured_public_asset_roots()
    except ConfiguredPluginPublicAssetError as exc:
        assert 'overlap' in str(exc)
    else:
        raise AssertionError('overlapping roots must fail closed')
    duplicate_name = _manifest(roots=[
        {'name': 'one', 'root': 'assets/one', 'public_path': 'same', 'outbound': True},
        {'name': 'two', 'root': 'assets/two', 'public_path': 'same', 'outbound': False},
    ])
    try:
        PluginHost([duplicate_name]).configured_public_asset_roots()
    except ConfiguredPluginPublicAssetError as exc:
        assert 'ambiguous' in str(exc)
    else:
        raise AssertionError('duplicate public path must fail closed')


def test_snowluma_adapter_uses_only_the_injected_registry() -> None:
    adapter = SnowlumaAdapter(
        {'snowluma': {'timeout_seconds': 10}},
        public_asset_url_resolver=lambda path, base: f'{base}/static/weekly_reports/final.png' if path == '/allowed/final.png' else None,
    )
    payload = adapter.to_snowluma_payload({
        'content_type': 'mixed',
        'content': {'text': 'done'},
        'conversation_ref': {'id': '123'},
        'media': {'image_path': '/allowed/final.png'},
    }, {'snowluma': {'message_scene': 'group'}})
    assert payload['message'][-1] == {'type': 'image', 'data': {'file': 'http://host.docker.internal:18910/static/weekly_reports/final.png'}}
    try:
        adapter.to_snowluma_payload({
            'content_type': 'image',
            'conversation_ref': {'id': '123'},
            'media': {'image_path': '/blocked.png'},
        }, {'snowluma': {'message_scene': 'group'}})
    except ValueError as exc:
        assert str(exc) == 'outbound_image_path_not_allowed'
    else:
        raise AssertionError('undeclared outbound local asset must be rejected')


def test_main_static_route_uses_the_same_runtime_registry() -> None:
    from app import main

    with tempfile.TemporaryDirectory() as temp_dir:
        report = Path(temp_dir) / 'final.png'
        report.write_bytes(b'png')
        original = main.plugin_runtime
        try:
            main.plugin_runtime = lambda: SimpleNamespace(
                resolve_configured_public_asset=lambda root, path: report if (root, path) == ('weekly_reports', 'final.png') else None,
            )
            response = asyncio.run(main.static_plugin_asset('weekly_reports', 'final.png'))
            assert Path(response.path) == report
            try:
                asyncio.run(main.static_plugin_asset('weekly_reports', '../outside.png'))
            except main.HTTPException as exc:
                assert exc.status_code == 404
            else:
                raise AssertionError('undeclared route asset must return 404')
        finally:
            main.plugin_runtime = original


def test_weekly_outbound_images_fail_closed_without_registry_authorization() -> None:
    from plugins.weekly_legion_report import runtime as weekly

    with tempfile.TemporaryDirectory() as temp_dir:
        report = Path(temp_dir) / 'final_report.png'
        report.write_bytes(b'png')
        original_bridge = weekly._FRAMEWORK_BRIDGE
        original_selector = weekly._select_final_report_image
        original_builder = weekly.build_image_segment
        try:
            weekly.configure_framework_bridge(SimpleNamespace(
                public_asset_url=lambda path: 'http://host.docker.internal:18910/static/weekly_reports/final_report.png' if path == str(report.resolve()) else '',
            ))
            assert weekly._image_send_ref(str(report)) == 'http://host.docker.internal:18910/static/weekly_reports/final_report.png'
            weekly.configure_framework_bridge(SimpleNamespace(public_asset_url=lambda _path: ''))
            assert weekly._image_send_ref(str(report)) == ''
            weekly._select_final_report_image = lambda *_args, **_kwargs: (str(report), [])
            weekly.build_image_segment = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('must not build denied image segment'))
            ok, reason = weekly._send_weekly_images('1', '2026-W18', '2', [str(report)])
            assert (ok, reason) == (False, 'public_asset_url_unavailable')
        finally:
            weekly.configure_framework_bridge(original_bridge)
            weekly._select_final_report_image = original_selector
            weekly.build_image_segment = original_builder


if __name__ == '__main__':
    test_public_assets_resolve_once_and_fail_closed()
    test_disabled_duplicate_and_overlapping_asset_roots_fail_closed()
    test_snowluma_adapter_uses_only_the_injected_registry()
    test_main_static_route_uses_the_same_runtime_registry()
    test_weekly_outbound_images_fail_closed_without_registry_authorization()
    print('OK: plugin public asset contract passed')
