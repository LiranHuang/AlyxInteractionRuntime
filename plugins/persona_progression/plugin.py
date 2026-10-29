from __future__ import annotations

import re
import json
from pathlib import Path
from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from qq_agent_service.app.acl import is_system_master
from qq_agent_service.app.snowluma_account_runtime import is_bot_user_id
from qq_agent_service.app.snowluma_client import get_snowluma_client
from plugins.persona_progression.wardrobe import apply_wardrobe_update, get_wardrobe_state
from plugins.persona_progression.profile_service import PersonaProfileService
from plugins.persona_progression import sticker_presentation
from plugins.economy import cat_feeding
from plugins.persona_progression.profile_state import (
    CHAPTER_STORYLINE,
    MAX_CHAPTER_PROGRESS_DELTA,
    get_affinity_context,
    load_user_profile,
)


QQMA_WARDROBE_METADATA_OPERATION = 'persona_progression.apply_qqma_wardrobe_metadata.v1'
QQMA_POSSIBLE_SCENE_METADATA_OPERATION = 'persona_progression.apply_qqma_possible_scene_metadata.v1'
QQMA_AFFINITY_METADATA_OPERATION = 'persona_progression.apply_qqma_affinity_metadata.v1'
AFFINITY_COMMAND_OPERATION = 'persona_progression.affinity_command.v1'
NON_AT_AFFINITY_SELF_SERVICE_OPERATION = 'persona_progression.non_at_affinity_self_service.v1'
QQMA_PROMPT_FRAGMENTS_OPERATION = 'persona_progression.qqma_prompt_fragments.v1'
QQMA_IDENTITY_AUGMENTATION_OPERATION = 'persona_progression.qqma_identity_augmentation.v1'
QQMA_CUTSCENE_OPERATION = 'persona_progression.generate_qqma_cutscene.v1'
QQMA_OUTPUT_SCENE_WARDROBE_OPERATION = 'persona_progression.qqma_output_scene_wardrobe.v1'
QQMA_OUTPUT_AFFINITY_OPERATION = 'persona_progression.qqma_output_affinity.v1'
RECORD_USER_SEEN_OPERATION = 'persona_progression.record_user_seen.v1'
CHAPTER_UNLOCK_NOTICE_OPERATION = 'persona_progression.chapter_unlock_notice.v1'
OUTBOUND_PRESENTATION_TOKEN_OPERATION = 'persona_progression.resolve_outbound_presentation_token.v1'
IDENTITY_PROFILE_OPERATION = 'persona_progression.identity_profile.v1'
CUTSCENE_TIMEOUT_SECONDS = 240
CUTSCENE_OUTPUT_DIR = Path(__file__).resolve().parents[2] / 'qq_agent_service' / 'assets' / 'nfsw_image'
_WARDROBE_DETAIL_MARKERS = (
    '换装', '换衣', '衣服', '衣柜', '服饰', '穿什么', '穿上', '换成',
    '裙', '上衣', '毛衣', '制服', '睡衣', '泳装', '比基尼', 'outfit',
)
_AFFINITY_DETAIL_MARKERS = (
    '剧情', '章节', '解锁', '印象画', '图片', '照片', '画', '投喂', '喂', '礼物',
    '好感', '信任', '关系', '亲密', '成人', '色图', '涩图',
)
_AFFINITY_VISIBLE_DISPLAY_RE = re.compile(
    r'\s*[（(]\s*(?:好感度\s*[:：]\s*(?:\d+|不可见)\s*(?:[,，|｜]\s*[^）)]{1,20})?|关系\s*[:：]\s*[^｜|）)]{1,20}\s*[｜|]\s*好感度\s*(?:\d+|不可见))\s*[）)](?:\s*今日\s*[+-]?\d+)?\s*$'
)


def _json_mapping(value: Any) -> dict[str, Any] | None:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            return None
    return dict(value) if isinstance(value, dict) else None


def _bounded_string_list(value: Any, *, limit: int, item_limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = str(item or '').strip()[:item_limit]
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _normalize_qqma_scene(value: Any) -> dict[str, Any] | None:
    """Persona-owned schema for the model's scene and wardrobe proposal."""
    raw = _json_mapping(value)
    if raw is None:
        return None
    current = raw.get('current') if isinstance(raw.get('current'), dict) else raw
    try:
        number = int(current.get('number', 1))
        confidence = float(current.get('confidence'))
    except (TypeError, ValueError):
        return None
    if not 1 <= number <= 3:
        return None
    out: dict[str, Any] = {
        'number': number,
        'text': str(current.get('text') if 'text' in current else current.get('scene') or '').strip()[:160],
        'confidence': max(0.0, min(1.0, confidence)),
    }
    candidate = raw.get('outfit')
    if isinstance(candidate, dict):
        action = str(candidate.get('action') or '').strip().lower()[:40]
        if action in {'add', 'add_and_set_current', 'set_current'}:
            outfit: dict[str, Any] = {'action': action}
            for source, target, limit in (
                ('id', 'id', 80), ('outfit_id', 'id', 80), ('name', 'name', 120),
                ('prompt', 'prompt', 500), ('description', 'prompt', 500),
            ):
                if target in outfit or source not in candidate:
                    continue
                text = ' '.join(str(candidate.get(source) or '').split())[:limit]
                if text:
                    outfit[target] = text
            out['outfit'] = outfit
    return out


def _normalize_qqma_affinity(value: Any) -> dict[str, Any] | None:
    """Persona-owned schema and caps for the model's affinity proposal."""
    raw = _json_mapping(value)
    if raw is None:
        return None
    try:
        delta_affinity = int(raw.get('delta_affinity', raw.get('delta', 0)) or 0)
    except (TypeError, ValueError):
        delta_affinity = 0
    try:
        delta_trust = int(raw.get('delta_trust', 0) or 0)
    except (TypeError, ValueError):
        delta_trust = 0
    try:
        confidence = float(raw.get('confidence', 0.5) or 0.5)
    except (TypeError, ValueError):
        confidence = 0.5
    progress = raw.get('chapter_progress_delta', raw.get('progress_delta'))
    try:
        progress = max(0, min(MAX_CHAPTER_PROGRESS_DELTA, int(progress))) if progress is not None else None
    except (TypeError, ValueError):
        progress = None
    unlock = raw.get('chapter_unlock') if isinstance(raw.get('chapter_unlock'), dict) else {}
    if unlock:
        unlock = {
            'requested': bool(unlock.get('requested', unlock.get('unlock', unlock.get('chapter_unlocked', False)))),
            'target_chapter': unlock.get('target_chapter', unlock.get('chapter', 0)),
            'field': str(unlock.get('field') or unlock.get('unlock_field') or '').strip()[:80],
            'event_id': str(unlock.get('event_id') or unlock.get('scene_id') or '').strip()[:80],
            'interaction_type': str(unlock.get('interaction_type') or unlock.get('type') or '').strip()[:40],
            'evidence': str(unlock.get('evidence') or unlock.get('reason') or '').strip()[:240],
            'image_prompt': str(unlock.get('image_prompt') or unlock.get('prompt') or '').strip()[:500],
            'confidence': unlock.get('confidence', confidence),
        }
    return {
        'delta': max(-3, min(3, delta_affinity)),
        'delta_affinity': max(-3, min(3, delta_affinity)),
        'delta_trust': max(-3, min(3, delta_trust)),
        'event_type': str(raw.get('event_type', 'casual') or 'casual')[:40],
        'scene_id': str(raw.get('scene_id') or '')[:64],
        'branch_flag': str(raw.get('branch_flag') or '')[:64],
        'chapter_progress_delta': progress,
        'confidence': max(0.0, min(1.0, confidence)),
        'reason_tag': str(raw.get('event_tag', raw.get('reason_tag', 'unclear')) or 'unclear')[:40],
        'key_memory': str(raw.get('key_memory') or raw.get('memory') or '').strip()[:120],
        'key_memories': _bounded_string_list(raw.get('key_memories') or raw.get('memories'), limit=4, item_limit=120),
        'chapter_unlock': unlock,
    }


class PersonaProgressionPlugin:
    """Canonical target-only owner for post-QQMA persona state projections."""

    name = 'persona_progression'
    priority = 60

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        self.service = PersonaProfileService()

    def setup(self, services: PluginServices) -> None:
        self.services = services
        sticker_presentation.configure_audit(services.audit)

    def _profile_service(self) -> Any:
        """Use a supplied test double, otherwise the persona-owned provider."""
        return self.services.profile if self.services.profile is not None else self.service

    def _scope_enabled(self, group_id: str) -> bool:
        scope = self.config.get('scope') if isinstance(self.config.get('scope'), dict) else {}
        group_id = str(group_id or '').strip()
        if group_id.lower() == 'private':
            group_id = ''
        enabled = {str(item).strip() for item in (scope.get('enabled_groups') or [])}
        disabled = {str(item).strip() for item in (scope.get('disabled_groups') or [])}
        default = str(scope.get('default') or 'enabled').strip().lower() == 'enabled'
        return (group_id not in disabled and (group_id in enabled or default)) if group_id else bool(scope.get('private_enabled', default))

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_qqa_internal_operation') or '').strip()
        if operation not in {
            QQMA_WARDROBE_METADATA_OPERATION,
            QQMA_POSSIBLE_SCENE_METADATA_OPERATION,
            QQMA_AFFINITY_METADATA_OPERATION,
            AFFINITY_COMMAND_OPERATION,
            NON_AT_AFFINITY_SELF_SERVICE_OPERATION,
            QQMA_PROMPT_FRAGMENTS_OPERATION,
            QQMA_IDENTITY_AUGMENTATION_OPERATION,
            QQMA_CUTSCENE_OPERATION,
            QQMA_OUTPUT_SCENE_WARDROBE_OPERATION,
            QQMA_OUTPUT_AFFINITY_OPERATION,
            RECORD_USER_SEEN_OPERATION,
            CHAPTER_UNLOCK_NOTICE_OPERATION,
            OUTBOUND_PRESENTATION_TOKEN_OPERATION,
            IDENTITY_PROFILE_OPERATION,
        }:
            return PluginResult.pass_(plugin=self.name, reason='target_operation_required')

        payload = context.extras.get('_qqa_internal_payload')
        payload = payload if isinstance(payload, dict) else {}
        output_context = payload.get('context') if isinstance(payload.get('context'), dict) else {}
        scoped = 'group_id' in payload or 'group_id' in output_context or 'scene' in payload or 'scene' in output_context
        outer_group = str(payload.get('group_id') or '').strip()
        inner_group = str(output_context.get('group_id') or '').strip()
        group_id = inner_group or outer_group
        scene = str(output_context.get('scene') or payload.get('scene') or '').strip().lower()
        ambiguous = bool(outer_group and inner_group and outer_group != inner_group) or (scene == 'group' and not group_id)
        if scoped and (ambiguous or not self._scope_enabled(group_id)):
            if operation == QQMA_IDENTITY_AUGMENTATION_OPERATION:
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'not_applicable'}})
            if operation == QQMA_PROMPT_FRAGMENTS_OPERATION:
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'fragments': []}})
            if operation in {QQMA_OUTPUT_SCENE_WARDROBE_OPERATION, QQMA_OUTPUT_AFFINITY_OPERATION}:
                parsed = self._qqma_output_input(payload)
                return self._qqma_output_reply(parsed[0]) if parsed is not None else PluginResult.pass_(plugin=self.name, reason='invalid_output_state')
            if operation == RECORD_USER_SEEN_OPERATION:
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'success', 'wrote': False}})
            if operation == QQMA_AFFINITY_METADATA_OPERATION:
                affinity = payload.get('affinity') if isinstance(payload.get('affinity'), dict) else {}
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                    'outcome': 'applied', 'result': {'updated': False, 'reason': 'out_of_scope'},
                    'effective_affinity': dict(affinity), 'received_chapter_progress_delta': None,
                    'suppression': {'suppressed': False, 'reason': 'out_of_scope', 'targets': [], 'current_chapter': None, 'current_progress': None},
                }})
            if operation in {QQMA_WARDROBE_METADATA_OPERATION, QQMA_POSSIBLE_SCENE_METADATA_OPERATION}:
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'applied', 'result': {'updated': False, 'reason': 'out_of_scope'}}})
            if operation == QQMA_CUTSCENE_OPERATION:
                return self._cutscene_decision('pass')
            return PluginResult.pass_(plugin=self.name, reason='out_of_scope')
        if operation == IDENTITY_PROFILE_OPERATION:
            return self._identity_profile(payload)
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
        if operation == NON_AT_AFFINITY_SELF_SERVICE_OPERATION:
            try:
                return self._handle_non_at_affinity_self_service(payload)
            except Exception as exc:
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                    'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}',
                }})
        if operation == QQMA_PROMPT_FRAGMENTS_OPERATION:
            return self._qqma_prompt_fragments(payload)
        if operation == QQMA_IDENTITY_AUGMENTATION_OPERATION:
            return self._qqma_identity_augmentation(payload)
        if operation == QQMA_CUTSCENE_OPERATION:
            return self._generate_qqma_cutscene(payload)
        if operation == QQMA_OUTPUT_SCENE_WARDROBE_OPERATION:
            return self._qqma_output_scene_wardrobe(payload)
        if operation == QQMA_OUTPUT_AFFINITY_OPERATION:
            return self._qqma_output_affinity(payload)
        if operation == RECORD_USER_SEEN_OPERATION:
            return self._record_user_seen(payload)
        if operation == CHAPTER_UNLOCK_NOTICE_OPERATION:
            return self._chapter_unlock_notice(payload)
        if operation == OUTBOUND_PRESENTATION_TOKEN_OPERATION:
            return self._resolve_outbound_presentation_token(payload)
        return self._apply_wardrobe_metadata(payload)

    def _identity_profile(self, payload: dict[str, Any]) -> PluginResult:
        """Own optional transport identity/profile lookups and associations."""
        from plugins.persona_progression import profile_state

        action = str(payload.get('action') or '')
        if action == 'resolve_external':
            result = profile_state.resolve_user_id_by_external_identity(
                provider=str(payload.get('provider') or ''), external_id=str(payload.get('external_id') or ''),
            )
        elif action == 'resolve_alias':
            result = profile_state.resolve_user_id_by_exact_alias(
                group_id=str(payload.get('group_id') or ''), alias=str(payload.get('alias') or ''),
                excluded_user_ids={str(item) for item in payload.get('excluded_user_ids', []) if isinstance(item, str)},
            )
        elif action == 'link':
            profile_state.link_user_external_identity(
                str(payload.get('user_id') or ''), provider=str(payload.get('provider') or ''),
                external_id=str(payload.get('external_id') or ''), display_name=str(payload.get('display_name') or ''),
                group_id=str(payload.get('group_id') or ''),
            )
            result = {}
        elif action == 'display_name':
            profile = profile_state.load_user_profile(str(payload.get('user_id') or ''))
            result = {'display_name': str(profile.get('display_name') or '')[:80]}
        else:
            return PluginResult.pass_(plugin=self.name, reason='unknown_identity_profile_action')
        return PluginResult.reply_('', plugin=self.name, payload={'decision': result or {}})

    def _resolve_outbound_presentation_token(self, payload: dict[str, Any]) -> PluginResult:
        if str(payload.get('namespace') or '').strip().lower() != 'sticker':
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'failed', 'error': 'unsupported_presentation_namespace',
            }})
        context = payload.get('context') if isinstance(payload.get('context'), dict) else {}
        user_id = str(context.get('user_id') or context.get('speaker_user_id') or '').strip()
        try:
            affinity_level = self._profile_service().current_affinity_level(user_id=user_id) if user_id else 'neutral'
        except Exception:
            affinity_level = 'neutral'
        asset_path = sticker_presentation.resolve_sticker_asset(
            str(payload.get('token_id') or ''), affinity_level=affinity_level,
        )
        if not asset_path:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'failed', 'error': 'sticker_unavailable',
            }})
        return PluginResult.reply_('', plugin=self.name, payload={'decision': {
            'outcome': 'resolved', 'asset': {'path': asset_path},
        }})

    def _chapter_unlock_notice(self, payload: dict[str, Any]) -> PluginResult:
        """Own chapter-unlock notice interpretation and profile-state access."""
        try:
            effect = payload.get('effect') if isinstance(payload.get('effect'), dict) else None
            request = effect if effect is not None else payload
            notice = self._profile_service().chapter_unlock_notice_text(
                user_id=str(request.get('user_id') or ''),
                affinity_ret=request.get('affinity_ret') if isinstance(request.get('affinity_ret'), dict) else {},
            )
            if effect is not None:
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                    'outcome': 'available', 'delivery': {
                        'text': str(notice or ''),
                    },
                }})
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'available', 'result': {'text': str(notice or '')},
            }})
        except Exception as exc:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}',
            }})

    def _record_user_seen(self, payload: dict[str, Any]) -> PluginResult:
        """Own the nonterminal profile-seen mutation for one inbound message."""
        try:
            self._profile_service().update_user_seen(
                user_id=str(payload.get('user_id') or ''),
                group_id=str(payload.get('group_id') or ''),
                display_name=str(payload.get('display_name') or ''),
                card=str(payload.get('card') or ''),
                message_preview=str(payload.get('message_preview') or ''),
            )
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'success', 'wrote': True}})
        except Exception as exc:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}',
            }})

    @staticmethod
    def _chapter_by_progress(progress: int) -> dict[str, Any]:
        value = max(0, min(100, int(progress or 0)))
        for chapter in CHAPTER_STORYLINE:
            progress_range = chapter.get('progress_range') if isinstance(chapter.get('progress_range'), (tuple, list)) else (0, 100)
            start = int(progress_range[0] if len(progress_range) > 0 else 0)
            end = int(progress_range[1] if len(progress_range) > 1 else 100)
            if start <= value <= end:
                return dict(chapter)
        return dict(CHAPTER_STORYLINE[-1]) if CHAPTER_STORYLINE else {}

    def _cutscene_decision(self, outcome: str, *, result: dict[str, Any] | None = None, error: str = '') -> PluginResult:
        decision: dict[str, Any] = {'outcome': outcome}
        if result is not None:
            decision['result'] = result
        if error:
            decision['error'] = error[:200]
        return PluginResult.reply_('', plugin=self.name, payload={'decision': decision})

    def _generate_qqma_cutscene(self, payload: dict[str, Any]) -> PluginResult:
        """Own relationship cutscene eligibility, request construction, and generation audit."""
        affinity = payload.get('effective_affinity') if isinstance(payload.get('effective_affinity'), dict) else {}
        apply_ret = payload.get('affinity_result') if isinstance(payload.get('affinity_result'), dict) else {}
        user_id = str(payload.get('user_id') or '').strip()
        group_id = str(payload.get('group_id') or '').strip()
        message_id = str(payload.get('message_id') or '').strip()
        scene_id = str(affinity.get('scene_id') or apply_ret.get('scene_id') or '').strip()
        event_type = str(affinity.get('event_type') or 'casual').strip()
        if event_type not in {'relationship_positive', 'relationship_negative'} or not scene_id:
            return self._cutscene_decision('pass')
        if not bool(apply_ret.get('updated', False)):
            return self._cutscene_decision('pass')
        try:
            story_context = self._profile_service().cutscene_story_context(user_id=user_id)
            storyline = story_context.get('storyline') if isinstance(story_context.get('storyline'), dict) else {}
            chapter_progress = int(apply_ret.get('chapter_progress') or story_context.get('chapter_progress') or 0)
            chapter = self._chapter_by_progress(chapter_progress)
            animation_node = str(chapter.get('animation_node') or storyline.get('animation_node') or '').strip()
            animation_title = str(chapter.get('animation_title') or storyline.get('animation_title') or '').strip()
            animation_prompt = str(chapter.get('animation_prompt') or storyline.get('animation_prompt') or '').strip()
            chapter_unlocked = bool(apply_ret.get('chapter_unlocked', False))
            if not chapter_unlocked and (not animation_node or scene_id != animation_node):
                return self._cutscene_decision('pass')
            unlock_event = apply_ret.get('chapter_unlock_event') if isinstance(apply_ret.get('chapter_unlock_event'), dict) else {}
            unlock_evidence = str(unlock_event.get('evidence') or '').strip()
            unlock_field = str(unlock_event.get('field') or '').strip()
            unlock_image_prompt = str(unlock_event.get('image_prompt') or '').strip()
            scene_prompt = unlock_image_prompt or animation_prompt or (
                f'Alyx galgame chapter cutscene, SFW cinematic, chapter {int(chapter.get("chapter", 1) or 1)} '
                f'{animation_title}, scene_id {scene_id}, relationship mood {event_type}, soft lighting, anime illustration'
            )
            avatar_url = f'https://q1.qlogo.cn/g?b=qq&nk={user_id}&s=640'
            prompt = (
                f'{scene_prompt}\n'
                f"Chapter unlock: {'yes' if chapter_unlocked else 'no'}; unlock field: {unlock_field or 'none'}; interaction evidence: {unlock_evidence or 'current accepted relationship-node interaction'}.\n"
                f"Current chat context should feel like a personal relationship-node animation: Alyx is the main character, the user's QQ avatar appears as a small circular framed avatar badge or chat-window portrait inside the scene, avatar reference URL: {avatar_url}. "
                'No readable text, no UI labels, SFW, warm cinematic anime composition.'
            )
            audit_payload = {
                'group_id': group_id, 'user_id': user_id, 'message_id': message_id, 'scene_id': scene_id,
                'chapter_progress': chapter_progress, 'animation_node': animation_node,
                'animation_title': animation_title, 'route': 'comfyui_wai_plugin', 'chapter_unlocked': chapter_unlocked,
            }
            self.services.audit('cutscene_generation_started', **audit_payload)
            generated = self.services.plugin_service('comfyui_wai').generate({
                'contract': 'qqma_cutscene', 'profile': 'alyx_sfw', 'prompt': prompt,
                'output_dir': str(CUTSCENE_OUTPUT_DIR), 'filename_prefix': 'alyx_chapter_cutscene',
                'timeout_seconds': CUTSCENE_TIMEOUT_SECONDS,
            })
            media_path = str(generated.get('media_path') or '').strip() if isinstance(generated, dict) else ''
            if not media_path:
                raise RuntimeError('comfyui_wai_missing_media_path')
            self.services.audit('cutscene_generation_succeeded', **audit_payload, media_path=media_path)
            return self._cutscene_decision('generated', result={
                'media_path': media_path, 'scene_id': scene_id, 'chapter_progress': chapter_progress,
                'chapter_unlocked': chapter_unlocked,
            })
        except Exception as exc:
            self.services.audit('cutscene_generation_failed', group_id=group_id, user_id=user_id,
                                message_id=message_id, scene_id=scene_id, error_type=exc.__class__.__name__, error=str(exc)[:300])
            return self._cutscene_decision('failed', error=f'{exc.__class__.__name__}:{str(exc)[:160]}')

    def _qqma_identity_augmentation(self, payload: dict[str, Any]) -> PluginResult:
        """Project one user-bound Persona snapshot for the generic QQMA bridge."""
        user_id = str(payload.get('user_id') or '').strip()
        group_id = str(payload.get('group_id') or '').strip()
        current_text = str(payload.get('current_text') or '')
        task_type = str(payload.get('task_type') or '')
        if task_type in {'group_proactive_topic', 'observed_group_chat'}:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'not_applicable'}})
        try:
            if not user_id:
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                    'outcome': 'failed', 'error': 'profile_user_mismatch',
                }})
            identity = self._profile_service().build_qqma_identity_augmentation(
                user_id=user_id,
                current_text=current_text,
                task_type=task_type,
                group_id=group_id,
            )
            augmentation = identity.get('augmentation') if isinstance(identity, dict) else None
            if str(identity.get('user_id') or '').strip() != user_id or not isinstance(augmentation, dict):
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                    'outcome': 'failed', 'error': 'profile_user_mismatch',
                }})
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'available',
                'identity': {
                    'user_id': user_id,
                    'augmentation': dict(augmentation),
                },
            }})
        except Exception as exc:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}',
            }})

    @staticmethod
    def _relationship_prompt_lines(payload: dict[str, Any], *, current_text: str = '') -> list[str]:
        """Render the affinity/story snapshot supplied by the canonical profile projection."""
        identity = payload.get('identity_augmentation') if isinstance(payload.get('identity_augmentation'), dict) else {}
        expected_user_id = str(payload.get('user_id') or '').strip()
        profile_ctx = identity.get('augmentation') if (
            expected_user_id
            and str(identity.get('user_id') or '').strip() == expected_user_id
            and isinstance(identity.get('augmentation'), dict)
        ) else {}
        affinity = profile_ctx.get('affinity') if isinstance(profile_ctx.get('affinity'), dict) else {}
        if not affinity:
            return []
        status = affinity.get('status') if isinstance(affinity.get('status'), dict) else {}
        relation_level = str(status.get('level') or affinity.get('level') or '').strip()
        affinity_score_raw = status.get('score') if status.get('score') not in (None, '') else affinity.get('score')
        affinity_score = str(affinity_score_raw if affinity_score_raw not in (None, '') else status.get('score_display') or '').strip()
        trust_score_raw = status.get('trust_score') if status.get('trust_score') not in (None, '') else affinity.get('trust_score')
        trust_score = str(trust_score_raw if trust_score_raw not in (None, '') else '').strip()
        relationship_stage = str(status.get('stage') or affinity.get('stage') or '').strip()
        tone_rule = str(status.get('tone_rule') or affinity.get('tone_rule') or '').strip()
        lines = ['【用户好感度】']
        relationship_parts: list[str] = []
        if relation_level:
            relationship_parts.append(relation_level)
        if relationship_stage:
            relationship_parts.append(relationship_stage)
        relationship_line = ''
        if relationship_parts:
            relationship_line = '关系=' + '/'.join(relationship_parts)
        if affinity_score:
            relationship_line += f'；好感={affinity_score}'
        if trust_score:
            relationship_line += f'；信任={trust_score}'
        if relationship_line:
            if tone_rule:
                relationship_line += f'；语气={tone_rule[:120]}'
            lines.append(relationship_line)
        elif tone_rule:
            lines.append(f'语气={tone_rule[:120]}')
        include_details = any(marker in str(current_text or '') for marker in _AFFINITY_DETAIL_MARKERS)
        storyline = status.get('storyline') if isinstance(status.get('storyline'), dict) else (affinity.get('storyline') if isinstance(affinity.get('storyline'), dict) else {})
        chapter = storyline.get('chapter') if storyline.get('chapter') not in (None, '') else status.get('chapter')
        chapter_progress = status.get('chapter_progress') if status.get('chapter_progress') not in (None, '') else affinity.get('chapter_progress')
        if chapter_progress in (None, ''):
            chapter_progress = storyline.get('chapter_progress')
        chapter_title = str(storyline.get('title') or '').strip()
        if str(chapter or '').strip() or str(chapter_progress or '').strip() or chapter_title:
            title_part = f'《{chapter_title[:40]}》' if chapter_title else ''
            lines.append(f'剧情=C{chapter or 1}{title_part}@{chapter_progress}%' if str(chapter_progress or '').strip() else f'剧情=C{chapter or 1}{title_part}')
        unlock = storyline.get('chapter_unlock_interaction') if isinstance(storyline.get('chapter_unlock_interaction'), dict) else {}
        target_chapter = unlock.get('target_chapter') if unlock.get('target_chapter') not in (None, '') else storyline.get('target_chapter')
        target_chapter_no = int(target_chapter or 0) if str(target_chapter or '').isdigit() else 0
        if unlock and target_chapter_no:
            try:
                target_chapter_data = next(
                    (dict(chapter_data) for chapter_data in CHAPTER_STORYLINE if int(chapter_data.get('chapter', 0) or 0) == target_chapter_no),
                    {},
                )
            except Exception:
                target_chapter_data = {}
            target_affinity = target_chapter_data.get('required_affinity', storyline.get('next_required_affinity', storyline.get('target_required_affinity', storyline.get('required_affinity', 'xx'))))
            target_trust = target_chapter_data.get('required_trust', storyline.get('next_required_trust', storyline.get('target_required_trust', storyline.get('required_trust', 'xx'))))
            try:
                required_affinity = max(0, int(target_affinity) - 1)
            except Exception:
                required_affinity = target_affinity
            try:
                required_trust = max(0, int(target_trust) - 1)
            except Exception:
                required_trust = target_trust
            chapter_boundary = storyline.get('chapter_boundary_progress', storyline.get('chapter_progress_required', 'xx'))
            if chapter_boundary in (None, '', 'xx'):
                chapter_boundary = '当前章末'
            requirement = str(unlock.get('requirement') or '完成一次符合当前关系阶段的门槛互动').strip()
            event_id = str(unlock.get('event_id') or '').strip()
            event_title = str(unlock.get('title') or '').strip()
            unlock_field = str(unlock.get('field') or '').strip()
            try:
                relationship_ready = int(affinity_score) >= int(required_affinity) and int(trust_score) >= int(required_trust)
                relationship_state = '关系数值已达' if relationship_ready else '关系数值未达'
            except (TypeError, ValueError):
                relationship_state = '关系数值未知'
            try:
                boundary_ready = int(chapter_progress) >= int(chapter_boundary)
                boundary_state = '章节边界已达' if boundary_ready else '章节边界未达'
            except (TypeError, ValueError):
                boundary_state = '章节边界未知'
            lines.append(f'下一章=C{target_chapter_no}；解锁状态={relationship_state}/{boundary_state}')
            lines.append(f'门槛={requirement[:180]}')
            if event_id or event_title or unlock_field:
                label = event_id or event_title
                if event_id and event_title:
                    label += f'《{event_title[:32]}》'
                lines.append(f'印象画={label}')
            lines.append(f'解锁事件=target_chapter={target_chapter_no},field={unlock_field},event_id={event_id}')
        key_memories = affinity.get('key_memories') if isinstance(affinity.get('key_memories'), list) else []
        clean_key_memories = [str(item or '').strip() for item in key_memories if str(item or '').strip()]
        if include_details and clean_key_memories:
            lines.append('关键记忆=' + '；'.join(clean_key_memories[:3])[:220])
        if len(lines) == 1:
            lines.append('- 无')
        return lines

    def _qqma_prompt_fragments(self, payload: dict[str, Any]) -> PluginResult:
        """Own Alyx persona QQMA blocks without framework rendering or profile rereads."""
        if str(payload.get('task_type') or '').strip() == 'group_proactive_topic':
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'available', 'fragments': [],
            }})
        user_id = str(payload.get('user_id') or '').strip()
        group_id = str(payload.get('group_id') or '').strip()
        current_text = str(payload.get('current_text') or '')
        relationship_lines = self._relationship_prompt_lines(payload, current_text=current_text)
        fragments: list[dict[str, Any]] = []
        try:
            wardrobe = get_wardrobe_state()
        except Exception:
            wardrobe = {'current_outfit': None, 'outfits': []}
        current_outfit = wardrobe.get('current_outfit') if isinstance(wardrobe.get('current_outfit'), dict) else None
        outfits = wardrobe.get('outfits') if isinstance(wardrobe.get('outfits'), list) else []
        try:
            candidate_scenes = self.services.memory_service().get_possible_scenes(
                user_id=user_id,
                group_id=group_id,
            ) if user_id or group_id else []
            scenes = [dict(scene) for scene in candidate_scenes if isinstance(scene, dict)] if isinstance(candidate_scenes, list) else []
        except Exception:
            scenes = []
        if not user_id and not current_outfit and not outfits and not scenes and not relationship_lines:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'available', 'fragments': [],
            }})
        if user_id or current_outfit or outfits or scenes:
            lines = ['【Alyx服饰与场景】']
            if current_outfit:
                lines.append(
                    f"当前服饰: {str(current_outfit.get('id') or '')}「{str(current_outfit.get('name') or '')}」: "
                    f"{str(current_outfit.get('prompt') or '')}"
                )
            else:
                lines.append('当前服饰: 未设置')
            current_id = str(wardrobe.get('current_outfit_id') or '')
            alternatives = [outfit for outfit in outfits if str(outfit.get('id') or '') != current_id]
            show_wardrobe = any(marker in current_text.lower() for marker in _WARDROBE_DETAIL_MARKERS)
            if alternatives and show_wardrobe:
                lines.append('衣柜可选:')
                for outfit in alternatives[:11]:
                    lines.append(
                        f"- {str(outfit.get('id') or '')}「{str(outfit.get('name') or '')}」: "
                        f"{str(outfit.get('prompt') or '')}"
                    )
            elif alternatives:
                lines.append(f'衣柜可选: {len(alternatives)}套（用户明确换装时提供详情）')
            else:
                lines.append('衣柜可选: 无')
            current_scene = scenes[0] if scenes else None
            potential_scenes = scenes[1:3] if len(scenes) > 1 else []
            if current_scene:
                lines.append(
                    f"当前场景: {str(current_scene.get('text') or '')} "
                    f"(confidence={float(current_scene.get('confidence') or 0.0):.2f})"
                )
            else:
                lines.append('当前场景: 未记录')
            if potential_scenes:
                lines.append('潜在场景:')
                for scene in potential_scenes:
                    lines.append(
                        f"- #{int(scene.get('number') or 0)} {str(scene.get('text') or '')} "
                        f"(confidence={float(scene.get('confidence') or 0.0):.2f})"
                    )
            else:
                lines.append('潜在场景: 无')
            lines.append(
                '规则:服饰仅明确换装且非用户记忆；scene群共享/私聊隔离；#1事实/#2-3时序待验；'
                '细化/纠正原槽，新增写下一连续空槽，空text清除；满3无替换或confidence<0.75不写。'
            )
            fragments.append({'slot': 'alyx_presence', 'priority': 25, 'lines': lines})
        if relationship_lines:
            fragments.append({'slot': 'relationship', 'priority': 65, 'lines': relationship_lines})
        return PluginResult.reply_('', plugin=self.name, payload={'decision': {
            'outcome': 'available', 'fragments': fragments,
        }})

    def _handle_affinity_command(self, payload: dict[str, Any]) -> PluginResult:
        """Own affinity command grammar, policy, state changes, and exact replies."""
        content = ' '.join(str(payload.get('content') or '').strip().split())
        actor_user_id = str(payload.get('actor_user_id') or payload.get('user_id') or '').strip()
        target_user_id = str(payload.get('target_user_id') or '').strip()
        if not target_user_id:
            for segment in payload.get('message_segments') if isinstance(payload.get('message_segments'), list) else []:
                if not isinstance(segment, dict) or segment.get('type') != 'at':
                    continue
                target_user_id = str((segment.get('data') or {}).get('qq') or '').strip()
                if target_user_id:
                    break

        if content in {'查看我的好感度', '我的好感度'}:
            return self._affinity_command_reply(
                self._profile_service().affinity_status_text(user_id=actor_user_id, include_score=False),
            )
        if content in {'回忆', '查看回忆', '/回忆', '回忆册', '我的回忆册', '查看回忆册'}:
            return self._affinity_command_reply(self._profile_service().memory_album_text(user_id=actor_user_id))
        if content in {'本周结算', '章节结算', '周结算'}:
            return self._affinity_command_reply(self._profile_service().weekly_settlement_text(user_id=actor_user_id))

        if target_user_id and re.search(r'查看.*好感度', content):
            if not is_system_master(actor_user_id):
                return self._affinity_command_reply('该命令仅 system master 可用喵。')
            if self._profile_service().is_affinity_external_query_protected(user_id=target_user_id):
                return self._affinity_command_reply('这个用户的好感度不支持被“他的好感度”查询喵。')
            target_display_name = self._affinity_command_target_display_name(
                target_user_id=target_user_id,
                message_segments=payload.get('message_segments') if isinstance(payload.get('message_segments'), list) else [],
                group_id=str(payload.get('group_id') or ''),
            )
            return self._affinity_command_reply(
                self._profile_service().affinity_status_text(
                    user_id=target_user_id,
                    include_score=True,
                    display_name=target_display_name,
                ),
            )

        adjust = re.search(r'调整\s*@?\S+\s*好感度\s*([+-]?\d{1,3})(?:\s+原因\s*(.+))?$', content)
        if adjust and target_user_id:
            if not is_system_master(actor_user_id):
                return self._affinity_command_reply('该命令仅 system master 可用喵。')
            new_score = self._profile_service().current_affinity_score(user_id=target_user_id) + int(adjust.group(1))
            result = self._profile_service().set_affinity_score(
                user_id=target_user_id,
                score=new_score,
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
            result = self._profile_service().reset_affinity(
                user_id=target_user_id,
                operator_user_id=actor_user_id,
            )
            return self._affinity_command_reply(
                f"已重置好感度到 {result.get('new_score', 50)} ({result.get('level', 'neutral')})",
            )

        return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'pass'}})

    @staticmethod
    def _affinity_command_display_name(value: Any) -> str:
        return ' '.join(str(value or '').strip().split())[:80]

    def _affinity_command_target_display_name(
        self,
        *,
        target_user_id: str,
        message_segments: list[dict[str, Any]],
        group_id: str,
    ) -> str:
        """Preserve the legacy @-command name precedence inside the Persona owner."""
        target = str(target_user_id or '').strip()
        for segment in message_segments:
            if not isinstance(segment, dict) or segment.get('type') != 'at':
                continue
            data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
            if str(data.get('qq') or '').strip() != target:
                continue
            name = self._affinity_command_display_name(
                data.get('card') or data.get('name') or data.get('display') or data.get('nickname'),
            )
            if name:
                return name
        group = str(group_id or '').strip()
        if group and target:
            try:
                identity = get_snowluma_client().get_group_member_identity(group, target, no_cache=False)
            except Exception:
                identity = {}
            if isinstance(identity, dict) and identity.get('ok'):
                name = self._affinity_command_display_name(identity.get('card') or identity.get('nickname'))
                if name:
                    return name
        return self._affinity_command_display_name(target)

    def _affinity_command_reply(self, reply: str) -> PluginResult:
        return PluginResult.reply_('', plugin=self.name, payload={'decision': {
            'outcome': 'handled', 'reply': str(reply or ''),
        }})

    @staticmethod
    def _non_at_affinity_text_without_mentions(content: str, message_segments: list[dict[str, Any]]) -> str:
        text = str(content or '').strip()
        for segment in message_segments:
            if not isinstance(segment, dict) or segment.get('type') != 'at':
                continue
            data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
            for token in (str(data.get('name') or ''), str(data.get('qq') or ''), str(data.get('display') or '')):
                token = token.strip()
                if token:
                    text = text.replace(f'@{token}', '').strip()
        return ''.join(text.split())

    @staticmethod
    def _non_at_affinity_display_name(value: Any) -> str:
        return ' '.join(str(value or '').strip().split())[:80]

    def _non_at_affinity_mentions(
        self,
        *,
        group_id: str,
        message_segments: list[dict[str, Any]],
    ) -> list[dict[str, str]]:
        targets: list[dict[str, str]] = []
        seen: set[str] = set()
        for segment in message_segments:
            if not isinstance(segment, dict) or segment.get('type') != 'at':
                continue
            data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
            user_id = str(data.get('qq') or '').strip()
            if not user_id or is_bot_user_id(user_id) or user_id in seen:
                continue
            seen.add(user_id)
            segment_name = data.get('card') or data.get('name') or data.get('display') or data.get('nickname') or user_id
            display_name = self._non_at_affinity_display_name(segment_name)
            if (not display_name or display_name == user_id) and group_id:
                try:
                    identity = get_snowluma_client().get_group_member_identity(group_id, user_id, no_cache=False)
                except Exception as exc:
                    self.services.audit(
                        'affinity_target_display_name_lookup_failed',
                        group_id=group_id,
                        user_id=user_id,
                        error_type=exc.__class__.__name__,
                    )
                    identity = {}
                if isinstance(identity, dict) and identity.get('ok'):
                    display_name = self._non_at_affinity_display_name(identity.get('card') or identity.get('nickname')) or display_name
            targets.append({'user_id': user_id, 'display_name': display_name or user_id})
        return targets

    def _non_at_affinity_self_service_reply(
        self,
        *,
        reply: str,
        action: str,
        mention_sender: bool | None = None,
    ) -> PluginResult:
        result: dict[str, Any] = {'handled': True, 'reply': str(reply or ''), 'action': action}
        if mention_sender is not None:
            result['mention_sender'] = mention_sender
        return PluginResult.reply_('', plugin=self.name, payload={'decision': {
            'outcome': 'handled', 'result': result,
        }})

    def _handle_non_at_affinity_self_service(self, payload: dict[str, Any]) -> PluginResult:
        """Own the group non-@ affinity self-service grammar and privacy policy."""
        content = str(payload.get('content') or '').strip()
        user_id = str(payload.get('user_id') or '').strip()
        group_id = str(payload.get('group_id') or '').strip()
        message_segments = payload.get('message_segments') if isinstance(payload.get('message_segments'), list) else []
        if not user_id:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'pass'}})
        normalized = self._non_at_affinity_text_without_mentions(content, message_segments)
        if normalized in {'他的好感度', '查看他的好感度'}:
            targets = self._non_at_affinity_mentions(group_id=group_id, message_segments=message_segments)
            if len(targets) > 1:
                return self._non_at_affinity_self_service_reply(
                    reply='一次只能查一个人的好感度喵。', action='affinity_other_view_ambiguous', mention_sender=False,
                )
            if not targets:
                return self._non_at_affinity_self_service_reply(
                    reply='请 @一个要查询的用户喵。', action='affinity_other_view_missing_target', mention_sender=False,
                )
            target = targets[0]
            if self._profile_service().is_affinity_external_query_protected(user_id=target['user_id']):
                return self._non_at_affinity_self_service_reply(
                    reply='这个用户的好感度不支持被“他的好感度”查询喵。', action='affinity_other_view_protected', mention_sender=False,
                )
            return self._non_at_affinity_self_service_reply(
                reply=self._profile_service().affinity_status_text(
                    user_id=target['user_id'], include_score=False, display_name=target['display_name'],
                ),
                action='affinity_other_view', mention_sender=False,
            )
        display_name = self._non_at_affinity_display_name(
            payload.get('sender_card') or payload.get('display_name') or payload.get('nickname') or user_id,
        )
        if content in {'查看我的好感度', '我的好感度'}:
            return self._non_at_affinity_self_service_reply(
                reply=self._profile_service().affinity_status_text(
                    user_id=user_id, include_score=False, display_name=display_name,
                ),
                action='affinity_self_view', mention_sender=False,
            )
        if content in {'回忆', '查看回忆', '/回忆', '回忆册', '我的回忆册', '查看回忆册'}:
            return self._non_at_affinity_self_service_reply(
                reply=self._profile_service().memory_album_text(user_id=user_id), action='affinity_memory_album',
            )
        if content in {'本周结算', '章节结算', '周结算'}:
            return self._non_at_affinity_self_service_reply(
                reply=self._profile_service().weekly_settlement_text(user_id=user_id), action='affinity_weekly_settlement',
            )
        return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'pass'}})

    @staticmethod
    def _qqma_output_input(payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        state = payload.get('state') if isinstance(payload.get('state'), dict) else None
        context = payload.get('context') if isinstance(payload.get('context'), dict) else None
        if state is None or context is None:
            return None
        if set(state) != {'reply', 'metadata', 'audit_events', 'media', 'delivery_effects'}:
            return None
        if not isinstance(state.get('reply'), str) or not isinstance(state.get('metadata'), dict):
            return None
        if not isinstance(state.get('audit_events'), list) or not isinstance(state.get('media'), list) or not isinstance(state.get('delivery_effects'), list):
            return None
        return {
            'reply': state['reply'], 'metadata': dict(state['metadata']),
            'audit_events': [dict(item) for item in state['audit_events'] if isinstance(item, dict)],
            'media': [str(item) for item in state['media'] if isinstance(item, str)],
            'delivery_effects': [dict(item) for item in state['delivery_effects'] if isinstance(item, dict)],
        }, dict(context)

    def _qqma_output_reply(self, state: dict[str, Any]) -> PluginResult:
        return PluginResult.reply_('', plugin=self.name, payload={'decision': {
            'outcome': 'available', 'state': state,
        }})

    @staticmethod
    def _strip_visible_affinity_display(text: str) -> str:
        return _AFFINITY_VISIBLE_DISPLAY_RE.sub('', str(text or '').strip()).rstrip()

    def _append_visible_affinity_display(
        self,
        state: dict[str, Any],
        *,
        user_id: str,
        affinity_result: dict[str, Any],
        audit_payload: dict[str, str],
    ) -> None:
        """Render the persona-owned relationship delta after a successful projection."""
        state['reply'] = self._strip_visible_affinity_display(state.get('reply', ''))
        if not state['reply'] or not bool(affinity_result.get('updated')) or not user_id:
            return
        try:
            affinity_delta = int(affinity_result.get('delta', 0) or 0)
            trust_delta = int(affinity_result.get('trust_delta', 0) or 0)
            progress_delta = int(affinity_result.get('chapter_progress_delta', 0) or 0)
        except (TypeError, ValueError):
            state['audit_events'].append({'event_type': 'persona_affinity_display_invalid_delta', 'payload': audit_payload})
            return
        if not any((affinity_delta, trust_delta, progress_delta)):
            return
        try:
            status = get_affinity_context(load_user_profile(user_id)).get('status') or {}
            lines: list[str] = []
            if affinity_delta:
                score = str(status.get('score_display') or status.get('score') or '').strip()
                stage = str(status.get('stage') or '').strip()
                if score and stage:
                    lines.append(f'(好感度: {score} {affinity_delta:+d} | {stage})')
            if trust_delta:
                lines.append(f"(信任度: {int(status.get('trust_score', 0) or 0)} {trust_delta:+d})")
            if progress_delta:
                lines.append(f"(剧情进度: {int(status.get('chapter_progress', 0) or 0)}% {progress_delta:+d}%)")
            if lines:
                display = '\n'.join(lines)
                state['reply'] = f"{state['reply'].rstrip()}\n{display}"
                state['audit_events'].append({'event_type': 'persona_affinity_display_applied', 'payload': audit_payload})
        except Exception as exc:
            state['audit_events'].append({'event_type': 'persona_affinity_display_unavailable', 'payload': {
                **audit_payload, 'error_type': exc.__class__.__name__,
            }})

    @staticmethod
    def _operation_decision(result: PluginResult) -> dict[str, Any]:
        decision = result.payload.get('decision') if isinstance(result.payload, dict) else None
        return dict(decision) if isinstance(decision, dict) else {}

    def _qqma_output_scene_wardrobe(self, payload: dict[str, Any]) -> PluginResult:
        """Own scene and wardrobe projection for one generic QQMA output state."""
        parsed = self._qqma_output_input(payload)
        if parsed is None:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'failed', 'error': 'invalid_output_state'}})
        state, context = parsed
        metadata = state['metadata']
        actor_user_id = str(context.get('actor_user_id') or '')
        user_id = str(metadata.get('user_id') or actor_user_id)
        group_id = str(context.get('group_id') or '')
        message_id = str(context.get('message_id') or '')
        audit_payload = {'user_id': user_id, 'group_id': group_id, 'message_id': message_id}

        scene = _normalize_qqma_scene(metadata.get('scene'))
        scene_decision = self._operation_decision(self._apply_possible_scene_metadata({
            'user_id': user_id, 'group_id': group_id, 'scene': scene, 'source_message_id': message_id,
        }))
        scene_result = scene_decision.get('result') if scene_decision.get('outcome') == 'applied' and isinstance(scene_decision.get('result'), dict) else {}
        if scene_decision.get('outcome') == 'failed':
            state['audit_events'].append({'event_type': 'qqma_possible_scene_apply_failed', 'payload': {**audit_payload, 'error_type': 'persona_progression', 'error': str(scene_decision.get('error') or '')[:160]}})
        elif not scene_result:
            state['audit_events'].append({'event_type': 'qqma_possible_scene_projection_unavailable', 'payload': audit_payload})
        state['audit_events'].append({'event_type': 'qqma_possible_scene_applied', 'payload': {
            **audit_payload, 'updated': bool(scene_result.get('updated', False)), 'reason': str(scene_result.get('reason') or ''), 'number': scene_result.get('number'),
        }})

        outfit = scene.get('outfit') if isinstance(scene, dict) and isinstance(scene.get('outfit'), dict) else None
        wardrobe_result: dict[str, Any] = {}
        if outfit:
            wardrobe_decision = self._operation_decision(self._apply_wardrobe_metadata({
                'update': dict(outfit), 'approved_by_user_id': user_id, 'approval_source_message_id': message_id,
                'group_id': group_id, 'user_id': user_id, 'message_id': message_id,
            }))
            if wardrobe_decision.get('outcome') == 'applied' and isinstance(wardrobe_decision.get('result'), dict):
                wardrobe_result = dict(wardrobe_decision['result'])
            elif wardrobe_decision.get('outcome') == 'failed':
                state['audit_events'].append({'event_type': 'qqma_wardrobe_apply_failed', 'payload': {**audit_payload, 'error_type': 'persona_progression', 'error': str(wardrobe_decision.get('error') or '')[:160]}})
            else:
                state['audit_events'].append({'event_type': 'qqma_wardrobe_projection_unavailable', 'payload': audit_payload})
        state['audit_events'].append({'event_type': 'qqma_wardrobe_applied', 'payload': {
            **audit_payload, 'updated': bool(wardrobe_result.get('updated', False)), 'reason': str(wardrobe_result.get('reason') or ('no_wardrobe_update' if not outfit else 'persona_progression_unavailable')),
            'action': str(wardrobe_result.get('action') or ''), 'outfit_id': str(wardrobe_result.get('outfit_id') or ''),
        }})
        return self._qqma_output_reply(state)

    def _qqma_output_affinity(self, payload: dict[str, Any]) -> PluginResult:
        """Own relationship projection and cutscene eligibility after prior stages."""
        parsed = self._qqma_output_input(payload)
        if parsed is None:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'failed', 'error': 'invalid_output_state'}})
        state, context = parsed
        metadata = state['metadata']
        affinity = _normalize_qqma_affinity(metadata.get('affinity'))
        actor_user_id = str(context.get('actor_user_id') or '')
        user_id = str(metadata.get('user_id') or actor_user_id)
        group_id = str(context.get('group_id') or '')
        message_id = str(context.get('message_id') or '')
        audit_payload = {'user_id': user_id, 'group_id': group_id, 'message_id': message_id}
        if affinity is None:
            state['audit_events'].append({'event_type': 'affinity_no_metadata', 'payload': audit_payload})
            return self._qqma_output_reply(state)
        state['audit_events'].append({'event_type': 'affinity_delta_received', 'payload': {
            **audit_payload, 'delta': int(affinity.get('delta', 0) or 0), 'confidence': float(affinity.get('confidence', 0.5) or 0.5),
            'reason_tag': str(affinity.get('reason_tag', 'unclear') or 'unclear')[:40],
        }})
        effects = metadata.get('plugin_effects') if isinstance(metadata.get('plugin_effects'), dict) else {}
        economy_effects = effects.get('economy') if isinstance(effects.get('economy'), dict) else {}
        if economy_effects and economy_effects.get('item_changes_accepted') is False:
            state['audit_events'].append({'event_type': 'affinity_item_changes_rejected', 'payload': audit_payload})
            return self._qqma_output_reply(state)
        item_changes = economy_effects.get('validated_item_changes') if isinstance(economy_effects.get('validated_item_changes'), list) else []
        decision = self._operation_decision(self._apply_affinity_metadata({
            'user_id': user_id, 'group_id': group_id,
            'source': {'kind': str(context.get('source_kind') or 'router_direct_reply'), 'message_id': message_id},
            'affinity': dict(affinity), 'item_changes': item_changes, 'reason': str(metadata.get('reason') or ''),
        }))
        if not (set(decision) == {'outcome', 'result', 'effective_affinity', 'received_chapter_progress_delta', 'suppression'} and decision.get('outcome') == 'applied'):
            state['audit_events'].append({'event_type': 'affinity_projection_failed' if decision.get('outcome') == 'failed' else 'affinity_projection_unavailable', 'payload': audit_payload})
            return self._qqma_output_reply(state)
        result = decision['result'] if isinstance(decision.get('result'), dict) else {}
        effective = decision['effective_affinity'] if isinstance(decision.get('effective_affinity'), dict) else {}
        suppression = decision['suppression'] if isinstance(decision.get('suppression'), dict) else {}
        if bool(suppression.get('suppressed')):
            state['audit_events'].append({'event_type': 'affinity_item_story_progress_suppressed', 'payload': {**audit_payload, 'current_chapter': suppression.get('current_chapter'), 'current_progress': suppression.get('current_progress'), 'reason': str(suppression.get('reason') or ''), 'item_targets': suppression.get('targets')}})
        if not bool(result.get('updated', False)) and str(result.get('reason') or '') == 'low_confidence':
            state['audit_events'].append({'event_type': 'affinity_delta_ignored_low_confidence', 'payload': {**audit_payload, 'confidence': float(affinity.get('confidence', 0.5) or 0.5)}})
        if effective and 'MEDIA:' not in state['reply']:
            media_decision = self._operation_decision(self._generate_qqma_cutscene({
                'user_id': user_id, 'group_id': group_id, 'message_id': message_id,
                'effective_affinity': effective, 'affinity_result': result,
            }))
            media_result = media_decision.get('result')
            if (
                set(media_decision) == {'outcome', 'result'}
                and media_decision.get('outcome') == 'generated'
                and isinstance(media_result, dict)
                and set(media_result) == {'media_path', 'scene_id', 'chapter_progress', 'chapter_unlocked'}
                and isinstance(media_result.get('media_path'), str)
                and bool(media_result['media_path'].strip())
                and isinstance(media_result.get('scene_id'), str)
                and bool(media_result['scene_id'].strip())
                and isinstance(media_result.get('chapter_progress'), int)
                and not isinstance(media_result.get('chapter_progress'), bool)
                and isinstance(media_result.get('chapter_unlocked'), bool)
            ):
                media_path = media_result['media_path'].strip()
                if media_path not in state['media']:
                    state['media'].append(media_path)
        if bool(result.get('chapter_unlocked')):
            state['delivery_effects'].append({
                'plugin': self.name,
                'operation': CHAPTER_UNLOCK_NOTICE_OPERATION,
                'payload': {'user_id': user_id, 'affinity_ret': result},
            })
        self._append_visible_affinity_display(
            state, user_id=user_id, affinity_result=result, audit_payload=audit_payload,
        )
        return self._qqma_output_reply(state)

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
            result = self._profile_service().apply_affinity_delta(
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
        try:
            result = self.services.memory_service().update_possible_scene(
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
