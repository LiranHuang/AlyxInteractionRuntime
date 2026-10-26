from __future__ import annotations

import re
from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from qq_agent_service.app.acl import is_system_master
from qq_agent_service.app.qqma_memory_v2.alyx_wardrobe import apply_wardrobe_update
from qq_agent_service.app import cat_feeding
from qq_agent_service.app.user_profile_service import (
    apply_affinity_delta,
    get_affinity_context,
    get_affinity_status_text,
    get_memory_album_text,
    get_weekly_settlement_text,
    is_affinity_external_query_protected,
    load_user_profile,
    reset_affinity,
    set_affinity_score,
)


QQMA_WARDROBE_METADATA_OPERATION = 'persona_progression.apply_qqma_wardrobe_metadata.v1'
QQMA_POSSIBLE_SCENE_METADATA_OPERATION = 'persona_progression.apply_qqma_possible_scene_metadata.v1'
QQMA_AFFINITY_METADATA_OPERATION = 'persona_progression.apply_qqma_affinity_metadata.v1'
AFFINITY_COMMAND_OPERATION = 'persona_progression.affinity_command.v1'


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
        if operation not in {
            QQMA_WARDROBE_METADATA_OPERATION,
            QQMA_POSSIBLE_SCENE_METADATA_OPERATION,
            QQMA_AFFINITY_METADATA_OPERATION,
            AFFINITY_COMMAND_OPERATION,
        }:
            return PluginResult.pass_(plugin=self.name, reason='target_operation_required')

        payload = context.extras.get('_qqa_internal_payload')
        payload = payload if isinstance(payload, dict) else {}
        if operation == QQMA_POSSIBLE_SCENE_METADATA_OPERATION:
            return self._apply_possible_scene_metadata(payload)
        if operation == QQMA_AFFINITY_METADATA_OPERATION:
            return self._apply_affinity_metadata(payload)
        if operation == AFFINITY_COMMAND_OPERATION:
            try:
                return self._handle_affinity_command(payload)
            except Exception as exc:
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                    'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}',
                }})
        return self._apply_wardrobe_metadata(payload)

    def _handle_affinity_command(self, payload: dict[str, Any]) -> PluginResult:
        """Own affinity command grammar, policy, state changes, and exact replies."""
        content = ' '.join(str(payload.get('content') or '').strip().split())
        actor_user_id = str(payload.get('actor_user_id') or '').strip()
        target_user_id = str(payload.get('target_user_id') or '').strip()
        target_display_name = ' '.join(str(payload.get('target_display_name') or target_user_id).strip().split())[:80]

        if content in {'查看我的好感度', '我的好感度'}:
            return self._affinity_command_reply(get_affinity_status_text(actor_user_id, include_score=False))
        if content in {'回忆', '查看回忆', '/回忆', '回忆册', '我的回忆册', '查看回忆册'}:
            return self._affinity_command_reply(get_memory_album_text(actor_user_id))
        if content in {'本周结算', '章节结算', '周结算'}:
            return self._affinity_command_reply(get_weekly_settlement_text(actor_user_id))

        if target_user_id and re.search(r'查看.*好感度', content):
            if not is_system_master(actor_user_id):
                return self._affinity_command_reply('该命令仅 system master 可用喵。')
            if is_affinity_external_query_protected(target_user_id):
                return self._affinity_command_reply('这个用户的好感度不支持被“他的好感度”查询喵。')
            return self._affinity_command_reply(
                get_affinity_status_text(target_user_id, include_score=True, display_name=target_display_name),
            )

        adjust = re.search(r'调整\s*@?\S+\s*好感度\s*([+-]?\d{1,3})(?:\s+原因\s*(.+))?$', content)
        if adjust and target_user_id:
            if not is_system_master(actor_user_id):
                return self._affinity_command_reply('该命令仅 system master 可用喵。')
            profile = load_user_profile(target_user_id)
            affinity = get_affinity_context(profile)
            new_score = int(affinity.get('score', 50) or 50) + int(adjust.group(1))
            result = set_affinity_score(
                target_user_id,
                new_score,
                reason=str(adjust.group(2) or '').strip(),
                operator_user_id=actor_user_id,
            )
            if not bool(result.get('updated')):
                return self._affinity_command_reply('调整失败喵。')
            return self._affinity_command_reply(
                f"已调整好感度：{result.get('old_score')} -> {result.get('new_score')} ({result.get('level')})",
            )

        if target_user_id and re.search(r'重置\s*@?\S+\s*好感度$', content):
            if not is_system_master(actor_user_id):
                return self._affinity_command_reply('该命令仅 system master 可用喵。')
            result = reset_affinity(target_user_id, operator_user_id=actor_user_id)
            return self._affinity_command_reply(
                f"已重置好感度到 {result.get('new_score', 50)} ({result.get('level', 'neutral')})",
            )

        command_hint = ('好感度' in content) or content in {
            '回忆', '查看回忆', '/回忆', '回忆册', '我的回忆册', '查看回忆册', '本周结算', '章节结算', '周结算',
        }
        if command_hint and (content.startswith('查看') or content.startswith('调整') or content.startswith('重置')) and not target_user_id:
            return self._affinity_command_reply('请先 @目标用户喵。')
        return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'pass'}})

    def _affinity_command_reply(self, reply: str) -> PluginResult:
        return PluginResult.reply_('', plugin=self.name, payload={'decision': {
            'outcome': 'handled', 'reply': str(reply or ''),
        }})

    def _apply_affinity_metadata(self, payload: dict[str, Any]) -> PluginResult:
        """Own QQMA affinity policy and persistence without mutating caller metadata."""
        affinity = payload.get('affinity') if isinstance(payload.get('affinity'), dict) else None
        user_id = str(payload.get('user_id') or '').strip()
        group_id = str(payload.get('group_id') or '').strip()
        source = payload.get('source') if isinstance(payload.get('source'), dict) else {}
        message_id = str(source.get('message_id') or '').strip()
        effective_affinity = dict(affinity or {})
        received_progress = effective_affinity.get(
            'chapter_progress_delta', effective_affinity.get('progress_delta', None),
        )
        suppression = {
            'suppressed': False,
            'reason': '',
            'targets': [],
            'current_chapter': None,
            'current_progress': None,
        }
        # Router intentionally dispatches an explicit empty mapping as a
        # defaulted affinity event.  Only an absent/non-mapping payload is a
        # no-op; mirror retains its own falsey-mapping early return upstream.
        if affinity is None or not user_id:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'applied',
                'result': {'updated': False, 'reason': 'missing_affinity_or_user'},
                'effective_affinity': effective_affinity,
                'received_chapter_progress_delta': received_progress,
                'suppression': suppression,
            }})
        item_changes = payload.get('item_changes')
        item_targets = cat_feeding.item_story_targets_from_changes(item_changes)
        has_progress = (
            effective_affinity.get('chapter_progress_delta') is not None
            or effective_affinity.get('progress_delta') is not None
        )
        if item_targets and not isinstance(effective_affinity.get('chapter_unlock'), dict) and has_progress:
            try:
                current_profile = load_user_profile(user_id)
                current_affinity = current_profile.get('affinity') if isinstance(current_profile.get('affinity'), dict) else {}
                current_chapter = int(current_affinity.get('chapter', 1) or 1)
                current_progress = int(current_affinity.get('chapter_progress', 0) or 0)
            except Exception:
                current_chapter, current_progress = 1, 0
            story_decision = cat_feeding.item_story_progress_decision(item_changes, current_progress=current_progress)
            suppression.update({
                'suppressed': not bool(story_decision.get('allowed')),
                'reason': str(story_decision.get('reason') or '') if not bool(story_decision.get('allowed')) else '',
                'targets': list(story_decision.get('targets') or []),
                'current_chapter': current_chapter,
                'current_progress': current_progress,
            })
            if suppression['suppressed']:
                effective_affinity['chapter_progress_delta'] = None
                effective_affinity['progress_delta'] = None
                effective_affinity['scene_id'] = ''
        try:
            result = apply_affinity_delta(
                user_id=user_id,
                delta=effective_affinity.get('delta', effective_affinity.get('delta_affinity', 0)),
                delta_affinity=effective_affinity.get('delta_affinity', effective_affinity.get('delta', 0)),
                delta_trust=effective_affinity.get('delta_trust', 0),
                event_type=str(effective_affinity.get('event_type', 'casual') or 'casual'),
                scene_id=str(effective_affinity.get('scene_id', '') or ''),
                branch_flag=str(effective_affinity.get('branch_flag', '') or ''),
                chapter_progress_delta=effective_affinity.get('chapter_progress_delta', effective_affinity.get('progress_delta', None)),
                confidence=effective_affinity.get('confidence', 0.5),
                reason_tag=str(effective_affinity.get('reason_tag', 'unclear') or 'unclear'),
                reason=str(payload.get('reason') or ''),
                key_memory=str(effective_affinity.get('key_memory', '') or ''),
                key_memories=effective_affinity.get('key_memories') if isinstance(effective_affinity.get('key_memories'), list) else [],
                item_changes=item_changes,
                chapter_unlock=effective_affinity.get('chapter_unlock') if isinstance(effective_affinity.get('chapter_unlock'), dict) else {},
                group_id=group_id,
                message_id=message_id,
            )
        except Exception as exc:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}',
            }})
        if not isinstance(result, dict):
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'failed', 'error': 'invalid_affinity_projection_result',
            }})
        return PluginResult.reply_('', plugin=self.name, payload={'decision': {
            'outcome': 'applied',
            'result': dict(result),
            'effective_affinity': effective_affinity,
            'received_chapter_progress_delta': received_progress,
            'suppression': suppression,
        }})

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
