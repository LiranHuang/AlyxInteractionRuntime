from __future__ import annotations

import ast
import concurrent.futures
import hashlib
import json
import threading
import time
import urllib.request
from typing import Any

from qq_agent_service.app import cat_feeding
from qq_agent_service.app.audit_logger import audit, cleanup_audit_events, preview_text, safe_group_id, safe_user_id
from qq_agent_service.app.napcat_client import get_napcat_client
from qq_agent_service.app.outbound_service import send_group_reply, send_private_reply
from qq_agent_service.app.division_join_notice import maybe_notify_division_leader
from qq_agent_service.app.group_recent_context_service import get_group_recent_context
from qq_agent_service.app.reply_normalizer import normalize_model_reply_with_metadata
from qq_agent_service.app.user_profile_service import apply_affinity_delta, apply_user_impression_delta, load_user_profile
from qq_agent_service.app.qqma_session_routes import DEFAULT_OBSERVE_WINDOW_MS, active_routes, expire_pending_routes_without_final, latest_turn_for_session_before, turn_for_run, update_route_cursor, extend_route_observe_window, complete_route_runs, mark_route_typing_activity, claim_route_delivery_signature, release_route_delivery_signature

STOP = threading.Event()
POLL_WAKE = threading.Event()
THREAD: threading.Thread | None = None
POLLING_AUDIT_RETENTION_SECONDS = 86_400
POLLING_AUDIT_EVENTS = {'qqma_mirror_no_active_routes'}
PRIVATE_TYPING_STATUS_MIN_INTERVAL_MS = 8_000
_TYPING_STATUS_LOCK = threading.Lock()
_TYPING_STATUS_LAST_SENT_MS: dict[str, int] = {}

SILENCE_TOKENS = {'NO_REPLY', '__NO_REPLY__'}
MACHINE_TASK_OUTPUT_SUPPRESSED_TYPES = {
    'join_request_review',
    'qqma_recharge_dispatch',
}
JOIN_REQUEST_REVIEW_DECISIONS = {'approve', 'manual_review', 'reject'}
INTERNAL_DELIVERY_STATUS_PREFIXES = (
    'no further action needed',
    'already delivered',
)
GATEWAY_INJECTED_RUNTIME_ERROR_MARKERS = (
    'auth refresh request timed out after',
)


def _is_internal_delivery_status(text: str) -> bool:
    clean = ' '.join(str(text or '').strip().lower().split())
    if not clean:
        return False
    return any(clean.startswith(prefix) for prefix in INTERNAL_DELIVERY_STATUS_PREFIXES) and 'delivered' in clean


def _looks_like_gateway_injected_runtime_error(output: dict[str, Any], text: str) -> bool:
    clean = ' '.join(str(text or '').replace('\u26a0\ufe0f', '').strip().lower().split())
    clean = clean.replace('[[reply_to:', ' [[reply_to:')
    for marker in GATEWAY_INJECTED_RUNTIME_ERROR_MARKERS:
        if marker not in clean:
            continue
        provider = str(output.get('provider') or '').strip().lower()
        model = str(output.get('model') or '').strip().lower()
        api = str(output.get('api') or '').strip().lower()
        return provider == 'openclaw' or model == 'gateway-injected' or 'openclaw' in api
    return False


def _post_json(url: str, payload: dict[str, Any], timeout_seconds: int = 20) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(url, data=body, headers={'Content-Type': 'application/json; charset=utf-8'}, method='POST')
    with urllib.request.urlopen(req, timeout=max(1, int(timeout_seconds))) as resp:
        data = json.loads(resp.read().decode('utf-8', errors='replace'))
    return data if isinstance(data, dict) else {}



def _private_delivery_signature(user_id: str, text: str) -> str:
    clean = ' '.join(str(text or '').strip().split())
    if not clean:
        return ''
    return hashlib.sha256(f"private:{str(user_id or '').strip()}:{clean}".encode('utf-8')).hexdigest()[:20]


def _group_media_delivery_signature(group_id: str, output_id: str, text: str) -> str:
    clean = ' '.join(str(text or '').strip().split())
    if 'MEDIA:' not in clean:
        return ''
    key = str(output_id or '').strip() or clean
    return hashlib.sha256(f"group-media:{str(group_id or '').strip()}:{key}".encode('utf-8')).hexdigest()[:20]

def _send_private_typing_status(user_id: str | None, *, route_key: str = '', session_id: str = '', dry_run: bool = False, min_interval_ms: int = PRIVATE_TYPING_STATUS_MIN_INTERVAL_MS) -> bool:
    uid = str(user_id or '').strip()
    if not uid or not uid.isdigit():
        audit('private_typing_status_skipped', route_key=route_key, session_id=session_id, reason='invalid_user_id', user_id=safe_user_id(uid))
        return False
    throttle_key = str(route_key or f'private:{uid}').strip()
    now_ms = int(time.time() * 1000)
    with _TYPING_STATUS_LOCK:
        last_sent_ms = int(_TYPING_STATUS_LAST_SENT_MS.get(throttle_key) or 0)
        if last_sent_ms and now_ms - last_sent_ms < max(1_000, int(min_interval_ms or PRIVATE_TYPING_STATUS_MIN_INTERVAL_MS)):
            audit('private_typing_status_throttled', route_key=route_key, session_id=session_id, user_id=safe_user_id(uid), last_sent_age_ms=now_ms - last_sent_ms)
            return True
    if dry_run:
        audit('private_typing_status_dry_run', route_key=route_key, session_id=session_id, user_id=safe_user_id(uid))
        return True
    try:
        result = get_napcat_client().set_input_status(uid, event_type=1)
        success = bool(result.get('ok'))
        skipped = bool(result.get('skipped', False))
        if success and not skipped:
            with _TYPING_STATUS_LOCK:
                _TYPING_STATUS_LAST_SENT_MS[throttle_key] = int(time.time() * 1000)
        audit('private_typing_status_sent', route_key=route_key, session_id=session_id, user_id=safe_user_id(uid), success=success, skipped=skipped, status_code=int(result.get('status_code') or 0), error=str(result.get('error') or '')[:80])
        return success
    except Exception as exc:
        audit('private_typing_status_failed', route_key=route_key, session_id=session_id, user_id=safe_user_id(uid), error_type=exc.__class__.__name__, error_message=str(exc)[:160])
        return False


def _append_billing_note(text: str, turn_context: dict[str, Any] | None, metadata: dict[str, Any] | None = None) -> str:
    ctx = turn_context if isinstance(turn_context, dict) else {}
    meta = metadata if isinstance(metadata, dict) else {}
    note = str(ctx.get('billing_note') or '').strip()
    clean = str(text or '').strip()
    if not note or not clean or clean in SILENCE_TOKENS or note in clean:
        return clean
    billed_uid = str(ctx.get('speaker_user_id') or '').strip()
    reply_uid = str(meta.get('user_id') or '').strip()
    # Billing notes describe the actual user charged before QQMA ran. In shared
    # group sessions, old/run-less outputs can carry a different QQMA JSON
    # user_id than the turn whose quota note was found. Never display another
    # user's balance under the current reply.
    if billed_uid and reply_uid and billed_uid != reply_uid:
        audit('qqma_billing_note_user_mismatch_suppressed', billed_user_id=safe_user_id(billed_uid), reply_user_id=safe_user_id(reply_uid), billing_note_preview=preview_text(note, 120))
        return clean
    return f'{clean}\n（{note}）'


def _delivery_status_unknown(sent: dict[str, Any] | None) -> bool:
    return isinstance(sent, dict) and (bool(sent.get('delivery_status_unknown')) or str(sent.get('delivery_status') or '').strip() == 'unknown')


def _normalized_output(output: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    raw = output.get('text') or output.get('reply') or ''
    normalized = normalize_model_reply_with_metadata(raw)
    text = str(normalized.get('reply') or '').strip()
    metadata = normalized.get('metadata') if isinstance(normalized.get('metadata'), dict) else {}
    if text in SILENCE_TOKENS or _is_internal_delivery_status(text) or _looks_like_gateway_injected_runtime_error(output, text):
        return '', metadata
    return text, metadata


def _jsonish_object(text: str) -> dict[str, Any] | None:
    value = str(text or '').strip()
    if not (value.startswith('{') and value.endswith('}')):
        return None
    try:
        parsed = json.loads(value)
    except Exception:
        try:
            parsed = ast.literal_eval(value)
        except Exception:
            return None
    return parsed if isinstance(parsed, dict) else None


def _looks_like_join_request_review_machine_output(text: str) -> bool:
    payload = _jsonish_object(text)
    if not isinstance(payload, dict):
        return False
    if any(key in payload for key in ('reply', 'user_id', 'safety', 'affinity', 'item_changes')):
        return False
    decision = str(payload.get('suggested_decision') or '').strip().lower()
    if decision not in JOIN_REQUEST_REVIEW_DECISIONS:
        return False
    if not isinstance(payload.get('parsed'), dict):
        return False
    if 'confidence' not in payload:
        return False
    return any(key in payload for key in ('risk_flags', 'recommended_card', 'reason'))


def _apply_output_affinity(metadata: dict[str, Any], route: dict[str, Any], output: dict[str, Any], speaker_user_id: str) -> dict[str, Any]:
    affinity = metadata.get('affinity') if isinstance(metadata.get('affinity'), dict) else None
    uid = str(speaker_user_id or route.get('user_id') or '').strip()
    if not affinity or not uid:
        return {'updated': False, 'reason': 'missing_affinity_or_user'}
    original_chapter_progress_delta = affinity.get('chapter_progress_delta', affinity.get('progress_delta', None))
    suppressed_reason = ''
    item_targets = cat_feeding.item_story_targets_from_changes(metadata.get('item_changes'))
    if item_targets and (affinity.get('chapter_progress_delta') is not None or affinity.get('progress_delta') is not None):
        try:
            current_profile = load_user_profile(uid)
            current_aff = current_profile.get('affinity') if isinstance(current_profile.get('affinity'), dict) else {}
            current_chapter = int(current_aff.get('chapter', 1) or 1)
            current_progress = int(current_aff.get('chapter_progress', 0) or 0)
        except Exception:
            current_chapter = 1
            current_progress = 0
        story_decision = cat_feeding.item_story_progress_decision(metadata.get('item_changes'), current_progress=current_progress)
        if not bool(story_decision.get('allowed')):
            affinity['chapter_progress_delta'] = None
            affinity['progress_delta'] = None
            affinity['scene_id'] = ''
            suppressed_reason = str(story_decision.get('reason') or 'item_story_target_blocked')
            audit('qqma_mirror_affinity_item_story_progress_suppressed', user_id=safe_user_id(uid), current_chapter=current_chapter, current_progress=current_progress, reason=suppressed_reason, item_targets=story_decision.get('targets'))
    ret = apply_affinity_delta(
        user_id=uid,
        delta=affinity.get('delta', affinity.get('delta_affinity', 0)),
        delta_affinity=affinity.get('delta_affinity', affinity.get('delta', 0)),
        delta_trust=affinity.get('delta_trust', 0),
        event_type=str(affinity.get('event_type', 'casual') or 'casual'),
        scene_id=str(affinity.get('scene_id', '') or ''),
        branch_flag=str(affinity.get('branch_flag', '') or ''),
        chapter_progress_delta=affinity.get('chapter_progress_delta', affinity.get('progress_delta', None)),
        confidence=affinity.get('confidence', 0.5),
        reason_tag=str(affinity.get('reason_tag', 'unclear') or 'unclear'),
        reason=str(affinity.get('reason', '') or ''),
        key_memory=str(affinity.get('key_memory', '') or ''),
        key_memories=affinity.get('key_memories') if isinstance(affinity.get('key_memories'), list) else [],
        group_id=str(route.get('group_id') or ''),
        message_id=str(output.get('id') or output.get('run_id') or ''),
    )
    ret['received_chapter_progress_delta'] = original_chapter_progress_delta
    ret['suppressed_reason'] = suppressed_reason
    return ret




def _apply_output_impression(metadata: dict[str, Any], route: dict[str, Any], output: dict[str, Any], speaker_user_id: str) -> dict[str, Any]:
    impression = metadata.get('impression') if isinstance(metadata.get('impression'), dict) else None
    uid = str(speaker_user_id or route.get('user_id') or '').strip()
    if not impression or not uid:
        return {'updated': False, 'reason': 'missing_impression_or_user'}
    return apply_user_impression_delta(
        user_id=uid,
        impression=impression,
        group_id=str(route.get('group_id') or ''),
        message_id=str(output.get('id') or output.get('run_id') or ''),
        source='qqma_mirror_reply',
    )


def _apply_output_profile_metadata(metadata: dict[str, Any], route: dict[str, Any], output: dict[str, Any], speaker_user_id: str) -> dict[str, dict[str, Any]]:
    route_key = str(route.get('route_key') or '')
    session_id = str(route.get('session_id') or '')
    output_id = str(output.get('id') or '')
    affinity_ret = _apply_output_affinity(metadata, route, output, speaker_user_id)
    audit('qqma_mirror_affinity_applied', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(speaker_user_id), updated=bool(affinity_ret.get('updated', False)), reason=str(affinity_ret.get('reason', '') or ''), new_score=affinity_ret.get('new_score'), received_chapter_progress_delta=affinity_ret.get('received_chapter_progress_delta'), final_chapter_progress_delta=affinity_ret.get('chapter_progress_delta'), suppressed_reason=str(affinity_ret.get('suppressed_reason') or ''))
    impression_ret = _apply_output_impression(metadata, route, output, speaker_user_id)
    audit('qqma_mirror_impression_applied', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(speaker_user_id), updated=bool(impression_ret.get('updated', False)), reason=str(impression_ret.get('reason', '') or ''), md_path=str(impression_ret.get('md_path') or ''))
    return {'affinity': affinity_ret, 'impression': impression_ret}


def _speaker_user_id(output: dict[str, Any], route: dict[str, Any], metadata: dict[str, Any] | None = None, turn: dict[str, Any] | None = None) -> str:
    # Main path: prefer QQMA JSON user_id; fallback to recorded turn speaker for
    # non-observed turns so direct-path @ and affinity display stay stable.
    uid = str((metadata or {}).get('user_id') or '').strip()
    if uid:
        return uid
    ctx = turn if isinstance(turn, dict) else _turn_context_for_output(output)
    if str((ctx or {}).get('task_type') or '').strip() == 'observed_group_chat':
        return ''
    return str((ctx or {}).get('speaker_user_id') or '').strip()


def _turn_context_for_output(output: dict[str, Any], session_id: str = '') -> dict[str, Any]:
    run_id = str(output.get('run_id') or '').strip()
    if run_id:
        turn = turn_for_run(run_id)
        if turn:
            return turn
    sid = str(session_id or '').strip()
    if sid:
        return latest_turn_for_session_before(sid, int(output.get('timestamp_ms') or 0))
    return {}


def _is_observed_non_at_output(output: dict[str, Any], turn: dict[str, Any] | None = None) -> bool:
    data = turn if isinstance(turn, dict) else _turn_context_for_output(output)
    return str((data or {}).get('task_type') or '').strip() == 'observed_group_chat'


def _inferred_terminal_run_id(active_run_ids: list[str], output_run_id: str, turn_context: dict[str, Any] | None) -> str:
    if output_run_id:
        return output_run_id if output_run_id in active_run_ids else ''
    turn_run_id = str((turn_context or {}).get('run_id') or '').strip()
    return turn_run_id if turn_run_id and turn_run_id in active_run_ids else ''


def _mention_user_ids(output: dict[str, Any], route: dict[str, Any], metadata: dict[str, Any] | None = None, turn: dict[str, Any] | None = None) -> list[str]:
    if _is_observed_non_at_output(output, turn):
        return []
    delivery = (turn or {}).get('reply_delivery') if isinstance((turn or {}).get('reply_delivery'), dict) else {}
    if bool(delivery.get('quote_from_metadata_user_id')) or str((turn or {}).get('task_type') or '').strip() == 'group_proactive_topic':
        return []
    metadata_uid = str((metadata or {}).get('user_id') or '').strip()
    if metadata_uid:
        return [metadata_uid]
    out: list[str] = []
    for uid in delivery.get('mention_user_ids') if isinstance(delivery.get('mention_user_ids'), list) else []:
        value = str(uid or '').strip()
        if value and value not in out:
            out.append(value)
    if out:
        return out
    uid = _speaker_user_id(output, route, metadata, turn)
    return [uid] if uid else []


def _latest_user_message_id(group_id: str, user_id: str) -> str:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    if not gid or not uid:
        return ''
    try:
        recent = get_group_recent_context(gid, limit=120)
    except Exception as exc:
        audit('qqma_mirror_quote_lookup_failed', group_id=safe_group_id(gid), user_id=safe_user_id(uid), error_type=exc.__class__.__name__)
        return ''
    entries = recent.get('entries') if isinstance(recent.get('entries'), list) else []
    for item in reversed(entries):
        if not isinstance(item, dict):
            continue
        if str(item.get('role') or '').strip() != 'user':
            continue
        if str(item.get('user_id') or '').strip() != uid:
            continue
        mid = str(item.get('message_id') or item.get('inbound_message_id') or '').strip()
        if mid.isdigit():
            return mid
    return ''


def _proactive_poke_decision(text: str, metadata: dict[str, Any] | None, turn: dict[str, Any] | None) -> dict[str, Any]:
    if str((turn or {}).get('task_type') or '').strip() != 'group_proactive_topic':
        return {'requested': False, 'user_id': '', 'reason': 'not_proactive_topic'}
    if str(text or '').strip().upper() != 'POKE':
        return {'requested': False, 'user_id': '', 'reason': 'reply_not_poke'}
    delivery = (turn or {}).get('reply_delivery') if isinstance((turn or {}).get('reply_delivery'), dict) else {}
    if not bool(delivery.get('allow_poke')):
        return {'requested': True, 'user_id': '', 'reason': 'poke_not_allowed'}
    uid = str((metadata or {}).get('user_id') or '').strip()
    allowed = {
        str(item or '').strip()
        for item in (delivery.get('poke_user_ids') if isinstance(delivery.get('poke_user_ids'), list) else [])
        if str(item or '').strip()
    }
    if not uid:
        return {'requested': True, 'user_id': '', 'reason': 'missing_user_id'}
    if allowed and uid not in allowed:
        return {'requested': True, 'user_id': '', 'reason': 'user_id_not_in_poke_candidates', 'requested_user_id': uid}
    return {'requested': True, 'user_id': uid, 'reason': 'ok'}


def _send_group_poke(group_id: str, user_id: str, *, route_key: str = '', session_id: str = '', output_id: str = '', dry_run: bool = False) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    uid = str(user_id or '').strip()
    if not gid or not uid or not gid.isdigit() or not uid.isdigit():
        audit('qqma_group_poke_skipped_invalid_target', route_key=route_key, session_id=session_id, output_id=output_id, group_id=safe_group_id(gid), user_id=safe_user_id(uid))
        return {'success': True, 'skipped': True, 'reason': 'invalid_target'}
    if dry_run:
        audit('qqma_group_poke_dry_run', route_key=route_key, session_id=session_id, output_id=output_id, group_id=safe_group_id(gid), user_id=safe_user_id(uid))
        return {'success': True, 'dry_run': True}
    try:
        result = get_napcat_client().send_poke(uid, group_id=gid)
        success = bool(result.get('ok'))
        audit('qqma_group_poke_sent', route_key=route_key, session_id=session_id, output_id=output_id, group_id=safe_group_id(gid), user_id=safe_user_id(uid), success=success, status_code=int(result.get('status_code') or 0), error=str(result.get('error') or '')[:80])
        return {'success': success, 'result': result, 'delivery_status': 'success' if success else 'failed'}
    except Exception as exc:
        audit('qqma_group_poke_failed', route_key=route_key, session_id=session_id, output_id=output_id, group_id=safe_group_id(gid), user_id=safe_user_id(uid), error_type=exc.__class__.__name__, error_message=str(exc)[:160])
        return {'success': False, 'error': exc.__class__.__name__}


def _scan_route(route: dict[str, Any], *, worker_url: str, dry_run: bool = False) -> int:
    delivered = 0
    route_key = str(route.get('route_key') or '').strip()
    session_id = str(route.get('session_id') or '').strip()
    if not route_key or not session_id:
        return 0
    scene = str(route.get('scene') or '').strip()
    now_ms = int(time.time() * 1000)
    active_run_ids = [str(x).strip() for x in (route.get('active_run_ids') if isinstance(route.get('active_run_ids'), list) else []) if str(x).strip()]
    poll_until_ms = int(route.get('qqma_poll_until_ms') or 0)
    route_is_pending = bool(active_run_ids) and poll_until_ms > now_ms
    if not route_is_pending:
        active_run_ids = []
    after_ts = int(route.get('last_seen_timestamp_ms') or 0)
    seen_ids = {str(x) for x in (route.get('last_seen_output_ids') if isinstance(route.get('last_seen_output_ids'), list) else []) if str(x).strip()}
    request_payload: dict[str, Any] = {
        'session_key': session_id,
        'after_timestamp_ms': after_ts,
        'limit': 20,
    }
    try:
        payload = _post_json(
            f"{worker_url.rstrip('/')}/session-outputs",
            request_payload,
            timeout_seconds=20,
        )
        outputs = payload.get('outputs') if isinstance(payload.get('outputs'), list) else []
    except Exception as exc:
        audit('qqma_mirror_scan_failed', route_key=route_key, session_id=session_id, error_type=exc.__class__.__name__, error_message=str(exc)[:240])
        return 0
    terminal_run_ids: set[str] = set()
    for output in outputs:
        if not isinstance(output, dict):
            continue
        output_id = str(output.get('id') or '').strip()
        ts = int(output.get('timestamp_ms') or 0)
        if output_id and output_id in seen_ids:
            continue
        output_type = str(output.get('output_type') or '').strip()
        output_run_id = str(output.get('run_id') or '').strip()
        if output_type == 'tool_activity':
            terminal_run_id = output_run_id if output_run_id in active_run_ids else ''
            update_route_cursor(route_key, output_id=output_id, timestamp_ms=0)
            mark_route_typing_activity(route_key)
            # Sliding window: every tool activity refreshes observe TTL to keep
            # waiting for delayed final assistant outputs in the same session.
            extend_route_observe_window(route_key)
            if scene == 'private':
                _send_private_typing_status(route.get('user_id'), route_key=route_key, session_id=session_id, dry_run=dry_run)
            audit('qqma_mirror_tool_activity_observed', route_key=route_key, session_id=session_id, output_id=output_id, timestamp_ms=ts, observe_extend_ms=DEFAULT_OBSERVE_WINDOW_MS)
            continue
        turn_context = _turn_context_for_output(output, session_id)
        if not turn_context and session_id:
            turn_context = latest_turn_for_session_before(session_id, 0)
        # Main path: prefer upstream run_id. Some OpenClaw final assistant
        # outputs currently arrive without run_id, so fall back to the turn
        # correlation recorded at submit time. This fallback is used only below
        # for terminal outputs that are actually handled/suppressed, not for
        # tool activity or arbitrary interim text.
        terminal_run_id = _inferred_terminal_run_id(active_run_ids, output_run_id, turn_context)
        task_type = str((turn_context or {}).get('task_type') or '').strip()
        raw_text = str(output.get('text') or output.get('reply') or '').strip()
        if task_type in MACHINE_TASK_OUTPUT_SUPPRESSED_TYPES:
            update_route_cursor(route_key, output_id=output_id, timestamp_ms=ts)
            if terminal_run_id:
                terminal_run_ids.add(terminal_run_id)
                complete_route_runs(route_key, [terminal_run_id])
            audit('qqma_mirror_machine_review_output_suppressed', route_key=route_key, session_id=session_id, output_id=output_id, timestamp_ms=ts, run_id=terminal_run_id, task_type=task_type, suppress_reason='turn_task_type', reply_preview=preview_text(raw_text, 120))
            continue
        text, metadata = _normalized_output(output)
        if _looks_like_join_request_review_machine_output(text):
            update_route_cursor(route_key, output_id=output_id, timestamp_ms=ts)
            if terminal_run_id:
                terminal_run_ids.add(terminal_run_id)
                complete_route_runs(route_key, [terminal_run_id])
            audit('qqma_mirror_machine_review_output_suppressed', route_key=route_key, session_id=session_id, output_id=output_id, timestamp_ms=ts, run_id=terminal_run_id, task_type=task_type, suppress_reason='join_review_schema', reply_preview=preview_text(text, 120))
            continue
        if not text:
            speaker_user_id = _speaker_user_id(output, route, metadata, turn_context) or str(route.get('user_id') or '').strip()
            metadata_ret = _apply_output_profile_metadata(metadata, route, output, speaker_user_id)
            update_route_cursor(route_key, output_id=output_id, timestamp_ms=ts)
            if terminal_run_id:
                terminal_run_ids.add(terminal_run_id)
                complete_route_runs(route_key, [terminal_run_id])
            extend_route_observe_window(route_key)
            audit(
                'qqma_mirror_silence_suppressed',
                route_key=route_key,
                session_id=session_id,
                output_id=output_id,
                timestamp_ms=ts,
                run_id=terminal_run_id,
                metadata_applied=bool(metadata_ret.get('affinity', {}).get('updated') or metadata_ret.get('impression', {}).get('updated')),
                impression_reason=str(metadata_ret.get('impression', {}).get('reason') or ''),
            )
            continue
        if dry_run:
            sent = {'success': True, 'dry_run': True}
        elif scene == 'group':
            group_id = str(route.get('group_id') or '').strip()
            poke_decision = _proactive_poke_decision(text, metadata, turn_context)
            if bool(poke_decision.get('requested')):
                poke_user_id = str(poke_decision.get('user_id') or '').strip()
                if poke_user_id:
                    sent = _send_group_poke(group_id, poke_user_id, route_key=route_key, session_id=session_id, output_id=output_id, dry_run=dry_run)
                else:
                    sent = {'success': True, 'skipped': True, 'reason': str(poke_decision.get('reason') or 'invalid_poke')}
                success = bool(sent.get('success', False))
                delivery_unknown = _delivery_status_unknown(sent)
                audit('qqma_group_proactive_poke_resolved', route_key=route_key, session_id=session_id, output_id=output_id, group_id=safe_group_id(group_id), user_id=safe_user_id(poke_user_id or poke_decision.get('requested_user_id', '')), reason=str(poke_decision.get('reason') or ''), send_success=success, skipped=bool(sent.get('skipped', False)))
                if terminal_run_id:
                    terminal_run_ids.add(terminal_run_id)
                    complete_route_runs(route_key, [terminal_run_id])
                if success or bool(sent.get('skipped', False)) or delivery_unknown:
                    update_route_cursor(route_key, output_id=output_id, timestamp_ms=ts)
                    extend_route_observe_window(route_key)
                    delivered += 1
                audit(
                    'qqma_mirror_output_handled',
                    route_key=route_key,
                    scene=scene,
                    group_id=safe_group_id(route.get('group_id', '')),
                    user_id=safe_user_id(route.get('user_id', '')),
                    session_id=session_id,
                    output_id=output_id,
                    timestamp_ms=ts,
                    reply_preview='POKE',
                    send_success=success,
                    delivery_status='unknown' if delivery_unknown else ('success' if success else 'failed'),
                    dry_run=bool(dry_run),
                )
                continue
            text = _append_billing_note(text, turn_context, metadata)
            speaker_user_id = _speaker_user_id(output, route, metadata, turn_context)
            mention_ids = _mention_user_ids(output, route, metadata, turn_context)
            delivery_signature = _group_media_delivery_signature(group_id, output_id, text)
            if delivery_signature and not claim_route_delivery_signature(route_key, delivery_signature, ttl_ms=3_600_000):
                update_route_cursor(route_key, output_id=output_id, timestamp_ms=ts)
                if terminal_run_id:
                    terminal_run_ids.add(terminal_run_id)
                    complete_route_runs(route_key, [terminal_run_id])
                extend_route_observe_window(route_key)
                delivered += 1
                audit('qqma_group_media_duplicate_output_suppressed', route_key=route_key, session_id=session_id, output_id=output_id, group_id=safe_group_id(group_id), reply_preview=preview_text(text, 160), delivery_signature=delivery_signature)
                continue
            item_change_ret = cat_feeding.apply_item_changes_from_qqma(speaker_user_id, metadata.get('item_changes'), source='qqma_mirror_reply')
            if item_change_ret.get('changes'):
                audit('qqma_mirror_cat_feeding_item_changes', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(speaker_user_id), applied=bool(item_change_ret.get('applied')), reason=str(item_change_ret.get('reason') or ''), changes=item_change_ret.get('changes'))
                if not bool(item_change_ret.get('applied')):
                    text = '投喂道具库存不足喵，请先去猫猫士多店购买投喂道具。'
                    metadata['affinity'] = {'delta': 0, 'confidence': 1.0, 'reason_tag': 'cat_feeding_inventory_missing', 'reason': '投喂道具库存不足，未接受投喂'}
            _apply_output_profile_metadata(metadata, route, output, speaker_user_id)
            observed_non_at = _is_observed_non_at_output(output, turn_context)
            delivery = (turn_context or {}).get('reply_delivery') if isinstance((turn_context or {}).get('reply_delivery'), dict) else {}
            proactive_group_topic = str((turn_context or {}).get('task_type') or '').strip() == 'group_proactive_topic'
            quote_from_metadata_user_id = (bool(delivery.get('quote_from_metadata_user_id')) or proactive_group_topic) and bool(str(metadata.get('user_id') or '').strip())
            quote_message_id = ''
            if observed_non_at:
                quote_message_id = str(delivery.get('quote_message_id') or (turn_context or {}).get('inbound_message_id') or '').strip()
            elif quote_from_metadata_user_id:
                quote_message_id = _latest_user_message_id(group_id, str(metadata.get('user_id') or '').strip())
            quote_no_at = observed_non_at or quote_from_metadata_user_id
            if quote_no_at:
                mention_ids = []
            mention_source = 'observed_non_at_no_mention' if observed_non_at else ('metadata_user_id_quote_no_at' if quote_from_metadata_user_id else ('qqma_json_user_id' if str(metadata.get('user_id') or '').strip() else 'turn_speaker_user_id'))
            audit('qqma_mirror_reply_mentions_resolved', route_key=route_key, session_id=session_id, output_id=output_id, speaker_user_id=safe_user_id(speaker_user_id), mention_user_ids=[safe_user_id(x) for x in mention_ids[:8]], mention_sender=bool(mention_ids), source=mention_source, quote_message_id=quote_message_id)
            sent = send_group_reply(
                group_id,
                text,
                source='qqma_session_mirror',
                context={
                    'session_id': session_id,
                    'output_id': output_id,
                    'speaker_user_id': speaker_user_id,
                    'qqma_reply': True,
                    'allow_group_media_caption': 'MEDIA:' in text,
                    'task_type': 'observed_group_chat' if observed_non_at else task_type,
                    'lane': 'observed' if observed_non_at else str((turn_context or {}).get('lane') or ''),
                    'inbound_message_id': str((turn_context or {}).get('inbound_message_id') or ''),
                    'quote_message_id': quote_message_id,
                    'observed_reply_delivery': 'napcat_quote_no_at' if quote_no_at else '',
                    'current_turn': turn_context if isinstance(turn_context, dict) else {},
                },
                dedupe_ttl_seconds=3600,
                mention_user_ids=mention_ids,
                mention_sender=bool(mention_ids),
            )
            if bool(sent.get('success', False)):
                try:
                    notice_ret = maybe_notify_division_leader(group_id=group_id, user_id=speaker_user_id, text=text, task_type=task_type, source='qqma_session_mirror')
                    audit('division_join_notice_checked', route_key=route_key, session_id=session_id, output_id=output_id, group_id=safe_group_id(group_id), speaker_user_id=safe_user_id(speaker_user_id), result=notice_ret)
                except Exception as exc:
                    audit('division_join_notice_failed', route_key=route_key, session_id=session_id, output_id=output_id, group_id=safe_group_id(group_id), speaker_user_id=safe_user_id(speaker_user_id), error=str(exc)[:200])
            elif not _delivery_status_unknown(sent) and delivery_signature:
                release_route_delivery_signature(route_key, delivery_signature)
        else:
            user_id = str(route.get('user_id') or '').strip()
            text = _append_billing_note(text, turn_context, metadata)
            delivery_signature = _private_delivery_signature(user_id, text)
            if delivery_signature and not claim_route_delivery_signature(route_key, delivery_signature, ttl_ms=3_600_000):
                update_route_cursor(route_key, output_id=output_id, timestamp_ms=ts)
                if terminal_run_id:
                    terminal_run_ids.add(terminal_run_id)
                    complete_route_runs(route_key, [terminal_run_id])
                extend_route_observe_window(route_key)
                delivered += 1
                audit('qqma_private_duplicate_output_suppressed', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(user_id), reply_preview=preview_text(text, 160), delivery_signature=delivery_signature)
                continue
            item_change_ret = cat_feeding.apply_item_changes_from_qqma(user_id, metadata.get('item_changes'), source='qqma_mirror_reply')
            if item_change_ret.get('changes'):
                audit('qqma_mirror_cat_feeding_item_changes', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(user_id), applied=bool(item_change_ret.get('applied')), reason=str(item_change_ret.get('reason') or ''), changes=item_change_ret.get('changes'))
                if not bool(item_change_ret.get('applied')):
                    text = '投喂道具库存不足喵，请先去猫猫士多店购买投喂道具。'
                    metadata['affinity'] = {'delta': 0, 'confidence': 1.0, 'reason_tag': 'cat_feeding_inventory_missing', 'reason': '投喂道具库存不足，未接受投喂'}
            _apply_output_profile_metadata(metadata, route, output, user_id)
            sent = send_private_reply(
                user_id,
                text,
                source='qqma_session_mirror',
                context={'session_id': session_id, 'output_id': output_id, 'qqma_reply': True},
                dedupe_ttl_seconds=3600,
            )
            if not bool(sent.get('success', False)) and not _delivery_status_unknown(sent) and delivery_signature:
                release_route_delivery_signature(route_key, delivery_signature)
        success = bool(sent.get('success', False))
        sent_output_id = str(sent.get('output_id') or '').strip() if isinstance(sent, dict) else ''
        sent_session_id = str(sent.get('session_id') or '').strip() if isinstance(sent, dict) else ''
        expected_output_id = str(output_id or '').strip()
        expected_session_id = str(session_id or '').strip()
        if success and ((sent_output_id and sent_output_id != expected_output_id) or (sent_session_id and sent_session_id != expected_session_id)):
            audit(
                'mirror_delivery_mismatch',
                route_key=route_key,
                session_id=expected_session_id,
                output_id=expected_output_id,
                sent_session_id=sent_session_id,
                sent_output_id=sent_output_id,
                reason='send_result_context_mismatch',
            )
        if success and (not sent_output_id or not sent_session_id):
            audit(
                'mirror_delivery_mismatch',
                route_key=route_key,
                session_id=expected_session_id,
                output_id=expected_output_id,
                sent_session_id=sent_session_id,
                sent_output_id=sent_output_id,
                reason='send_result_context_missing',
            )
        if terminal_run_id:
            terminal_run_ids.add(terminal_run_id)
            complete_route_runs(route_key, [terminal_run_id])
        delivery_unknown = _delivery_status_unknown(sent)
        if success or bool(sent.get('skipped', False)) or delivery_unknown:
            update_route_cursor(route_key, output_id=output_id, timestamp_ms=ts)
            extend_route_observe_window(route_key)
            delivered += 1
        audit(
            'qqma_mirror_output_handled',
            route_key=route_key,
            scene=scene,
            group_id=safe_group_id(route.get('group_id', '')),
            user_id=safe_user_id(route.get('user_id', '')),
            session_id=session_id,
            output_id=output_id,
            timestamp_ms=ts,
            reply_preview=preview_text(text, 160),
            send_success=success,
            delivery_status='unknown' if delivery_unknown else ('success' if success else 'failed'),
            dry_run=bool(dry_run),
        )
    remaining_typing_run_ids = [rid for rid in active_run_ids if rid not in terminal_run_ids]
    state = str(route.get('qqma_poll_state') or '').strip()
    typing_until_ms = int(route.get('qqma_typing_until_ms') or 0)
    typing_allowed = state == 'pending' or typing_until_ms > int(time.time() * 1000)
    if scene == 'private' and remaining_typing_run_ids and typing_allowed:
        _send_private_typing_status(route.get('user_id'), route_key=route_key, session_id=session_id, dry_run=dry_run)
    return delivered


def notify_route_polling_activated() -> None:
    POLL_WAKE.set()


def cleanup_polling_audit_logs(*, retention_seconds: int = POLLING_AUDIT_RETENTION_SECONDS) -> dict[str, int]:
    result = cleanup_audit_events(
        POLLING_AUDIT_EVENTS,
        retention_seconds=retention_seconds,
        drop_legacy_without_timestamp=True,
    )
    audit('qqma_mirror_polling_audit_cleanup', removed=int(result.get('removed') or 0), kept=int(result.get('kept') or 0), bad_lines=int(result.get('bad_lines') or 0), retention_seconds=int(retention_seconds or POLLING_AUDIT_RETENTION_SECONDS))
    return result


def _notify_expired_pending_routes(*, dry_run: bool = False) -> int:
    notified = 0
    for route in expire_pending_routes_without_final():
        route_key = str(route.get('route_key') or '').strip()
        scene = str(route.get('scene') or '').strip()
        user_id = str(route.get('user_id') or '').strip()
        session_id = str(route.get('session_id') or '').strip()
        run_ids = [str(x).strip() for x in (route.get('active_run_ids') if isinstance(route.get('active_run_ids'), list) else []) if str(x).strip()]
        audit(
            'qqma_mirror_pending_run_expired_without_reply',
            route_key=route_key,
            scene=scene,
            user_id=safe_user_id(user_id),
            session_id=session_id,
            active_run_ids=run_ids[:8],
            dry_run=bool(dry_run),
        )
        if scene != 'private' or not user_id:
            continue
        if dry_run:
            notified += 1
            continue
        sent = send_private_reply(
            user_id,
            'QQMA 这次没有产出可发送回复，已停止等待；我会继续接收下一条。',
            source='qqma_session_mirror_timeout',
            context={'session_id': session_id, 'route_key': route_key, 'expired_run_ids': run_ids},
            dedupe_ttl_seconds=300,
        )
        audit(
            'qqma_mirror_pending_run_expiry_notice_sent',
            route_key=route_key,
            user_id=safe_user_id(user_id),
            session_id=session_id,
            active_run_ids=run_ids[:8],
            send_success=bool(sent.get('success', False)),
            delivery_status=str(sent.get('delivery_status') or ''),
        )
        notified += 1 if bool(sent.get('success', False)) or _delivery_status_unknown(sent) else 0
    return notified


def scan_once(*, worker_url: str, dry_run: bool = False, max_workers: int | None = None, routes: list[dict[str, Any]] | None = None) -> int:
    expired_notices = 0 if routes is not None else _notify_expired_pending_routes(dry_run=dry_run)
    route_list = list(routes) if routes is not None else active_routes()
    if not route_list:
        return expired_notices
    requested_workers = int(max_workers) if max_workers is not None else 1
    worker_count = max(1, min(max(1, requested_workers), len(route_list), 32))
    if worker_count == 1:
        return expired_notices + sum(_scan_route(route, worker_url=worker_url, dry_run=dry_run) for route in route_list)
    delivered = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix='qqma-mirror-poll') as pool:
        futures = [pool.submit(_scan_route, route, worker_url=worker_url, dry_run=dry_run) for route in route_list]
        for future in concurrent.futures.as_completed(futures):
            try:
                delivered += int(future.result() or 0)
            except Exception as exc:
                audit('qqma_mirror_route_worker_failed', error_type=exc.__class__.__name__, error_message=str(exc)[:240])
    return expired_notices + delivered

def _loop(worker_url: str, interval_seconds: float, dry_run: bool, max_workers: int = 1) -> None:
    poll_interval_seconds = max(0.5, float(interval_seconds or 0.5))
    mirror_workers = max(1, int(max_workers or 1))
    audit('qqma_mirror_listener_started', worker_url=worker_url, interval_seconds=poll_interval_seconds, dry_run=bool(dry_run), polling_mode='active_route_windows_60m', max_workers=mirror_workers)
    next_cleanup_ms = 0
    while not STOP.is_set():
        try:
            now_ms = int(time.time() * 1000)
            if now_ms >= next_cleanup_ms:
                cleanup_polling_audit_logs()
                next_cleanup_ms = now_ms + 3_600_000
            scan_once(worker_url=worker_url, dry_run=dry_run, max_workers=mirror_workers)
        except Exception as exc:
            audit('qqma_mirror_listener_error', error_type=exc.__class__.__name__, error_message=str(exc)[:240])
        STOP.wait(poll_interval_seconds)
    audit('qqma_mirror_listener_stopped')


def start_listener(*, worker_url: str, interval_seconds: float = 2.0, dry_run: bool = False, max_workers: int = 1) -> None:
    global THREAD
    if THREAD and THREAD.is_alive():
        return
    STOP.clear()
    POLL_WAKE.clear()
    THREAD = threading.Thread(target=_loop, args=(worker_url, interval_seconds, dry_run, max_workers), name='qqma-session-mirror', daemon=True)
    THREAD.start()


def stop_listener() -> None:
    STOP.set()
    POLL_WAKE.set()
