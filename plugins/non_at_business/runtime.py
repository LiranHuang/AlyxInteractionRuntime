from __future__ import annotations

import time
from typing import Any


def _audit(context: dict[str, Any], event_type: str, payload: dict[str, Any]) -> None:
    """Emit optional framework observability without affecting command routing."""
    callback = context.get('_framework_audit')
    if not callable(callback):
        return
    try:
        callback(str(event_type), **dict(payload))
    except Exception:
        # Audit transport is observability only. A failed recorder must never
        # alter selector routing or weaken an existing fail-closed decision.
        return


def _dispatch_named_plugin(name: str, content: str, context: dict[str, Any]) -> str | dict[str, Any] | None:
    """Invoke the framework dispatcher with the explicitly prepared context."""
    dispatcher = context.get('_plugin_dispatch_named')
    forwarded_context = dict(context)
    forwarded_context.pop('_framework_audit', None)
    return dispatcher(name, content, forwarded_context) if callable(dispatcher) else None


def _downstream_payload(value: Any) -> Any:
    """Copy typed-operation input without exposing local audit capability."""
    if isinstance(value, dict):
        return {
            key: _downstream_payload(item)
            for key, item in value.items()
            if key != '_framework_audit'
        }
    if isinstance(value, list):
        return [_downstream_payload(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_downstream_payload(item) for item in value)
    return value


def _named_operation(name: str, operation: str, payload: dict[str, Any], context: dict[str, Any]) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin(name, '', {
        **dict(context),
        '_qqa_internal_operation': operation,
        '_qqa_internal_payload': _downstream_payload(payload),
    })
    decision = routed.get('decision') if isinstance(routed, dict) else None
    return dict(decision) if isinstance(decision, dict) else None


def orchestrate_ingress(
    content: str,
    context: dict[str, Any] | None = None,
    *,
    chat_gate_enabled: bool = False,
    selector=None,
) -> dict[str, Any] | None:
    """Own the ordered local non-@ lane without creating a QQMA route."""
    ctx = dict(context or {})
    if str(ctx.get('scene') or '') != 'group':
        return None
    text = str(content or '')
    try:
        priority = _named_operation('wotb', 'wotb.priority_handle.v1', {'content': text, 'context': ctx}, ctx)
    except Exception as exc:
        _audit(ctx, 'wotb_auto_bind_confirm_non_at_failed', {
            'group_id': str(ctx.get('group_id') or ''),
            'user_id': str(ctx.get('user_id') or ''),
            'error': str(exc)[:300],
        })
        priority = None
    priority_result = priority.get('result') if isinstance(priority, dict) else None
    if isinstance(priority_result, dict) and priority_result.get('handled') is True:
        result = dict(priority_result)
        result.setdefault('source', 'wotb_auto_bind_confirm_non_at')
        _audit(ctx, 'wotb_auto_bind_confirm_non_at_detected', {
            'group_id': str(ctx.get('group_id') or ''),
            'user_id': str(ctx.get('user_id') or ''),
            'message_id': str(ctx.get('message_id') or ''),
            'content_preview': text[:80],
        })
        return {'kind': 'priority', 'result': result}

    try:
        _named_operation('team_match', 'team_match.due_task_processing.v1', {'context': ctx}, ctx)
    except Exception as exc:
        _audit(ctx, 'team_match_due_task_failed', {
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
                    _audit(ctx, 'wotb_service_unavailable_gate_closed', {'group_id': str(ctx.get('group_id') or ''), 'user_id': str(ctx.get('user_id') or '')})
                    return {'kind': 'gate', 'result': {'handled': True, 'reply': '身份验证服务暂不可用，请稍后再试。', 'source': 'wotb_chat_gate_before_non_at_injection', 'reason': 'wotb_service_unavailable_gate_closed'}}
            except Exception as exc:
                payload = {'group_id': str(ctx.get('group_id') or ''), 'user_id': str(ctx.get('user_id') or ''), 'message_id': str(ctx.get('message_id') or ''), 'error_type': exc.__class__.__name__, 'error': str(exc)[:300]}
                _audit(ctx, 'wotb_chat_gate_before_non_at_injection_failed', payload)
                _audit(ctx, 'wotb_service_error_gate_closed', payload)
                return {'kind': 'gate', 'result': {'handled': True, 'reply': '身份验证服务暂不可用，请稍后再试。', 'source': 'wotb_chat_gate_before_non_at_injection', 'reason': 'wotb_service_error_gate_closed'}}
            if gate.get('allowed') is not True:
                _audit(ctx, 'wotb_chat_gate_before_non_at_injection_checked', {
                    'group_id': str(ctx.get('group_id') or ''),
                    'user_id': str(ctx.get('user_id') or ''),
                    'message_id': str(ctx.get('message_id') or ''),
                    'handled': True,
                })
                return {'kind': 'gate', 'result': {'handled': True, 'reply': str(gate.get('reply') or ''), 'source': 'wotb_chat_gate_before_non_at_injection', 'reason': 'wotb_chat_gate_before_non_at_injection'}}

    local = route(text, ctx, selector=selector)
    if isinstance(local, dict) and local.get('handled') is True:
        return {'kind': 'local', 'result': dict(local)}
    return None


def route(content: str, context: dict[str, Any] | None = None, *, selector=None) -> dict[str, Any] | None:
    """Ask the host-owned manifest registry to select one local command."""
    ctx = dict(context or {})
    if str(ctx.get('scene') or '') != 'group' or not callable(selector):
        return None
    result = selector(str(content or ''), ctx)
    if isinstance(result, dict) and result.get('_non_at_terminal') is True:
        return None
    if not (isinstance(result, dict) and result.get('handled') is True):
        return None
    prefix = str(result.get('_timing_audit_prefix') or '')
    if prefix:
        ingress_started_at = float(ctx.get('_ingress_started_at') or 0.0)
        _audit(ctx, f'{prefix}_outbound_prepare', {
            'group_id': str(ctx.get('group_id') or ''),
            'user_id': str(ctx.get('user_id') or ''),
            'message_id': str(ctx.get('message_id') or ''),
            'handler_elapsed_ms': result.get('_handler_elapsed_ms'),
            'elapsed_since_ingress_ms': int((time.time() - ingress_started_at) * 1000) if ingress_started_at > 0 else None,
        })
    return dict(result)
