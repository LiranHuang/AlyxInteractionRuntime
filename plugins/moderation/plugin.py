from __future__ import annotations

from typing import Any
from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices


QQMA_PROMPT_CAPABILITY_OPERATION = 'moderation.qqma_prompt_capability.v1'
GROUP_RECALL_POLICY_OPERATION = 'moderation.group_recall_policy.v1'
USER_POKE_REPLY_OPERATION = 'moderation.user_poke_reply.v1'


class ModerationPlugin:
    """Canonical owner for pre-dispatch spam policy and QQMA moderation actions."""

    name = 'moderation'
    priority = 60

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_qqa_internal_operation') or '')
        if operation == GROUP_RECALL_POLICY_OPERATION:
            from plugins.moderation.group_recall_policy import GroupRecallPolicy
            payload = context.extras.get('_qqa_internal_payload')
            result = GroupRecallPolicy(self.services.audit).evaluate(payload if isinstance(payload, dict) else {})
            return PluginResult.reply_('', plugin=self.name, payload={'moderation_operation': operation, 'decision': {'outcome': 'success', **result}})
        if operation == QQMA_PROMPT_CAPABILITY_OPERATION:
            return PluginResult.reply_('', plugin=self.name, payload={
                'moderation_operation': QQMA_PROMPT_CAPABILITY_OPERATION,
                'decision': {'moderation_capability': self.moderation_capability()},
            })
        if operation == USER_POKE_REPLY_OPERATION:
            payload = context.extras.get('_qqa_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            user_id = str(payload.get('user_id') or '').strip()
            group_id = str(payload.get('group_id') or '').strip()
            if not user_id:
                return PluginResult.pass_(plugin=self.name, reason='user_poke_reply_missing_user_id')
            self.services.audit(
                'inbound_user_poke_received',
                group_id=group_id,
                user_id=user_id,
                target_id=str(payload.get('target_id') or ''),
                raw_user_id=str(payload.get('raw_user_id') or ''),
                raw_operator_id=str(payload.get('raw_operator_id') or ''),
                raw_sender_id=str(payload.get('raw_sender_id') or ''),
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
                'decision': {'outcome': 'processed', 'result': result},
            })
        return PluginResult.pass_(plugin=self.name, reason='pre_dispatch_and_action_only')

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        if str(event.get('event_type') or '') != 'qqa.qqma_moderation_actions.v1':
            return PluginResult.pass_(plugin=self.name, reason='event_not_owned')
        payload = event.get('payload') if isinstance(event.get('payload'), dict) else {}
        results = self.apply_actions(
            payload.get('actions'),
            group_id=str(payload.get('group_id') or ''),
            source_user_id=str(payload.get('user_id') or ''),
            source_message_id=str(payload.get('message_id') or ''),
            dry_run=payload.get('dry_run') is True,
        )
        if results:
            self.services.audit('qqma_moderation_actions_applied', group_id=str(payload.get('group_id') or ''), user_id=str(payload.get('user_id') or ''), message_id=str(payload.get('message_id') or ''), results=results[:3])
        return PluginResult.handoff(plugin=self.name, reason='qqma_moderation_actions_processed', payload={'results': results})

    def moderation_capability(self) -> dict[str, Any]:
        from plugins.moderation.actions import QQMA_GROUP_MODERATION_CAPABILITY
        return dict(QQMA_GROUP_MODERATION_CAPABILITY)

    def normalize_actions(self, value: Any) -> list[dict[str, Any]]:
        from plugins.moderation.actions import normalize_moderation_actions
        return normalize_moderation_actions(value)

    def apply_actions(self, actions: Any, **kwargs: Any) -> list[dict[str, Any]]:
        from plugins.moderation.actions import apply_qqma_moderation_actions
        return apply_qqma_moderation_actions(actions, **kwargs)


def create_plugin(config=None, services=None):
    return ModerationPlugin(config=config, services=services)
