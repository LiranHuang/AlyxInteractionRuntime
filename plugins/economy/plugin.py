from __future__ import annotations

from typing import Any, Callable

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from qq_agent_service.skills import item_usage, merit_system


MERIT_HANDLER_KEY = 'qq_agent_service.skills.merit_system.try_handle'
ITEM_USAGE_HANDLER_KEY = 'qq_agent_service.skills.item_usage.try_handle'
ECONOMY_HANDLER_KEYS = (MERIT_HANDLER_KEY, ITEM_USAGE_HANDLER_KEY)

Handler = Callable[[str, dict[str, Any] | None], Any]


def _strip(text: str) -> str:
    return ' '.join(str(text or '').strip().split())


def _looks_like_merit_or_asset(text: str) -> bool:
    if not text:
        return False
    exact_commands = {
        '我的资产', '查看我的资产', '我的功勋', '查看我的功勋', '功勋账单', '我的功勋流水', '我的仓库',
        '猫猫士多店', '猫娘道具', '猫娘道具商店', '投喂道具商店', '士多店',
        '我的资产明细', '资产明细', '我的收支明细', '收支明细', '个人资产收支', '资产收支明细', '资产流水', '我的资产流水',
        '查看军团基金流水', '军团基金流水', '查看军团基金每月流水', '军团基金每月流水', '军团基金收支', '查看军团基金收支',
        '军团基金支出', '查看军团基金支出', '基金支出', '查看基金支出', '军团基金收入', '查看军团基金收入', '基金收入', '查看基金收入',
        '查看军团基金', '军团基金', '查看分团账户', '分团账户', '查看军团经济', '军团经济',
        '查看功勋排行榜', '发放本周干部工资',
    }
    prefixes = ('购买道具', '购买', '买', '出售', '卖', '扣除功勋')
    return text in exact_commands or text.startswith(prefixes)


def _looks_like_item_usage(text: str, context: dict[str, Any]) -> bool:
    if not text:
        return False
    try:
        return item_usage._item_request(text) is not None  # noqa: SLF001
    except Exception:
        return False


def _run_handler(name: str, handler: Handler, text: str, legacy_context: dict[str, Any]) -> PluginResult | None:
    result = handler(text, legacy_context)
    if isinstance(result, dict) and result.get('handled'):
        payload = dict(result)
        payload.setdefault('economy_handler', name)
        return PluginResult.from_legacy(payload, plugin='economy')
    if isinstance(result, str) and result.strip():
        return PluginResult.reply_(result, plugin='economy', payload={'handled': True, 'reply': result, 'economy_handler': name})
    return None


class EconomyPlugin:
    name = 'economy'
    priority = 34

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        # Instantiate the facade once so dependent plugins can rely on the same
        # service boundary when they receive PluginServices from QQA Core.
        self.services.economy_service()

    def setup(self, services: PluginServices) -> None:
        self.services = services
        self.services.economy_service()

    def on_message(self, context: PluginContext) -> PluginResult:
        legacy_context = context.to_legacy()
        text = _strip(context.content)
        if not text:
            return PluginResult.pass_(plugin=self.name, reason='empty')

        candidates: list[tuple[str, Handler]] = []
        if _looks_like_item_usage(text, legacy_context):
            candidates.append(('item_usage', item_usage.try_handle))
        if _looks_like_merit_or_asset(text):
            candidates.append(('merit_system', merit_system.try_handle))

        if not candidates:
            return PluginResult.pass_(plugin=self.name, reason='not_economy')

        seen: set[str] = set()
        for name, handler in candidates:
            if name in seen:
                continue
            seen.add(name)
            result = _run_handler(name, handler, text, legacy_context)
            if result is not None:
                self._audit_claim(name, context, text)
                return result
        return PluginResult.pass_(plugin=self.name, reason='no_economy_handler_matched')

    def _audit_claim(self, handler_name: str, context: PluginContext, text: str) -> None:
        self.services.audit(
            'economy_plugin_claimed',
            handler=handler_name,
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
        return None

    def admin_schema(self) -> dict[str, Any]:
        scope = self.config.get('scope') or {}
        wallet = self.config.get('wallet') or {}
        catalog = self.config.get('catalog') or {}
        return {
            'name': self.name,
            'title': 'Economy',
            'description': 'Merit wallets, user assets, store purchases, item usage, and canonical economy service controls.',
            'settings': [
                {'key': 'scope.enabled_groups', 'type': 'group_list', 'label': 'Enabled groups', 'default': list(scope.get('enabled_groups') or [])},
                {'key': 'scope.disabled_groups', 'type': 'group_list', 'label': 'Disabled groups', 'default': list(scope.get('disabled_groups') or [])},
                {'key': 'wallet.ledger_mode', 'type': 'select', 'label': 'Ledger mode', 'options': ['legacy', 'strict'], 'default': str(wallet.get('ledger_mode') or 'legacy')},
                {'key': 'catalog.purchase_mode', 'type': 'select', 'label': 'Purchase mode', 'options': ['legacy', 'locked', 'custom'], 'default': str(catalog.get('purchase_mode') or 'legacy')},
            ],
            'actions': [
                {'key': 'inspect_wallet', 'label': 'Inspect wallet', 'danger': False},
                {'key': 'inspect_assets', 'label': 'Inspect assets', 'danger': False},
                {'key': 'inspect_ledger', 'label': 'Inspect ledger', 'danger': False},
                {'key': 'repair_asset_state', 'label': 'Repair asset state', 'danger': True},
                {'key': 'apply_catalog_update', 'label': 'Apply catalog update', 'danger': True},
            ],
            'status': {
                'handlers': list(ECONOMY_HANDLER_KEYS),
                'state_dir': str(self.services.state_dir or ''),
                'economy_service': 'qqa_plugin_sdk.EconomyService',
            },
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> EconomyPlugin:
    return EconomyPlugin(config=config, services=services)
