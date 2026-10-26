from plugins._runtime_handler_plugin import RuntimeHandlerPlugin
from plugins.join_request_admin import runtime


class JoinRequestAdminPlugin(RuntimeHandlerPlugin):
    name = 'join_request_admin'
    priority = 50
    title = 'Join Request Admin'
    handler_key = 'plugins.join_request_admin.runtime.try_handle'
    runtime_module = runtime

    def __init__(self, config=None, services=None):
        super().__init__(config=config, services=services)
        runtime.configure(framework=self.services.framework)

    def setup(self, services):
        super().setup(services)
        runtime.configure(framework=services.framework)


def create_plugin(config=None, services=None):
    return JoinRequestAdminPlugin(config=config, services=services)
