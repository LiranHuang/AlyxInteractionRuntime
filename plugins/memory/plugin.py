from __future__ import annotations

import re
from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.memory import runtime as memory_runtime
from plugins.memory.service import MemoryPluginService
from plugins.memory.static_knowledge import read_knowledge_manifest_snapshot, read_static_knowledge, search_static_knowledge
from qq_agent_service.app import snowluma_forward_records
from qq_agent_service.app.mention_rendering import (
    group_observation_contains_sensitive_text,
    render_group_observation_text,
)
from plugins.memory.forward_incident_index import record_forward_incident
from plugins.memory.group_memory import append_group_memory
from plugins.memory.group_recent_context import record_group_recent_context
from plugins.memory.user_memory import append_user_memory
from plugins.memory.user_recent_context import record_user_recent_context


STATUS_COMMANDS = {'记忆状态', 'memory status', 'QQMA记忆状态', 'qqa memory status'}
RECALL_PREFIXES = ('记忆召回 ', 'memory recall ')
INSPECT_PREFIXES = ('查看稳定记忆', 'inspect l2')
AUDIT_COMMANDS = {'记忆审计', 'memory audit'}
GROUP_CAPTURE_OPERATION = 'memory.group_capture.v1'
ROUTER_TURN_CONTEXT_OPERATION = 'memory.record_router_turn_context.v1'
ROUTER_INSTRUCTION_INTERACTION_OPERATION = 'memory.mark_router_instruction_interaction.v1'
FORWARD_INCIDENT_OPERATION = 'memory.record_forward_incident.v1'
STATIC_KNOWLEDGE_SEARCH_OPERATION = 'memory.static_knowledge_search.v1'
STATIC_KNOWLEDGE_READ_OPERATION = 'memory.static_knowledge_read.v1'
KNOWLEDGE_INDEX_OPERATIONS = {
    'memory.index_rebuild.v1', 'memory.index_available.v1',
    'memory.manifest_rebuild.v1', 'memory.legacy_gate.v1', 'memory.legacy_trigger.v1',
    'memory.legacy_query_kind.v1', 'memory.legacy_listing.v1',
    'memory.legacy_native_search.v1', 'memory.legacy_context.v1',
    'memory.legacy_answer_prepare.v1', 'memory.legacy_answer_validate.v1',
}
QQMA_PROMPT_FRAGMENTS_OPERATION = 'memory.qqma_prompt_fragments.v1'
LIFECYCLE_START_OPERATION = 'memory.lifecycle_start.v1'
LIFECYCLE_STOP_OPERATION = 'memory.lifecycle_stop.v1'
LIFECYCLE_STATUS_OPERATION = 'memory.lifecycle_status.v1'


def _strip(text: str) -> str:
    return ' '.join(str(text or '').strip().split())


def _is_owner(context: PluginContext, owner_ids: list[str]) -> bool:
    return str(context.user_id or '').strip() in {str(item) for item in owner_ids}


def _count_from_status(status: dict[str, Any], *path: str) -> Any:
    node: Any = status
    for key in path:
        if not isinstance(node, dict):
            return ''
        node = node.get(key)
    return node


class MemoryPlugin:
    name = 'memory'
    priority = 47

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        self.service = MemoryPluginService(scope_enabled=self._scope_enabled, identity_provider=self._self_user_ids)
        self.owner_user_ids = [str(item) for item in (self.config.get('owner_user_ids') or ['534612161'])]
        self._configure_runtime()

    def setup(self, services: PluginServices) -> None:
        self.services = services
        self._configure_runtime()

    def _configure_runtime(self) -> None:
        maintenance = self.config.get('maintenance') if isinstance(self.config.get('maintenance'), dict) else {}
        memory_runtime.configure(
            service_provider=self._memory_service,
            identity_provider=self._self_user_ids,
            poll_seconds=float(maintenance.get('poll_seconds') or 15),
        )

    def _self_user_ids(self) -> set[str]:
        try:
            return self.services.framework_bridge().self_user_ids()
        except RuntimeError:
            return set()

    def _memory_service(self) -> MemoryPluginService:
        """Use an explicit test/embed provider, otherwise this plugin's service."""
        return self.services.memory if self.services.memory is not None else self.service

    def _scope_enabled(self, group_id: str) -> bool:
        scope = self.config.get('scope') if isinstance(self.config.get('scope'), dict) else {}
        group_id = str(group_id or '').strip()
        if group_id.lower() == 'private':
            group_id = ''
        enabled = {str(item).strip() for item in (scope.get('enabled_groups') or [])}
        disabled = {str(item).strip() for item in (scope.get('disabled_groups') or [])}
        default_enabled = str(scope.get('default') or 'enabled').strip().lower() == 'enabled'
        return (group_id not in disabled and (group_id in enabled or default_enabled)) if group_id else bool(scope.get('private_enabled', default_enabled))

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_qqa_internal_operation') or '').strip()
        if operation == LIFECYCLE_START_OPERATION:
            return PluginResult.reply_('', plugin=self.name, payload={
                'decision': {'outcome': 'started', 'result': memory_runtime.start()},
            })
        if operation == LIFECYCLE_STOP_OPERATION:
            return PluginResult.reply_('', plugin=self.name, payload={
                'decision': {'outcome': 'stopped', 'result': memory_runtime.stop()},
            })
        if operation == LIFECYCLE_STATUS_OPERATION:
            return PluginResult.reply_('', plugin=self.name, payload={
                'decision': {'outcome': 'available', 'result': memory_runtime.status()},
            })
        if operation == 'memory.qqma_output_topic_guard.v1':
            payload = context.extras.get('_qqa_internal_payload')
            if not isinstance(payload, dict) or not isinstance(payload.get('state'), dict) or not isinstance(payload.get('context'), dict):
                return PluginResult.pass_(plugin=self.name, reason='topic_guard_invalid')
            state = dict(payload['state'])
            details = payload['context']
            current = str(details.get('current_text') or '')
            reply = str(state.get('reply') or '')
            if details.get('source_kind') == 'direct_reply' and self._scope_enabled(str(details.get('group_id') or '')):
                keys = [token for token in ('水母陆战队', '贩鸡', '饭鸡', '状态反馈控制') if token in current]
                if keys and not any(key in reply for key in keys):
                    reason = 'stale_topic_answer' if '水母陆战队' in keys and any(token in reply for token in ('贩鸡', '饭鸡', 'Heaven_Is_A_PlaceOnEarth')) else 'missing_current_topic_keywords'
                    events = list(state.get('audit_events') or [])
                    events.extend([
                        {'event_type': 'answer_topic_validation_failed', 'payload': {'reason': reason, 'current_text': current[:200], 'reply_preview': reply[:200]}},
                        {'event_type': 'stale_topic_answer_rejected', 'payload': {'reason': reason}},
                    ])
                    state['audit_events'] = events
                    state['reply'] = '我目前没有找到这个问题的明确记录喵。你可以补充更多线索，我再帮你查。'
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'state': state}})
        if operation == 'memory.classify_task.v1':
            payload = context.extras.get('_qqa_internal_payload')
            if not isinstance(payload, dict) or not self._scope_enabled(str(payload.get('group_id') or '')):
                return PluginResult.pass_(plugin=self.name, reason='task_classification_out_of_scope')
            text = str(payload.get('content') or '').strip()
            keywords = ('知识库', '文献库', '档案库', '铁血', '铁血军团', '铁血编年史', '2025军团发展战略', '铁血信条', '分团', '战团', '梯队', '版本', '2024')
            if not any(keyword in text for keyword in keywords):
                return PluginResult.pass_(plugin=self.name, reason='task_classification_no_match')
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'task_type': 'knowledge_native'}})
        if operation in {ROUTER_TURN_CONTEXT_OPERATION, ROUTER_INSTRUCTION_INTERACTION_OPERATION, FORWARD_INCIDENT_OPERATION, GROUP_CAPTURE_OPERATION}:
            payload = context.extras.get('_qqa_internal_payload')
            if isinstance(payload, dict) and not self._scope_enabled(str(payload.get('group_id') or '')):
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'success', 'wrote': False}})
        if operation in KNOWLEDGE_INDEX_OPERATIONS:
            from plugins.memory.knowledge_index import _extract_source_evidence, build_answer_draft, legacy_build_knowledge_context, legacy_knowledge_gate, legacy_knowledge_trigger, legacy_listing_reply, legacy_native_search_context, legacy_reference_query, legacy_specific_query, legacy_validate_answer, rebuild_kb_index, rebuild_knowledge_manifest
            payload = context.extras.get('_qqa_internal_payload')
            if not isinstance(payload, dict):
                return PluginResult.pass_(plugin=self.name, reason='knowledge_index_payload_invalid')
            config = {'knowledge_base': payload.get('config') if isinstance(payload.get('config'), dict) else {}}
            if operation == 'memory.index_rebuild.v1':
                result = rebuild_kb_index(config)
            elif operation == 'memory.manifest_rebuild.v1':
                result = rebuild_knowledge_manifest()
            elif operation == 'memory.legacy_gate.v1':
                result = {'matches': legacy_knowledge_gate(str(payload.get('text') or ''))}
            elif operation == 'memory.legacy_trigger.v1':
                result = legacy_knowledge_trigger(str(payload.get('text') or ''))
            elif operation == 'memory.legacy_query_kind.v1':
                text = str(payload.get('text') or '')
                result = {'reference': legacy_reference_query(text), 'specific': legacy_specific_query(text)}
            elif operation == 'memory.legacy_listing.v1':
                result = legacy_listing_reply(str(payload.get('text') or ''), enabled=bool(payload.get('enabled')))
            elif operation == 'memory.legacy_answer_prepare.v1':
                content = str(payload.get('content') or '')
                context = payload.get('context') if isinstance(payload.get('context'), list) else []
                result = {
                    'source_facts': _extract_source_evidence(context, content) if payload.get('source_facts_enabled') else [],
                    'answer_draft': build_answer_draft(content, context, config['knowledge_base'], str(payload.get('normalized') or '')) if payload.get('answer_draft_enabled') else '',
                }
            elif operation == 'memory.legacy_answer_validate.v1':
                context = payload.get('context') if isinstance(payload.get('context'), list) else []
                facts = payload.get('source_facts') if isinstance(payload.get('source_facts'), list) else []
                reply, events = legacy_validate_answer(str(payload.get('content') or ''), context, facts, str(payload.get('reply') or ''))
                result = {'reply': reply, 'events': events}
            elif operation == 'memory.legacy_native_search.v1':
                context, events, status = legacy_native_search_context(str(payload.get('content') or ''), str(payload.get('mode') or ''))
                result = {'context': context, 'events': events, 'status': status}
            elif operation == 'memory.legacy_context.v1':
                context, events, version = legacy_build_knowledge_context(str(payload.get('content') or ''), config['knowledge_base'])
                result = {'context': context, 'events': events, 'version': version}
            else:
                result = {'available': self._scope_enabled(str(payload.get('group_id') or ''))}
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'result': result}})
        if operation == QQMA_PROMPT_FRAGMENTS_OPERATION:
            payload = context.extras.get('_qqa_internal_payload')
            if not isinstance(payload, dict):
                return PluginResult.pass_(plugin=self.name, reason='qqma_prompt_payload_invalid')
            return PluginResult.reply_('', plugin=self.name, payload={
                'memory_operation': operation,
                'decision': self.qqma_prompt_contributions(payload),
            })
        if operation in {STATIC_KNOWLEDGE_SEARCH_OPERATION, STATIC_KNOWLEDGE_READ_OPERATION}:
            payload = context.extras.get('_qqa_internal_payload')
            if not isinstance(payload, dict):
                return PluginResult.pass_(plugin=self.name, reason='static_knowledge_payload_invalid')
            if operation == STATIC_KNOWLEDGE_SEARCH_OPERATION:
                result = search_static_knowledge(str(payload.get('query') or ''))
            else:
                result = read_static_knowledge(str(payload.get('source') or ''))
            return PluginResult.reply_('', plugin=self.name, payload={
                'memory_operation': operation,
                'decision': {'outcome': 'success', 'result': result},
            })
        if operation == ROUTER_TURN_CONTEXT_OPERATION:
            payload = context.extras.get('_qqa_internal_payload')
            if not isinstance(payload, dict):
                return PluginResult.pass_(plugin=self.name, reason='router_turn_context_invalid')
            wrote = self.record_router_turn_context(payload)
            return PluginResult.reply_('', plugin=self.name, payload={
                'memory_operation': operation,
                'decision': {'outcome': 'success', 'wrote': bool(wrote)},
            })
        if operation == ROUTER_INSTRUCTION_INTERACTION_OPERATION:
            payload = context.extras.get('_qqa_internal_payload')
            if not isinstance(payload, dict):
                return PluginResult.pass_(plugin=self.name, reason='router_instruction_interaction_invalid')
            try:
                upgraded = self.mark_router_instruction_interaction(payload)
            except Exception as exc:
                self.services.audit('router_instruction_interaction_mark_failed', error_type=exc.__class__.__name__)
                return PluginResult.reply_('', plugin=self.name, payload={
                    'memory_operation': operation,
                    'decision': {'outcome': 'failed', 'error_type': exc.__class__.__name__},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'memory_operation': operation,
                'decision': {'outcome': 'success', 'wrote': bool(upgraded)},
            })
        if operation == FORWARD_INCIDENT_OPERATION:
            payload = context.extras.get('_qqa_internal_payload')
            if not isinstance(payload, dict):
                return PluginResult.pass_(plugin=self.name, reason='forward_incident_invalid')
            try:
                incident = self.record_forward_incident(payload)
            except Exception as exc:
                self.services.audit('forward_incident_record_failed', error_type=exc.__class__.__name__)
                return PluginResult.reply_('', plugin=self.name, payload={
                    'memory_operation': operation,
                    'decision': {'outcome': 'failed', 'error_type': exc.__class__.__name__},
                })
            self.services.audit('forward_incident_indexed', group_id=str(payload.get('group_id') or ''), message_id=str(payload.get('message_id') or ''), recorded=bool(incident.get('recorded')), event_id=str(incident.get('event_id') or ''))
            return PluginResult.reply_('', plugin=self.name, payload={
                'memory_operation': operation,
                'decision': {'outcome': 'success', 'wrote': bool(incident.get('recorded'))},
            })
        if operation == GROUP_CAPTURE_OPERATION:
            payload = context.extras.get('_qqa_internal_payload')
            if not isinstance(payload, dict):
                return PluginResult.pass_(plugin=self.name, reason='group_capture_invalid')
            try:
                wrote = self.capture_group_message(payload)
            except Exception as exc:
                self.services.audit('group_memory_capture_failed', error=f'{exc.__class__.__name__}:{str(exc)[:300]}')
                return PluginResult.reply_('', plugin=self.name, payload={
                    'memory_operation': operation,
                    'decision': {'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}'},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'memory_operation': operation,
                'decision': {'outcome': 'success', 'wrote': bool(wrote)},
            })
        text = _strip(context.content)
        if not text:
            return PluginResult.pass_(plugin=self.name, reason='empty')
        if text in STATUS_COMMANDS:
            return self._status(context)
        if any(text.startswith(prefix) for prefix in RECALL_PREFIXES):
            return self._recall(context, text)
        if any(text.startswith(prefix) for prefix in INSPECT_PREFIXES):
            return self._inspect_l2(context, text)
        if text in AUDIT_COMMANDS:
            return self._daily_audit(context)
        return PluginResult.pass_(plugin=self.name, reason='not_memory')

    @staticmethod
    def _identity_profile_context(payload: dict[str, Any], speaker: dict[str, Any]) -> dict[str, Any]:
        expected_user_id = str(speaker.get('user_id') or '').strip()
        identity = payload.get('identity_augmentation') if isinstance(payload.get('identity_augmentation'), dict) else {}
        if (
            not expected_user_id
            or set(identity) != {'user_id', 'augmentation'}
            or str(identity.get('user_id') or '').strip() != expected_user_id
            or not isinstance(identity.get('augmentation'), dict)
        ):
            return {}
        profile = dict(identity['augmentation'])
        profile['user_id'] = expected_user_id
        return profile

    @staticmethod
    def _memory_build_lines(payload: dict[str, Any], speaker: dict[str, Any]) -> list[str]:
        if str(payload.get('task_type') or '').strip() == 'group_proactive_topic':
            return []
        user_id = str(speaker.get('user_id') or '').strip()
        group_id = str(speaker.get('group_id') or payload.get('group_id') or '').strip()
        message_id = str(payload.get('message_id') or payload.get('inbound_message_id') or '').strip()
        if group_id.lower() == 'private':
            group_id = ''
        if group_id or not user_id or not message_id.isdigit():
            return []
        return [
            '【记忆构建】',
            f'仅私聊实际回复；有稳定可复用信息且confidence>=0.78才输出'
            f'`memory_build_evidence={{subject_user_id:"{user_id}",group_id:"{group_id}",evidence_message_ids:["{message_id}"],'
            'confidence:0.78-1,reason:"长期价值"}`；证据限本条数字message_id；闲聊/表情/一次性情绪/不确定/NO_REPLY省略。',
        ]

    def qqma_prompt_contributions(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Return the Memory-owned QQMA sections and recalled image sources."""
        task_type = str(payload.get('task_type') or '').strip()
        if task_type == 'group_proactive_topic':
            group = payload.get('group') if isinstance(payload.get('group'), dict) else {}
            recent_context = payload.get('group_recent_context') if isinstance(payload.get('group_recent_context'), dict) else {}
            group_id = str(group.get('group_id') or recent_context.get('group_id') or payload.get('group_id') or '').strip()
            if group_id.lower() == 'private':
                group_id = ''
            if not group_id or not self._scope_enabled(group_id):
                return {'outcome': 'available', 'fragments': []}
            packet = self._memory_service().assemble_tick_prompt(
                group_id=group_id,
                group_recent_context=recent_context,
                current_text=str(payload.get('current_text') or payload.get('current_user_message') or ''),
                task_type=task_type,
                batch_message_ids=payload.get('batch_message_ids') if isinstance(payload.get('batch_message_ids'), list) else None,
            )
            injected_refs = packet.get('l1_injected_message_refs')
            if not isinstance(injected_refs, list):
                injected_refs = packet.get('l1_injected_message_ids') if isinstance(packet.get('l1_injected_message_ids'), list) else []
            if injected_refs:
                self._memory_service().mark_l1_prompt_injected(
                    user_id='',
                    group_id=group_id,
                    injected_refs={'group_recent_context': injected_refs},
                )
            prompt_text = str(packet.get('prompt_text') or '').strip()
            result: dict[str, Any] = {'outcome': 'available', 'fragments': []}
            if prompt_text:
                result['fragments'].append({'slot': 'memory_tick', 'priority': 30, 'lines': prompt_text.splitlines()})
            source_facts = packet.get('l1_image_source_facts')
            if isinstance(source_facts, list):
                result['source_facts'] = [dict(item) for item in source_facts if isinstance(item, dict)]
            return result
        speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
        user_id = str(speaker.get('user_id') or '').strip()
        group_id = str(speaker.get('group_id') or payload.get('group_id') or '').strip()
        if group_id.lower() == 'private':
            group_id = ''
        if not self._scope_enabled(group_id):
            return {'outcome': 'available', 'fragments': []}
        fragments: list[dict[str, Any]] = []
        source_facts: list[dict[str, Any]] = []
        if user_id:
            try:
                lookup = getattr(self.services.framework, 'self_user_ids', None)
                try:
                    self_ids = lookup() if callable(lookup) else set()
                except Exception:
                    self_ids = set()
                assistant_user_id = next(iter(self_ids)) if isinstance(self_ids, set) and len(self_ids) == 1 else ''
                packet = self._memory_service().assemble_front_prompt(
                    user_id=user_id,
                    group_id=group_id,
                    current_text=str(payload.get('current_text') or ''),
                    subject_context_text=str(payload.get('quoted_text') or ''),
                    current_speaker=speaker,
                    user_profile_context=self._identity_profile_context(payload, speaker),
                    recalled_l2=payload.get('recalled_l2_memory') if isinstance(payload.get('recalled_l2_memory'), list) else None,
                    recalled_l3=payload.get('recalled_l3_user_profile') if isinstance(payload.get('recalled_l3_user_profile'), list) else None,
                    assistant_user_id=assistant_user_id,
                )
                front_prompt = packet.get('front_prompt') if isinstance(packet.get('front_prompt'), dict) else {}
                injected = front_prompt.get('l1_injected_message_refs') if isinstance(front_prompt.get('l1_injected_message_refs'), dict) else {}
                if not injected:
                    injected = front_prompt.get('l1_injected_message_ids') if isinstance(front_prompt.get('l1_injected_message_ids'), dict) else {}
                if isinstance(injected, dict) and any(isinstance(injected.get(key), list) and injected.get(key) for key in ('user_recent_context', 'group_recent_context')):
                    self._memory_service().mark_l1_prompt_injected(user_id=user_id, group_id=group_id, injected_refs=injected)
                prompt_text = str(packet.get('prompt_text') or '').strip()
                if prompt_text:
                    fragments.append({'slot': 'memory_l1_l2_l3', 'priority': 20, 'lines': prompt_text.splitlines()})
                source_facts = [dict(item) for item in (front_prompt.get('l1_image_source_facts') or []) if isinstance(item, dict)]
            except Exception as exc:
                self.services.audit('memory_front_prompt_contribution_failed', user_id=user_id, group_id=group_id, error_type=exc.__class__.__name__)
        build_lines = self._memory_build_lines(payload, speaker)
        if build_lines:
            fragments.append({'slot': 'memory_build', 'priority': 75, 'lines': build_lines})
        result: dict[str, Any] = {'outcome': 'available', 'fragments': fragments}
        if source_facts:
            result['source_facts'] = source_facts
        return result

    def record_router_turn_context(self, payload: dict[str, Any]) -> bool:
        """Persist one normalized framework turn with the prior best-effort semantics."""
        user_id = payload.get('user_id')
        group_id = payload.get('group_id')
        role = str(payload.get('role') or '')
        text = payload.get('text')
        message_id = str(payload.get('message_id') or '')
        display_name = str(payload.get('display_name') or '')
        sender_card = str(payload.get('sender_card') or '')
        nickname = str(payload.get('nickname') or '')
        scene = str(payload.get('scene') or ('group' if str(group_id or '').strip() else 'private'))
        user_name = display_name or nickname or ''
        wrote = False
        try:
            wrote = bool(record_user_recent_context(
                user_id,
                group_id=group_id,
                scene=scene,
                role=role,
                text=text,
                message_id=message_id,
                user_name=user_name,
                display_name=display_name,
                sender_card=sender_card,
                nickname=nickname,
                instruction_interaction=bool(payload.get('instruction_interaction')),
            )) or wrote
        except Exception as exc:
            self.services.audit('router_turn_user_recent_context_failed', error_type=exc.__class__.__name__)
        if role.strip().lower() != 'user':
            try:
                wrote = bool(record_group_recent_context(
                    group_id,
                    user_id,
                    role=role,
                    text=text,
                    message_id=message_id,
                    user_name=user_name,
                    display_name=display_name,
                    sender_card=sender_card,
                    nickname=nickname,
                )) or wrote
            except Exception as exc:
                self.services.audit('router_turn_group_recent_context_failed', error_type=exc.__class__.__name__)
        if role.strip().lower() == 'user':
            try:
                wrote = bool(append_user_memory(
                    str(user_id or ''),
                    str(text or ''),
                    group_id=group_id if str(group_id or '').strip() else 'private',
                    message_id=message_id,
                    source='live_user_turn',
                    confidence=0.82,
                )) or wrote
            except Exception as exc:
                self.services.audit('router_turn_user_memory_append_failed', error_type=exc.__class__.__name__)
        return wrote

    def mark_router_instruction_interaction(self, payload: dict[str, Any]) -> bool:
        """Upgrade the current L1 user turn without writing stable memory.

        Router invokes this only after it has already persisted the inbound turn.
        ``record_user_recent_context`` therefore upgrades that matching tail entry
        in place when the instruction flag is supplied; this operation deliberately
        never calls ``append_user_memory`` or the general turn recorder.
        """
        user_id = payload.get('user_id')
        group_id = payload.get('group_id')
        role = str(payload.get('role') or '')
        if role.strip().lower() != 'user':
            raise ValueError('instruction_interaction_requires_user_role')
        text = payload.get('text')
        message_id = str(payload.get('message_id') or '')
        display_name = str(payload.get('display_name') or '')
        sender_card = str(payload.get('sender_card') or '')
        nickname = str(payload.get('nickname') or '')
        scene = str(payload.get('scene') or ('group' if str(group_id or '').strip() else 'private'))
        return record_user_recent_context(
            user_id,
            group_id=group_id,
            scene=scene,
            role='user',
            text=text,
            message_id=message_id,
            display_name=display_name,
            sender_card=sender_card,
            nickname=nickname,
            instruction_interaction=True,
            upgrade_only=True,
        )

    @staticmethod
    def record_forward_incident(payload: dict[str, Any]) -> dict[str, Any]:
        """Persist a Router-prepared forwarded-message incident without re-parsing ingress."""
        forward_ids = payload.get('forward_ids')
        if not isinstance(forward_ids, list):
            return {'recorded': False, 'event_id': ''}
        return record_forward_incident(
            user_id=payload.get('user_id'),
            group_id=payload.get('group_id'),
            message_id=payload.get('message_id'),
            text=payload.get('text'),
            forward_ids=forward_ids,
            observed_at=str(payload.get('observed_at') or ''),
        )

    @staticmethod
    def _context_text(text: str, segments: list[dict], self_id: str, image_sources: list[dict], *, stickers: bool, message_id: str) -> str:
        return render_group_observation_text(
            text,
            segments,
            self_id,
            image_sources,
            include_stickers=stickers,
            message_id=message_id,
        )

    @staticmethod
    def _sensitive(text: str) -> bool:
        return group_observation_contains_sensitive_text(text)

    def capture_group_message(self, payload: dict[str, Any]) -> bool:
        group_id = str(payload.get('group_id') or '')
        user_id = str(payload.get('user_id') or '')
        message_id = str(payload.get('message_id') or '')
        raw_text = str(payload.get('raw_text') or '')
        segments = list(payload.get('message_segments') or [])
        try:
            image_service = self.services.plugin_service('interaction_trigger')
        except RuntimeError:
            image_service = None
        image_sources, image_audit = image_service.prepare_inbound_image_sources(payload.get('media') if isinstance(payload.get('media'), dict) else {}, segments, message_id, image_context='group_context_memory') if image_service is not None else ([], [])
        if image_audit:
            self.services.audit('group_memory_image_sources_collected', group_id=group_id, user_id=user_id, message_id=message_id, image_source_count=len(image_sources), items=image_audit[:4])
        clean = self._context_text(raw_text, segments, str(payload.get('self_id') or ''), image_sources, stickers=False, message_id=message_id)
        recent = self._context_text(raw_text, segments, str(payload.get('self_id') or ''), image_sources, stickers=True, message_id=message_id)
        self.services.audit('group_memory_capture_started', group_id=group_id, user_id=user_id, message_id=message_id, clean_chars=len(recent), source='group_observed_chat', preview=recent[:80])
        if not recent:
            self.services.audit('group_memory_capture_skipped_empty', group_id=group_id, user_id=user_id, message_id=message_id, clean_chars=0, source='group_observed_chat')
            return False
        if self._sensitive(recent):
            self.services.audit('group_memory_capture_skipped_sensitive', group_id=group_id, user_id=user_id, message_id=message_id, clean_chars=len(recent), source='group_observed_chat')
            return False
        try:
            record_group_recent_context(group_id, user_id, role='user', text=recent, message_id=message_id, source_facts=image_sources)
            forward_ids = [*snowluma_forward_records.extract_forward_segment_ids(segments), *snowluma_forward_records.extract_forward_ids_from_text(raw_text)]
            if forward_ids:
                record_forward_incident(user_id=user_id, group_id=group_id, message_id=message_id, text=recent, forward_ids=forward_ids)
            self.services.audit('group_recent_context_capture_written', group_id=group_id, user_id=user_id, message_id=message_id, clean_chars=len(recent), source='group_observed_chat')
        except Exception as exc:
            self.services.audit('group_recent_context_capture_failed', group_id=group_id, user_id=user_id, message_id=message_id, clean_chars=len(recent), source='group_observed_chat', error=str(exc)[:300])
        if len(clean) <= 4:
            self.services.audit('group_memory_capture_skipped_short', group_id=group_id, user_id=user_id, message_id=message_id, clean_chars=len(clean), source='group_observed_chat')
            return False
        wrote = append_group_memory(group_id, user_id, clean, sender_card=str(payload.get('sender_card') or ''), display_name=str(payload.get('display_name') or ''), nickname=str(payload.get('nickname') or ''), source='group_observed_chat', confidence=0.60, message_id=message_id)
        self.services.audit('group_memory_capture_written' if wrote else 'group_memory_capture_not_written', group_id=group_id, user_id=user_id, message_id=message_id, clean_chars=len(clean), source='group_observed_chat')
        return bool(wrote)

    def _require_owner(self, context: PluginContext) -> PluginResult | None:
        if _is_owner(context, self.owner_user_ids):
            return None
        return PluginResult.block(plugin=self.name, reason='owner_required', reply='只有主人可以管理记忆系统喵。')

    def _status(self, context: PluginContext) -> PluginResult:
        denied = self._require_owner(context)
        if denied is not None:
            return denied
        try:
            status = self._memory_service().status()
        except Exception as exc:
            return PluginResult.reply_(f'记忆状态读取失败：{exc.__class__.__name__}', plugin=self.name, payload={'handled': True, 'memory_action': 'status_failed'})
        l2_active = _count_from_status(status, 'l2_active')
        l2_count = _count_from_status(l2_active, 'row_count') if isinstance(l2_active, dict) else ''
        vector = _count_from_status(status, 'l2_vector_index')
        vector_fresh = _count_from_status(vector, 'fresh') if isinstance(vector, dict) else ''
        profiles = _count_from_status(status, 'profiles')
        user_profiles = _count_from_status(profiles, 'user_profile_v2_files') if isinstance(profiles, dict) else ''
        group_profiles = _count_from_status(profiles, 'group_profile_v2_files') if isinstance(profiles, dict) else ''
        reply = (
            '记忆系统状态：'
            f"L2 active={l2_count or 0}，vector_fresh={vector_fresh}，"
            f"user_profiles={user_profiles or 0}，group_profiles={group_profiles or 0}。"
        )
        self.services.audit('memory_plugin_status_requested', message_id=context.message_id, group_id=context.group_id, user_id=context.user_id)
        return PluginResult.reply_(reply, plugin=self.name, payload={'handled': True, 'reply': reply, 'memory_action': 'status', 'memory_status': status})

    def _recall(self, context: PluginContext, text: str) -> PluginResult:
        denied = self._require_owner(context)
        if denied is not None:
            return denied
        query = text
        for prefix in RECALL_PREFIXES:
            if query.startswith(prefix):
                query = query[len(prefix):].strip()
                break
        if not query:
            return PluginResult.reply_('请给出要召回的查询文本喵。', plugin=self.name, payload={'handled': True, 'memory_action': 'recall_missing_query'})
        try:
            result = self._memory_service().recall_l2(user_id=context.user_id, group_id=context.group_id, query=query, top_k=int(self.config.get('debug_top_k') or 5), min_score=0.0)
        except Exception as exc:
            return PluginResult.reply_(f'记忆召回失败：{exc.__class__.__name__}', plugin=self.name, payload={'handled': True, 'memory_action': 'recall_failed'})
        items = result.get('items') if isinstance(result.get('items'), list) else []
        lines = [f'记忆召回：{len(items)} 条']
        for item in items[:5]:
            text_value = str(item.get('text') or item.get('content') or item.get('summary') or '')[:80]
            score = item.get('score') if item.get('score') is not None else item.get('hybrid_score')
            lines.append(f'- {score}: {text_value}')
        reply = '\n'.join(lines)
        return PluginResult.reply_(reply, plugin=self.name, payload={'handled': True, 'reply': reply, 'memory_action': 'recall_l2', 'memory_recall': result})

    def _inspect_l2(self, context: PluginContext, text: str) -> PluginResult:
        denied = self._require_owner(context)
        if denied is not None:
            return denied
        try:
            result = self._memory_service().inspect_l2(user_id=context.user_id, group_id=context.group_id, limit=int(self.config.get('inspect_limit') or 10))
        except Exception as exc:
            return PluginResult.reply_(f'L2 检查失败：{exc.__class__.__name__}', plugin=self.name, payload={'handled': True, 'memory_action': 'inspect_l2_failed'})
        items = result.get('items') if isinstance(result.get('items'), list) else []
        reply = f'L2 稳定记忆：{len(items)} 条。'
        return PluginResult.reply_(reply, plugin=self.name, payload={'handled': True, 'reply': reply, 'memory_action': 'inspect_l2', 'memory_inspect': result})

    def _daily_audit(self, context: PluginContext) -> PluginResult:
        denied = self._require_owner(context)
        if denied is not None:
            return denied
        import time

        try:
            result = self._memory_service().daily_audit(now=time.time())
        except Exception as exc:
            return PluginResult.reply_(f'记忆审计启动失败：{exc.__class__.__name__}', plugin=self.name, payload={'handled': True, 'memory_action': 'daily_audit_failed'})
        warning_count = len(result.get('warnings') or []) if isinstance(result, dict) else 0
        report_path = str(result.get('report_path') or '') if isinstance(result, dict) else ''
        reply = f'记忆审计完成：warnings={warning_count}，report={report_path}'
        return PluginResult.reply_(reply, plugin=self.name, payload={'handled': True, 'reply': reply, 'memory_action': 'daily_audit', 'memory_audit': result})

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        event_type = str(event.get('event_type') or '')
        payload = event.get('payload') if isinstance(event.get('payload'), dict) else {}
        if event_type == 'qqa.inbound_activity.v1':
            try:
                memory_runtime.record_inbound_activity(
                    route_scene=str(payload.get('scene') or ''),
                    group_id=payload.get('group_id'),
                    user_id=payload.get('user_id'),
                    message_id=str(payload.get('message_id') or ''),
                    text=str(payload.get('text') or ''),
                )
            except Exception as exc:
                self.services.audit(
                    'memory_inbound_activity_record_failed',
                    scene=str(payload.get('scene') or ''),
                    group_id=str(payload.get('group_id') or ''),
                    user_id=str(payload.get('user_id') or ''),
                    message_id=str(payload.get('message_id') or ''),
                    error_type=exc.__class__.__name__,
                )
                raise
            return PluginResult.handoff(plugin=self.name, reason='memory_inbound_activity_recorded')
        if event_type == 'air.model_final.v1':
            return self._handle_model_final_event(payload)
        if event_type != 'air.outbound_delivered.v1':
            return PluginResult.pass_(plugin=self.name, reason='event_not_owned')
        try:
            wrote = self.record_outbound_context(payload)
        except Exception as exc:
            self.services.audit('memory_outbound_context_record_failed', error_type=exc.__class__.__name__)
            return PluginResult.reply_('', plugin=self.name, payload={'outbound_context': {'outcome': 'failed', 'error_type': exc.__class__.__name__}})
        return PluginResult.reply_('', plugin=self.name, payload={'outbound_context': {'outcome': 'success', 'wrote': bool(wrote)}})

    def _handle_model_final_event(self, payload: dict[str, Any]) -> PluginResult:
        metadata = payload.get('metadata') if isinstance(payload.get('metadata'), dict) else {}
        evidence = metadata.get('memory_build_evidence')
        if not isinstance(evidence, dict) or payload.get('output_is_interim') is True:
            return PluginResult.pass_(plugin=self.name, reason='model_final_memory_evidence_absent')
        turn = payload.get('turn') if isinstance(payload.get('turn'), dict) else {}
        origin = str(payload.get('origin') or '')
        task_type = str(turn.get('task_type') or '').strip()
        if task_type == 'group_proactive_topic':
            return PluginResult.pass_(plugin=self.name, reason='model_final_proactive_topic_excluded')
        route_scene = ''
        group_id = ''
        user_id = ''
        route_key = ''
        if origin == 'persistent_backend':
            speaker = turn.get('current_speaker') if isinstance(turn.get('current_speaker'), dict) else {}
            group = turn.get('group') if isinstance(turn.get('group'), dict) else {}
            group_id = str(speaker.get('group_id') or group.get('group_id') or '').strip()
            user_id = str(speaker.get('user_id') or turn.get('speaker_user_id') or '').strip()
            route_scene = 'group' if group_id else 'private'
        elif origin == 'session_mirror':
            route = turn.get('route') if isinstance(turn.get('route'), dict) else {}
            route_scene = str(route.get('scene') or '').strip()
            group_id = str(route.get('group_id') or '').strip()
            user_id = str(route.get('user_id') or '').strip()
            route_key = str(route.get('route_key') or '').strip()
        if route_scene != 'private' or group_id:
            return PluginResult.pass_(plugin=self.name, reason='model_final_memory_not_eligible')
        normalized = memory_runtime.normalize_evidence(evidence)
        if len(normalized) != 1:
            return PluginResult.pass_(plugin=self.name, reason='model_final_memory_evidence_invalid')
        candidate = normalized[0]
        if not re.fullmatch(r'\d{5,20}', candidate['subject_user_id']):
            return PluginResult.pass_(plugin=self.name, reason='model_final_memory_evidence_invalid')
        raw_ids = evidence.get('evidence_message_ids') or evidence.get('message_ids') or evidence.get('evidence_ids') or []
        if isinstance(raw_ids, (str, int)):
            raw_ids = [raw_ids]
        speaker = str(turn.get('speaker_user_id') or '').strip()
        inbound_id = str(turn.get('inbound_message_id') or '').strip()
        if (
            not speaker
            or candidate['subject_user_id'] != speaker
            or str(evidence.get('group_id') or '').strip()
            or not re.fullmatch(r'\d{1,20}', inbound_id)
            or not isinstance(raw_ids, list)
            or [str(item).strip() for item in raw_ids] != [inbound_id]
            or (origin == 'session_mirror' and user_id != speaker)
        ):
            return PluginResult.pass_(plugin=self.name, reason='model_final_memory_provenance_mismatch')
        if not self._scope_enabled(group_id):
            return PluginResult.pass_(plugin=self.name, reason='memory_scope_disabled')
        try:
            result = memory_runtime.evaluate_build_trigger({
                'source_kind': 'model_final',
                'subtype': 'private_direct_reply',
                'evidence': candidate,
                'reply_text': str(payload.get('reply_text') or ''),
                'task_type': task_type,
                'route_scene': route_scene,
                'group_id': group_id,
            })
        except Exception as exc:
            self.services.audit(
                'model_final_memory_build_failed',
                origin=origin,
                route_key=route_key,
                source='private_direct_reply',
                error_type=exc.__class__.__name__,
            )
            raise
        self.services.audit(
            'model_final_memory_build_checked',
            origin=origin,
            route_key=route_key,
            scene=route_scene,
            group_id=group_id,
            user_id=user_id,
            source='private_direct_reply',
            enqueued=int(result.get('enqueued') or 0),
            reason=str(result.get('reason') or ''),
        )
        return PluginResult.handoff(plugin=self.name, reason='model_final_memory_build_checked')

    @staticmethod
    def record_outbound_context(payload: dict[str, Any]) -> bool:
        """Persist an already-delivered framework output without re-sending it."""
        scene = str(payload.get('scene') or '').strip()
        user_id = str(payload.get('user_id') or '').strip()
        group_id = str(payload.get('group_id') or '').strip()
        text = str(payload.get('text') or '').strip()
        message_id = str(payload.get('message_id') or '').strip()
        if not user_id or not text or scene not in {'group', 'private'}:
            return False
        if scene == 'group':
            append_group_memory(
                group_id, user_id, text,
                sender_card=str(payload.get('sender_card') or ''),
                display_name=str(payload.get('display_name') or ''),
                nickname=str(payload.get('nickname') or ''),
                source='group_bot_reply', confidence=1.0, message_id=message_id,
            )
            record_group_recent_context(group_id, user_id, role='assistant', text=text, message_id=message_id)
            return True
        plugin_metadata = payload.get('plugin_metadata') if isinstance(payload.get('plugin_metadata'), dict) else {}
        memory_metadata = plugin_metadata.get('memory') if isinstance(plugin_metadata.get('memory'), dict) else {}
        return bool(record_user_recent_context(
            user_id, group_id='', scene='private', role='assistant', text=text, message_id=message_id,
            instruction_interaction=memory_metadata.get('instruction_interaction') is True,
        ))

    def on_tick(self) -> None:
        return None

    def shutdown(self) -> None:
        return None

    def admin_action(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if action != 'knowledge_manifest' or params:
            raise ValueError('unknown_memory_admin_action')
        return {'manifest': read_knowledge_manifest_snapshot()}

    def admin_schema(self) -> dict[str, Any]:
        scope = self.config.get('scope') or {}
        recall = self.config.get('recall') or {}
        retention = self.config.get('retention') or {}
        return {
            'name': self.name,
            'title': 'Memory',
            'description': 'QQMA L1/L2/L3 memory status, recall debugging, prompt injection controls, retention policy, and reliability audits.',
            'settings': [
                {'key': 'scope.enabled_groups', 'type': 'group_list', 'label': 'Enabled groups', 'default': list(scope.get('enabled_groups') or [])},
                {'key': 'scope.disabled_groups', 'type': 'group_list', 'label': 'Disabled groups', 'default': list(scope.get('disabled_groups') or [])},
                {'key': 'recall.l2_top_k', 'type': 'number', 'label': 'L2 recall top K', 'default': int(recall.get('l2_top_k') or 8)},
                {'key': 'recall.l3_top_k', 'type': 'number', 'label': 'L3 recall top K', 'default': int(recall.get('l3_top_k') or 5)},
                {'key': 'retention.l1_days', 'type': 'number', 'label': 'L1 retention days', 'default': int(retention.get('l1_days') or 7)},
                {'key': 'retention.l2_status', 'type': 'select', 'label': 'Default L2 status', 'options': ['active', 'archived', 'retired'], 'default': str(retention.get('l2_status') or 'active')},
            ],
            'actions': [
                {'key': 'knowledge_manifest', 'label': 'Inspect knowledge manifest', 'danger': False},
            ],
            'status': {
                'service': 'qqa_plugin_sdk.MemoryService',
                'state_dir': str(self.services.state_dir or ''),
                'owner_user_ids': list(self.owner_user_ids),
                'runtime_module': 'plugins.memory',
                'prompt_injection_owner': 'qq_agent_service.app.openclaw_persistent_backend',
            },
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> MemoryPlugin:
    return MemoryPlugin(config=config, services=services)
