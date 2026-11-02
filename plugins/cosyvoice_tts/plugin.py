from __future__ import annotations

import copy
import hashlib
import json
import mimetypes
import re
import threading
import time
import unicodedata
import urllib.request
import uuid
import wave
from pathlib import Path
from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices


SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
DEFAULT_OUTPUT_ROOT = SERVICE_ROOT / 'state/plugins/cosyvoice_tts/generated'
INSTRUCT_CONTROL_CHOICES = {
    'emotion': (
        'neutral', 'calm', 'happy', 'sad', 'angry', 'fearful', 'surprised',
        'disgusted', 'excited',
    ),
    'delivery_style': (
        'neutral', 'gentle', 'affectionate', 'playful', 'teasing', 'alluring',
        'alluring_teasing', 'comforting', 'serious', 'authoritative',
        'storytelling', 'mysterious',
    ),
    'speaking_rate': ('very_slow', 'slow', 'normal', 'fast', 'very_fast'),
    'volume': ('very_soft', 'soft', 'normal', 'loud', 'very_loud'),
}
RETIRED_INSTRUCT_CONTROL_FIELDS = (
    'language', 'dialect', 'emotion_intensity', 'warmth', 'style_intensity',
    'formality', 'confidence', 'pitch', 'pitch_range', 'intonation', 'energy',
    'vocal_texture', 'articulation', 'rhythm', 'pause_style', 'emphasis',
    'scene', 'prosody', 'tone',
)
INSTRUCT_TEXT_MAX_CHARS = 84
INSTRUCT_TEXT_PREFIX = 'You are a helpful assistant. '
INSTRUCT_TEXT_END_TOKEN = '<|endofprompt|>'
INSTRUCT_TEXT_BODY_TERMINATORS = ('。', '.')
INSTRUCT_TEXT_CONTROL_SEPARATORS = ('，', ',')
INSTRUCT_TEXT_MAX_CONTROL_SEPARATORS = 2
REQUIRED_ALYX_INSTRUCT_PHRASE = '妩媚性感挑逗撩拨娇柔'
TTS_TEXT_FINE_GRAINED_MARKERS = ('[breath]', '[laughter]', '<strong>', '</strong>')
QQMA_PROMPT_FRAGMENTS_OPERATION = 'cosyvoice_tts.qqma_prompt_fragments.v1'
QQMA_REPLY_MODE_THRESHOLD = 0.2
QQMA_REPLY_MODE_ROLL_SALT = 'qqma-reply-modality-roll-v1'


def _reply_strategy_prompt_lines(payload: dict[str, Any]) -> list[str]:
    task_type = str(payload.get('task_type') or '').strip()
    reply_delivery = payload.get('reply_delivery') if isinstance(payload.get('reply_delivery'), dict) else {}
    group_obj = payload.get('group') if isinstance(payload.get('group'), dict) else {}
    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    group_id = str(group_obj.get('group_id') or speaker.get('group_id') or payload.get('group_id') or '').strip()
    if group_id.lower() == 'private':
        group_id = ''
    is_topic_tick = task_type == 'group_proactive_topic'
    is_direct_group_mention = bool(group_id and reply_delivery.get('direct_bot_mention'))
    is_private_direct = bool(str(speaker.get('user_id') or '').strip() and not group_id)
    if not (is_topic_tick or is_direct_group_mention or is_private_direct):
        return []

    batch_id = str(payload.get('batch_id') or '').strip()
    message_id = str(payload.get('message_id') or '').strip()
    batch_message_ids = [str(value).strip() for value in (payload.get('batch_message_ids') or []) if str(value).strip()]
    current = str(payload.get('current_user_message') or payload.get('current_text') or payload.get('content') or '').strip()
    if is_topic_tick and batch_id:
        roll_key_source, roll_key = 'batch_id', batch_id
    elif message_id:
        roll_key_source, roll_key = 'message_id', message_id
    elif batch_message_ids:
        roll_key_source, roll_key = 'batch_message_ids', '|'.join(batch_message_ids)
    else:
        roll_key_source = 'content_fallback'
        roll_key = hashlib.sha256(current.encode()).hexdigest()
    roll_hex = hashlib.sha256(
        f'{QQMA_REPLY_MODE_ROLL_SALT}|{task_type}|{group_id}|{roll_key}'.encode()
    ).hexdigest()[:13]
    reply_mode_roll = int(roll_hex, 16) / float((16 ** 13) - 1)
    reply_mode = 'text' if reply_mode_roll > QQMA_REPLY_MODE_THRESHOLD else 'voice'
    payload['_reply_strategy'] = {
        'general_reply_mode_roll': round(reply_mode_roll, 6),
        'threshold': QQMA_REPLY_MODE_THRESHOLD,
        'reply_mode': reply_mode,
        'roll_key_source': roll_key_source,
    }
    return [
        '【本轮回复策略】',
        f'roll={reply_mode_roll:.6f}；>0.2文本，≤0.2用Alyx语音技能；仅实际回复，NO_REPLY/POKE不变。',
    ]


class CosyVoiceTTSError(RuntimeError):
    """Caller-safe failure from the one AIR-owned CosyVoice submission service."""


def _path(value: Any, fallback: Path) -> Path:
    text = str(value or '').strip()
    if not text:
        return fallback
    candidate = Path(text).expanduser()
    return candidate if candidate.is_absolute() else SERVICE_ROOT.parent / candidate


def _multipart(fields: dict[str, str], file_name: str, file_path: Path) -> tuple[bytes, str]:
    boundary = f'----alyx-cosyvoice-{uuid.uuid4().hex}'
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
    """Canonical AIR and OpenClaw contract for one CosyVoice model server."""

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
        if str(request.get('profile') or '').strip():
            raise CosyVoiceTTSError('cosyvoice_request_profile_unsupported')
        name = str(
            request.get('temporary_profile') or self.config.get('default_profile') or ''
        ).strip()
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
        readable_units = sum(
            1 for char in spoken_text
            if not char.isspace()
            and not unicodedata.category(char).startswith('P')
            and char not in {'～', '…'}
        )
        if not readable_units:
            raise CosyVoiceTTSError('cosyvoice_request_text_required')
        profile_name, profile = self._profile(request)
        for retired_name in RETIRED_INSTRUCT_CONTROL_FIELDS:
            if str(request.get(retired_name) or '').strip():
                raise CosyVoiceTTSError(f'cosyvoice_request_{retired_name}_unsupported')
        control_present = {
            name: bool(str(request.get(name) or '').strip()) for name in INSTRUCT_CONTROL_CHOICES
        }
        use_instruct2 = contract == 'qqma_alyx_voice'
        if not use_instruct2 and any(control_present.values()):
            raise CosyVoiceTTSError('cosyvoice_request_control_unsupported')
        if use_instruct2:
            for name, allowed_values in INSTRUCT_CONTROL_CHOICES.items():
                value = str(request.get(name) or '').strip()
                if not value:
                    raise CosyVoiceTTSError(f'cosyvoice_request_{name}_required')
                if value not in allowed_values:
                    raise CosyVoiceTTSError(f'cosyvoice_request_{name}_unsupported')
        if str(request.get('instruction') or '').strip():
            raise CosyVoiceTTSError('cosyvoice_request_instruction_unsupported')
        instruct_text = str(request.get('instruct_text') or '').strip()
        if use_instruct2:
            if not instruct_text:
                raise CosyVoiceTTSError('cosyvoice_request_instruct_text_required')
            if len(instruct_text) > INSTRUCT_TEXT_MAX_CHARS:
                raise CosyVoiceTTSError('cosyvoice_request_instruct_text_too_long')
            if '\x00' in instruct_text:
                raise CosyVoiceTTSError('cosyvoice_request_instruct_text_invalid')
            if not instruct_text.startswith(INSTRUCT_TEXT_PREFIX):
                raise CosyVoiceTTSError('cosyvoice_request_instruct_text_invalid')
            if (
                instruct_text.count(INSTRUCT_TEXT_END_TOKEN) != 1
                or not instruct_text.endswith(INSTRUCT_TEXT_END_TOKEN)
            ):
                raise CosyVoiceTTSError('cosyvoice_request_instruct_text_invalid')
            instruction_body = instruct_text[
                len(INSTRUCT_TEXT_PREFIX):-len(INSTRUCT_TEXT_END_TOKEN)
            ]
            terminal_count = sum(
                instruction_body.count(mark)
                for mark in (*INSTRUCT_TEXT_BODY_TERMINATORS, '！', '？', '!', '?')
            )
            if (
                not instruction_body
                or '\n' in instruction_body
                or '\r' in instruction_body
                or not instruction_body.endswith(INSTRUCT_TEXT_BODY_TERMINATORS)
                or terminal_count != 1
            ):
                raise CosyVoiceTTSError('cosyvoice_request_instruct_text_invalid')
            control_separator_count = sum(
                instruction_body.count(mark) for mark in INSTRUCT_TEXT_CONTROL_SEPARATORS
            )
            if control_separator_count > INSTRUCT_TEXT_MAX_CONTROL_SEPARATORS:
                raise CosyVoiceTTSError('cosyvoice_request_instruct_text_too_many_controls')
            if instruction_body.count(REQUIRED_ALYX_INSTRUCT_PHRASE) != 1:
                raise CosyVoiceTTSError('cosyvoice_request_instruct_text_required_phrase')
        elif instruct_text:
            raise CosyVoiceTTSError('cosyvoice_request_instruct_text_unsupported')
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
        filename_prefix = str(request.get('filename_prefix') or f'alyx_{contract}').strip()
        if not filename_prefix or any(char in filename_prefix for char in '/\\'):
            raise CosyVoiceTTSError('cosyvoice_filename_prefix_invalid')
        endpoint = '/inference_instruct2' if use_instruct2 else '/inference_zero_shot'
        sample_rate = int(self.config.get('sample_rate') or 24000)
        limit = max(1024, int(self.config.get('max_response_bytes') or 50 * 1024 * 1024))
        acquired = self._generation_lock.acquire(
            timeout=max(0.1, float(self.config.get('queue_timeout_seconds') or 10))
        )
        if not acquired:
            raise CosyVoiceTTSError('cosyvoice_generation_busy')
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            fields = {
                'tts_text': spoken_text,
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
                    pcm = response.read(limit + 1)
            except Exception as exc:
                raise CosyVoiceTTSError(
                    f'cosyvoice_request_failed:{exc.__class__.__name__}'
                ) from exc
            if not pcm:
                raise CosyVoiceTTSError('cosyvoice_audio_empty')
            if len(pcm) > limit:
                raise CosyVoiceTTSError('cosyvoice_audio_too_large')
            if len(pcm) % 2:
                raise CosyVoiceTTSError('cosyvoice_pcm_length_invalid')
        finally:
            self._generation_lock.release()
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

    def _generate_decision(self, payload: dict[str, Any]) -> dict[str, Any]:
        request = payload.get('request')
        try:
            generated = self.service.generate(dict(request) if isinstance(request, dict) else {})
        except (ValueError, CosyVoiceTTSError) as exc:
            return {'outcome': 'rejected', 'detail': str(exc)[:200]}
        except Exception as exc:
            self.services.audit('cosyvoice_tts_generation_failed', error_type=exc.__class__.__name__)
            return {'outcome': 'failed'}
        if not isinstance(generated, dict):
            self.services.audit('cosyvoice_tts_generation_failed', error_type='plugin_result_invalid')
            return {'outcome': 'failed'}
        return {'outcome': 'success', 'result': dict(generated)}

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_alyx_internal_operation') or '').strip()
        if operation == QQMA_PROMPT_FRAGMENTS_OPERATION:
            payload = context.extras.get('_alyx_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            lines = _reply_strategy_prompt_lines(payload)
            fragments = [{'slot': 'reply_strategy', 'priority': 15, 'lines': lines}] if lines else []
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'available', 'fragments': fragments,
            }})
        if operation in {'cosyvoice_tts.generate.v1', 'cosyvoice_tts.http_generate.v1'}:
            payload = context.extras.get('_alyx_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            decision = self._generate_decision(payload)
            if operation == 'cosyvoice_tts.http_generate.v1':
                outcome = str(decision.get('outcome') or '')
                if outcome == 'success' and isinstance(decision.get('result'), dict):
                    result = dict(decision['result'])
                    self.services.audit('cosyvoice_tts_http_finished', contract=str(result.get('contract') or '')[:80])
                    return PluginResult.reply_('', plugin=self.name, payload={
                        'cosyvoice_tts_operation': operation,
                        'decision': {'outcome': 'http_success', 'status': 200, 'body': result},
                    })
                if outcome == 'rejected' and isinstance(decision.get('detail'), str):
                    detail = str(decision['detail'])[:200]
                    self.services.audit('cosyvoice_tts_http_rejected', detail=detail)
                    return PluginResult.reply_('', plugin=self.name, payload={
                        'cosyvoice_tts_operation': operation,
                        'decision': {'outcome': 'http_rejected', 'status': 400, 'detail': detail},
                    })
                self.services.audit('cosyvoice_tts_http_failed')
                return PluginResult.reply_('', plugin=self.name, payload={
                    'cosyvoice_tts_operation': operation,
                    'decision': {'outcome': 'http_failed', 'status': 502, 'detail': 'cosyvoice_tts_generation_failed'},
                })
            if decision.get('outcome') == 'rejected' and isinstance(decision.get('detail'), str):
                return PluginResult.reply_('', plugin=self.name, payload={
                    'cosyvoice_tts_operation': operation,
                    'decision': {'outcome': 'rejected', 'detail': str(decision['detail'])[:200]},
                })
            if decision.get('outcome') != 'success' or not isinstance(decision.get('result'), dict):
                return PluginResult.reply_('', plugin=self.name, payload={
                    'cosyvoice_tts_operation': operation,
                    'decision': {'outcome': 'failed'},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'cosyvoice_tts_operation': operation,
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
            'name': self.name,
            'title': 'CosyVoice TTS',
            'description': 'Sole AIR-owned CosyVoice service for AIR plugins and OpenClaw local TTS.',
            'settings': [],
            'actions': [{'key': 'probe', 'label': 'Probe CosyVoice', 'danger': False}],
            'status': self.service.probe(),
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> CosyVoiceTTSPlugin:
    return CosyVoiceTTSPlugin(config=config, services=services)
