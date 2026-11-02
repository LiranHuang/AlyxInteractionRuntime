"""Canonical OpenAI-compatible generic API and injected-persona contract."""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse

import httpx
from alyx_interaction_runtime.app.config_service import get_state_root


_API_KEY_ENV_RE = re.compile(r'^[A-Z_][A-Z0-9_]{0,127}$')
_PERSONA_PATH_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/-]*$')
_MAX_PERSONA_CHARS = 8_000
_MIN_TIMEOUT_SECONDS = 1.0
_MAX_TIMEOUT_SECONDS = 120.0


class GenericAPIProviderError(RuntimeError):
    """A public, secret-free generic-provider failure category."""

    def __init__(self, code: str):
        self.code = str(code or 'generic_api_error')
        super().__init__(self.code)


def _config_value(config: dict[str, Any], name: str) -> Any:
    value = config.get(name)
    if value is None:
        raise GenericAPIProviderError(f'generic_api_missing_{name}')
    return value


def _persona_path(config: dict[str, Any]) -> Path:
    raw = str(config.get('persona_path') or 'state/persona/persona.md')
    if raw != raw.strip() or not _PERSONA_PATH_RE.fullmatch(raw):
        raise GenericAPIProviderError('generic_api_invalid_persona_path')
    relative = PurePosixPath(raw)
    if (
        raw != relative.as_posix()
        or len(relative.parts) < 3
        or relative.parts[:2] != ('state', 'persona')
        or any(part in {'.', '..'} for part in relative.parts)
    ):
        raise GenericAPIProviderError('generic_api_invalid_persona_path')
    state_root = (get_state_root() / 'persona').resolve()
    target = (state_root / Path(*relative.parts[2:])).resolve()
    if target.parent != state_root:
        raise GenericAPIProviderError('generic_api_invalid_persona_path')
    return target


def _persona_text(config: dict[str, Any]) -> str:
    path = _persona_path(config)
    try:
        text = path.read_text(encoding='utf-8')
    except FileNotFoundError as exc:
        raise GenericAPIProviderError('generic_api_persona_missing') from exc
    except (OSError, UnicodeError) as exc:
        raise GenericAPIProviderError('generic_api_persona_unreadable') from exc
    if not text.strip() or len(text) > _MAX_PERSONA_CHARS:
        raise GenericAPIProviderError('generic_api_persona_invalid')
    return text


def save_persona(text: str, config: dict[str, Any]) -> Path:
    """Persist one bounded custom persona atomically at the configured state path."""
    value = str(text or '')
    if not value.strip() or len(value) > _MAX_PERSONA_CHARS:
        raise GenericAPIProviderError('generic_api_persona_invalid')
    target = _persona_path(config)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=target.parent, delete=False) as handle:
        handle.write(value)
        temporary_path = Path(handle.name)
    try:
        os.replace(temporary_path, target)
    except OSError as exc:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise GenericAPIProviderError('generic_api_persona_write_failed') from exc
    return target


def _validated_config(config: dict[str, Any]) -> tuple[str, str, str, float]:
    if not isinstance(config, dict) or config.get('enabled') is not True:
        raise GenericAPIProviderError('generic_api_disabled')
    endpoint = str(_config_value(config, 'endpoint') or '').strip()
    parsed = urlparse(endpoint)
    if parsed.scheme not in {'http', 'https'} or not parsed.netloc:
        raise GenericAPIProviderError('generic_api_invalid_endpoint')
    model = str(_config_value(config, 'model') or '').strip()
    if not model or len(model) > 256:
        raise GenericAPIProviderError('generic_api_invalid_model')
    api_key_env = str(_config_value(config, 'api_key_env') or '').strip()
    if not _API_KEY_ENV_RE.fullmatch(api_key_env):
        raise GenericAPIProviderError('generic_api_invalid_api_key_env')
    api_key = str(os.environ.get(api_key_env) or '').strip()
    if not api_key:
        raise GenericAPIProviderError('generic_api_key_unavailable')
    try:
        timeout_seconds = float(config.get('timeout_seconds', 45))
    except (TypeError, ValueError) as exc:
        raise GenericAPIProviderError('generic_api_invalid_timeout') from exc
    if not _MIN_TIMEOUT_SECONDS <= timeout_seconds <= _MAX_TIMEOUT_SECONDS:
        raise GenericAPIProviderError('generic_api_invalid_timeout')
    return endpoint, model, api_key, timeout_seconds


def _validated_request(request: dict[str, Any]) -> tuple[str, str]:
    if not isinstance(request, dict):
        raise GenericAPIProviderError('generic_api_invalid_request')
    system_prompt = str(request.get('system_prompt') or '').strip()
    user_prompt = str(request.get('user_prompt') or '').strip()
    if not system_prompt or not user_prompt:
        raise GenericAPIProviderError('generic_api_invalid_request')
    return system_prompt, user_prompt


def generate_reply(request: dict[str, Any], config: dict[str, Any]) -> str:
    """Call one OpenAI-compatible chat-completions endpoint with injected persona."""
    endpoint, model, api_key, timeout_seconds = _validated_config(config)
    system_prompt, user_prompt = _validated_request(request)
    persona = _persona_text(config)
    body = {
        'model': model,
        'messages': [
            {'role': 'system', 'content': f'{system_prompt}\n\nPersona:\n{persona}'},
            {'role': 'user', 'content': user_prompt},
        ],
    }
    try:
        with httpx.Client(timeout=timeout_seconds) as client:
            response = client.post(endpoint, json=body, headers={'Authorization': f'Bearer {api_key}'})
            response.raise_for_status()
            payload = response.json()
    except httpx.TimeoutException as exc:
        raise GenericAPIProviderError('generic_api_timeout') from exc
    except httpx.HTTPError as exc:
        raise GenericAPIProviderError('generic_api_transport_error') from exc
    except (TypeError, ValueError) as exc:
        raise GenericAPIProviderError('generic_api_invalid_response') from exc
    choices = payload.get('choices') if isinstance(payload, dict) else None
    first = choices[0] if isinstance(choices, list) and choices else None
    message = first.get('message') if isinstance(first, dict) else None
    content = message.get('content') if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise GenericAPIProviderError('generic_api_invalid_response')
    return content
