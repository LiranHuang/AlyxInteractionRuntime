from __future__ import annotations

from pathlib import Path
from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.meme_learning import runtime as meme_learning


OWNER_USER_ID = meme_learning.OWNER_USER_ID


def _strip(text: str) -> str:
    return ' '.join(str(text or '').strip().split())


def _is_owner(context: PluginContext, owner_ids: list[str]) -> bool:
    return str(context.user_id or '').strip() in {str(item) for item in owner_ids}


class MemeLearningPlugin:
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

    def on_message(self, context: PluginContext) -> PluginResult:
        text = _strip(context.content)
        if not text:
            return PluginResult.pass_(plugin=self.name, reason='empty')
        if text not in {'梗学习状态', '梗学习列表', 'meme learning status', 'meme learning list'}:
            return PluginResult.pass_(plugin=self.name, reason='not_meme_learning')
        if not _is_owner(context, self.owner_user_ids):
            return PluginResult.block(plugin=self.name, reason='owner_required', reply='只有主人可以管理梗学习喵。')
        if text in {'梗学习列表', 'meme learning list'}:
            result = meme_learning.run_action({'action': 'list', 'limit': 10}, state_dir=self.state_dir)
            summary = result.get('summary') if isinstance(result.get('summary'), dict) else {}
            candidates = result.get('candidates') if isinstance(result.get('candidates'), list) else []
            lines = [f"梗候选：{summary.get('candidate_count', 0)}，待补证据：{summary.get('pending_count', 0)}"]
            for item in candidates[:5]:
                lines.append(f"- {item.get('id')}: {item.get('template')} [{item.get('status')}]")
            return PluginResult.reply_('\n'.join(lines), plugin=self.name, payload={'handled': True, 'reply': '\n'.join(lines), 'meme_learning_action': 'list'})
        summary = meme_learning.status_summary(self.state_dir)
        reply = (
            f"梗学习状态：候选 {summary['candidate_count']}，待补证据 {summary['pending_count']}。"
            f" Persona 文件：{summary['persona_path']}"
        )
        self.services.audit(
            'meme_learning_status_requested',
            message_id=context.message_id,
            group_id=context.group_id,
            user_id=context.user_id,
        )
        return PluginResult.reply_(reply, plugin=self.name, payload={'handled': True, 'reply': reply, 'meme_learning_action': 'status'})

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        return PluginResult.pass_(plugin=self.name)

    def on_tick(self) -> None:
        return None

    def shutdown(self) -> None:
        return None

    def admin_schema(self) -> dict[str, Any]:
        scope = self.config.get('scope') or {}
        retention = self.config.get('retention') or {}
        feedback = self.config.get('feedback') or {}
        return {
            'name': self.name,
            'title': 'Meme Learning',
            'description': 'Meme candidate capture, pending evidence retention, feedback scoring, lifecycle control, and persona snippet rendering.',
            'settings': [
                {'key': 'scope.enabled_groups', 'type': 'group_list', 'label': 'Enabled groups', 'default': list(scope.get('enabled_groups') or [])},
                {'key': 'scope.disabled_groups', 'type': 'group_list', 'label': 'Disabled groups', 'default': list(scope.get('disabled_groups') or [])},
                {'key': 'retention.pending_days', 'type': 'number', 'label': 'Pending evidence retention days', 'default': int(retention.get('pending_days') or 30)},
                {'key': 'retention.max_candidates', 'type': 'number', 'label': 'Max candidates', 'default': int(retention.get('max_candidates') or 500)},
                {'key': 'feedback.auto_promote_score', 'type': 'number', 'label': 'Auto promote score', 'default': int(feedback.get('auto_promote_score') or 3)},
            ],
            'actions': [
                {'key': 'list_candidates', 'label': 'List candidates', 'danger': False},
                {'key': 'record_pending_evidence', 'label': 'Record pending evidence', 'danger': False},
                {'key': 'activate_candidate', 'label': 'Activate candidate', 'danger': False},
                {'key': 'promote_candidate', 'label': 'Promote candidate', 'danger': True},
                {'key': 'retire_candidate', 'label': 'Retire candidate', 'danger': True},
                {'key': 'quarantine_candidate', 'label': 'Quarantine candidate', 'danger': True},
                {'key': 'render_persona_memes', 'label': 'Render PERSONA_MEMES.md', 'danger': False},
            ],
            'status': {
                **meme_learning.status_summary(self.state_dir),
                'owner_user_ids': list(self.owner_user_ids),
                'action_endpoint': '/internal/leon-meme-action',
            },
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> MemeLearningPlugin:
    return MemeLearningPlugin(config=config, services=services)
