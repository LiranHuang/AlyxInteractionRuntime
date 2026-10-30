from __future__ import annotations

import hashlib
import re
from typing import Any
from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.interaction_trigger import runtime as proactive_runtime
from plugins.interaction_trigger import image_context, image_sources
from qq_agent_service.app.mention_rendering import (
    group_observation_contains_sensitive_text,
    render_group_observation_text,
)

QQMA_REPLY_MODE_THRESHOLD = 0.2
QQMA_REPLY_MODE_ROLL_SALT = 'qqma-reply-modality-roll-v1'
QQMA_PROMPT_FRAGMENTS_OPERATION = 'interaction_trigger.qqma_prompt_fragments.v1'
QQMA_OUTPUT_ACTION_OPERATION = 'interaction_trigger.qqma_output_action.v1'

GROUP_BATCH_RECORD_OPERATION = 'interaction_trigger.group_batch_record.v1'
LIFECYCLE_START_OPERATION = 'interaction_trigger.lifecycle_start.v1'
LIFECYCLE_STOP_OPERATION = 'interaction_trigger.lifecycle_stop.v1'
CONVERSATION_TRIGGER_OPERATION = 'interaction_trigger.conversation_trigger.v1'
IMAGE_CONTEXT_OPERATION = 'interaction_trigger.image_context.v1'
GROUP_OBSERVATION_OPERATION = 'interaction_trigger.group_observation.v1'

def extract_textual_bot_mention(content: str) -> tuple[bool, str, str, str]:
    """Detect textual @Alyx / Alyx wake-ups in raw text.

    Returns: (hit, source, matched_prefix, preserved_text)
    - hit: whether the message should be treated as directly mentioning the bot
    - source: textual_at|textual_name|textual_at_tail|none
    - matched_prefix: the portion that matched the wake-up (for auditing/debug)
    - preserved_text: the original message text; mention detection must never rewrite content
    """
    raw = str(content or '').strip()
    if not raw:
        return False, 'none', '', ''

    # Support the common group-card suffix like: @Alyx(稳定性测试中)
    mention_suffix = r'(?:\s*[\(（][^\)）]*[\)）])?'

    # 1) @Alyx / ＠Alyx
    m_at = re.match(rf'^[\s\u3000]*[@＠]\s*(alyx){mention_suffix}(?=$|[\s\u3000:：,，.!?！？])', raw, flags=re.I)
    if m_at:
        prefix = raw[:m_at.end()].strip()
        return True, 'textual_at', prefix, raw

    # 2) Alyx 开头 + 分隔符
    m_name = re.match(rf'^[\s\u3000]*(alyx){mention_suffix}(?=$|[\s\u3000:：,，.!?！？])', raw, flags=re.I)
    if m_name:
        prefix = raw[:m_name.end()].strip()
        return True, 'textual_name', prefix, raw

    # 3) Alyx 开头 + 无分隔常见唤醒短句白名单
    m_head = re.match(rf'^[\s\u3000]*(alyx){mention_suffix}(.+)$', raw, flags=re.I)
    if m_head:
        suffix = str(m_head.group(2) or '').strip()
        wake_starts = (
            '在不在', '在吗', '醒醒', '你好', '帮我', '查', '查询', '绑定', 'help', '帮助'
        )
        if any(suffix.lower().startswith(x.lower()) for x in wake_starts):
            prefix = raw[:m_head.end() - len(suffix)].strip()
            return True, 'textual_name', prefix, raw

    # 4) 尾部 @Alyx
    m_tail = re.search(rf'([\s\u3000]*[@＠]\s*alyx{mention_suffix}[\s\u3000]*)$', raw, flags=re.I)
    if m_tail:
        return True, 'textual_at_tail', m_tail.group(0).strip(), raw

    return False, 'none', '', raw


def classify_conversation_trigger(payload: dict[str, Any]) -> dict[str, Any]:
    """Decide whether normalized inbound facts initiate a model conversation."""
    scene = str(payload.get('scene') or '').strip()
    text = str(payload.get('content') or '').strip()
    raw_text = str(payload.get('raw_text') or '').strip()
    segments = payload.get('message_segments') if isinstance(payload.get('message_segments'), list) else []
    self_id = str(payload.get('bot_self_id') or '').strip()
    at_hit = scene == 'private' or bool(self_id and any(
        isinstance(seg, dict) and seg.get('type') == 'at' and isinstance(seg.get('data'), dict)
        and str(seg['data'].get('qq') or '').strip() == self_id for seg in segments
    ))
    textual_hit, textual_source, prefix, clean = extract_textual_bot_mention(text)
    text_origin = 'content'
    if not textual_hit and raw_text:
        textual_hit, textual_source, prefix, raw_clean = extract_textual_bot_mention(raw_text)
        if textual_hit:
            clean = raw_clean
            text_origin = 'raw_text'
    reply_hit = scene == 'group' and payload.get('reply_to_bot') is True
    auto_reply_text = re.sub(r'\s+', '', raw_text or text)
    suppress_auto_reply = scene == 'private' and auto_reply_text.startswith(('[自动回复]', '【自动回复】'))
    triggered = bool(at_hit or textual_hit or reply_hit)
    source = 'qq_at_segment' if at_hit else (textual_source if textual_hit else ('reply_to_bot' if reply_hit else 'none'))
    return {
        'triggered': triggered, 'at_segment': bool(at_hit), 'textual': bool(textual_hit),
        'source': source, 'matched_prefix': prefix, 'text_origin': text_origin,
        'reply_to_bot': bool(reply_hit), 'suppress_auto_reply': suppress_auto_reply,
        'needs_reply_lookup': bool(scene == 'group' and not triggered and any(isinstance(seg, dict) and seg.get('type') == 'reply' for seg in segments)),
    }


def _reply_strategy_prompt_lines(payload: dict) -> list[str]:
    task_type = str(payload.get('task_type') or '').strip()
    reply_delivery = payload.get('reply_delivery') if isinstance(payload.get('reply_delivery'), dict) else {}
    group_obj = payload.get('group') if isinstance(payload.get('group'), dict) else {}
    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    group_id = str(group_obj.get('group_id') or speaker.get('group_id') or payload.get('group_id') or '').strip()
    if group_id.lower() == 'private':
        group_id = ''
    is_topic_tick = task_type == 'group_proactive_topic'
    is_direct_group_mention = bool(group_id and reply_delivery.get('direct_bot_mention'))
    is_private_direct = bool(str(speaker.get('user_id') or '').strip() and not group_id)
    if not (is_topic_tick or is_direct_group_mention or is_private_direct):
        return []

    batch_id = str(payload.get('batch_id') or '').strip()
    message_id = str(payload.get('message_id') or '').strip()
    batch_message_ids = [str(value).strip() for value in (payload.get('batch_message_ids') or []) if str(value).strip()]
    current = str(payload.get('current_user_message') or payload.get('current_text') or payload.get('content') or '').strip()
    if is_topic_tick and batch_id:
        roll_key_source, roll_key = 'batch_id', batch_id
    elif message_id:
        roll_key_source, roll_key = 'message_id', message_id
    elif batch_message_ids:
        roll_key_source, roll_key = 'batch_message_ids', '|'.join(batch_message_ids)
    else:
        roll_key_source = 'content_fallback'
        roll_key = hashlib.sha256(current.encode()).hexdigest()
    roll_hex = hashlib.sha256(
        f'{QQMA_REPLY_MODE_ROLL_SALT}|{task_type}|{group_id}|{roll_key}'.encode()
    ).hexdigest()[:13]
    reply_mode_roll = int(roll_hex, 16) / float((16 ** 13) - 1)
    reply_mode = 'text' if reply_mode_roll > QQMA_REPLY_MODE_THRESHOLD else 'voice'
    payload['_reply_strategy'] = {
        'general_reply_mode_roll': round(reply_mode_roll, 6),
        'threshold': QQMA_REPLY_MODE_THRESHOLD,
        'reply_mode': reply_mode,
        'roll_key_source': roll_key_source,
    }
    return [
        '【本轮回复策略】',
        f'roll={reply_mode_roll:.6f}；>0.2文本，≤0.2用Alyx语音技能；仅实际回复，NO_REPLY/POKE不变。',
    ]


def _tick_batch_prompt_lines(payload: dict[str, Any]) -> list[str]:
    """Render the sealed interaction batch without depending on Memory."""
    if str(payload.get('task_type') or '').strip() != 'group_proactive_topic':
        return []
    recent = payload.get('group_recent_context') if isinstance(payload.get('group_recent_context'), dict) else {}
    entries = recent.get('entries') if isinstance(recent.get('entries'), list) else []
    rows: list[str] = []
    for raw in entries[:10]:
        if not isinstance(raw, dict):
            continue
        message_id = str(raw.get('message_id') or '').strip()
        user_id = str(raw.get('user_id') or '').strip()
        text = ' '.join(str(raw.get('text') or '').split())[:420]
        if not message_id or not user_id or not text:
            continue
        rows.append(f'- message_id={message_id}; user_id={user_id}; text={text}')
    if not rows:
        return []
    batch_id = str(payload.get('batch_id') or recent.get('batch_id') or '').strip()
    group = payload.get('group') if isinstance(payload.get('group'), dict) else {}
    group_id = str(group.get('group_id') or recent.get('group_id') or '').strip()
    return [
        '【近期未读上下文】',
        f'batch_id={batch_id} | group_id={group_id} | messages={len(rows)}',
        *rows,
    ]


def _proactive_poke_decision(text: str, metadata: dict[str, Any] | None, turn: dict[str, Any] | None) -> dict[str, Any]:
    if str((turn or {}).get('task_type') or '').strip() != 'group_proactive_topic':
        return {'requested': False, 'user_id': '', 'reason': 'not_proactive_topic'}
    if str(text or '').strip().upper() != 'POKE':
        return {'requested': False, 'user_id': '', 'reason': 'reply_not_poke'}
    delivery = (turn or {}).get('reply_delivery') if isinstance((turn or {}).get('reply_delivery'), dict) else {}
    if not bool(delivery.get('allow_poke')):
        return {'requested': True, 'user_id': '', 'reason': 'poke_not_allowed'}
    uid = str((metadata or {}).get('user_id') or '').strip()
    allowed = {
        str(item or '').strip()
        for item in (delivery.get('poke_user_ids') if isinstance(delivery.get('poke_user_ids'), list) else [])
        if str(item or '').strip()
    }
    if not uid:
        return {'requested': True, 'user_id': '', 'reason': 'missing_user_id'}
    if allowed and uid not in allowed:
        return {'requested': True, 'user_id': '', 'reason': 'user_id_not_in_poke_candidates', 'requested_user_id': uid}
    return {'requested': True, 'user_id': uid, 'reason': 'ok'}


def _reply_target_decision(
    text: str,
    metadata: dict[str, Any] | None,
    turn: dict[str, Any] | None,
) -> dict[str, Any]:
    """Project the plugin-owned topic target onto AIR's generic reply surface."""
    clean_reply = str(text or '').strip().upper()
    if not clean_reply or clean_reply in {'NO_REPLY', '__NO_REPLY__', 'POKE'}:
        return {}
    delivery = (turn or {}).get('reply_delivery') if isinstance((turn or {}).get('reply_delivery'), dict) else {}
    if delivery.get('quote_from_metadata_message_id') is not True:
        return {}
    message_id = str((metadata or {}).get('message_id') or '').strip()
    if re.fullmatch(r'-?[0-9]{1,20}', message_id) is None:
        return {}
    user_id = str((metadata or {}).get('user_id') or '').strip()
    if user_id and re.fullmatch(r'[0-9]{5,20}', user_id) is None:
        user_id = ''
    return {
        'message_id': message_id,
        'user_id': user_id,
        'mention_user': bool(delivery.get('quote_metadata_with_at') is True and user_id),
    }


class InteractionTriggerPlugin:
    """Canonical owner for conversation triggers and proactive interaction ticks."""

    name = 'interaction_trigger'
    priority = 59

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def prepare_inbound_image_sources(self, media, message_segments, message_id, *, image_context='current_user_message'):
        return image_sources.prepare_inbound_image_sources(media, message_segments, message_id, image_context=image_context)

    def _scope_enabled(self, group_id: str) -> bool:
        scope = self.config.get('scope') if isinstance(self.config.get('scope'), dict) else {}
        group_id = str(group_id or '').strip()
        disabled = {str(item).strip() for item in (scope.get('disabled_groups') or [])}
        enabled = {str(item).strip() for item in (scope.get('enabled_groups') or [])}
        return bool(group_id and group_id not in disabled and (group_id in enabled or scope.get('default', 'enabled') != 'disabled'))

    def setup(self, services: PluginServices) -> None:
        self.services = services
        framework = services.framework
        proactive_runtime.configure(
            self.config,
            prompt_fragment_collector=services.qqma_prompt_fragment_collector,
            self_user_ids_provider=getattr(framework, 'self_user_ids', None),
            memory_service_provider=services.optional_memory_service,
            model_task_submitter=getattr(framework, 'submit_air_model_task', None),
        )

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_qqa_internal_operation') or '').strip()
        if operation == GROUP_OBSERVATION_OPERATION:
            payload = context.extras.get('_qqa_internal_payload')
            if not isinstance(payload, dict):
                return PluginResult.pass_(plugin=self.name, reason='group_observation_invalid')
            group_id = str(payload.get('group_id') or '').strip()
            if not self._scope_enabled(group_id):
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'success', 'wrote': False}})
            segments = payload.get('message_segments') if isinstance(payload.get('message_segments'), list) else []
            message_id = str(payload.get('message_id') or '')
            sources, _ = self.prepare_inbound_image_sources(payload.get('media') if isinstance(payload.get('media'), dict) else {}, segments, message_id, image_context='group_context_memory')
            text = render_group_observation_text(
                str(payload.get('raw_text') or ''),
                segments,
                str(payload.get('self_id') or ''),
                sources,
                include_stickers=True,
                message_id=message_id,
            )
            wrote = False
            if text and not group_observation_contains_sensitive_text(text):
                result = self.record_group_batch_message(group_id=group_id, user_id=str(payload.get('user_id') or ''), message_id=message_id, text=text, source_facts=sources)
                wrote = bool(isinstance(result, dict) and result.get('recorded'))
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'success', 'wrote': wrote}})
        if operation == IMAGE_CONTEXT_OPERATION:
            payload = context.extras.get('_qqa_internal_payload')
            if not isinstance(payload, dict):
                return PluginResult.pass_(plugin=self.name, reason='image_context_invalid')
            return PluginResult.reply_('', plugin=self.name, payload={'decision': image_context.project_image_context(payload)})
        if operation == QQMA_OUTPUT_ACTION_OPERATION:
            payload = context.extras.get('_qqa_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            state = payload.get('state')
            output_context = payload.get('context') if isinstance(payload.get('context'), dict) else {}
            if not isinstance(state, dict) or not isinstance(state.get('metadata'), dict):
                return PluginResult.pass_(plugin=self.name, reason='output_action_state_invalid')
            group_id = str(output_context.get('group_id') or '').strip()
            if self._scope_enabled(group_id) and output_context.get('source_kind') == 'air_model_reply' and output_context.get('scene') == 'group':
                turn = output_context.get('turn_context') if isinstance(output_context.get('turn_context'), dict) else {}
                decision = _proactive_poke_decision(str(state.get('reply') or ''), state['metadata'], turn)
                if decision.get('requested') is True:
                    state['reply'] = '__NO_REPLY__'
                    target_id = str(decision.get('user_id') or '').strip()
                    if target_id:
                        state['audit_events'].append({'event_type': 'air_adapter_action_requested', 'payload': {
                            'action': 'poke', 'target_id': target_id, 'group_id': group_id,
                        }})
                    else:
                        state['audit_events'].append({'event_type': 'air_adapter_action_rejected', 'payload': {
                            'action': 'poke', 'reason': str(decision.get('reason') or ''),
                            'group_id': group_id,
                        }})
                else:
                    reply_target = _reply_target_decision(str(state.get('reply') or ''), state['metadata'], turn)
                    if reply_target:
                        state['audit_events'].append({'event_type': 'air_reply_target_requested', 'payload': {
                            **reply_target,
                            'group_id': group_id,
                        }})
                state['metadata'].pop('air_output_action', None)
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'state': state}})
        if operation == QQMA_PROMPT_FRAGMENTS_OPERATION:
            payload = context.extras.get('_qqa_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            fragments = []
            batch_lines = _tick_batch_prompt_lines(payload)
            if batch_lines:
                fragments.append({'slot': 'tick_batch_context', 'priority': 99, 'lines': batch_lines})
            lines = _reply_strategy_prompt_lines(payload)
            if lines:
                fragments.append({'slot': 'reply_strategy', 'priority': 15, 'lines': lines})
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'fragments': fragments}})
        if operation == CONVERSATION_TRIGGER_OPERATION:
            payload = context.extras.get('_qqa_internal_payload')
            if not isinstance(payload, dict):
                return PluginResult.pass_(plugin=self.name, reason='conversation_trigger_invalid')
            return PluginResult.reply_('', plugin=self.name, payload={'decision': classify_conversation_trigger(payload)})
        if operation in {LIFECYCLE_START_OPERATION, LIFECYCLE_STOP_OPERATION}:
            try:
                if operation == LIFECYCLE_START_OPERATION:
                    self.start()
                    outcome = 'started'
                else:
                    self.stop()
                    outcome = 'stopped'
            except Exception as exc:
                return PluginResult.reply_('', plugin=self.name, payload={
                    'proactive_operation': operation,
                    'decision': {'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}'},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'proactive_operation': operation,
                'decision': {'outcome': outcome},
            })
        if operation == GROUP_BATCH_RECORD_OPERATION:
            payload = context.extras.get('_qqa_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            record = payload.get('record')
            if not isinstance(record, dict) or not isinstance(record.get('source_facts'), list):
                return PluginResult.pass_(plugin=self.name, reason='group_batch_record_invalid')
            try:
                result = self.record_group_batch_message(
                    group_id=str(record.get('group_id') or ''),
                    user_id=str(record.get('user_id') or ''),
                    message_id=str(record.get('message_id') or ''),
                    text=str(record.get('text') or ''),
                    source_facts=list(record['source_facts']),
                )
            except Exception as exc:
                return PluginResult.reply_('', plugin=self.name, payload={
                    'proactive_operation': operation,
                    'decision': {'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}'},
                })
            if not isinstance(result, dict):
                return PluginResult.reply_('', plugin=self.name, payload={
                    'proactive_operation': operation,
                    'decision': {'outcome': 'failed', 'error': 'invalid_group_batch_record_result'},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'proactive_operation': operation,
                'decision': {'outcome': 'success', 'result': dict(result)},
            })
        return PluginResult.pass_(plugin=self.name, reason='lifecycle_only')

    def start(self) -> None:
        proactive_runtime.start()

    def stop(self, timeout_seconds: float = 3.0) -> None:
        proactive_runtime.stop(timeout_seconds=timeout_seconds)

    def record_group_batch_message(self, **kwargs: Any) -> dict[str, Any]:
        return proactive_runtime.record_group_batch_message(**kwargs)

def create_plugin(config=None, services=None):
    return InteractionTriggerPlugin(config=config, services=services)
