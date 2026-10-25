#!/usr/bin/env python3
from __future__ import annotations

import ast
import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

from plugins.acestep_singing.plugin import AceStepSingingError, AceStepSingingPlugin, AceStepSingingService
from qqa_core import PluginRuntime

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
            reference_path = str(body.get('reference_audio_path') or '')
            if reference_path:
                staged = Path(reference_path)
                assert Path(tempfile.gettempdir()).resolve() in staged.resolve().parents
                assert staged.read_bytes() == WAV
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
            reference_root = Path(td) / 'references'
            reference_root.mkdir()
            reference = reference_root / 'voice.wav'
            reference.write_bytes(WAV)
            Handler.result_file = str(source)
            service = AceStepSingingService({
                'base_url': f'http://127.0.0.1:{server.server_port}',
                'output_dir': td,
                'allowed_output_roots': [td],
                'allowed_reference_audio_roots': [str(reference_root)],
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
                'reference_audio_path': str(reference),
            })
            target = Path(result['audio_path'])
            assert target.read_bytes() == WAV
            assert result['reference_audio_used'] is True
            assert not source.exists()
            sent = Handler.submitted[-1]
            assert sent['thinking'] is True
            assert sent['batch_size'] == 1
            assert sent['audio_format'] == 'wav'
            assert sent['task_type'] == 'text2music'
            assert sent['inference_steps'] == 8
            for nonstandard_override in (
                'bpm', 'key_scale', 'time_signature', 'guidance_scale',
                'dcw_enabled', 'audio_cover_strength', 'cover_noise_strength',
            ):
                assert nonstandard_override not in sent
            assert sent['model'] == 'acestep-v15-turbo'
            assert sent['lm_model_path'] == 'acestep-5Hz-lm-0.6B'
            assert sent['lm_backend'] == 'pt'
            assert sent['use_random_seed'] is False
            assert sent['seed'] == 42
            staged_reference = Path(sent['reference_audio_path'])
            assert staged_reference.name.startswith('qqa_acestep_reference_')
            assert staged_reference.suffix == '.wav'
            assert not staged_reference.exists()
            assert reference.read_bytes() == WAV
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


def test_reference_audio_is_optional_and_path_bounded() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / 'references'
        root.mkdir()
        service = AceStepSingingService({
            'allowed_reference_audio_roots': [str(root)],
            'max_reference_audio_bytes': len(WAV),
        })
        assert service._reference_audio_path(None) is None
        valid = root / 'voice.wav'
        valid.write_bytes(WAV)
        assert service._reference_audio_path(str(valid)) == valid.resolve()
        outside = Path(td) / 'outside.wav'
        outside.write_bytes(WAV)
        escaped_link = root / 'escaped.wav'
        escaped_link.symlink_to(outside)
        unsupported = root / 'voice.txt'
        unsupported.write_bytes(WAV)
        empty = root / 'empty.wav'
        empty.write_bytes(b'')
        too_large = root / 'large.wav'
        too_large.write_bytes(WAV + b'x')
        invalid_cases = [
            (outside, 'acestep_reference_audio_path_not_allowed'),
            (escaped_link, 'acestep_reference_audio_path_not_allowed'),
            (unsupported, 'acestep_reference_audio_format_unsupported'),
            (root / 'missing.wav', 'acestep_reference_audio_missing'),
            (empty, 'acestep_reference_audio_empty'),
            (too_large, 'acestep_reference_audio_too_large'),
        ]
        for path, expected in invalid_cases:
            try:
                service._reference_audio_path(str(path))
                raise AssertionError('reference audio path should be rejected')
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


def test_one_plugin_and_one_manifest_declared_http_capability_owner() -> None:
    config = yaml.safe_load((ROOT / 'qq_agent_service/config/plugins.yaml').read_text())
    owners = [item for item in config['plugins'] if item.get('name') == 'acestep_singing']
    assert len(owners) == 1
    assert owners[0]['config']['lm_backend'] == 'pt'
    assert owners[0]['config']['inference_steps'] == 8
    assert owners[0]['config']['thinking'] is True
    for nonstandard_override in (
        'bpm', 'key_scale', 'time_signature', 'dcw_enabled', 'audio_cover_strength',
    ):
        assert nonstandard_override not in owners[0]['config']
    assert owners[0]['config']['max_duration_seconds'] == 45
    assert owners[0]['config']['manage_gpu_services'] is True
    assert owners[0]['config']['acestep_systemd_service'] == 'qqagent-acestep.service'
    assert owners[0]['config']['cosyvoice_systemd_service'] == 'qqagent-cosyvoice.service'
    assert owners[0]['config']['comfyui_systemd_service'] == 'qqagent-comfyui.service'
    assert owners[0]['config']['runtime_restore_timeout_seconds'] == 600
    assert owners[0]['config']['cosyvoice_ready_url'] == 'http://127.0.0.1:50000/openapi.json'
    assert owners[0]['config']['comfyui_ready_url'] == 'http://127.0.0.1:8188/system_stats'
    assert owners[0]['config']['api_audio_temp_root'].endswith('/repo/.cache/acestep/tmp/api_audio')
    assert owners[0]['config']['max_reference_audio_bytes'] == 104857600
    assert owners[0]['config']['allowed_reference_audio_roots'] == [
        'qq_agent_service/state/plugins/acestep_singing/references',
        'qq_agent_service/state/plugins/cosyvoice_tts',
    ]
    assert owners[0]['config']['internal_http_capabilities'] == {
        'singing-generate': {'operation': 'acestep_singing.http_generate.v1'},
    }
    manifest_config = yaml.safe_load((ROOT / 'plugins/acestep_singing/plugin.yaml').read_text())['config']
    assert manifest_config['max_reference_audio_bytes'] == owners[0]['config']['max_reference_audio_bytes']
    assert manifest_config['allowed_reference_audio_roots'] == owners[0]['config']['allowed_reference_audio_roots']
    source = (ROOT / 'app/main.py').read_text()
    tree = ast.parse(source)
    routes = [node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == 'internal_plugin_capability']
    assert len(routes) == 1
    calls = [node for node in ast.walk(routes[0]) if isinstance(node, ast.Call)]
    assert any(
        isinstance(call.func, ast.Attribute)
        and call.func.attr == 'dispatch_configured_http_capability_legacy'
        for call in calls
    )
    assert not any(isinstance(call.func, ast.Attribute) and call.func.attr == 'generate' for call in calls)
    assert 'def internal_singing_generate' not in source
    assert "_media_generation_decision('acestep_singing'" not in source
    assert 'from plugins.acestep_singing.plugin import AceStepSingingError' not in source


def test_manifest_capability_dispatches_only_the_configured_acestep_plugin() -> None:
    runtime = PluginRuntime(config_path=ROOT / 'qq_agent_service/config/plugins.yaml')
    try:
        host = runtime.host()
        plugin = host.get_plugin('acestep_singing')
        assert isinstance(plugin, AceStepSingingPlugin)
        plugin.service.generate = lambda request: {
            'ok': True,
            'contract': request['contract'],
            'audio_path': '/tmp/singing.wav',
        }
        routed = runtime.dispatch_configured_http_capability_legacy(
            'singing-generate',
            {'contract': 'qqma_alyx_singing', 'lyrics': 'song', 'style': 'pop'},
        )
        assert isinstance(routed, dict) and routed['decision'] == {
            'outcome': 'http_success',
            'status': 200,
            'body': {'ok': True, 'contract': 'qqma_alyx_singing', 'audio_path': '/tmp/singing.wav'},
        }
        assert [loaded.name for loaded in host.plugins] == ['acestep_singing']
    finally:
        runtime.reset()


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
    assert 'configure_request_parsing' not in wrapper
    assert 'dcw_enabled' not in wrapper
    assert 'Conflicts=qqagent-cosyvoice.service qqagent-comfyui.service' in ace
    assert 'ACESTEP_BATCH_SIZE=1' in ace
    assert 'ACESTEP_OFFLOAD_TO_CPU=true' in ace
