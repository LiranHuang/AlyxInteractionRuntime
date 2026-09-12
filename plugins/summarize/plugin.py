from plugins._runtime_handler_plugin import RuntimeHandlerPlugin
from plugins.summarize import runtime


class SummarizePlugin(RuntimeHandlerPlugin):
    name = 'summarize'
    priority = 55
    title = 'Summarize'
    handler_key = 'plugins.summarize.runtime.try_handle'
    runtime_module = runtime


def create_plugin(config=None, services=None):
    return SummarizePlugin(config=config, services=services)
