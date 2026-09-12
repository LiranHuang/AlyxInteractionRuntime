from plugins._runtime_handler_plugin import RuntimeHandlerPlugin
from plugins.group_card_audit import runtime


class GroupCardAuditPlugin(RuntimeHandlerPlugin):
    name = 'group_card_audit'
    priority = 51
    title = 'Group Card Audit'
    handler_key = 'plugins.group_card_audit.runtime.try_handle'
    runtime_module = runtime


def create_plugin(config=None, services=None):
    return GroupCardAuditPlugin(config=config, services=services)
