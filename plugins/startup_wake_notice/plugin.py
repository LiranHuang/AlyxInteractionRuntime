from __future__ import annotations

from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.startup_wake_notice import runtime


LIFECYCLE_START_OPERATION = 'startup_wake_notice.lifecycle_start.v1'


class StartupWakeNoticePlugin:
    """Canonical owner for optional one-shot post-startup wake notices."""

    name = 'startup_wake_notice'
    priority = 61

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        runtime.configure(state_dir=self.services.state_dir, audit=self.services.audit, framework=self.services.framework)

    def setup(self, services: PluginServices) -> None:
        self.services = services
        runtime.configure(state_dir=services.state_dir, audit=services.audit, framework=services.framework)

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_alyx_internal_operation') or '').strip()
        if operation != LIFECYCLE_START_OPERATION:
            return PluginResult.pass_(plugin=self.name, reason='lifecycle_only')
        try:
            outcome = runtime.lifecycle_start()
        except Exception as exc:
            return PluginResult.reply_('', plugin=self.name, payload={
                'startup_wake_notice_operation': operation,
                'decision': {'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}'},
            })
        if outcome not in {'scheduled', 'disabled'}:
            return PluginResult.pass_(plugin=self.name, reason='invalid_lifecycle_outcome')
        return PluginResult.reply_('', plugin=self.name, payload={
            'startup_wake_notice_operation': operation,
            'decision': {'outcome': outcome},
        })


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> StartupWakeNoticePlugin:
    return StartupWakeNoticePlugin(config=config, services=services)
