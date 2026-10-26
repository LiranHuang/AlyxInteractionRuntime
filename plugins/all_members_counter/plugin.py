from plugins._runtime_handler_plugin import RuntimeHandlerPlugin
from plugins.all_members_counter import runtime
from qqa_plugin_sdk import PluginServices


class AllMembersCounterPlugin(RuntimeHandlerPlugin):
    name = 'all_members_counter'
    priority = 49
    title = 'All Members Counter'
    handler_key = 'plugins.all_members_counter.runtime.try_handle'
    runtime_module = runtime

    def __init__(self, config=None, services: PluginServices | None = None):
        super().__init__(config=config, services=services)
        runtime.configure(framework=self.services.framework)

    def setup(self, services: PluginServices) -> None:
        super().setup(services)
        runtime.configure(framework=services.framework)


def create_plugin(config=None, services=None):
    return AllMembersCounterPlugin(config=config, services=services)
