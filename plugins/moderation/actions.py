from __future__ import annotations

import re
from typing import Any

from alyx_interaction_runtime.app.acl import is_system_master
from alyx_interaction_runtime.app.audit_logger import audit, preview_text, safe_group_id, safe_user_id
from alyx_interaction_runtime.app.snowluma_account_runtime import active_snowluma_account_id
from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client
from alyx_interaction_runtime.app.qqbot_transport import message_transport

ALLOWED_ACTIONS = {
    'recall',
    'mute',
    'unmute',
    'kick',
    'set_group_card',
    'set_group_special_title',
    'set_essence',
    'poke',
    'niuniu_penalty',
}
MAX_ACTIONS = 8
MAX_MUTE_SECONDS = 3 * 24 * 60 * 60
GROUP_ADMIN_ACTIONS = {
    'recall', 'mute', 'unmute', 'kick', 'set_group_card', 'set_essence',
}
GROUP_OWNER_ACTIONS = {'set_group_special_title'}
GROUP_MANAGEMENT_ACTIONS = GROUP_ADMIN_ACTIONS | GROUP_OWNER_ACTIONS
NON_PRIVILEGED_ACTIONS = ALLOWED_ACTIONS - GROUP_MANAGEMENT_ACTIONS

# This capability is offered to QQMA for every group decision input (mentions and
# proactive ticks alike).  It is deliberately a schema, not a classifier: QQMA
# decides whether any action is warranted from the complete supplied context.
QQMA_GROUP_MODERATION_CAPABILITY = {
    'schema_version': 'qqma_group_moderation_v1',
    'allowed_actions': sorted(ALLOWED_ACTIONS),
    'action_fields': {
        'action': 'string',
        'target_user_id': 'QQ number when targeting a member',
        'evidence_message_id': 'source message id for recall/set_essence',
        'duration_seconds': 'mute duration, bounded by executor',
        'reason': 'evidence-based reason',
        'category': 'optional violation category',
    },
    'decision': 'QQMA may return moderation_actions=[] (or omit it) for normal chat/NO_REPLY.',
    'context_required': ['current_user_message', 'current_speaker', 'quoted_context', 'group_recent_context'],
}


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


def _bounded_text(value: Any, max_chars: int) -> str:
    return preview_text(value, max_chars).strip()


def _normalized_group_role(value: Any) -> str:
    role = str(value or '').strip().lower()
    if role in {'owner', 'group_owner', '群主'}:
        return 'owner'
    if role in {'admin', 'administrator', 'manager', '管理员', '管理'}:
        return 'admin'
    if role in {'member', '成员', '普通成员'}:
        return 'member'
    return 'unknown'


def resolve_bot_group_authority(group_id: str, *, bot_user_id: str = '') -> dict[str, Any]:
    """Resolve the active bot's real group role for prompt and execution policy."""
    gid = _digits(group_id)
    uid = _digits(bot_user_id) or _digits(active_snowluma_account_id(require_ready=False))
    base = {
        'ok': False,
        'group_id': gid,
        'bot_user_id': uid,
        'role': 'unknown',
        'can_manage_group': False,
        'allowed_actions': sorted(NON_PRIVILEGED_ACTIONS),
        'reason': '',
    }
    if not gid:
        return {**base, 'reason': 'missing_group_id'}
    if not uid:
        return {**base, 'reason': 'bot_identity_unavailable'}
    try:
        identity = get_snowluma_client().get_group_member_identity(gid, uid, no_cache=False)
    except Exception as exc:
        audit(
            'qqma_moderation_bot_group_authority_failed',
            group_id=safe_group_id(gid), bot_user_id=safe_user_id(uid),
            error_type=exc.__class__.__name__,
        )
        return {**base, 'reason': 'bot_group_role_lookup_failed'}
    role = _normalized_group_role(identity.get('role')) if isinstance(identity, dict) and identity.get('ok') else 'unknown'
    if role == 'owner':
        allowed = sorted(ALLOWED_ACTIONS)
    elif role == 'admin':
        allowed = sorted(ALLOWED_ACTIONS - GROUP_OWNER_ACTIONS)
    else:
        allowed = sorted(NON_PRIVILEGED_ACTIONS)
    ok = role != 'unknown'
    return {
        **base,
        'ok': ok,
        'role': role,
        'can_manage_group': role in {'owner', 'admin'},
        'allowed_actions': allowed,
        'reason': '' if ok else str((identity or {}).get('error') or 'bot_group_role_unavailable')[:120],
    }


def reply_user_poke(user_id: str, *, group_id: str = '', dry_run: bool = False) -> dict[str, Any]:
    """Reply to an inbound user poke through the moderation action boundary."""
    target_user_id = str(user_id or '').strip()
    target_group_id = str(group_id or '').strip()
    if dry_run:
        return {'success': True, 'dry_run': True, 'status_code': 0, 'error': '', 'error_type': ''}
    try:
        api_result = get_snowluma_client().send_poke(target_user_id, group_id=target_group_id or None)
    except Exception as exc:
        return {'success': False, 'dry_run': False, 'status_code': 0, 'error': str(exc)[:160], 'error_type': exc.__class__.__name__}
    success = (
        bool(api_result.get('ok'))
        or str(api_result.get('status', '')).lower() == 'ok'
        or int(api_result.get('status_code') or 0) == 200
    ) if isinstance(api_result, dict) else False
    return {
        'success': success,
        'dry_run': False,
        'status_code': int(api_result.get('status_code') or 0) if isinstance(api_result, dict) else 0,
        'error': str(api_result.get('error') or '')[:120] if isinstance(api_result, dict) else '',
        'error_type': '',
    }


def normalize_moderation_actions(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    valid_action_count = 0
    for raw in value:
        if not isinstance(raw, dict):
            continue
        action = str(raw.get('action') or raw.get('type') or '').strip().lower()
        if action in {'delete', 'withdraw'}:
            action = 'recall'
        if action in {'ban', 'group_ban', 'silence'}:
            action = 'mute'
        if action in {'unban', 'group_unban', '解除禁言'}:
            action = 'unmute'
        if action in {'card', 'group_card', 'set_card', 'rename', 'set_group_name_card'}:
            action = 'set_group_card'
        if action in {'title', 'special_title', 'set_title'}:
            action = 'set_group_special_title'
        if action in {'essence', 'set_essence_msg'}:
            action = 'set_essence'
        if action in {'group_poke', 'send_poke'}:
            action = 'poke'
        if action in {'niuniu_cut', 'cut_niuniu', 'alyx_niuniu_penalty'}:
            action = 'niuniu_penalty'
        if action not in ALLOWED_ACTIONS:
            continue
        target_user_id = _digits(raw.get('target_user_id') or raw.get('user_id') or raw.get('target'))
        evidence_message_id = _message_id(raw.get('evidence_message_id') or raw.get('message_id') or raw.get('target_message_id'))
        duration_seconds = _duration_seconds(raw.get('duration_seconds') or raw.get('duration') or raw.get('seconds'))
        reason = preview_text(raw.get('reason') or raw.get('violation') or '', 160)
        category = preview_text(raw.get('category') or raw.get('violation_category') or '', 80)
        item: dict[str, Any] = {'action': action, 'reason': reason, 'category': category}
        action_group_id = _digits(raw.get('group_id') or raw.get('target_group_id'))
        if action_group_id:
            item['group_id'] = action_group_id
        if target_user_id:
            item['target_user_id'] = target_user_id
        if evidence_message_id:
            item['evidence_message_id'] = evidence_message_id
        if action == 'mute':
            item['duration_seconds'] = duration_seconds or 10 * 60
        if action == 'set_group_card':
            item['card'] = _bounded_text(raw.get('card') or raw.get('group_card') or raw.get('name') or raw.get('value'), 80)
        if action == 'set_group_special_title':
            item['title'] = _bounded_text(raw.get('title') or raw.get('special_title') or raw.get('value'), 40)
            item['duration_seconds'] = int(raw.get('duration_seconds') or raw.get('duration') or -1)
        if action == 'niuniu_penalty':
            item['target_name'] = _bounded_text(raw.get('target_name') or raw.get('name') or '', 40)
            try:
                lock_rounds = int(raw.get('lock_rounds') or raw.get('rounds') or 0)
            except Exception:
                lock_rounds = 0
            item['lock_rounds'] = max(0, min(99, lock_rounds))
        valid_action_count += 1
        if len(out) < MAX_ACTIONS:
            out.append(item)
    if valid_action_count > MAX_ACTIONS:
        audit(
            'qqma_moderation_actions_truncated',
            raw_action_count=len(value),
            valid_action_count=valid_action_count,
            kept_action_count=len(out),
            dropped_valid_action_count=valid_action_count - len(out),
        )
    return out


def _target_is_protected(group_id: str, target_user_id: str) -> tuple[bool, str]:
    try:
        identity = get_snowluma_client().get_group_member_identity(group_id, target_user_id, no_cache=False)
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
    source_group_id = _digits(group_id)
    normalized = normalize_moderation_actions(actions)
    results: list[dict[str, Any]] = []
    authority_by_group: dict[str, dict[str, Any]] = {}
    if not normalized:
        return results
    for action in normalized:
        kind = str(action.get('action') or '')
        gid = _digits(action.get('group_id')) or source_group_id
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
        if source_group_id and gid != source_group_id and not is_system_master(source_user_id):
            result.update({'skipped': True, 'reason': 'cross_group_requires_system_master'})
            results.append(result)
            continue
        if kind in {'mute', 'unmute', 'kick', 'set_group_card', 'set_group_special_title', 'poke', 'niuniu_penalty'} and not target_user_id:
            result.update({'skipped': True, 'reason': 'missing_target_user_id'})
            results.append(result)
            continue
        if kind in {'recall', 'set_essence'} and not evidence_message_id:
            result.update({'skipped': True, 'reason': 'missing_evidence_message_id'})
            results.append(result)
            continue
        if kind == 'set_group_card' and not str(action.get('card') or '').strip():
            result.update({'skipped': True, 'reason': 'missing_card'})
            results.append(result)
            continue
        if kind == 'set_group_special_title' and not str(action.get('title') or '').strip():
            result.update({'skipped': True, 'reason': 'missing_title'})
            results.append(result)
            continue
        if not dry_run and kind in GROUP_MANAGEMENT_ACTIONS:
            authority = authority_by_group.setdefault(gid, resolve_bot_group_authority(gid))
            result['bot_group_role'] = str(authority.get('role') or 'unknown')
            if kind in GROUP_OWNER_ACTIONS and authority.get('role') != 'owner':
                reason = 'bot_group_permission_unavailable' if not authority.get('ok') else 'bot_group_owner_required'
                result.update({'skipped': True, 'reason': reason})
                results.append(result)
                continue
            if kind in GROUP_ADMIN_ACTIONS and authority.get('role') not in {'owner', 'admin'}:
                reason = 'bot_group_permission_unavailable' if not authority.get('ok') else 'bot_group_admin_required'
                result.update({'skipped': True, 'reason': reason})
                results.append(result)
                continue
        if dry_run:
            if kind in {'mute', 'set_group_special_title'}:
                result['duration_seconds'] = int(action.get('duration_seconds') or 0)
            if kind == 'set_group_card':
                result['card'] = str(action.get('card') or '')
            if kind == 'set_group_special_title':
                result['title'] = str(action.get('title') or '')
            if kind == 'niuniu_penalty':
                result['lock_rounds'] = int(action.get('lock_rounds') or 0)
            result.update({'ok': True, 'skipped': True, 'reason': 'dry_run'})
            results.append(result)
            continue
        if target_user_id and kind not in {'unmute', 'poke'} and not is_system_master(source_user_id):
            protected, protected_reason = _target_is_protected(gid, target_user_id)
            if protected:
                result.update({'skipped': True, 'reason': protected_reason})
                results.append(result)
                continue
        if kind == 'niuniu_penalty':
            from plugins.niuniu import runtime as niuniu_duel

            penalty = niuniu_duel.apply_alyx_moderation_penalty(
                gid,
                target_user_id,
                str(action.get('target_name') or target_user_id),
                lock_rounds=int(action.get('lock_rounds') or 0),
                reason=str(action.get('reason') or ''),
            )
            result.update({
                'ok': bool(penalty.get('ok')) if isinstance(penalty, dict) else False,
                'reason': '' if isinstance(penalty, dict) and penalty.get('ok') else str((penalty or {}).get('reason') or 'niuniu_penalty_failed'),
                'before_power': (penalty or {}).get('before_power') if isinstance(penalty, dict) else None,
                'after_power': (penalty or {}).get('after_power') if isinstance(penalty, dict) else None,
                'lock_rounds': (penalty or {}).get('lock_rounds') if isinstance(penalty, dict) else int(action.get('lock_rounds') or 0),
                'transport': 'local_niuniu',
            })
            results.append(result)
            continue
        transport_name, transport_client = message_transport(
            gid,
            is_group=True,
            snowluma_client=get_snowluma_client(),
        )
        action_transport = transport_name
        if kind == 'recall':
            api_result = (
                transport_client.delete_msg(evidence_message_id, group_id=gid)
                if transport_name == 'qqbot'
                else transport_client.delete_msg(evidence_message_id)
            )
        elif kind == 'mute':
            duration = _duration_seconds(action.get('duration_seconds')) or 10 * 60
            result['duration_seconds'] = duration
            api_result = transport_client.set_group_ban(gid, target_user_id, duration)
        elif kind == 'unmute':
            result['duration_seconds'] = 0
            api_result = transport_client.set_group_ban(gid, target_user_id, 0)
        elif kind == 'kick':
            api_result = get_snowluma_client().call_api('set_group_kick', {'group_id': int(gid), 'user_id': int(target_user_id), 'reject_add_request': False}, timeout=12)
        elif kind == 'set_group_card':
            card = str(action.get('card') or '').strip()
            result['card'] = card
            api_result = get_snowluma_client().set_group_card(gid, target_user_id, card)
        elif kind == 'set_group_special_title':
            title = str(action.get('title') or '').strip()
            duration = int(action.get('duration_seconds') or -1)
            result['title'] = title
            result['duration_seconds'] = duration
            api_result = get_snowluma_client().set_group_special_title(gid, target_user_id, title, duration)
        elif kind == 'set_essence':
            api_result = get_snowluma_client().set_essence_msg(evidence_message_id)
        elif kind == 'poke':
            api_result = get_snowluma_client().send_poke(target_user_id, gid)
        else:
            result.update({'skipped': True, 'reason': 'unknown_action'})
            results.append(result)
            continue
        result.update({
            'ok': bool(api_result.get('ok')) if isinstance(api_result, dict) else False,
            'reason': '' if isinstance(api_result, dict) and api_result.get('ok') else f'{action_transport}_api_failed',
            'transport': action_transport,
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
            bot_group_role=str(item.get('bot_group_role') or ''),
            duration_seconds=int(item.get('duration_seconds') or 0),
            status_code=int(item.get('status_code') or 0),
            retcode=item.get('retcode'),
        )
    return results
