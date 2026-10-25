from __future__ import annotations

from typing import Any
from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.proactive import runtime as proactive_runtime

MEMORY_BUILD_TRIGGER_OPERATION = 'proactive.memory_build_trigger.v1'
GROUP_BATCH_RECORD_OPERATION = 'proactive.group_batch_record.v1'
INBOUND_ACTIVITY_RECORD_OPERATION = 'proactive.inbound_activity_record.v1'
LIFECYCLE_START_OPERATION = 'proactive.lifecycle_start.v1'
LIFECYCLE_STOP_OPERATION = 'proactive.lifecycle_stop.v1'


class ProactivePlugin:
    """Canonical owner for proactive scheduling and maintenance lifecycle."""

    name = 'proactive'
    priority = 59

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services
        proactive_runtime.configure(self.config)

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_qqa_internal_operation') or '').strip()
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
        if operation == INBOUND_ACTIVITY_RECORD_OPERATION:
            payload = context.extras.get('_qqa_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            activity = payload.get('activity')
            if not isinstance(activity, dict):
                return PluginResult.pass_(plugin=self.name, reason='inbound_activity_record_invalid')
            try:
                self.record_inbound_activity(
                    route_scene=str(activity.get('route_scene') or ''),
                    group_id=str(activity.get('group_id') or ''),
                    user_id=str(activity.get('user_id') or ''),
                    message_id=str(activity.get('message_id') or ''),
                    text=str(activity.get('text') or ''),
                )
            except Exception as exc:
                return PluginResult.reply_('', plugin=self.name, payload={
                    'proactive_operation': operation,
                    'decision': {'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}'},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'proactive_operation': operation,
                'decision': {'outcome': 'recorded'},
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
        if operation == MEMORY_BUILD_TRIGGER_OPERATION:
            payload = context.extras.get('_qqa_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            signal = payload.get('signal')
            if not isinstance(signal, dict):
                return PluginResult.pass_(plugin=self.name, reason='memory_build_trigger_signal_invalid')
            try:
                result = self.evaluate_memory_build_trigger(dict(signal))
            except Exception as exc:
                return PluginResult.reply_('', plugin=self.name, payload={
                    'proactive_operation': operation,
                    'decision': {'error': f'{exc.__class__.__name__}:{str(exc)[:200]}'},
                })
            if not isinstance(result, dict):
                return PluginResult.pass_(plugin=self.name, reason='memory_build_trigger_result_invalid')
            return PluginResult.reply_('', plugin=self.name, payload={
                'proactive_operation': operation,
                'decision': {'result': dict(result)},
            })
        return PluginResult.pass_(plugin=self.name, reason='lifecycle_only')

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        if str(event.get('event_type') or '') != 'qqa.inbound_activity.v1':
            return PluginResult.pass_(plugin=self.name, reason='event_not_owned')
        payload = event.get('payload') if isinstance(event.get('payload'), dict) else {}
        try:
            self.record_inbound_activity(
                route_scene=str(payload.get('scene') or ''),
                group_id=payload.get('group_id'),
                user_id=payload.get('user_id'),
                message_id=str(payload.get('message_id') or ''),
                text=str(payload.get('text') or ''),
            )
        except Exception as exc:
            self.services.audit('qqma_proactive_activity_record_failed', scene=str(payload.get('scene') or ''), group_id=str(payload.get('group_id') or ''), user_id=str(payload.get('user_id') or ''), message_id=str(payload.get('message_id') or ''), error_type=exc.__class__.__name__)
            raise
        return PluginResult.handoff(plugin=self.name, reason='inbound_activity_recorded')

    def start(self) -> None:
        proactive_runtime.start()

    def stop(self, timeout_seconds: float = 3.0) -> None:
        proactive_runtime.stop(timeout_seconds=timeout_seconds)

    def record_group_batch_message(self, **kwargs: Any) -> dict[str, Any]:
        return proactive_runtime.record_group_batch_message(**kwargs)

    def record_inbound_activity(self, **kwargs: Any) -> None:
        proactive_runtime.record_inbound_activity(**kwargs)

    def evaluate_memory_build_trigger(self, payload: dict[str, Any]) -> dict[str, Any]:
        return proactive_runtime.evaluate_memory_build_trigger(payload)


def create_plugin(config=None, services=None):
    return ProactivePlugin(config=config, services=services)
