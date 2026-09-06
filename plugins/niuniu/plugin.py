from __future__ import annotations

from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from qq_agent_service.skills import niuniu_duel


NIUNIU_HANDLER_KEY = 'qq_agent_service.skills.niuniu_duel.try_handle'


def _looks_like_niuniu(text: str, context: dict[str, Any]) -> bool:
    if not text:
        return False
    return bool(niuniu_duel._parse(text, context))  # noqa: SLF001


class NiuniuPlugin:
    name = 'niuniu'
    priority = 38

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        legacy_context = context.to_legacy()
        text = str(context.content or '').strip()
        if not _looks_like_niuniu(text, legacy_context):
            return PluginResult.pass_(plugin=self.name, reason='not_niuniu')
        self.services.audit(
            'niuniu_plugin_claimed',
            message_id=context.message_id,
            group_id=context.group_id,
            user_id=context.user_id,
            command=text[:80],
        )
        result = niuniu_duel.try_handle(text, legacy_context)
        return PluginResult.from_legacy(result, plugin=self.name)

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        return PluginResult.pass_(plugin=self.name)

    def on_tick(self) -> None:
        return None

    def shutdown(self) -> None:
        return None

    def admin_schema(self) -> dict[str, Any]:
        scope = self.config.get('scope') or {}
        economy = self.config.get('economy') or {}
        return {
            'name': self.name,
            'title': 'Niuniu Duel',
            'description': 'Niuniu duel commands, profile, rankings, items, bounties, reset flow, and game-balance controls.',
            'settings': [
                {
                    'key': 'scope.enabled_groups',
                    'type': 'group_list',
                    'label': 'Enabled groups',
                    'default': list(scope.get('enabled_groups') or []),
                },
                {
                    'key': 'scope.disabled_groups',
                    'type': 'group_list',
                    'label': 'Disabled groups',
                    'default': list(scope.get('disabled_groups') or []),
                },
                {
                    'key': 'economy.item_price_mode',
                    'type': 'select',
                    'label': 'Item price mode',
                    'options': ['legacy', 'balanced', 'custom'],
                    'default': str(economy.get('item_price_mode') or 'legacy'),
                },
                {
                    'key': 'economy.win_judgement_mode',
                    'type': 'select',
                    'label': 'Win judgement mode',
                    'options': ['legacy', 'probability_v2', 'custom'],
                    'default': str(economy.get('win_judgement_mode') or 'legacy'),
                },
                {
                    'key': 'economy.balance_profile',
                    'type': 'select',
                    'label': 'Balance profile',
                    'options': ['legacy', 'stable', 'experimental'],
                    'default': str(economy.get('balance_profile') or 'legacy'),
                },
            ],
            'actions': [
                {'key': 'inspect_niuniu_state', 'label': 'Inspect Niuniu state', 'danger': False},
                {'key': 'recalculate_rankings', 'label': 'Recalculate rankings', 'danger': False},
                {'key': 'apply_balance_profile', 'label': 'Apply balance profile', 'danger': True},
            ],
            'status': {
                'handler': NIUNIU_HANDLER_KEY,
                'state_dir': str(self.services.state_dir or ''),
                'item_price_mode': str(economy.get('item_price_mode') or 'legacy'),
                'win_judgement_mode': str(economy.get('win_judgement_mode') or 'legacy'),
            },
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> NiuniuPlugin:
    return NiuniuPlugin(config=config, services=services)
