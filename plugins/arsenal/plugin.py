from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from qq_agent_service.app import (
    arsenal_catalog,
    arsenal_catalog_update_recording,
    arsenal_catalog_update_runner,
    arsenal_session_lifecycle,
    qqma_recharge_tool_runtime,
    qqma_recharge_session_lifecycle,
    telegram_recharge_bot,
)
from qq_agent_service.app.qqma_recharge_action_payload import recharge_action_payload_from_request_body
from qq_agent_service.app.arsenal_launch_notice_gate import (
    handle_message as handle_arsenal_launch_notice_gate,
    start_auto_dispatch_timer as start_arsenal_launch_notice_timer,
    stop_auto_dispatch_timer as stop_arsenal_launch_notice_timer,
)
from qq_agent_service.app.time_service import beijing_iso
from plugins.arsenal import runtime as ironblood_arsenal


ARSENAL_HANDLER_KEY = 'plugins.arsenal.runtime.try_handle'
ARSENAL_EXPLICIT_PRODUCT_MATCH_OPERATION = 'arsenal.explicit_product_match.v1'
ARSENAL_QQMA_PROMPT_FRAGMENTS_OPERATION = 'arsenal.qqma_prompt_fragments.v1'
ARSENAL_PRIVATE_PASSTHROUGH_OPERATION = 'arsenal.private_passthrough_classification.v1'
ARSENAL_PRIVATE_MAIN_MENU_OPERATION = 'arsenal.private_main_menu.v1'
ARSENAL_RECORD_CATALOG_PRODUCT_OPERATION = 'arsenal.record_catalog_product.v1'
ARSENAL_ADMIN_CATALOG_OPERATION = 'arsenal.admin_catalog.v1'
ARSENAL_ADMIN_PRODUCT_DELETE_OPERATION = 'arsenal.admin_product_delete.v1'
ARSENAL_ADMIN_PRODUCT_SAVE_OPERATION = 'arsenal.admin_product_save.v1'
ARSENAL_CATALOG_ACTION_OPERATION = 'arsenal.catalog_action.v1'
ARSENAL_QQMA_RECHARGE_ACTION_OPERATION = 'arsenal.qqma_recharge_action.v1'
ARSENAL_TELEGRAM_RECHARGE_UPDATE_OPERATION = 'arsenal.telegram_recharge_update.v1'
ARSENAL_CATALOG_START_OPERATION = 'arsenal.catalog_start.v1'
ARSENAL_CATALOG_RESUME_OPERATION = 'arsenal.catalog_resume.v1'
ARSENAL_LAUNCH_NOTICE_GATE_OPERATION = 'arsenal.launch_notice_gate.v1'
ARSENAL_LIFECYCLE_START_OPERATION = 'arsenal.lifecycle_start.v1'
ARSENAL_LIFECYCLE_STOP_OPERATION = 'arsenal.lifecycle_stop.v1'
ARSENAL_LIFECYCLE_STATUS_OPERATION = 'arsenal.lifecycle_status.v1'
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
ARSENAL_PURCHASE_ACTION_PATTERN = re.compile(r'(买|购买|下单|想买|想要|我要|我想|来一|多少钱|价格|怎么弄|怎么下单|有没有)')
ARSENAL_PRODUCT_HINT_PATTERN = re.compile(r'(军火库|代充|充值|氪金|商品|礼包|战令|金币|金券|坦克|箱子|集装箱|offer|通行证|pass)')
ARSENAL_PRONOUN_PURCHASE_PATTERN = re.compile(r'(买|购买|下单|想要|想买|我要|来一).{0,6}(这个|那个|这[个款份单]?|那[个款份单]?|它|礼包|商品|坦克|箱子|战令)')
ARSENAL_GENERIC_RECHARGE_PATTERN = re.compile(r'(军火库|代充|充值|氪金|查看商品|军火库商品)')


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
    def __init__(self, services: PluginServices | None = None) -> None:
        self.services = services or PluginServices()
        self._expiry_sweep_task: asyncio.Task[None] | None = None

    def setup(self, services: PluginServices) -> None:
        self.services = services

    def _audit(self, event_type: str, **payload: Any) -> None:
        self.services.audit(event_type, **payload)

    def match_explicit_product_names(self, text: str, user_id: str) -> list[dict[str, Any]]:
        return ironblood_arsenal.match_explicit_product_names(text, user_id)

    def qqma_prompt_fragments(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        """Own commerce-intent recognition and the resulting QQMA prompt block."""
        if str(payload.get('task_type') or '').strip() == 'group_proactive_topic':
            return []
        text = str(payload.get('current_text') or '').strip()
        if not text:
            return []
        group_id = str(payload.get('group_id') or '').strip()
        requested_scene = str(payload.get('scene') or '').strip()
        scene = requested_scene if requested_scene in {'private', 'group'} else ('group' if group_id else 'private')
        user_id = str(payload.get('user_id') or '').strip()
        message_id = str(payload.get('message_id') or '').strip()
        if scene == 'private':
            matches = self.match_explicit_product_names(text, user_id)
            products = [dict(product) for product in matches if isinstance(product, dict)] if isinstance(matches, list) else []
            if products:
                names = [str(product.get('name') or '') for product in products[:8]]
                tool_script = str(Path(__file__).resolve().parents[2] / 'scripts' / 'qqma_qqa_tool.py')
                return [{
                    'slot': 'arsenal_commerce',
                    'priority': 72,
                    'lines': [
                        '【铁血军火库工具上下文】',
                        'tool_intent: explicit_arsenal_product_selection',
                        f'tool_script: {tool_script}',
                        f'recommended_command: {text}',
                        f'matched_product_names: {json.dumps(names, ensure_ascii=False)}',
                        'scene: private',
                        f'user_id: {user_id}',
                        'group_id: ',
                        f'message_id: {message_id}',
                        '规则: 当前私聊消息明确匹配到在售商品名。必须调用上述 QQA 本地工具，把当前商品原文交给军火库私聊购买状态机并拉起对应商品选择页。',
                        '调用方式: 用工具执行该脚本，stdin JSON 至少包含 content=recommended_command、scene=private、user_id、message_id；脚本 handled=true 且 reply 非空时，把脚本 reply 作为最终回复主体。',
                        '禁止: 不得调用 qqma_recharge_action；该 action 只属于已付款订单后的执行 runner。不得手写确认页、价格或口头宣称已经切换商品。',
                    ],
                }]
        if not self._has_recharge_intent(text, str(payload.get('quoted_text') or ''), payload.get('recent')):
            return []
        return [{
            'slot': 'arsenal_commerce',
            'priority': 72,
            'lines': [
                '【铁血军火库路由上下文】',
                'mode: activation_guidance',
                '规则: 当前消息只有泛代充/充值/购买意图，没有明确匹配到在售商品名。只提示用户发送“军火库”激活 QQA 标准代充流程。',
                '禁止: 不得调用 qqma_recharge_action，不得调用商品购买工具，不得让用户直接回复商品名，不得手写商品或价格。',
                '边界: 群聊只引导私聊发送“军火库”；付款、登录邮箱、密码、下单细节不得在群里收集。',
            ],
        }]

    @staticmethod
    def _has_recharge_intent(current_text: str, quoted_text: str, recent: Any) -> bool:
        if ARSENAL_GENERIC_RECHARGE_PATTERN.search(current_text):
            return True
        if ARSENAL_PURCHASE_ACTION_PATTERN.search(current_text) and ARSENAL_PRODUCT_HINT_PATTERN.search(current_text):
            return True
        context_parts = [quoted_text]
        for item in (recent if isinstance(recent, list) else [])[-4:]:
            if isinstance(item, dict):
                context_parts.append(str(item.get('text') or item.get('content') or ''))
        context = '\n'.join(part for part in context_parts if part)
        return bool(ARSENAL_PRONOUN_PURCHASE_PATTERN.search(current_text) and ARSENAL_PRODUCT_HINT_PATTERN.search(context))

    def is_passthrough_chat(self, user_id: str | None) -> bool:
        return bool(ironblood_arsenal.is_passthrough_chat(user_id))

    def private_main_menu(self, user_id: str | None) -> dict[str, Any]:
        return {
            'reply': ironblood_arsenal.private_main_menu_reply(),
            'auto_chat': ironblood_arsenal.activate_private_main_menu_chat(user_id),
        }

    def record_catalog_product(self, body: dict[str, Any]) -> dict[str, Any]:
        active_catalog_run_id = arsenal_catalog_update_runner.active_run_id()
        try:
            payload = arsenal_catalog_update_recording.bind_catalog_run(body, active_run_id=active_catalog_run_id)
            gate = (
                arsenal_catalog_update_runner.validate_recording_product_against_current_detail(active_catalog_run_id, payload)
                if active_catalog_run_id else {'ok': True}
            )
            result = gate if not gate.get('ok') or gate.get('recording_pending') else arsenal_catalog_update_recording.record_product(payload)
            result.setdefault('run_id', active_catalog_run_id)
            return arsenal_catalog_update_runner.recording_product_tool_result(result)
        except ValueError as exc:
            return arsenal_catalog_update_runner.recording_product_tool_result({
                'ok': False,
                'recorded': False,
                'status': 'invalid_recording_product',
                'reason': str(exc),
                'run_id': active_catalog_run_id,
            })

    def run_catalog_action(self, body: dict[str, Any]) -> dict[str, Any]:
        action = str(body.get('action') or '').strip()
        if not action:
            raise ValueError('missing_action')
        try:
            return arsenal_catalog_update_runner.run_catalog_action(action, body)
        except ValueError as exc:
            return {
                'ok': False,
                'status': 'invalid_catalog_action',
                'action': action,
                'reason': str(exc),
                'terminal': False,
            }

    def run_qqma_recharge_action(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        return qqma_recharge_tool_runtime.run_recharge_tool_action(action, payload)

    def handle_telegram_recharge_update(self, update: dict[str, Any], *, dry_run: bool) -> dict[str, Any]:
        return telegram_recharge_bot.handle_telegram_update(update, dry_run=dry_run)

    def start_catalog_update(self, body: dict[str, Any]) -> dict[str, Any]:
        return arsenal_catalog_update_runner.start_catalog_update_from_forced_request(
            nonce=str(body.get('nonce') or ''),
            run_id=str(body.get('run_id') or ''),
            wait_launch_seconds=int(body.get('wait_launch_seconds') or 90),
        )

    def resume_catalog_session(self, body: dict[str, Any]) -> dict[str, Any]:
        return arsenal_catalog_update_runner.resume_catalog_session(
            str(body.get('run_id') or ''),
            timeout_seconds=int(body.get('timeout_seconds') or 12),
        )

    async def _run_expiry_sweep(self) -> None:
        try:
            result = await asyncio.to_thread(arsenal_catalog.sweep_expired_products)
            self._audit('arsenal_expiry_sweep_finished', **{
                key: value for key, value in result.items()
                if key in {'changed', 'skipped', 'expired_skus', 'removed_front_product_skus', 'removed_front_series_keys'}
            })
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._audit('arsenal_expiry_sweep_failed', error=f'{exc.__class__.__name__}: {str(exc)[:240]}')

    async def _expiry_sweep_loop(self) -> None:
        interval = max(1.0, float(arsenal_catalog.AUTO_SWEEP_MIN_INTERVAL_SECONDS))
        while True:
            try:
                await asyncio.sleep(interval)
                await self._run_expiry_sweep()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._audit('arsenal_expiry_sweep_loop_failed', error=f'{exc.__class__.__name__}: {str(exc)[:240]}')

    async def start_background_workflows(self) -> dict[str, Any]:
        if self._expiry_sweep_task is None or self._expiry_sweep_task.done():
            await self._run_expiry_sweep()
            self._expiry_sweep_task = asyncio.create_task(
                self._expiry_sweep_loop(), name='arsenal-expiry-sweep'
            )
            self._audit('arsenal_expiry_sweep_started', interval_seconds=arsenal_catalog.AUTO_SWEEP_MIN_INTERVAL_SECONDS)
        arsenal_session_lifecycle.start_coordinator()
        qqma_recharge_session_lifecycle.start_coordinator()
        start_arsenal_launch_notice_timer()
        return self.lifecycle_status(ensure=False)

    async def stop_background_workflows(self) -> None:
        stop_arsenal_launch_notice_timer()
        arsenal_session_lifecycle.stop_coordinator()
        qqma_recharge_session_lifecycle.stop_coordinator()
        task = self._expiry_sweep_task
        self._expiry_sweep_task = None
        if task is not None:
            if not task.done():
                task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            self._audit('arsenal_expiry_sweep_stopped')

    def lifecycle_status(self, *, ensure: bool = False) -> dict[str, Any]:
        lifecycle_status = arsenal_session_lifecycle.coordinator_status()
        if ensure and not bool(lifecycle_status.get('alive')):
            lifecycle_status = arsenal_session_lifecycle.ensure_coordinator().get('after', lifecycle_status)
        return {
            'arsenal_session_lifecycle': lifecycle_status,
            'qqma_recharge_session_lifecycle': qqma_recharge_session_lifecycle.coordinator_status(),
        }

    def handle_launch_notice(self, body: dict[str, Any]) -> dict[str, Any]:
        return handle_arsenal_launch_notice_gate(body)

    @staticmethod
    def _normalize_admin_product(raw: dict[str, Any]) -> dict[str, Any]:
        product = dict(raw)
        sku = str(product.get('sku') or '').strip()
        name = str(product.get('name') or '').strip()
        category = str(product.get('category') or '').strip()
        if not sku or not name or not category:
            raise ValueError('sku_name_category_required')
        product['sku'] = sku
        product['name'] = name
        product['category'] = category
        product['status'] = str(product.get('status') or 'available').strip() or 'available'
        if 'base_price_cny' in product and product.get('base_price_cny') not in ('', None):
            try:
                product['base_price_cny'] = float(product.get('base_price_cny'))
            except (TypeError, ValueError) as exc:
                raise ValueError('base_price_cny_invalid') from exc
        for field in ('aliases', 'image_paths'):
            value = product.get(field)
            if isinstance(value, str):
                product[field] = [item.strip() for item in value.replace('\n', ',').split(',') if item.strip()]
            elif isinstance(value, list):
                product[field] = [str(item or '').strip() for item in value if str(item or '').strip()]
            else:
                product[field] = []
        product.setdefault('source', 'manual')
        product.setdefault('source_detail', '管理后台维护')
        product['updated_at'] = beijing_iso()
        return product

    @staticmethod
    def _shop_front_config() -> dict[str, Any]:
        data = arsenal_catalog.shop_front_config()
        return data if isinstance(data, dict) else {'version': 1, 'products': [], 'entries': []}

    def admin_catalog(self) -> dict[str, Any]:
        data = self._shop_front_config()
        rows = data.get('products') if isinstance(data.get('products'), list) else []
        products = [dict(row) for row in rows if isinstance(row, dict)]
        products.sort(key=lambda item: (str(item.get('category') or ''), str(item.get('sku') or '')))
        return {
            'categories': [{'id': key, 'label': arsenal_catalog.category_label(key)} for key in arsenal_catalog.CATEGORY_ORDER],
            'products': products,
            'shop_front': arsenal_catalog.shop_front_config(),
        }

    def save_admin_product(self, raw: dict[str, Any]) -> dict[str, Any]:
        product = self._normalize_admin_product(raw)
        data = self._shop_front_config()
        rows = data.get('products') if isinstance(data.get('products'), list) else []
        products = [dict(row) for row in rows if isinstance(row, dict)]
        replaced = False
        for idx, row in enumerate(products):
            if str(row.get('sku') or '') == product['sku']:
                products[idx] = product
                replaced = True
                break
        if not replaced:
            products.append(product)
        data['products'] = products
        arsenal_catalog._write_shop_front_payload(data)
        return {'ok': True, 'sku': product['sku'], 'replaced': replaced, 'product': product}

    def delete_admin_product(self, sku: str) -> dict[str, Any]:
        key = str(sku or '').strip()
        if not key:
            raise ValueError('sku_required')
        data = self._shop_front_config()
        rows = data.get('products') if isinstance(data.get('products'), list) else []
        before = len(rows) if isinstance(rows, list) else 0
        data['products'] = [dict(row) for row in rows if isinstance(row, dict) and str(row.get('sku') or '') != key]
        removed = before != len(data['products'])
        arsenal_catalog._write_shop_front_payload(data)
        config = self._shop_front_config()
        entries = []
        for entry in config.get('entries') if isinstance(config.get('entries'), list) else []:
            if not isinstance(entry, dict) or str(entry.get('sku') or '') == key:
                continue
            row = dict(entry)
            if isinstance(row.get('skus'), list):
                row['skus'] = [item for item in row['skus'] if str(item or '') != key]
            entries.append(row)
        config['entries'] = entries
        arsenal_catalog._write_shop_front_payload(config)
        return {'ok': True, 'sku': key, 'removed': removed}


class ArsenalPlugin:
    name = 'arsenal'
    priority = 35

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        self.service = ArsenalRouteService(self.services)

    def setup(self, services: PluginServices) -> None:
        self.services = services
        self.service.setup(services)

    async def on_async_operation(self, context: PluginContext) -> PluginResult:
        """Own awaited lifecycle operations without changing synchronous dispatch."""
        operation = str(context.extras.get('_qqa_internal_operation') or '')
        if operation not in {ARSENAL_LIFECYCLE_START_OPERATION, ARSENAL_LIFECYCLE_STOP_OPERATION}:
            return PluginResult.pass_(plugin=self.name, reason='unsupported_async_operation')
        try:
            if operation == ARSENAL_LIFECYCLE_START_OPERATION:
                result = await self.service.start_background_workflows()
                if not isinstance(result, dict):
                    raise TypeError('arsenal_lifecycle_start_result_invalid')
                decision = {'outcome': 'started', 'result': dict(result)}
            else:
                await self.service.stop_background_workflows()
                decision = {'outcome': 'stopped'}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.services.audit('arsenal_lifecycle_operation_failed', operation=operation, error_type=exc.__class__.__name__)
            decision = {'outcome': 'failed', 'error': str(exc)[:300] or exc.__class__.__name__}
        return PluginResult.reply_('', plugin=self.name, payload={
            'arsenal_operation': operation,
            'decision': decision,
        })

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_qqa_internal_operation') or '')
        payload = context.extras.get('_qqa_internal_payload')
        payload = payload if isinstance(payload, dict) else {}
        user_id = str(payload.get('user_id') or '')
        if operation == ARSENAL_LIFECYCLE_STATUS_OPERATION:
            try:
                result = self.service.lifecycle_status(ensure=payload.get('ensure') is True)
                if not isinstance(result, dict):
                    raise TypeError('arsenal_lifecycle_status_result_invalid')
            except Exception as exc:
                self.services.audit('arsenal_lifecycle_status_failed', error_type=exc.__class__.__name__)
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'failed', 'error': str(exc)[:300] or exc.__class__.__name__},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {'outcome': 'success', 'result': dict(result)},
            })
        if operation == ARSENAL_EXPLICIT_PRODUCT_MATCH_OPERATION:
            products = self.service.match_explicit_product_names(str(payload.get('text') or ''), user_id)
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {'products': [dict(product) for product in products if isinstance(product, dict)] if isinstance(products, list) else []},
            })
        if operation == ARSENAL_QQMA_PROMPT_FRAGMENTS_OPERATION:
            try:
                fragments = self.service.qqma_prompt_fragments(payload)
            except Exception as exc:
                self.services.audit('arsenal_qqma_prompt_fragments_failed', error_type=exc.__class__.__name__)
                fragments = []
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {'outcome': 'available', 'fragments': fragments if isinstance(fragments, list) else []},
            })
        if operation == ARSENAL_PRIVATE_PASSTHROUGH_OPERATION:
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {'passthrough': self.service.is_passthrough_chat(user_id)},
            })
        if operation == ARSENAL_PRIVATE_MAIN_MENU_OPERATION:
            menu = self.service.private_main_menu(user_id)
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {'menu': dict(menu) if isinstance(menu, dict) else None},
            })
        if operation == ARSENAL_RECORD_CATALOG_PRODUCT_OPERATION:
            request = payload.get('request')
            try:
                result = self.service.record_catalog_product(dict(request) if isinstance(request, dict) else {})
            except Exception as exc:
                detail = str(exc)
                self.services.audit(
                    'internal_recording_product_failed',
                    exception_type=exc.__class__.__name__,
                    error_preview=detail[:300],
                )
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {
                        'outcome': 'http_failed',
                        'status': 500,
                        'detail': detail,
                    },
                })
            if not isinstance(result, dict):
                self.services.audit('internal_recording_product_failed', exception_type='plugin_decision_invalid')
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {
                        'outcome': 'http_failed',
                        'status': 500,
                        'detail': 'arsenal_recording_product_failed',
                    },
                })
            result = dict(result)
            self.services.audit(
                'internal_recording_product_finished',
                ok=bool(result.get('ok')),
                recorded=bool(result.get('recorded')),
                run_id=str(result.get('run_id') or ''),
                source_category=str(result.get('source_category') or ''),
                reason=str(result.get('reason') or ''),
            )
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {
                    'outcome': 'http_success',
                    'status': 200,
                    'body': {'ok': bool(result.get('ok')), 'result': result},
                },
            })
        if operation == ARSENAL_ADMIN_CATALOG_OPERATION:
            try:
                result = self.service.admin_catalog()
            except Exception as exc:
                self.services.audit('arsenal_admin_catalog_failed', error_type=exc.__class__.__name__)
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {
                        'outcome': 'failed',
                        'detail': str(exc)[:300],
                        'error_type': exc.__class__.__name__,
                    },
                })
            if not isinstance(result, dict):
                self.services.audit('arsenal_admin_catalog_failed', error_type='plugin_result_invalid')
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'failed'},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {'outcome': 'success', 'result': dict(result)},
            })
        if operation == ARSENAL_ADMIN_PRODUCT_DELETE_OPERATION:
            request = payload.get('request')
            sku = request.get('sku') if isinstance(request, dict) else ''
            try:
                result = self.service.delete_admin_product(str(sku or '').strip())
            except ValueError as exc:
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'rejected', 'detail': str(exc)[:200]},
                })
            except Exception as exc:
                self.services.audit('arsenal_admin_product_delete_failed', error_type=exc.__class__.__name__)
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {
                        'outcome': 'failed',
                        'detail': str(exc)[:300],
                        'error_type': exc.__class__.__name__,
                    },
                })
            if not isinstance(result, dict):
                self.services.audit('arsenal_admin_product_delete_failed', error_type='plugin_result_invalid')
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'failed'},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {'outcome': 'success', 'result': dict(result)},
            })
        if operation == ARSENAL_ADMIN_PRODUCT_SAVE_OPERATION:
            request = payload.get('request')
            try:
                result = self.service.save_admin_product(dict(request) if isinstance(request, dict) else {})
            except ValueError as exc:
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'rejected', 'detail': str(exc)[:200]},
                })
            except Exception as exc:
                self.services.audit('arsenal_admin_product_save_failed', error_type=exc.__class__.__name__)
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {
                        'outcome': 'failed',
                        'detail': str(exc)[:300],
                        'error_type': exc.__class__.__name__,
                    },
                })
            if not isinstance(result, dict):
                self.services.audit('arsenal_admin_product_save_failed', error_type='plugin_result_invalid')
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'failed'},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {'outcome': 'success', 'result': dict(result)},
            })
        if operation == ARSENAL_CATALOG_ACTION_OPERATION:
            request = payload.get('request')
            action = str(request.get('action') or '').strip() if isinstance(request, dict) else ''
            if not action:
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'http_rejected', 'status': 400, 'detail': 'missing_action'},
                })
            try:
                result = self.service.run_catalog_action(dict(request))
            except Exception as exc:
                detail = str(exc)
                self.services.audit('internal_arsenal_catalog_action_failed', action=action, exception_type=exc.__class__.__name__, error_preview=detail[:300])
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {
                        'outcome': 'http_failed', 'status': 500, 'detail': detail,
                    },
                })
            if not isinstance(result, dict):
                self.services.audit('internal_arsenal_catalog_action_failed', action=action, exception_type='plugin_decision_invalid')
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'http_failed', 'status': 500, 'detail': 'arsenal_catalog_action_failed'},
                })
            result = dict(result)
            self.services.audit('internal_arsenal_catalog_action_finished', action=action, ok=bool(result.get('ok')), run_id=str(result.get('run_id') or ''), status=str(result.get('status') or ''), terminal=bool(result.get('terminal')))
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {'outcome': 'http_success', 'status': 200, 'body': {'ok': bool(result.get('ok')), 'result': result}},
            })
        if operation == ARSENAL_QQMA_RECHARGE_ACTION_OPERATION:
            request = payload.get('request')
            if not isinstance(request, dict):
                return PluginResult.pass_(plugin=self.name, reason='qqma_recharge_action_request_invalid')
            action = str(request.get('action') or '').strip()
            if not action:
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'http_rejected', 'status': 400, 'detail': 'missing_action'},
                })
            try:
                action_payload = recharge_action_payload_from_request_body(request)
            except ValueError as exc:
                detail = str(exc).strip() or 'invalid_recharge_action'
                self.services.audit('internal_qqma_recharge_action_rejected', action=action, reason_code='invalid_public_action', body_keys=sorted(str(key) for key in request))
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'http_success', 'status': 200, 'body': {'ok': False, 'result': {
                        'ok': False, 'status': 'invalid_recharge_action', 'action': action, 'reason': detail,
                        'terminal': False, 'executed': False,
                        'recovery_hint': 'No action was executed. Correct the public action fields using the shared tool schema. Use waiting with current page_type and reason if a fresh frame is needed, then continue in this turn; rejection is not task termination.',
                    }}},
                })
            self.services.audit('internal_qqma_recharge_action_ingress', action=action, body_keys=sorted(str(key) for key in request), has_payload=isinstance(request.get('payload'), dict), payload_keys=sorted(str(key) for key in (request.get('payload') or {}).keys()) if isinstance(request.get('payload'), dict) else [], has_input=isinstance(request.get('input'), dict), input_keys=sorted(str(key) for key in (request.get('input') or {}).keys()) if isinstance(request.get('input'), dict) else [], has_arguments=isinstance(request.get('arguments'), dict), arguments_keys=sorted(str(key) for key in (request.get('arguments') or {}).keys()) if isinstance(request.get('arguments'), dict) else [], normalized_payload_keys=sorted(str(key) for key in action_payload))
            try:
                result = self.service.run_qqma_recharge_action(action, action_payload)
            except Exception as exc:
                detail = str(exc).strip() or exc.__class__.__name__
                self.services.audit('internal_qqma_recharge_action_failed', action=action, exception_type=exc.__class__.__name__, error_preview=detail[:300])
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'http_failed', 'status': 500, 'detail': detail},
                })
            if not isinstance(result, dict):
                self.services.audit('internal_qqma_recharge_action_failed', action=action, exception_type='plugin_decision_invalid', error_preview='qqma_recharge_action_failed')
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'http_failed', 'status': 500, 'detail': 'qqma_recharge_action_failed'},
                })
            result = dict(result)
            self.services.audit('internal_qqma_recharge_action_finished', action=action, status=str(result.get('status') or ''), terminal=bool(result.get('terminal')), ok=bool(result.get('ok')))
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {'outcome': 'http_success', 'status': 200, 'body': {'ok': True, 'result': result}},
            })
        if operation == ARSENAL_TELEGRAM_RECHARGE_UPDATE_OPERATION:
            update = payload.get('update')
            try:
                result = self.service.handle_telegram_recharge_update(dict(update) if isinstance(update, dict) else {}, dry_run=payload.get('dry_run') is True)
                if not isinstance(result, dict):
                    raise TypeError('telegram_recharge_update_result_invalid')
            except Exception as exc:
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'failed', 'detail': str(exc)[:300] or exc.__class__.__name__, 'error_type': exc.__class__.__name__},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {'outcome': 'success', 'result': dict(result)},
            })
        if operation == ARSENAL_CATALOG_START_OPERATION:
            request = payload.get('request')
            try:
                result = self.service.start_catalog_update(dict(request) if isinstance(request, dict) else {})
            except ValueError as exc:
                detail = str(exc).strip() or 'invalid_catalog_start'
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'http_rejected', 'status': 400, 'detail': detail},
                })
            except Exception as exc:
                detail = str(exc).strip() or exc.__class__.__name__
                self.services.audit('internal_arsenal_catalog_start_failed', exception_type=exc.__class__.__name__, error_preview=detail[:300])
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'http_failed', 'status': 500, 'detail': detail},
                })
            if not isinstance(result, dict):
                self.services.audit('internal_arsenal_catalog_start_failed', exception_type='plugin_decision_invalid')
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'http_failed', 'status': 500, 'detail': 'arsenal_catalog_start_failed'},
                })
            result = dict(result)
            self.services.audit('internal_arsenal_catalog_start_finished', started=bool(result.get('started')), run_id=str(result.get('run_id') or ''), reason=str(result.get('reason') or ''))
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {'outcome': 'http_success', 'status': 200, 'body': {'ok': bool(result.get('started')), 'result': result}},
            })
        if operation == ARSENAL_CATALOG_RESUME_OPERATION:
            request = payload.get('request')
            try:
                result = self.service.resume_catalog_session(dict(request) if isinstance(request, dict) else {})
            except ValueError as exc:
                detail = str(exc).strip() or 'invalid_catalog_resume'
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'http_rejected', 'status': 400, 'detail': detail},
                })
            except Exception as exc:
                detail = str(exc).strip() or exc.__class__.__name__
                self.services.audit('internal_arsenal_catalog_resume_failed', exception_type=exc.__class__.__name__, error_preview=detail[:300])
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'http_failed', 'status': 500, 'detail': detail},
                })
            if not isinstance(result, dict):
                self.services.audit('internal_arsenal_catalog_resume_failed', exception_type='plugin_decision_invalid')
                return PluginResult.reply_('', plugin=self.name, payload={
                    'arsenal_operation': operation,
                    'decision': {'outcome': 'http_failed', 'status': 500, 'detail': 'arsenal_catalog_resume_failed'},
                })
            result = dict(result)
            self.services.audit('internal_arsenal_catalog_resume_finished', submitted=bool(result.get('submitted')), run_id=str(result.get('run_id') or ''), reason=str(result.get('reason') or ''))
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {'outcome': 'http_success', 'status': 200, 'body': {'ok': bool(result.get('submitted')), 'result': result}},
            })
        if operation == ARSENAL_LAUNCH_NOTICE_GATE_OPERATION:
            event = payload.get('event')
            result = self.service.handle_launch_notice(dict(event) if isinstance(event, dict) else {})
            if not isinstance(result, dict):
                return PluginResult.pass_(plugin=self.name, reason='launch_notice_result_invalid')
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {'gate_result': dict(result)},
            })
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
        # The application lifecycle awaits the service shutdown so cancellation
        # is complete before process teardown.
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
