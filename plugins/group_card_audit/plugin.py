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

    def on_message(self, context):
        operation = str(context.extras.get('_alyx_internal_operation') or '')
        payload = context.extras.get('_alyx_internal_payload')
        payload = payload if isinstance(payload, dict) else {}
        if operation == 'group_card_audit.parse_card.v1':
            parsed = self.parse_group_card(str(payload.get('card') or ''), str(payload.get('expected_game_id') or ''))
            return self._decision(operation, {'parsed': dict(parsed) if isinstance(parsed, dict) else {}})
        if operation == 'group_card_audit.list_members.v1':
            result = self.list_group_members(str(payload.get('group_id') or ''), refresh=payload.get('refresh') is True)
            if not isinstance(result, tuple) or len(result) != 2:
                return self._unavailable(operation)
            members, error = result
            if not isinstance(members, list) or not all(isinstance(member, dict) for member in members) or not isinstance(error, str):
                return self._unavailable(operation)
            return self._decision(operation, {
                'members': [dict(member) for member in members],
                'error': error,
            })
        try:
            wotb_service = self.services.plugin_service('wotb')
        except Exception:
            wotb_service = None
        runtime.configure_wotb_service(wotb_service)
        return super().on_message(context)

    def _decision(self, operation: str, decision: dict[str, Any]):
        from alyx_plugin_sdk import PluginResult
        return PluginResult.reply_('', plugin=self.name, payload={'group_card_audit_operation': operation, 'decision': decision})

    def _unavailable(self, operation: str):
        from alyx_plugin_sdk import PluginResult
        return PluginResult.pass_(plugin=self.name, reason=f'{operation}:malformed_runtime_result')


def create_plugin(config=None, services=None):
    return GroupCardAuditPlugin(config=config, services=services)
