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


def _meme_template(context: PluginContext) -> str:
    """Return a stable template only for explicit QQ meme/media segments."""
    for segment in context.message_segments or []:
        if not isinstance(segment, dict):
            continue
        kind = str(segment.get('type') or segment.get('kind') or '').lower()
        if kind not in {'image', 'face', 'mface', 'sticker', 'emoji'}:
            continue
        ref = str(segment.get('id') or segment.get('file') or segment.get('url') or segment.get('data') or '').strip()
        if ref:
            return f'{kind}:{ref}'[:120]
    media = context.media if isinstance(context.media, dict) else {}
    kind = str(media.get('type') or media.get('kind') or '').lower()
    ref = str(media.get('id') or media.get('file') or media.get('url') or '').strip()
    return f'{kind}:{ref}'[:120] if kind in {'image', 'face', 'mface', 'sticker', 'emoji'} and ref else ''


def _is_bot_message(context: PluginContext) -> bool:
    values = [context.flags.get('is_bot'), context.flags.get('bot'), context.extras.get('is_bot'), context.extras.get('bot')]
    return any(value is True or str(value).lower() in {'1', 'true', 'yes'} for value in values) or str(context.sender_role).lower() == 'bot'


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
        management = text in {'梗学习状态', '梗学习列表', 'meme learning status', 'meme learning list'}
        if not management:
            if not str(context.group_id or '').strip() or _is_bot_message(context):
                return PluginResult.pass_(plugin=self.name, reason='not_eligible')
            scope = self.config.get('scope') or {}
            group_id = str(context.group_id).strip()
            enabled = {str(item) for item in (scope.get('enabled_groups') or [])}
            disabled = {str(item) for item in (scope.get('disabled_groups') or [])}
            if group_id in disabled or (enabled and group_id not in enabled):
                return PluginResult.pass_(plugin=self.name, reason='group_disabled')
            template = _meme_template(context)
            message_id = str(context.message_id or '').strip()
            if not template or not message_id:
                return PluginResult.pass_(plugin=self.name, reason='no_meme_evidence')
            result = meme_learning.run_action({
                'action': 'capture_signal', '_trusted_plugin': True, 'template': template, 'group_id': group_id,
                'message_id': message_id, 'source_type': 'group_meme',
                'evidence_text': text, 'auto_promote_score': int((self.config.get('feedback') or {}).get('auto_promote_score') or 3),
                'pending_days': int((self.config.get('retention') or {}).get('pending_days') or 30),
                'max_candidates': int((self.config.get('retention') or {}).get('max_candidates') or 500),
            }, state_dir=self.state_dir)
            self.services.audit('meme_learning_capture', message_id=message_id, group_id=group_id, user_id=context.user_id, template=template, result=result.get('captured') or ('duplicate' if result.get('duplicate') else 'ignored'))
            if result.get('promoted'):
                self.services.audit('meme_learning_promotion', message_id=message_id, group_id=group_id, meme_id=result.get('meme_id'), score=result.get('score'), reason='repeated_group_use')
            elif result.get('captured') == 'candidate':
                self.services.audit('meme_learning_feedback', message_id=message_id, group_id=group_id, meme_id=result.get('meme_id'), delta=1, reason='repeated_group_use')
            return PluginResult.pass_(plugin=self.name, reason='meme_captured')
        if not text:
            return PluginResult.pass_(plugin=self.name, reason='empty')
        if not management:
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
