from plugins._runtime_handler_plugin import RuntimeHandlerPlugin
from plugins.all_members_counter import runtime


class AllMembersCounterPlugin(RuntimeHandlerPlugin):
    name = 'all_members_counter'
    priority = 49
    title = 'All Members Counter'
    handler_key = 'plugins.all_members_counter.runtime.try_handle'
    runtime_module = runtime


def create_plugin(config=None, services=None):
    return AllMembersCounterPlugin(config=config, services=services)
