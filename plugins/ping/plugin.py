from plugins._runtime_handler_plugin import RuntimeHandlerPlugin
from plugins.ping import runtime


class PingPlugin(RuntimeHandlerPlugin):
    name = 'ping'
    priority = 54
    title = 'Ping'
    handler_key = 'plugins.ping.runtime.try_handle'
    runtime_module = runtime


def create_plugin(config=None, services=None):
    return PingPlugin(config=config, services=services)
