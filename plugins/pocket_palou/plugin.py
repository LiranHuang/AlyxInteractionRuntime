from __future__ import annotations

from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices
from alyx_plugin_sdk.periodic import PeriodicJob, PeriodicTaskGroup
from plugins.pocket_palou import runtime as pocket_palou


POCKET_PALOU_HANDLER_KEY = 'plugins.pocket_palou.runtime.try_handle'
POCKET_PALOU_MAINTENANCE_START_OPERATION = 'pocket_palou.maintenance_start.v1'
POCKET_PALOU_MAINTENANCE_STOP_OPERATION = 'pocket_palou.maintenance_stop.v1'


def _looks_like_pocket_palou(text: str, context: dict[str, Any]) -> bool:
    if not text:
        return False
    return bool(pocket_palou._parse_kind(text, context))  # noqa: SLF001


class PocketPalouPlugin:
    name = 'pocket_palou'
    priority = 39

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        maintenance = self.config.get('maintenance') if isinstance(self.config.get('maintenance'), dict) else {}
        self._maintenance = PeriodicTaskGroup(
            owner=self.name,
            jobs=(
                PeriodicJob(
                    name='work_completion',
                    interval_seconds=max(1, int(maintenance.get('work_interval_seconds') or 60)),
                    callback=lambda: self.process_work_completion(),
                ),
                PeriodicJob(
                    name='legendary_announcement',
                    interval_seconds=max(1, int(maintenance.get('legendary_interval_seconds') or 900)),
                    callback=lambda: self.process_legendary_announcement(),
                    enabled=bool(maintenance.get('legendary_announcements_enabled', False)),
                ),
            ),
            audit=lambda event, **payload: self.services.audit(event, **payload),
        )

    def setup(self, services: PluginServices) -> None:
        self.services = services
        pocket_palou.configure_state_dir(services.state_dir)
        pocket_palou.configure_framework_bridge(services.framework_bridge())
        try:
            profile = self.services.plugin_service('persona_progression')
        except Exception:
            profile = None
        pocket_palou.configure_profile_service(profile)

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_alyx_internal_operation') or '')
        payload = context.extras.get('_alyx_internal_payload')
        payload = payload if isinstance(payload, dict) else {}
        if operation in {POCKET_PALOU_MAINTENANCE_START_OPERATION, POCKET_PALOU_MAINTENANCE_STOP_OPERATION}:
            try:
                status = (
                    self._maintenance.start()
                    if operation == POCKET_PALOU_MAINTENANCE_START_OPERATION
                    else self._maintenance.stop()
                )
                decision = {'outcome': str(status.pop('outcome')), 'result': status}
            except Exception as exc:
                decision = {'outcome': 'failed', 'error': str(exc)[:300] or exc.__class__.__name__}
            return PluginResult.reply_('', plugin=self.name, payload={'decision': decision})
        if operation == 'pocket_palou.purchase_spend.v1':
            try:
                wallet, tx = self.spend_palou_coins_for_purchase(
                    str(payload.get('user_id') or ''), int(payload.get('amount') or 0), str(payload.get('reason') or ''),
                )
            except Exception as exc:
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {'ok': False, 'error': str(exc)}})
            if not isinstance(wallet, dict) or not isinstance(wallet.get('palou_coins'), int) or isinstance(wallet.get('palou_coins'), bool) or int(wallet['palou_coins']) < 0 or not isinstance(tx, dict) or not isinstance(tx.get('tx_id'), str) or not tx['tx_id'].strip():
                return PluginResult.pass_(plugin=self.name, reason='invalid_purchase_receipt')
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'ok': True, 'wallet': dict(wallet), 'tx': dict(tx),
            }})
        if operation == 'pocket_palou.help_text.v1':
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'text': self.help_text()}})
        legacy_context = context.to_legacy()
        text = str(context.content or '').strip()
        if not _looks_like_pocket_palou(text, legacy_context):
            return PluginResult.pass_(plugin=self.name, reason='not_pocket_palou')
        parsed = pocket_palou._parse_kind(text, legacy_context)  # noqa: SLF001
        if isinstance(parsed, dict) and parsed.get('kind') in {'recharge', 'withdraw'}:
            try:
                economy = self.services.service_lookup('economy') if self.services.service_lookup else None
                enabled = bool(economy.group_enabled(context.group_id)) if economy is not None and context.scene == 'group' else economy is not None and context.scene == 'private'
            except Exception:
                enabled = None
                economy = None
            pocket_palou.configure_economy_service(economy)
            legacy_context['_palou_economy_enabled'] = enabled
        self.services.audit(
            'pocket_palou_plugin_claimed',
            message_id=context.message_id,
            group_id=context.group_id,
            user_id=context.user_id,
            command=text[:80],
        )
        result = pocket_palou.try_handle(text, legacy_context)
        return PluginResult.from_legacy(result, plugin=self.name)

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def spend_palou_coins_for_purchase(self, user_id: str, amount: int, reason: str):
        return pocket_palou.spend_palou_coins_for_purchase(user_id, amount, reason)

    def help_text(self) -> str:
        return pocket_palou.help_text()

    def process_work_completion(self) -> dict[str, Any]:
        """Own Pocket Palou's scheduled work-completion work."""
        return pocket_palou.work_completion_tick()

    def process_legendary_announcement(self) -> dict[str, Any]:
        """Own Pocket Palou's scheduled legendary announcement work."""
        return pocket_palou.legendary_announcement_tick()

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        return PluginResult.pass_(plugin=self.name)

    def on_tick(self) -> None:
        return None

    def shutdown(self) -> None:
        self._maintenance.stop()

    def admin_schema(self) -> dict[str, Any]:
        scope = self.config.get('scope') or {}
        economy = self.config.get('economy') or {}
        balance = self.config.get('balance') or {}
        return {
            'name': self.name,
            'title': 'Pocket Palou',
            'description': 'Pocket Palou status, capture, duel, work, shop, gym, skill, currency, and legendary announcement controls.',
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
                    'key': 'economy.price_mode',
                    'type': 'select',
                    'label': 'Economy price mode',
                    'options': ['legacy', 'balanced', 'custom'],
                    'default': str(economy.get('price_mode') or 'legacy'),
                },
                {
                    'key': 'balance.capture_mode',
                    'type': 'select',
                    'label': 'Capture balance mode',
                    'options': ['legacy', 'stable', 'experimental'],
                    'default': str(balance.get('capture_mode') or 'legacy'),
                },
                {
                    'key': 'balance.duel_mode',
                    'type': 'select',
                    'label': 'Duel balance mode',
                    'options': ['legacy', 'stable', 'experimental'],
                    'default': str(balance.get('duel_mode') or 'legacy'),
                },
            ],
            'actions': [
                {'key': 'inspect_palou_state', 'label': 'Inspect Palou state', 'danger': False},
                {'key': 'recalculate_palou_rankings', 'label': 'Recalculate rankings', 'danger': False},
                {'key': 'run_legendary_announcement_tick', 'label': 'Run legendary announcement tick', 'danger': False},
                {'key': 'apply_palou_balance_profile', 'label': 'Apply balance profile', 'danger': True},
            ],
            'status': {
                'handler': POCKET_PALOU_HANDLER_KEY,
                'state_dir': str(self.services.state_dir or ''),
                'price_mode': str(economy.get('price_mode') or 'legacy'),
                'capture_mode': str(balance.get('capture_mode') or 'legacy'),
                'duel_mode': str(balance.get('duel_mode') or 'legacy'),
            },
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> PocketPalouPlugin:
    return PocketPalouPlugin(config=config, services=services)
