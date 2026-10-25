from __future__ import annotations

import copy
import json
import mimetypes
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'qq_agent_service'
DEFAULT_OUTPUT_ROOT = SERVICE_ROOT / 'state/plugins/acestep_singing/generated'
DEFAULT_REFERENCE_ROOT = SERVICE_ROOT / 'state/plugins/acestep_singing/references'
ALLOWED_LANGUAGES = {'zh', 'en', 'ja'}
ALLOWED_REFERENCE_SUFFIXES = {'.aac', '.flac', '.m4a', '.mp3', '.ogg', '.opus', '.wav'}
SYSTEMD_SERVICE_PATTERN = re.compile(r'^[A-Za-z0-9_.@-]+$')


class AceStepSingingError(RuntimeError):
    """Caller-safe failure from the sole QQA-owned ACE-Step service."""


def _path(value: Any, fallback: Path) -> Path:
    text = str(value or '').strip()
    if not text:
        return fallback
    candidate = Path(text).expanduser()
    return candidate if candidate.is_absolute() else SERVICE_ROOT.parent / candidate


class AceStepSingingService:
    """Bounded synchronous client for one local ACE-Step asynchronous API."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = copy.deepcopy(config or {})
        self._generation_lock = threading.Lock()

    def _url(self, path: str) -> str:
        base = str(self.config.get('base_url') or 'http://127.0.0.1:8001').rstrip('/')
        return f'{base}/{path.lstrip("/")}'

    def _json_request(self, path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        request = urllib.request.Request(
            self._url(path),
            data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
            headers={'Accept': 'application/json', 'Content-Type': 'application/json'},
            method='POST',
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=timeout) as response:
            result = json.loads(response.read().decode('utf-8'))
        if not isinstance(result, dict) or int(result.get('code', 0)) != 200:
            raise AceStepSingingError('acestep_invalid_response')
        return result

    def _allowed_output_root(self, target: Path) -> Path:
        raw = self.config.get('allowed_output_roots')
        roots = [_path(value, DEFAULT_OUTPUT_ROOT).resolve() for value in raw] if isinstance(raw, list) else []
        if not roots:
            roots = [DEFAULT_OUTPUT_ROOT.resolve()]
        resolved = target.resolve()
        if not any(resolved == root or root in resolved.parents for root in roots):
            raise AceStepSingingError('acestep_output_directory_not_allowed')
        return resolved

    def _reference_audio_path(self, value: Any) -> Path | None:
        text = str(value or '').strip()
        if not text:
            return None
        raw_roots = self.config.get('allowed_reference_audio_roots')
        roots = (
            [_path(item, DEFAULT_REFERENCE_ROOT).resolve() for item in raw_roots]
            if isinstance(raw_roots, list) else []
        )
        if not roots:
            roots = [DEFAULT_REFERENCE_ROOT.resolve()]
        try:
            resolved = _path(text, DEFAULT_REFERENCE_ROOT).resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise AceStepSingingError('acestep_reference_audio_path_invalid') from exc
        if not any(resolved == root or root in resolved.parents for root in roots):
            raise AceStepSingingError('acestep_reference_audio_path_not_allowed')
        if resolved.suffix.lower() not in ALLOWED_REFERENCE_SUFFIXES:
            raise AceStepSingingError('acestep_reference_audio_format_unsupported')
        if not resolved.is_file():
            raise AceStepSingingError('acestep_reference_audio_missing')
        try:
            size = resolved.stat().st_size
        except OSError as exc:
            raise AceStepSingingError('acestep_reference_audio_unreadable') from exc
        if size <= 0:
            raise AceStepSingingError('acestep_reference_audio_empty')
        if size > int(self.config.get('max_reference_audio_bytes') or 100 * 1024 * 1024):
            raise AceStepSingingError('acestep_reference_audio_too_large')
        return resolved

    def _stage_reference_audio(self, source: Path) -> Path:
        limit = int(self.config.get('max_reference_audio_bytes') or 100 * 1024 * 1024)
        fd, name = tempfile.mkstemp(prefix='qqa_acestep_reference_', suffix=source.suffix.lower())
        os.close(fd)
        target = Path(name)
        total = 0
        try:
            with source.open('rb') as source_file, target.open('wb') as target_file:
                while True:
                    chunk = source_file.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > limit:
                        raise AceStepSingingError('acestep_reference_audio_too_large')
                    target_file.write(chunk)
            if total <= 0:
                raise AceStepSingingError('acestep_reference_audio_empty')
            return target
        except Exception:
            target.unlink(missing_ok=True)
            raise

    def _source_audio_path(self, file_url: str) -> Path:
        values = parse_qs(urlsplit(file_url).query).get('path', [])
        if len(values) != 1:
            raise AceStepSingingError('acestep_audio_source_path_invalid')
        source = Path(values[0]).expanduser()
        if not source.is_absolute() or source.suffix.lower() != '.wav':
            raise AceStepSingingError('acestep_audio_source_path_invalid')
        root = _path(
            self.config.get('api_audio_temp_root'),
            SERVICE_ROOT / 'state/models/acestep/repo/.cache/acestep/tmp/api_audio',
        ).resolve()
        resolved = source.resolve()
        if root not in resolved.parents:
            raise AceStepSingingError('acestep_audio_source_path_not_allowed')
        return resolved

    def probe(self) -> dict[str, Any]:
        request = urllib.request.Request(self._url('/health'), headers={'Accept': 'application/json'})
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(request, timeout=float(self.config.get('probe_timeout_seconds') or 3)) as response:
                body = json.loads(response.read().decode('utf-8'))
            data = body.get('data') if isinstance(body, dict) else None
            ready = bool(
                isinstance(data, dict)
                and data.get('status') == 'ok'
                and data.get('models_initialized')
            )
            return {
                'provider': 'acestep_singing', 'ready': ready, 'endpoint_ready': True,
                'models_initialized': bool(data.get('models_initialized')) if isinstance(data, dict) else False,
                'loaded_model': str(data.get('loaded_model') or '') if isinstance(data, dict) else '',
                'loaded_lm_model': str(data.get('loaded_lm_model') or '') if isinstance(data, dict) else '',
            }
        except Exception as exc:
            return {
                'provider': 'acestep_singing', 'ready': False, 'endpoint_ready': False,
                'models_initialized': False, 'loaded_model': '', 'loaded_lm_model': '',
                'error_type': exc.__class__.__name__,
            }

    def _service_name(self, key: str, fallback: str) -> str:
        name = str(self.config.get(key) or fallback).strip()
        if not SYSTEMD_SERVICE_PATTERN.fullmatch(name):
            raise AceStepSingingError(f'acestep_systemd_service_invalid:{key}')
        return name

    def _systemctl(self, action: str, service: str, *, check: bool = True) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                ['systemctl', '--user', action, service],
                check=check,
                capture_output=True,
                text=True,
                timeout=float(self.config.get('systemctl_timeout_seconds') or 120),
            )
        except Exception as exc:
            raise AceStepSingingError(f'acestep_systemd_{action}_failed:{exc.__class__.__name__}') from exc

    def _service_active(self, service: str) -> bool:
        return self._systemctl('is-active', service, check=False).returncode == 0

    def _wait_for_ace_endpoint(self) -> None:
        deadline = time.monotonic() + float(self.config.get('runtime_startup_timeout_seconds') or 900)
        while time.monotonic() < deadline:
            if self.probe().get('endpoint_ready'):
                return
            time.sleep(max(0.5, float(self.config.get('runtime_probe_interval_seconds') or 2)))
        raise AceStepSingingError('acestep_runtime_startup_timeout')

    def _wait_for_runtime_url(self, config_key: str, fallback: str, timeout_error: str) -> None:
        url = str(self.config.get(config_key) or fallback)
        deadline = time.monotonic() + float(self.config.get('runtime_restore_timeout_seconds') or 600)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        while time.monotonic() < deadline:
            try:
                with opener.open(
                    urllib.request.Request(url, headers={'Accept': 'application/json'}),
                    timeout=float(self.config.get('probe_timeout_seconds') or 3),
                ) as response:
                    if 200 <= int(response.status) < 300:
                        return
            except Exception:
                pass
            time.sleep(max(0.5, float(self.config.get('runtime_probe_interval_seconds') or 2)))
        raise AceStepSingingError(timeout_error)

    def _wait_for_cosy_ready(self) -> None:
        self._wait_for_runtime_url(
            'cosyvoice_ready_url', 'http://127.0.0.1:50000/openapi.json',
            'cosyvoice_runtime_restore_timeout',
        )

    def _wait_for_comfy_ready(self) -> None:
        self._wait_for_runtime_url(
            'comfyui_ready_url', 'http://127.0.0.1:8188/system_stats',
            'comfyui_runtime_restore_timeout',
        )

    def _restore_gpu_services(self, restore_cosy: bool, restore_comfy: bool) -> None:
        cosy_service = self._service_name('cosyvoice_systemd_service', 'qqagent-cosyvoice.service')
        comfy_service = self._service_name('comfyui_systemd_service', 'qqagent-comfyui.service')
        cosy_error: Exception | None = None
        if restore_cosy:
            try:
                self._systemctl('start', cosy_service)
                self._wait_for_cosy_ready()
            except Exception as exc:
                cosy_error = exc
        if restore_comfy:
            self._systemctl('start', comfy_service)
            self._wait_for_comfy_ready()
        if cosy_error is not None:
            raise cosy_error

    def _prepare_runtime(self) -> tuple[bool, bool, bool]:
        if not bool(self.config.get('manage_gpu_services', False)):
            return False, False, False
        ace_service = self._service_name('acestep_systemd_service', 'qqagent-acestep.service')
        cosy_service = self._service_name('cosyvoice_systemd_service', 'qqagent-cosyvoice.service')
        comfy_service = self._service_name('comfyui_systemd_service', 'qqagent-comfyui.service')
        ace_active = self._service_active(ace_service)
        cosy_active = self._service_active(cosy_service)
        comfy_active = self._service_active(comfy_service)
        if ace_active and (cosy_active or comfy_active):
            raise AceStepSingingError('acestep_gpu_runtime_conflict')
        if not ace_active:
            try:
                if cosy_active:
                    self._systemctl('stop', cosy_service)
                if comfy_active:
                    self._systemctl('stop', comfy_service)
                self._systemctl('start', ace_service)
                self._wait_for_ace_endpoint()
            except Exception:
                self._systemctl('stop', ace_service, check=False)
                self._restore_gpu_services(cosy_active, comfy_active)
                raise
        else:
            self._wait_for_ace_endpoint()
        return not ace_active, cosy_active, comfy_active

    def _restore_runtime(self, started_ace: bool, restore_cosy: bool, restore_comfy: bool) -> None:
        if not bool(self.config.get('manage_gpu_services', False)) or not started_ace:
            return
        ace_service = self._service_name('acestep_systemd_service', 'qqagent-acestep.service')
        try:
            self._systemctl('stop', ace_service, check=False)
        finally:
            self._restore_gpu_services(restore_cosy, restore_comfy)

    def generate(self, request: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(request, dict):
            raise AceStepSingingError('acestep_request_must_be_object')
        allowed = {
            'contract', 'lyrics', 'style', 'duration_seconds', 'language', 'seed',
            'reference_audio_path', 'output_dir', 'filename_prefix',
        }
        unknown = sorted(set(request) - allowed)
        if unknown:
            raise AceStepSingingError(f'acestep_request_field_unsupported:{unknown[0]}')
        contract = str(request.get('contract') or '').strip()
        if contract != 'qqma_alyx_singing':
            raise AceStepSingingError('acestep_request_contract_unsupported')
        lyrics = str(request.get('lyrics') or '').strip()
        style = str(request.get('style') or '').strip()
        if not lyrics:
            raise AceStepSingingError('acestep_request_lyrics_required')
        if not style:
            raise AceStepSingingError('acestep_request_style_required')
        if len(lyrics) > int(self.config.get('max_lyrics_chars') or 1200):
            raise AceStepSingingError('acestep_request_lyrics_too_long')
        if len(style) > int(self.config.get('max_style_chars') or 500):
            raise AceStepSingingError('acestep_request_style_too_long')
        try:
            duration = float(request.get('duration_seconds'))
        except (TypeError, ValueError) as exc:
            raise AceStepSingingError('acestep_request_duration_invalid') from exc
        if not float(self.config.get('min_duration_seconds') or 10) <= duration <= float(self.config.get('max_duration_seconds') or 45):
            raise AceStepSingingError('acestep_request_duration_invalid')
        language = str(request.get('language') or 'zh').strip().lower()
        if language not in ALLOWED_LANGUAGES:
            raise AceStepSingingError('acestep_request_language_unsupported')
        try:
            seed = int(request.get('seed', -1))
        except (TypeError, ValueError) as exc:
            raise AceStepSingingError('acestep_request_seed_invalid') from exc
        reference_audio = self._reference_audio_path(request.get('reference_audio_path'))
        output_dir = self._allowed_output_root(
            _path(request.get('output_dir'), _path(self.config.get('output_dir'), DEFAULT_OUTPUT_ROOT))
        )
        prefix = str(request.get('filename_prefix') or 'qqa_qqma_alyx_singing').strip()
        if not prefix or any(char in prefix for char in '/\\'):
            raise AceStepSingingError('acestep_filename_prefix_invalid')
        acquired = self._generation_lock.acquire(timeout=max(0.1, float(self.config.get('queue_timeout_seconds') or 10)))
        if not acquired:
            raise AceStepSingingError('acestep_generation_busy')
        started_ace = False
        restore_cosy = False
        restore_comfy = False
        staged_reference: Path | None = None
        try:
            started_ace, restore_cosy, restore_comfy = self._prepare_runtime()
            if reference_audio is not None:
                staged_reference = self._stage_reference_audio(reference_audio)
            payload = {
                'prompt': style, 'lyrics': lyrics,
                'thinking': bool(self.config.get('thinking', True)),
                'vocal_language': language,
                'audio_duration': duration, 'audio_format': 'wav',
                'inference_steps': int(self.config.get('inference_steps') or 8),
                'batch_size': 1, 'task_type': 'text2music',
                'model': str(self.config.get('model') or 'acestep-v15-turbo'),
                'lm_model_path': str(self.config.get('lm_model') or 'acestep-5Hz-lm-0.6B'),
                'lm_backend': str(self.config.get('lm_backend') or 'pt'),
                'use_random_seed': seed < 0, 'seed': seed,
            }
            if staged_reference is not None:
                payload['reference_audio_path'] = str(staged_reference)
            try:
                submitted = self._json_request('/release_task', payload, float(self.config.get('submit_timeout_seconds') or 30))
                data = submitted.get('data')
                task_id = str(data.get('task_id') or '') if isinstance(data, dict) else ''
                if not task_id:
                    raise AceStepSingingError('acestep_task_id_missing')
                deadline = time.monotonic() + float(self.config.get('generation_timeout_seconds') or 900)
                interval = max(0.25, float(self.config.get('poll_interval_seconds') or 2))
                result_item: dict[str, Any] | None = None
                while time.monotonic() < deadline:
                    queried = self._json_request('/query_result', {'task_id_list': [task_id]}, 15)
                    rows = queried.get('data')
                    row = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else None
                    status = int(row.get('status', 0)) if row else 0
                    if status == 1:
                        raw_result = row.get('result')
                        parsed = json.loads(raw_result) if isinstance(raw_result, str) else raw_result
                        result_item = parsed[0] if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict) else None
                        break
                    if status == 2:
                        raise AceStepSingingError('acestep_generation_failed')
                    time.sleep(interval)
                if result_item is None:
                    raise AceStepSingingError('acestep_generation_timeout')
                file_url = str(result_item.get('file') or '').strip()
                if not file_url.startswith('/v1/audio?'):
                    raise AceStepSingingError('acestep_audio_url_invalid')
                source_audio = self._source_audio_path(file_url)
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(
                    urllib.request.Request(self._url(file_url), headers={'Accept': 'audio/wav'}),
                    timeout=float(self.config.get('download_timeout_seconds') or 120),
                ) as response:
                    limit = int(self.config.get('max_response_bytes') or 200 * 1024 * 1024)
                    audio = response.read(limit + 1)
                if not audio:
                    raise AceStepSingingError('acestep_audio_empty')
                if len(audio) > limit:
                    raise AceStepSingingError('acestep_audio_too_large')
                try:
                    source_audio.unlink(missing_ok=True)
                except OSError as exc:
                    raise AceStepSingingError('acestep_audio_source_cleanup_failed') from exc
            except AceStepSingingError:
                raise
            except Exception as exc:
                raise AceStepSingingError(f'acestep_request_failed:{exc.__class__.__name__}') from exc
        finally:
            try:
                if staged_reference is not None:
                    try:
                        staged_reference.unlink(missing_ok=True)
                    except OSError as exc:
                        raise AceStepSingingError('acestep_reference_audio_cleanup_failed') from exc
            finally:
                try:
                    self._restore_runtime(started_ace, restore_cosy, restore_comfy)
                finally:
                    self._generation_lock.release()
        output_dir.mkdir(parents=True, exist_ok=True)
        target = output_dir / f'{prefix}-{uuid.uuid4().hex}.wav'
        temporary = target.with_suffix('.wav.tmp')
        temporary.write_bytes(audio)
        temporary.replace(target)
        return {
            'ok': True, 'contract': contract, 'task_id': task_id, 'audio_path': str(target),
            'mime_type': mimetypes.guess_type(str(target))[0] or 'audio/wav',
            'duration_seconds': duration, 'language': language, 'seed': seed,
            'reference_audio_used': reference_audio is not None,
        }


class AceStepSingingPlugin:
    name = 'acestep_singing'
    priority = 45

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.services = services or PluginServices()
        self.service = AceStepSingingService(config)

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def _generate_decision(self, payload: dict[str, Any]) -> dict[str, Any]:
        request = payload.get('request')
        try:
            generated = self.service.generate(dict(request) if isinstance(request, dict) else {})
        except (ValueError, AceStepSingingError) as exc:
            return {'outcome': 'rejected', 'detail': str(exc)[:200]}
        except Exception as exc:
            self.services.audit('acestep_singing_generation_failed', error_type=exc.__class__.__name__)
            return {'outcome': 'failed'}
        if not isinstance(generated, dict):
            self.services.audit('acestep_singing_generation_failed', error_type='plugin_result_invalid')
            return {'outcome': 'failed'}
        return {'outcome': 'success', 'result': dict(generated)}

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_qqa_internal_operation') or '').strip()
        if operation in {'acestep_singing.generate.v1', 'acestep_singing.http_generate.v1'}:
            payload = context.extras.get('_qqa_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            decision = self._generate_decision(payload)
            if operation == 'acestep_singing.http_generate.v1':
                outcome = str(decision.get('outcome') or '')
                if outcome == 'success' and isinstance(decision.get('result'), dict):
                    result = dict(decision['result'])
                    self.services.audit('acestep_singing_http_finished', contract=str(result.get('contract') or '')[:80])
                    return PluginResult.reply_('', plugin=self.name, payload={
                        'acestep_singing_operation': operation,
                        'decision': {'outcome': 'http_success', 'status': 200, 'body': result},
                    })
                if outcome == 'rejected' and isinstance(decision.get('detail'), str):
                    detail = str(decision['detail'])[:200]
                    self.services.audit('acestep_singing_http_rejected', detail=detail)
                    return PluginResult.reply_('', plugin=self.name, payload={
                        'acestep_singing_operation': operation,
                        'decision': {'outcome': 'http_rejected', 'status': 400, 'detail': detail},
                    })
                self.services.audit('acestep_singing_http_failed')
                return PluginResult.reply_('', plugin=self.name, payload={
                    'acestep_singing_operation': operation,
                    'decision': {'outcome': 'http_failed', 'status': 502, 'detail': 'acestep_singing_generation_failed'},
                })
            if decision.get('outcome') == 'rejected' and isinstance(decision.get('detail'), str):
                return PluginResult.reply_('', plugin=self.name, payload={
                    'acestep_singing_operation': operation,
                    'decision': {'outcome': 'rejected', 'detail': str(decision['detail'])[:200]},
                })
            if decision.get('outcome') != 'success' or not isinstance(decision.get('result'), dict):
                return PluginResult.reply_('', plugin=self.name, payload={
                    'acestep_singing_operation': operation,
                    'decision': {'outcome': 'failed'},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'acestep_singing_operation': operation,
                'decision': {'outcome': 'success', 'result': dict(decision['result'])},
            })
        return PluginResult.pass_(plugin=self.name, reason='service_only')

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        return PluginResult.pass_(plugin=self.name)

    def on_tick(self) -> None:
        return None

    def admin_action(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if action != 'probe':
            raise ValueError('unknown_action')
        return self.service.probe()

    def admin_schema(self) -> dict[str, Any]:
        return {
            'name': self.name, 'title': 'ACE-Step Singing',
            'description': 'Sole QQA-owned local full-song generation service.',
            'settings': [], 'actions': [{'key': 'probe', 'label': 'Probe ACE-Step', 'danger': False}],
            'status': self.service.probe(),
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> AceStepSingingPlugin:
    return AceStepSingingPlugin(config=config, services=services)
