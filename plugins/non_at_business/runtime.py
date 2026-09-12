from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from qq_agent_service.app.audit_logger import audit

from qq_agent_service.app.acl import acl_summary, parse_acl_command
from qq_agent_service.app.napcat_account_runtime import is_bot_user_id
from qq_agent_service.app.napcat_client import get_napcat_client
from qq_agent_service.app.user_profile_service import get_affinity_status_text, get_memory_album_text, get_weekly_settlement_text, is_affinity_external_query_protected
from plugins.all_members_counter import runtime as all_members_counter
from plugins.group_card_audit import runtime as group_card_audit
from plugins.group_level import runtime as group_level
from plugins.image_source_test import runtime as image_source_test
from plugins.join_request_admin import runtime as join_request_admin
from plugins.pdf_reader import runtime as pdf_reader
from plugins.ping import runtime as ping
from plugins.summarize import runtime as summarize
from plugins.arsenal import runtime as ironblood_arsenal
from plugins.deer import runtime as deer_checkin
from plugins.economy import runtime_item_usage as item_usage
from plugins.economy import runtime_merit as merit_system
from plugins.farm import runtime as ironblood_farm
from plugins.help import runtime as help_command
from plugins.niuniu import runtime as niuniu_duel
from plugins.pocket_palou import runtime as pocket_palou
from plugins.title import runtime as title_customization
from plugins.weekly_legion_report import runtime as weekly_legion_report
from plugins.wotb import runtime as wotb_stats
from plugins.zombie import runtime as zombie_base

Handler = Callable[[str, dict[str, Any] | None], str | dict[str, Any] | None]


def _wotb_plugin_try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    return wotb_stats.try_handle(content, context)


def _economy_plugin_try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    from plugins.economy.plugin import EconomyPlugin
    from qqa_plugin_sdk import PluginContext, PluginServices

    def _audit(event_type: str, payload: dict[str, Any]) -> None:
        audit(event_type, **payload)

    plugin = EconomyPlugin(services=PluginServices(logger=_audit))
    return plugin.on_message(PluginContext.from_legacy(content, context)).to_legacy()


def _arsenal_plugin_try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    from plugins.arsenal.plugin import ArsenalPlugin
    from qqa_plugin_sdk import PluginContext, PluginServices

    def _audit(event_type: str, payload: dict[str, Any]) -> None:
        audit(event_type, **payload)

    plugin = ArsenalPlugin(services=PluginServices(logger=_audit))
    return plugin.on_message(PluginContext.from_legacy(content, context)).to_legacy()


def _deer_plugin_try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    from plugins.deer.plugin import DeerPlugin
    from qqa_plugin_sdk import PluginContext, PluginServices

    def _audit(event_type: str, payload: dict[str, Any]) -> None:
        audit(event_type, **payload)

    plugin = DeerPlugin(services=PluginServices(logger=_audit))
    return plugin.on_message(PluginContext.from_legacy(content, context)).to_legacy()


def _niuniu_plugin_try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    from plugins.niuniu.plugin import NiuniuPlugin
    from qqa_plugin_sdk import PluginContext, PluginServices

    def _audit(event_type: str, payload: dict[str, Any]) -> None:
        audit(event_type, **payload)

    plugin = NiuniuPlugin(services=PluginServices(logger=_audit))
    return plugin.on_message(PluginContext.from_legacy(content, context)).to_legacy()


def _pocket_palou_plugin_try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    from plugins.pocket_palou.plugin import PocketPalouPlugin
    from qqa_plugin_sdk import PluginContext, PluginServices

    def _audit(event_type: str, payload: dict[str, Any]) -> None:
        audit(event_type, **payload)

    plugin = PocketPalouPlugin(services=PluginServices(logger=_audit))
    return plugin.on_message(PluginContext.from_legacy(content, context)).to_legacy()


def _zombie_plugin_try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    from plugins.zombie.plugin import ZombiePlugin
    from qqa_plugin_sdk import PluginContext, PluginServices

    def _audit(event_type: str, payload: dict[str, Any]) -> None:
        audit(event_type, **payload)

    plugin = ZombiePlugin(services=PluginServices(logger=_audit))
    return plugin.on_message(PluginContext.from_legacy(content, context)).to_legacy()


def _farm_plugin_try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    from plugins.farm.plugin import FarmPlugin
    from qqa_plugin_sdk import PluginContext, PluginServices

    def _audit(event_type: str, payload: dict[str, Any]) -> None:
        audit(event_type, **payload)

    plugin = FarmPlugin(services=PluginServices(logger=_audit))
    return plugin.on_message(PluginContext.from_legacy(content, context)).to_legacy()


def _team_match_plugin_try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    from plugins.team_match.plugin import TeamMatchPlugin
    from qqa_plugin_sdk import PluginContext, PluginServices

    def _audit(event_type: str, payload: dict[str, Any]) -> None:
        audit(event_type, **payload)

    plugin = TeamMatchPlugin(services=PluginServices(logger=_audit))
    return plugin.on_message(PluginContext.from_legacy(content, context)).to_legacy()


def _title_plugin_try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    from plugins.title.plugin import TitlePlugin
    from qqa_plugin_sdk import PluginContext, PluginServices

    def _audit(event_type: str, payload: dict[str, Any]) -> None:
        audit(event_type, **payload)

    plugin = TitlePlugin(services=PluginServices(logger=_audit))
    return plugin.on_message(PluginContext.from_legacy(content, context)).to_legacy()



def _acl_list_try_handle(content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    action, target = parse_acl_command(str(content or '').strip())
    if action != 'list':
        return None
    return {'handled': True, 'reply': acl_summary(target), 'action': 'acl_list'}


def _safe_group_card_preview_try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    text = str(content or '').strip()
    if text not in group_card_audit.PREVIEW_COMMANDS:
        return None
    return group_card_audit.try_handle(text, context)


def _safe_weekly_control_try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    text = str(content or '').strip()
    ctx = context or {}
    weekly_controls = {'查看本周汇报状态', '生成本周汇报', '生成周报', '转发到主群', '转发周报到主群', *weekly_legion_report.WEEKLY_SETTLE_COMMANDS, *weekly_legion_report.WEEKLY_RESEND_IMAGE_COMMANDS}
    images = weekly_legion_report._extract_images(ctx.get('media'), ctx.get('message_segments') or [])
    if text in weekly_controls:
        return weekly_legion_report.try_handle(text, context)
    pending_image = weekly_legion_report.has_pending_weekly_upload_image(ctx)
    image_only = bool(images and not text)
    if not weekly_legion_report._has_explicit_weekly_mention(ctx) and not pending_image and not image_only:
        return None
    if (
        not weekly_legion_report.is_direct_weekly_subgroup_upload_command(str(ctx.get('raw_text', '') or text), text, ctx.get('message_segments') or [])
        and not (images and weekly_legion_report.has_pending_weekly_upload_intent(ctx))
        and not image_only
    ):
        return None
    return weekly_legion_report.try_handle(text, context)


def _extract_affinity_target_mentions(context: dict[str, Any]) -> list[dict[str, str]]:
    targets: list[dict[str, str]] = []
    seen: set[str] = set()
    for seg in context.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq') or '').strip()
        if not qq or is_bot_user_id(qq) or qq in seen:
            continue
        seen.add(qq)
        display_name = _resolve_affinity_target_display_name(context, qq, data.get('card') or data.get('name') or data.get('display') or data.get('nickname') or qq)
        targets.append({'user_id': qq, 'display_name': display_name})
    return targets


def _clean_affinity_display_name(value: Any) -> str:
    return ' '.join(str(value or '').strip().split())[:80]


def _resolve_affinity_target_display_name(context: dict[str, Any], target_user_id: str, segment_name: Any = '') -> str:
    target = str(target_user_id or '').strip()
    segment_display = _clean_affinity_display_name(segment_name)
    if segment_display and segment_display != target:
        return segment_display
    group_id = str(context.get('group_id') or '').strip()
    if group_id and target:
        try:
            identity = get_napcat_client().get_group_member_identity(group_id, target, no_cache=False)
        except Exception as exc:
            audit('affinity_target_display_name_lookup_failed', group_id=group_id, user_id=target, error_type=exc.__class__.__name__)
            identity = {}
        if isinstance(identity, dict) and identity.get('ok'):
            resolved = _clean_affinity_display_name(identity.get('card') or identity.get('nickname'))
            if resolved and resolved != target:
                return resolved
    return segment_display or target


def _self_affinity_display_name(context: dict[str, Any], user_id: str) -> str:
    return _clean_affinity_display_name(context.get('sender_card') or context.get('display_name') or context.get('nickname') or user_id)


def _affinity_other_command_text(content: str, context: dict[str, Any]) -> str:
    text = str(content or '').strip()
    for seg in context.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        for token in (str(data.get('name') or ''), str(data.get('qq') or ''), str(data.get('display') or '')):
            token = token.strip()
            if token:
                text = text.replace(f'@{token}', '').strip()
    return ''.join(str(text or '').split())


def _safe_affinity_self_try_handle(content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    text = str(content or '').strip()
    ctx = context or {}
    user_id = str(ctx.get('user_id') or '').strip()
    if not user_id:
        return None
    if _affinity_other_command_text(text, ctx) in {'他的好感度', '查看他的好感度'}:
        mentions = _extract_affinity_target_mentions(ctx)
        if len(mentions) > 1:
            return {'handled': True, 'reply': '一次只能查一个人的好感度喵。', 'action': 'affinity_other_view_ambiguous', 'mention_sender': False}
        if not mentions:
            return {'handled': True, 'reply': '请 @一个要查询的用户喵。', 'action': 'affinity_other_view_missing_target', 'mention_sender': False}
        target = mentions[0]
        if is_affinity_external_query_protected(target['user_id']):
            return {'handled': True, 'reply': '这个用户的好感度不支持被“他的好感度”查询喵。', 'action': 'affinity_other_view_protected', 'mention_sender': False}
        return {'handled': True, 'reply': get_affinity_status_text(target['user_id'], include_score=False, display_name=target['display_name']), 'action': 'affinity_other_view', 'mention_sender': False}
    if text in {'查看我的好感度', '我的好感度'}:
        return {'handled': True, 'reply': get_affinity_status_text(user_id, include_score=False, display_name=_self_affinity_display_name(ctx, user_id)), 'action': 'affinity_self_view', 'mention_sender': False}
    if text in {'回忆', '查看回忆', '/回忆', '回忆册', '我的回忆册', '查看回忆册'}:
        return {'handled': True, 'reply': get_memory_album_text(user_id), 'action': 'affinity_memory_album'}
    if text in {'本周结算', '章节结算', '周结算'}:
        return {'handled': True, 'reply': get_weekly_settlement_text(user_id), 'action': 'affinity_weekly_settlement'}
    return None


def _safe_merit_try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    text = str(content or '').strip()
    exact_commands = {
        '我的资产', '查看我的资产', '我的功勋', '查看我的功勋', '功勋账单', '我的功勋流水', '我的仓库',
        '猫猫士多店', '猫娘道具', '猫娘道具商店', '投喂道具商店', '士多店',
        '我的资产明细', '资产明细', '我的收支明细', '收支明细', '个人资产收支', '资产收支明细', '资产流水', '我的资产流水',
        '查看军团基金流水', '军团基金流水', '查看军团基金每月流水', '军团基金每月流水', '军团基金收支', '查看军团基金收支',
        '军团基金支出', '查看军团基金支出', '基金支出', '查看基金支出', '军团基金收入', '查看军团基金收入', '基金收入', '查看基金收入',
        '查看军团基金', '军团基金', '查看分团账户', '分团账户', '查看军团经济', '军团经济',
        '查看功勋排行榜', '查看军火库订单', '发放本周干部工资',
    }
    leader_prefixes = ('扣除功勋', '完成订单', '退款订单', '取消订单')
    if text.startswith(('购买', '买', '出售', '卖')) or text.startswith('查看订单') or text.startswith(leader_prefixes) or text in exact_commands:
        return merit_system.try_handle(text, context)
    return None


def _safe_arsenal_try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    text = str(content or '').strip()
    user_id = str((context or {}).get('user_id') or '').strip()
    session = ironblood_arsenal._session(user_id) if user_id else None
    if session and str(session.get('step') or '') in {'arsenal_menu', 'product', 'shop_front', 'shop_front_series'} and (text in {'#', '0'} or text.isdigit()):
        return ironblood_arsenal.try_handle(text, context)
    exact_commands = {
        '铁血军火库', '军火库', '铁血军火库指令', '军火库指令',
        '查看商品', '军火库商品', '金币商品', '金币/金券', '我的订单', '查看我的订单',
        '订单帮助', '军火库帮助', '功勋充值',
    }
    prefixes = ('军火库订单', '确认收款', '开始处理', '完成订单', '驳回付款', '取消订单', '清除凭据', '查看订单')
    if text in exact_commands:
        return ironblood_arsenal.try_handle(text, context)
    if text.startswith(prefixes):
        return ironblood_arsenal.try_handle(text, context)
    return None


_HANDLERS: tuple[dict[str, Any], ...] = (
    {
        'name': 'help',
        'handler': help_command.try_handle,
        'source': 'help_non_at',
        'reason': 'help_non_at',
        'mention_sender': True,
    },
    {
        'name': 'join_request_admin',
        'handler': join_request_admin.try_handle,
        'source': 'join_request_admin_non_at',
        'reason': 'join_request_admin',
        'mention_sender': True,
    },
    {
        'name': 'economy',
        'handler': _economy_plugin_try_handle,
        'source': 'economy_non_at',
        'reason': 'economy',
        'mention_sender': True,
    },
    {
        'name': 'arsenal',
        'handler': _arsenal_plugin_try_handle,
        'source': 'arsenal_non_at',
        'reason': 'arsenal',
        'mention_sender': True,
    },
    {
        'name': 'deer',
        'handler': _deer_plugin_try_handle,
        'source': 'deer_non_at',
        'reason': 'deer',
        'extract_leading_mentions': True,
    },
    {
        'name': 'niuniu',
        'handler': _niuniu_plugin_try_handle,
        'source': 'niuniu_non_at',
        'reason': 'niuniu',
        'extract_leading_mentions': True,
    },
    {
        'name': 'pocket_palou',
        'handler': _pocket_palou_plugin_try_handle,
        'source': 'pocket_palou_non_at',
        'reason': 'pocket_palou',
        'extract_leading_mentions': True,
    },
    {
        'name': 'zombie',
        'handler': _zombie_plugin_try_handle,
        'source': 'zombie_non_at',
        'reason': 'zombie',
        'extract_leading_mentions': True,
    },
    {
        'name': 'farm',
        'handler': _farm_plugin_try_handle,
        'source': 'farm_non_at',
        'reason': 'farm',
        'extract_leading_mentions': True,
    },
    {
        'name': 'team_match',
        'handler': _team_match_plugin_try_handle,
        'source': 'team_match_non_at',
        'reason': 'team_match',
        'extract_leading_mentions': True,
    },
    {
        'name': 'title',
        'handler': _title_plugin_try_handle,
        'source': 'title_non_at',
        'reason': 'title',
        'extract_leading_mentions': True,
    },
    {
        'name': 'group_level',
        'handler': group_level.try_handle,
        'source': 'group_level_non_at',
        'reason': 'group_level',
        'mention_sender': True,
    },
    {
        'name': 'acl_list',
        'handler': _acl_list_try_handle,
        'source': 'acl_list_non_at',
        'reason': 'acl_list',
    },
    {
        'name': 'weekly_control',
        'handler': _safe_weekly_control_try_handle,
        'source': 'weekly_report_non_at',
        'reason': 'weekly_report',
    },
    {
        'name': 'group_card_preview',
        'handler': _safe_group_card_preview_try_handle,
        'source': 'group_card_audit_non_at',
        'reason': 'group_card_audit_preview',
    },
    {
        'name': 'affinity_self_service',
        'handler': _safe_affinity_self_try_handle,
        'source': 'affinity_self_service_non_at',
        'reason': 'affinity_self_service',
        'mention_sender': True,
    },
    {
        'name': 'wotb',
        'handler': _wotb_plugin_try_handle,
        'source': 'wotb_non_at',
        'reason': 'wotb_non_at',
        'mention_sender': True,
    },
    {
        'name': 'pdf_reader',
        'handler': pdf_reader.try_handle,
        'source': 'pdf_reader_non_at',
        'reason': 'pdf_reader',
        'mention_sender': True,
    },
    {
        'name': 'summarize',
        'handler': summarize.try_handle,
        'source': 'summarize_non_at',
        'reason': 'summarize',
        'mention_sender': True,
    },
    {
        'name': 'ping',
        'handler': ping.try_handle,
        'source': 'ping_non_at',
        'reason': 'ping',
        'mention_sender': True,
    },
    {
        'name': 'image_source_test',
        'handler': image_source_test.try_handle,
        'source': 'image_source_test_non_at',
        'reason': 'image_source_test',
        'mention_sender': True,
    },
    {
        'name': 'all_members_counter',
        'handler': all_members_counter.try_handle,
        'source': 'all_members_counter',
        'reason': 'all_members_counter',
        'mention_sender': True,
    },
)


def route(content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    ctx = context or {}
    if str(ctx.get('scene') or '') != 'group':
        return None
    for spec in _HANDLERS:
        handler = spec['handler']
        name = str(spec['name'])
        is_wotb = name == 'wotb'
        ingress_started_at = float(ctx.get('_ingress_started_at') or 0.0)
        handler_started_at = time.time()
        if is_wotb:
            audit('wotb_non_at_handler_entry', group_id=str(ctx.get('group_id') or ''), user_id=str(ctx.get('user_id') or ''), message_id=str(ctx.get('message_id') or ''), elapsed_since_ingress_ms=int((handler_started_at - ingress_started_at) * 1000) if ingress_started_at > 0 else None)
        result = handler(content, ctx)
        handler_elapsed_ms = int((time.time() - handler_started_at) * 1000)
        if is_wotb:
            audit('wotb_non_at_handler_exit', group_id=str(ctx.get('group_id') or ''), user_id=str(ctx.get('user_id') or ''), message_id=str(ctx.get('message_id') or ''), handled=bool(isinstance(result, dict) and result.get('handled')) or bool(isinstance(result, str) and result.strip()), handler_elapsed_ms=handler_elapsed_ms, elapsed_since_ingress_ms=int((time.time() - ingress_started_at) * 1000) if ingress_started_at > 0 else None)
        if isinstance(result, dict) and result.get('handled'):
            merged = dict(result)
            if is_wotb:
                merged['_handler_elapsed_ms'] = handler_elapsed_ms
            merged.setdefault('reply', '')
            merged['handled'] = True
            merged['non_at_handler'] = str(spec['name'])
            merged['source'] = str(spec['source'])
            merged['reason'] = str(spec['reason'])
            if spec.get('mention_sender') and 'mention_sender' not in merged:
                merged['mention_sender'] = True
            if spec.get('extract_leading_mentions'):
                merged['extract_leading_mentions'] = True
            return merged
        if isinstance(result, str) and result.strip():
            merged = {
                'handled': True,
                'reply': result.strip(),
                'non_at_handler': str(spec['name']),
                'source': str(spec['source']),
                'reason': str(spec['reason']),
                'mention_sender': bool(spec.get('mention_sender')),
                'extract_leading_mentions': bool(spec.get('extract_leading_mentions')),
            }
            if is_wotb:
                merged['_handler_elapsed_ms'] = handler_elapsed_ms
            return merged
    return None
