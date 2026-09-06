from __future__ import annotations

from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices


STATUS_COMMANDS = {'记忆状态', 'memory status', 'QQMA记忆状态', 'qqa memory status'}
RECALL_PREFIXES = ('记忆召回 ', 'memory recall ')
INSPECT_PREFIXES = ('查看稳定记忆', 'inspect l2')
AUDIT_COMMANDS = {'记忆审计', 'memory audit'}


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
        self.owner_user_ids = [str(item) for item in (self.config.get('owner_user_ids') or ['534612161'])]

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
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

    def _require_owner(self, context: PluginContext) -> PluginResult | None:
        if _is_owner(context, self.owner_user_ids):
            return None
        return PluginResult.block(plugin=self.name, reason='owner_required', reply='只有主人可以管理记忆系统喵。')

    def _status(self, context: PluginContext) -> PluginResult:
        denied = self._require_owner(context)
        if denied is not None:
            return denied
        try:
            status = self.services.memory_service().status()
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
            result = self.services.memory_service().recall_l2(user_id=context.user_id, group_id=context.group_id, query=query, top_k=int(self.config.get('debug_top_k') or 5), min_score=0.0)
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
            result = self.services.memory_service().inspect_l2(user_id=context.user_id, group_id=context.group_id, limit=int(self.config.get('inspect_limit') or 10))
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
            result = self.services.memory_service().daily_audit(now=time.time())
        except Exception as exc:
            return PluginResult.reply_(f'记忆审计启动失败：{exc.__class__.__name__}', plugin=self.name, payload={'handled': True, 'memory_action': 'daily_audit_failed'})
        warning_count = len(result.get('warnings') or []) if isinstance(result, dict) else 0
        report_path = str(result.get('report_path') or '') if isinstance(result, dict) else ''
        reply = f'记忆审计完成：warnings={warning_count}，report={report_path}'
        return PluginResult.reply_(reply, plugin=self.name, payload={'handled': True, 'reply': reply, 'memory_action': 'daily_audit', 'memory_audit': result})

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
                {'key': 'inspect_status', 'label': 'Inspect memory status', 'danger': False},
                {'key': 'debug_l2_recall', 'label': 'Debug L2 recall', 'danger': False},
                {'key': 'debug_l3_recall', 'label': 'Debug L3 recall', 'danger': False},
                {'key': 'assemble_front_prompt', 'label': 'Assemble front prompt', 'danger': False},
                {'key': 'run_daily_audit', 'label': 'Run daily audit', 'danger': False},
                {'key': 'run_rebuild', 'label': 'Run rebuild/repair', 'danger': True},
            ],
            'status': {
                'service': 'qqa_plugin_sdk.MemoryService',
                'state_dir': str(self.services.state_dir or ''),
                'owner_user_ids': list(self.owner_user_ids),
                'runtime_module': 'qq_agent_service.app.qqma_memory_v2',
                'prompt_injection_owner': 'qq_agent_service.app.openclaw_persistent_backend',
            },
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> MemoryPlugin:
    return MemoryPlugin(config=config, services=services)
