#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import ast
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from plugins.comfyui_wai import plugin as comfyui_wai
from plugins.weekly_legion_report import runtime as weekly
from alyx_plugin_runtime import PluginRuntime


ROOT = Path(__file__).resolve().parents[1]
QQMA_SKILL_CLIENT = ROOT.parent / 'QQManagerAgent' / 'skills' / 'nsfw-image' / 'scripts' / 'generate_image.py'


class CaptureHandler(BaseHTTPRequestHandler):
    requests: list[dict] = []

    def log_message(self, _format, *_args):
        return None

    def do_POST(self):
        size = int(self.headers.get('Content-Length') or 0)
        CaptureHandler.requests.append(json.loads(self.rfile.read(size).decode('utf-8')))
        payload = json.dumps({'ok': True, 'contract': 'qqma_nsfw', 'profile': 'alyx_nsfw', 'prompt_id': 'qqma-1', 'media_path': '/tmp/qqma-wai.png'}).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def test_qqma_nsfw_skill_is_only_a_alyx_plugin_client() -> None:
    assert QQMA_SKILL_CLIENT.is_file()
    server = ThreadingHTTPServer(('127.0.0.1', 0), CaptureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        completed = subprocess.run(
            [
                sys.executable, str(QQMA_SKILL_CLIENT), '--provider', 'comfyui', '--url', f'http://127.0.0.1:{server.server_port}',
                'generate', '--model', 'wai-illustrious-v17', '--prompt', 'current scene', '--output', '/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/alyx_interaction_runtime/assets/nfsw_image',
                'alyx_identity=true', 'width=768', 'height=1024',
            ],
            check=False,
            capture_output=True,
            text=True,
        )
    finally:
        server.shutdown()
        server.server_close()
    assert completed.returncode == 0, completed.stderr
    assert 'Saved: /tmp/qqma-wai.png' in completed.stdout
    assert CaptureHandler.requests == [{
        'contract': 'qqma_nsfw',
        'profile': 'alyx_nsfw',
        'prompt': 'current scene',
        'negative_prompt': '',
        'output_dir': '/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/alyx_interaction_runtime/assets/nfsw_image',
        'timeout_seconds': 240,
        'width': 768,
        'height': 1024,
    }]


def test_weekly_generation_uses_plugin_service() -> None:
    class FakeWAI:
        def __init__(self) -> None:
            self.requests: list[dict] = []

        def generate(self, request: dict) -> dict:
            self.requests.append(dict(request))
            target = Path(request['output_dir']) / 'generated.png'
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b'png')
            return {'media_path': str(target), 'prompt_id': 'weekly-1'}

    fake = FakeWAI()
    old_reference = weekly.WEEKLY_ALYX_REFERENCE_IMAGE
    old_fallback = weekly.WEEKLY_ALYX_FALLBACK_IMAGE
    old_service = weekly._WAI_SERVICE
    old_fresh = os.environ.get('ALYX_WEEKLY_GENERATE_FRESH_ALYX')
    try:
        with tempfile.TemporaryDirectory() as td:
            weekly.WEEKLY_ALYX_REFERENCE_IMAGE = Path(td) / 'missing-reference.png'
            weekly.WEEKLY_ALYX_FALLBACK_IMAGE = Path(td) / 'missing-fallback.png'
            weekly.configure_wai_service(fake)
            os.environ['ALYX_WEEKLY_GENERATE_FRESH_ALYX'] = '1'
            media = weekly._generate_weekly_alyx_illustration('2026-W41', '1072756612', {'prompt': 'sunset briefing'})
            assert Path(media).is_file()
            assert fake.requests[0]['contract'] == 'weekly_legion_report'
            assert fake.requests[0]['profile'] == 'alyx_sfw'
            assert fake.requests[0]['filename_prefix'] == 'alyx_weekly'
    finally:
        weekly.WEEKLY_ALYX_REFERENCE_IMAGE = old_reference
        weekly.WEEKLY_ALYX_FALLBACK_IMAGE = old_fallback
        weekly.configure_wai_service(old_service)
        if old_fresh is None:
            os.environ.pop('ALYX_WEEKLY_GENERATE_FRESH_ALYX', None)
        else:
            os.environ['ALYX_WEEKLY_GENERATE_FRESH_ALYX'] = old_fresh


def test_internal_endpoint_uses_manifest_declared_plugin_capability() -> None:
    tree = ast.parse((ROOT / 'app' / 'main.py').read_text(encoding='utf-8'))
    function = next(node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef) and node.name == 'internal_plugin_capability')
    calls = [node for node in ast.walk(function) if isinstance(node, ast.Call)]
    assert any(
        isinstance(call.func, ast.Attribute)
        and call.func.attr == 'dispatch_configured_http_capability_legacy'
        for call in calls
    )
    assert not any(isinstance(call.func, ast.Attribute) and call.func.attr == 'generate' for call in calls)
    source = (ROOT / 'app' / 'main.py').read_text(encoding='utf-8')
    assert 'def internal_comfyui_wai_generate' not in source
    assert 'from plugins.comfyui_wai.plugin import ComfyUIWAIError' not in source
    config = (ROOT / 'alyx_interaction_runtime/config/plugins.yaml').read_text(encoding='utf-8')
    assert 'comfyui-wai-generate:' in config
    assert 'operation: comfyui_wai.http_generate.v1' in config


def test_manifest_capability_dispatches_only_the_configured_comfyui_plugin() -> None:
    runtime = PluginRuntime(config_path=ROOT / 'alyx_interaction_runtime/config/plugins.yaml')
    try:
        host = runtime.host()
        plugin = host.get_plugin('comfyui_wai')
        assert plugin is not None
        plugin.service.generate = lambda request: {'ok': True, 'contract': request['contract'], 'media_path': '/tmp/comfy.png'}
        routed = runtime.dispatch_configured_http_capability_legacy('comfyui-wai-generate', {'contract': 'test', 'prompt': 'scene'})
        assert isinstance(routed, dict) and routed['decision'] == {
            'outcome': 'http_success',
            'status': 200,
            'body': {'ok': True, 'contract': 'test', 'media_path': '/tmp/comfy.png'},
        }
        assert [loaded.name for loaded in host.plugins] == ['comfyui_wai']
    finally:
        runtime.reset()


def test_comfyui_generation_retries_view_until_output_is_readable() -> None:
    original_json_request = comfyui_wai._json_request
    original_build_opener = comfyui_wai.urllib.request.build_opener
    request_counts = {'prompt': 0, 'history': 0}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, _exc_type, _exc, _traceback):
            return False

        def read(self) -> bytes:
            return b'png-bytes'

    class DelayedViewOpener:
        attempts = 0

        def open(self, request, timeout):
            DelayedViewOpener.attempts += 1
            assert request.full_url.endswith('/view?filename=delayed.png&subfolder=&type=output')
            assert timeout > 0
            if DelayedViewOpener.attempts == 1:
                raise urllib.error.HTTPError(request.full_url, 404, 'not ready', None, None)
            return Response()

    def fake_json_request(url, payload, timeout_seconds):
        if url.endswith('/prompt'):
            request_counts['prompt'] += 1
            assert isinstance(payload, dict) and isinstance(payload.get('prompt'), dict)
            return {'prompt_id': 'prompt-1'}
        if url.endswith('/history/prompt-1'):
            request_counts['history'] += 1
            return {'prompt-1': {'outputs': {'7': {'images': [{'filename': 'delayed.png', 'subfolder': '', 'type': 'output'}]}}}}
        raise AssertionError(f'unexpected_url:{url}')

    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            workflow = root / 'workflow.json'
            workflow.write_text('{}', encoding='utf-8')
            output = root / 'output'
            service = comfyui_wai.ComfyUIWAIService({
                'base_url': 'http://comfy.invalid',
                'workflow_path': str(workflow),
                'checkpoint': 'wai.safetensors',
                'allowed_output_roots': [str(output)],
                'download_timeout_seconds': 1,
                'poll_interval_seconds': 0.001,
                'profiles': {'general': {'output_dir': str(output), 'filename_prefix': 'retry'}},
            })
            comfyui_wai._json_request = fake_json_request
            comfyui_wai.urllib.request.build_opener = lambda *_args, **_kwargs: DelayedViewOpener()
            result = service.generate({'contract': 'test', 'prompt': 'scene'})
            target = Path(result['media_path'])
            assert DelayedViewOpener.attempts == 2
            assert request_counts == {'prompt': 1, 'history': 1}
            assert target.is_file() and target.read_bytes() == b'png-bytes'
    finally:
        comfyui_wai._json_request = original_json_request
        comfyui_wai.urllib.request.build_opener = original_build_opener


def test_comfyui_generation_retries_only_delayed_view_not_other_http_errors() -> None:
    original_json_request = comfyui_wai._json_request
    original_build_opener = comfyui_wai.urllib.request.build_opener

    def fake_json_request(url, _payload, _timeout_seconds):
        if url.endswith('/prompt'):
            return {'prompt_id': 'prompt-1'}
        if url.endswith('/history/prompt-1'):
            return {'prompt-1': {'outputs': {'7': {'images': [{'filename': 'delayed.png', 'subfolder': '', 'type': 'output'}]}}}}
        raise AssertionError(f'unexpected_url:{url}')

    def run_failure(status: int, download_timeout_seconds: float) -> int:
        class AlwaysFailingViewOpener:
            attempts = 0

            def open(self, request, timeout):
                AlwaysFailingViewOpener.attempts += 1
                raise urllib.error.HTTPError(request.full_url, status, 'failed', None, None)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            workflow = root / 'workflow.json'
            workflow.write_text('{}', encoding='utf-8')
            output = root / 'output'
            service = comfyui_wai.ComfyUIWAIService({
                'base_url': 'http://comfy.invalid',
                'workflow_path': str(workflow),
                'checkpoint': 'wai.safetensors',
                'allowed_output_roots': [str(output)],
                'download_timeout_seconds': download_timeout_seconds,
                'poll_interval_seconds': 0.001,
                'profiles': {'general': {'output_dir': str(output), 'filename_prefix': 'retry'}},
            })
            comfyui_wai.urllib.request.build_opener = lambda *_args, **_kwargs: AlwaysFailingViewOpener()
            try:
                service.generate({'contract': 'test', 'prompt': 'scene'})
                raise AssertionError('view failure must propagate')
            except comfyui_wai.ComfyUIWAIError as exc:
                assert str(exc) == 'comfyui_download_failed:HTTPError'
            assert not list(output.glob('*'))
            return AlwaysFailingViewOpener.attempts

    try:
        comfyui_wai._json_request = fake_json_request
        assert run_failure(403, 1) == 1
        assert run_failure(404, 0.11) > 1
    finally:
        comfyui_wai._json_request = original_json_request
        comfyui_wai.urllib.request.build_opener = original_build_opener


def test_comfyui_generation_does_not_sleep_past_download_deadline() -> None:
    original_json_request = comfyui_wai._json_request
    original_build_opener = comfyui_wai.urllib.request.build_opener
    original_monotonic = comfyui_wai.time.monotonic
    original_sleep = comfyui_wai.time.sleep
    clock = {'now': 0.0}
    sleeps: list[float] = []

    class SlowNotReadyViewOpener:
        attempts = 0

        def open(self, request, timeout):
            SlowNotReadyViewOpener.attempts += 1
            clock['now'] += 0.095
            raise urllib.error.HTTPError(request.full_url, 404, 'not ready', None, None)

    def fake_json_request(url, _payload, _timeout_seconds):
        if url.endswith('/prompt'):
            return {'prompt_id': 'prompt-1'}
        if url.endswith('/history/prompt-1'):
            return {'prompt-1': {'outputs': {'7': {'images': [{'filename': 'delayed.png', 'subfolder': '', 'type': 'output'}]}}}}
        raise AssertionError(f'unexpected_url:{url}')

    def fake_monotonic():
        return clock['now']

    def fake_sleep(seconds):
        sleeps.append(seconds)
        clock['now'] += seconds

    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            workflow = root / 'workflow.json'
            workflow.write_text('{}', encoding='utf-8')
            output = root / 'output'
            service = comfyui_wai.ComfyUIWAIService({
                'base_url': 'http://comfy.invalid',
                'workflow_path': str(workflow),
                'checkpoint': 'wai.safetensors',
                'allowed_output_roots': [str(output)],
                'download_timeout_seconds': 0.1,
                'poll_interval_seconds': 1,
                'profiles': {'general': {'output_dir': str(output), 'filename_prefix': 'retry'}},
            })
            comfyui_wai._json_request = fake_json_request
            comfyui_wai.urllib.request.build_opener = lambda *_args, **_kwargs: SlowNotReadyViewOpener()
            comfyui_wai.time.monotonic = fake_monotonic
            comfyui_wai.time.sleep = fake_sleep
            try:
                service.generate({'contract': 'test', 'prompt': 'scene'})
                raise AssertionError('delayed output must not outlive the download deadline')
            except comfyui_wai.ComfyUIWAIError as exc:
                assert str(exc) == 'comfyui_download_failed:HTTPError'
            assert SlowNotReadyViewOpener.attempts == 1
            assert len(sleeps) == 1 and 0 < sleeps[0] <= 0.005001
            assert 0.1 <= clock['now'] <= 0.100001
            assert not list(output.glob('*'))
    finally:
        comfyui_wai._json_request = original_json_request
        comfyui_wai.urllib.request.build_opener = original_build_opener
        comfyui_wai.time.monotonic = original_monotonic
        comfyui_wai.time.sleep = original_sleep


def test_comfyui_generation_caps_final_view_request_to_remaining_deadline() -> None:
    original_json_request = comfyui_wai._json_request
    original_build_opener = comfyui_wai.urllib.request.build_opener
    original_monotonic = comfyui_wai.time.monotonic
    original_sleep = comfyui_wai.time.sleep
    clock = {'now': 0.0}
    sleeps: list[float] = []

    class DelayedRetryViewOpener:
        attempts = 0
        timeouts: list[float] = []

        def open(self, request, timeout):
            DelayedRetryViewOpener.attempts += 1
            DelayedRetryViewOpener.timeouts.append(timeout)
            if DelayedRetryViewOpener.attempts == 2:
                clock['now'] += 0.02
            raise urllib.error.HTTPError(request.full_url, 404, 'not ready', None, None)

    def fake_json_request(url, _payload, _timeout_seconds):
        if url.endswith('/prompt'):
            return {'prompt_id': 'prompt-1'}
        if url.endswith('/history/prompt-1'):
            return {'prompt-1': {'outputs': {'7': {'images': [{'filename': 'delayed.png', 'subfolder': '', 'type': 'output'}]}}}}
        raise AssertionError(f'unexpected_url:{url}')

    def fake_monotonic():
        return clock['now']

    def fake_sleep(seconds):
        sleeps.append(seconds)
        clock['now'] += seconds

    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            workflow = root / 'workflow.json'
            workflow.write_text('{}', encoding='utf-8')
            output = root / 'output'
            service = comfyui_wai.ComfyUIWAIService({
                'base_url': 'http://comfy.invalid',
                'workflow_path': str(workflow),
                'checkpoint': 'wai.safetensors',
                'allowed_output_roots': [str(output)],
                'download_timeout_seconds': 0.1,
                'poll_interval_seconds': 0.09,
                'profiles': {'general': {'output_dir': str(output), 'filename_prefix': 'retry'}},
            })
            comfyui_wai._json_request = fake_json_request
            comfyui_wai.urllib.request.build_opener = lambda *_args, **_kwargs: DelayedRetryViewOpener()
            comfyui_wai.time.monotonic = fake_monotonic
            comfyui_wai.time.sleep = fake_sleep
            try:
                service.generate({'contract': 'test', 'prompt': 'scene'})
                raise AssertionError('delayed output must not outlive the download deadline')
            except comfyui_wai.ComfyUIWAIError as exc:
                assert str(exc) == 'comfyui_download_failed:HTTPError'
            assert DelayedRetryViewOpener.attempts == 2
            assert sleeps == [0.09]
            assert DelayedRetryViewOpener.timeouts[1] <= 0.010001
            assert 0.11 <= clock['now'] <= 0.110001
            assert not list(output.glob('*'))
    finally:
        comfyui_wai._json_request = original_json_request
        comfyui_wai.urllib.request.build_opener = original_build_opener
        comfyui_wai.time.monotonic = original_monotonic
        comfyui_wai.time.sleep = original_sleep


if __name__ == '__main__':
    test_qqma_nsfw_skill_is_only_a_alyx_plugin_client()
    test_weekly_generation_uses_plugin_service()
    test_internal_endpoint_uses_manifest_declared_plugin_capability()
    test_manifest_capability_dispatches_only_the_configured_comfyui_plugin()
    test_comfyui_generation_retries_view_until_output_is_readable()
    test_comfyui_generation_retries_only_delayed_view_not_other_http_errors()
    test_comfyui_generation_does_not_sleep_past_download_deadline()
    test_comfyui_generation_caps_final_view_request_to_remaining_deadline()
    print('OK: QQMA and AIR WAI routing is plugin-owned')
