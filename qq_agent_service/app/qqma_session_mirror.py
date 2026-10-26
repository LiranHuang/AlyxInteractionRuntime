from __future__ import annotations

import ast
import calendar
import concurrent.futures
import hashlib
import json
import re
import threading
import time
import urllib.request
from typing import Any

from qqa_plugin_sdk import PluginResultType

from qq_agent_service.app import arsenal_session_lifecycle
from qq_agent_service.app.audit_logger import audit, preview_text, safe_group_id, safe_user_id
from qq_agent_service.app.plugin_dispatch import emit_plugin_event, request_plugin_decision
from qq_agent_service.app.snowluma_client import get_snowluma_client
from qq_agent_service.app.qqbot_transport import message_transport
from qq_agent_service.app.outbound_service import send_group_reply, send_private_reply
from qq_agent_service.app.division_join_notice import maybe_notify_division_leader
from qq_agent_service.app.qqma_memory_v2.group_recent_context import get_group_recent_context
from qq_agent_service.app.qqma_recharge_action_wrapper import handle_recharge_action_output, parse_recharge_action_output
from qq_agent_service.app.qq_at_mentions import has_qq_at
from qq_agent_service.app.quota_overage import frontend_billing_note_text
from qq_agent_service.app.reply_normalizer import normalize_model_reply_with_metadata
from qq_agent_service.app.qqma_session_routes import DEFAULT_OBSERVE_WINDOW_MS, PROACTIVE_TOPIC_REPLY_TTL_MS, active_routes, expire_pending_routes_without_final, latest_turn_for_session_before, turn_for_run, update_route_cursor, extend_route_observe_window, complete_route_runs, mark_route_run_terminal, mark_route_typing_activity, claim_route_delivery_signature, claim_route_interim_delivery, release_route_delivery_signature, route_session_binding_matches

STOP = threading.Event()
POLL_WAKE = threading.Event()
THREAD: threading.Thread | None = None
PRIVATE_TYPING_STATUS_MIN_INTERVAL_MS = 8_000
MIN_ROUTE_POLL_INTERVAL_SECONDS = 0.5
ACTIVE_ROUTE_FAST_POLL_SECONDS = 0.5
IDLE_ROUTE_OUTPUT_POLL_LIMIT = 20
ACTIVE_ROUTE_OUTPUT_POLL_LIMIT = 100
_TYPING_STATUS_LOCK = threading.Lock()
_TYPING_STATUS_LAST_SENT_MS: dict[str, int] = {}


SILENCE_TOKENS = {'NO_REPLY', '__NO_REPLY__'}
MACHINE_TASK_OUTPUT_SUPPRESSED_TYPES = {
    'join_request_review',
    'qqma_recharge_dispatch',
}
INTERIM_OUTPUT_SUPPRESSED_TYPES = {
    'group_proactive_topic',
}
JOIN_REQUEST_REVIEW_DECISIONS = {'approve', 'manual_review', 'reject'}
INTERNAL_DELIVERY_STATUS_PREFIXES = (
    'no further action needed',
    'already delivered',
    'queued visible reply to the current source conversation via internal-ui',
)
GATEWAY_INJECTED_RUNTIME_ERROR_MARKERS = (
    'auth refresh request timed out after',
)


def _is_internal_delivery_status(text: str) -> bool:
    clean = ' '.join(str(text or '').strip().lower().split())
    if not clean:
        return False
    return any(clean.startswith(prefix) for prefix in INTERNAL_DELIVERY_STATUS_PREFIXES)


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
    started_at = time.time()
    monotonic_started = time.perf_counter()
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(url, data=body, headers={'Content-Type': 'application/json; charset=utf-8'}, method='POST')
    with urllib.request.urlopen(req, timeout=max(1, int(timeout_seconds))) as resp:
        data = json.loads(resp.read().decode('utf-8', errors='replace'))
    elapsed_ms = round((time.perf_counter() - monotonic_started) * 1000.0, 1)
    result = data if isinstance(data, dict) else {}
    if '/session-outputs' in str(url):
        outputs = result.get('outputs') if isinstance(result.get('outputs'), list) else []
        audit(
            'qqma_recharge_session_outputs_http_finished',
            started_at=started_at,
            elapsed_ms=elapsed_ms,
            timeout_seconds=int(timeout_seconds or 0),
            outputs_count=len(outputs),
            first_output_id=str((outputs[0] or {}).get('id') or '').strip() if outputs else '',
            last_output_id=str((outputs[-1] or {}).get('id') or '').strip() if outputs else '',
        )
    return result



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
    transport_name, transport_client = message_transport(
        uid,
        is_group=False,
        snowluma_client=get_snowluma_client(),
    ) if uid else ('snowluma', get_snowluma_client())
    if not uid or (transport_name != 'qqbot' and not uid.isdigit()):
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
        result = transport_client.set_input_status(uid, event_type=1)
        success = bool(result.get('ok'))
        skipped = bool(result.get('skipped', False))
        if success and not skipped:
            with _TYPING_STATUS_LOCK:
                _TYPING_STATUS_LAST_SENT_MS[throttle_key] = int(time.time() * 1000)
        audit('private_typing_status_sent', route_key=route_key, session_id=session_id, user_id=safe_user_id(uid), transport=transport_name, success=success, skipped=skipped, status_code=int(result.get('status_code') or 0), error=str(result.get('error') or '')[:80])
        return success
    except Exception as exc:
        audit('private_typing_status_failed', route_key=route_key, session_id=session_id, user_id=safe_user_id(uid), error_type=exc.__class__.__name__, error_message=str(exc)[:160])
        return False


def _append_billing_note(text: str, turn_context: dict[str, Any] | None, metadata: dict[str, Any] | None = None) -> str:
    ctx = turn_context if isinstance(turn_context, dict) else {}
    meta = metadata if isinstance(metadata, dict) else {}
    raw_note = str(ctx.get('billing_note') or '').strip()
    note = frontend_billing_note_text(raw_note)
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


def _route_output_poll_limit(route_is_pending: bool) -> int:
    return ACTIVE_ROUTE_OUTPUT_POLL_LIMIT if route_is_pending else IDLE_ROUTE_OUTPUT_POLL_LIMIT


def _mark_nonterminal_output_seen(route_key: str, output_id: str) -> None:
    update_route_cursor(route_key, output_id=output_id, timestamp_ms=0)


def _mark_terminal_output_seen(route_key: str, output_id: str, timestamp_ms: int) -> None:
    update_route_cursor(route_key, output_id=output_id, timestamp_ms=timestamp_ms)


def _complete_terminal_route_runs(route_key: str, run_ids: list[str] | tuple[str, ...] | set[str], *, status: str = 'final_delivered', output_id: str = '') -> None:
    done = [str(x).strip() for x in (run_ids or []) if str(x).strip()]
    if not done:
        return
    mark_route_run_terminal(route_key, done, status=status, output_id=output_id)
    complete_route_runs(route_key, done)


def _group_message_has_later_assistant_reply(group_id: str, message_id: str) -> bool:
    mid = str(message_id or '').strip()
    if not group_id or not mid:
        return False
    ctx = get_group_recent_context(group_id, limit=120)
    entries = ctx.get('entries') if isinstance(ctx, dict) and isinstance(ctx.get('entries'), list) else []
    source_index = -1
    for index, item in enumerate(entries):
        if not isinstance(item, dict):
            continue
        if str(item.get('message_id') or '').strip() == mid and str(item.get('role') or '').strip() == 'user':
            source_index = index
            break
    if source_index < 0:
        return False
    return any(
        isinstance(item, dict) and str(item.get('role') or '').strip() == 'assistant'
        for item in entries[source_index + 1:]
    )


def _normalized_output(output: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    raw = output.get('text') or output.get('reply') or ''
    normalized = normalize_model_reply_with_metadata(raw)
    text = str(normalized.get('reply') or '').strip()
    metadata = normalized.get('metadata') if isinstance(normalized.get('metadata'), dict) else {}
    if text in SILENCE_TOKENS or _is_internal_delivery_status(text) or _looks_like_gateway_injected_runtime_error(output, text):
        return '', metadata
    return text, metadata


def _enqueue_memory_build_from_output(
    metadata: dict[str, Any],
    route: dict[str, Any],
    turn_context: dict[str, Any],
    *,
    reply_text: str,
    output_is_interim: bool,
) -> None:
    if output_is_interim or not isinstance(metadata, dict) or not metadata.get('memory_build_evidence'):
        return
    delivery = turn_context.get('reply_delivery') if isinstance(turn_context.get('reply_delivery'), dict) else {}
    task_type = str(turn_context.get('task_type') or '').strip()
    if task_type == 'group_proactive_topic':
        return
    route_scene = str(route.get('scene') or '').strip()
    group_id = str(route.get('group_id') or turn_context.get('group_id') or '').strip()
    source = 'active_mention_reply' if bool(delivery.get('direct_bot_mention')) else ('private_direct_reply' if route_scene == 'private' and not group_id else '')
    if not source:
        return
    try:
        signal = {
            'source_kind': 'model_final',
            'subtype': source,
            'evidence': metadata.get('memory_build_evidence'),
            'reply_text': reply_text,
            'task_type': task_type,
            'route_scene': route_scene,
            'group_id': group_id,
        }
        decision = request_plugin_decision(
            'proactive', 'proactive.memory_build_trigger.v1', {'signal': signal},
        )
        if not isinstance(decision, dict):
            return
        error = decision.get('error')
        if isinstance(error, str) and error:
            raise RuntimeError(error)
        ret = decision.get('result')
        if not isinstance(ret, dict):
            return
        audit(
            'qqma_mirror_memory_build_enqueue_checked',
            route_key=str(route.get('route_key') or ''),
            scene=str(route.get('scene') or ''),
            group_id=safe_group_id(route.get('group_id', '')),
            user_id=safe_user_id(route.get('user_id', '')),
            source=source,
            enqueued=int(ret.get('enqueued') or 0),
            reason=str(ret.get('reason') or ''),
        )
    except Exception as exc:
        audit(
            'qqma_mirror_memory_build_enqueue_failed',
            route_key=str(route.get('route_key') or ''),
            source=source,
            error_type=exc.__class__.__name__,
            error_message=str(exc)[:240],
        )


def _moderation_event_results(
    actions: Any,
    *,
    group_id: str,
    source_user_id: str,
    source_message_id: str,
    dry_run: bool,
) -> list[dict[str, Any]]:
    """Return only the moderation plugin's typed event result.

    The mirror owns delivery bookkeeping; moderation owns normalization and
    execution. Other event listeners must never alter delivery metadata.
    """
    outcomes = emit_plugin_event('qqa.qqma_moderation_actions.v1', {
        'actions': actions,
        'group_id': group_id,
        'user_id': source_user_id,
        'message_id': source_message_id,
        'dry_run': bool(dry_run),
    })
    for outcome in outcomes:
        if outcome.plugin != 'moderation' or outcome.result.type != PluginResultType.HANDOFF:
            continue
        results = outcome.result.payload.get('results') if isinstance(outcome.result.payload, dict) else None
        if isinstance(results, list) and all(isinstance(item, dict) for item in results):
            return [dict(item) for item in results]
    return []


def _plain_interim_output(output: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    text = str(output.get('text') or output.get('reply') or '').strip()
    if text in SILENCE_TOKENS or _is_internal_delivery_status(text) or _looks_like_gateway_injected_runtime_error(output, text):
        return '', {}
    return text, {}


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


def _looks_like_qqma_json_final(text: str) -> bool:
    value = str(text or '').strip()
    if not value:
        return False
    payload = _jsonish_object(value)
    if payload is not None:
        return any(key in payload for key in ('reply', 'user_id', 'safety', 'affinity', 'item_changes'))
    brace_index = value.find('{')
    if brace_index < 0:
        return False
    shell = value[brace_index:].strip()
    return shell.startswith('{') and '"reply"' in shell and any(key in shell for key in ('"safety"', '"reason"', '"affinity"', '"item_changes"'))


def _is_visible_interim_output(output_type: str, *, route_is_pending: bool, active_run_ids: list[str], output_run_id: str, raw_text: str) -> bool:
    if output_type == 'assistant_interim':
        return True
    if output_type or not route_is_pending or not raw_text:
        return False
    if output_run_id and output_run_id not in active_run_ids:
        return False
    return not _looks_like_qqma_json_final(raw_text)


def _is_recharge_action_output(raw_text: str) -> bool:
    return isinstance(parse_recharge_action_output(raw_text), dict)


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
    decision = request_plugin_decision('persona_progression', 'persona_progression.apply_qqma_affinity_metadata.v1', {
        'user_id': uid,
        'group_id': str(route.get('group_id') or ''),
        'source': {'kind': 'mirror_output', 'message_id': str(output.get('id') or output.get('run_id') or '')},
        'affinity': dict(affinity),
        'item_changes': metadata.get('item_changes'),
        'reason': str(metadata.get('reason') or ''),
    })
    required = {'outcome', 'result', 'effective_affinity', 'received_chapter_progress_delta', 'suppression'}
    if not (isinstance(decision, dict) and set(decision) == required and decision.get('outcome') == 'applied' and isinstance(decision.get('result'), dict) and isinstance(decision.get('suppression'), dict)):
        return {'updated': False, 'reason': 'persona_progression_unavailable'}
    ret = dict(decision['result'])
    suppression = dict(decision['suppression'])
    ret['received_chapter_progress_delta'] = decision.get('received_chapter_progress_delta')
    ret['suppressed_reason'] = str(suppression.get('reason') or '')
    if bool(suppression.get('suppressed')):
        audit('qqma_mirror_affinity_item_story_progress_suppressed', user_id=safe_user_id(uid), current_chapter=suppression.get('current_chapter'), current_progress=suppression.get('current_progress'), reason=ret['suppressed_reason'], item_targets=suppression.get('targets'))
    return ret




def _plugin_projection_result(
    *,
    plugin: str,
    operation: str,
    payload: dict[str, Any],
    unavailable_reason: str,
    failed_reason: str,
) -> dict[str, Any]:
    """Decode one strict target-only projection receipt without a local fallback."""
    decision = request_plugin_decision(plugin, operation, payload)
    if (
        isinstance(decision, dict)
        and set(decision) == {'outcome', 'result'}
        and decision.get('outcome') == 'applied'
        and isinstance(decision.get('result'), dict)
    ):
        return dict(decision['result'])
    if (
        isinstance(decision, dict)
        and set(decision) == {'outcome', 'error'}
        and decision.get('outcome') == 'failed'
        and isinstance(decision.get('error'), str)
        and decision['error'].strip()
    ):
        error_message = decision['error'][:200]
        error_type = error_message.split(':', 1)[0].strip() or f'{plugin}_projection_failed'
        return {
            'updated': False,
            'reason': failed_reason,
            '_projection_failure': {
                'error_type': error_type,
                'error_message': error_message,
            },
        }
    return {'updated': False, 'reason': unavailable_reason}


def _apply_output_scene_metadata(
    *, user_id: str | None, group_id: str | None, scene: Any, source_message_id: str | None,
) -> dict[str, Any]:
    return _plugin_projection_result(
        plugin='persona_progression',
        operation='persona_progression.apply_qqma_possible_scene_metadata.v1',
        payload={
            'user_id': str(user_id or ''), 'group_id': str(group_id or ''),
            'scene': scene, 'source_message_id': str(source_message_id or ''),
        },
        unavailable_reason='persona_progression_unavailable',
        failed_reason='scene_metadata_failed',
    )


def _apply_output_wardrobe_metadata(
    *,
    update: dict[str, Any],
    approved_by_user_id: str | None,
    approval_source_message_id: str | None,
    group_id: str | None,
    user_id: str | None,
    message_id: str | None,
) -> dict[str, Any]:
    return _plugin_projection_result(
        plugin='persona_progression',
        operation='persona_progression.apply_qqma_wardrobe_metadata.v1',
        payload={
            'update': dict(update),
            'approved_by_user_id': str(approved_by_user_id or ''),
            'approval_source_message_id': str(approval_source_message_id or ''),
            'group_id': str(group_id or ''), 'user_id': str(user_id or ''),
            'message_id': str(message_id or ''),
        },
        unavailable_reason='persona_progression_unavailable',
        failed_reason='wardrobe_metadata_failed',
    )


def _apply_output_cat_item_changes(
    *, user_id: str | None, item_changes: Any, group_id: str | None, message_id: str | None,
) -> dict[str, Any]:
    """Project mirror item inventory changes through the economy owner."""
    try:
        decision = request_plugin_decision('economy', 'economy.qqma_cat_item_changes.v1', {
            'user_id': str(user_id or ''), 'item_changes': item_changes,
            'group_id': str(group_id or ''), 'message_id': str(message_id or ''),
            'source_kind': 'mirror_reply',
        })
    except Exception:
        decision = None
    if (
        isinstance(decision, dict)
        and set(decision) == {'outcome', 'result'}
        and decision.get('outcome') == 'applied'
        and isinstance(decision.get('result'), dict)
    ):
        return dict(decision['result'])
    # Inventory projection is best effort: failure must not invent a denial.
    return {'applied': True, 'reason': 'economy_projection_bypassed', 'changes': []}


def _apply_output_profile_metadata(
    metadata: dict[str, Any],
    route: dict[str, Any],
    output: dict[str, Any],
    speaker_user_id: str,
    approval_source_message_id: str = '',
) -> dict[str, dict[str, Any]]:
    route_key = str(route.get('route_key') or '')
    session_id = str(route.get('session_id') or '')
    output_id = str(output.get('id') or '')
    # Profile/scene enrichment is best-effort. It must never abort the
    # canonical mirror delivery after QQMA has produced a reply: a broken
    # Windows-mounted profile (for example WinError 1920) otherwise leaves
    # the run pending and prevents the subsequent send_group_msg call.
    try:
        scene_ret = _apply_output_scene_metadata(
            user_id=speaker_user_id or route.get('user_id'),
            group_id=route.get('group_id'),
            scene=metadata.get('scene'),
            source_message_id=output_id or output.get('run_id'),
        )
    except Exception as exc:
        scene_ret = {'updated': False, 'reason': 'scene_metadata_failed'}
        audit('qqma_mirror_profile_metadata_failed', route_key=route_key, session_id=session_id, output_id=output_id, stage='scene', error_type=exc.__class__.__name__, error_message=str(exc)[:200])
    scene_failure = scene_ret.pop('_projection_failure', None)
    if isinstance(scene_failure, dict):
        audit('qqma_mirror_profile_metadata_failed', route_key=route_key, session_id=session_id, output_id=output_id, stage='scene', error_type=str(scene_failure.get('error_type') or 'persona_progression'), error_message=str(scene_failure.get('error_message') or '')[:200])
    audit('qqma_mirror_possible_scene_applied', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(speaker_user_id), updated=bool(scene_ret.get('updated', False)), result_reason=str(scene_ret.get('reason') or ''), number=scene_ret.get('number'))
    scene_meta = metadata.get('scene') if isinstance(metadata.get('scene'), dict) else {}
    outfit_update = scene_meta.get('outfit') if isinstance(scene_meta.get('outfit'), dict) else None
    if outfit_update:
        try:
            wardrobe_ret = _apply_output_wardrobe_metadata(
                update=outfit_update,
                approved_by_user_id=speaker_user_id or route.get('user_id'),
                approval_source_message_id=approval_source_message_id or route.get('message_id') or output_id,
                group_id=route.get('group_id'),
                user_id=speaker_user_id or route.get('user_id'),
                message_id=output_id,
            )
        except Exception as exc:
            wardrobe_ret = {'updated': False, 'reason': 'wardrobe_metadata_failed'}
            audit('qqma_mirror_profile_metadata_failed', route_key=route_key, session_id=session_id, output_id=output_id, stage='wardrobe', error_type=exc.__class__.__name__, error_message=str(exc)[:200])
    else:
        wardrobe_ret = {'updated': False, 'reason': 'no_wardrobe_update'}
    wardrobe_failure = wardrobe_ret.pop('_projection_failure', None)
    if isinstance(wardrobe_failure, dict):
        audit('qqma_mirror_profile_metadata_failed', route_key=route_key, session_id=session_id, output_id=output_id, stage='wardrobe', error_type=str(wardrobe_failure.get('error_type') or 'persona_progression'), error_message=str(wardrobe_failure.get('error_message') or '')[:200])
    audit('qqma_mirror_wardrobe_applied', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(speaker_user_id), updated=bool(wardrobe_ret.get('updated', False)), result_reason=str(wardrobe_ret.get('reason') or ''), action=str(wardrobe_ret.get('action') or ''), outfit_id=str(wardrobe_ret.get('outfit_id') or ''))
    try:
        affinity_ret = _apply_output_affinity(metadata, route, output, speaker_user_id)
    except Exception as exc:
        affinity_ret = {'updated': False, 'reason': 'affinity_metadata_failed'}
        audit('qqma_mirror_profile_metadata_failed', route_key=route_key, session_id=session_id, output_id=output_id, stage='affinity', error_type=exc.__class__.__name__, error_message=str(exc)[:200])
    audit('qqma_mirror_affinity_applied', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(speaker_user_id), updated=bool(affinity_ret.get('updated', False)), reason=str(affinity_ret.get('reason', '') or ''), new_score=affinity_ret.get('new_score'), received_chapter_progress_delta=affinity_ret.get('received_chapter_progress_delta'), final_chapter_progress_delta=affinity_ret.get('chapter_progress_delta'), suppressed_reason=str(affinity_ret.get('suppressed_reason') or ''))
    return {'scene': scene_ret, 'wardrobe': wardrobe_ret, 'affinity': affinity_ret}


def _send_chapter_unlock_notice(
    *,
    route: dict[str, Any],
    user_id: str,
    group_id: str = '',
    affinity_ret: dict[str, Any] | None = None,
    session_id: str = '',
    output_id: str = '',
    mention_user_ids: list[str] | None = None,
    mention_sender: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    ret = affinity_ret if isinstance(affinity_ret, dict) else {}
    if not bool(ret.get('chapter_unlocked')):
        return {'sent': False, 'reason': 'not_chapter_unlocked'}
    uid = str(user_id or route.get('user_id') or '').strip()
    if not uid:
        return {'sent': False, 'reason': 'missing_user_id'}
    text = _chapter_unlock_notice_text(uid, ret)
    if not text:
        return {'sent': False, 'reason': 'empty_notice'}
    context = {
        'session_id': str(session_id or route.get('session_id') or ''),
        'output_id': str(output_id or ''),
        'qqma_reply': False,
        'suppress_affinity_display': True,
        'chapter_unlock_notice': True,
    }
    if dry_run:
        audit('qqma_mirror_chapter_unlock_notice_dry_run', route_key=str(route.get('route_key') or ''), session_id=context['session_id'], output_id=context['output_id'], user_id=safe_user_id(uid), group_id=safe_group_id(group_id), notice_preview=preview_text(text, 160))
        return {'sent': True, 'dry_run': True, 'notice': text}
    if str(group_id or '').strip():
        sent = send_group_reply(
            str(group_id or ''),
            text,
            source='qqma_chapter_unlock_notice',
            context=context,
            dedupe_ttl_seconds=3600,
            mention_user_ids=mention_user_ids or [],
            mention_sender=bool(mention_sender),
        )
    else:
        sent = send_private_reply(
            uid,
            text,
            source='qqma_chapter_unlock_notice',
            context=context,
            dedupe_ttl_seconds=3600,
        )
    audit(
        'qqma_mirror_chapter_unlock_notice_sent',
        route_key=str(route.get('route_key') or ''),
        session_id=context['session_id'],
        output_id=context['output_id'],
        user_id=safe_user_id(uid),
        group_id=safe_group_id(group_id),
        send_success=bool(sent.get('success', False)) if isinstance(sent, dict) else False,
        skipped=bool(sent.get('skipped', False)) if isinstance(sent, dict) else False,
        notice_preview=preview_text(text, 160),
    )
    return sent if isinstance(sent, dict) else {'sent': False, 'reason': 'invalid_send_result'}


def _chapter_unlock_notice_text(user_id: str, affinity_ret: dict[str, Any]) -> str:
    """Request persona-owned chapter notice text without blocking mirror delivery."""
    try:
        decision = request_plugin_decision(
            'persona_progression',
            'persona_progression.chapter_unlock_notice.v1',
            {'user_id': str(user_id or ''), 'affinity_ret': dict(affinity_ret or {})},
        )
    except Exception:
        return ''
    if (
        isinstance(decision, dict)
        and set(decision) == {'outcome', 'result'}
        and decision.get('outcome') == 'available'
        and isinstance(decision.get('result'), dict)
        and set(decision['result']) == {'text'}
        and isinstance(decision['result'].get('text'), str)
    ):
        return decision['result']['text']
    return ''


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


def _turn_context_for_terminal_metadata(
    metadata: dict[str, Any] | None,
    active_run_ids: list[str],
    session_id: str,
    fallback: dict[str, Any] | None,
) -> dict[str, Any]:
    """Correlate runless terminal JSON to the active turn it explicitly names.

    Transcript outputs may omit ``run_id``. Timestamp-only matching is unsafe
    when another turn starts in the same persistent session before the first
    turn's final JSON lands. The model contract already carries the exact source
    ``message_id``; use that stable identifier before the timestamp fallback.
    """
    data = metadata if isinstance(metadata, dict) else {}
    message_id = str(data.get('message_id') or '').strip()
    if not message_id:
        return dict(fallback or {})
    sid = str(session_id or '').strip()
    matches: list[dict[str, Any]] = []
    for run_id in active_run_ids:
        turn = turn_for_run(run_id)
        if not isinstance(turn, dict):
            continue
        if sid and str(turn.get('session_id') or '').strip() not in {'', sid}:
            continue
        if str(turn.get('inbound_message_id') or '').strip() == message_id:
            matches.append(turn)
    if len(matches) == 1:
        return dict(matches[0])
    return dict(fallback or {})


def _active_run_contexts(active_run_ids: list[str]) -> list[dict[str, Any]]:
    contexts: list[dict[str, Any]] = []
    for run_id in active_run_ids[:20]:
        turn = turn_for_run(run_id)
        if not isinstance(turn, dict):
            continue
        contexts.append({
            'run_id': str(turn.get('run_id') or run_id).strip(),
            'trace_id': str(turn.get('trace_id') or '').strip(),
            'speaker_user_id': str(turn.get('speaker_user_id') or '').strip(),
            'group_id': str(turn.get('group_id') or '').strip(),
            'submitted_at': str(turn.get('submitted_at') or '').strip(),
        })
    return contexts


def _is_arsenal_lifecycle_route(active_run_ids: list[str]) -> bool:
    return any(
        str(context.get('task_type') or '').strip() == 'arsenal_catalog_update_dispatch'
        for context in _active_run_contexts(active_run_ids)
    )


def _is_recharge_route(route: dict[str, Any]) -> bool:
    route_key = str(route.get('route_key') or '').strip().lower()
    session_id = str(route.get('session_id') or '').strip().lower()
    lane = str(route.get('lane') or '').strip().lower()
    return (
        lane == 'recharge'
        or route_key.endswith(':recharge')
        or ':recharge:' in session_id
        or session_id.endswith(':recharge')
    )


def _is_recharge_turn_context(turn_context: dict[str, Any] | None) -> bool:
    if not isinstance(turn_context, dict):
        return False
    task_type = str(turn_context.get('task_type') or '').strip().lower()
    lane = str(turn_context.get('lane') or '').strip().lower()
    return task_type == 'qqma_recharge_dispatch' or lane == 'recharge'


def _audit_recharge_session_event(event_type: str, route: dict[str, Any], **payload: Any) -> None:
    if not _is_recharge_route(route) and not _is_recharge_turn_context(payload.get('turn_context') if isinstance(payload.get('turn_context'), dict) else None):
        return
    data = dict(payload)
    turn_context = data.pop('turn_context', None)
    if isinstance(turn_context, dict):
        data.setdefault('task_type', str(turn_context.get('task_type') or '').strip())
        data.setdefault('lane', str(turn_context.get('lane') or '').strip())
        data.setdefault('turn_run_id', str(turn_context.get('run_id') or '').strip())
    data.setdefault('route_key', str(route.get('route_key') or '').strip())
    data.setdefault('session_id', str(route.get('session_id') or '').strip())
    data.setdefault('active_run_ids', [
        str(item).strip()
        for item in (route.get('active_run_ids') if isinstance(route.get('active_run_ids'), list) else [])
        if str(item).strip()
    ])
    audit(event_type, **data)


def _is_observed_non_at_output(output: dict[str, Any], turn: dict[str, Any] | None = None) -> bool:
    data = turn if isinstance(turn, dict) else _turn_context_for_output(output)
    return str((data or {}).get('task_type') or '').strip() == 'observed_group_chat'


def _inferred_terminal_run_id(active_run_ids: list[str], output_run_id: str, turn_context: dict[str, Any] | None) -> str:
    if output_run_id:
        return output_run_id if output_run_id in active_run_ids else ''
    turn_run_id = str((turn_context or {}).get('run_id') or '').strip()
    return turn_run_id if turn_run_id and turn_run_id in active_run_ids else ''


def _inferred_interim_run_id(active_run_ids: list[str], output_run_id: str, turn_context: dict[str, Any] | None) -> str:
    if output_run_id:
        return output_run_id if not active_run_ids or output_run_id in active_run_ids else ''
    turn_run_id = str((turn_context or {}).get('run_id') or '').strip()
    if turn_run_id:
        return turn_run_id if not active_run_ids or turn_run_id in active_run_ids else ''
    return active_run_ids[0] if len(active_run_ids) == 1 else ''


def _turn_requires_final_reply_only(turn_context: dict[str, Any] | None) -> bool:
    task_type = str((turn_context or {}).get('task_type') or '').strip()
    if task_type in INTERIM_OUTPUT_SUPPRESSED_TYPES:
        return True
    delivery = (turn_context or {}).get('reply_delivery') if isinstance((turn_context or {}).get('reply_delivery'), dict) else {}
    return bool(delivery.get('final_reply_only'))


def _turn_submitted_at_ms(turn_context: dict[str, Any] | None) -> int:
    data = turn_context if isinstance(turn_context, dict) else {}
    inbound_message_id = str(data.get('inbound_message_id') or '').strip()
    match = re.fullmatch(r'proactive-topic-[^-]+-(\d{12,})', inbound_message_id)
    if match and str(data.get('task_type') or '').strip() == 'group_proactive_topic':
        return int(match.group(1))
    submitted_ms = int(data.get('submitted_at_ms') or 0)
    if submitted_ms > 0:
        return submitted_ms
    submitted_at = str(data.get('submitted_at') or '').strip()
    if not submitted_at:
        return 0
    try:
        return int(calendar.timegm(time.strptime(submitted_at, '%Y-%m-%dT%H:%M:%SZ')) * 1000)
    except Exception:
        return 0


def _reply_freshness_ttl_ms(turn_context: dict[str, Any] | None) -> int:
    data = turn_context if isinstance(turn_context, dict) else {}
    delivery = data.get('reply_delivery') if isinstance(data.get('reply_delivery'), dict) else {}
    explicit_seconds = int(delivery.get('freshness_ttl_seconds') or 0)
    if explicit_seconds > 0:
        return explicit_seconds * 1000
    if str(data.get('task_type') or '').strip() == 'group_proactive_topic':
        return PROACTIVE_TOPIC_REPLY_TTL_MS
    return 0


def _reply_freshness_expired(turn_context: dict[str, Any] | None, *, now_ms: int) -> dict[str, Any]:
    ttl_ms = _reply_freshness_ttl_ms(turn_context)
    if ttl_ms <= 0:
        return {'expired': False, 'ttl_ms': 0, 'age_ms': 0}
    submitted_ms = _turn_submitted_at_ms(turn_context)
    if submitted_ms <= 0:
        return {'expired': False, 'ttl_ms': ttl_ms, 'age_ms': 0}
    age_ms = max(0, int(now_ms or 0) - submitted_ms)
    return {'expired': age_ms > ttl_ms, 'ttl_ms': ttl_ms, 'age_ms': age_ms}


def _final_delivery_entry_for_run(route: dict[str, Any], run_id: str) -> dict[str, Any]:
    rid = str(run_id or '').strip()
    if not rid:
        return {}
    by_run = route.get('qqma_final_delivery_by_run') if isinstance(route.get('qqma_final_delivery_by_run'), dict) else {}
    entry = by_run.get(rid) if isinstance(by_run.get(rid), dict) else {}
    return entry


def _run_delivery_deadline_expired(route: dict[str, Any], run_id: str, *, now_ms: int) -> bool:
    entry = _final_delivery_entry_for_run(route, run_id)
    deadline_ms = int(entry.get('deadline_ms') or 0)
    return deadline_ms > 0 and deadline_ms <= int(now_ms or 0)


def _route_tracks_active_final_delivery(route: dict[str, Any], active_run_ids: list[str]) -> bool:
    return any(
        bool(_final_delivery_entry_for_run(route, run_id).get('required'))
        for run_id in active_run_ids
    )


def _mention_user_ids(output: dict[str, Any], route: dict[str, Any], metadata: dict[str, Any] | None = None, turn: dict[str, Any] | None = None) -> list[str]:
    raw = output.get('text') or output.get('reply') or ''
    reply_text = str(normalize_model_reply_with_metadata(raw).get('reply') or '').strip()
    if has_qq_at(reply_text):
        return []
    task_type = str((turn or {}).get('task_type') or '').strip()
    delivery = (turn or {}).get('reply_delivery') if isinstance((turn or {}).get('reply_delivery'), dict) else {}
    if task_type == 'observed_group_chat' or bool(delivery.get('direct_bot_mention')):
        return []
    if 'mention_from_metadata_user_id' in delivery and not bool(delivery.get('mention_from_metadata_user_id')):
        return []
    uid = str((metadata or {}).get('user_id') or '').strip()
    if not re.fullmatch(r'[1-9]\d{4,19}', uid):
        return []
    speaker_user_id = str((turn or {}).get('speaker_user_id') or '').strip()
    if speaker_user_id and speaker_user_id != uid:
        return []
    return [uid]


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
    transport_name, _ = message_transport(gid, is_group=True, snowluma_client=get_snowluma_client())
    if transport_name == 'qqbot':
        audit('qqma_group_poke_skipped_qqbot', route_key=route_key, session_id=session_id, output_id=output_id, group_id=safe_group_id(gid), user_id=safe_user_id(uid))
        return {'success': True, 'skipped': True, 'reason': 'qqbot_group_management_unsupported'}
    if dry_run:
        audit('qqma_group_poke_dry_run', route_key=route_key, session_id=session_id, output_id=output_id, group_id=safe_group_id(gid), user_id=safe_user_id(uid))
        return {'success': True, 'dry_run': True}
    try:
        result = get_snowluma_client().send_poke(uid, group_id=gid)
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
    lifecycle_only = _is_arsenal_lifecycle_route(active_run_ids)
    if not route_is_pending:
        active_run_ids = []
    after_ts = int(route.get('last_seen_timestamp_ms') or 0)
    history_delta_cursor = str(route.get('history_delta_cursor') or '').strip()
    seen_ids = {str(x) for x in (route.get('last_seen_output_ids') if isinstance(route.get('last_seen_output_ids'), list) else []) if str(x).strip()}
    output_limit = _route_output_poll_limit(route_is_pending)
    request_payload: dict[str, Any] = {
        'session_key': session_id,
        'after_timestamp_ms': after_ts,
        'history_delta_cursor': history_delta_cursor,
        'limit': output_limit,
        'active_run_ids': active_run_ids,
        'active_run_contexts': _active_run_contexts(active_run_ids),
    }
    if request_payload['active_run_contexts']:
        request_payload['trace_id'] = str(request_payload['active_run_contexts'][0].get('trace_id') or '')
    _audit_recharge_session_event(
        'qqma_recharge_session_outputs_poll_started',
        route,
        after_timestamp_ms=after_ts,
        route_is_pending=route_is_pending,
        worker_url=worker_url,
        dry_run=bool(dry_run),
    )
    outputs_http_started_at = time.time()
    try:
        payload = _post_json(
            f"{worker_url.rstrip('/')}/session-outputs",
            request_payload,
            timeout_seconds=20,
        )
        outputs = payload.get('outputs') if isinstance(payload.get('outputs'), list) else []
        next_history_delta_cursor = str(payload.get('history_delta_cursor') or '').strip()
        history_kind = str(payload.get('history_kind') or '').strip()
        _audit_recharge_session_event(
            'qqma_recharge_session_outputs_polled',
            route,
            after_timestamp_ms=after_ts,
            outputs_count=len(outputs),
            outputs_http_started_at=outputs_http_started_at,
            outputs_http_elapsed_ms=round((time.time() - outputs_http_started_at) * 1000.0, 1),
            first_output_id=str((outputs[0] or {}).get('id') or '').strip() if outputs else '',
            first_output_ts=int((outputs[0] or {}).get('timestamp_ms') or 0) if outputs else 0,
            last_output_id=str((outputs[-1] or {}).get('id') or '').strip() if outputs else '',
            last_output_ts=int((outputs[-1] or {}).get('timestamp_ms') or 0) if outputs else 0,
            history_kind=history_kind,
            history_cursor_advanced=bool(next_history_delta_cursor and next_history_delta_cursor != history_delta_cursor),
        )
    except Exception as exc:
        _audit_recharge_session_event(
            'qqma_recharge_session_outputs_poll_failed',
            route,
            after_timestamp_ms=after_ts,
            outputs_http_started_at=outputs_http_started_at,
            outputs_http_elapsed_ms=round((time.time() - outputs_http_started_at) * 1000.0, 1),
            error_type=exc.__class__.__name__,
            error_message=str(exc)[:240],
        )
        audit('qqma_mirror_scan_failed', route_key=route_key, session_id=session_id, error_type=exc.__class__.__name__, error_message=str(exc)[:240])
        return 0
    history_protocol_active = bool(history_kind or next_history_delta_cursor or history_delta_cursor)
    if history_protocol_active and not route_session_binding_matches(
        scene=scene,
        group_id=route.get('group_id'),
        user_id=route.get('user_id'),
        session_id=session_id,
        lane=str(route.get('lane') or ''),
    ):
        audit(
            'qqma_mirror_stale_session_outputs_discarded',
            route_key=route_key,
            session_id=session_id,
            history_kind=history_kind,
            outputs_count=len(outputs),
        )
        return 0
    if history_kind == 'reset':
        update_route_cursor(
            route_key,
            history_delta_cursor='',
            expected_session_id=session_id,
        )
        audit(
            'qqma_mirror_history_cursor_reset',
            route_key=route_key,
            session_id=session_id,
        )
        return 0
    terminal_run_ids: set[str] = set()
    history_batch_consumed = True
    for output in outputs:
        if not isinstance(output, dict):
            continue
        output_id = str(output.get('id') or '').strip()
        if not output_id:
            history_batch_consumed = False
        ts = int(output.get('timestamp_ms') or 0)
        if output_id and output_id in seen_ids:
            # Already handled outputs can still appear again when a route has a
            # large session backlog. Advance the timestamp cursor through them
            # so the next poll can page toward fresh outputs.
            update_route_cursor(route_key, output_id=output_id, timestamp_ms=ts)
            continue
        output_type = str(output.get('output_type') or '').strip()
        output_run_id = str(output.get('run_id') or '').strip()
        if output_type == 'tool_activity':
            _audit_recharge_session_event(
                'qqma_recharge_session_output_observed',
                route,
                output_id=output_id,
                output_type=output_type,
                output_run_id=output_run_id,
                timestamp_ms=ts,
                route_is_pending=route_is_pending,
                text_preview=preview_text(str(output.get('text') or output.get('reply') or ''), 120),
            )
            terminal_run_id = output_run_id if output_run_id in active_run_ids else ''
            _mark_nonterminal_output_seen(route_key, output_id)
            mark_route_typing_activity(route_key)
            # Sliding window: every tool activity refreshes observe TTL to keep
            # waiting for delayed final assistant outputs in the same session.
            extend_route_observe_window(route_key)
            if scene == 'private' and not lifecycle_only:
                _send_private_typing_status(route.get('user_id'), route_key=route_key, session_id=session_id, dry_run=dry_run)
            audit('qqma_mirror_tool_activity_observed', route_key=route_key, session_id=session_id, output_id=output_id, timestamp_ms=ts, observe_extend_ms=DEFAULT_OBSERVE_WINDOW_MS)
            continue
        turn_context = _turn_context_for_output(output, session_id)
        if not turn_context and session_id:
            turn_context = latest_turn_for_session_before(session_id, 0)
        task_type = str((turn_context or {}).get('task_type') or '').strip()
        trace_id = str((turn_context or {}).get('trace_id') or request_payload.get('trace_id') or '').strip()
        submitted_at_ms = int((turn_context or {}).get('submitted_at_ms') or 0)
        raw_text = str(output.get('text') or output.get('reply') or '').strip()
        if not output_run_id and raw_text:
            _, preliminary_metadata = _normalized_output(output)
            turn_context = _turn_context_for_terminal_metadata(
                preliminary_metadata,
                active_run_ids,
                session_id,
                turn_context,
            )
            task_type = str((turn_context or {}).get('task_type') or '').strip()
            trace_id = str((turn_context or {}).get('trace_id') or request_payload.get('trace_id') or '').strip()
            submitted_at_ms = int((turn_context or {}).get('submitted_at_ms') or 0)
        audit(
            'qqma_latency_trace',
            trace_id=trace_id,
            run_id=output_run_id,
            stage='model_output_observed',
            elapsed_since_submit_ms=max(0, ts - submitted_at_ms) if submitted_at_ms and ts else None,
            route_key=route_key,
            session_id=session_id,
            output_id=output_id,
        )
        recharge_action_output = task_type == 'qqma_recharge_dispatch' and _is_recharge_action_output(raw_text)
        output_is_interim = False if recharge_action_output else _is_visible_interim_output(
            output_type,
            route_is_pending=route_is_pending,
            active_run_ids=active_run_ids,
            output_run_id=output_run_id,
            raw_text=raw_text,
        )
        # Main path: prefer upstream run_id. Some OpenClaw final assistant
        # outputs currently arrive without run_id, so fall back to the turn
        # correlation recorded at submit time. This fallback is used only below
        # for terminal outputs that are actually handled/suppressed, not for
        # tool activity or arbitrary interim text.
        terminal_run_id = '' if output_is_interim else _inferred_terminal_run_id(active_run_ids, output_run_id, turn_context)
        interim_run_id = _inferred_interim_run_id(active_run_ids, output_run_id, turn_context) if output_is_interim else ''
        _audit_recharge_session_event(
            'qqma_recharge_session_output_observed',
            route,
            turn_context=turn_context,
            output_id=output_id,
            output_type=output_type,
            output_run_id=output_run_id,
            timestamp_ms=ts,
            route_is_pending=route_is_pending,
            output_is_interim=bool(output_is_interim),
            interim_run_id=interim_run_id,
            terminal_run_id=terminal_run_id,
            text_preview=preview_text(raw_text, 120),
        )
        delivery_run_id = terminal_run_id or output_run_id
        if not output_is_interim and route_is_pending and _route_tracks_active_final_delivery(route, active_run_ids):
            if not delivery_run_id or delivery_run_id not in active_run_ids:
                _mark_terminal_output_seen(route_key, output_id, ts)
                audit(
                    'qqma_mirror_nonactive_run_output_suppressed',
                    route_key=route_key,
                    scene=scene,
                    group_id=safe_group_id(route.get('group_id', '')),
                    user_id=safe_user_id(route.get('user_id', '')),
                    session_id=session_id,
                    output_id=output_id,
                    timestamp_ms=ts,
                    output_run_id=output_run_id,
                    terminal_run_id=terminal_run_id,
                    active_run_ids=active_run_ids[:8],
                    reply_preview=preview_text(raw_text, 160),
                )
                continue
            if _run_delivery_deadline_expired(route, delivery_run_id, now_ms=now_ms):
                _mark_terminal_output_seen(route_key, output_id, ts)
                terminal_run_ids.add(delivery_run_id)
                _complete_terminal_route_runs(route_key, [delivery_run_id], status='stale_suppressed', output_id=output_id)
                audit(
                    'qqma_mirror_expired_run_output_suppressed',
                    route_key=route_key,
                    scene=scene,
                    group_id=safe_group_id(route.get('group_id', '')),
                    user_id=safe_user_id(route.get('user_id', '')),
                    session_id=session_id,
                    output_id=output_id,
                    timestamp_ms=ts,
                    run_id=delivery_run_id,
                    reply_preview=preview_text(raw_text, 160),
                )
                continue
        if task_type == 'qqma_recharge_dispatch' and (recharge_action_output or not output_is_interim):
            action_ret = handle_recharge_action_output(raw_text, route=route, turn_context=turn_context)
            if bool(action_ret.get('handled', False)):
                _mark_terminal_output_seen(route_key, output_id, ts)
                if terminal_run_id:
                    terminal_run_ids.add(terminal_run_id)
                    _complete_terminal_route_runs(route_key, [terminal_run_id], status='final_delivered', output_id=output_id)
                extend_route_observe_window(route_key)
                delivered += 1
                _audit_recharge_session_event(
                    'qqma_recharge_action_wrapper_handled',
                    route,
                    turn_context=turn_context,
                    output_id=output_id,
                    output_run_id=output_run_id,
                    timestamp_ms=ts,
                    submitted_followup=bool(action_ret.get('submitted_followup', False)),
                    terminal=bool(action_ret.get('terminal', False)),
                    action=str(action_ret.get('action') or ''),
                    reason=str(action_ret.get('reason') or ''),
                )
                continue
        if task_type == 'arsenal_catalog_update_dispatch' and not output_is_interim:
            _mark_terminal_output_seen(route_key, output_id, ts)
            if terminal_run_id:
                terminal_run_ids.add(terminal_run_id)
                _complete_terminal_route_runs(route_key, [terminal_run_id], status='final_delivered', output_id=output_id)
                try:
                    arsenal_session_lifecycle.mark_final_delivered(
                        terminal_run_id,
                        terminal_output_id=output_id,
                    )
                    arsenal_session_lifecycle.notify_coordinator()
                except Exception as exc:
                    audit(
                        'arsenal_session_lifecycle_final_delivery_failed',
                        route_key=route_key,
                        session_id=session_id,
                        run_id=terminal_run_id,
                        output_id=output_id,
                        error_type=exc.__class__.__name__,
                        error_message=str(exc)[:240],
                    )
            delivered += 1
            audit(
                'arsenal_catalog_update_terminal_observed',
                route_key=route_key,
                session_id=session_id,
                output_id=output_id,
                output_run_id=output_run_id,
            )
            continue
        if output_is_interim and _turn_requires_final_reply_only(turn_context):
            # Dedupe the suppressed interim output, but keep the timestamp
            # cursor behind it so delayed final replies for the same run remain
            # visible to the next poll.
            _mark_nonterminal_output_seen(route_key, output_id)
            audit(
                'qqma_mirror_interim_output_suppressed',
                route_key=route_key,
                session_id=session_id,
                output_id=output_id,
                timestamp_ms=ts,
                run_id=interim_run_id,
                task_type=task_type,
                final_reply_only=bool(((turn_context or {}).get('reply_delivery') if isinstance((turn_context or {}).get('reply_delivery'), dict) else {}).get('final_reply_only')),
                reply_preview=preview_text(raw_text, 120),
            )
            continue
        if task_type in MACHINE_TASK_OUTPUT_SUPPRESSED_TYPES:
            _mark_terminal_output_seen(route_key, output_id, ts)
            if terminal_run_id:
                terminal_run_ids.add(terminal_run_id)
                _complete_terminal_route_runs(route_key, [terminal_run_id], status='suppressed_terminal', output_id=output_id)
            audit('qqma_mirror_machine_review_output_suppressed', route_key=route_key, session_id=session_id, output_id=output_id, timestamp_ms=ts, run_id=terminal_run_id, task_type=task_type, suppress_reason='turn_task_type', reply_preview=preview_text(raw_text, 120))
            continue
        text, metadata = _plain_interim_output(output) if output_is_interim else _normalized_output(output)
        if _looks_like_join_request_review_machine_output(text):
            _mark_terminal_output_seen(route_key, output_id, ts)
            if terminal_run_id:
                terminal_run_ids.add(terminal_run_id)
                _complete_terminal_route_runs(route_key, [terminal_run_id], status='suppressed_terminal', output_id=output_id)
            audit('qqma_mirror_machine_review_output_suppressed', route_key=route_key, session_id=session_id, output_id=output_id, timestamp_ms=ts, run_id=terminal_run_id, task_type=task_type, suppress_reason='join_review_schema', reply_preview=preview_text(text, 120))
            continue
        if not text:
            _enqueue_memory_build_from_output(metadata, route, turn_context, reply_text=text, output_is_interim=output_is_interim)
            speaker_user_id = _speaker_user_id(output, route, metadata, turn_context) or str(route.get('user_id') or '').strip()
            metadata_ret = _apply_output_profile_metadata(
                metadata, route, output, speaker_user_id,
                str((turn_context or {}).get('inbound_message_id') or route.get('message_id') or ''),
            )
            moderation_results = []
            if scene == 'group' and not output_is_interim:
                group_id = str(route.get('group_id') or '').strip()
                moderation_results = _moderation_event_results(
                    metadata.get('moderation_actions'),
                    group_id=group_id,
                    source_user_id=speaker_user_id,
                    source_message_id=str((turn_context or {}).get('inbound_message_id') or route.get('message_id') or ''),
                    dry_run=dry_run,
                )
                if moderation_results:
                    audit('qqma_mirror_silence_moderation_actions_applied', route_key=route_key, session_id=session_id, output_id=output_id, group_id=safe_group_id(group_id), speaker_user_id=safe_user_id(speaker_user_id), results=moderation_results[:3])
            _mark_terminal_output_seen(route_key, output_id, ts)
            if terminal_run_id:
                terminal_run_ids.add(terminal_run_id)
                _complete_terminal_route_runs(route_key, [terminal_run_id], status='no_reply', output_id=output_id)
            extend_route_observe_window(route_key)
            audit(
                'qqma_mirror_silence_suppressed',
                route_key=route_key,
                session_id=session_id,
                output_id=output_id,
                timestamp_ms=ts,
                run_id=terminal_run_id,
                metadata_applied=bool(
                    metadata_ret.get('affinity', {}).get('updated')
                    or metadata_ret.get('scene', {}).get('updated')
                    or moderation_results
                ),
            )
            continue
        freshness = _reply_freshness_expired(turn_context, now_ms=now_ms)
        if bool(freshness.get('expired')):
            _mark_terminal_output_seen(route_key, output_id, ts)
            if terminal_run_id:
                terminal_run_ids.add(terminal_run_id)
                _complete_terminal_route_runs(route_key, [terminal_run_id], status='stale_suppressed', output_id=output_id)
            audit(
                'qqma_mirror_stale_reply_suppressed',
                route_key=route_key,
                scene=scene,
                group_id=safe_group_id(route.get('group_id', '')),
                user_id=safe_user_id(route.get('user_id', '')),
                session_id=session_id,
                output_id=output_id,
                timestamp_ms=ts,
                run_id=terminal_run_id or interim_run_id,
                task_type=task_type,
                age_ms=int(freshness.get('age_ms') or 0),
                ttl_ms=int(freshness.get('ttl_ms') or 0),
                reply_preview=preview_text(text, 160),
            )
            continue
        if output_is_interim and not claim_route_interim_delivery(route_key, interim_run_id, output_id, max_count=2):
            _mark_nonterminal_output_seen(route_key, output_id)
            audit(
                'qqma_mirror_interim_limit_suppressed',
                route_key=route_key,
                session_id=session_id,
                output_id=output_id,
                timestamp_ms=ts,
                run_id=interim_run_id,
                reply_preview=preview_text(text, 120),
            )
            continue
        profile_meta_ret: dict[str, dict[str, Any]] = {}
        if dry_run:
            sent = {'success': True, 'dry_run': True}
        elif scene == 'group':
            group_id = str(route.get('group_id') or '').strip()
            proactive_group_topic = str((turn_context or {}).get('task_type') or '').strip() == 'group_proactive_topic'
            metadata_message_id = str(metadata.get('message_id') or '').strip()
            if not output_is_interim and proactive_group_topic and metadata_message_id and _group_message_has_later_assistant_reply(group_id, metadata_message_id):
                _mark_terminal_output_seen(route_key, output_id, ts)
                if terminal_run_id:
                    terminal_run_ids.add(terminal_run_id)
                    _complete_terminal_route_runs(route_key, [terminal_run_id], status='answered_source_suppressed', output_id=output_id)
                extend_route_observe_window(route_key)
                audit(
                    'qqma_mirror_proactive_topic_answered_source_suppressed',
                    route_key=route_key,
                    session_id=session_id,
                    output_id=output_id,
                    group_id=safe_group_id(group_id),
                    source_message_id=metadata_message_id,
                    run_id=terminal_run_id,
                    reply_preview=preview_text(text, 160),
                )
                continue
            _enqueue_memory_build_from_output(metadata, route, turn_context, reply_text=text, output_is_interim=output_is_interim)
            poke_decision = _proactive_poke_decision(text, metadata, turn_context)
            if not output_is_interim and bool(poke_decision.get('requested')):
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
                    _complete_terminal_route_runs(route_key, [terminal_run_id], status='final_delivered', output_id=output_id)
                if success or bool(sent.get('skipped', False)) or delivery_unknown:
                    _mark_terminal_output_seen(route_key, output_id, ts)
                    extend_route_observe_window(route_key)
                    delivered += 1
                else:
                    history_batch_consumed = False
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
            if not output_is_interim:
                text = _append_billing_note(text, turn_context, metadata)
            speaker_user_id = _speaker_user_id(output, route, metadata, turn_context)
            mention_ids = _mention_user_ids(output, route, metadata, turn_context)
            delivery_signature = _group_media_delivery_signature(group_id, output_id, text)
            if delivery_signature and not claim_route_delivery_signature(route_key, delivery_signature, ttl_ms=3_600_000):
                _mark_terminal_output_seen(route_key, output_id, ts)
                if terminal_run_id:
                    terminal_run_ids.add(terminal_run_id)
                    _complete_terminal_route_runs(route_key, [terminal_run_id], status='duplicate_suppressed', output_id=output_id)
                extend_route_observe_window(route_key)
                delivered += 1
                audit('qqma_group_media_duplicate_output_suppressed', route_key=route_key, session_id=session_id, output_id=output_id, group_id=safe_group_id(group_id), reply_preview=preview_text(text, 160), delivery_signature=delivery_signature)
                continue
            item_change_ret = {'changes': []} if output_is_interim else _apply_output_cat_item_changes(
                user_id=speaker_user_id, item_changes=metadata.get('item_changes'), group_id=group_id, message_id=output_id,
            )
            if item_change_ret.get('changes'):
                audit('qqma_mirror_cat_feeding_item_changes', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(speaker_user_id), applied=bool(item_change_ret.get('applied')), reason=str(item_change_ret.get('reason') or ''), changes=item_change_ret.get('changes'))
                if not bool(item_change_ret.get('applied')):
                    text = '投喂道具库存不足喵，请先去猫猫士多店购买投喂道具。'
                    metadata['reason'] = '投喂道具库存不足，未接受投喂'
                    metadata['affinity'] = {'delta': 0, 'confidence': 1.0, 'reason_tag': 'cat_feeding_inventory_missing'}
            if not output_is_interim:
                profile_meta_ret = _apply_output_profile_metadata(
                    metadata, route, output, speaker_user_id,
                    str((turn_context or {}).get('inbound_message_id') or route.get('message_id') or ''),
                )
                moderation_results = _moderation_event_results(
                    metadata.get('moderation_actions'),
                    group_id=group_id,
                    source_user_id=speaker_user_id,
                    source_message_id=str((turn_context or {}).get('inbound_message_id') or route.get('message_id') or ''),
                    dry_run=dry_run,
                )
                if moderation_results:
                    audit('qqma_mirror_moderation_actions_applied', route_key=route_key, session_id=session_id, output_id=output_id, group_id=safe_group_id(group_id), speaker_user_id=safe_user_id(speaker_user_id), results=moderation_results[:3])
            observed_non_at = _is_observed_non_at_output(output, turn_context)
            delivery = (turn_context or {}).get('reply_delivery') if isinstance((turn_context or {}).get('reply_delivery'), dict) else {}
            quote_from_metadata_message_id = (
                bool(metadata_message_id)
                and not output_is_interim
                and proactive_group_topic
                and bool(delivery.get('quote_from_metadata_message_id'))
            )
            direct_bot_mention = bool(delivery.get('direct_bot_mention'))
            inbound_quote_message_id = str(delivery.get('quote_message_id') or (turn_context or {}).get('inbound_message_id') or route.get('message_id') or '').strip()
            quote_message_id = ''
            if not output_is_interim and (observed_non_at or direct_bot_mention):
                quote_message_id = inbound_quote_message_id
            elif quote_from_metadata_message_id:
                quote_message_id = metadata_message_id
            quote_with_at = proactive_group_topic and quote_from_metadata_message_id
            quote_no_at = (not output_is_interim and (observed_non_at or direct_bot_mention)) or (quote_from_metadata_message_id and not quote_with_at)
            if quote_no_at:
                mention_ids = []
            mention_source = (
                'observed_non_at_no_mention'
                if observed_non_at
                else (
                    'direct_bot_mention_inbound_quote_no_at'
                    if direct_bot_mention
                    else (
                        'proactive_metadata_message_id_quote_with_at'
                        if quote_with_at
                        else ('metadata_message_id_quote_no_at' if quote_from_metadata_message_id else 'reply_text_at_digits_only')
                    )
                )
            )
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
                    'task_type': 'observed_group_chat' if observed_non_at else task_type,
                    'lane': 'observed' if observed_non_at else str((turn_context or {}).get('lane') or ''),
                    'inbound_message_id': str((turn_context or {}).get('inbound_message_id') or ''),
                    'trace_id': trace_id,
                    'quote_message_id': quote_message_id,
                    'suppress_quote': bool(output_is_interim),
                    'suppress_affinity_display': bool(output_is_interim),
                    'affinity_change': (profile_meta_ret.get('affinity') if isinstance(profile_meta_ret, dict) else {}),
                    'observed_reply_delivery': 'snowluma_quote_no_at' if quote_no_at else ('snowluma_quote_with_at' if quote_with_at else ''),
                    'current_turn': turn_context if isinstance(turn_context, dict) else {},
                },
                dedupe_ttl_seconds=3600,
                mention_user_ids=mention_ids,
                mention_sender=bool(mention_ids),
            )
            if bool(sent.get('success', False)):
                _send_chapter_unlock_notice(
                    route=route,
                    user_id=speaker_user_id,
                    group_id=group_id,
                    affinity_ret=(profile_meta_ret.get('affinity') if isinstance(profile_meta_ret, dict) else {}),
                    session_id=session_id,
                    output_id=output_id,
                    mention_user_ids=mention_ids,
                    mention_sender=bool(mention_ids),
                    dry_run=dry_run,
                )
                try:
                    notice_ret = maybe_notify_division_leader(group_id=group_id, user_id=speaker_user_id, text=text, task_type=task_type, source='qqma_session_mirror')
                    audit('division_join_notice_checked', route_key=route_key, session_id=session_id, output_id=output_id, group_id=safe_group_id(group_id), speaker_user_id=safe_user_id(speaker_user_id), result=notice_ret)
                except Exception as exc:
                    audit('division_join_notice_failed', route_key=route_key, session_id=session_id, output_id=output_id, group_id=safe_group_id(group_id), speaker_user_id=safe_user_id(speaker_user_id), error=str(exc)[:200])
            elif not _delivery_status_unknown(sent) and delivery_signature:
                release_route_delivery_signature(route_key, delivery_signature)
        else:
            user_id = str(route.get('user_id') or '').strip()
            _enqueue_memory_build_from_output(metadata, route, turn_context, reply_text=text, output_is_interim=output_is_interim)
            if not output_is_interim:
                text = _append_billing_note(text, turn_context, metadata)
            delivery_signature = _private_delivery_signature(user_id, text)
            if delivery_signature and not claim_route_delivery_signature(route_key, delivery_signature, ttl_ms=3_600_000):
                _mark_terminal_output_seen(route_key, output_id, ts)
                if terminal_run_id:
                    terminal_run_ids.add(terminal_run_id)
                    _complete_terminal_route_runs(route_key, [terminal_run_id], status='duplicate_suppressed', output_id=output_id)
                extend_route_observe_window(route_key)
                delivered += 1
                audit('qqma_private_duplicate_output_suppressed', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(user_id), reply_preview=preview_text(text, 160), delivery_signature=delivery_signature)
                continue
            item_change_ret = {'changes': []} if output_is_interim else _apply_output_cat_item_changes(
                user_id=user_id, item_changes=metadata.get('item_changes'), group_id='', message_id=output_id,
            )
            if item_change_ret.get('changes'):
                audit('qqma_mirror_cat_feeding_item_changes', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(user_id), applied=bool(item_change_ret.get('applied')), reason=str(item_change_ret.get('reason') or ''), changes=item_change_ret.get('changes'))
                if not bool(item_change_ret.get('applied')):
                    text = '投喂道具库存不足喵，请先去猫猫士多店购买投喂道具。'
                    metadata['reason'] = '投喂道具库存不足，未接受投喂'
                    metadata['affinity'] = {'delta': 0, 'confidence': 1.0, 'reason_tag': 'cat_feeding_inventory_missing'}
            if not output_is_interim:
                profile_meta_ret = _apply_output_profile_metadata(
                    metadata, route, output, user_id,
                    str((turn_context or {}).get('inbound_message_id') or route.get('message_id') or ''),
                )
            sent = send_private_reply(
                user_id,
                text,
                source='qqma_session_mirror',
                context={
                    'session_id': session_id,
                    'output_id': output_id,
                    'trace_id': trace_id,
                    'inbound_message_id': str((turn_context or {}).get('inbound_message_id') or ''),
                    'current_turn': turn_context if isinstance(turn_context, dict) else {},
                    'qqma_reply': True,
                    'suppress_affinity_display': bool(output_is_interim),
                    'affinity_change': (profile_meta_ret.get('affinity') if isinstance(profile_meta_ret, dict) else {}),
                },
                dedupe_ttl_seconds=3600,
            )
            if not bool(sent.get('success', False)) and not _delivery_status_unknown(sent) and delivery_signature:
                release_route_delivery_signature(route_key, delivery_signature)
            if bool(sent.get('success', False)):
                _send_chapter_unlock_notice(
                    route=route,
                    user_id=user_id,
                    affinity_ret=(profile_meta_ret.get('affinity') if isinstance(profile_meta_ret, dict) else {}),
                    session_id=session_id,
                    output_id=output_id,
                    dry_run=dry_run,
                )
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
            _complete_terminal_route_runs(route_key, [terminal_run_id], status='final_delivered' if not output_is_interim else 'interim_delivered', output_id=output_id)
        delivery_unknown = _delivery_status_unknown(sent)
        if success or bool(sent.get('skipped', False)) or delivery_unknown:
            _mark_terminal_output_seen(route_key, output_id, ts)
            extend_route_observe_window(route_key)
            delivered += 1
        else:
            history_batch_consumed = False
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
    if (
        history_batch_consumed
        and next_history_delta_cursor
        and next_history_delta_cursor != history_delta_cursor
    ):
        update_route_cursor(
            route_key,
            history_delta_cursor=next_history_delta_cursor,
            expected_session_id=session_id,
        )
    remaining_typing_run_ids = [rid for rid in active_run_ids if rid not in terminal_run_ids]
    state = str(route.get('qqma_poll_state') or '').strip()
    typing_until_ms = int(route.get('qqma_typing_until_ms') or 0)
    typing_allowed = state == 'pending' or typing_until_ms > int(time.time() * 1000)
    if scene == 'private' and remaining_typing_run_ids and typing_allowed and not lifecycle_only:
        _send_private_typing_status(route.get('user_id'), route_key=route_key, session_id=session_id, dry_run=dry_run)
    return delivered


def notify_route_polling_activated() -> None:
    POLL_WAKE.set()


def _notify_expired_pending_routes(*, dry_run: bool = False) -> int:
    delivered = 0
    for route in expire_pending_routes_without_final():
        route_key = str(route.get('route_key') or '').strip()
        scene = str(route.get('scene') or '').strip()
        group_id = str(route.get('group_id') or '').strip()
        user_id = str(route.get('user_id') or '').strip()
        session_id = str(route.get('session_id') or '').strip()
        run_ids = [str(x).strip() for x in (route.get('active_run_ids') if isinstance(route.get('active_run_ids'), list) else []) if str(x).strip()]
        turn_contexts = [turn_for_run(rid) for rid in run_ids]
        task_types = {str((ctx or {}).get('task_type') or '').strip() for ctx in turn_contexts if isinstance(ctx, dict)}
        suppress_user_notice = bool(task_types & {'group_proactive_topic', 'observed_group_chat', 'arsenal_catalog_update_dispatch'})
        audit(
            'qqma_mirror_pending_run_expired_without_reply',
            route_key=route_key,
            scene=scene,
            group_id=safe_group_id(group_id),
            user_id=safe_user_id(user_id),
            session_id=session_id,
            active_run_ids=run_ids[:8],
            task_types=sorted(x for x in task_types if x),
            suppress_user_notice=bool(suppress_user_notice),
            dry_run=bool(dry_run),
        )
        if suppress_user_notice:
            mark_route_run_terminal(route_key, run_ids, status='expired_suppressed')
            continue
        text = '这次长任务没有返回最终结果，我已停止等待；请重试或让我继续上一轮任务。'
        sent: dict[str, Any]
        if dry_run:
            sent = {'success': True, 'dry_run': True}
        elif scene == 'group' and group_id:
            sent = send_group_reply(
                group_id,
                text,
                source='qqma_session_mirror_timeout',
                context={'session_id': session_id, 'qqma_reply': True, 'route_key': route_key, 'expired_run_ids': run_ids[:8]},
                dedupe_ttl_seconds=3600,
            )
        elif scene == 'private' and user_id:
            sent = send_private_reply(
                user_id,
                text,
                source='qqma_session_mirror_timeout',
                context={'session_id': session_id, 'qqma_reply': True, 'route_key': route_key, 'expired_run_ids': run_ids[:8]},
                dedupe_ttl_seconds=3600,
            )
        else:
            sent = {'success': False, 'error': 'missing_target'}
        success = bool(sent.get('success', False)) or _delivery_status_unknown(sent)
        if success:
            mark_route_run_terminal(route_key, run_ids, status='error_delivered')
            delivered += 1
        audit(
            'qqma_mirror_pending_run_expiry_notice_sent',
            route_key=route_key,
            scene=scene,
            group_id=safe_group_id(group_id),
            user_id=safe_user_id(user_id),
            session_id=session_id,
            active_run_ids=run_ids[:8],
            send_success=bool(sent.get('success', False)),
            delivery_status='unknown' if _delivery_status_unknown(sent) else ('success' if bool(sent.get('success', False)) else 'failed'),
            dry_run=bool(dry_run),
        )
    return delivered


def scan_once(
    *,
    worker_url: str,
    dry_run: bool = False,
    max_workers: int | None = None,
    routes: list[dict[str, Any]] | None = None,
    poll_states: frozenset[str] | None = None,
) -> int:
    """Poll one live mirror snapshot, optionally limiting listener-owned scans.

    ``routes=`` is an explicit caller/test contract: it supplies the exact
    snapshot and intentionally bypasses route expiry and hidden resnapshotting.
    The listener instead leaves ``routes`` unset, so expiry runs before a fresh
    active-route snapshot is filtered to the requested live poll states.
    """
    if routes is not None:
        expired_notices = 0
        route_list = list(routes)
    else:
        expired_notices = _notify_expired_pending_routes(dry_run=dry_run)
        route_list = active_routes()
        if poll_states is not None:
            allowed_states = {str(state).strip() for state in poll_states if str(state).strip()}
            route_list = [
                route for route in route_list
                if str(route.get('qqma_poll_state') or '').strip() in allowed_states
            ]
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


def _has_pending_route(route_list: list[dict[str, Any]]) -> bool:
    now_ms = int(time.time() * 1000)
    for route in route_list:
        if not isinstance(route, dict):
            continue
        if str(route.get('qqma_poll_state') or '').strip() != 'pending':
            continue
        if not bool(route.get('active_run_ids')):
            continue
        if int(route.get('qqma_poll_until_ms') or 0) > now_ms:
            return True
    return False


def _loop(worker_url: str, interval_seconds: float, dry_run: bool, max_workers: int = 1) -> None:
    poll_interval_seconds = max(MIN_ROUTE_POLL_INTERVAL_SECONDS, float(interval_seconds or MIN_ROUTE_POLL_INTERVAL_SECONDS))
    fast_poll_seconds = min(poll_interval_seconds, ACTIVE_ROUTE_FAST_POLL_SECONDS)
    mirror_workers = max(1, int(max_workers or 1))
    audit('qqma_mirror_listener_started', worker_url=worker_url, interval_seconds=poll_interval_seconds, fast_poll_seconds=fast_poll_seconds, dry_run=bool(dry_run), polling_mode='pending_fast_observing_normal', max_workers=mirror_workers)
    next_full_scan_at = 0.0
    wake_requested = True
    while not STOP.is_set():
        try:
            POLL_WAKE.clear()
            now = time.monotonic()
            # Every listener cycle lets scan_once expire pending runs before it
            # reads its live route snapshot.  A fast cycle then polls only
            # genuine pending routes; observing subscriptions keep the normal
            # cadence unless a source-reply wake explicitly asks for a full
            # immediate scan.
            full_scan = wake_requested or now >= next_full_scan_at
            scan_once(
                worker_url=worker_url,
                dry_run=dry_run,
                max_workers=mirror_workers,
                poll_states=None if full_scan else frozenset({'pending'}),
            )
            if full_scan:
                next_full_scan_at = time.monotonic() + poll_interval_seconds
            # Re-read after scanning: expiry can clear the final pending run,
            # and an old snapshot must not keep the listener at 0.5 seconds.
            route_list = active_routes()
            now = time.monotonic()
            wait_seconds = (
                min(fast_poll_seconds, max(0.0, next_full_scan_at - now))
                if _has_pending_route(route_list)
                else max(0.0, next_full_scan_at - now)
            )
        except Exception as exc:
            audit('qqma_mirror_listener_error', error_type=exc.__class__.__name__, error_message=str(exc)[:240])
            wait_seconds = poll_interval_seconds
        wake_requested = POLL_WAKE.wait(wait_seconds)
    audit('qqma_mirror_listener_stopped')


def start_listener(*, worker_url: str, interval_seconds: float = 2.0, dry_run: bool = False, max_workers: int = 1) -> None:
    global THREAD
    if THREAD and THREAD.is_alive():
        return
    STOP.clear()
    POLL_WAKE.clear()
    THREAD = threading.Thread(target=_loop, args=(worker_url, interval_seconds, dry_run, max_workers), name='qqma-session-mirror', daemon=True)
    THREAD.start()
    audit('qqma_mirror_listener_thread_started', worker_url=worker_url, interval_seconds=float(interval_seconds or 0), dry_run=bool(dry_run), max_workers=int(max_workers or 1))


def listener_status() -> dict[str, Any]:
    alive = bool(THREAD and THREAD.is_alive())
    return {
        'alive': alive,
        'stop_set': bool(STOP.is_set()),
        'thread_name': THREAD.name if THREAD else '',
    }


def ensure_listener(*, worker_url: str, interval_seconds: float = 2.0, dry_run: bool = False, max_workers: int = 1) -> dict[str, Any]:
    before = listener_status()
    if not before['alive']:
        start_listener(worker_url=worker_url, interval_seconds=interval_seconds, dry_run=dry_run, max_workers=max_workers)
    after = listener_status()
    if not before['alive'] and after['alive']:
        audit('qqma_mirror_listener_recovered', worker_url=worker_url, interval_seconds=float(interval_seconds or 0), dry_run=bool(dry_run), max_workers=int(max_workers or 1))
    return {'before': before, 'after': after, 'recovered': bool((not before['alive']) and after['alive'])}


def stop_listener() -> None:
    STOP.set()
    POLL_WAKE.set()
