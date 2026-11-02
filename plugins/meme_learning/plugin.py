from __future__ import annotations

from pathlib import Path
from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.meme_learning import runtime as meme_learning

OWNER_USER_ID = meme_learning.OWNER_USER_ID
QQMA_PROMPT_FRAGMENTS_OPERATION = 'meme_learning.qqma_prompt_fragments.v1'
HTTP_MANAGEMENT_ACTION_OPERATION = 'meme_learning.http_management_action.v1'


def _strip(text: str) -> str:
    return ' '.join(str(text or '').strip().split())


def _is_owner(context: PluginContext, owner_ids: list[str]) -> bool:
    return str(context.user_id or '').strip() in {str(item) for item in owner_ids}


def _is_bot_message(context: PluginContext) -> bool:
    values = [context.flags.get('is_bot'), context.flags.get('bot'), context.extras.get('is_bot'), context.extras.get('bot')]
    return any(value is True or str(value).lower() in {'1', 'true', 'yes'} for value in values) or str(context.sender_role).lower() == 'bot'


class MemeLearningPlugin:
    """Management UI only; QQMA owns proposal semantics and feedback."""
    name = 'meme_learning'
    priority = 46

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        self.owner_user_ids = [str(item) for item in (self.config.get('owner_user_ids') or [OWNER_USER_ID])]
        self.state_dir = Path(self.config.get('state_dir') or self.services.state_dir or meme_learning.DEFAULT_STATE_DIR)

    def setup(self, services: PluginServices) -> None:
        self.services = services
        self.state_dir = Path(self.config.get('state_dir') or services.state_dir or meme_learning.DEFAULT_STATE_DIR)

    def run_action(self, payload: dict[str, Any]) -> dict[str, Any]:
        return meme_learning.run_action(payload, state_dir=self.state_dir)

    def prompt_context(self, *, group_id: str = '', limit: int = 8) -> str:
        return meme_learning.prompt_context(group_id=group_id, limit=limit, config=self.config, state_dir=self.state_dir)

    def qqma_prompt_fragments(self, payload: dict[str, Any]) -> dict[str, Any]:
        if str(payload.get('task_type') or '').strip() == 'group_proactive_topic':
            return {'outcome': 'available', 'fragments': []}
        context = self.prompt_context(group_id=str(payload.get('group_id') or ''), limit=8).strip()
        return {'outcome': 'available', 'fragments': ([{
            'slot': 'meme_learning', 'priority': 74, 'lines': context.splitlines(),
        }] if context else [])}

    def observe_qqma_metadata(self, metadata: dict[str, Any], *, group_id: str, user_id: str, message_id: str, text: str) -> dict[str, Any]:
        return meme_learning.observe_qqma_metadata(
            metadata, group_id=group_id, user_id=user_id, message_id=message_id, text=text,
            canonical_verdict=meme_learning.canonical_safety_verdict(metadata), config=self.config, state_dir=self.state_dir,
        )

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_alyx_internal_operation') or '')
        if operation == HTTP_MANAGEMENT_ACTION_OPERATION:
            payload = context.extras.get('_alyx_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            request = payload.get('request')
            request = dict(request) if isinstance(request, dict) else {}
            action = str(request.get('action') or '').strip()
            if not action:
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'http_rejected', 'status': 400, 'detail': 'missing_action'}})
            try:
                result = self.run_action(request)
            except PermissionError as exc:
                self.services.audit('internal_leon_meme_action_denied', action=action, error=str(exc)[:120])
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'http_denied', 'status': 403, 'detail': str(exc)[:120]}})
            except ValueError as exc:
                self.services.audit('internal_leon_meme_action_bad_request', action=action, error=str(exc)[:200])
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'http_rejected', 'status': 400, 'detail': str(exc)[:200]}})
            except Exception as exc:
                self.services.audit('internal_leon_meme_action_failed', action=action, error_type=exc.__class__.__name__)
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'http_failed', 'status': 500, 'detail': 'meme_learning_action_failed'}})
            if not isinstance(result, dict):
                self.services.audit('internal_leon_meme_action_failed', action=action, error_type='plugin_result_invalid')
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'http_failed', 'status': 500, 'detail': 'meme_learning_action_failed'}})
            body = {'ok': bool(result.get('ok')), **result}
            self.services.audit('internal_leon_meme_action_finished', action=action, ok=bool(result.get('ok')))
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'http_success', 'status': 200, 'body': body}})
        if operation == QQMA_PROMPT_FRAGMENTS_OPERATION:
            payload = context.extras.get('_alyx_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            return PluginResult.reply_('', plugin=self.name, payload={
                'meme_learning_operation': QQMA_PROMPT_FRAGMENTS_OPERATION,
                'decision': self.qqma_prompt_fragments(payload),
            })
        text = _strip(context.content)
        management = text in {'梗学习状态', '梗学习列表', 'meme learning status', 'meme learning list'}
        if not management:
            # Normal group text goes through the canonical QQMA route. No media,
            # keyword, length, or regex capture is performed here.
            return PluginResult.pass_(plugin=self.name, reason='qqma_owned_learning')
        if not _is_owner(context, self.owner_user_ids):
            return PluginResult.block(plugin=self.name, reason='owner_required', reply='只有主人可以管理梗学习喵。')
        if text in {'梗学习列表', 'meme learning list'}:
            result = meme_learning.run_action({'action': 'list', 'limit': 10}, state_dir=self.state_dir)
            summary = result.get('summary') if isinstance(result.get('summary'), dict) else {}
            candidates = result.get('candidates') if isinstance(result.get('candidates'), list) else []
            lines = [f"表达候选：{summary.get('candidate_count', 0)}，待补证据：{summary.get('pending_count', 0)}"]
            for item in candidates[:5]:
                lines.append(f"- {item.get('id')}: {item.get('expression')} [{item.get('status')}]")
            reply = '\n'.join(lines)
            return PluginResult.reply_(reply, plugin=self.name, payload={'handled': True, 'reply': reply, 'meme_learning_action': 'list'})
        summary = meme_learning.status_summary(self.state_dir)
        reply = f"梗学习状态：候选 {summary['candidate_count']}，待补证据 {summary['pending_count']}。 Persona 文件：{summary['persona_path']}"
        self.services.audit('meme_learning_status_requested', message_id=context.message_id, group_id=context.group_id, user_id=context.user_id)
        return PluginResult.reply_(reply, plugin=self.name, payload={'handled': True, 'reply': reply, 'meme_learning_action': 'status'})

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        if str(event.get('event_type') or '') != 'alyx.qqma_metadata_observed.v1':
            return PluginResult.pass_(plugin=self.name, reason='event_not_owned')
        payload = event.get('payload') if isinstance(event.get('payload'), dict) else {}
        metadata = payload.get('metadata') if isinstance(payload.get('metadata'), dict) else {}
        learned = self.observe_qqma_metadata(
            metadata,
            group_id=str(payload.get('group_id') or ''),
            user_id=str(payload.get('user_id') or ''),
            message_id=str(payload.get('message_id') or ''),
            text=str(payload.get('text') or ''),
        )
        self.services.audit('meme_learning_qqma_metadata_observed', group_id=str(payload.get('group_id') or ''), message_id=str(payload.get('message_id') or ''), **learned)
        return PluginResult.handoff(plugin=self.name, reason='qqma_metadata_observed', payload={'learning': learned})

    def on_tick(self) -> None:
        return None

    def shutdown(self) -> None:
        return None

    def admin_schema(self) -> dict[str, Any]:
        scope = self.config.get('scope') or {}
        retention = self.config.get('retention') or {}
        feedback = self.config.get('feedback') or {}
        return {
            'name': self.name, 'title': 'Meme Learning',
            'description': 'QQMA-proposed reusable group speech styles and memes; evidence, scoring, retention, lifecycle, and prompt rendering.',
            'settings': [
                {'key': 'scope.enabled_groups', 'type': 'group_list', 'label': 'Enabled groups', 'default': list(scope.get('enabled_groups') or [])},
                {'key': 'scope.disabled_groups', 'type': 'group_list', 'label': 'Disabled groups', 'default': list(scope.get('disabled_groups') or [])},
                {'key': 'retention.pending_days', 'type': 'number', 'label': 'Pending evidence retention days', 'default': int(retention.get('pending_days') or 30)},
                {'key': 'retention.max_candidates', 'type': 'number', 'label': 'Max candidates', 'default': int(retention.get('max_candidates') or 500)},
                {'key': 'feedback.auto_promote_score', 'type': 'number', 'label': 'Auto promote score', 'default': int(feedback.get('auto_promote_score') or 3)},
            ],
            'actions': [{'key': key, 'label': label, 'danger': danger} for key, label, danger in [
                ('list_candidates', 'List candidates', False), ('activate_candidate', 'Activate candidate', False),
                ('promote_candidate', 'Promote candidate', True), ('retire_candidate', 'Retire candidate', True),
                ('quarantine_candidate', 'Quarantine candidate', True), ('render_persona_memes', 'Render PERSONA_MEMES.md', False)]],
            'status': {**meme_learning.status_summary(self.state_dir), 'owner_user_ids': list(self.owner_user_ids), 'action_endpoint': '/internal/leon-meme-action'},
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> MemeLearningPlugin:
    return MemeLearningPlugin(config=config, services=services)
