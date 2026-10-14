from __future__ import annotations

import json
import re
from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from qq_agent_service.app import arsenal_catalog, arsenal_catalog_update_recording
from plugins.arsenal import runtime as ironblood_arsenal


ARSENAL_HANDLER_KEY = 'plugins.arsenal.runtime.try_handle'
ARSENAL_PRIVATE_SESSION_STEPS = {
    'arsenal_menu',
    'shop_front',
    'shop_front_series',
    'product',
    'discount',
    'custom_discount',
    'payment',
    'merit_recharge',
    'custom_merit_recharge',
    'collect_server',
    'collect_credentials',
}
ARSENAL_FREEFORM_PRIVATE_SESSION_STEPS = {
    'collect_credentials',
}


def _qqma_unread_instruction_interaction(action: Any, *, scene: str) -> bool:
    """Tag non-secret private command interactions for canonical L1 memory."""
    if str(scene or '').strip().lower() != 'private':
        return False
    action_name = str(action or '').strip().lower()
    if not action_name:
        return True
    # Credential collection can contain raw account/password text that has no
    # identifying label.  Never promote those turns into model-facing memory.
    return 'credential' not in action_name


def _strip(text: str) -> str:
    return ' '.join(str(text or '').strip().split())


def _has_arsenal_session(user_id: str, text: str) -> bool:
    if not user_id:
        return False
    try:
        session = ironblood_arsenal._session(user_id)  # noqa: SLF001
    except Exception:
        return False
    step = str((session or {}).get('step') or '')
    if step == 'qqma_chat':
        if text in {'#', '0', '88'}:
            return True
        return (
            ironblood_arsenal._active_return_session((session or {}).get('return_session')) is None  # noqa: SLF001
            and text in ironblood_arsenal.PRIVATE_MAIN_MENU_DIGITS
        )
    if step not in ARSENAL_PRIVATE_SESSION_STEPS:
        return False
    if step in ARSENAL_FREEFORM_PRIVATE_SESSION_STEPS:
        return bool(text)
    return text in {'#', '0'} or text.isdigit()


def looks_like_arsenal_command(text: str, user_id: str = '') -> bool:
    text = _strip(text).replace('＃', '#')
    if not text:
        return False
    if _has_arsenal_session(user_id, text):
        return True
    exact_commands = {
        '#', '铁血军火库', '军火库', '铁血军火库指令', '军火库指令',
        '查看商品', '军火库商品', '金币商品', '金币/金券', '我的订单', '查看我的订单',
        '订单帮助', '军火库帮助', '功勋充值',
    }
    prefixes = ('军火库订单', '确认收款', '开始处理', '完成订单', '驳回付款', '取消订单', '清除凭据', '查看订单')
    if text in exact_commands or text.startswith(prefixes):
        return True
    return bool(re.search(r'(铁血军火库|军火库|代充|充值功勋|功勋充值)', text))


class ArsenalRouteService:
    def match_explicit_product_names(self, text: str, user_id: str) -> list[dict[str, Any]]:
        return ironblood_arsenal.match_explicit_product_names(text, user_id)

    def is_passthrough_chat(self, user_id: str | None) -> bool:
        return bool(ironblood_arsenal.is_passthrough_chat(user_id))

    def private_main_menu(self, user_id: str | None) -> dict[str, Any]:
        return {
            'reply': ironblood_arsenal.private_main_menu_reply(),
            'auto_chat': ironblood_arsenal.activate_private_main_menu_chat(user_id),
        }


class ArsenalPlugin:
    name = 'arsenal'
    priority = 35

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        self.service = ArsenalRouteService()

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def on_message(self, context: PluginContext) -> PluginResult:
        legacy_context = context.to_legacy()
        text = _strip(context.content)
        if not looks_like_arsenal_command(text, context.user_id):
            return PluginResult.pass_(plugin=self.name, reason='not_arsenal')
        result = ironblood_arsenal.try_handle(context.content, legacy_context)
        if isinstance(result, dict) and result.get('handled'):
            payload = dict(result)
            payload.setdefault('arsenal_handler', 'ironblood_arsenal')
            payload['qqma_unread_instruction_interaction'] = _qqma_unread_instruction_interaction(
                payload.get('action'), scene=context.scene,
            )
            # Replies are filtered again by the canonical sensitive-text gate.
            # This lets a safe "order is processing" reply survive even when
            # the triggering user turn contained credentials and stays untagged.
            payload['qqma_unread_instruction_reply'] = str(context.scene or '').strip().lower() == 'private'
            self._audit_claim(context, text)
            return PluginResult.from_legacy(payload, plugin=self.name)
        if isinstance(result, str) and result.strip():
            self._audit_claim(context, text)
            return PluginResult.reply_(result, plugin=self.name, payload={
                'handled': True,
                'reply': result,
                'arsenal_handler': 'ironblood_arsenal',
                'qqma_unread_instruction_interaction': str(context.scene or '').strip().lower() == 'private',
                'qqma_unread_instruction_reply': str(context.scene or '').strip().lower() == 'private',
            })
        return PluginResult.pass_(plugin=self.name, reason='no_arsenal_handler_matched')

    def _audit_claim(self, context: PluginContext, text: str) -> None:
        self.services.audit(
            'arsenal_plugin_claimed',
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

    @staticmethod
    def _catalog_update_status() -> dict[str, Any]:
        runs_root = arsenal_catalog_update_recording.RUNS_ROOT
        files = sorted(
            runs_root.glob('*/recorded_products.json') if runs_root.exists() else [],
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        latest: dict[str, Any] = {}
        if files:
            try:
                value = json.loads(files[0].read_text(encoding='utf-8'))
                latest = value if isinstance(value, dict) else {}
            except Exception as exc:
                latest = {'error': exc.__class__.__name__}
        shop_front = arsenal_catalog.shop_front_config()
        applied = shop_front.get('last_recording_product_run') if isinstance(shop_front.get('last_recording_product_run'), dict) else {}
        latest_run_id = str(latest.get('run_id') or '')
        applied_run_id = str(applied.get('run_id') or '')
        return {
            'recorded_runs': len(files),
            'latest_recorded_run_id': latest_run_id,
            'latest_recorded_at': str(latest.get('updated_at') or ''),
            'latest_record_count': len(latest.get('records') or []) if isinstance(latest.get('records'), list) else 0,
            'last_applied_run_id': applied_run_id,
            'last_applied_at': str(applied.get('applied_at') or ''),
            'pending_apply': bool(latest_run_id and latest_run_id != applied_run_id),
            'last_apply_added': len(applied.get('added_skus') or []) if isinstance(applied.get('added_skus'), list) else 0,
            'last_apply_updated': len(applied.get('updated_skus') or []) if isinstance(applied.get('updated_skus'), list) else 0,
        }

    def admin_schema(self) -> dict[str, Any]:
        scope = self.config.get('scope') or {}
        catalog = self.config.get('catalog') or {}
        orders = self.config.get('orders') or {}
        return {
            'name': self.name,
            'title': 'Ironblood Arsenal',
            'description': 'Recharge, product catalog, order workflow, payment review, and arsenal-specific live maintenance.',
            'page': {
                'featured': True,
                'order': 30,
                'icon': '▦',
                'nav_label': '军火库',
                'eyebrow': 'ARSENAL COMMERCE',
                'resources': [
                    {
                        'key': 'catalog',
                        'title': '商品目录实时状态',
                        'endpoint': '/admin/api/arsenal/catalog',
                        'items_path': 'products',
                        'editable': True,
                        'identity_key': 'sku',
                        'save_endpoint': '/admin/api/arsenal/products',
                        'delete_endpoint': '/admin/api/arsenal/products/{sku}',
                        'columns': [
                            {'key': 'sku', 'label': 'SKU'},
                            {'key': 'name', 'label': '商品'},
                            {'key': 'category', 'label': '分类'},
                            {'key': 'status', 'label': '状态'},
                            {'key': 'base_price_cny', 'label': '价格'},
                        ],
                        'fields': [
                            {'key': 'sku', 'label': 'SKU', 'type': 'text', 'required': True},
                            {'key': 'name', 'label': '商品名称', 'type': 'text', 'required': True},
                            {'key': 'category', 'label': '分类', 'type': 'text', 'required': True},
                            {'key': 'status', 'label': '状态', 'type': 'select', 'options': ['available', 'hidden', 'disabled']},
                            {'key': 'base_price_cny', 'label': '人民币价格', 'type': 'number', 'min': 0},
                            {'key': 'aliases', 'label': '商品别名', 'type': 'string_list'},
                            {'key': 'image_paths', 'label': '图片路径', 'type': 'string_list'},
                        ],
                    },
                ],
            },
            'settings': [
                {'key': 'scope.enabled_groups', 'type': 'group_list', 'label': 'Enabled groups', 'default': list(scope.get('enabled_groups') or [])},
                {'key': 'scope.disabled_groups', 'type': 'group_list', 'label': 'Disabled groups', 'default': list(scope.get('disabled_groups') or [])},
                {'key': 'catalog.mode', 'type': 'select', 'label': 'Catalog mode', 'options': ['legacy', 'locked', 'custom'], 'default': str(catalog.get('mode') or 'legacy')},
                {'key': 'orders.review_mode', 'type': 'select', 'label': 'Order review mode', 'options': ['legacy', 'manual', 'strict'], 'default': str(orders.get('review_mode') or 'legacy')},
            ],
            'actions': [],
            'status': {
                'handlers': [ARSENAL_HANDLER_KEY],
                'state_dir': str(self.services.state_dir or ''),
                'economy_service': 'PluginServices.economy_service()',
                'catalog_live_update': self._catalog_update_status(),
            },
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> ArsenalPlugin:
    return ArsenalPlugin(config=config, services=services)
