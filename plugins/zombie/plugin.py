from __future__ import annotations

from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.zombie import runtime as zombie_base


ZOMBIE_HANDLER_KEY = 'plugins.zombie.runtime.try_handle'


def _looks_like_zombie(text: str) -> bool:
    raw = str(text or '').strip()
    if not raw:
        return False
    help_aliases = {'末日帮助', '基地帮助', '最后据点帮助', 'help 末日', '帮助 末日', 'help 最后据点', '帮助 最后据点'}
    command_aliases = {'末日', '基地', '我的基地', '最后据点', '基地状态'}
    passive = {'基地仓库', '末日仓库', '基地资源', '幸存者', '基地幸存者', '资源点', '资源池', '我的盟友', '盟友'}
    starts = ('探索', '搜刮', '救援', '清剿', '结盟', '解除结盟', '取消结盟')
    return (
        raw in command_aliases
        or raw in passive
        or raw.replace(' 展开', '') in help_aliases
        or raw.startswith(starts)
        or zombie_base._is_zombie_build_command(raw)  # noqa: SLF001
    )


class ZombiePlugin:
    name = 'zombie'
    priority = 41

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        zombie_base.configure_state_dir(self.services.state_dir)
        zombie_base.configure(framework=self.services.framework)

    def setup(self, services: PluginServices) -> None:
        self.services = services
        zombie_base.configure_state_dir(services.state_dir)
        zombie_base.configure(framework=services.framework)

    def on_message(self, context: PluginContext) -> PluginResult:
        legacy_context = context.to_legacy()
        text = str(context.content or '').strip()
        if not _looks_like_zombie(text):
            return PluginResult.pass_(plugin=self.name, reason='not_zombie')
        self.services.audit(
            'zombie_plugin_claimed',
            message_id=context.message_id,
            group_id=context.group_id,
            user_id=context.user_id,
            command=text[:80],
        )
        result = zombie_base.try_handle(text, legacy_context)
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
        balance = self.config.get('balance') or {}
        return {
            'name': self.name,
            'title': 'Zombie Base',
            'description': 'Last-base survival commands for status, exploration, rescue, clearing, construction, resources, and alliances.',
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
                    'key': 'balance.action_recovery_mode',
                    'type': 'select',
                    'label': 'Action recovery mode',
                    'options': ['legacy', 'relaxed', 'strict'],
                    'default': str(balance.get('action_recovery_mode') or 'legacy'),
                },
                {
                    'key': 'balance.resource_pool_mode',
                    'type': 'select',
                    'label': 'Resource pool mode',
                    'options': ['legacy', 'stable', 'scarce'],
                    'default': str(balance.get('resource_pool_mode') or 'legacy'),
                },
            ],
            'actions': [
                {'key': 'inspect_zombie_state', 'label': 'Inspect zombie state', 'danger': False},
                {'key': 'replenish_resource_pools', 'label': 'Replenish resource pools', 'danger': True},
                {'key': 'repair_zombie_state', 'label': 'Repair zombie state', 'danger': True},
            ],
            'status': {
                'handler': ZOMBIE_HANDLER_KEY,
                'state_dir': str(self.services.state_dir or ''),
                'action_recovery_mode': str(balance.get('action_recovery_mode') or 'legacy'),
                'resource_pool_mode': str(balance.get('resource_pool_mode') or 'legacy'),
            },
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> ZombiePlugin:
    return ZombiePlugin(config=config, services=services)
