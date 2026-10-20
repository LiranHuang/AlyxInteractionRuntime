from __future__ import annotations

import copy
import json
import mimetypes
import re
import threading
import time
import urllib.request
import uuid
import wave
from pathlib import Path
from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices


SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'qq_agent_service'
DEFAULT_OUTPUT_ROOT = SERVICE_ROOT / 'state/plugins/cosyvoice_tts/generated'
DYNAMIC_STYLE_LIMITS = {'scene': 16, 'emotion': 16, 'tone': 20, 'prosody': 32}


class CosyVoiceTTSError(RuntimeError):
    """Caller-safe failure from the one QQA-owned CosyVoice submission service."""


def _path(value: Any, fallback: Path) -> Path:
    text = str(value or '').strip()
    if not text:
        return fallback
    candidate = Path(text).expanduser()
    return candidate if candidate.is_absolute() else SERVICE_ROOT.parent / candidate


def _multipart(fields: dict[str, str], file_name: str, file_path: Path) -> tuple[bytes, str]:
    boundary = f'----qqa-cosyvoice-{uuid.uuid4().hex}'
    chunks: list[bytes] = []
    for name, value in fields.items():
        chunks.extend([
            f'--{boundary}\r\n'.encode(),
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode(),
            str(value).encode('utf-8'),
            b'\r\n',
        ])
    chunks.extend([
        f'--{boundary}\r\n'.encode(),
        f'Content-Disposition: form-data; name="{file_name}"; filename="{file_path.name}"\r\n'.encode(),
        b'Content-Type: audio/wav\r\n\r\n',
        file_path.read_bytes(),
        b'\r\n',
        f'--{boundary}--\r\n'.encode(),
    ])
    return b''.join(chunks), f'multipart/form-data; boundary={boundary}'


class CosyVoiceTTSService:
    """Canonical QQA and OpenClaw contract for one CosyVoice model server."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = copy.deepcopy(config or {})
        self._generation_lock = threading.Lock()
        self._last_probe: dict[str, Any] | None = None
        self._last_probe_at = 0.0

    def _url(self, path: str) -> str:
        base = str(self.config.get('base_url') or 'http://127.0.0.1:50000').rstrip('/')
        return f'{base}/{path.lstrip("/")}'

    def _profiles(self) -> dict[str, dict[str, Any]]:
        raw = self.config.get('profiles') if isinstance(self.config.get('profiles'), dict) else {}
        return {str(name): dict(value) for name, value in raw.items() if isinstance(value, dict)}

    def _profile(self, request: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        name = str(request.get('profile') or self.config.get('default_profile') or '').strip()
        profile = self._profiles().get(name)
        if profile is None:
            raise CosyVoiceTTSError(f'unsupported_cosyvoice_profile:{name}')
        return name, profile

    def _allowed_output_root(self, target: Path) -> Path:
        raw = self.config.get('allowed_output_roots')
        roots = [_path(value, DEFAULT_OUTPUT_ROOT).resolve() for value in raw] if isinstance(raw, list) else []
        if not roots:
            roots = [DEFAULT_OUTPUT_ROOT.resolve()]
        resolved = target.resolve()
        if not any(resolved == root or root in resolved.parents for root in roots):
            raise CosyVoiceTTSError('cosyvoice_output_directory_not_allowed')
        return resolved

    def probe(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._last_probe is not None and now - self._last_probe_at < 5:
            return copy.deepcopy(self._last_probe)
        endpoint_ready = False
        error_type = ''
        request = urllib.request.Request(self._url('/openapi.json'), headers={'Accept': 'application/json'})
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(request, timeout=float(self.config.get('probe_timeout_seconds') or 3)) as response:
                endpoint_ready = 200 <= int(response.status) < 300
        except Exception as exc:
            error_type = exc.__class__.__name__
        profiles = self._profiles()
        missing_profiles = sorted(
            name for name, profile in profiles.items()
            if not _path(profile.get('prompt_wav'), SERVICE_ROOT / 'state/plugins/cosyvoice_tts/missing.wav').is_file()
            or not str(profile.get('prompt_text') or '').strip()
        )
        result = {
            'provider': 'cosyvoice_tts',
            'ready': bool(endpoint_ready and profiles and not missing_profiles),
            'endpoint_ready': endpoint_ready,
            'profiles': sorted(profiles),
            'missing_profiles': missing_profiles,
            'sample_rate': int(self.config.get('sample_rate') or 24000),
            'error_type': error_type,
        }
        self._last_probe = result
        self._last_probe_at = now
        return copy.deepcopy(result)

    def generate(self, request: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(request, dict):
            raise CosyVoiceTTSError('cosyvoice_request_must_be_object')
        contract = str(request.get('contract') or '').strip()
        if not contract:
            raise CosyVoiceTTSError('cosyvoice_request_contract_required')
        text = str(request.get('text') or '').strip()
        if not text:
            raise CosyVoiceTTSError('cosyvoice_request_text_required')
        max_chars = max(1, int(self.config.get('max_chars') or 300))
        if len(text) > max_chars:
            raise CosyVoiceTTSError('cosyvoice_request_text_too_long')
        spoken_text = re.sub(r'(?<=\d)[,，](?=\d)', '', text)
        spoken_text = re.sub(r'\s*[,，]\s*', ' ', spoken_text).strip()
        if not spoken_text:
            raise CosyVoiceTTSError('cosyvoice_request_text_required')
        profile_name, profile = self._profile(request)
        style_present = {
            name: bool(str(request.get(name) or '').strip()) for name in DYNAMIC_STYLE_LIMITS
        }
        dynamic_style: dict[str, str] = {}
        if contract == 'qqma_alyx_voice' or any(style_present.values()):
            for name, limit in DYNAMIC_STYLE_LIMITS.items():
                value = ' '.join(str(request.get(name) or '').split())
                if not value:
                    raise CosyVoiceTTSError(f'cosyvoice_request_{name}_required')
                if len(value) > limit:
                    raise CosyVoiceTTSError(f'cosyvoice_request_{name}_too_long')
                if '<|' in value or '|>' in value or '\x00' in value:
                    raise CosyVoiceTTSError(f'cosyvoice_request_{name}_invalid')
                dynamic_style[name] = value
        try:
            speed = float(profile.get('speed', 1.0))
        except (TypeError, ValueError) as exc:
            raise CosyVoiceTTSError(f'cosyvoice_profile_speed_invalid:{profile_name}') from exc
        if not 0.5 <= speed <= 2.0:
            raise CosyVoiceTTSError(f'cosyvoice_profile_speed_invalid:{profile_name}')
        prompt_wav = _path(
            profile.get('prompt_wav'), SERVICE_ROOT / 'state/plugins/cosyvoice_tts/missing.wav'
        )
        prompt_text = str(profile.get('prompt_text') or '').strip()
        if not prompt_wav.is_file() or not prompt_text:
            raise CosyVoiceTTSError(f'cosyvoice_profile_not_ready:{profile_name}')
        output_dir = self._allowed_output_root(
            _path(request.get('output_dir'), _path(self.config.get('output_dir'), DEFAULT_OUTPUT_ROOT))
        )
        filename_prefix = str(request.get('filename_prefix') or f'qqa_{contract}').strip()
        if not filename_prefix or any(char in filename_prefix for char in '/\\'):
            raise CosyVoiceTTSError('cosyvoice_filename_prefix_invalid')
        request_instruction = str(request.get('instruction') or '').strip()
        if dynamic_style and request_instruction:
            raise CosyVoiceTTSError('cosyvoice_request_instruction_conflicts_with_dynamic_style')
        instruction = request_instruction or str(profile.get('instruction') or '').strip()
        if dynamic_style:
            if not instruction:
                raise CosyVoiceTTSError(f'cosyvoice_profile_instruction_required:{profile_name}')
            instruction = re.sub(r'(?:<\|endofprompt\|>\s*)+$', '', instruction).strip()
            instruction = (
                f'{instruction} 场景:{dynamic_style["scene"]}；'
                f'情绪:{dynamic_style["emotion"]}；'
                f'语气:{dynamic_style["tone"]}；'
                f'韵律:{dynamic_style["prosody"]}。'
                '只读输入原文，不增删、改写、复述或重复。<|endofprompt|>'
            )
        if instruction:
            endpoint = '/inference_instruct2'
            fields = {'tts_text': spoken_text, 'instruct_text': instruction, 'speed': str(speed)}
        else:
            endpoint = '/inference_zero_shot'
            fields = {'tts_text': spoken_text, 'prompt_text': prompt_text, 'speed': str(speed)}
        payload, content_type = _multipart(fields, 'prompt_wav', prompt_wav)
        http_request = urllib.request.Request(
            self._url(endpoint),
            data=payload,
            headers={'Accept': 'application/octet-stream', 'Content-Type': content_type},
            method='POST',
        )
        acquired = self._generation_lock.acquire(
            timeout=max(0.1, float(self.config.get('queue_timeout_seconds') or 10))
        )
        if not acquired:
            raise CosyVoiceTTSError('cosyvoice_generation_busy')
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(
                    http_request, timeout=float(self.config.get('request_timeout_seconds') or 180)
                ) as response:
                    limit = max(1024, int(self.config.get('max_response_bytes') or 50 * 1024 * 1024))
                    pcm = response.read(limit + 1)
            except Exception as exc:
                raise CosyVoiceTTSError(f'cosyvoice_request_failed:{exc.__class__.__name__}') from exc
        finally:
            self._generation_lock.release()
        if not pcm:
            raise CosyVoiceTTSError('cosyvoice_audio_empty')
        if len(pcm) > limit:
            raise CosyVoiceTTSError('cosyvoice_audio_too_large')
        if len(pcm) % 2:
            raise CosyVoiceTTSError('cosyvoice_pcm_length_invalid')
        sample_rate = int(self.config.get('sample_rate') or 24000)
        duration_seconds = len(pcm) / 2 / sample_rate
        spoken_units = len(re.sub(r'\s+', '', spoken_text))
        max_duration_seconds = max(8.0, spoken_units * 0.5 + 6.0)
        if duration_seconds > max_duration_seconds:
            raise CosyVoiceTTSError(
                f'cosyvoice_audio_duration_outlier:{duration_seconds:.2f}>{max_duration_seconds:.2f}'
            )
        output_dir.mkdir(parents=True, exist_ok=True)
        target = output_dir / f'{filename_prefix}-{uuid.uuid4().hex}.wav'
        temporary = target.with_suffix('.wav.tmp')
        with wave.open(str(temporary), 'wb') as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(sample_rate)
            output.writeframes(pcm)
        temporary.replace(target)
        return {
            'ok': True,
            'contract': contract,
            'profile': profile_name,
            'audio_path': str(target),
            'mime_type': mimetypes.guess_type(str(target))[0] or 'audio/wav',
            'sample_rate': sample_rate,
        }


class CosyVoiceTTSPlugin:
    name = 'cosyvoice_tts'
    priority = 45

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        self.service = CosyVoiceTTSService(self.config)

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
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
            'name': self.name,
            'title': 'CosyVoice TTS',
            'description': 'Sole QQA-owned CosyVoice service for QQA plugins and OpenClaw local TTS.',
            'settings': [],
            'actions': [{'key': 'probe', 'label': 'Probe CosyVoice', 'danger': False}],
            'status': self.service.probe(),
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> CosyVoiceTTSPlugin:
    return CosyVoiceTTSPlugin(config=config, services=services)
