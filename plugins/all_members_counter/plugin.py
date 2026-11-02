from plugins._runtime_handler_plugin import RuntimeHandlerPlugin
from plugins.all_members_counter import runtime
from alyx_plugin_sdk import PluginServices
from alyx_plugin_sdk import PluginContext, PluginResult


ADMITTED_MESSAGE_TERMINAL_OPERATION = 'all_members_counter.admitted_message_terminal.v1'


class AllMembersCounterPlugin(RuntimeHandlerPlugin):
    name = 'all_members_counter'
    priority = 49
    title = 'All Members Counter'
    handler_key = 'plugins.all_members_counter.runtime.try_handle'
    runtime_module = runtime

    def __init__(self, config=None, services: PluginServices | None = None):
        super().__init__(config=config, services=services)
        runtime.configure(framework=self.services.framework, config=self.config)

    def setup(self, services: PluginServices) -> None:
        super().setup(services)
        runtime.configure(framework=services.framework, config=self.config)

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_alyx_internal_operation') or '').strip()
        if operation != ADMITTED_MESSAGE_TERMINAL_OPERATION:
            return super().on_message(context)
        payload = context.extras.get('_alyx_internal_payload')
        if not isinstance(payload, dict):
            return PluginResult.pass_(plugin=self.name, reason='admitted_message_terminal_invalid')
        content = str(payload.get('content') or '')
        result = runtime.try_handle(content, payload)
        if isinstance(result, dict) and result.get('handled') is True and isinstance(result.get('reply'), str):
            self._audit_claim(context, content)
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'handled', 'reply': result['reply'],
            }})
        return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'pass'}})


def create_plugin(config=None, services=None):
    return AllMembersCounterPlugin(config=config, services=services)
