from __future__ import annotations

import asyncio
import copy
import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.arsenal import qqma_output
from plugins.arsenal import (
    arsenal_catalog,
    arsenal_catalog_update_recording,
    arsenal_catalog_update_runner,
    maintenance as arsenal_maintenance,
    arsenal_session_lifecycle,
    qqma_recharge_dispatcher,
    qqma_recharge_tool_runtime,
    qqma_recharge_session_lifecycle,
)
from plugins.arsenal import telegram_recharge_bot
from plugins.arsenal.recharge_action_payload import recharge_action_payload_from_request_body
from plugins.arsenal.qqma_recharge_main_control_rules import qqma_main_control_system_prompt
from plugins.arsenal.launch_notice_gate import (
    handle_message as handle_arsenal_launch_notice_gate,
    start_auto_dispatch_timer as start_arsenal_launch_notice_timer,
    stop_auto_dispatch_timer as stop_arsenal_launch_notice_timer,
)
from alyx_interaction_runtime.app.time_service import beijing_iso
from plugins.arsenal import runtime as ironblood_arsenal


ARSENAL_HANDLER_KEY = 'plugins.arsenal.runtime.try_handle'
ARSENAL_EXPLICIT_PRODUCT_MATCH_OPERATION = 'arsenal.explicit_product_match.v1'
ARSENAL_QQMA_PROMPT_FRAGMENTS_OPERATION = 'arsenal.qqma_prompt_fragments.v1'
ARSENAL_QQMA_EXECUTION_PROFILE_OPERATION = 'arsenal.qqma_execution_profile.v1'
ARSENAL_QQMA_OUTPUT_POSTPROCESS_OPERATION = 'arsenal.qqma_output_postprocess.v1'
ARSENAL_PRIVATE_ENTRY_TERMINAL_OPERATION = 'arsenal.private_entry_terminal.v1'
ARSENAL_RECORD_CATALOG_PRODUCT_OPERATION = 'arsenal.record_catalog_product.v1'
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
PRIVATE_MAIN_MENU_PROACTIVE_QQMA_CONTENT_MAX_CHARS = 1800
PRIVATE_MAIN_MENU_PROACTIVE_QQMA_PENDING_TTL_SECONDS = 5 * 60
_PRIVATE_MENU_PROACTIVE_QQMA_PENDING: dict[str, tuple[float, dict[str, Any]]] = {}
_PRIVATE_MENU_PROACTIVE_QQMA_LOCK = threading.Lock()


def _private_main_menu_proactive_qqma_content(originating_user_text: str) -> str:
    """Return Arsenal-owned QQMA follow-up policy after its private menu opens."""
    user_text = str(originating_user_text or '').strip() or '（空）'
    return (
        '[AIR主动对话提醒] 刚刚 AIR 已向当前私聊用户发送 Alyx 私聊主菜单，并已自动进入 Alyx聊天与养成模式。'
        '用户刚刚发送的私聊原文如下，请结合这句话自然回应，不要复述主菜单，不要编造用户没有说过的话。'
        f'\n用户私聊原文：{user_text}\n'
        '请以 Alyx 的身份主动发起一句简短自然的开场。'
        '可以提醒用户：可以直接和你聊天，也可以发送 1-13 使用主菜单服务；进入子菜单后发送 0 返回上一菜单。'
        '泛代充意图只提示用户发送“军火库”激活 AIR 本地代充流程。若当前消息明确包含在售商品完整名称，则必须交给 AIR 军火库私聊商品购买流程拉起选择页；不得调用 qqma_recharge_action，也不得口头代为切换商品。'
    )[:PRIVATE_MAIN_MENU_PROACTIVE_QQMA_CONTENT_MAX_CHARS]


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
    def __init__(self, services: PluginServices | None = None, maintenance_config: dict[str, Any] | None = None) -> None:
        self.services = services or PluginServices()
        self.maintenance_config = dict(maintenance_config or {})
        self._expiry_sweep_task: asyncio.Task[None] | None = None
        self._maintenance_task: asyncio.Task[None] | None = None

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
                tool_script = str(Path(__file__).resolve().parents[2] / 'scripts' / 'qqma_alyx_tool.py')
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
                        '规则: 当前私聊消息明确匹配到在售商品名。必须调用上述 AIR 本地工具，把当前商品原文交给军火库私聊购买状态机并拉起对应商品选择页。',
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
                '规则: 当前消息只有泛代充/充值/购买意图，没有明确匹配到在售商品名。只提示用户发送“军火库”激活 AIR 标准代充流程。',
                '禁止: 不得调用 qqma_recharge_action，不得调用商品购买工具，不得让用户直接回复商品名，不得手写商品或价格。',
                '边界: 群聊只引导私聊发送“军火库”；付款、登录邮箱、密码、下单细节不得在群里收集。',
            ],
        }]

    @staticmethod
    def qqma_execution_profile(payload: dict[str, Any]) -> dict[str, Any] | None:
        """Own model-turn mechanics for Arsenal's isolated tool workflows."""
        task_type = str(payload.get('task_type') or '').strip()
        if task_type == 'qqma_recharge_dispatch':
            mode = str(payload.get('recharge_prompt_mode') or '').strip()
            prompt = qqma_main_control_system_prompt() if mode == 'qqma_main_control_runner_vision_v1' else (
                'Recharge tool-loop only: no chat JSON, no command_path. '
                'Runner local OCR/vision owns the normal purchase flow. '
                'Monitor runner_event/intervention_report from order start; use recharge tools only when status=needs_qqma_intervention. '
                'When a terminal report exists, output exactly NO_REPLY.'
            )
            return {
                'session_lane': 'recharge',
                'agent_id': 'qqmanageragent',
                'message_mode': 'current_user_message',
                'force_direct_image': True,
                'delivery_policy': {'suppress_final_output': True},
                'extra_system_prompt': prompt,
                'allow_group_model_override': False,
            }
        if task_type != 'arsenal_catalog_update_dispatch':
            return None
        shop_category_contract = 'Arsenal action contract: every arsenal_catalog_action variant requires a non-empty reason explaining current screenshot evidence. Follow each tool variant schema for its fields; coordinate_click is for non-product controls including the model-selected rail, open_product_detail is the only shop product-card action, and neither declares an inventory. scroll_store preserves the model-selected nonzero integer wheel_delta within [-1800,1800]. page_type is the actual QQMA page class classified from the newest image; waiting_for_judgment is backend-only and must not be sent. Backend binds the latest capture/grid, maintains its private ledger and owns canonical scan order.'
        return {
            'session_lane': 'arsenal_catalog_update',
            'agent_id': 'qqmanageragent',
            'message_mode': 'current_user_message',
            'force_direct_image': True,
            'image_source_role': 'grid_cell_selection',
            'source_facts_mode': 'selected_image_facts',
            'delivery_policy': {
                'suppress_terminal_failure_notice': True,
                'suppress_typing_status': True,
            },
            'allow_group_model_override': False,
            'extra_system_prompt': (
                'Arsenal catalog update loop only. The single attached newest same-frame grid image is the only visual input: read visible product text, quantities, page state, and coordinates from it. Call tools directly. '
                'Allowed tool: arsenal_catalog_action. recording_product is an action inside that tool, never a top-level tool. '
                'Follow the task/tool-result Click recovery contract: a missed click or nonterminal backend rejection does not end the task; try a different safe strategy in this same turn. '
                'Use arsenal_catalog_action for coordinate_click, open_product_detail, scroll_store, category_complete, category_unavailable, recording_product, waiting, logout_account, and abort_scan; movement actions expose no routing or frame fields, and all calls remain inside this one continuous turn. Tool-result text intentionally omits page_type: classify only the attached newest image; waiting observes loading/blank transitions or refreshes a frame required by rejection recovery, without clicking. '
                'On each shop frame inspect every USD card. Skip catalog-known or already recorded products; open unknown products with open_product_detail and record their details. Its schema owns same-card title, price and coordinate binding, including clipped cards. The backend independently maintains and audits its private OCR ledger from screenshots. QQMA never submits an inventory or waits for ledger registration before scrolling. coordinate_click cannot open products. Family facts remain inside recording_product; follow its recording schema for family collection. On the last visible paged member set family_collection_complete=true, then after recorded=true close X directly; never navigate back to the first member as proof. Closing X and clicking family controls use the same ordinary coordinate_click fields, never product facts or family direction. '
                'For catalog-listed products already represented in canonical scan state, the backend skips opening detail, except 当红爆款的优选礼包、独家特供、必备礼包：these three require an actual detail open and recording on every run. '
                'Every action reason must state the visible evidence and intended outcome. Follow the tool schema grid_cell grounding contract for each current-frame control; it is the sole coordinate-reading rule. A reason is not a substitute for recording_product. '
                f'{shop_category_contract} '
                'Follow the task-provided target category order starting with 活动优惠, but a pending target is not proof that its rail exists. Confirm the orange-selected rail icon and central category title using icon semantics. If dynamic 活动优惠 has no parachute-box icon and another central title is visible, use category_unavailable with both same-frame facts; never click or bind a substitute category. Otherwise scan forward with wheel_delta=-1800 after checking current USD cards. Use small negative steps to reveal clipped prices or small positive steps (e.g. +240) to recover titles clipped above, then re-read that frame. Reverse recovery remains available while the ledger is unresolved. A newly visible bottom heading outside this category is its boundary; product-card titles never count. Follow category_complete schema for actual boundary evidence; after reverse recovery resume forward scanning. Required products recorded or an empty ledger does not establish an end, and a clipped last card means further scanning is needed. After category_complete succeeds, the very next action must click the next canonical category rail shown by next_target_category; do not scroll, open products, wait, or inspect an unrelated section first. '
                'Record pre-shop USD popup details before closing; follow the task popup refusal contract. After all target categories are complete, return using coordinate_click on the newest-frame visible exit control; only call logout_account after garage/login is visible. '
                'Use the scan contract only; enumerate visible catalog items, not single-product order search.'
            ),
        }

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

    def private_main_menu(self, user_id: str | None, originating_user_text: str = '') -> dict[str, Any]:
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

    def postprocess_qqma_output(self, state: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        """Apply Arsenal-only QQMA output handling through AIR's neutral stage."""
        next_state = copy.deepcopy(state)
        task_type = str(context.get('task_type') or '').strip()
        output_is_interim = context.get('output_is_interim') is True
        if task_type == 'qqma_recharge_dispatch' and not output_is_interim:
            route = context.get('route') if isinstance(context.get('route'), dict) else {}
            turn_context = context.get('turn_context') if isinstance(context.get('turn_context'), dict) else {}
            result = qqma_output.handle_recharge_action_output(
                str(context.get('raw_output_text') or next_state.get('reply') or ''),
                route=route,
                turn_context=turn_context,
            )
            if result.get('handled') is True:
                next_state['reply'] = ''
                next_state['metadata']['air_output_disposition'] = 'handled'
                next_state['audit_events'].append({
                    'event_type': 'arsenal_qqma_recharge_output_handled',
                    'payload': {
                        'action': str(result.get('action') or ''),
                        'terminal': bool(result.get('terminal', False)),
                        'submitted_followup': bool(result.get('submitted_followup', False)),
                        'reason': str(result.get('reason') or ''),
                    },
                })
            return next_state
        if task_type != 'arsenal_catalog_update_dispatch' or output_is_interim:
            return next_state
        turn_context = context.get('turn_context') if isinstance(context.get('turn_context'), dict) else {}
        correlation = turn_context.get('model_final_correlation') if isinstance(turn_context.get('model_final_correlation'), dict) else {}
        source_run_id = str(correlation.get('source_run_id') or '').strip()
        model_output_id = str(correlation.get('task_id') or '').strip()
        if source_run_id and model_output_id:
            try:
                arsenal_session_lifecycle.mark_model_final_observed(
                    source_run_id,
                    model_output_id=model_output_id,
                )
                arsenal_session_lifecycle.notify_coordinator()
            except Exception as exc:
                self.services.audit(
                    'arsenal_session_lifecycle_model_final_failed',
                    run_id=source_run_id,
                    output_id=model_output_id,
                    error_type=exc.__class__.__name__,
                )
        else:
            self.services.audit(
                'arsenal_session_lifecycle_model_final_missing_correlation',
                source_run_id=source_run_id,
                output_id=model_output_id,
            )
        next_state['reply'] = ''
        next_state['metadata']['air_output_disposition'] = 'handled'
        next_state['audit_events'].append({
            'event_type': 'arsenal_catalog_update_terminal_observed',
            'payload': {
                'run_id': source_run_id,
                'output_id': model_output_id,
            },
        })
        return next_state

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

    async def _run_maintenance(self) -> None:
        try:
            await asyncio.to_thread(arsenal_maintenance.run_once, audit=self._audit)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._audit('arsenal_maintenance_failed', error=f'{exc.__class__.__name__}: {str(exc)[:240]}')

    async def _maintenance_loop(self) -> None:
        interval = max(1.0, float(self.maintenance_config.get('poll_seconds') or 15))
        while True:
            try:
                await asyncio.sleep(interval)
                await self._run_maintenance()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._audit('arsenal_maintenance_loop_failed', error=f'{exc.__class__.__name__}: {str(exc)[:240]}')

    async def start_background_workflows(self) -> dict[str, Any]:
        if self._expiry_sweep_task is None or self._expiry_sweep_task.done():
            await self._run_expiry_sweep()
            self._expiry_sweep_task = asyncio.create_task(
                self._expiry_sweep_loop(), name='arsenal-expiry-sweep'
            )
            self._audit('arsenal_expiry_sweep_started', interval_seconds=arsenal_catalog.AUTO_SWEEP_MIN_INTERVAL_SECONDS)
        if self._maintenance_task is None or self._maintenance_task.done():
            await self._run_maintenance()
            self._maintenance_task = asyncio.create_task(
                self._maintenance_loop(), name='arsenal-maintenance'
            )
            self._audit('arsenal_maintenance_started', interval_seconds=max(1.0, float(self.maintenance_config.get('poll_seconds') or 15)))
        arsenal_session_lifecycle.start_coordinator()
        qqma_recharge_session_lifecycle.start_coordinator()
        start_arsenal_launch_notice_timer()
        return self.lifecycle_status(ensure=False)

    async def stop_background_workflows(self) -> None:
        stop_arsenal_launch_notice_timer()
        arsenal_session_lifecycle.stop_coordinator()
        qqma_recharge_session_lifecycle.stop_coordinator()
        tasks = (
            ('arsenal_expiry_sweep_stopped', self._expiry_sweep_task),
            ('arsenal_maintenance_stopped', self._maintenance_task),
        )
        self._expiry_sweep_task = None
        self._maintenance_task = None
        for event, task in tasks:
            if task is None:
                continue
            if not task.done():
                task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            self._audit(event)

    def lifecycle_status(self, *, ensure: bool = False) -> dict[str, Any]:
        lifecycle_status = arsenal_session_lifecycle.coordinator_status()
        if ensure and not bool(lifecycle_status.get('alive')):
            lifecycle_status = arsenal_session_lifecycle.ensure_coordinator().get('after', lifecycle_status)
        return {
            'arsenal_session_lifecycle': lifecycle_status,
            'qqma_recharge_session_lifecycle': qqma_recharge_session_lifecycle.coordinator_status(),
            'arsenal_maintenance': {
                'alive': bool(self._maintenance_task is not None and not self._maintenance_task.done()),
                'poll_seconds': max(1.0, float(self.maintenance_config.get('poll_seconds') or 15)),
            },
        }

    def health_projection(self, *, ensure: bool = False) -> dict[str, Any]:
        """Return only the closed manifest-declared health projection keys."""
        status = self.lifecycle_status(ensure=ensure)
        return {
            'arsenal_session_lifecycle': dict(status['arsenal_session_lifecycle']),
            'qqma_recharge_session_lifecycle': dict(status['qqma_recharge_session_lifecycle']),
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
        maintenance = self.config.get('maintenance') if isinstance(self.config.get('maintenance'), dict) else {}
        self.service = ArsenalRouteService(self.services, maintenance)
        self._configure_framework_bridge()
        self._configure_optional_wotb_service()

    def setup(self, services: PluginServices) -> None:
        self.services = services
        self.service.setup(services)
        self._configure_framework_bridge()
        self._configure_optional_wotb_service()

    def _configure_framework_bridge(self) -> None:
        try:
            framework = self.services.framework_bridge()
        except Exception:
            framework = None
        qqma_recharge_dispatcher.configure_framework_bridge(framework)

    def _configure_optional_wotb_service(self) -> None:
        try:
            service = self.services.plugin_service('wotb')
        except Exception:
            service = None
        ironblood_arsenal.configure_wotb_service(service)

    async def on_async_operation(self, context: PluginContext) -> PluginResult:
        """Own awaited lifecycle operations without changing synchronous dispatch."""
        operation = str(context.extras.get('_alyx_internal_operation') or '')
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
        operation = str(context.extras.get('_alyx_internal_operation') or '')
        payload = context.extras.get('_alyx_internal_payload')
        payload = payload if isinstance(payload, dict) else {}
        user_id = str(payload.get('user_id') or '')
        if operation == ARSENAL_LIFECYCLE_STATUS_OPERATION:
            try:
                result = self.service.health_projection(ensure=payload.get('ensure') is True)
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
        if operation == ARSENAL_QQMA_EXECUTION_PROFILE_OPERATION:
            try:
                profile = self.service.qqma_execution_profile(payload)
            except Exception as exc:
                self.services.audit('arsenal_qqma_execution_profile_failed', error_type=exc.__class__.__name__)
                return PluginResult.pass_(plugin=self.name, reason='execution_profile_failed')
            if profile is None:
                return PluginResult.pass_(plugin=self.name, reason='execution_profile_not_applicable')
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {'outcome': 'available', 'profile': profile},
            })
        if operation == ARSENAL_QQMA_OUTPUT_POSTPROCESS_OPERATION:
            state = payload.get('state') if isinstance(payload.get('state'), dict) else {}
            output_context = payload.get('context') if isinstance(payload.get('context'), dict) else {}
            if not state:
                return PluginResult.pass_(plugin=self.name, reason='qqma_output_state_invalid')
            try:
                next_state = self.service.postprocess_qqma_output(state, output_context)
            except Exception as exc:
                self.services.audit('arsenal_qqma_output_postprocess_failed', error_type=exc.__class__.__name__)
                return PluginResult.pass_(plugin=self.name, reason='qqma_output_postprocess_failed')
            return PluginResult.reply_('', plugin=self.name, payload={
                'arsenal_operation': operation,
                'decision': {'outcome': 'available', 'state': next_state},
            })
        if operation == ARSENAL_PRIVATE_ENTRY_TERMINAL_OPERATION:
            return self._private_entry_terminal(context)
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
            update = payload.get('request')
            query = payload.get('query') if isinstance(payload.get('query'), dict) else {}
            try:
                result = self.service.handle_telegram_recharge_update(
                    dict(update) if isinstance(update, dict) else {},
                    dry_run=query.get('dry_run') is True,
                )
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
            if payload.get('proactive_qqma_after_menu') is True:
                payload.pop('proactive_qqma_after_menu', None)
                payload.pop('proactive_qqma_content', None)
                receipt = self._defer_private_menu_followup(
                    context,
                    _private_main_menu_proactive_qqma_content(context.content),
                )
                if receipt is not None:
                    payload['post_primary_delivery'] = receipt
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

    def _defer_private_menu_followup(self, context: PluginContext, content: str) -> dict[str, Any] | None:
        """Keep Arsenal's deferred follow-up state with the plugin that owns it."""
        if str(context.scene or '').strip().lower() != 'private' or context.flags.get('dry_run') is True:
            return None
        user_id = str(context.user_id or '').strip()
        followup = str(content or '').strip()
        if not user_id or not followup or len(followup) > PRIVATE_MAIN_MENU_PROACTIVE_QQMA_CONTENT_MAX_CHARS:
            return None
        inbound_id = str(context.message_id or '').strip() or uuid.uuid4().hex
        job_id = f'private-menu:{user_id}:{inbound_id}'
        job = {
            'user_id': user_id,
            'message_id': str(context.message_id or ''),
            'recent': copy.deepcopy([item for item in context.recent if isinstance(item, dict)]),
            'current_speaker': {
                'card': str(context.sender_card or ''),
                'nickname': str(context.nickname or ''),
                'title': str(context.sender_title or ''),
                'group_role': str(context.sender_role or ''),
            },
            'display_name': str(context.display_name or ''),
            'sender_card': str(context.sender_card or ''),
            'nickname': str(context.nickname or ''),
            'content': followup,
            'debug_backend': str(context.extras.get('debug_backend') or ''),
            'debug_force_persistent_fail': context.extras.get('debug_force_persistent_fail') is True,
        }
        now = time.time()
        with _PRIVATE_MENU_PROACTIVE_QQMA_LOCK:
            expired = [
                key for key, (created_at, _pending) in _PRIVATE_MENU_PROACTIVE_QQMA_PENDING.items()
                if now - created_at > PRIVATE_MAIN_MENU_PROACTIVE_QQMA_PENDING_TTL_SECONDS
            ]
            for key in expired:
                _PRIVATE_MENU_PROACTIVE_QQMA_PENDING.pop(key, None)
            owns_job = job_id not in _PRIVATE_MENU_PROACTIVE_QQMA_PENDING
            if owns_job:
                _PRIVATE_MENU_PROACTIVE_QQMA_PENDING[job_id] = (now, job)
        self.services.audit(
            'arsenal_private_menu_followup_deferred',
            job_id=job_id,
            owns_job=owns_job,
            expired_jobs_pruned=len(expired),
        )
        return {'job_id': job_id, 'owns_job': owns_job}

    def _submit_private_menu_followup(self, job_id: str, job: dict[str, Any]) -> dict[str, Any]:
        framework = self.services.framework_bridge()
        user_id = str(job.get('user_id') or '').strip()
        content = str(job.get('content') or '').strip()
        if not user_id or not content:
            return {'submitted': False, 'reason': 'invalid_job'}
        recent = [dict(item) for item in list(job.get('recent') or []) if isinstance(item, dict)]
        payload = framework.build_qqma_request(content, recent=recent, user_id=user_id, group_id='')
        payload['private_main_menu_auto_greeting'] = {
            'enabled': True,
            'source_message_id': str(job.get('message_id') or ''),
            'menu_already_sent': True,
            'digits_are_alyx_owned': True,
        }
        turn_context = framework.prepare_qqma_turn_context(
            phase='context', scene='private', user_id=user_id, group_id='', content=content,
            message_id=str(job.get('message_id') or ''), private_access_requested=True,
        )
        for event in turn_context.get('audit_events') or []:
            if isinstance(event, dict) and isinstance(event.get('event_type'), str) and isinstance(event.get('payload'), dict):
                self.services.audit(event['event_type'], job_id=job_id, **event['payload'])
        payload['turn_prompt_context'] = dict(turn_context.get('prompt_context') or {})
        payload['delivery_effect'] = None
        payload, _payload_context = framework.build_qqma_prompt_payload(
            base_payload=payload,
            task_type=str(payload.get('task_type') or 'chat'),
            current_text=content,
            raw_content=content,
            user_id=user_id,
            group_id='',
            display_name=str(job.get('display_name') or ''),
            sender_card=str(job.get('sender_card') or ''),
            nickname=str(job.get('nickname') or ''),
            current_speaker=dict(job.get('current_speaker') or {}),
            recent=recent,
            quoted_context_obj={},
            quoted_context='',
            debug_backend=str(job.get('debug_backend') or ''),
            debug_force_persistent_fail=job.get('debug_force_persistent_fail') is True,
            audit_events=[],
        )
        payload['private_main_menu_auto_greeting'] = {
            'enabled': True,
            'source_message_id': str(job.get('message_id') or ''),
            'menu_already_sent': True,
            'digits_are_alyx_owned': True,
        }
        self.services.audit('arsenal_private_menu_followup_submit_started', job_id=job_id, user_id=user_id)
        source_message_id = str(job.get('message_id') or '').strip() or str(job_id)
        result = framework.submit_air_model_task(
            payload,
            scene='private',
            user_id=user_id,
            message_id=source_message_id,
        )
        return {
            'submitted': True,
            'task_id': str(result.get('task_id') or ''),
            'session_id': str(result.get('session_id') or ''),
        }

    def _run_private_menu_followup(self, job_id: str, job: dict[str, Any]) -> None:
        try:
            result = self._submit_private_menu_followup(job_id, job)
        except Exception as exc:
            result = {'submitted': False, 'reason': exc.__class__.__name__, 'error': str(exc)[:240]}
        self.services.audit(
            'arsenal_private_menu_followup_completed',
            job_id=job_id,
            submitted=bool(result.get('submitted')),
            reason=str(result.get('reason') or ''),
            task_id=str(result.get('task_id') or ''),
            session_id=str(result.get('session_id') or ''),
        )

    def _private_entry_terminal(self, context: PluginContext) -> PluginResult:
        if str(context.scene or '').strip().lower() != 'private':
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'pass'}})
        if self.service.is_passthrough_chat(context.user_id) is not False:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'pass'}})
        if looks_like_arsenal_command(context.content, context.user_id):
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'pass'}})
        menu = self.service.private_main_menu(context.user_id, context.content)
        reply = str(menu.get('reply') or '') if isinstance(menu, dict) else ''
        if not reply:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'pass'}})
        receipt = self._defer_private_menu_followup(
            context,
            _private_main_menu_proactive_qqma_content(context.content),
        )
        decision: dict[str, Any] = {
            'outcome': 'handled',
            'reply': reply,
            'audit_events': [{
                'event_type': 'arsenal_private_menu_default',
                'payload': {'message_id': str(context.message_id or ''), 'user_id': str(context.user_id or '')},
            }],
        }
        if receipt is not None:
            decision['post_primary_delivery'] = receipt
        return PluginResult.reply_('', plugin=self.name, payload={'decision': decision})

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        event_type = str(event.get('event_type') or '')
        payload = event.get('payload') if isinstance(event.get('payload'), dict) else {}
        if event_type == 'air.model_turn_submitted.v1':
            if (
                str(payload.get('profile_owner') or '') == self.name
                and str(payload.get('task_type') or '') == 'arsenal_catalog_update_dispatch'
            ):
                try:
                    arsenal_session_lifecycle.mark_turn_submitted(
                        str(payload.get('source_run_id') or ''),
                        str(payload.get('model_run_id') or ''),
                    )
                except Exception as exc:
                    self.services.audit(
                        'arsenal_session_lifecycle_turn_bind_failed',
                        run_id=str(payload.get('model_run_id') or ''),
                        arsenal_run_id=str(payload.get('source_run_id') or ''),
                        error_type=exc.__class__.__name__,
                    )
                else:
                    self.services.audit(
                        'arsenal_session_lifecycle_turn_bound',
                        run_id=str(payload.get('model_run_id') or ''),
                        arsenal_run_id=str(payload.get('source_run_id') or ''),
                    )
            return PluginResult.pass_(plugin=self.name)
        if event_type != 'air.primary_delivery_completed.v1':
            return PluginResult.pass_(plugin=self.name)
        if str(payload.get('plugin') or '') != self.name:
            return PluginResult.pass_(plugin=self.name)
        job_id = str(payload.get('job_id') or '').strip()
        owns_job = payload.get('owns_job') is True
        if not job_id or not owns_job:
            return PluginResult.pass_(plugin=self.name)
        with _PRIVATE_MENU_PROACTIVE_QQMA_LOCK:
            pending = _PRIVATE_MENU_PROACTIVE_QQMA_PENDING.pop(job_id, None)
        if pending is None:
            self.services.audit('arsenal_private_menu_followup_release_skipped', job_id=job_id, reason='not_pending')
            return PluginResult.pass_(plugin=self.name)
        if payload.get('primary_delivered') is not True:
            self.services.audit('arsenal_private_menu_followup_cancelled', job_id=job_id, reason='primary_not_delivered')
            return PluginResult.pass_(plugin=self.name)
        _created_at, job = pending
        thread = threading.Thread(
            target=self._run_private_menu_followup,
            args=(job_id, job),
            name=f'arsenal-followup-{job_id[:32]}',
            daemon=True,
        )
        try:
            thread.start()
        except Exception as exc:
            self.services.audit('arsenal_private_menu_followup_start_failed', job_id=job_id, error_type=exc.__class__.__name__)
            return PluginResult.pass_(plugin=self.name)
        self.services.audit('arsenal_private_menu_followup_started', job_id=job_id, thread_name=thread.name)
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
                        'read_action': 'catalog_get',
                        'items_path': 'products',
                        'editable': True,
                        'identity_key': 'sku',
                        'save_action': 'product_save',
                        'delete_action': 'product_delete',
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
            'actions': [
                {'key': 'catalog_get', 'label': 'Read catalog', 'danger': False},
                {
                    'key': 'product_save', 'label': 'Save catalog product', 'danger': False,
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
                {
                    'key': 'product_delete', 'label': 'Delete catalog product', 'danger': True,
                    'fields': [{'key': 'sku', 'label': 'SKU', 'type': 'text', 'required': True}],
                },
            ],
            'status': {
                'handlers': [ARSENAL_HANDLER_KEY],
                'state_dir': str(self.services.state_dir or ''),
                'economy_service': 'PluginServices.economy_service()',
                'catalog_live_update': self._catalog_update_status(),
            },
        }

    def admin_action(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Expose Arsenal administration solely through the generic plugin action API."""
        request = dict(params or {})
        if action == 'catalog_get':
            result = self.service.admin_catalog()
        elif action == 'product_save':
            result = self.service.save_admin_product(request)
        elif action == 'product_delete':
            result = self.service.delete_admin_product(str(request.get('sku') or '').strip())
        else:
            raise ValueError('unknown_action')
        if not isinstance(result, dict):
            raise RuntimeError('arsenal_admin_action_result_invalid')
        self.services.audit('arsenal_admin_action_completed', action=action, result_keys=sorted(str(key) for key in result))
        return dict(result)


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> ArsenalPlugin:
    return ArsenalPlugin(config=config, services=services)
