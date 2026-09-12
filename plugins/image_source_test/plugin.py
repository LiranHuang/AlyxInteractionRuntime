from plugins._runtime_handler_plugin import RuntimeHandlerPlugin
from plugins.image_source_test import runtime


class ImageSourceTestPlugin(RuntimeHandlerPlugin):
    name = 'image_source_test'
    priority = 48
    title = 'Image Source Test'
    handler_key = 'plugins.image_source_test.runtime.try_handle'
    runtime_module = runtime


def create_plugin(config=None, services=None):
    return ImageSourceTestPlugin(config=config, services=services)
