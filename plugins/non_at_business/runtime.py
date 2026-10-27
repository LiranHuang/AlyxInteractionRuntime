from __future__ import annotations

import time
from typing import Any

class _AffinitySelfServiceFailure(RuntimeError):
    """Stop this non-@ selector pass when its canonical service is unavailable."""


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


def _acl_admin_command_candidate(content: str) -> bool:
    text = str(content or '').strip()
    return text.startswith(('干部列表', '干部天团', '授权团长', '授权副团长', '撤销团长', '撤销副团长'))


def _acl_admin_try_handle(content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    ctx = dict(context or {})
    if not callable(ctx.get('_plugin_dispatch_named')):
        return None
    classified = _named_operation('acl_admin', 'acl_admin.classify_command.v1', {'content': str(content or '')}, ctx)
    if classified == {'outcome': 'pass'}:
        return None
    if classified != {'outcome': 'recognized'}:
        if not _acl_admin_command_candidate(content):
            return None
        return {'handled': True, 'reply': '权限管理功能暂不可用，请稍后再试喵。', 'action': 'acl_list_unavailable'}
    decision = _named_operation('acl_admin', 'acl_admin.handle_command.v1', {
        'content': str(content or ''),
        'actor_user_id': str(ctx.get('user_id') or ''),
        'message_segments': list(ctx.get('message_segments') or []),
        'bot_self_id': str(ctx.get('bot_self_id') or ''),
        'allowed_actions': ['list'],
    }, ctx)
    if (
        isinstance(decision, dict)
        and set(decision) == {'outcome', 'reply', 'audit_events'}
        and decision.get('outcome') == 'handled'
        and isinstance(decision.get('reply'), str)
        and isinstance(decision.get('audit_events'), list)
    ):
        return {'handled': True, 'reply': str(decision['reply']), 'action': 'acl_list'}
    return {'handled': True, 'reply': '权限管理功能暂不可用，请稍后再试喵。', 'action': 'acl_list_unavailable'}


def _affinity_self_service_try_handle(content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Forward the non-@ affinity lane to its persona-owned typed operation."""
    ctx = dict(context or {})
    # ``route`` is also the plugin-owned selector API used by bounded callers
    # outside the application ingress.  Only the app ingress can provide the
    # named-plugin dispatcher required to reach the Persona owner.  Its absence
    # is therefore not a Persona service failure and must not block later
    # independent selectors.  Once the dispatcher exists, its result remains
    # fail-closed below: missing, failed, or malformed Persona receipts stop
    # this selector pass rather than falling through to another owner.
    if not callable(ctx.get('_plugin_dispatch_named')):
        return None
    payload = {
        'content': str(content or ''),
        'user_id': str(ctx.get('user_id') or ''),
        'group_id': str(ctx.get('group_id') or ''),
        'sender_card': str(ctx.get('sender_card') or ''),
        'display_name': str(ctx.get('display_name') or ''),
        'nickname': str(ctx.get('nickname') or ''),
        'message_segments': list(ctx.get('message_segments') or []),
    }
    decision = _named_operation('persona_progression', 'persona_progression.non_at_affinity_self_service.v1', payload, ctx)
    if isinstance(decision, dict) and set(decision) == {'outcome'} and decision.get('outcome') == 'pass':
        return None
    if not isinstance(decision, dict) or set(decision) != {'outcome', 'result'} or decision.get('outcome') != 'handled':
        raise _AffinitySelfServiceFailure('persona_progression_non_at_affinity_service_unavailable')
    result = decision.get('result')
    if not isinstance(result, dict) or not {'handled', 'reply', 'action'}.issubset(result):
        raise _AffinitySelfServiceFailure('persona_progression_non_at_affinity_receipt_malformed')
    if result.get('handled') is not True or not isinstance(result.get('reply'), str) or not isinstance(result.get('action'), str) or not result['action'].strip():
        raise _AffinitySelfServiceFailure('persona_progression_non_at_affinity_receipt_malformed')
    mention_sender = result.get('mention_sender')
    if mention_sender is not None and not isinstance(mention_sender, bool):
        raise _AffinitySelfServiceFailure('persona_progression_non_at_affinity_receipt_malformed')
    if set(result) - {'handled', 'reply', 'action', 'mention_sender'}:
        raise _AffinitySelfServiceFailure('persona_progression_non_at_affinity_receipt_malformed')
    return dict(result)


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


def _configured_named_plugin(name: str, content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    """Forward an ordinary command without inheriting the ingress operation."""
    forwarded_context = dict(context or {})
    forwarded_context.pop('_qqa_internal_operation', None)
    forwarded_context.pop('_qqa_internal_payload', None)
    return _dispatch_named_plugin(name, content, forwarded_context)


def _named_handler(name: str):
    return lambda content, context: _configured_named_plugin(name, content, context)


def _named_operation(name: str, operation: str, payload: dict[str, Any], context: dict[str, Any]) -> dict[str, Any] | None:
    routed = _dispatch_named_plugin(name, '', {
        **dict(context),
        '_qqa_internal_operation': operation,
        '_qqa_internal_payload': _downstream_payload(payload),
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
        'media_first': True,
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
        'name': 'acl_admin',
        'handler': _acl_admin_try_handle,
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
        'handler': _affinity_self_service_try_handle,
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
            _audit(ctx, 'wotb_non_at_handler_entry', {'group_id': str(ctx.get('group_id') or ''), 'user_id': str(ctx.get('user_id') or ''), 'message_id': str(ctx.get('message_id') or ''), 'elapsed_since_ingress_ms': int((handler_started_at - ingress_started_at) * 1000) if ingress_started_at > 0 else None})
        result = handler(content, ctx)
        handler_elapsed_ms = int((time.time() - handler_started_at) * 1000)
        if is_wotb:
            _audit(ctx, 'wotb_non_at_handler_exit', {'group_id': str(ctx.get('group_id') or ''), 'user_id': str(ctx.get('user_id') or ''), 'message_id': str(ctx.get('message_id') or ''), 'handled': bool(isinstance(result, dict) and result.get('handled')) or bool(isinstance(result, str) and result.strip()), 'handler_elapsed_ms': handler_elapsed_ms, 'elapsed_since_ingress_ms': int((time.time() - ingress_started_at) * 1000) if ingress_started_at > 0 else None})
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
            media_first = spec.get('media_first')
            if type(media_first) is bool:
                merged['media_first'] = media_first
            else:
                merged.pop('media_first', None)
            if is_wotb:
                _audit(ctx, 'wotb_non_at_outbound_prepare', {
                    'group_id': str(ctx.get('group_id') or ''),
                    'user_id': str(ctx.get('user_id') or ''),
                    'message_id': str(ctx.get('message_id') or ''),
                    'handler_elapsed_ms': handler_elapsed_ms,
                    'elapsed_since_ingress_ms': int((time.time() - ingress_started_at) * 1000) if ingress_started_at > 0 else None,
                })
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
            media_first = spec.get('media_first')
            if type(media_first) is bool:
                merged['media_first'] = media_first
            return merged
    return None
