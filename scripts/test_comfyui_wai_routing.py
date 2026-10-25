#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import ast
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from plugins.weekly_legion_report import runtime as weekly
from qqa_core import PluginRuntime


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


def test_qqma_nsfw_skill_is_only_a_qqa_plugin_client() -> None:
    assert QQMA_SKILL_CLIENT.is_file()
    server = ThreadingHTTPServer(('127.0.0.1', 0), CaptureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        completed = subprocess.run(
            [
                sys.executable, str(QQMA_SKILL_CLIENT), '--provider', 'comfyui', '--url', f'http://127.0.0.1:{server.server_port}',
                'generate', '--model', 'wai-illustrious-v17', '--prompt', 'current scene', '--output', '/mnt/d/OpenClawWorkspaces/QQAgent/qq_agent_service/assets/nfsw_image',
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
        'output_dir': '/mnt/d/OpenClawWorkspaces/QQAgent/qq_agent_service/assets/nfsw_image',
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
    old_fresh = os.environ.get('QQAGENT_WEEKLY_GENERATE_FRESH_ALYX')
    try:
        with tempfile.TemporaryDirectory() as td:
            weekly.WEEKLY_ALYX_REFERENCE_IMAGE = Path(td) / 'missing-reference.png'
            weekly.WEEKLY_ALYX_FALLBACK_IMAGE = Path(td) / 'missing-fallback.png'
            weekly.configure_wai_service(fake)
            os.environ['QQAGENT_WEEKLY_GENERATE_FRESH_ALYX'] = '1'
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
            os.environ.pop('QQAGENT_WEEKLY_GENERATE_FRESH_ALYX', None)
        else:
            os.environ['QQAGENT_WEEKLY_GENERATE_FRESH_ALYX'] = old_fresh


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
    config = (ROOT / 'qq_agent_service/config/plugins.yaml').read_text(encoding='utf-8')
    assert 'comfyui-wai-generate:' in config
    assert 'operation: comfyui_wai.http_generate.v1' in config


def test_manifest_capability_dispatches_only_the_configured_comfyui_plugin() -> None:
    runtime = PluginRuntime(config_path=ROOT / 'qq_agent_service/config/plugins.yaml')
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


if __name__ == '__main__':
    test_qqma_nsfw_skill_is_only_a_qqa_plugin_client()
    test_weekly_generation_uses_plugin_service()
    test_internal_endpoint_uses_manifest_declared_plugin_capability()
    test_manifest_capability_dispatches_only_the_configured_comfyui_plugin()
    print('OK: QQMA and QQA WAI routing is plugin-owned')
