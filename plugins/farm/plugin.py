from __future__ import annotations

from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices
from alyx_plugin_sdk.periodic import PeriodicJob, PeriodicTaskGroup
from plugins.farm import runtime as ironblood_farm


FARM_HANDLER_KEY = 'plugins.farm.runtime.try_handle'
FARM_MAINTENANCE_START_OPERATION = 'farm.maintenance_start.v1'
FARM_MAINTENANCE_STOP_OPERATION = 'farm.maintenance_stop.v1'


class FarmPlugin:
    name = 'farm'
    priority = 42

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        maintenance = self.config.get('maintenance') if isinstance(self.config.get('maintenance'), dict) else {}
        self._maintenance = PeriodicTaskGroup(
            owner=self.name,
            jobs=(PeriodicJob(
                name='crop_completion',
                interval_seconds=max(1, int(maintenance.get('crop_reminder_interval_seconds') or 60)),
                callback=lambda: self.process_crop_completion(),
            ),),
            audit=lambda event, **payload: self.services.audit(event, **payload),
        )
        self._configure_optional_services()

    def setup(self, services: PluginServices) -> None:
        self.services = services
        ironblood_farm.configure_state_dir(services.state_dir)
        ironblood_farm.configure_framework_bridge(services.framework_bridge())
        self._configure_optional_services()

    def _configure_optional_services(self) -> None:
        try:
            service = self.services.plugin_service('wotb')
        except Exception:
            service = None
        ironblood_farm.configure_wotb_service(service)
        try:
            profile = self.services.plugin_service('persona_progression')
        except Exception:
            profile = None
        ironblood_farm.configure_profile_service(profile)

    def process_crop_completion(self, *, now: Any | None = None) -> dict[str, Any]:
        """Own Farm's scheduled crop-completion work behind its plugin boundary."""
        return ironblood_farm.crop_completion_tick(now=now)

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_alyx_internal_operation') or '')
        if operation in {FARM_MAINTENANCE_START_OPERATION, FARM_MAINTENANCE_STOP_OPERATION}:
            try:
                status = (
                    self._maintenance.start()
                    if operation == FARM_MAINTENANCE_START_OPERATION
                    else self._maintenance.stop()
                )
                decision = {'outcome': str(status.pop('outcome')), 'result': status}
            except Exception as exc:
                decision = {'outcome': 'failed', 'error': str(exc)[:300] or exc.__class__.__name__}
            return PluginResult.reply_('', plugin=self.name, payload={'decision': decision})
        legacy_context = context.to_legacy()
        text = str(context.content or '').strip()
        if not text:
            return PluginResult.pass_(plugin=self.name, reason='empty')
        command_text = ironblood_farm._strip_bot_at(text, legacy_context)  # noqa: SLF001
        if command_text.startswith(ironblood_farm.RECHARGE_PREFIXES + ironblood_farm.WITHDRAW_PREFIXES):
            try:
                economy = self.services.service_lookup('economy') if self.services.service_lookup else None
                enabled = bool(economy.group_enabled(context.group_id)) if economy is not None and context.scene == 'group' else economy is not None and context.scene == 'private'
            except Exception:
                enabled = None
                economy = None
            ironblood_farm.configure_economy_service(economy)
            legacy_context['_farm_economy_enabled'] = enabled
        result = ironblood_farm.try_handle(text, legacy_context)
        if isinstance(result, dict) and result.get('handled'):
            self._audit_claim(context, text)
            return PluginResult.from_legacy(result, plugin=self.name)
        if isinstance(result, str) and result.strip():
            self._audit_claim(context, text)
            return PluginResult.from_legacy(result, plugin=self.name)
        return PluginResult.pass_(plugin=self.name, reason='not_farm')

    def _audit_claim(self, context: PluginContext, text: str) -> None:
        self.services.audit(
            'farm_plugin_claimed',
            message_id=context.message_id,
            group_id=context.group_id,
            user_id=context.user_id,
            command=text[:80],
        )

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        return PluginResult.pass_(plugin=self.name)

    def on_tick(self) -> None:
        return None

    def shutdown(self) -> None:
        self._maintenance.stop()

    def admin_schema(self) -> dict[str, Any]:
        scope = self.config.get('scope') or {}
        economy = self.config.get('economy') or {}
        growth = self.config.get('growth') or {}
        rendering = self.config.get('rendering') or {}
        return {
            'name': self.name,
            'title': 'Ironblood Farm',
            'description': 'Farm status, planting, harvesting, fishing, shop, commissions, buildings, logistics, rankings, and farm economy controls.',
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
                    'key': 'growth.energy_mode',
                    'type': 'select',
                    'label': 'Energy recovery mode',
                    'options': ['legacy', 'relaxed', 'strict', 'custom'],
                    'default': str(growth.get('energy_mode') or 'legacy'),
                },
                {
                    'key': 'rendering.status_card_mode',
                    'type': 'select',
                    'label': 'Status card render mode',
                    'options': ['legacy', 'fast_preview', 'disabled'],
                    'default': str(rendering.get('status_card_mode') or 'legacy'),
                },
            ],
            'actions': [
                {'key': 'inspect_farm_state', 'label': 'Inspect farm state', 'danger': False},
                {'key': 'inspect_farm_shop', 'label': 'Inspect shop catalog', 'danger': False},
                {'key': 'recalculate_farm_rankings', 'label': 'Recalculate rankings', 'danger': False},
                {'key': 'repair_farm_state', 'label': 'Repair farm state', 'danger': True},
                {'key': 'apply_farm_balance_profile', 'label': 'Apply balance profile', 'danger': True},
            ],
            'status': {
                'handler': FARM_HANDLER_KEY,
                'state_dir': str(self.services.state_dir or ''),
                'price_mode': str(economy.get('price_mode') or 'legacy'),
                'energy_mode': str(growth.get('energy_mode') or 'legacy'),
                'status_card_mode': str(rendering.get('status_card_mode') or 'legacy'),
            },
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> FarmPlugin:
    return FarmPlugin(config=config, services=services)
