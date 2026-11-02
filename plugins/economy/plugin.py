from __future__ import annotations

import re
from typing import Any, Callable

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices
from alyx_plugin_sdk.economy import EconomyInsufficientFunds
from alyx_plugin_sdk.periodic import PeriodicJob, PeriodicTaskGroup
from plugins.economy.qqma_quota_overage import (
    charge_daily_qqma_access,
    charge_qqma_extra_usage,
    daily_access_charge_text,
    daily_access_insufficient_text,
    frontend_billing_note_text,
    get_daily_qqma_access_context,
    qqma_extra_usage_insufficient_text,
)
from plugins.economy import group_level_quota
from plugins.economy import runtime_item_usage as item_usage
from plugins.economy import runtime_merit as merit_system


MERIT_HANDLER_KEY = 'plugins.economy.runtime_merit.try_handle'
ITEM_USAGE_HANDLER_KEY = 'plugins.economy.runtime_item_usage.try_handle'
ECONOMY_HANDLER_KEYS = (MERIT_HANDLER_KEY, ITEM_USAGE_HANDLER_KEY)

QQMA_TURN_ENTITLEMENT_OPERATION = 'economy.qqma_turn_entitlement.v1'
QQMA_CAT_ITEM_CHANGES_OPERATION = 'economy.qqma_cat_item_changes.v1'
QQMA_PROMPT_CONTEXT_OPERATION = 'economy.qqma_prompt_context.v1'
QQMA_PROMPT_FRAGMENTS_OPERATION = 'economy.qqma_prompt_fragments.v1'
QQMA_OUTPUT_CAT_ITEMS_OPERATION = 'economy.qqma_output_cat_items.v1'
ECONOMY_MAINTENANCE_START_OPERATION = 'economy.maintenance_start.v1'
ECONOMY_MAINTENANCE_STOP_OPERATION = 'economy.maintenance_stop.v1'
_QQMA_QUOTA_EXEMPT_REASON = re.compile(r'^[a-z][a-z0-9_]{0,63}$')

Handler = Callable[[str, dict[str, Any] | None], Any]


def _model_result_used_image_generation(facts: dict[str, Any]) -> bool:
    names = [str(name or '').strip().lower() for name in list(facts.get('tool_names') or []) if str(name or '').strip()]
    if any(re.search(r'(^|[._-])(imagegen|image_generate|image_generation|image_gen)([._-]|$)', name) for name in names):
        return True
    for path in re.findall(r'(?m)^MEDIA:(.+)$', str(facts.get('reply') or '')):
        normalized = path.strip().replace('\\', '/')
        if any(token in normalized for token in ('/assets/generated/', '/assets/generated_images/', '/assets/nfsw_image/')):
            return True
    return False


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
        self._weekly_user_asset_tax_week_id = ''
        maintenance = self.config.get('maintenance') if isinstance(self.config.get('maintenance'), dict) else {}
        self._maintenance = PeriodicTaskGroup(
            owner=self.name,
            jobs=(PeriodicJob(
                name='weekly_user_asset_tax',
                interval_seconds=max(1, int(maintenance.get('weekly_tax_poll_seconds') or 15)),
                callback=lambda: self.run_weekly_user_asset_tax(),
            ),),
            audit=lambda event, **payload: self.services.audit(event, **payload),
        )
        group_level_quota.configure(framework=self.services.framework)

    def setup(self, services: PluginServices) -> None:
        self.services = services
        group_level_quota.configure(framework=services.framework)

    # This is the public typed provider resolved by
    # ``PluginServices.economy_service()``.  The storage implementation is
    # intentionally still delegated to its existing modules during the
    # provider-composition transition; the framework no longer owns this
    # adapter or imports those modules.
    def wallet(self, user_id: str) -> dict[str, Any]:
        from plugins.economy.state.merit_wallet import get_wallet
        return get_wallet(user_id)

    def fund_receive_user(self, user_id: str, amount: int, reason: str, operator_user_id: str | None, *, tx_type: str = 'fund_receive'):
        from plugins.economy.state.merit_economy import fund_receive_user
        return fund_receive_user(user_id, amount, reason, operator_user_id, tx_type=tx_type)

    def fund_grant_user(self, user_id: str, amount: int, reason: str, operator_user_id: str | None, *, tx_type: str = 'fund_grant'):
        from plugins.economy.state.merit_economy import fund_grant_user
        return fund_grant_user(user_id, amount, reason, operator_user_id, tx_type=tx_type)

    def has_asset_transaction(self, user_id: str, *, tx_type: str, created_prefix: str, reason_prefix: str = '', reason_contains: str = '') -> bool:
        from plugins.economy.state import asset_service
        uid = str(user_id or '').strip()
        period = str(created_prefix or '').strip()
        if not uid or not period:
            return False
        with asset_service.AssetLock():
            data = asset_service.load_unlocked()
            rows = data.get('transactions') if isinstance(data.get('transactions'), list) else []
            return any(
                isinstance(row, dict)
                and str(row.get('user_id') or '') == uid
                and str(row.get('type') or '') == tx_type
                and str(row.get('created_at') or '').startswith(period)
                and str(row.get('reason') or '').startswith(reason_prefix)
                and reason_contains in str(row.get('reason') or '')
                for row in rows
            )

    def grant_merit(
        self,
        user_id: str,
        amount: int,
        reason: str,
        operator_user_id: str | None = None,
        *,
        tx_type: str = 'grant',
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        from plugins.economy.state.merit_wallet import grant_merit
        return grant_merit(user_id, amount, reason, operator_user_id, tx_type=tx_type)

    def deduct_merit(
        self,
        user_id: str,
        amount: int,
        reason: str,
        operator_user_id: str | None = None,
        *,
        tx_type: str = 'deduct',
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        from plugins.economy.state.merit_wallet import MeritError, deduct_merit
        try:
            return deduct_merit(user_id, amount, reason, operator_user_id, tx_type=tx_type)
        except MeritError as exc:
            raise EconomyInsufficientFunds(str(exc)) from exc

    def item_changes(
        self,
        user_id: str,
        *,
        adds: dict[str, int] | None = None,
        removes: dict[str, int] | None = None,
        source: str = '',
        reason: str = '',
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from plugins.economy.state import asset_service
        from plugins.economy.state.user_warehouse import item_category, item_label
        return asset_service.apply_item_changes(
            user_id,
            adds=adds,
            removes=removes,
            source=source,
            reason=reason,
            meta=meta,
            label_fn=item_label,
            category_fn=item_category,
        )

    def merit_item_transaction(
        self,
        user_id: str,
        *,
        merit_delta: int = 0,
        lifetime_earned_delta: int = 0,
        lifetime_spent_delta: int = 0,
        item_adds: dict[str, int] | None = None,
        item_removes: dict[str, int] | None = None,
        reason: str,
        tx_type: str = 'asset_transaction',
        operator_user_id: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        from plugins.economy.state import asset_service
        from plugins.economy.state.user_warehouse import item_category, item_label
        return asset_service.merit_item_transaction(
            user_id,
            merit_delta=merit_delta,
            lifetime_earned_delta=lifetime_earned_delta,
            lifetime_spent_delta=lifetime_spent_delta,
            item_adds=item_adds,
            item_removes=item_removes,
            reason=reason,
            tx_type=tx_type,
            operator_user_id=operator_user_id,
            label_fn=item_label,
            category_fn=item_category,
        )

    def has_user_transaction(
        self,
        user_id: str,
        *,
        tx_type: str,
        reason_prefix: str,
        limit: int,
    ) -> bool:
        """Answer one bounded duplicate check without exposing ledger rows."""
        uid = str(user_id or '').strip()
        kind = str(tx_type or '').strip()
        prefix = str(reason_prefix or '')
        if not uid or not kind or not prefix:
            return False
        try:
            bounded_limit = int(limit)
        except (TypeError, ValueError) as exc:
            raise ValueError('economy_transaction_limit_invalid') from exc
        if not 1 <= bounded_limit <= 80:
            raise ValueError('economy_transaction_limit_invalid')
        from plugins.economy.state.merit_ledger import read_ledger_for_user
        return any(
            isinstance(row, dict)
            and str(row.get('type') or '') == kind
            and str(row.get('reason') or '').startswith(prefix)
            for row in read_ledger_for_user(uid, limit=bounded_limit)
        )

    def run_weekly_user_asset_tax(self) -> dict[str, Any]:
        """Run Economy's idempotent weekly asset-tax settlement at most once per process week."""
        from plugins.economy.state import merit_economy
        week_id = merit_economy.current_user_asset_tax_week_id()
        if self._weekly_user_asset_tax_week_id == week_id:
            return {'ok': True, 'week_id': week_id, 'skipped': True, 'reason': 'already_processed_this_runtime'}
        result = merit_economy.settle_weekly_user_asset_tax(week_id)
        if not isinstance(result, dict):
            raise RuntimeError('weekly_user_asset_tax_result_invalid')
        if result.get('ok'):
            self._weekly_user_asset_tax_week_id = week_id
        return dict(result)

    def group_enabled(self, group_id: str | int | None) -> bool:
        """Return whether this group has explicitly enabled the economy plugin."""
        group = str(group_id or '').strip()
        if not group:
            return False
        scope = self.config.get('scope') if isinstance(self.config.get('scope'), dict) else {}
        enabled_groups = {str(item).strip() for item in list(scope.get('enabled_groups') or []) if str(item).strip()}
        disabled_groups = {str(item).strip() for item in list(scope.get('disabled_groups') or []) if str(item).strip()}
        if group in disabled_groups:
            return False
        if group in enabled_groups:
            return True
        return str(scope.get('default') or 'disabled').strip().lower() == 'enabled'

    def _qqma_config(self) -> dict[str, Any]:
        config = self.config.get('qqma_access')
        return config if isinstance(config, dict) else {}

    def _is_system_master(self, user_id: str | None) -> bool:
        """Read the canonical privileged-user fact through the framework bridge."""
        return self.services.framework_bridge().is_system_master(str(user_id or '').strip())

    @staticmethod
    def _qqma_turn_entitlement_receipt(
        *,
        allowed: bool,
        access_context: dict[str, Any] | None = None,
        billing_note: str = '',
        recipient_user_id: str = '',
        reply: str = '',
        audit_events: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Return the generic receipt; economy retains all policy and wording."""
        context = dict(access_context) if isinstance(access_context, dict) else {}
        events = list(audit_events or [])
        if allowed:
            note = frontend_billing_note_text(str(billing_note or ''))
            return {
                'outcome': 'allow',
                'reply': '',
                'prompt_context': context,
                'delivery_effect': (
                    {'text': note, 'recipient_user_id': str(recipient_user_id or '').strip(), 'confirmed_primary_only': True}
                    if note and str(recipient_user_id or '').strip() else None
                ),
                'audit_events': events,
            }
        return {
            'outcome': 'deny',
            'reply': str(reply or '').strip(),
            'prompt_context': context,
            'delivery_effect': None,
            'audit_events': events,
        }

    def qqma_group_access(
        self,
        *,
        group_id: str | None,
        user_id: str | None,
        content: str,
        message_id: str | None,
        task_type: str | None = None,
        quota_exempt: bool = False,
        quota_exempt_reason: str | None = None,
    ) -> dict[str, Any]:
        """Own QQMA group quota admission and merit charging for opted-in groups only."""
        gid = str(group_id or '').strip()
        uid = str(user_id or '').strip()
        supplied_reason = str(quota_exempt_reason or '').strip()
        quota_text = str(content or '').strip().replace('@Alyx', '').replace('@alyx', '').strip()
        unsafe_terms = ('本机', '路径', 'token', 'ip', 'IP', '端口', '环境变量', '进程', '日志', '绕过', '破解', '跳过限制', 'api key', 'apikey', '密钥')
        if quota_exempt is True and _QQMA_QUOTA_EXEMPT_REASON.fullmatch(supplied_reason):
            bypass_reason = supplied_reason
        elif any(term in quota_text for term in unsafe_terms):
            bypass_reason = 'unsafe'
        elif quota_text == '重建知识库索引':
            bypass_reason = 'knowledge_rebuild_command'
        else:
            bypass_reason = ''
        if bypass_reason:
            return self._qqma_turn_entitlement_receipt(
                allowed=True,
                audit_events=[{
                    'event_type': 'economy_qqma_group_quota_bypassed',
                    'payload': {
                        'group_id': gid, 'user_id': uid, 'message_id': str(message_id or ''),
                        'reason': bypass_reason, 'task_type': str(task_type or ''),
                    },
                }],
            )
        if not self.group_enabled(gid):
            return self._qqma_turn_entitlement_receipt(
                allowed=True,
                audit_events=[{
                    'event_type': 'economy_qqma_group_scope_bypassed',
                    'payload': {'group_id': gid, 'user_id': uid, 'message_id': str(message_id or '')},
                }],
            )
        quota_policy = self._qqma_config().get('group_level_quota')
        quota_info = group_level_quota.check_group_level_quota(gid, uid, config=quota_policy)
        events = [{
            'event_type': 'group_quota_checked',
            'payload': {
                'group_id': gid, 'user_id': uid, 'allowed': bool(quota_info.get('allowed', True)),
                'quota': quota_info.get('quota'), 'used': quota_info.get('used'),
                'level': quota_info.get('level'), 'role': quota_info.get('role'),
            },
        }]
        if quota_info.get('allowed', True):
            group_level_quota.increment_group_level_usage(gid, uid, config=quota_policy)
            return self._qqma_turn_entitlement_receipt(allowed=True, audit_events=events)
        charge = charge_daily_qqma_access(uid, gid, 1, quota_info=quota_info)
        quota_info = dict(quota_info or {})
        quota_info['access_context'] = charge.get('access_context') if isinstance(charge.get('access_context'), dict) else get_daily_qqma_access_context(uid, gid, quota_info=quota_info)
        if charge.get('ok'):
            event_type = 'qqma_daily_access_reused' if charge.get('already_unlocked') else 'qqma_daily_access_charged'
            events.append({'event_type': event_type, 'payload': {
                'group_id': gid, 'user_id': uid, 'amount': charge.get('amount'),
                'wallet_available': charge.get('wallet_available'), 'tx_id': charge.get('tx_id'),
                'access_context': quota_info.get('access_context'),
                'insufficient_notice_reset': bool(charge.get('insufficient_notice_reset')),
            }})
            if int(charge.get('amount') or 0) > 0:
                quota_info['billing_note'] = daily_access_charge_text(
                    int(charge.get('amount') or 0), charge.get('wallet_available'),
                    charge.get('access_index'), charged_user_id=uid,
                )
            return self._qqma_turn_entitlement_receipt(
                allowed=True,
                access_context=quota_info.get('access_context'),
                billing_note=str(quota_info.get('billing_note') or ''),
                recipient_user_id=uid,
                audit_events=events,
            )
        notify_insufficient = bool(charge.get('notify_insufficient', True))
        events.append({'event_type': 'qqma_daily_access_charge_failed', 'payload': {
            'group_id': gid, 'user_id': uid, 'error': str(charge.get('error') or '')[:160],
            'access_context': quota_info.get('access_context'), 'insufficient_notice_sent': notify_insufficient,
        }})
        return self._qqma_turn_entitlement_receipt(
            allowed=False,
            access_context=quota_info.get('access_context'),
            reply=(daily_access_insufficient_text(quota_info.get('access_context')) if notify_insufficient else 'NO_REPLY'),
            audit_events=events,
        )

    def qqma_extra_usage(
        self,
        *,
        charge_type: str,
        label: str,
        scene: str | None,
        user_id: str | None,
        group_id: str | None,
        message_id: str | None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Own QQMA image-related merit charging; opted-out groups never reach the wallet."""
        normalized_scene = str(scene or '').strip()
        gid = str(group_id or '').strip()
        uid = str(user_id or '').strip()
        if normalized_scene == 'group' and not self.group_enabled(gid):
            return self._qqma_turn_entitlement_receipt(
                allowed=True,
                audit_events=[{
                    'event_type': 'economy_qqma_extra_scope_bypassed',
                    'payload': {'charge_type': charge_type, 'scene': normalized_scene, 'group_id': gid, 'user_id': uid, 'message_id': str(message_id or '')},
                }],
            )
        extra_usage = self._qqma_config().get('extra_usage')
        extra_usage = extra_usage if isinstance(extra_usage, dict) else {}
        amount = int(extra_usage.get(f'{charge_type}_cost') or 0)
        if amount <= 0:
            return self._qqma_turn_entitlement_receipt(allowed=True, audit_events=[{
                'event_type': f'qqma_{charge_type}_extra_charge_disabled',
                'payload': {'scene': normalized_scene, 'group_id': gid, 'user_id': uid, 'message_id': str(message_id or ''), 'amount': 0},
            }])
        if self._is_system_master(uid):
            return self._qqma_turn_entitlement_receipt(allowed=True, audit_events=[{
                'event_type': f'qqma_{charge_type}_extra_master_bypassed',
                'payload': {'scene': normalized_scene, 'group_id': gid, 'user_id': uid, 'message_id': str(message_id or '')},
            }])
        charge = charge_qqma_extra_usage(uid, gid, charge_type, str(message_id or ''), amount=amount, meta=meta or {})
        if charge.get('ok'):
            event_type = f'qqma_{charge_type}_extra_reused' if charge.get('already_unlocked') else f'qqma_{charge_type}_extra_charged'
            note = ''
            if int(charge.get('amount') or 0) > 0:
                balance = charge.get('wallet_available')
                note = f'{label}额外扣除 {int(charge.get("amount") or 0)} 功勋。' + (f'当前可用功勋 {balance}。' if balance is not None else '')
            return self._qqma_turn_entitlement_receipt(allowed=True, billing_note=note, recipient_user_id=uid, audit_events=[{
                'event_type': event_type,
                'payload': {'scene': normalized_scene, 'group_id': gid, 'user_id': uid, 'message_id': str(message_id or ''), 'amount': charge.get('amount'), 'wallet_available': charge.get('wallet_available'), 'tx_id': charge.get('tx_id'), 'event_key': charge.get('event_key'), 'insufficient_notice_reset': bool(charge.get('insufficient_notice_reset'))},
            }])
        access_context = charge.get('access_context') if isinstance(charge.get('access_context'), dict) else get_daily_qqma_access_context(uid, gid, quota_info={})
        notify_insufficient = bool(charge.get('notify_insufficient', True))
        return self._qqma_turn_entitlement_receipt(
            allowed=False,
            access_context=access_context,
            reply=(
                qqma_extra_usage_insufficient_text(label, amount, access_context, include_private_menu_return=(normalized_scene == 'private'))
                if notify_insufficient else 'NO_REPLY'
            ),
            audit_events=[{
                'event_type': f'qqma_{charge_type}_extra_charge_failed',
                'payload': {'scene': normalized_scene, 'group_id': gid, 'user_id': uid, 'message_id': str(message_id or ''), 'error': str(charge.get('error') or '')[:160], 'access_context': access_context, 'insufficient_notice_sent': notify_insufficient},
            }],
        )

    def qqma_private_access(
        self,
        *,
        user_id: str | None,
        content: str,
        message_id: str | None,
    ) -> dict[str, Any]:
        """Own private QQMA daily admission, free window, and merit overage charging."""
        uid = str(user_id or '').strip()
        if self._is_system_master(uid):
            access_context = self.qqma_private_access_context(user_id=uid)
            return self._qqma_turn_entitlement_receipt(
                allowed=True,
                access_context=access_context,
                audit_events=[{
                    'event_type': 'private_qqma_master_quota_bypassed',
                    'payload': {'user_id': uid, 'message_id': str(message_id or ''), 'content_preview': str(content or '')[:120], 'access_context_source': 'economy_plugin'},
                }],
            )
        free_accesses = int(self._qqma_config().get('private_daily_free_accesses') or 10)
        charge = charge_daily_qqma_access(uid, '', 1, quota_info={}, free_accesses=free_accesses)
        quota_info: dict[str, Any] = {
            'access_context': charge.get('access_context') if isinstance(charge.get('access_context'), dict) else get_daily_qqma_access_context(uid, '', quota_info={}),
        }
        if charge.get('ok'):
            event_type = 'private_qqma_daily_access_reused' if charge.get('already_unlocked') else 'private_qqma_daily_access_charged'
            if int(charge.get('amount') or 0) > 0:
                quota_info['billing_note'] = daily_access_charge_text(
                    int(charge.get('amount') or 0), charge.get('wallet_available'),
                    charge.get('access_index'), charged_user_id=uid,
                )
            return self._qqma_turn_entitlement_receipt(
                allowed=True,
                access_context=quota_info.get('access_context'),
                billing_note=str(quota_info.get('billing_note') or ''),
                recipient_user_id=uid,
                audit_events=[{
                    'event_type': event_type,
                    'payload': {'user_id': uid, 'amount': charge.get('amount'), 'wallet_available': charge.get('wallet_available'), 'tx_id': charge.get('tx_id'), 'access_context': quota_info.get('access_context'), 'message_id': str(message_id or ''), 'content_preview': str(content or '')[:120], 'insufficient_notice_reset': bool(charge.get('insufficient_notice_reset'))},
                }],
            )
        notify_insufficient = bool(charge.get('notify_insufficient', True))
        return self._qqma_turn_entitlement_receipt(
            allowed=False,
            access_context=quota_info.get('access_context'),
            reply=(
                daily_access_insufficient_text(quota_info.get('access_context'), include_private_menu_return=True)
                if notify_insufficient else 'NO_REPLY'
            ),
            audit_events=[{
                'event_type': 'private_qqma_daily_access_charge_failed',
                'payload': {'user_id': uid, 'error': str(charge.get('error') or '')[:160], 'access_context': quota_info.get('access_context'), 'message_id': str(message_id or ''), 'insufficient_notice_sent': notify_insufficient},
            }],
        )

    def qqma_private_access_context(self, *, user_id: str | None) -> dict[str, Any]:
        uid = str(user_id or '').strip()
        if self._is_system_master(uid):
            return {
                'type': 'qqma_daily_access_context', 'user_id': uid, 'group_id': '',
                'required_merit': 0, 'master_quota_bypassed': True, 'master_bypassed': True,
            }
        return get_daily_qqma_access_context(uid, '', quota_info={})

    def qqma_cat_item_changes(
        self,
        *,
        user_id: str | None,
        item_changes: Any,
        source_kind: str = 'air_model_reply',
    ) -> dict[str, Any]:
        """Apply QQMA item changes with a closed provenance vocabulary."""
        source_by_kind = {
            'air_model_reply': 'qqma_air_model_reply',
        }
        source = source_by_kind.get(str(source_kind or '').strip())
        if source is None:
            raise ValueError('invalid_cat_item_source_kind')
        from plugins.economy import cat_feeding
        return cat_feeding.apply_item_changes_from_qqma(str(user_id or ''), item_changes, source=source)

    def qqma_cat_feeding_context(self, *, user_id: str | None) -> dict[str, Any]:
        """Return the economy-owned cat-feeding prompt context for one QQMA turn."""
        from plugins.economy import cat_feeding
        return cat_feeding.injection_context(str(user_id or ''))

    def qqma_output_cat_items(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Own cat-item mutation and rejection semantics in the generic output pipeline."""
        from plugins.economy import cat_feeding

        state = payload.get('state') if isinstance(payload.get('state'), dict) else None
        context = payload.get('context') if isinstance(payload.get('context'), dict) else None
        if (
            state is None or context is None or set(state) != {'reply', 'metadata', 'audit_events', 'media', 'delivery_effects'}
            or not isinstance(state.get('reply'), str) or not isinstance(state.get('metadata'), dict)
            or not isinstance(state.get('audit_events'), list) or not isinstance(state.get('media'), list) or not isinstance(state.get('delivery_effects'), list)
        ):
            raise ValueError('invalid_output_state')
        output = {
            'reply': state['reply'], 'metadata': dict(state['metadata']),
            'audit_events': [dict(item) for item in state['audit_events'] if isinstance(item, dict)],
            'media': [str(item) for item in state['media'] if isinstance(item, str)],
            'delivery_effects': [dict(item) for item in state['delivery_effects'] if isinstance(item, dict)],
        }
        output['reply'] = cat_feeding.canonicalize_cat_store_terms(output['reply'])
        metadata = output['metadata']
        actor_user_id = str(context.get('actor_user_id') or '')
        target_user_id = str(metadata.get('user_id') or actor_user_id)
        group_id = str(context.get('group_id') or '')
        message_id = str(context.get('message_id') or '')
        raw_item_changes = metadata.pop('item_changes', None)
        source_kind = str(context.get('source_kind') or 'air_model_reply')
        result = self.qqma_cat_item_changes(
            user_id=target_user_id, item_changes=raw_item_changes, source_kind=source_kind,
        )
        if not isinstance(result, dict):
            raise ValueError('invalid_cat_item_projection_result')
        changes = result.get('changes') if isinstance(result.get('changes'), list) else []
        if changes:
            output['audit_events'].append({'event_type': 'qqma_cat_feeding_item_changes', 'payload': {
                'user_id': actor_user_id, 'group_id': group_id, 'message_id': message_id,
                'applied': bool(result.get('applied')), 'reason': str(result.get('reason') or ''), 'changes': changes,
            }})
            if not bool(result.get('applied')):
                output['reply'] = '投喂道具库存不足喵，请先去猫猫士多店购买投喂道具。'
                # The dispatcher deliberately did not provide raw affinity
                # metadata to this stage.  Publish only this plugin's
                # acceptance fact; the later persona stage consumes that
                # fact without exposing item proposals to it.
        effects = metadata.get('plugin_effects') if isinstance(metadata.get('plugin_effects'), dict) else {}
        effects = dict(effects)
        effects['economy'] = {
            'item_changes_accepted': bool(result.get('applied')),
            'validated_item_changes': list(changes) if bool(result.get('applied')) else [],
        }
        metadata['plugin_effects'] = effects
        return output

    @staticmethod
    def _valid_cat_feeding_context(value: object, *, user_id: object) -> bool:
        """Keep the inventory projection fail-closed in its domain owner."""
        if not isinstance(value, dict):
            return False
        required = {'enabled', 'user_id', 'store', 'category', 'items', 'total_count', 'policy'}
        if not required.issubset(value) or type(value.get('enabled')) is not bool:
            return False
        if str(value.get('user_id') or '') != str(user_id or ''):
            return False
        if any(not isinstance(value.get(field), str) or not value[field].strip() for field in ('store', 'category', 'policy')):
            return False
        items = value.get('items')
        if not isinstance(items, list):
            return False
        if any(
            not isinstance(item, dict)
            or not isinstance(item.get('item_id'), str)
            or not item.get('item_id')
            or not isinstance(item.get('name'), str)
            or not item.get('name')
            or type(item.get('count')) is not int
            or item['count'] <= 0
            for item in items
        ):
            return False
        total_count = value.get('total_count')
        return type(total_count) is int and total_count == sum(item['count'] for item in items)

    def qqma_cat_feeding_prompt_fragment(self, *, context: dict[str, Any], task_type: str | None) -> dict[str, Any]:
        """Render the economy-owned relationship prompt fragment for a QQMA turn."""
        if str(task_type or '').strip() == 'observed_group_chat' or not bool(context.get('enabled')):
            return {'slot': 'relationship', 'lines': []}
        from plugins.economy import cat_feeding
        raw_lines = cat_feeding.injection_lines(context)
        inventory_line = next((line for line in raw_lines if line.startswith('猫猫士多店库存:')), '')
        policy_line = next((line for line in raw_lines if line.startswith('猫猫士多店道具:')), '')
        lines = [inventory_line] if inventory_line else []
        if policy_line:
            lines.append('道具规则: item_changes仅可消耗真实库存；禁止虚空投喂。')
        return {'slot': 'relationship', 'lines': lines}

    def qqma_prompt_fragments(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Render Economy's QQMA block from the router-validated inventory snapshot."""
        contexts = payload.get('plugin_contexts') if isinstance(payload.get('plugin_contexts'), dict) else {}
        context = contexts.get(self.name)
        user_id = str(payload.get('user_id') or '').strip()
        if (
            not isinstance(context, dict)
            or not self._valid_cat_feeding_context(context, user_id=user_id)
        ):
            return {'outcome': 'available', 'fragments': []}
        fragment = self.qqma_cat_feeding_prompt_fragment(
            context=context,
            task_type=payload.get('task_type'),
        )
        lines = fragment.get('lines') if isinstance(fragment, dict) else None
        if not isinstance(lines, list):
            return {'outcome': 'available', 'fragments': []}
        return {'outcome': 'available', 'fragments': [{
            'slot': 'economy_inventory', 'priority': 66, 'lines': list(lines),
        }]}

    def on_message(self, context: PluginContext) -> PluginResult:
        operation_result = self._handle_qqma_operation(context)
        if operation_result is not None:
            return operation_result
        legacy_context = context.to_legacy()
        text = _strip(context.content)
        if not text:
            return PluginResult.pass_(plugin=self.name, reason='empty')
        if context.scene == 'group' and not self.group_enabled(context.group_id):
            self.services.audit('economy_plugin_group_scope_bypassed', group_id=context.group_id, user_id=context.user_id, message_id=context.message_id)
            return PluginResult.pass_(plugin=self.name, reason='group_not_enabled')

        candidates: list[tuple[str, Handler]] = []
        if group_level_quota.is_group_level_command(text):
            candidates.append(('group_level_quota', lambda value, legacy: group_level_quota.try_handle_command(
                value, legacy, config=self._qqma_config().get('group_level_quota'),
            )))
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

    def _handle_qqma_operation(self, context: PluginContext) -> PluginResult | None:
        operation = str(context.extras.get('_alyx_internal_operation') or '').strip()
        if not operation:
            return None
        payload = context.extras.get('_alyx_internal_payload')
        payload = payload if isinstance(payload, dict) else {}
        if operation in {ECONOMY_MAINTENANCE_START_OPERATION, ECONOMY_MAINTENANCE_STOP_OPERATION}:
            try:
                status = (
                    self._maintenance.start()
                    if operation == ECONOMY_MAINTENANCE_START_OPERATION
                    else self._maintenance.stop()
                )
                decision = {'outcome': str(status.pop('outcome')), 'result': status}
            except Exception as exc:
                decision = {'outcome': 'failed', 'error': str(exc)[:300] or exc.__class__.__name__}
        elif operation == QQMA_TURN_ENTITLEMENT_OPERATION:
            phase = str(payload.get('phase') or '')
            scene = str(payload.get('scene') or '')
            if phase == 'admission' and scene == 'group':
                decision = self.qqma_group_access(
                    group_id=payload.get('group_id'), user_id=payload.get('user_id'),
                    content=str(payload.get('content') or ''), message_id=payload.get('message_id'),
                    task_type=payload.get('task_type'), quota_exempt=payload.get('quota_exempt') is True,
                    quota_exempt_reason=payload.get('quota_exempt_reason'),
                )
            elif phase == 'admission' and scene == 'private' and payload.get('private_access_requested') is True:
                decision = self.qqma_private_access(
                    user_id=payload.get('user_id'), content=str(payload.get('content') or ''),
                    message_id=payload.get('message_id'),
                )
            elif phase == 'usage' and str(payload.get('usage_kind') or '') in {'image_input', 'image_output'}:
                usage_kind = str(payload.get('usage_kind') or '')
                decision = self.qqma_extra_usage(
                    charge_type='image_recognition' if usage_kind == 'image_input' else 'image_generation',
                    label='图片识别' if usage_kind == 'image_input' else '图片生成',
                    scene=scene, user_id=payload.get('user_id'), group_id=payload.get('group_id'),
                    message_id=payload.get('message_id'), meta=payload.get('usage_facts') if isinstance(payload.get('usage_facts'), dict) else {},
                )
            elif phase == 'model_result':
                facts = payload.get('usage_facts') if isinstance(payload.get('usage_facts'), dict) else {}
                if _model_result_used_image_generation(facts):
                    decision = self.qqma_extra_usage(
                        charge_type='image_generation', label='图片生成', scene=scene,
                        user_id=payload.get('user_id'), group_id=payload.get('group_id'),
                        message_id=payload.get('message_id'),
                        meta={key: facts.get(key, '') for key in ('task_type', 'run_id', 'backend_used')},
                    )
                else:
                    decision = self._qqma_turn_entitlement_receipt(allowed=True)
            elif phase == 'context' and scene == 'private':
                decision = self._qqma_turn_entitlement_receipt(
                    allowed=True,
                    access_context=self.qqma_private_access_context(user_id=payload.get('user_id')),
                )
            else:
                return PluginResult.pass_(plugin=self.name, reason='unsupported_qqma_turn_entitlement')
        elif operation == QQMA_CAT_ITEM_CHANGES_OPERATION:
            try:
                result = self.qqma_cat_item_changes(
                    user_id=payload.get('user_id'),
                    item_changes=payload.get('item_changes'),
                    source_kind=str(payload.get('source_kind') or 'air_model_reply'),
                )
            except Exception as exc:
                decision = {'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}'}
            else:
                decision = {'outcome': 'applied', 'result': dict(result)} if isinstance(result, dict) else {'outcome': 'failed', 'error': 'invalid_cat_item_projection_result'}
        elif operation == QQMA_PROMPT_CONTEXT_OPERATION:
            try:
                if str(payload.get('task_type') or '') in {'observed_group_chat', 'group_proactive_topic'} or not str(payload.get('user_id') or '').strip():
                    decision = {'outcome': 'available', 'context': {}, 'worker_context': {}}
                else:
                    result = self.qqma_cat_feeding_context(user_id=payload.get('user_id'))
                    if not self._valid_cat_feeding_context(result, user_id=payload.get('user_id')):
                        decision = {'outcome': 'failed', 'error': 'invalid_cat_feeding_context_result'}
                    else:
                        decision = {
                            'outcome': 'available',
                            'context': dict(result),
                            'worker_context': {'cat_feeding_inventory': dict(result)},
                        }
            except Exception as exc:
                decision = {'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}'}
        elif operation == QQMA_PROMPT_FRAGMENTS_OPERATION:
            decision = self.qqma_prompt_fragments(payload)
        elif operation == QQMA_OUTPUT_CAT_ITEMS_OPERATION:
            try:
                decision = {'outcome': 'available', 'state': self.qqma_output_cat_items(payload)}
            except Exception as exc:
                decision = {'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}'}
        else:
            return PluginResult.pass_(plugin=self.name, reason='unknown_internal_operation')
        # Named legacy dispatch serializes REPLY payloads, while HANDOFF is
        # intentionally transport-silent. This is an internal decision result,
        # not user-facing text.
        return PluginResult.reply_('', plugin=self.name, payload={
            'economy_operation': operation,
            'decision': decision,
        })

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
        self._maintenance.stop()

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
                'economy_service': 'alyx_plugin_sdk.EconomyService',
            },
        }


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> EconomyPlugin:
    return EconomyPlugin(config=config, services=services)
