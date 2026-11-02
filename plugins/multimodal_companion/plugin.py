from __future__ import annotations

from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices


MODES = {
    '文本': 'text',
    'text': 'text',
    '图片': 'image',
    'image': 'image',
    '语音': 'voice',
    'voice': 'voice',
    '全部': 'combined',
    '组合': 'combined',
    'all': 'combined',
}


def _scope_enabled(config: dict[str, Any], context: PluginContext) -> bool:
    scope = config.get('scope') if isinstance(config.get('scope'), dict) else {}
    group_id = str(context.group_id or '').strip()
    disabled = {str(item) for item in (scope.get('disabled_groups') or [])}
    enabled = {str(item) for item in (scope.get('enabled_groups') or [])}
    if group_id and group_id in disabled:
        return False
    default = str(scope.get('default') or 'disabled').strip().lower()
    if group_id:
        return group_id in enabled or default == 'enabled'
    return bool(scope.get('private_enabled', default == 'enabled'))


class MultimodalCompanionPlugin:
    name = 'multimodal_companion'
    priority = 46

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def _parse(self, content: str) -> tuple[str, str] | None:
        prefix = str((self.config.get('commands') or {}).get('prefix') or '多模态').strip()
        text = str(content or '').strip()
        if not text.startswith(prefix):
            return None
        tail = text[len(prefix):].strip()
        if not tail:
            return '', ''
        parts = tail.split(maxsplit=1)
        mode = MODES.get(parts[0].lower())
        if not mode:
            return '', tail
        return mode, parts[1].strip() if len(parts) > 1 else ''

    def _recall(self, context: PluginContext, prompt: str) -> dict[str, Any]:
        cfg = self.config.get('memory') if isinstance(self.config.get('memory'), dict) else {}
        if not bool(cfg.get('enabled', True)) or self.services.memory is None:
            return {'l2': [], 'l3': []}
        memory = self.services.memory_service()
        l2 = memory.recall_l2(
            user_id=context.user_id,
            group_id=context.group_id,
            query=prompt,
            top_k=int(cfg.get('l2_top_k') or 4),
            min_score=0.0,
        )
        l3 = memory.recall_l3(
            user_id=context.user_id,
            group_id=context.group_id,
            query=prompt,
            top_k=int(cfg.get('l3_top_k') or 3),
        )
        return {
            'l2': list(l2.get('items') or []) if isinstance(l2, dict) else [],
            'l3': list(l3.get('items') or []) if isinstance(l3, dict) else [],
        }

    def _generate_wai_image(self, *, prompt: str) -> str:
        service = self.services.plugin_service('comfyui_wai')
        result = service.generate({
            'contract': 'multimodal_companion',
            'profile': 'general',
            'prompt': prompt,
        })
        path = str(result.get('media_path') or '').strip() if isinstance(result, dict) else ''
        if not path:
            raise RuntimeError('comfyui_wai_missing_media_path')
        return path

    def _generate_voice(self, *, text: str) -> str:
        service = self.services.plugin_service('cosyvoice_tts')
        result = service.generate({
            'contract': 'multimodal_companion',
            'text': text,
        })
        path = str(result.get('audio_path') or '').strip() if isinstance(result, dict) else ''
        if not path:
            raise RuntimeError('cosyvoice_tts_missing_audio_path')
        return path

    def on_message(self, context: PluginContext) -> PluginResult:
        parsed = self._parse(context.content)
        if parsed is None:
            return PluginResult.pass_(plugin=self.name, reason='not_multimodal')
        if not _scope_enabled(self.config, context):
            return PluginResult.pass_(plugin=self.name, reason='scope_disabled')
        mode, prompt = parsed
        if not mode:
            return PluginResult.reply_(
                '用法：多模态 文本/图片/语音/全部 <内容>',
                plugin=self.name,
                payload={'handled': True, 'multimodal_action': 'usage'},
            )
        if not prompt:
            return PluginResult.reply_(
                '请补充要生成的内容喵。',
                plugin=self.name,
                payload={'handled': True, 'multimodal_action': 'missing_prompt'},
            )
        try:
            service = self.services.multimodal_service()
            memory = self._recall(context, prompt)
            legacy_context = context.to_legacy()
            text_reply = ''
            image_path = ''
            audio_path = ''
            if mode in {'text', 'combined'}:
                text_reply = str(service.generate_text(prompt=prompt, context=legacy_context, memory=memory) or '').strip()
            if mode in {'image', 'combined'}:
                image_path = self._generate_wai_image(prompt=prompt)
            if mode == 'voice':
                voice_text = str(service.generate_text(prompt=prompt, context=legacy_context, memory=memory) or '').strip()
                audio_path = self._generate_voice(text=voice_text)
                text_reply = voice_text
            elif mode == 'combined':
                audio_path = self._generate_voice(text=text_reply)
            lines = [text_reply] if text_reply else []
            if image_path:
                lines.append(f'MEDIA:{image_path}')
            if audio_path:
                lines.append(f'AUDIO:{audio_path}')
            if not lines:
                raise RuntimeError('multimodal service returned no deliverable output')
            reply = '\n'.join(lines)
            self.services.audit(
                'multimodal_companion_generated',
                mode=mode,
                message_id=context.message_id,
                group_id=context.group_id,
                user_id=context.user_id,
                image=bool(image_path),
                voice=bool(audio_path),
            )
            return PluginResult.reply_(
                reply,
                plugin=self.name,
                payload={
                    'handled': True,
                    'reply': reply,
                    'multimodal_action': mode,
                    'image_path': image_path,
                    'audio_path': audio_path,
                },
            )
        except Exception as exc:
            self.services.audit(
                'multimodal_companion_failed',
                mode=mode,
                message_id=context.message_id,
                error_type=exc.__class__.__name__,
            )
            return PluginResult.reply_(
                f'多模态生成失败：{exc.__class__.__name__}',
                plugin=self.name,
                payload={'handled': True, 'multimodal_action': 'failed'},
            )

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        return PluginResult.pass_(plugin=self.name)

    def on_tick(self) -> None:
        return None

    def admin_action(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if action != 'probe_services':
            raise ValueError('unknown_action')
        if self.services.multimodal is None:
            return {'configured': False, 'activation_ready': False, 'memory_available': self.services.memory is not None}
        provider = getattr(self.services.multimodal, 'probe', None)
        result = provider() if callable(provider) else {'activation_ready': True}
        wai = self.services.plugin_service('comfyui_wai')
        wai_probe = wai.probe() if callable(getattr(wai, 'probe', None)) else {'ready': True}
        voice = self.services.plugin_service('cosyvoice_tts')
        voice_probe = voice.probe() if callable(getattr(voice, 'probe', None)) else {'ready': True}
        return {
            'configured': True,
            'memory_available': self.services.memory is not None,
            **(result if isinstance(result, dict) else {}),
            'image': wai_probe,
            'voice': voice_probe,
            'activation_ready': (
                bool((result or {}).get('activation_ready', True))
                and bool(wai_probe.get('ready', False))
                and bool(voice_probe.get('ready', False))
            ),
        }

    def shutdown(self) -> None:
        return None

    def admin_schema(self) -> dict[str, Any]:
        scope = self.config.get('scope') if isinstance(self.config.get('scope'), dict) else {}
        memory = self.config.get('memory') if isinstance(self.config.get('memory'), dict) else {}
        provider_status: dict[str, Any] = {'activation_ready': False}
        if self.services.multimodal is not None:
            status_provider = getattr(self.services.multimodal, 'status', None)
            if callable(status_provider):
                value = status_provider()
                if isinstance(value, dict):
                    provider_status = value
            else:
                provider_status = {'activation_ready': True}
        image_status: dict[str, Any] = {'provider': 'comfyui_wai', 'ready': False}
        voice_status: dict[str, Any] = {'provider': 'cosyvoice_tts', 'ready': False}
        try:
            image = self.services.plugin_service('comfyui_wai')
            probe = getattr(image, 'probe', None)
            if callable(probe):
                value = probe()
                if isinstance(value, dict):
                    image_status = value
        except Exception:
            pass
        try:
            voice = self.services.plugin_service('cosyvoice_tts')
            probe = getattr(voice, 'probe', None)
            if callable(probe):
                value = probe()
                if isinstance(value, dict):
                    voice_status = value
        except Exception:
            pass
        provider_status['image'] = image_status
        provider_status['voice'] = voice_status
        provider_status['activation_ready'] = (
            bool(provider_status.get('activation_ready', False))
            and bool(image_status.get('ready', False))
            and bool(voice_status.get('ready', False))
        )
        return {
            'name': self.name,
            'title': 'Multimodal Companion',
            'description': 'Text, image, voice, and combined companion workflows through plugin-owned generation services.',
            'settings': [
                {'key': 'scope.default', 'type': 'select', 'label': 'Default scope', 'options': ['disabled', 'enabled'], 'default': str(scope.get('default') or 'disabled')},
                {'key': 'scope.enabled_groups', 'type': 'group_list', 'label': 'Enabled groups', 'default': list(scope.get('enabled_groups') or [])},
                {'key': 'scope.disabled_groups', 'type': 'group_list', 'label': 'Disabled groups', 'default': list(scope.get('disabled_groups') or [])},
                {'key': 'scope.private_enabled', 'type': 'boolean', 'label': 'Enable private chat', 'default': bool(scope.get('private_enabled', False))},
                {'key': 'memory.enabled', 'type': 'boolean', 'label': 'Use memory recall', 'default': bool(memory.get('enabled', True))},
                {'key': 'memory.l2_top_k', 'type': 'number', 'label': 'L2 recall top K', 'min': 0, 'default': int(memory.get('l2_top_k') or 4)},
                {'key': 'memory.l3_top_k', 'type': 'number', 'label': 'L3 recall top K', 'min': 0, 'default': int(memory.get('l3_top_k') or 3)},
            ],
            'actions': [{'key': 'probe_services', 'label': 'Probe generation services', 'danger': False}],
            'status': {
                'configured': self.services.multimodal is not None,
                'activation_ready': bool(provider_status.get('activation_ready', False)),
                'modes': ['text', 'image', 'voice', 'combined'],
                'state_dir': str(self.services.state_dir or ''),
                'providers': provider_status,
            },
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> MultimodalCompanionPlugin:
    return MultimodalCompanionPlugin(config=config, services=services)
