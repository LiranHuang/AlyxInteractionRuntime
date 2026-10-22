#!/usr/bin/env python3
from __future__ import annotations

import ast
import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

from plugins.acestep_singing.plugin import AceStepSingingError, AceStepSingingService

ROOT = Path(__file__).resolve().parents[1]
WAV = b'RIFF' + (b'\x00' * 4092)


class Handler(BaseHTTPRequestHandler):
    submitted: list[dict] = []
    result_file = ''

    def log_message(self, _format, *_args):
        return None

    def _json(self, value):
        body = json.dumps(value).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == '/health':
            self._json({'data': {'status': 'ok', 'models_initialized': True, 'loaded_model': 'acestep-v15-turbo', 'loaded_lm_model': 'acestep-5Hz-lm-0.6B'}, 'code': 200})
        elif self.path.startswith('/v1/audio?'):
            self.send_response(200)
            self.send_header('Content-Type', 'audio/wav')
            self.send_header('Content-Length', str(len(WAV)))
            self.end_headers()
            self.wfile.write(WAV)
        else:
            self.send_error(404)

    def do_POST(self):
        size = int(self.headers.get('Content-Length') or 0)
        body = json.loads(self.rfile.read(size).decode())
        if self.path == '/release_task':
            Handler.submitted.append(body)
            self._json({'data': {'task_id': 'task-1', 'status': 'queued'}, 'code': 200})
        elif self.path == '/query_result':
            assert body == {'task_id_list': ['task-1']}
            result = json.dumps([{'file': f'/v1/audio?path={Handler.result_file}'}])
            self._json({'data': [{'task_id': 'task-1', 'status': 1, 'result': result}], 'code': 200})
        else:
            self.send_error(404)


def test_service_enforces_bounded_contract_and_downloads_one_wav() -> None:
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory() as td:
            source_root = Path(td) / 'api_audio'
            source_root.mkdir()
            source = source_root / 'result.wav'
            source.write_bytes(WAV)
            Handler.result_file = str(source)
            service = AceStepSingingService({
                'base_url': f'http://127.0.0.1:{server.server_port}',
                'output_dir': td,
                'allowed_output_roots': [td],
                'api_audio_temp_root': str(source_root),
                'poll_interval_seconds': 0.01,
            })
            assert service.probe()['ready'] is True
            result = service.generate({
                'contract': 'qqma_alyx_singing',
                'lyrics': '[Verse]\n月光落下来',
                'style': 'Chinese dream pop, female vocal',
                'duration_seconds': 20,
                'language': 'zh',
                'seed': 42,
            })
            target = Path(result['audio_path'])
            assert target.read_bytes() == WAV
            assert not source.exists()
            sent = Handler.submitted[-1]
            assert sent['thinking'] is False
            assert sent['bpm'] == 78
            assert sent['key_scale'] == 'C major'
            assert sent['time_signature'] == '4/4'
            assert sent['batch_size'] == 1
            assert sent['audio_format'] == 'wav'
            assert sent['task_type'] == 'text2music'
            assert sent['inference_steps'] == 12
            assert sent['guidance_scale'] == 1.0
            assert sent['dcw_enabled'] is False
            assert sent['audio_cover_strength'] == 0.0
            assert sent['cover_noise_strength'] == 0.0
            assert sent['model'] == 'acestep-v15-turbo'
            assert sent['lm_model_path'] == 'acestep-5Hz-lm-0.6B'
            assert sent['lm_backend'] == 'pt'
            assert sent['use_random_seed'] is False
            assert sent['seed'] == 42
    finally:
        server.shutdown()
        server.server_close()


def test_service_rejects_unbounded_or_ambiguous_requests() -> None:
    service = AceStepSingingService()
    cases = [
        ({}, 'acestep_request_contract_unsupported'),
        ({'contract': 'wrong'}, 'acestep_request_contract_unsupported'),
        ({'contract': 'qqma_alyx_singing', 'lyrics': 'x', 'style': 'y', 'duration_seconds': 46}, 'acestep_request_duration_invalid'),
        ({'contract': 'qqma_alyx_singing', 'lyrics': 'x', 'style': 'y', 'duration_seconds': 20, 'batch_size': 2}, 'acestep_request_field_unsupported:batch_size'),
    ]
    for request, expected in cases:
        try:
            service.generate(request)
            raise AssertionError('request should be rejected')
        except AceStepSingingError as exc:
            assert str(exc) == expected


def test_lazy_init_endpoint_is_ready_before_models_initialize() -> None:
    service = AceStepSingingService({
        'runtime_startup_timeout_seconds': 0.1,
        'runtime_probe_interval_seconds': 0.01,
    })
    service.probe = lambda: {'ready': False, 'endpoint_ready': True}  # type: ignore[method-assign]
    service._wait_for_ace_endpoint()


def test_managed_runtime_switches_gpu_owners_and_restores_cosyvoice() -> None:
    class ManagedService(AceStepSingingService):
        def __init__(self) -> None:
            super().__init__({'manage_gpu_services': True})
            self.active = {
                'qqagent-acestep.service': False,
                'qqagent-cosyvoice.service': True,
                'qqagent-comfyui.service': True,
            }
            self.actions: list[tuple[str, str]] = []

        def _service_active(self, service: str) -> bool:
            return self.active[service]

        def _systemctl(self, action: str, service: str, *, check: bool = True):
            self.actions.append((action, service))
            if action == 'start':
                self.active[service] = True
            elif action == 'stop':
                self.active[service] = False
            return None

        def _wait_for_ace_endpoint(self) -> None:
            assert self.active['qqagent-acestep.service'] is True
            assert self.active['qqagent-cosyvoice.service'] is False
            assert self.active['qqagent-comfyui.service'] is False

        def _wait_for_cosy_ready(self) -> None:
            assert self.active['qqagent-cosyvoice.service'] is True
            assert self.active['qqagent-comfyui.service'] is False
            self.actions.append(('ready', 'qqagent-cosyvoice.service'))

        def _wait_for_comfy_ready(self) -> None:
            assert self.active['qqagent-cosyvoice.service'] is True
            assert self.active['qqagent-comfyui.service'] is True
            self.actions.append(('ready', 'qqagent-comfyui.service'))

    service = ManagedService()
    started_ace, restore_cosy, restore_comfy = service._prepare_runtime()
    assert (started_ace, restore_cosy, restore_comfy) == (True, True, True)
    assert service.actions == [
        ('stop', 'qqagent-cosyvoice.service'),
        ('stop', 'qqagent-comfyui.service'),
        ('start', 'qqagent-acestep.service'),
    ]
    service._restore_runtime(started_ace, restore_cosy, restore_comfy)
    assert service.actions[-5:] == [
        ('stop', 'qqagent-acestep.service'),
        ('start', 'qqagent-cosyvoice.service'),
        ('ready', 'qqagent-cosyvoice.service'),
        ('start', 'qqagent-comfyui.service'),
        ('ready', 'qqagent-comfyui.service'),
    ]
    assert service.active == {
        'qqagent-acestep.service': False,
        'qqagent-cosyvoice.service': True,
        'qqagent-comfyui.service': True,
    }


def test_one_plugin_and_one_internal_route_owner() -> None:
    config = yaml.safe_load((ROOT / 'qq_agent_service/config/plugins.yaml').read_text())
    owners = [item for item in config['plugins'] if item.get('name') == 'acestep_singing']
    assert len(owners) == 1
    assert owners[0]['config']['lm_backend'] == 'pt'
    assert owners[0]['config']['inference_steps'] == 12
    assert owners[0]['config']['thinking'] is False
    assert owners[0]['config']['bpm'] == 78
    assert owners[0]['config']['key_scale'] == 'C major'
    assert owners[0]['config']['time_signature'] == '4/4'
    assert owners[0]['config']['dcw_enabled'] is False
    assert owners[0]['config']['audio_cover_strength'] == 0.0
    assert owners[0]['config']['max_duration_seconds'] == 45
    assert owners[0]['config']['manage_gpu_services'] is True
    assert owners[0]['config']['acestep_systemd_service'] == 'qqagent-acestep.service'
    assert owners[0]['config']['cosyvoice_systemd_service'] == 'qqagent-cosyvoice.service'
    assert owners[0]['config']['comfyui_systemd_service'] == 'qqagent-comfyui.service'
    assert owners[0]['config']['runtime_restore_timeout_seconds'] == 600
    assert owners[0]['config']['cosyvoice_ready_url'] == 'http://127.0.0.1:50000/openapi.json'
    assert owners[0]['config']['comfyui_ready_url'] == 'http://127.0.0.1:8188/system_stats'
    assert owners[0]['config']['api_audio_temp_root'].endswith('/repo/.cache/acestep/tmp/api_audio')
    source = (ROOT / 'app/main.py').read_text()
    tree = ast.parse(source)
    routes = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == 'internal_singing_generate'
    ]
    assert len(routes) == 1
    assert source.count("_plugin_route_service('acestep_singing')") == 1


def test_model_units_use_d_drive_payload_and_wsl_venvs() -> None:
    cosy = (ROOT / 'deploy/systemd/qqagent-cosyvoice.service').read_text()
    ace = (ROOT / 'deploy/systemd/qqagent-acestep.service').read_text()
    assert '/mnt/d/OpenClawWorkspaces/QQAgent/qq_agent_service/state/models/cosyvoice/model' in cosy
    assert '--model-dir %h/.local/share/qqagent/cosyvoice/model' not in cosy
    assert '%h/.local/share/qqagent/cosyvoice/venv/bin/python' in cosy
    assert '/mnt/d/OpenClawWorkspaces/QQAgent/qq_agent_service/state/models/acestep/checkpoints' in ace
    assert 'ConditionPathIsSymbolicLink=/mnt/d/OpenClawWorkspaces/QQAgent/qq_agent_service/state/models/acestep/repo/checkpoints' in ace
    assert 'repo/checkpoints/acestep-v15-turbo/model.safetensors' in ace
    assert '%h/.venvs/acestep-1.5/bin/python' in ace
    assert '/scripts/acestep_api_server.py' in ace
    wrapper = (ROOT / 'scripts/acestep_api_server.py').read_text()
    assert "UNUSED_BUNDLED_LM = 'acestep-5Hz-lm-1.7B'" in wrapper
    assert 'model_downloader.MAIN_MODEL_COMPONENTS[:]' in wrapper
    assert 'configure_request_parsing()' in wrapper
    assert "request.dcw_enabled = parser.bool('dcw_enabled')" in wrapper
    assert 'Conflicts=qqagent-cosyvoice.service qqagent-comfyui.service' in ace
    assert 'ACESTEP_BATCH_SIZE=1' in ace
    assert 'ACESTEP_OFFLOAD_TO_CPU=true' in ace
