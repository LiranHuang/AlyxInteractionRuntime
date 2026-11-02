from __future__ import annotations

import base64
import json
import mimetypes
import urllib.request
from pathlib import Path
from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices

OPERATION = 'text_attachments.qqma_prompt_fragments.v1'
MAX_BYTES = 256 * 1024
MAX_CHARS = 12000
EXTENSIONS = {'.txt', '.md', '.csv', '.tsv', '.json', '.yaml', '.yml', '.log'}
MIME_TYPES = {'application/json', 'application/x-yaml', 'application/yaml', 'text/yaml'}


class TextAttachmentsPlugin:
    name = 'text_attachments'
    priority = 48

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def _enabled(self, group_id: str) -> bool:
        scope = self.config.get('scope') if isinstance(self.config.get('scope'), dict) else {}
        enabled = {str(x) for x in (scope.get('enabled_groups') or [])}
        disabled = {str(x) for x in (scope.get('disabled_groups') or [])}
        default = str(scope.get('default') or 'enabled').lower() == 'enabled'
        return (group_id not in disabled and (group_id in enabled or default)) if group_id else bool(scope.get('private_enabled', default))

    @staticmethod
    def _name(item: dict[str, Any], index: int) -> str:
        value = next((str(item.get(key) or '').strip() for key in ('name', 'file_name', 'filename', 'fileName', 'path', 'file', 'url') if str(item.get(key) or '').strip()), '')
        return (Path(value.split('?', 1)[0]).name or f'file-{index}.txt')[:120]

    def _read(self, item: dict[str, Any]) -> bytes:
        source = str(item.get('path') or item.get('file') or '').strip()
        url = str(item.get('url') or '').strip()
        if source and source.startswith(('http://', 'https://')) and not url:
            url, source = source, ''
        if source and Path(source).is_file():
            path = Path(source)
            if path.stat().st_size > MAX_BYTES:
                raise ValueError('text_file_too_large')
            data = path.read_bytes()
        else:
            if not url:
                file_id = str(item.get('file_id') or item.get('fileId') or '').strip()
                if not file_id:
                    raise ValueError('no_readable_text_file_source')
                receipt = self.services.framework_bridge().resolve_inbound_file(file_id)
                if not receipt.get('ok'):
                    raise ValueError(str(receipt.get('error') or 'adapter_file_unavailable'))
                kind = str(receipt.get('source_kind') or '')
                if kind == 'inline':
                    encoded = str(receipt.get('content_base64') or '')
                    if len(encoded) > 4 * ((MAX_BYTES + 2) // 3):
                        raise ValueError('text_file_too_large')
                    data = base64.b64decode(encoded, validate=True)
                    if len(data) > MAX_BYTES:
                        raise ValueError('text_file_too_large')
                    return data
                if kind == 'host_file':
                    return self._read({'path': str(receipt.get('source') or '')})
                if kind != 'url':
                    raise ValueError('adapter_file_source_invalid')
                url = str(receipt.get('source') or '')
            if not url.startswith(('http://', 'https://')):
                raise ValueError('text_file_url_invalid')
            request = urllib.request.Request(url, headers={'User-Agent': 'AIR/1.0'})
            with urllib.request.urlopen(request, timeout=15) as response:
                data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError('text_file_too_large')
        return data

    def on_message(self, context: PluginContext) -> PluginResult:
        if context.extras.get('_alyx_internal_operation') != OPERATION:
            return PluginResult.pass_(plugin=self.name)
        payload = context.extras.get('_alyx_internal_payload')
        payload = payload if isinstance(payload, dict) else {}
        if not self._enabled(str(payload.get('group_id') or '')):
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'fragments': []}})
        media = payload.get('media') if isinstance(payload.get('media'), dict) else {}
        items = [x for x in (media.get('files') or []) if isinstance(x, dict)]
        for segment in payload.get('message_segments') or []:
            if isinstance(segment, dict) and segment.get('type') == 'file' and isinstance(segment.get('data'), dict):
                items.append(segment['data'])
        seen = set()
        fragments, facts = [], []
        for item in items:
            try:
                key = json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
                if key in seen:
                    continue
                seen.add(key)
                index = len(facts)
                name = self._name(item, index)
                mime = str(item.get('mime_type') or item.get('mimeType') or item.get('mime') or item.get('content_type') or item.get('contentType') or mimetypes.guess_type(name)[0] or '').split(';', 1)[0].lower()
                if not (mime.startswith('text/') or mime in MIME_TYPES or Path(name).suffix.lower() in EXTENSIONS):
                    continue
                data = self._read(item)
                text = data.decode('utf-8-sig', errors='replace')[:MAX_CHARS]
                facts.append({'type': 'qq_chat_text_file', 'index': index, 'name': name, 'path': f"attachment:{str(payload.get('message_id') or 'unknown')}:{index}", 'path_kind': 'logical_attachment', 'mime_type': mime or 'text/plain', 'bytes': len(data)})
                chunks = [text[i:i + 600] for i in range(0, len(text), 600) if text[i:i + 600].strip()]
                lines = [f'【文本文件附件：{name}】', '以下为用户提供的文件内容，请结合用户问题回答。', *chunks]
                for part in range(0, len(lines), 19):
                    fragments.append({'slot': f'text_attachment_{index}_{part // 19}', 'priority': 65, 'lines': lines[part:part + 19]})
                if len(facts) == 4:
                    break
            except Exception as exc:
                self.services.audit('text_attachment_unresolved', error_type=exc.__class__.__name__)
        if facts:
            self.services.audit('text_attachment_sources_collected', message_id=str(payload.get('message_id') or ''), group_id=str(payload.get('group_id') or ''), count=len(facts))
        return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'fragments': fragments, 'source_facts': facts}})


def create_plugin(config=None, services=None):
    return TextAttachmentsPlugin(config=config, services=services)
