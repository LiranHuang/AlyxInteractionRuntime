from __future__ import annotations

from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from qq_agent_service.app.qqma_memory_v2.alyx_wardrobe import apply_wardrobe_update


QQMA_WARDROBE_METADATA_OPERATION = 'persona_progression.apply_qqma_wardrobe_metadata.v1'
QQMA_POSSIBLE_SCENE_METADATA_OPERATION = 'persona_progression.apply_qqma_possible_scene_metadata.v1'


class PersonaProgressionPlugin:
    """Canonical target-only owner for post-QQMA persona state projections."""

    name = 'persona_progression'
    priority = 60

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_qqa_internal_operation') or '').strip()
        if operation not in {QQMA_WARDROBE_METADATA_OPERATION, QQMA_POSSIBLE_SCENE_METADATA_OPERATION}:
            return PluginResult.pass_(plugin=self.name, reason='target_operation_required')

        payload = context.extras.get('_qqa_internal_payload')
        payload = payload if isinstance(payload, dict) else {}
        if operation == QQMA_POSSIBLE_SCENE_METADATA_OPERATION:
            return self._apply_possible_scene_metadata(payload)
        return self._apply_wardrobe_metadata(payload)

    def _apply_wardrobe_metadata(self, payload: dict[str, Any]) -> PluginResult:
        try:
            result = apply_wardrobe_update(
                update=payload.get('update'),
                approved_by_user_id=payload.get('approved_by_user_id'),
                approval_source_message_id=payload.get('approval_source_message_id'),
            )
        except Exception as exc:
            return PluginResult.reply_('', plugin=self.name, payload={
                'decision': {'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}'},
            })
        if not isinstance(result, dict):
            return PluginResult.reply_('', plugin=self.name, payload={
                'decision': {'outcome': 'failed', 'error': 'invalid_wardrobe_projection_result'},
            })
        return PluginResult.reply_('', plugin=self.name, payload={
            'decision': {'outcome': 'applied', 'result': dict(result)},
        })

    def _apply_possible_scene_metadata(self, payload: dict[str, Any]) -> PluginResult:
        from qq_agent_service.app.qqma_memory_v2.build_l1_packet import update_possible_scene

        try:
            result = update_possible_scene(
                user_id=payload.get('user_id'),
                group_id=payload.get('group_id'),
                scene=payload.get('scene'),
                source_message_id=payload.get('source_message_id'),
            )
        except Exception as exc:
            return PluginResult.reply_('', plugin=self.name, payload={
                'decision': {'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}'},
            })
        if not isinstance(result, dict):
            return PluginResult.reply_('', plugin=self.name, payload={
                'decision': {'outcome': 'failed', 'error': 'invalid_possible_scene_projection_result'},
            })
        return PluginResult.reply_('', plugin=self.name, payload={
            'decision': {'outcome': 'applied', 'result': dict(result)},
        })

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_tick(self) -> None:
        return None

    def shutdown(self) -> None:
        return None


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> PersonaProgressionPlugin:
    return PersonaProgressionPlugin(config=config, services=services)
