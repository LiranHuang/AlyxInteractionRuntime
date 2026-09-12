from __future__ import annotations

import base64
import copy
import json
import subprocess
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import yaml

SERVICE_ROOT = Path(__file__).resolve().parents[1]
QQAGENT_ROOT = SERVICE_ROOT.parent
PLUGIN_CONFIG_PATH = SERVICE_ROOT / 'config' / 'plugins.yaml'
DEFAULT_OUTPUT_ROOT = SERVICE_ROOT / 'state/plugins/multimodal_companion/generated'
POWERSHELL_EXE = Path('/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe')
DEFAULT_PROMPT_TOKEN = '{{prompt}}'
_SPEECH_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Speech
$request = [Console]::In.ReadToEnd() | ConvertFrom-Json
$speaker = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
  if ($request.voice) { $speaker.SelectVoice([string]$request.voice) }
  $speaker.Rate = [int]$request.rate
  $speaker.Volume = [int]$request.volume
  $speaker.SetOutputToWaveFile([string]$request.output_path)
  $speaker.Speak([string]$request.text)
} finally {
  $speaker.Dispose()
}
""".strip()


class MultimodalProviderError(RuntimeError):
    pass


def _path(value: str | Path, default: Path | None = None) -> Path:
    text = str(value or '').strip()
    if not text:
        if default is None:
            raise MultimodalProviderError('provider path is not configured')
        return default
    path = Path(text).expanduser()
    return path if path.is_absolute() else QQAGENT_ROOT / path


def _replace_token(value: Any, token: str, prompt: Any) -> Any:
    if isinstance(value, str):
        if value == token:
            return prompt
        return value.replace(token, str(prompt))
    if isinstance(value, list):
        return [_replace_token(item, token, prompt) for item in value]
    if isinstance(value, dict):
        return {key: _replace_token(item, token, prompt) for key, item in value.items()}
    return value


def _json_request(url: str, payload: dict[str, Any] | None, timeout: float) -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode('utf-8')
    request = urllib.request.Request(
        url,
        data=data,
        method='GET' if data is None else 'POST',
        headers={'Accept': 'application/json', 'Content-Type': 'application/json'},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        result = json.loads(response.read().decode('utf-8'))
    if not isinstance(result, dict):
        raise MultimodalProviderError('provider returned non-object JSON')
    return result


class ProductionMultimodalService:
    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = copy.deepcopy(config or {})
        self.text = self.config.get('text') if isinstance(self.config.get('text'), dict) else {}
        self.image = self.config.get('image') if isinstance(self.config.get('image'), dict) else {}
        self.voice = self.config.get('voice') if isinstance(self.config.get('voice'), dict) else {}
        self.output_root = _path(self.config.get('output_dir', ''), DEFAULT_OUTPUT_ROOT)
        self._last_probe: dict[str, Any] | None = None
        self._last_probe_at = 0.0

    def _comfy_url(self, path: str) -> str:
        base = str(self.image.get('base_url') or 'http://127.0.0.1:8188').rstrip('/')
        return f'{base}/{path.lstrip("/")}'

    def probe(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._last_probe is not None and now - self._last_probe_at < 5:
            return copy.deepcopy(self._last_probe)
        text_ready = str(self.text.get('provider') or 'qqa_persistent') == 'qqa_persistent'
        workflow = _path(self.image.get('workflow_path', '')) if self.image.get('workflow_path') else None
        workflow_ready = bool(workflow and workflow.is_file())
        endpoint_ready = False
        image_error = ''
        try:
            _json_request(
                self._comfy_url('/system_stats'),
                None,
                float(self.image.get('probe_timeout_seconds') or 3),
            )
            endpoint_ready = True
        except Exception as exc:
            image_error = exc.__class__.__name__
        voice_ready = (
            str(self.voice.get('provider') or 'windows_speech') == 'windows_speech'
            and POWERSHELL_EXE.is_file()
        )
        image_ready = (
            str(self.image.get('provider') or 'comfyui') == 'comfyui'
            and workflow_ready
            and endpoint_ready
        )
        result = {
            'text': {'provider': str(self.text.get('provider') or 'qqa_persistent'), 'ready': text_ready},
            'image': {
                'provider': str(self.image.get('provider') or 'comfyui'),
                'ready': image_ready,
                'endpoint_ready': endpoint_ready,
                'workflow_ready': workflow_ready,
                'workflow_path': str(workflow or ''),
                'error_type': image_error,
            },
            'voice': {
                'provider': str(self.voice.get('provider') or 'windows_speech'),
                'ready': voice_ready,
                'voice': str(self.voice.get('voice') or 'Microsoft Huihui Desktop'),
            },
            'activation_ready': text_ready and image_ready and voice_ready,
        }
        self._last_probe = result
        self._last_probe_at = now
        return copy.deepcopy(result)

    def status(self) -> dict[str, Any]:
        if self._last_probe is not None:
            return copy.deepcopy(self._last_probe)
        return {
            'text': {'provider': str(self.text.get('provider') or 'qqa_persistent'), 'ready': True},
            'image': {'provider': str(self.image.get('provider') or 'comfyui'), 'ready': False, 'probe_required': True},
            'voice': {
                'provider': str(self.voice.get('provider') or 'windows_speech'),
                'ready': POWERSHELL_EXE.is_file(),
            },
            'activation_ready': False,
        }

    def generate_text(self, *, prompt: str, context: dict[str, Any], memory: dict[str, Any]) -> str:
        if str(self.text.get('provider') or 'qqa_persistent') != 'qqa_persistent':
            raise MultimodalProviderError('unsupported text provider')
        from qq_agent_service.app.model_backend import generate_reply
        memories: list[str] = []
        for level in ('l2', 'l3'):
            for item in list(memory.get(level) or []):
                if isinstance(item, dict):
                    value = str(item.get('text') or item.get('summary') or '').strip()
                    if value:
                        memories.append(f'[{level.upper()}] {value}')
        current = str(prompt or '').strip()
        result = generate_reply({
            'task_type': 'multimodal_companion',
            'scene': 'group' if str(context.get('group_id') or '') else 'private',
            'user_id': str(context.get('user_id') or ''),
            'group_id': str(context.get('group_id') or ''),
            'message_id': str(context.get('message_id') or ''),
            'current_text': current,
            'text': current,
            'content': current,
            'multimodal_memory_context': '\n'.join(memories)[:2000],
        }, timeout_seconds=int(self.text.get('timeout_seconds') or 120))
        reply = str((result or {}).get('reply') or '').strip() if isinstance(result, dict) else ''
        if not reply or reply in {'NO_REPLY', '__NO_REPLY__'}:
            raise MultimodalProviderError('persistent text provider returned no reply')
        return reply

    def _workflow(self, prompt: str) -> dict[str, Any]:
        source = _path(self.image.get('workflow_path', ''))
        try:
            value = json.loads(source.read_text(encoding='utf-8'))
        except Exception as exc:
            raise MultimodalProviderError(f'cannot load ComfyUI workflow: {exc.__class__.__name__}') from exc
        if not isinstance(value, dict):
            raise MultimodalProviderError('ComfyUI workflow must be a JSON object')
        value = _replace_token(value, str(self.image.get('prompt_token') or DEFAULT_PROMPT_TOKEN), prompt)
        seed = uuid.uuid4().int % 9223372036854775807
        return _replace_token(value, str(self.image.get('seed_token') or '{{seed}}'), seed)

    def generate_image(self, *, prompt: str, context: dict[str, Any], memory: dict[str, Any]) -> str:
        submitted = _json_request(
            self._comfy_url('/prompt'),
            {'prompt': self._workflow(prompt), 'client_id': uuid.uuid4().hex},
            float(self.image.get('request_timeout_seconds') or 15),
        )
        prompt_id = str(submitted.get('prompt_id') or '').strip()
        if not prompt_id:
            raise MultimodalProviderError('ComfyUI did not return prompt_id')
        deadline = time.monotonic() + float(self.image.get('timeout_seconds') or 240)
        images: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            history = _json_request(
                self._comfy_url(f'/history/{urllib.parse.quote(prompt_id)}'),
                None,
                float(self.image.get('request_timeout_seconds') or 15),
            )
            record = history.get(prompt_id) if isinstance(history.get(prompt_id), dict) else history
            outputs = record.get('outputs') if isinstance(record.get('outputs'), dict) else {}
            allowed = {str(item) for item in list(self.image.get('output_node_ids') or [])}
            for node_id, output in outputs.items():
                if allowed and str(node_id) not in allowed:
                    continue
                if isinstance(output, dict):
                    images.extend(item for item in list(output.get('images') or []) if isinstance(item, dict))
            if images:
                break
            time.sleep(max(0.1, float(self.image.get('poll_interval_seconds') or 1)))
        if not images:
            raise MultimodalProviderError('ComfyUI generation timed out')
        selected = images[0]
        query = urllib.parse.urlencode({
            'filename': str(selected.get('filename') or ''),
            'subfolder': str(selected.get('subfolder') or ''),
            'type': str(selected.get('type') or 'output'),
        })
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(
            urllib.request.Request(self._comfy_url(f'/view?{query}'), headers={'Accept': 'image/*'}),
            timeout=float(self.image.get('download_timeout_seconds') or 60),
        ) as response:
            data = response.read()
        if not data:
            raise MultimodalProviderError('ComfyUI returned an empty image')
        self.output_root.mkdir(parents=True, exist_ok=True)
        target = self.output_root / f'image-{uuid.uuid4().hex}{Path(str(selected.get("filename") or "")).suffix or ".png"}'
        temporary = target.with_suffix(target.suffix + '.tmp')
        temporary.write_bytes(data)
        temporary.replace(target)
        return str(target)

    def synthesize_voice(self, *, text: str, context: dict[str, Any]) -> str:
        if not POWERSHELL_EXE.is_file():
            raise MultimodalProviderError('Windows Speech PowerShell is unavailable')
        content = str(text or '').strip()
        if not content:
            raise MultimodalProviderError('voice text is empty')
        self.output_root.mkdir(parents=True, exist_ok=True)
        target = self.output_root / f'voice-{uuid.uuid4().hex}.wav'
        windows_path = subprocess.run(
            ['wslpath', '-w', str(target)], check=True, capture_output=True, text=True, timeout=10
        ).stdout.strip()
        request = {
            'text': content[:max(1, int(self.voice.get('max_chars') or 1200))],
            'output_path': windows_path,
            'voice': str(self.voice.get('voice') or 'Microsoft Huihui Desktop'),
            'rate': max(-10, min(10, int(self.voice.get('rate') or 0))),
            'volume': max(0, min(100, int(self.voice.get('volume') or 100))),
        }
        encoded = base64.b64encode(_SPEECH_SCRIPT.encode('utf-16le')).decode('ascii')
        completed = subprocess.run(
            [str(POWERSHELL_EXE), '-NoLogo', '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
            input=json.dumps(request, ensure_ascii=False).encode('utf-8'),
            capture_output=True,
            timeout=float(self.voice.get('timeout_seconds') or 60),
        )
        if completed.returncode != 0 or not target.is_file() or target.stat().st_size <= 44:
            raise MultimodalProviderError('Windows Speech synthesis failed')
        return str(target)


def load_multimodal_provider_config(path: Path = PLUGIN_CONFIG_PATH) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    for entry in list(raw.get('plugins') or []):
        if isinstance(entry, dict) and str(entry.get('name') or '') == 'multimodal_companion':
            config = entry.get('config') if isinstance(entry.get('config'), dict) else {}
            return copy.deepcopy(config.get('providers') or {})
    return {}


def build_multimodal_service(path: Path = PLUGIN_CONFIG_PATH) -> ProductionMultimodalService | None:
    config = load_multimodal_provider_config(path)
    if not bool(config.get('enabled', False)):
        return None
    service = ProductionMultimodalService(config)
    service.probe()
    return service
