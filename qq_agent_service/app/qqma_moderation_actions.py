from __future__ import annotations

import re
from typing import Any

from qq_agent_service.app.acl import is_deputy_or_above
from qq_agent_service.app.audit_logger import audit, preview_text, safe_group_id, safe_user_id
from qq_agent_service.app.napcat_client import get_napcat_client

ALLOWED_ACTIONS = {'recall', 'mute', 'kick'}
MAX_ACTIONS = 3
MAX_MUTE_SECONDS = 3 * 24 * 60 * 60


def _digits(value: Any) -> str:
    text = str(value or '').strip()
    return text if re.fullmatch(r'\d{5,20}', text) else ''


def _message_id(value: Any) -> str:
    text = str(value or '').strip()
    return text if re.fullmatch(r'[A-Za-z0-9_.:-]{1,120}', text) else ''


def _duration_seconds(value: Any) -> int:
    try:
        seconds = int(value or 0)
    except Exception:
        seconds = 0
    return max(0, min(MAX_MUTE_SECONDS, seconds))


def normalize_moderation_actions(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    for raw in value:
        if not isinstance(raw, dict):
            continue
        action = str(raw.get('action') or raw.get('type') or '').strip().lower()
        if action in {'delete', 'withdraw'}:
            action = 'recall'
        if action in {'ban', 'group_ban', 'silence'}:
            action = 'mute'
        if action not in ALLOWED_ACTIONS:
            continue
        target_user_id = _digits(raw.get('target_user_id') or raw.get('user_id') or raw.get('target'))
        evidence_message_id = _message_id(raw.get('evidence_message_id') or raw.get('message_id') or raw.get('target_message_id'))
        duration_seconds = _duration_seconds(raw.get('duration_seconds') or raw.get('duration') or raw.get('seconds'))
        reason = preview_text(raw.get('reason') or raw.get('violation') or '', 160)
        category = preview_text(raw.get('category') or raw.get('violation_category') or '', 80)
        item: dict[str, Any] = {'action': action, 'reason': reason, 'category': category}
        if target_user_id:
            item['target_user_id'] = target_user_id
        if evidence_message_id:
            item['evidence_message_id'] = evidence_message_id
        if action == 'mute':
            item['duration_seconds'] = duration_seconds or 10 * 60
        out.append(item)
        if len(out) >= MAX_ACTIONS:
            break
    return out


def _target_is_protected(group_id: str, target_user_id: str) -> tuple[bool, str]:
    if is_deputy_or_above(target_user_id):
        return True, 'acl_deputy_or_above'
    try:
        identity = get_napcat_client().get_group_member_identity(group_id, target_user_id, no_cache=False)
    except Exception as exc:
        audit('qqma_moderation_member_identity_failed', group_id=safe_group_id(group_id), user_id=safe_user_id(target_user_id), error_type=exc.__class__.__name__)
        return False, ''
    role = str(identity.get('role') or identity.get('group_role') or '').strip().lower() if isinstance(identity, dict) else ''
    if role in {'owner', 'admin', 'administrator'}:
        return True, f'group_role:{role}'
    return False, ''


def apply_qqma_moderation_actions(
    actions: Any,
    *,
    group_id: str,
    source_user_id: str = '',
    source_message_id: str = '',
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    gid = _digits(group_id)
    normalized = normalize_moderation_actions(actions)
    results: list[dict[str, Any]] = []
    if not normalized:
        return results
    for action in normalized:
        kind = str(action.get('action') or '')
        target_user_id = _digits(action.get('target_user_id'))
        evidence_message_id = _message_id(action.get('evidence_message_id') or source_message_id)
        result: dict[str, Any] = {
            'action': kind,
            'group_id': gid,
            'target_user_id': target_user_id,
            'evidence_message_id': evidence_message_id,
            'ok': False,
            'skipped': False,
            'reason': '',
        }
        if not gid:
            result.update({'skipped': True, 'reason': 'missing_group_id'})
            results.append(result)
            continue
        if kind in {'mute', 'kick'} and not target_user_id:
            result.update({'skipped': True, 'reason': 'missing_target_user_id'})
            results.append(result)
            continue
        if kind == 'recall' and not evidence_message_id:
            result.update({'skipped': True, 'reason': 'missing_evidence_message_id'})
            results.append(result)
            continue
        if target_user_id and source_user_id and target_user_id == str(source_user_id or '').strip() and is_deputy_or_above(target_user_id):
            result.update({'skipped': True, 'reason': 'protected_source_user'})
            results.append(result)
            continue
        if dry_run:
            result.update({'ok': True, 'skipped': True, 'reason': 'dry_run'})
            results.append(result)
            continue
        if target_user_id:
            protected, protected_reason = _target_is_protected(gid, target_user_id)
            if protected:
                result.update({'skipped': True, 'reason': protected_reason})
                results.append(result)
                continue
        client = get_napcat_client()
        if kind == 'recall':
            api_result = client.delete_msg(evidence_message_id)
        elif kind == 'mute':
            duration = _duration_seconds(action.get('duration_seconds')) or 10 * 60
            result['duration_seconds'] = duration
            api_result = client.set_group_ban(gid, target_user_id, duration)
        elif kind == 'kick':
            api_result = client.call_api('set_group_kick', {'group_id': int(gid), 'user_id': int(target_user_id), 'reject_add_request': False}, timeout=12)
        else:
            result.update({'skipped': True, 'reason': 'unknown_action'})
            results.append(result)
            continue
        result.update({
            'ok': bool(api_result.get('ok')) if isinstance(api_result, dict) else False,
            'reason': '' if isinstance(api_result, dict) and api_result.get('ok') else 'napcat_api_failed',
            'status_code': api_result.get('status_code') if isinstance(api_result, dict) else 0,
            'retcode': ((api_result.get('body') or {}) if isinstance(api_result, dict) else {}).get('retcode'),
        })
        results.append(result)
    for item in results:
        audit(
            'qqma_moderation_action_applied',
            group_id=safe_group_id(item.get('group_id')),
            source_user_id=safe_user_id(source_user_id),
            source_message_id=str(source_message_id or ''),
            action=str(item.get('action') or ''),
            target_user_id=safe_user_id(item.get('target_user_id')),
            evidence_message_id=str(item.get('evidence_message_id') or ''),
            ok=bool(item.get('ok')),
            skipped=bool(item.get('skipped')),
            reason=str(item.get('reason') or ''),
            duration_seconds=int(item.get('duration_seconds') or 0),
            status_code=int(item.get('status_code') or 0),
            retcode=item.get('retcode'),
        )
    return results
