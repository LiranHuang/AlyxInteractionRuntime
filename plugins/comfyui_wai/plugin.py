from __future__ import annotations

import copy
import json
import mimetypes
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices


SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
DEFAULT_OUTPUT_ROOT = SERVICE_ROOT / 'state/plugins/comfyui_wai/generated'


class ComfyUIWAIError(RuntimeError):
    """A caller-safe failure from the one WAI submission owner."""


def _path(value: Any, fallback: Path) -> Path:
    text = str(value or '').strip()
    if not text:
        return fallback
    candidate = Path(text).expanduser()
    return candidate if candidate.is_absolute() else (SERVICE_ROOT.parent / candidate)


def _json_request(url: str, payload: dict[str, Any] | None, timeout_seconds: float) -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode('utf-8')
    request = urllib.request.Request(
        url,
        data=data,
        headers={'Accept': 'application/json', 'Content-Type': 'application/json; charset=utf-8'} if data is not None else {'Accept': 'application/json'},
        method='POST' if data is not None else 'GET',
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout_seconds) as response:
            parsed = json.loads(response.read().decode('utf-8', errors='replace'))
    except Exception as exc:
        raise ComfyUIWAIError(f'comfyui_request_failed:{exc.__class__.__name__}') from exc
    if not isinstance(parsed, dict):
        raise ComfyUIWAIError('comfyui_response_not_object')
    return parsed


def _replace_token(value: Any, token: str, replacement: Any) -> Any:
    if isinstance(value, dict):
        return {key: _replace_token(item, token, replacement) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace_token(item, token, replacement) for item in value]
    if isinstance(value, str) and value == token:
        return replacement
    if isinstance(value, str):
        return value.replace(token, str(replacement))
    return value


def _merge_prompt_terms(*values: Any) -> str:
    terms: list[str] = []
    seen: set[str] = set()
    for value in values:
        for item in str(value or '').split(','):
            term = ' '.join(item.split())
            key = term.casefold()
            if not term or key in seen:
                continue
            seen.add(key)
            terms.append(term)
    return ', '.join(terms)


class ComfyUIWAIService:
    """Plugin-owned WAI submission API for all AIR and QQMA callers."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = copy.deepcopy(config or {})
        self._last_probe: dict[str, Any] | None = None
        self._last_probe_at = 0.0

    def _url(self, path: str) -> str:
        base = str(self.config.get('base_url') or 'http://127.0.0.1:8188').rstrip('/')
        return f'{base}/{path.lstrip("/")}'

    def _profiles(self) -> dict[str, dict[str, Any]]:
        raw = self.config.get('profiles') if isinstance(self.config.get('profiles'), dict) else {}
        return {str(name): dict(value) for name, value in raw.items() if isinstance(value, dict)}

    def _profile(self, request: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        profile_name = str(request.get('profile') or self.config.get('default_profile') or 'general').strip()
        profile = self._profiles().get(profile_name)
        if profile is None:
            raise ComfyUIWAIError(f'unsupported_wai_profile:{profile_name}')
        return profile_name, profile

    def _workflow(self, *, profile: dict[str, Any], prompt: str, negative_prompt: str, seed: int, width: int, height: int, filename_prefix: str) -> dict[str, Any]:
        source = _path(profile.get('workflow_path') or self.config.get('workflow_path'), SERVICE_ROOT / 'config/comfyui/wai_api.json')
        try:
            workflow = json.loads(source.read_text(encoding='utf-8'))
        except Exception as exc:
            raise ComfyUIWAIError(f'wai_workflow_unavailable:{exc.__class__.__name__}') from exc
        if not isinstance(workflow, dict):
            raise ComfyUIWAIError('wai_workflow_not_object')
        replacements = {
            '{{prompt}}': prompt,
            '{{negative_prompt}}': negative_prompt,
            '{{seed}}': seed,
            '{{width}}': width,
            '{{height}}': height,
            '{{filename_prefix}}': filename_prefix,
            '{{checkpoint}}': str(profile.get('checkpoint') or self.config.get('checkpoint') or '').strip(),
            '{{steps}}': int(profile.get('steps') or self.config.get('steps') or 28),
            '{{cfg}}': float(profile.get('cfg') or self.config.get('cfg') or 6),
        }
        for token, replacement in replacements.items():
            workflow = _replace_token(workflow, token, replacement)
        return workflow

    def _allowed_output_root(self, target: Path) -> Path:
        raw_roots = self.config.get('allowed_output_roots') if isinstance(self.config.get('allowed_output_roots'), list) else []
        roots = [_path(value, DEFAULT_OUTPUT_ROOT).resolve() for value in raw_roots]
        if not roots:
            roots = [DEFAULT_OUTPUT_ROOT.resolve()]
        resolved = target.resolve()
        if not any(resolved == root or root in resolved.parents for root in roots):
            raise ComfyUIWAIError('wai_output_directory_not_allowed')
        return resolved

    def probe(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._last_probe is not None and now - self._last_probe_at < 5:
            return copy.deepcopy(self._last_probe)
        workflow = _path(self.config.get('workflow_path'), SERVICE_ROOT / 'config/comfyui/wai_api.json')
        endpoint_ready = False
        error_type = ''
        try:
            _json_request(self._url('/system_stats'), None, float(self.config.get('probe_timeout_seconds') or 3))
            endpoint_ready = True
        except Exception as exc:
            error_type = exc.__class__.__name__
        result = {
            'provider': 'comfyui_wai',
            'ready': bool(endpoint_ready and workflow.is_file() and self._profiles()),
            'endpoint_ready': endpoint_ready,
            'workflow_ready': workflow.is_file(),
            'profiles': sorted(self._profiles()),
            'error_type': error_type,
        }
        self._last_probe = result
        self._last_probe_at = now
        return copy.deepcopy(result)

    def generate(self, request: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(request, dict):
            raise ComfyUIWAIError('wai_request_must_be_object')
        contract = str(request.get('contract') or '').strip()
        if not contract:
            raise ComfyUIWAIError('wai_request_contract_required')
        prompt = str(request.get('prompt') or '').strip()
        if not prompt:
            raise ComfyUIWAIError('wai_request_prompt_required')
        if len(prompt) > 8000:
            raise ComfyUIWAIError('wai_request_prompt_too_long')
        profile_name, profile = self._profile(request)
        identity = str(profile.get('identity_prompt') or '').strip()
        suffix = str(profile.get('positive_suffix') or '').strip()
        final_prompt = ', '.join(part for part in (identity, prompt, suffix) if part)
        negative_prompt = _merge_prompt_terms(profile.get('negative_prompt'), request.get('negative_prompt'))
        width = max(64, min(2048, int(request.get('width') or profile.get('width') or 832)))
        height = max(64, min(2048, int(request.get('height') or profile.get('height') or 1216)))
        output_dir = self._allowed_output_root(_path(request.get('output_dir'), _path(profile.get('output_dir'), DEFAULT_OUTPUT_ROOT)))
        output_dir.mkdir(parents=True, exist_ok=True)
        filename_prefix = str(request.get('filename_prefix') or profile.get('filename_prefix') or f'alyx_{contract}').strip()
        if not filename_prefix or any(char in filename_prefix for char in '/\\'):
            raise ComfyUIWAIError('wai_filename_prefix_invalid')
        requested_seed = request.get('seed')
        seed = int(requested_seed) if requested_seed not in (None, '') else uuid.uuid4().int % 9223372036854775807
        submitted = _json_request(
            self._url('/prompt'),
            {'prompt': self._workflow(profile=profile, prompt=final_prompt, negative_prompt=negative_prompt, seed=seed, width=width, height=height, filename_prefix=filename_prefix), 'client_id': uuid.uuid4().hex},
            float(self.config.get('request_timeout_seconds') or 15),
        )
        prompt_id = str(submitted.get('prompt_id') or '').strip()
        if not prompt_id:
            raise ComfyUIWAIError('comfyui_prompt_id_missing')
        deadline = time.monotonic() + float(request.get('timeout_seconds') or self.config.get('timeout_seconds') or 240)
        images: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            history = _json_request(self._url(f'/history/{urllib.parse.quote(prompt_id)}'), None, float(self.config.get('request_timeout_seconds') or 15))
            record = history.get(prompt_id) if isinstance(history.get(prompt_id), dict) else history
            outputs = record.get('outputs') if isinstance(record.get('outputs'), dict) else {}
            for output in outputs.values():
                if isinstance(output, dict):
                    images.extend(item for item in list(output.get('images') or []) if isinstance(item, dict))
            if images:
                break
            time.sleep(max(0.05, float(self.config.get('poll_interval_seconds') or 1)))
        if not images:
            raise ComfyUIWAIError('comfyui_generation_timed_out')
        selected = images[0]
        query = urllib.parse.urlencode({'filename': str(selected.get('filename') or ''), 'subfolder': str(selected.get('subfolder') or ''), 'type': str(selected.get('type') or 'output')})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        download_timeout = max(0.05, float(self.config.get('download_timeout_seconds') or 60))
        download_deadline = time.monotonic() + download_timeout
        data = b''
        last_download_error = ''
        while True:
            remaining = download_deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                with opener.open(
                    urllib.request.Request(self._url(f'/view?{query}'), headers={'Accept': 'image/*'}),
                    timeout=min(download_timeout, remaining),
                ) as response:
                    data = response.read()
                break
            except urllib.error.HTTPError as exc:
                last_download_error = exc.__class__.__name__
                if exc.code != 404:
                    raise ComfyUIWAIError(f'comfyui_download_failed:{last_download_error}') from exc
                remaining_after_failure = download_deadline - time.monotonic()
                if remaining_after_failure <= 0:
                    break
                time.sleep(min(max(0.05, float(self.config.get('poll_interval_seconds') or 1)), remaining_after_failure))
            except Exception as exc:
                raise ComfyUIWAIError(f'comfyui_download_failed:{exc.__class__.__name__}') from exc
        if not data and last_download_error:
            raise ComfyUIWAIError(f'comfyui_download_failed:{last_download_error}')
        if not data:
            raise ComfyUIWAIError('comfyui_image_empty')
        suffix = Path(str(selected.get('filename') or '')).suffix or '.png'
        target = output_dir / f'{filename_prefix}-{uuid.uuid4().hex}{suffix}'
        temporary = target.with_suffix(target.suffix + '.tmp')
        temporary.write_bytes(data)
        temporary.replace(target)
        return {
            'ok': True,
            'contract': contract,
            'profile': profile_name,
            'prompt_id': prompt_id,
            'media_path': str(target),
            'mime_type': mimetypes.guess_type(str(target))[0] or 'image/png',
            'seed': seed,
        }


class ComfyUIWAIPlugin:
    name = 'comfyui_wai'
    priority = 44

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        self.service = ComfyUIWAIService(self.config)

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def _generate_decision(self, payload: dict[str, Any]) -> dict[str, Any]:
        request = payload.get('request')
        try:
            generated = self.service.generate(dict(request) if isinstance(request, dict) else {})
        except (ValueError, ComfyUIWAIError) as exc:
            return {'outcome': 'rejected', 'detail': str(exc)[:200]}
        except Exception as exc:
            self.services.audit('comfyui_wai_generation_failed', error_type=exc.__class__.__name__)
            return {'outcome': 'failed'}
        if not isinstance(generated, dict):
            self.services.audit('comfyui_wai_generation_failed', error_type='plugin_result_invalid')
            return {'outcome': 'failed'}
        return {'outcome': 'success', 'result': dict(generated)}

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_alyx_internal_operation') or '')
        if operation in {'comfyui_wai.generate.v1', 'comfyui_wai.http_generate.v1'}:
            payload = context.extras.get('_alyx_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            decision = self._generate_decision(payload)
            if operation == 'comfyui_wai.http_generate.v1':
                outcome = str(decision.get('outcome') or '')
                if outcome == 'success' and isinstance(decision.get('result'), dict):
                    result = dict(decision['result'])
                    self.services.audit('comfyui_wai_http_finished', contract=str(result.get('contract') or '')[:80])
                    return PluginResult.reply_('', plugin=self.name, payload={
                        'comfyui_wai_operation': operation,
                        'decision': {'outcome': 'http_success', 'status': 200, 'body': result},
                    })
                if outcome == 'rejected' and isinstance(decision.get('detail'), str):
                    detail = str(decision['detail'])[:200]
                    self.services.audit('comfyui_wai_http_rejected', detail=detail)
                    return PluginResult.reply_('', plugin=self.name, payload={
                        'comfyui_wai_operation': operation,
                        'decision': {'outcome': 'http_rejected', 'status': 400, 'detail': detail},
                    })
                self.services.audit('comfyui_wai_http_failed')
                return PluginResult.reply_('', plugin=self.name, payload={
                    'comfyui_wai_operation': operation,
                    'decision': {'outcome': 'http_failed', 'status': 502, 'detail': 'comfyui_wai_generation_failed'},
                })
            if decision.get('outcome') == 'rejected' and isinstance(decision.get('detail'), str):
                return PluginResult.reply_('', plugin=self.name, payload={
                    'comfyui_wai_operation': operation,
                    'decision': {'outcome': 'rejected', 'detail': str(decision['detail'])[:200]},
                })
            if decision.get('outcome') != 'success' or not isinstance(decision.get('result'), dict):
                return PluginResult.reply_('', plugin=self.name, payload={
                    'comfyui_wai_operation': operation,
                    'decision': {'outcome': 'failed'},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'comfyui_wai_operation': operation,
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
            'title': 'ComfyUI WAI',
            'description': 'Sole AIR-owned WAI/ComfyUI submission service for QQMA and AIR callers.',
            'settings': [],
            'actions': [{'key': 'probe', 'label': 'Probe ComfyUI WAI', 'danger': False}],
            'status': self.service.probe(),
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> ComfyUIWAIPlugin:
    return ComfyUIWAIPlugin(config=config, services=services)
