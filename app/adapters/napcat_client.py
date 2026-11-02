"""Bounded OneBot v11 HTTP client owned by the NapCat adapter.

This module deliberately has no SnowLuma fallback, account-state mutation, or
provider lifecycle control.  One AIR process binds one configured NapCat
endpoint and every action is issued to that endpoint only.
"""
from __future__ import annotations

import threading
import time
from typing import Any

import httpx
import yaml

from alyx_interaction_runtime.app.config_service import get_napcat_adapter_config_path


DEFAULT_TIMEOUT_SECONDS = 12
MEDIA_TIMEOUT_SECONDS = 120
_MEDIA_SEGMENT_TYPES = frozenset({'image', 'record', 'file', 'video'})


def _segments_timeout(segments: list[dict[str, Any]]) -> int:
    return MEDIA_TIMEOUT_SECONDS if any(
        isinstance(item, dict) and str(item.get('type') or '').strip().lower() in _MEDIA_SEGMENT_TYPES
        for item in segments
    ) else DEFAULT_TIMEOUT_SECONDS


class NapCatClient:
    """One configured NapCat OneBot endpoint, with a closed action surface."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        if config is None:
            raw = yaml.safe_load(get_napcat_adapter_config_path().read_text(encoding='utf-8')) or {}
            config = raw.get('napcat') if isinstance(raw, dict) else None
        if not isinstance(config, dict):
            raise RuntimeError('napcat_config_invalid')
        endpoint = str(config.get('onebot_base') or '').strip().rstrip('/')
        if not endpoint.startswith(('http://', 'https://')):
            raise RuntimeError('napcat_onebot_base_invalid')
        self.onebot_base = endpoint
        self.access_token = str(config.get('access_token') or '').strip()
        self._background_lock = threading.Lock()

    @staticmethod
    def is_success(body: dict[str, Any], status_code: int) -> bool:
        if not 200 <= int(status_code or 0) < 300:
            return False
        if body.get('error') not in (None, '', {}):
            return False
        if 'retcode' in body:
            try:
                return int(body['retcode']) == 0
            except (TypeError, ValueError):
                return False
        return str(body.get('status') or '').strip().lower() not in {'failed', 'error'}

    def call_api(self, action: str, payload: dict[str, Any], timeout: int = DEFAULT_TIMEOUT_SECONDS) -> dict[str, Any]:
        started = time.monotonic()
        path = str(action or '').strip().lstrip('/')
        if not path:
            return {'ok': False, 'status_code': 0, 'body': {}, 'error': 'napcat_action_required', 'duration_ms': 0, 'transport': 'napcat'}
        headers = {'Content-Type': 'application/json'}
        if self.access_token:
            headers['Authorization'] = f'Bearer {self.access_token}'
        try:
            response = httpx.post(f'{self.onebot_base}/{path}', json=dict(payload or {}), headers=headers, timeout=max(1, int(timeout)), trust_env=False)
            raw = response.json() if response.content else {}
            body = raw if isinstance(raw, dict) else {}
            ok = self.is_success(body, response.status_code)
            return {'ok': ok, 'status_code': int(response.status_code), 'body': body, 'error': '' if ok else 'napcat_api_failed', 'duration_ms': int((time.monotonic() - started) * 1000), 'transport': 'napcat'}
        except Exception as exc:
            return {'ok': False, 'status_code': 0, 'body': {'error': exc.__class__.__name__}, 'error': 'napcat_api_exception', 'duration_ms': int((time.monotonic() - started) * 1000), 'transport': 'napcat'}

    def call_background_api(self, action: str, payload: dict[str, Any], timeout: int = DEFAULT_TIMEOUT_SECONDS) -> dict[str, Any]:
        with self._background_lock:
            return self.call_api(action, payload, timeout)

    def send_group_msg(self, group_id: str | int, message: Any, **_ignored: Any) -> dict[str, Any]:
        return self.call_api('send_group_msg', {'group_id': int(group_id), 'message': message})

    def send_private_msg(self, user_id: str | int, message: Any, **_ignored: Any) -> dict[str, Any]:
        return self.call_api('send_private_msg', {'user_id': int(user_id), 'message': message})

    def send_group_segments(self, group_id: str | int, segments: list[dict[str, Any]], **_ignored: Any) -> dict[str, Any]:
        return self.call_api('send_group_msg', {'group_id': int(group_id), 'message': list(segments or [])}, _segments_timeout(list(segments or [])))

    def send_private_segments(self, user_id: str | int, segments: list[dict[str, Any]], **_ignored: Any) -> dict[str, Any]:
        return self.call_api('send_private_msg', {'user_id': int(user_id), 'message': list(segments or [])}, _segments_timeout(list(segments or [])))

    def get_msg(self, message_id: str | int) -> dict[str, Any]:
        return self.call_api('get_msg', {'message_id': int(message_id)})

    def get_file(self, file_id: str) -> dict[str, Any]:
        return self.call_api('get_file', {'file_id': str(file_id or '')})

    def send_poke(self, user_id: str | int, group_id: str | int | None = None) -> dict[str, Any]:
        return self.call_api('group_poke' if group_id else 'send_poke', {'group_id': int(group_id), 'user_id': int(user_id)} if group_id else {'user_id': int(user_id)}, 5)

    def delete_msg(self, message_id: str | int, **_ignored: Any) -> dict[str, Any]:
        return self.call_api('delete_msg', {'message_id': int(message_id)}, 5)


_CLIENT: NapCatClient | None = None


def get_napcat_client() -> NapCatClient:
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = NapCatClient()
    return _CLIENT
