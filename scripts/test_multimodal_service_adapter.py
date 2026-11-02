#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from plugins.comfyui_wai.plugin import ComfyUIWAIService
from plugins.multimodal_companion.plugin import MultimodalCompanionPlugin
from alyx_plugin_sdk import PluginContext, PluginServices


IMAGE_BYTES = b'\x89PNG\r\n\x1aproduction-wai-plugin-test'


class ComfyHandler(BaseHTTPRequestHandler):
    workflows: list[dict] = []

    def log_message(self, _format, *_args):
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
        elif self.path.startswith('/history/'):
            prompt_id = self.path.rsplit('/', 1)[-1]
            self._json({prompt_id: {'outputs': {'7': {'images': [{'filename': 'result.png', 'subfolder': '', 'type': 'output'}]}}}})
        elif self.path.startswith('/view?'):
            self.send_response(200)
            self.send_header('Content-Type', 'image/png')
            self.send_header('Content-Length', str(len(IMAGE_BYTES)))
            self.end_headers()
            self.wfile.write(IMAGE_BYTES)
        else:
            self.send_error(404)

    def do_POST(self):
        assert self.path == '/prompt'
        size = int(self.headers.get('Content-Length') or 0)
        ComfyHandler.workflows.append(json.loads(self.rfile.read(size).decode('utf-8'))['prompt'])
        self._json({'prompt_id': f'prompt-{len(ComfyHandler.workflows)}'})


class TextService:
    def generate_text(self, **_kwargs):
        return 'text'


def main() -> None:
    server = ThreadingHTTPServer(('127.0.0.1', 0), ComfyHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            workflow = root / 'wai.json'
            workflow.write_text(json.dumps({
                '1': {'inputs': {'ckpt_name': '{{checkpoint}}'}},
                '2': {'inputs': {'text': '{{prompt}}'}},
                '3': {'inputs': {'text': '{{negative_prompt}}'}},
                '4': {'inputs': {'width': '{{width}}', 'height': '{{height}}'}},
                '5': {'inputs': {'seed': '{{seed}}', 'steps': '{{steps}}', 'cfg': '{{cfg}}'}},
                '7': {'inputs': {'filename_prefix': '{{filename_prefix}}'}},
            }), encoding='utf-8')
            config = {
                'base_url': f'http://127.0.0.1:{server.server_port}',
                'workflow_path': str(workflow),
                'allowed_output_roots': [str(root / 'out')],
                'profiles': {
                    'general': {'output_dir': str(root / 'out'), 'width': 768, 'height': 768, 'checkpoint': 'wai.safetensors', 'negative_prompt': 'safe'},
                    'alyx_sfw': {'output_dir': str(root / 'out'), 'identity_prompt': 'Alyx identity', 'positive_suffix': 'quality', 'negative_prompt': 'sfw-negative'},
                    'alyx_nsfw': {'output_dir': str(root / 'out'), 'identity_prompt': 'Alyx identity', 'negative_prompt': 'adult-negative'},
                },
                'poll_interval_seconds': 0.01,
            }
            wai = ComfyUIWAIService(config)
            assert wai.probe()['ready'] is True
            callers = [('multimodal_companion', 'general'), ('qqma_cutscene', 'alyx_sfw'), ('weekly_legion_report', 'alyx_sfw'), ('alyx_daily_welfare', 'alyx_sfw'), ('qqma_nsfw', 'alyx_nsfw')]
            for contract, profile in callers:
                request = {'contract': contract, 'profile': profile, 'prompt': f'{contract} scene', 'output_dir': str(root / 'out'), 'seed': 42}
                if contract == 'qqma_nsfw':
                    request['negative_prompt'] = 'adult-negative, scene-negative'
                result = wai.generate(request)
                assert result['contract'] == contract
                assert Path(result['media_path']).read_bytes() == IMAGE_BYTES
            assert len(ComfyHandler.workflows) == len(callers)
            assert ComfyHandler.workflows[0]['2']['inputs']['text'] == 'multimodal_companion scene'
            assert ComfyHandler.workflows[1]['2']['inputs']['text'] == 'Alyx identity, qqma_cutscene scene, quality'
            assert ComfyHandler.workflows[-1]['3']['inputs']['text'] == 'adult-negative, scene-negative'

            plugin = MultimodalCompanionPlugin(
                config={'scope': {'private_enabled': True}, 'commands': {'prefix': '多模态'}},
                services=PluginServices(multimodal=TextService(), service_lookup=lambda name: wai if name == 'comfyui_wai' else None),
            )
            reply = plugin.on_message(PluginContext(content='多模态 图片 星空', user_id='u1'))
            assert reply.payload['image_path']
            assert ComfyHandler.workflows[-1]['2']['inputs']['text'] == '星空'
            adapter_source = (Path(__file__).resolve().parents[1] / 'alyx_interaction_runtime/app/multimodal_service_adapter.py').read_text(encoding='utf-8')
            assert 'windows_speech' not in adapter_source
            assert 'synthesize_voice' not in adapter_source
        print('OK: WAI remains plugin-owned and the legacy voice adapter is retired')
    finally:
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    main()
