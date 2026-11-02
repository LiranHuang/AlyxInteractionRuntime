from __future__ import annotations

import json
from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.niuniu import runtime as niuniu_duel


NIUNIU_HANDLER_KEY = 'plugins.niuniu.runtime.try_handle'
NIUNIU_INJECTION_COMMAND_CLASSIFICATION_OPERATION = 'niuniu.injection_command_classification.v1'
_DEFAULT_ITEM_PRICES = dict(niuniu_duel.SHOP_ITEM_PRICES)
_DEFAULT_BALANCE = {
    'user_cooldown_seconds': int(niuniu_duel.NIUNIU_USER_COOLDOWN_SECONDS),
    'base_win_rate': float(niuniu_duel.DUEL_BASE_WIN_RATE),
    'advantage_rate_per_length': float(niuniu_duel.DUEL_ADVANTAGE_RATE_PER_LENGTH),
    'advantage_cap': float(niuniu_duel.DUEL_ADVANTAGE_CAP),
}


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
        self._apply_runtime_config()

    def setup(self, services: PluginServices) -> None:
        self.services = services
        niuniu_duel.configure_state_dir(services.state_dir)
        self._apply_runtime_config()

    def _apply_runtime_config(self) -> None:
        economy = self.config.get('economy') if isinstance(self.config.get('economy'), dict) else {}
        prices = economy.get('item_prices') if isinstance(economy.get('item_prices'), dict) else {}
        niuniu_duel.SHOP_ITEM_PRICES.clear()
        for key, default in _DEFAULT_ITEM_PRICES.items():
            try:
                value = int(prices.get(key, default))
            except (TypeError, ValueError):
                value = default
            niuniu_duel.SHOP_ITEM_PRICES[key] = max(0, value)
        balance = self.config.get('balance') if isinstance(self.config.get('balance'), dict) else {}
        for config_key, runtime_key in (
            ('user_cooldown_seconds', 'NIUNIU_USER_COOLDOWN_SECONDS'),
            ('base_win_rate', 'DUEL_BASE_WIN_RATE'),
            ('advantage_rate_per_length', 'DUEL_ADVANTAGE_RATE_PER_LENGTH'),
            ('advantage_cap', 'DUEL_ADVANTAGE_CAP'),
        ):
            default = _DEFAULT_BALANCE[config_key]
            try:
                value = float(balance.get(config_key, default))
            except (TypeError, ValueError):
                value = default
            bounds = {
                'user_cooldown_seconds': (0.0, 60.0),
                'base_win_rate': (1.0, 99.0),
                'advantage_rate_per_length': (0.0, 5.0),
                'advantage_cap': (0.0, 49.0),
            }[config_key]
            value = max(bounds[0], min(bounds[1], value))
            setattr(niuniu_duel, runtime_key, int(value) if config_key == 'user_cooldown_seconds' else value)

    @staticmethod
    def _state_health() -> dict[str, Any]:
        try:
            data = json.loads(niuniu_duel.STATE_PATH.read_text(encoding='utf-8')) if niuniu_duel.STATE_PATH.exists() else {}
            groups = data.get('groups') if isinstance(data, dict) and isinstance(data.get('groups'), dict) else {}
            users = sum(len(group.get('users') or {}) for group in groups.values() if isinstance(group, dict) and isinstance(group.get('users'), dict))
            return {'state_health': 'ok', 'groups': len(groups), 'players': users}
        except Exception as exc:
            return {'state_health': exc.__class__.__name__, 'groups': 0, 'players': 0}

    def on_message(self, context: PluginContext) -> PluginResult:
        extras = context.extras if isinstance(context.extras, dict) else {}
        operation = str(extras.get('_alyx_internal_operation') or '').strip()
        payload = extras.get('_alyx_internal_payload') if isinstance(extras.get('_alyx_internal_payload'), dict) else {}
        if operation == NIUNIU_INJECTION_COMMAND_CLASSIFICATION_OPERATION:
            text = str(payload.get('text') or '')
            legacy_context = payload.get('context') if isinstance(payload.get('context'), dict) else {}
            try:
                is_injection_command = self.is_injection_command_text(text, dict(legacy_context))
            except Exception as exc:
                self.services.audit('niuniu_injection_command_classification_failed', error_type=exc.__class__.__name__)
                return PluginResult.reply_('', plugin=self.name, payload={
                    'niuniu_operation': operation,
                    'decision': {},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'niuniu_operation': operation,
                'decision': {'is_injection_command': is_injection_command is True},
            })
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

    def is_injection_command_text(self, text: str, context: dict[str, Any] | None = None) -> bool:
        return niuniu_duel.is_injection_command_text(text, context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        return PluginResult.pass_(plugin=self.name)

    def on_tick(self) -> None:
        return None

    def shutdown(self) -> None:
        return None

    @staticmethod
    def _balance_analysis(rounds: int) -> dict[str, Any]:
        count = max(100, min(1_000_000, int(rounds or 10_000)))
        gaps = (-100, -50, -20, -10, -5, 0, 5, 10, 20, 50, 100)
        rows = []
        for gap in gaps:
            win_rate = float(niuniu_duel._koishi_duel_win_probability(100 + gap, 100))  # noqa: SLF001
            rows.append({
                'length_gap': gap,
                'win_rate_percent': round(win_rate, 3),
                'expected_wins': round(count * win_rate / 100, 1),
                'expected_losses': round(count * (100 - win_rate) / 100, 1),
            })
        return {
            'rounds_per_scenario': count,
            'base_win_rate': float(niuniu_duel.DUEL_BASE_WIN_RATE),
            'close_diff_max': int(niuniu_duel.DUEL_CLOSE_DIFF_MAX),
            'advantage_rate_per_length': float(niuniu_duel.DUEL_ADVANTAGE_RATE_PER_LENGTH),
            'advantage_cap': float(niuniu_duel.DUEL_ADVANTAGE_CAP),
            'item_prices': dict(niuniu_duel.SHOP_ITEM_PRICES),
            'scenarios': rows,
        }

    def admin_schema(self) -> dict[str, Any]:
        scope = self.config.get('scope') or {}
        return {
            'name': self.name,
            'title': 'Niuniu Duel',
            'description': 'Niuniu duel commands, profile, rankings, items, bounties, reset flow, and game-balance controls.',
            'page': {
                'featured': True,
                'order': 20,
                'icon': '◇',
                'nav_label': '牛牛决斗',
                'eyebrow': 'NIUNIU BALANCE LAB',
            },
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
                {'key': 'economy.item_prices.viagra', 'type': 'number', 'label': '伟哥价格', 'section': '道具价格', 'min': 0, 'default': int(niuniu_duel.SHOP_ITEM_PRICES['viagra'])},
                {'key': 'economy.item_prices.guard', 'type': 'number', 'label': '守护价格', 'section': '道具价格', 'min': 0, 'default': int(niuniu_duel.SHOP_ITEM_PRICES['guard'])},
                {'key': 'economy.item_prices.steal', 'type': 'number', 'label': '偷取价格', 'section': '道具价格', 'min': 0, 'default': int(niuniu_duel.SHOP_ITEM_PRICES['steal'])},
                {'key': 'economy.item_prices.lock', 'type': 'number', 'label': '锁牛价格', 'section': '道具价格', 'min': 0, 'default': int(niuniu_duel.SHOP_ITEM_PRICES['lock'])},
                {'key': 'economy.item_prices.reflect', 'type': 'number', 'label': '反射价格', 'section': '道具价格', 'min': 0, 'default': int(niuniu_duel.SHOP_ITEM_PRICES['reflect'])},
                {'key': 'balance.user_cooldown_seconds', 'type': 'number', 'label': '用户冷却秒数', 'section': '胜负与节奏', 'min': 0, 'max': 60, 'default': int(niuniu_duel.NIUNIU_USER_COOLDOWN_SECONDS)},
                {'key': 'balance.base_win_rate', 'type': 'number', 'label': '基础胜率', 'section': '胜负与节奏', 'min': 1, 'max': 99, 'default': float(niuniu_duel.DUEL_BASE_WIN_RATE)},
                {'key': 'balance.advantage_rate_per_length', 'type': 'number', 'label': '每长度优势率', 'section': '胜负与节奏', 'min': 0, 'max': 5, 'default': float(niuniu_duel.DUEL_ADVANTAGE_RATE_PER_LENGTH)},
                {'key': 'balance.advantage_cap', 'type': 'number', 'label': '优势率上限', 'section': '胜负与节奏', 'min': 0, 'max': 49, 'default': float(niuniu_duel.DUEL_ADVANTAGE_CAP)},
            ],
            'actions': [
                {'key': 'inspect_niuniu_state', 'label': '检查牛牛状态', 'danger': False},
                {
                    'key': 'simulate_balance',
                    'label': '运行经济/胜率模拟',
                    'danger': False,
                    'fields': [
                        {'key': 'rounds', 'type': 'number', 'label': '每场景模拟局数', 'min': 100, 'max': 1000000, 'default': 10000, 'required': True},
                    ],
                },
            ],
            'status': {
                'handler': NIUNIU_HANDLER_KEY,
                'state_dir': str(self.services.state_dir or ''),
                'cooldown_seconds': int(niuniu_duel.NIUNIU_USER_COOLDOWN_SECONDS),
                'base_win_rate': float(niuniu_duel.DUEL_BASE_WIN_RATE),
                **self._state_health(),
            },
        }

    def admin_action(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if action == 'inspect_niuniu_state':
            return self._state_health()
        if action == 'simulate_balance':
            return self._balance_analysis(int((params or {}).get('rounds') or 10000))
        raise ValueError('unknown_action')


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> NiuniuPlugin:
    return NiuniuPlugin(config=config, services=services)
