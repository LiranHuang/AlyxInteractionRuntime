from __future__ import annotations

import time
from typing import Any

from qq_agent_service.app.audit_logger import audit

from qq_agent_service.app.acl import acl_summary, parse_acl_command
from qq_agent_service.app.snowluma_account_runtime import is_bot_user_id
from qq_agent_service.app.snowluma_client import get_snowluma_client
from qq_agent_service.app.user_profile_service import get_affinity_status_text, get_memory_album_text, get_weekly_settlement_text, is_affinity_external_query_protected

def _acl_list_try_handle(content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    action, target = parse_acl_command(str(content or '').strip())
    if action != 'list':
        return None
    return {'handled': True, 'reply': acl_summary(target), 'action': 'acl_list'}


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
            identity = get_snowluma_client().get_group_member_identity(group_id, target, no_cache=False)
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


def _configured_named_plugin(name: str, content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    dispatcher = (context or {}).get('_plugin_dispatch_named')
    return dispatcher(name, content, context) if callable(dispatcher) else None


def _named_handler(name: str):
    return lambda content, context: _configured_named_plugin(name, content, context)


def _named_operation(name: str, operation: str, payload: dict[str, Any], context: dict[str, Any]) -> dict[str, Any] | None:
    routed = _configured_named_plugin(name, '', {
        **dict(context),
        '_qqa_internal_operation': operation,
        '_qqa_internal_payload': dict(payload),
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    return dict(decision) if isinstance(decision, dict) else None


def orchestrate_ingress(content: str, context: dict[str, Any] | None = None, *, chat_gate_enabled: bool = False) -> dict[str, Any] | None:
    """Own the ordered local non-@ lane without creating a QQMA route."""
    ctx = dict(context or {})
    if str(ctx.get('scene') or '') != 'group':
        return None
    text = str(content or '')
    try:
        priority = _named_operation('wotb', 'wotb.priority_handle.v1', {'content': text, 'context': ctx}, ctx)
    except Exception as exc:
        audit('wotb_auto_bind_confirm_non_at_failed', {
            'group_id': str(ctx.get('group_id') or ''),
            'user_id': str(ctx.get('user_id') or ''),
            'error': str(exc)[:300],
        })
        priority = None
    priority_result = priority.get('result') if isinstance(priority, dict) else None
    if isinstance(priority_result, dict) and priority_result.get('handled') is True:
        return {'kind': 'priority', 'result': dict(priority_result)}

    try:
        _named_operation('team_match', 'team_match.due_task_processing.v1', {'context': ctx}, ctx)
    except Exception as exc:
        audit('team_match_due_task_failed', {
            'group_id': str(ctx.get('group_id') or ''),
            'user_id': str(ctx.get('user_id') or ''),
            'error': str(exc)[:300],
        })

    if chat_gate_enabled:
        classifier = _named_operation('niuniu', 'niuniu.injection_command_classification.v1', {'text': text, 'context': ctx}, ctx)
        if isinstance(classifier, dict) and classifier.get('is_injection_command') is True:
            try:
                gate_decision = _named_operation('wotb', 'wotb.chat_gate_identity_check.v1', {'context': ctx, 'content': text}, ctx)
                if isinstance(gate_decision, dict) and gate_decision.get('outcome') == 'failed':
                    raise RuntimeError(str(gate_decision.get('error') or 'wotb_gate_failed'))
                gate = gate_decision.get('gate') if isinstance(gate_decision, dict) else None
                if not isinstance(gate, dict) or not isinstance(gate.get('allowed'), bool):
                    audit('wotb_service_unavailable_gate_closed', {'group_id': str(ctx.get('group_id') or ''), 'user_id': str(ctx.get('user_id') or '')})
                    return {'kind': 'gate', 'result': {'handled': True, 'reply': '身份验证服务暂不可用，请稍后再试。', 'reason': 'wotb_service_unavailable_gate_closed'}}
            except Exception as exc:
                payload = {'group_id': str(ctx.get('group_id') or ''), 'user_id': str(ctx.get('user_id') or ''), 'message_id': str(ctx.get('message_id') or ''), 'error_type': exc.__class__.__name__, 'error': str(exc)[:300]}
                audit('wotb_chat_gate_before_non_at_injection_failed', payload)
                audit('wotb_service_error_gate_closed', payload)
                return {'kind': 'gate', 'result': {'handled': True, 'reply': '身份验证服务暂不可用，请稍后再试。', 'reason': 'wotb_service_error_gate_closed'}}
            if gate.get('allowed') is not True:
                return {'kind': 'gate', 'result': {'handled': True, 'reply': str(gate.get('reply') or ''), 'reason': 'wotb_chat_gate_before_non_at_injection'}}

    local = route(text, ctx)
    if isinstance(local, dict) and local.get('handled') is True:
        return {'kind': 'local', 'result': dict(local)}
    return None


_HANDLERS: tuple[dict[str, Any], ...] = (
    {
        'name': 'help',
        'handler': lambda content, context: _configured_named_plugin('help', content, context),
        'source': 'help_non_at',
        'reason': 'help_non_at',
        'mention_sender': True,
    },
    {
        'name': 'join_request_admin',
        'handler': _named_handler('join_request_admin'),
        'source': 'join_request_admin_non_at',
        'reason': 'join_request_admin',
        'mention_sender': True,
    },
    {
        'name': 'economy',
        'handler': _named_handler('economy'),
        'source': 'economy_non_at',
        'reason': 'economy',
        'mention_sender': True,
    },
    {
        'name': 'arsenal',
        'handler': _named_handler('arsenal'),
        'source': 'arsenal_non_at',
        'reason': 'arsenal',
        'mention_sender': True,
    },
    {
        'name': 'deer',
        'handler': _named_handler('deer'),
        'source': 'deer_non_at',
        'reason': 'deer',
        'extract_leading_mentions': True,
    },
    {
        'name': 'niuniu',
        'handler': _named_handler('niuniu'),
        'source': 'niuniu_non_at',
        'reason': 'niuniu',
        'extract_leading_mentions': True,
    },
    {
        'name': 'pocket_palou',
        'handler': _named_handler('pocket_palou'),
        'source': 'pocket_palou_non_at',
        'reason': 'pocket_palou',
        'extract_leading_mentions': True,
    },
    {
        'name': 'zombie',
        'handler': _named_handler('zombie'),
        'source': 'zombie_non_at',
        'reason': 'zombie',
        'extract_leading_mentions': True,
    },
    {
        'name': 'farm',
        'handler': _named_handler('farm'),
        'source': 'farm_non_at',
        'reason': 'farm',
        'extract_leading_mentions': True,
    },
    {
        'name': 'team_match',
        'handler': lambda content, context: _configured_named_plugin('team_match', content, context),
        'source': 'team_match_non_at',
        'reason': 'team_match',
        'extract_leading_mentions': True,
    },
    {
        'name': 'title',
        'handler': _named_handler('title'),
        'source': 'title_non_at',
        'reason': 'title',
        'extract_leading_mentions': True,
    },
    {
        'name': 'group_level',
        'handler': _named_handler('group_level'),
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
        'handler': _named_handler('weekly_legion_report'),
        'source': 'weekly_report_non_at',
        'reason': 'weekly_report',
    },
    {
        'name': 'group_card_preview',
        'handler': _named_handler('group_card_audit'),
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
        'handler': lambda content, context: _configured_named_plugin('wotb', content, context),
        'source': 'wotb_non_at',
        'reason': 'wotb_non_at',
        'mention_sender': True,
    },
    {
        'name': 'pdf_reader',
        'handler': _named_handler('pdf_reader'),
        'source': 'pdf_reader_non_at',
        'reason': 'pdf_reader',
        'mention_sender': True,
    },
    {
        'name': 'summarize',
        'handler': _named_handler('summarize'),
        'source': 'summarize_non_at',
        'reason': 'summarize',
        'mention_sender': True,
    },
    {
        'name': 'ping',
        'handler': _named_handler('ping'),
        'source': 'ping_non_at',
        'reason': 'ping',
        'mention_sender': True,
    },
    {
        'name': 'image_source_test',
        'handler': _named_handler('image_source_test'),
        'source': 'image_source_test_non_at',
        'reason': 'image_source_test',
        'mention_sender': True,
    },
    {
        'name': 'all_members_counter',
        'handler': _named_handler('all_members_counter'),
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
