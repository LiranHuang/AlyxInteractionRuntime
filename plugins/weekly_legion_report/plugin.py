from __future__ import annotations

from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.weekly_legion_report import runtime as weekly_legion_report


WEEKLY_LEGION_REPORT_HANDLER_KEY = 'plugins.weekly_legion_report.runtime.try_handle'
WEEKLY_LIFECYCLE_START_OPERATION = 'weekly_legion_report.lifecycle_start.v1'
WEEKLY_LIFECYCLE_STOP_OPERATION = 'weekly_legion_report.lifecycle_stop.v1'
WEEKLY_ADMIN_STATUS_OPERATION = 'weekly_legion_report.admin_status.v1'
WEEKLY_QQMA_TURN_POLICY_OPERATION = 'weekly_legion_report.qqma_turn_policy.v1'
WEEKLY_IMAGE_OUTPUT_OPERATION = 'weekly_legion_report.qqma_image_output.v1'
WEEKLY_REPORT_CONTROL_KEYWORDS = ('查看本周汇报状态', '生成本周汇报')


class WeeklyLegionReportPlugin:
    name = 'weekly_legion_report'
    priority = 45

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services
        weekly_legion_report.configure_framework_bridge(services.framework_bridge())
        weekly_legion_report.configure_wai_service(services.plugin_service('comfyui_wai'))

    def should_handle(self, context: PluginContext) -> bool:
        legacy = context.to_legacy()
        text = str(context.content or '').strip()
        media = legacy.get('media') if isinstance(legacy.get('media'), dict) else {}
        segments = legacy.get('message_segments') if isinstance(legacy.get('message_segments'), list) else []
        has_image = bool(media.get('images')) or any(
            isinstance(item, dict) and str(item.get('type') or '') == 'image'
            for item in segments
        )
        if has_image:
            return True
        weekly_tokens = ('周报', '汇报', '进度', '截图', 'HHC', '总部', '结算', '转发到主群', '修正')
        return any(token in text for token in weekly_tokens)

    def on_message(self, context: PluginContext) -> PluginResult:
        extras = context.extras if isinstance(context.extras, dict) else {}
        operation = str(extras.get('_qqa_internal_operation') or '').strip()
        if operation == WEEKLY_IMAGE_OUTPUT_OPERATION:
            payload = extras.get('_qqa_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            state = payload.get('state') if isinstance(payload.get('state'), dict) else None
            output_context = payload.get('context') if isinstance(payload.get('context'), dict) else {}
            if state is None or not isinstance(state.get('metadata'), dict) or not isinstance(state.get('audit_events'), list):
                return PluginResult.pass_(plugin=self.name, reason='weekly_image_output_state_invalid')
            if str(output_context.get('task_type') or '') != 'weekly_report_image_parse':
                return PluginResult.pass_(plugin=self.name, reason='weekly_image_output_not_applicable')
            raw_output = str(output_context.get('raw_output_text') or state.get('reply') or '')
            turn_context = output_context.get('turn_context') if isinstance(output_context.get('turn_context'), dict) else {}
            completion = turn_context.get('plugin_completion') if isinstance(turn_context.get('plugin_completion'), dict) else {}
            try:
                outcome = weekly_legion_report.complete_weekly_image_parse(completion, raw_output)
            except Exception as exc:
                outcome = {'status': 'completion_failed'}
                self.services.audit('weekly_legion_report_image_output_failed', error_type=exc.__class__.__name__)
            state['reply'] = str(outcome.get('reply_text') or '')
            state['metadata']['air_output_disposition'] = 'handled'
            state['audit_events'].append({
                'event_type': 'weekly_legion_report_image_output_completed',
                'payload': {'status': str(outcome.get('status') or '')},
            })
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'state': state}})
        if operation == WEEKLY_QQMA_TURN_POLICY_OPERATION:
            payload = extras.get('_qqa_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            group_id = str(payload.get('group_id') or '').strip()
            text = f"{str(payload.get('content') or '')} {str(payload.get('raw_text') or '')}"
            try:
                controlled = bool(group_id) and self.services.framework_bridge().feature_enabled(group_id, 'weekly_report') and any(
                    keyword in text for keyword in WEEKLY_REPORT_CONTROL_KEYWORDS
                )
            except Exception as exc:
                return PluginResult.reply_('', plugin=self.name, payload={
                    'weekly_legion_report_operation': operation,
                    'decision': {'outcome': 'failed', 'error': exc.__class__.__name__},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'weekly_legion_report_operation': operation,
                'decision': {'outcome': 'apply' if controlled else 'pass'},
            })
        if operation == WEEKLY_ADMIN_STATUS_OPERATION:
            try:
                result = weekly_legion_report.legacy_admin_status()
            except Exception as exc:
                return PluginResult.reply_('', plugin=self.name, payload={
                    'weekly_legion_report_operation': operation,
                    'decision': {'outcome': 'failed', 'error': f'{exc.__class__.__name__}: {str(exc)[:240]}'},
                })
            if not (
                isinstance(result, dict)
                and set(result) == {'status', 'pending_download_count', 'rejected_invalid_image', 'subgroups'}
                and isinstance(result.get('subgroups'), list)
            ):
                return PluginResult.reply_('', plugin=self.name, payload={
                    'weekly_legion_report_operation': operation,
                    'decision': {'outcome': 'failed', 'error': 'plugin_result_invalid'},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'weekly_legion_report_operation': operation,
                'decision': {'outcome': 'success', 'result': result},
            })
        if operation == WEEKLY_LIFECYCLE_START_OPERATION:
            try:
                result = self.start_background_workflows()
            except Exception as exc:
                return PluginResult.reply_('', plugin=self.name, payload={
                    'weekly_legion_report_operation': operation,
                    'decision': {'outcome': 'failed', 'error': f'{exc.__class__.__name__}: {str(exc)[:240]}'},
                })
            if not isinstance(result, dict):
                return PluginResult.reply_('', plugin=self.name, payload={
                    'weekly_legion_report_operation': operation,
                    'decision': {'outcome': 'failed', 'error': 'plugin_result_invalid'},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'weekly_legion_report_operation': operation,
                'decision': {'outcome': 'started', 'result': dict(result)},
            })
        if operation == WEEKLY_LIFECYCLE_STOP_OPERATION:
            try:
                self.stop_background_workflows()
            except Exception as exc:
                return PluginResult.reply_('', plugin=self.name, payload={
                    'weekly_legion_report_operation': operation,
                    'decision': {'outcome': 'failed', 'error': f'{exc.__class__.__name__}: {str(exc)[:240]}'},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'weekly_legion_report_operation': operation,
                'decision': {'outcome': 'stopped'},
            })
        legacy_context = context.to_legacy()
        text = str(context.content or '').strip()
        result = weekly_legion_report.try_handle(text, legacy_context)
        if isinstance(result, dict) and result.get('handled'):
            self._audit_claim(context, text)
            return PluginResult.from_legacy(result, plugin=self.name)
        if isinstance(result, str) and result.strip():
            self._audit_claim(context, text)
            return PluginResult.reply_(result, plugin=self.name, payload={'handled': True, 'reply': result})
        return PluginResult.pass_(plugin=self.name, reason='not_weekly_legion_report')

    def _audit_claim(self, context: PluginContext, text: str) -> None:
        self.services.audit(
            'weekly_legion_report_plugin_claimed',
            message_id=context.message_id,
            group_id=context.group_id,
            user_id=context.user_id,
            command=text[:80],
        )

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        return PluginResult.pass_(plugin=self.name)

    def on_tick(self) -> None:
        return None

    def shutdown(self) -> None:
        weekly_legion_report.stop_background_workflows()

    def start_background_workflows(self) -> dict[str, Any]:
        return weekly_legion_report.start_background_workflows()

    def stop_background_workflows(self) -> None:
        weekly_legion_report.stop_background_workflows()

    def admin_schema(self) -> dict[str, Any]:
        scope = self.config.get('scope') or {}
        generation = self.config.get('generation') or {}
        return {
            'name': self.name,
            'title': 'Weekly Legion Report',
            'description': 'Weekly legion progress uploads, status, QQMA image validation, report generation, forwarding, and merit settlement.',
            'settings': [
                {'key': 'scope.enabled_groups', 'type': 'group_list', 'label': 'Enabled groups', 'default': list(scope.get('enabled_groups') or [])},
                {'key': 'scope.disabled_groups', 'type': 'group_list', 'label': 'Disabled groups', 'default': list(scope.get('disabled_groups') or [])},
                {'key': 'generation.qqma_image_timeout_seconds', 'type': 'number', 'label': 'QQMA image timeout seconds', 'default': int(generation.get('qqma_image_timeout_seconds') or 180)},
            ],
            'actions': [
                {'key': 'inspect_weekly_report_state', 'label': 'Inspect weekly report state', 'danger': False},
            ],
            'status': {
                'handler': WEEKLY_LEGION_REPORT_HANDLER_KEY,
                'state_dir': str(self.services.state_dir or ''),
                'runtime_state_base': str(weekly_legion_report.STATE_BASE),
                'qqma_image_timeout_seconds': 180,
            },
        }

    def admin_action(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if action != 'inspect_weekly_report_state':
            raise ValueError('unknown_action')
        result = weekly_legion_report.legacy_admin_status()
        if not (
            isinstance(result, dict)
            and set(result) == {'status', 'pending_download_count', 'rejected_invalid_image', 'subgroups'}
            and isinstance(result.get('subgroups'), list)
        ):
            raise RuntimeError('weekly_report_admin_status_invalid')
        return dict(result)


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> WeeklyLegionReportPlugin:
    return WeeklyLegionReportPlugin(config=config, services=services)
