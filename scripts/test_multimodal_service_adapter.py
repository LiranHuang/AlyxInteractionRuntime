from __future__ import annotations

import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

from plugins.multimodal_companion.plugin import MultimodalCompanionPlugin
from qqa_plugin_sdk import PluginServices
from qq_agent_service.app.multimodal_service_adapter import (
    ProductionMultimodalService,
    build_multimodal_service,
)


IMAGE_BYTES = b'\x89PNG\r\n\x1a\nproduction-adapter-test'


class ComfyHandler(BaseHTTPRequestHandler):
    workflow = {}

    def log_message(self, format, *args):
        return None

    def _json(self, value):
        payload = json.dumps(value).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == '/system_stats':
            self._json({'system': {'status': 'ok'}})
            return
        if self.path == '/history/prompt-1':
            self._json({'prompt-1': {'outputs': {'9': {'images': [
                {'filename': 'result.png', 'subfolder': '', 'type': 'output'},
            ]}}}})
            return
        if self.path.startswith('/view?'):
            self.send_response(200)
            self.send_header('Content-Type', 'image/png')
            self.send_header('Content-Length', str(len(IMAGE_BYTES)))
            self.end_headers()
            self.wfile.write(IMAGE_BYTES)
            return
        self.send_error(404)

    def do_POST(self):
        assert self.path == '/prompt'
        size = int(self.headers.get('Content-Length') or 0)
        payload = json.loads(self.rfile.read(size).decode('utf-8'))
        ComfyHandler.workflow = payload['prompt']
        self._json({'prompt_id': 'prompt-1'})


def main() -> None:
    server = ThreadingHTTPServer(('127.0.0.1', 0), ComfyHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workflow = root / 'workflow.json'
            workflow.write_text(json.dumps({
                '6': {'inputs': {'text': '{{prompt}}'}, 'class_type': 'CLIPTextEncode'},
            }), encoding='utf-8')
            provider_config = {
                'enabled': True,
                'output_dir': str(root / 'output'),
                'text': {'provider': 'qqa_persistent'},
                'image': {
                    'provider': 'comfyui',
                    'base_url': f'http://127.0.0.1:{server.server_port}',
                    'workflow_path': str(workflow),
                    'prompt_token': '{{prompt}}',
                    'probe_timeout_seconds': 1,
                    'request_timeout_seconds': 1,
                    'download_timeout_seconds': 1,
                    'timeout_seconds': 2,
                    'poll_interval_seconds': 0.01,
                },
                'voice': {'provider': 'windows_speech'},
            }
            service = ProductionMultimodalService(provider_config)
            assert service.status()['activation_ready'] is False
            probe = service.probe()
            assert probe['image']['ready'] is True
            assert probe['voice']['ready'] is True
            assert probe['activation_ready'] is True
            image = Path(service.generate_image(prompt='中文星空', context={}, memory={}))
            assert image.read_bytes() == IMAGE_BYTES
            assert ComfyHandler.workflow['6']['inputs']['text'] == '中文星空'

            config_path = root / 'plugins.yaml'
            config_path.write_text(yaml.safe_dump({'plugins': [{
                'name': 'multimodal_companion',
                'config': {'providers': provider_config},
            }]}), encoding='utf-8')
            built = build_multimodal_service(config_path)
            assert isinstance(built, ProductionMultimodalService)
            plugin = MultimodalCompanionPlugin(services=PluginServices(multimodal=built))
            assert plugin.admin_schema()['status']['activation_ready'] is False
            assert plugin.admin_action('probe_services')['activation_ready'] is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    print('PASS: production multimodal provider probe, ComfyUI workflow, image download, and activation gate')


if __name__ == '__main__':
    main()
