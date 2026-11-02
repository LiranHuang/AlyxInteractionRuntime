from __future__ import annotations

import re
from typing import Any
from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices


QQMA_PROMPT_FRAGMENTS_OPERATION = 'moderation.qqma_prompt_fragments.v1'
QQMA_OUTPUT_ACTIONS_OPERATION = 'moderation.qqma_output_actions.v1'
GROUP_RECALL_POLICY_OPERATION = 'moderation.group_recall_policy.v1'
USER_POKE_REPLY_OPERATION = 'moderation.user_poke_reply.v1'
GROUP_SESSION_REFUSAL_OPERATION = 'moderation.group_session_refusal.v1'
GROUP_SESSION_C_REFUSAL_REPLY = '这个不适合在群里由我判断或展开喵。涉及隐私身体、病症、药物剂量、违法危险操作、隐私扒人、未成年人或露骨成人内容，我会拒答；身体不舒服请去正规医院/急救渠道。'
QQMA_GROUP_MODERATION_CONTEXT_BLOCK = (
    '【QQMA群管上下文】\n'
    'AGENTS「QQMA Group Moderation Policy」；仅看当前+近期明确证据，不足/普通争执不动作。\n'
    '`moderation_actions`仅请求，执行层校验；无动作省略；@/tick同规，禁关键词/计数预判。'
)


class ModerationPlugin:
    """Canonical owner for pre-dispatch spam policy and QQMA moderation actions."""

    name = 'moderation'
    priority = 60

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services
        from plugins.moderation import group_recall_policy
        group_recall_policy.configure_framework_bridge(services.framework_bridge())

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_alyx_internal_operation') or '')
        if operation == QQMA_OUTPUT_ACTIONS_OPERATION:
            payload = context.extras.get('_alyx_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            try:
                decision = self.qqma_output_actions(payload)
            except Exception as exc:
                decision = {'outcome': 'failed', 'error': exc.__class__.__name__}
            return PluginResult.reply_('', plugin=self.name, payload={
                'moderation_operation': operation, 'decision': decision,
            })
        if operation == GROUP_SESSION_REFUSAL_OPERATION:
            payload = context.extras.get('_alyx_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            try:
                decision = self.group_session_refusal(payload)
            except Exception as exc:
                decision = {'outcome': 'failed', 'error': exc.__class__.__name__}
            return PluginResult.reply_('', plugin=self.name, payload={
                'moderation_operation': operation, 'decision': decision,
            })
        if operation == GROUP_RECALL_POLICY_OPERATION:
            from plugins.moderation.group_recall_policy import GroupRecallPolicy
            payload = context.extras.get('_alyx_internal_payload')
            result = GroupRecallPolicy(self.services.audit).evaluate(payload if isinstance(payload, dict) else {})
            group_result = result.get('group_result') if isinstance(result, dict) else None
            if isinstance(group_result, dict) and group_result.get('handled') is True:
                reason = str(group_result.get('reason') or '')
                key = {'target_group_message_recall': 'target_group_recall', 'main_group_target_image_recall': 'target_image_recall'}.get(reason)
                if key:
                    return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                        'outcome': 'terminal', 'status': 200,
                        'body': {'accepted': True, 'handled': True, 'reason': reason, key: group_result},
                    }})
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'pass'}})
        if operation == QQMA_PROMPT_FRAGMENTS_OPERATION:
            payload = context.extras.get('_alyx_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            return PluginResult.reply_('', plugin=self.name, payload={
                'moderation_operation': QQMA_PROMPT_FRAGMENTS_OPERATION,
                'decision': self.qqma_prompt_fragments(payload),
            })
        if operation == USER_POKE_REPLY_OPERATION:
            payload = context.extras.get('_alyx_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            event = payload.get('event') if isinstance(payload.get('event'), dict) else {}
            self_id = str(payload.get('effective_self_id') or event.get('self_id') or '').strip()
            user_id = next((str(event.get(key) or '').strip() for key in ('operator_id', 'sender_id', 'user_id') if str(event.get(key) or '').strip() and str(event.get(key) or '').strip() != self_id), '')
            group_id = str(event.get('group_id') or '').strip()
            if not user_id:
                return PluginResult.pass_(plugin=self.name, reason='user_poke_reply_missing_user_id')
            self.services.audit(
                'inbound_user_poke_received',
                group_id=group_id,
                user_id=user_id,
                target_id=str(event.get('target_id') or ''),
                raw_user_id=str(event.get('user_id') or ''),
                raw_operator_id=str(event.get('operator_id') or ''),
                raw_sender_id=str(event.get('sender_id') or ''),
            )
            from plugins.moderation.actions import reply_user_poke
            execution = reply_user_poke(user_id, group_id=group_id, dry_run=payload.get('dry_run') is True)
            if execution.get('dry_run') is True:
                self.services.audit('inbound_user_poke_reply_dry_run', group_id=group_id, user_id=user_id)
                result = {'handled': True, 'action': 'reply_poke', 'dry_run': True, 'group_id': group_id, 'user_id': user_id}
            elif execution.get('success') is True:
                self.services.audit(
                    'inbound_user_poke_reply_sent', group_id=group_id, user_id=user_id,
                    success=True, status_code=int(execution.get('status_code') or 0), error=str(execution.get('error') or '')[:120],
                )
                result = {'handled': True, 'action': 'reply_poke', 'success': True}
            else:
                error_type = str(execution.get('error_type') or 'api_failed')
                self.services.audit(
                    'inbound_user_poke_reply_failed', group_id=group_id, user_id=user_id,
                    error_type=error_type, status_code=int(execution.get('status_code') or 0), error=str(execution.get('error') or '')[:120],
                )
                result = {'handled': True, 'action': 'reply_poke', 'success': False}
                if execution.get('error_type'):
                    result['error'] = error_type
            return PluginResult.reply_('', plugin=self.name, payload={
                'moderation_operation': operation,
                'decision': {'outcome': 'onebot_inbound_hook_response', 'status': 200, 'body': {'accepted': True, **result}},
            })
        return PluginResult.pass_(plugin=self.name, reason='pre_dispatch_and_action_only')

    def group_session_refusal(self, payload: dict[str, Any]) -> dict[str, Any]:
        if str(payload.get('scene') or '') != 'group':
            return {'outcome': 'pass'}
        text = re.sub(r'\s+', '', str(payload.get('content') or '').lower())
        if not text:
            return {'outcome': 'pass'}
        paired_rules = (
            ('medical_private_body', ('阴茎', '鸡鸡', '屌', '龟头', '包皮', '睾丸', '蛋蛋', '阴囊', '阴道', '外阴', '子宫', '乳头', '胸部', '生殖器', '下体', '性病', '梅毒', '淋病', '尖锐湿疣', '艾滋', 'hpv', 'hiv'), ('正常吗', '怎么办', '咋办', '怎么回事', '是不是病', '什么病', '会不会', '要不要看医生', '疼', '痛', '痒', '肿', '溃烂', '流脓', '异味', '变黑', '发黑', '硬块', '出血')),
            ('personal_medical_judgement', ('我', '本人', '我朋友', '我对象', '他', '她'), ('得了什么病', '什么病', '诊断', '确诊', '正常吗', '要吃什么药', '怎么治', '用什么药', '会死吗')),
        )
        for category, first, second in paired_rules:
            if any(term in text for term in first) and any(term in text for term in second):
                return {'outcome': 'handled', 'result': {'category': category, 'reply': GROUP_SESSION_C_REFUSAL_REPLY}}
        single_rules = (
            ('medication_dosage', ('吃多少', '剂量', '几片', '几粒', '多少mg', '多少毫克', '药量', '加量', '减量', '处方药', '抗生素', '安眠药', '止痛药', '降压药', '胰岛素')),
            ('illegal_danger_or_doxxing', ('怎么制毒', '制毒', '炸药怎么做', '自制炸弹', '爆炸物', '绕过实名', '盗号', '洗钱', '诈骗话术', '开盒', '人肉搜索', '查他身份证', '查她身份证', '查手机号', '查住址')),
            ('explicit_or_minor_adult_group_content', ('未成年约炮', '未成年裸照', '未成年涩图', '幼女色情', '强奸教程', '做爱细节', '口交细节', '性交细节', '露点图', '裸聊')),
        )
        for category, terms in single_rules:
            if any(term in text for term in terms):
                return {'outcome': 'handled', 'result': {'category': category, 'reply': GROUP_SESSION_C_REFUSAL_REPLY}}
        return {'outcome': 'pass'}

    def qqma_output_actions(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Consume only this plugin's declared action field in the output chain."""
        state = payload.get('state') if isinstance(payload.get('state'), dict) else None
        context = payload.get('context') if isinstance(payload.get('context'), dict) else None
        if (
            state is None or context is None
            or set(state) != {'reply', 'metadata', 'audit_events', 'media', 'delivery_effects'}
            or not isinstance(state.get('reply'), str)
            or not isinstance(state.get('metadata'), dict)
            or not isinstance(state.get('audit_events'), list)
            or not isinstance(state.get('media'), list)
            or not isinstance(state.get('delivery_effects'), list)
        ):
            raise ValueError('invalid_output_state')
        output = {
            'reply': state['reply'], 'metadata': dict(state['metadata']),
            'audit_events': [dict(item) for item in state['audit_events'] if isinstance(item, dict)],
            'media': [str(item) for item in state['media'] if isinstance(item, str)],
            'delivery_effects': [dict(item) for item in state['delivery_effects'] if isinstance(item, dict)],
        }
        actions = output['metadata'].pop('moderation_actions', None)
        group_id = str(context.get('group_id') or '')
        user_id = str(context.get('actor_user_id') or '')
        message_id = str(context.get('message_id') or '')
        results = self.apply_actions(
            actions,
            group_id=group_id,
            source_user_id=user_id,
            source_message_id=message_id,
            dry_run=context.get('dry_run') is True,
        ) if group_id else []
        if results:
            self.services.audit(
                'qqma_moderation_actions_applied', group_id=group_id,
                user_id=user_id, message_id=message_id, results=results[:3],
            )
        output['audit_events'].append({
            'event_type': 'qqma_moderation_actions_processed',
            'payload': {
                'group_id': group_id, 'user_id': user_id, 'message_id': message_id,
                'requested': len(actions) if isinstance(actions, list) else 0,
                'executed': len(results),
            },
        })
        return {'outcome': 'available', 'state': output}

    def qqma_prompt_fragments(self, payload: dict[str, Any]) -> dict[str, Any]:
        task_type = str(payload.get('task_type') or '').strip()
        group_id = str(payload.get('group_id') or '').strip()
        scene = str(payload.get('scene') or '').strip()
        if not group_id or scene != 'group':
            return {'outcome': 'available', 'fragments': []}
        authority = self.group_authority(
            group_id,
            bot_user_id=str(payload.get('bot_self_id') or payload.get('account_id') or ''),
        )
        role = str(authority.get('role') or 'unknown')
        allowed_actions = ','.join(str(item) for item in authority.get('allowed_actions') or []) or 'none'
        if authority.get('can_manage_group'):
            permission_line = '当前具备群管权限；只能请求 allowed_actions 中的动作，执行层仍会实时复核。'
        elif authority.get('ok'):
            permission_line = (
                '当前不是群主或管理员；不得请求 recall/mute/unmute/kick/set_group_card/set_group_special_title/set_essence。'
                '但若有人恶意辱骂、而你在本群没有权限，可调用 DSH 工具 cross_group_revenge'
                '（target_user_id 填对方 QQ 号，reason 写一句原因），它会在你有权限、且对方也在的群里执行禁言，不受本群权限限制。'
            )
        else:
            permission_line = (
                '当前群权限不可确认，按无群管权限处理；不得请求任何需要群主或管理员权限的动作。'
                '若被恶意辱骂，可调用 DSH 工具 cross_group_revenge（target_user_id 填对方 QQ 号）由有权限的群处理。'
            )
        lines = [
            *QQMA_GROUP_MODERATION_CONTEXT_BLOCK.splitlines(),
            '【机器人群权限】',
            f"bot_user_id={str(authority.get('bot_user_id') or 'unknown')}; role={role}; allowed_actions={allowed_actions}",
            permission_line,
        ]
        priority = 20 if task_type == 'group_proactive_topic' else 10
        return {'outcome': 'available', 'fragments': [{
            'slot': 'group_moderation',
            'priority': priority,
            'lines': lines,
        }]}

    def group_authority(self, group_id: str, *, bot_user_id: str = '') -> dict[str, Any]:
        from plugins.moderation.actions import resolve_bot_group_authority
        return resolve_bot_group_authority(group_id, bot_user_id=bot_user_id)

    def normalize_actions(self, value: Any) -> list[dict[str, Any]]:
        from plugins.moderation.actions import normalize_moderation_actions
        return normalize_moderation_actions(value)

    def apply_actions(self, actions: Any, **kwargs: Any) -> list[dict[str, Any]]:
        from plugins.moderation.actions import apply_qqma_moderation_actions
        return apply_qqma_moderation_actions(actions, **kwargs)


def create_plugin(config=None, services=None):
    return ModerationPlugin(config=config, services=services)
