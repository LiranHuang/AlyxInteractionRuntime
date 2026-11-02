from __future__ import annotations

import threading
from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.alyx_daily_welfare import runtime


ALYX_DAILY_WELFARE_SCHEDULER_START_OPERATION = 'alyx_daily_welfare.scheduler_start.v1'
ALYX_DAILY_WELFARE_SCHEDULER_STOP_OPERATION = 'alyx_daily_welfare.scheduler_stop.v1'
ALYX_DAILY_WELFARE_OUTPUT_OPERATION = 'alyx_daily_welfare.qqma_output.v1'
SCHEDULER_INTERVAL_SECONDS = 15


class AlyxDailyWelfarePlugin:
    """Plugin-owned configuration and status for scheduled Alyx lifestyle posts."""

    name = 'alyx_daily_welfare'
    priority = 59

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        self._scheduler_stop = threading.Event()
        self._scheduler_lock = threading.Lock()
        self._scheduler_thread: threading.Thread | None = None
        runtime.configure(self.config, state_dir=self.services.state_dir)

    def setup(self, services: PluginServices) -> None:
        self.services = services
        runtime.configure_framework_bridge(services.framework_bridge())
        runtime.configure(
            self.config,
            state_dir=services.state_dir,
            wai_service_provider=lambda: services.plugin_service('comfyui_wai'),
            memory_service_provider=services.memory_service,
        )

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_alyx_internal_operation') or '')
        payload = context.extras.get('_alyx_internal_payload')
        payload = payload if isinstance(payload, dict) else {}
        if operation == ALYX_DAILY_WELFARE_OUTPUT_OPERATION:
            state = payload.get('state') if isinstance(payload.get('state'), dict) else None
            output_context = payload.get('context') if isinstance(payload.get('context'), dict) else {}
            if state is None or not isinstance(state.get('metadata'), dict) or not isinstance(state.get('audit_events'), list):
                return PluginResult.pass_(plugin=self.name, reason='welfare_output_state_invalid')
            if str(output_context.get('task_type') or '') != 'alyx_daily_welfare_generate':
                return PluginResult.pass_(plugin=self.name, reason='welfare_output_not_applicable')
            raw_output = str(output_context.get('raw_output_text') or state.get('reply') or '')
            turn_context = output_context.get('turn_context') if isinstance(output_context.get('turn_context'), dict) else {}
            completion = turn_context.get('plugin_completion') if isinstance(turn_context.get('plugin_completion'), dict) else {}
            try:
                outcome = runtime.complete_generation(completion, raw_output)
            except Exception as exc:
                outcome = {'status': 'completion_failed'}
                self.services.audit('alyx_daily_welfare_output_failed', error_type=exc.__class__.__name__)
            state['reply'] = ''
            state['metadata']['air_output_disposition'] = 'handled'
            state['audit_events'].append({
                'event_type': 'alyx_daily_welfare_output_completed',
                'payload': {'status': str(outcome.get('status') or '')},
            })
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'state': state}})
        if operation in {ALYX_DAILY_WELFARE_SCHEDULER_START_OPERATION, ALYX_DAILY_WELFARE_SCHEDULER_STOP_OPERATION}:
            try:
                if operation == ALYX_DAILY_WELFARE_SCHEDULER_START_OPERATION:
                    self.start_scheduler()
                    outcome = 'started'
                else:
                    self.stop_scheduler()
                    outcome = 'stopped'
                decision = {'outcome': outcome}
            except Exception as exc:
                decision = {'outcome': 'failed', 'error': f'{type(exc).__name__}: {str(exc)[:180]}'}
            return PluginResult.reply_('', plugin=self.name, payload={
                'welfare_operation': operation, 'decision': decision,
            })
        return PluginResult.pass_(plugin=self.name, reason='scheduled_lifecycle_only')

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        return PluginResult.pass_(plugin=self.name)

    def on_tick(self) -> None:
        return None

    def process_due(self, *, now: float | None = None) -> dict[str, Any]:
        """Run the plugin-owned daily-welfare schedule."""
        return runtime.process_due(now=now)

    def _scheduler_loop(self) -> None:
        announced = False
        while not self._scheduler_stop.is_set():
            try:
                self.process_due()
                if not announced:
                    self.services.audit('alyx_daily_welfare_scheduler_started', interval_seconds=SCHEDULER_INTERVAL_SECONDS)
                    announced = True
            except Exception as exc:
                self.services.audit('alyx_daily_welfare_scheduler_failed', error_type=type(exc).__name__)
            self._scheduler_stop.wait(SCHEDULER_INTERVAL_SECONDS)
        self.services.audit('alyx_daily_welfare_scheduler_stopped')

    def start_scheduler(self) -> None:
        with self._scheduler_lock:
            if self._scheduler_thread is not None and self._scheduler_thread.is_alive():
                return
            self._scheduler_stop.clear()
            self._scheduler_thread = threading.Thread(target=self._scheduler_loop, name='alyx-daily-welfare-scheduler', daemon=True)
            self._scheduler_thread.start()

    def stop_scheduler(self) -> None:
        with self._scheduler_lock:
            thread = self._scheduler_thread
            self._scheduler_stop.set()
            if thread is not None:
                thread.join(timeout=5)
                if thread.is_alive():
                    raise RuntimeError('welfare_scheduler_stop_timeout')
            self._scheduler_thread = None

    def shutdown(self) -> None:
        self.stop_scheduler()

    def admin_action(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if action != 'test_send':
            raise ValueError('unknown_action')
        return runtime.run_test(str((params or {}).get('group_id') or ''))

    def admin_schema(self) -> dict[str, Any]:
        scope = self.config.get('scope') if isinstance(self.config.get('scope'), dict) else {}
        schedule = self.config.get('schedule') if isinstance(self.config.get('schedule'), dict) else {}
        return {
            'name': self.name,
            'title': 'Alyx Daily Welfare',
            'description': 'Morning and evening non-explicit Alyx lifestyle images generated by QQMA through the canonical WAI route.',
            'settings': [
                {'key': 'scope.enabled_groups', 'type': 'group_list', 'label': 'Group whitelist', 'default': list(scope.get('enabled_groups') or [])},
                {'key': 'schedule.morning', 'type': 'text', 'label': 'Morning time', 'default': str(schedule.get('morning') or '08:30')},
                {'key': 'schedule.evening', 'type': 'text', 'label': 'Evening time', 'default': str(schedule.get('evening') or '20:30')},
                {'key': 'catchup_window_minutes', 'type': 'number', 'label': 'Catch-up window minutes', 'default': int(self.config.get('catchup_window_minutes') or 180)},
            ],
            'actions': [{'key': 'test_send', 'label': 'Generate and send a test post', 'danger': False}],
            'status': runtime.status(),
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> AlyxDailyWelfarePlugin:
    return AlyxDailyWelfarePlugin(config=config, services=services)
