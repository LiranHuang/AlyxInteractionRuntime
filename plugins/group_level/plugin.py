from plugins._runtime_handler_plugin import RuntimeHandlerPlugin
from plugins.group_level import runtime


class GroupLevelPlugin(RuntimeHandlerPlugin):
    name = 'group_level'
    priority = 52
    title = 'Group Level'
    handler_key = 'plugins.group_level.runtime.try_handle'
    runtime_module = runtime


def create_plugin(config=None, services=None):
    return GroupLevelPlugin(config=config, services=services)
