from typing import Any

from plugins._runtime_handler_plugin import RuntimeHandlerPlugin
from plugins.group_card_audit import runtime


class GroupCardAuditPlugin(RuntimeHandlerPlugin):
    name = 'group_card_audit'
    priority = 51
    title = 'Group Card Audit'
    handler_key = 'plugins.group_card_audit.runtime.try_handle'
    runtime_module = runtime

    def parse_group_card(self, card: str, expected_game_id: str = '') -> dict[str, Any]:
        """Parse a card through the public group-card-audit plugin contract."""
        return runtime.parse_group_card(card, expected_game_id=expected_game_id)

    def list_group_members(self, group_id: str, *, refresh: bool = False) -> tuple[list[dict[str, Any]], str]:
        """Fetch group members through the public group-card-audit plugin contract."""
        return runtime._list_group_members(group_id, refresh=refresh)


def create_plugin(config=None, services=None):
    return GroupCardAuditPlugin(config=config, services=services)
