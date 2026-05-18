from __future__ import annotations

from collections.abc import Callable
from typing import Any

from qq_agent_service.app.acl import acl_summary, parse_acl_command
from qq_agent_service.skills import all_members_counter, deer_checkin, group_card_audit, group_level, help_command, image_source_test, ironblood_farm, item_usage, join_request_admin, merit_system, niuniu_duel, pdf_reader, ping, random_reply_admin, summarize, tank_stats, team_match, weekly_legion_report, wotb_stats, zombie_base

Handler = Callable[[str, dict[str, Any] | None], str | dict[str, Any] | None]


def _acl_list_try_handle(content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    action, target, _ = parse_acl_command(str(content or '').strip())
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
    weekly_controls = {'查看本周汇报状态', '生成本周汇报', '生成周报', '转发到主群', '转发周报到主群', '结算本周功勋奖励'}
    images = weekly_legion_report._extract_images(ctx.get('media'), ctx.get('message_segments') or [])
    if (
        text not in weekly_controls
        and not weekly_legion_report.is_direct_weekly_subgroup_upload_command(str(ctx.get('raw_text', '') or text), text, ctx.get('message_segments') or [])
        and not (images and weekly_legion_report.has_pending_weekly_upload_intent(ctx))
    ):
        return None
    return weekly_legion_report.try_handle(text, context)


def _safe_merit_try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    text = str(content or '').strip()
    exact_commands = {
        '我的资产', '查看我的资产', '我的功勋', '查看我的功勋', '功勋账单', '我的功勋流水', '我的仓库',
        '铁血军火库', '军火库', '查看商品', '我的订单', '查看我的订单',
        '查看军团基金流水', '军团基金流水', '查看军团基金每月流水', '军团基金每月流水', '军团基金收支', '查看军团基金收支',
        '查看军团基金', '军团基金', '查看分团账户', '分团账户', '查看军团经济', '军团经济',
        '查看功勋排行榜', '查看军火库订单', '发放本周干部工资',
    }
    leader_prefixes = ('扣除功勋', '完成订单', '退款订单', '取消订单')
    if text.startswith('查看订单') or text.startswith(leader_prefixes) or text in exact_commands:
        return merit_system.try_handle(text, context)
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
        'name': 'random_reply_admin',
        'handler': random_reply_admin.try_handle,
        'source': 'random_reply_admin_non_at',
        'reason': 'random_reply_admin',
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
        'name': 'deer_checkin',
        'handler': deer_checkin.try_handle,
        'source': 'deer_checkin_non_at',
        'reason': 'deer_checkin',
        'extract_leading_mentions': True,
    },
    {
        'name': 'item_usage',
        'handler': item_usage.try_handle,
        'source': 'item_usage_non_at',
        'reason': 'item_usage',
        'mention_sender': True,
    },
    {
        'name': 'niuniu_duel',
        'handler': niuniu_duel.try_handle,
        'source': 'niuniu_duel_non_at',
        'reason': 'niuniu_duel',
    },
    {
        'name': 'group_level',
        'handler': group_level.try_handle,
        'source': 'group_level_non_at',
        'reason': 'group_level',
        'mention_sender': True,
    },
    {
        'name': 'team_match',
        'handler': team_match.try_handle,
        'source': 'team_match_non_at',
        'reason': 'team_match',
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
        'name': 'merit_self_service',
        'handler': _safe_merit_try_handle,
        'source': 'merit_system_non_at',
        'reason': 'merit_system',
        'mention_sender': True,
    },
    {
        'name': 'zombie_base',
        'handler': zombie_base.try_handle,
        'source': 'zombie_base_non_at',
        'reason': 'zombie_base',
    },
    {
        'name': 'ironblood_farm',
        'handler': ironblood_farm.try_handle,
        'source': 'ironblood_farm_non_at',
        'reason': 'ironblood_farm',
    },
    {
        'name': 'tank_stats',
        'handler': tank_stats.try_handle,
        'source': 'tank_stats_non_at',
        'reason': 'tank_stats',
        'mention_sender': True,
    },
    {
        'name': 'wotb',
        'handler': wotb_stats.try_handle,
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
        result = handler(content, ctx)
        if isinstance(result, dict) and result.get('handled'):
            merged = dict(result)
            merged.setdefault('reply', '')
            merged['handled'] = True
            merged['non_at_handler'] = str(spec['name'])
            merged['source'] = str(spec['source'])
            merged['reason'] = str(spec['reason'])
            if spec.get('mention_sender'):
                merged['mention_sender'] = True
            if spec.get('extract_leading_mentions'):
                merged['extract_leading_mentions'] = True
            return merged
        if isinstance(result, str) and result.strip():
            return {
                'handled': True,
                'reply': result.strip(),
                'non_at_handler': str(spec['name']),
                'source': str(spec['source']),
                'reason': str(spec['reason']),
                'mention_sender': bool(spec.get('mention_sender')),
                'extract_leading_mentions': bool(spec.get('extract_leading_mentions')),
            }
    return None
