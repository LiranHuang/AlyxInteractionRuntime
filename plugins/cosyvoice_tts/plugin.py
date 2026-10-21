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
INSTRUCT_CONTROL_VALUES = {
    'emotion': {
        'neutral': '',
        'calm': '平静',
        'happy': '开心',
        'sad': '伤心',
        'angry': '生气',
        'fearful': '害怕',
        'surprised': '惊讶',
        'disgusted': '厌恶',
        'excited': '兴奋',
    },
    'delivery_style': {
        'neutral': '',
        'gentle': '柔和自然的感觉',
        'affectionate': '亲昵温暖的感觉',
        'playful': '俏皮灵动的感觉',
        'teasing': '带笑意和轻微撩拨感',
        'alluring': '妩媚含蓄的感觉',
        'alluring_teasing': '柔和妩媚并略带撩拨感',
        'comforting': '安抚温和的感觉',
        'serious': '严肃克制的感觉',
        'authoritative': '坚定有权威感的感觉',
        'storytelling': '自然讲述故事的感觉',
        'mysterious': '神秘含蓄的感觉',
    },
    'speaking_rate': {
        'very_slow': '尽可能慢',
        'slow': '稍慢',
        'normal': '',
        'fast': '稍快',
        'very_fast': '尽可能快',
    },
    'volume': {
        'very_soft': '非常轻柔',
        'soft': '轻柔',
        'normal': '',
        'loud': '响亮',
        'very_loud': '尽可能响亮',
    },
}
RETIRED_INSTRUCT_CONTROL_FIELDS = (
    'language', 'dialect', 'emotion_intensity', 'warmth', 'style_intensity',
    'formality', 'confidence', 'pitch', 'pitch_range', 'intonation', 'energy',
    'vocal_texture', 'articulation', 'rhythm', 'pause_style', 'emphasis',
    'scene', 'prosody', 'tone',
)
PARAGRAPH_PAUSE_SECONDS = 0.7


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
        spoken_text = text
        if not spoken_text:
            raise CosyVoiceTTSError('cosyvoice_request_text_required')
        speech_segments = [
            segment.strip() for segment in re.split(r'(?:\r?\n)+', spoken_text) if segment.strip()
        ]
        profile_name, profile = self._profile(request)
        for retired_name in RETIRED_INSTRUCT_CONTROL_FIELDS:
            if str(request.get(retired_name) or '').strip():
                raise CosyVoiceTTSError(f'cosyvoice_request_{retired_name}_unsupported')
        control_present = {
            name: bool(str(request.get(name) or '').strip()) for name in INSTRUCT_CONTROL_VALUES
        }
        use_instruct2 = contract == 'qqma_alyx_voice'
        if not use_instruct2 and any(control_present.values()):
            raise CosyVoiceTTSError('cosyvoice_request_control_unsupported')
        instruct_controls: dict[str, str] = {}
        if use_instruct2:
            for name, allowed_values in INSTRUCT_CONTROL_VALUES.items():
                value = str(request.get(name) or '').strip()
                if not value:
                    raise CosyVoiceTTSError(f'cosyvoice_request_{name}_required')
                if value not in allowed_values:
                    raise CosyVoiceTTSError(f'cosyvoice_request_{name}_unsupported')
                instruct_controls[name] = value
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
        if str(request.get('instruction') or '').strip():
            raise CosyVoiceTTSError('cosyvoice_request_instruction_unsupported')
        if str(request.get('instruct_text') or '').strip():
            raise CosyVoiceTTSError('cosyvoice_request_instruct_text_unsupported')
        instruct_text = ''
        if use_instruct2:
            control_text = {
                name: INSTRUCT_CONTROL_VALUES[name][value]
                for name, value in instruct_controls.items()
            }
            clauses: list[str] = []
            if control_text['emotion']:
                clauses.append(f"保持{control_text['emotion']}情绪")
            if control_text['delivery_style']:
                clauses.append(f"体现{control_text['delivery_style']}")
            if control_text['speaking_rate']:
                clauses.append(f"使用{control_text['speaking_rate']}的语速")
            if control_text['volume']:
                clauses.append(f"使用{control_text['volume']}的音量")
            command = '请说这句话'
            if clauses:
                command = f'{command}，' + '，'.join(clauses)
            else:
                command = '请自然地说这句话'
            instruct_text = f'You are a helpful assistant. {command}。<|endofprompt|>'
        endpoint = '/inference_instruct2' if use_instruct2 else '/inference_zero_shot'
        sample_rate = int(self.config.get('sample_rate') or 24000)
        paragraph_pause_pcm = b'\x00\x00' * round(sample_rate * PARAGRAPH_PAUSE_SECONDS)
        limit = max(1024, int(self.config.get('max_response_bytes') or 50 * 1024 * 1024))
        acquired = self._generation_lock.acquire(
            timeout=max(0.1, float(self.config.get('queue_timeout_seconds') or 10))
        )
        if not acquired:
            raise CosyVoiceTTSError('cosyvoice_generation_busy')
        pcm_parts: list[bytes] = []
        pcm_size = 0
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            for index, speech_segment in enumerate(speech_segments):
                fields = {
                    'tts_text': speech_segment,
                    'speed': str(speed),
                }
                if use_instruct2:
                    fields['instruct_text'] = instruct_text
                else:
                    fields['prompt_text'] = prompt_text
                payload, content_type = _multipart(fields, 'prompt_wav', prompt_wav)
                http_request = urllib.request.Request(
                    self._url(endpoint),
                    data=payload,
                    headers={'Accept': 'application/octet-stream', 'Content-Type': content_type},
                    method='POST',
                )
                try:
                    with opener.open(
                        http_request, timeout=float(self.config.get('request_timeout_seconds') or 180)
                    ) as response:
                        segment_pcm = response.read(limit + 1)
                except Exception as exc:
                    raise CosyVoiceTTSError(
                        f'cosyvoice_request_failed:{exc.__class__.__name__}'
                    ) from exc
                if not segment_pcm:
                    raise CosyVoiceTTSError('cosyvoice_audio_empty')
                if len(segment_pcm) > limit:
                    raise CosyVoiceTTSError('cosyvoice_audio_too_large')
                if len(segment_pcm) % 2:
                    raise CosyVoiceTTSError('cosyvoice_pcm_length_invalid')
                if index:
                    pcm_size += len(paragraph_pause_pcm)
                    if pcm_size > limit:
                        raise CosyVoiceTTSError('cosyvoice_audio_too_large')
                    pcm_parts.append(paragraph_pause_pcm)
                pcm_size += len(segment_pcm)
                if pcm_size > limit:
                    raise CosyVoiceTTSError('cosyvoice_audio_too_large')
                pcm_parts.append(segment_pcm)
        finally:
            self._generation_lock.release()
        pcm = b''.join(pcm_parts)
        duration_seconds = len(pcm) / 2 / sample_rate
        spoken_units = len(re.sub(r'\s+', '', spoken_text))
        inserted_pause_seconds = PARAGRAPH_PAUSE_SECONDS * (len(speech_segments) - 1)
        max_duration_seconds = max(8.0, spoken_units * 0.5 + 6.0 + inserted_pause_seconds)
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
