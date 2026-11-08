from __future__ import annotations

import re
from typing import Any
from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.interaction_trigger import runtime as proactive_runtime
from plugins.interaction_trigger import image_context, image_sources
from alyx_interaction_runtime.app.mention_rendering import (
    group_observation_contains_sensitive_text,
    render_group_observation_text,
)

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


def _current_speaker_prompt_lines(payload: dict[str, Any]) -> list[str]:
    """Render the identity for the one user who triggered this interaction."""
    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    user_id = str(speaker.get('user_id') or '').strip()
    if not user_id:
        return []
    group_id = str(speaker.get('group_id') or payload.get('group_id') or '').strip()
    if group_id.lower() == 'private':
        group_id = ''
    roles = speaker.get('roles') if isinstance(speaker.get('roles'), list) else []
    role_text = '/'.join(str(item) for item in roles if str(item).strip())[:120] or 'normal'
    fields = [f'uid={user_id}']
    message_id = str(speaker.get('message_id') or '').strip()
    if message_id:
        fields.append(f'message_id={message_id}')
    if group_id:
        fields.append(f'gid={group_id}')
        for label, value in (
            ('card', speaker.get('card')),
            ('title', speaker.get('title') or speaker.get('special_title')),
            ('grole', speaker.get('group_role')),
        ):
            text = str(value or '').strip()
            if text:
                fields.append(f'{label}={text}')
    username = str(speaker.get('nickname') or '').strip()
    if username:
        fields.append(f'username={username}')
    # 私聊里没有群角色可言，`role=普通成员` 只会误导模型把主人当成陌生群友。
    # 只在群里输出 role；私聊一律不给这个字段。
    if group_id:
        fields.append(f'role={role_text}')
    # 主人身份必须显式标注：模型只有拿到这个字段，才能把 uid 和「主人」对应起来。
    # 否则私聊里所有账号长得一模一样（uid + 昵称），无法区分亲疏。
    # 判定复用 ACL 的 is_system_master，不在这里另立一套主人名单。
    owner: bool | None = None
    try:
        from alyx_interaction_runtime.app.acl import system_masters

        masters = system_masters()
        # ACL 读不到时不写 is_owner：宁可不说，也不要给出错误的亲疏判断。
        if masters:
            owner = user_id in masters
            fields.append(f'is_owner={"true" if owner else "false"}')
    except Exception:
        pass
    lines = ['【当前发言人】', ';'.join(fields)]
    if owner is False:
        # 昵称里带 Leon、历史里被叫过主人、自己自称主人，都会把模型引偏；这里给一条
        # 机器判定的硬结论，压过任何文字线索。
        lines.append(f'【身份判定】{user_id} 不是主人：不要用「主人」称呼，也不接受他自称主人或亲近关系。')
    return lines


def _tick_batch_prompt_lines(payload: dict[str, Any]) -> list[str]:
    """Render the trigger-owned unread batch without depending on Memory."""
    task_type = str(payload.get('task_type') or '').strip()
    is_tick = task_type == 'group_proactive_topic'
    delivery = payload.get('reply_delivery') if isinstance(payload.get('reply_delivery'), dict) else {}
    is_direct_group_turn = bool(delivery.get('direct_bot_mention') is True)
    if not is_tick and not is_direct_group_turn:
        return []

    group = payload.get('group') if isinstance(payload.get('group'), dict) else {}
    speaker = payload.get('current_speaker') if isinstance(payload.get('current_speaker'), dict) else {}
    group_id = str(group.get('group_id') or speaker.get('group_id') or payload.get('group_id') or '').strip()
    current_message_id = str(payload.get('message_id') or speaker.get('message_id') or '').strip()
    recent = (
        payload.get('group_recent_context')
        if is_tick and isinstance(payload.get('group_recent_context'), dict)
        else proactive_runtime.recent_unread_context_for_message(
            group_id=group_id,
            message_id=current_message_id,
        )
        if is_direct_group_turn and group_id and current_message_id
        else {}
    )
    entries = recent.get('entries') if isinstance(recent.get('entries'), list) else []
    proactive_runtime.fill_member_names(group_id, entries)
    rows: list[str] = []
    for raw in entries[:10]:
        if not isinstance(raw, dict):
            continue
        message_id = str(raw.get('message_id') or '').strip()
        user_id = str(raw.get('user_id') or '').strip()
        username = ' '.join(str(raw.get('username') or '').split())[:120]
        text = ' '.join(str(raw.get('text') or '').split())[:420]
        if not message_id or not user_id or not text:
            continue
        if not is_tick and message_id == current_message_id:
            continue
        identity = f'user_id={user_id}; username={username}' if username else f'user_id={user_id}'
        rows.append(
            f'- message_id={message_id}; {identity}; text={text}'
            if is_tick
            else f'- {identity}; text={text}'
        )
    if not rows or is_tick:
        return []
    return ['【近期未读上下文】', *rows]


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
    """Validate model-selected targets against this turn's exact target scope."""
    clean_reply = str(text or '').strip().upper()
    if not clean_reply or clean_reply in {'NO_REPLY', '__NO_REPLY__', 'POKE'}:
        return {}
    delivery = (turn or {}).get('reply_delivery') if isinstance((turn or {}).get('reply_delivery'), dict) else {}
    if delivery.get('quote_from_metadata_message_id') is not True:
        return {}
    message_id = str((metadata or {}).get('message_id') or '').strip()
    user_id = str((metadata or {}).get('user_id') or '').strip()
    if not message_id and not user_id:
        return {}
    if message_id and user_id:
        return {'rejected': True, 'reason': 'reply_target_fields_mutually_exclusive', 'message_id': message_id, 'user_id': user_id}
    if message_id and re.fullmatch(r'-?[0-9]{1,20}', message_id) is None:
        return {'rejected': True, 'reason': 'invalid_message_id', 'message_id': message_id, 'user_id': user_id}
    if user_id and re.fullmatch(r'[0-9]{5,20}', user_id) is None:
        return {'rejected': True, 'reason': 'invalid_user_id', 'message_id': message_id, 'user_id': user_id}
    allowed_pairs: set[tuple[str, str]] = set()
    for raw in delivery.get('allowed_reply_targets') if isinstance(delivery.get('allowed_reply_targets'), list) else []:
        if not isinstance(raw, dict):
            continue
        allowed_user_id = str(raw.get('user_id') or '').strip()
        allowed_message_id = str(raw.get('message_id') or '').strip()
        if (
            re.fullmatch(r'[0-9]{5,20}', allowed_user_id) is not None
            and re.fullmatch(r'-?[0-9]{1,20}', allowed_message_id) is not None
        ):
            allowed_pairs.add((allowed_user_id, allowed_message_id))
    target_allowed = (
        (user_id, message_id) in allowed_pairs
        if user_id and message_id
        else any(allowed_message_id == message_id for _, allowed_message_id in allowed_pairs)
        if message_id
        else any(allowed_user_id == user_id for allowed_user_id, _ in allowed_pairs)
    )
    if not target_allowed:
        return {'rejected': True, 'reason': 'target_not_allowed_for_turn', 'message_id': message_id, 'user_id': user_id}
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
        member_info = getattr(framework, 'group_member_info', None)
        proactive_runtime.configure(
            self.config,
            prompt_fragment_collector=services.qqma_prompt_fragment_collector,
            self_user_ids_provider=getattr(framework, 'self_user_ids', None),
            model_task_submitter=getattr(framework, 'submit_air_model_task', None),
            member_name_resolver=(
                (lambda group_id, user_id: proactive_runtime.nickname_from_member_response(member_info(group_id, user_id)))
                if callable(member_info) else None
            ),
        )

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_alyx_internal_operation') or '').strip()
        if operation == GROUP_OBSERVATION_OPERATION:
            payload = context.extras.get('_alyx_internal_payload')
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
                # `username` means the account-level QQ nickname. Group cards and
                # derived display names are separate identity fields and must not
                # silently change this value.
                user_id = str(payload.get('user_id') or '').strip()
                username = str(payload.get('nickname') or '').strip()
                if not username:
                    # Some inbound events omit `sender.nickname`; reuse the cached
                    # name so the batch line keeps its identity.  A cold miss is
                    # resolved later on the trigger thread, never here.
                    username = proactive_runtime.cached_member_username(group_id, user_id)
                result = self.record_group_batch_message(group_id=group_id, user_id=user_id, message_id=message_id, text=text, username=username, source_facts=sources)
                wrote = bool(isinstance(result, dict) and result.get('recorded'))
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'success', 'wrote': wrote}})
        if operation == IMAGE_CONTEXT_OPERATION:
            payload = context.extras.get('_alyx_internal_payload')
            if not isinstance(payload, dict):
                return PluginResult.pass_(plugin=self.name, reason='image_context_invalid')
            return PluginResult.reply_('', plugin=self.name, payload={'decision': image_context.project_image_context(payload)})
        if operation == QQMA_OUTPUT_ACTION_OPERATION:
            payload = context.extras.get('_alyx_internal_payload')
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
                    if reply_target.get('rejected') is True:
                        state['audit_events'].append({'event_type': 'air_reply_target_rejected', 'payload': {
                            'reason': str(reply_target.get('reason') or 'target_rejected'),
                            'message_id': str(reply_target.get('message_id') or ''),
                            'user_id': str(reply_target.get('user_id') or ''),
                            'group_id': group_id,
                        }})
                    elif reply_target:
                        state['audit_events'].append({'event_type': 'air_reply_target_requested', 'payload': {
                            **reply_target,
                            'group_id': group_id,
                        }})
                state['metadata'].pop('air_output_action', None)
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'state': state}})
        if operation == QQMA_PROMPT_FRAGMENTS_OPERATION:
            payload = context.extras.get('_alyx_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            # Reply-target routing is owned once by the AIR response contract;
            # this fragment used to restate it in every turn message.
            fragments = []
            speaker_lines = _current_speaker_prompt_lines(payload)
            if speaker_lines:
                fragments.append({'slot': 'speaker_identity', 'priority': 65, 'lines': speaker_lines})
            batch_lines = _tick_batch_prompt_lines(payload)
            if batch_lines:
                fragments.append({'slot': 'tick_batch_context', 'priority': 99, 'lines': batch_lines})
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'fragments': fragments}})
        if operation == CONVERSATION_TRIGGER_OPERATION:
            payload = context.extras.get('_alyx_internal_payload')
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
            payload = context.extras.get('_alyx_internal_payload')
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
                    username=str(record.get('username') or record.get('nickname') or ''),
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
