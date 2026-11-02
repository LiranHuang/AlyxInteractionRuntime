from __future__ import annotations

import copy
import time
from typing import Any

import yaml

class MultimodalProviderError(RuntimeError):
    pass


class ProductionMultimodalService:
    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = copy.deepcopy(config or {})
        self.text = self.config.get('text') if isinstance(self.config.get('text'), dict) else {}
        self._last_probe: dict[str, Any] | None = None
        self._last_probe_at = 0.0

    def probe(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._last_probe is not None and now - self._last_probe_at < 5:
            return copy.deepcopy(self._last_probe)
        text_ready = str(self.text.get('provider') or 'alyx_persistent') == 'alyx_persistent'
        result = {
            'text': {'provider': str(self.text.get('provider') or 'alyx_persistent'), 'ready': text_ready},
            'activation_ready': text_ready,
        }
        self._last_probe = result
        self._last_probe_at = now
        return copy.deepcopy(result)

    def status(self) -> dict[str, Any]:
        if self._last_probe is not None:
            return copy.deepcopy(self._last_probe)
        return {
            'text': {'provider': str(self.text.get('provider') or 'alyx_persistent'), 'ready': True},
            'activation_ready': True,
        }

    def generate_text(self, *, prompt: str, context: dict[str, Any], memory: dict[str, Any]) -> str:
        if str(self.text.get('provider') or 'alyx_persistent') != 'alyx_persistent':
            raise MultimodalProviderError('unsupported text provider')
        from alyx_interaction_runtime.app.model_backend import generate_reply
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


def load_multimodal_provider_config(path: Any | None = None) -> dict[str, Any]:
    if path is None:
        from alyx_interaction_runtime.app.config_service import resolve_plugin_config_path
        path = resolve_plugin_config_path()
    raw = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    for entry in list(raw.get('plugins') or []):
        if isinstance(entry, dict) and str(entry.get('name') or '') == 'multimodal_companion':
            config = entry.get('config') if isinstance(entry.get('config'), dict) else {}
            return copy.deepcopy(config.get('providers') or {})
    return {}


def build_multimodal_service(path: Any | None = None) -> ProductionMultimodalService | None:
    config = load_multimodal_provider_config(path)
    if not bool(config.get('enabled', False)):
        return None
    service = ProductionMultimodalService(config)
    service.probe()
    return service
