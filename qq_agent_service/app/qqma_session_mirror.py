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
from qq_agent_service.app.audit_logger import audit, preview_text, safe_group_id, safe_user_id
from qq_agent_service.app.napcat_client import get_napcat_client
from qq_agent_service.app.outbound_service import send_group_reply, send_private_reply
from qq_agent_service.app.reply_normalizer import normalize_model_reply_with_metadata
from qq_agent_service.app.user_profile_service import apply_affinity_delta
from qq_agent_service.app.qqma_session_routes import active_routes, latest_turn_for_session_before, turn_for_run, update_route_cursor, extend_route_observe_window, complete_route_runs, mark_route_typing_activity, claim_route_delivery_signature, release_route_delivery_signature

STOP = threading.Event()
THREAD: threading.Thread | None = None

SILENCE_TOKENS = {'NO_REPLY', '__NO_REPLY__'}
JOIN_REQUEST_REVIEW_DECISIONS = {'approve', 'manual_review', 'reject'}
INTERNAL_DELIVERY_STATUS_PREFIXES = (
    'no further action needed',
    'already delivered',
)


def _is_internal_delivery_status(text: str) -> bool:
    clean = ' '.join(str(text or '').strip().lower().split())
    if not clean:
        return False
    return any(clean.startswith(prefix) for prefix in INTERNAL_DELIVERY_STATUS_PREFIXES) and 'delivered' in clean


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


def _send_private_typing_status(user_id: str | None, *, route_key: str = '', session_id: str = '', dry_run: bool = False) -> bool:
    uid = str(user_id or '').strip()
    if not uid or not uid.isdigit():
        audit('private_typing_status_skipped', route_key=route_key, session_id=session_id, reason='invalid_user_id', user_id=safe_user_id(uid))
        return False
    if dry_run:
        audit('private_typing_status_dry_run', route_key=route_key, session_id=session_id, user_id=safe_user_id(uid))
        return True
    try:
        result = get_napcat_client().set_input_status(uid, event_type=1)
        success = bool(result.get('ok'))
        audit('private_typing_status_sent', route_key=route_key, session_id=session_id, user_id=safe_user_id(uid), success=success, status_code=int(result.get('status_code') or 0), error=str(result.get('error') or '')[:80])
        return success
    except Exception as exc:
        audit('private_typing_status_failed', route_key=route_key, session_id=session_id, user_id=safe_user_id(uid), error_type=exc.__class__.__name__, error_message=str(exc)[:160])
        return False


def _append_billing_note(text: str, turn_context: dict[str, Any] | None) -> str:
    note = str((turn_context or {}).get('billing_note') or '').strip() if isinstance(turn_context, dict) else ''
    clean = str(text or '').strip()
    if not note or not clean or clean in SILENCE_TOKENS or note in clean:
        return clean
    return f'{clean}\n（{note}）'


def _normalized_output(output: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    raw = output.get('text') or output.get('reply') or ''
    normalized = normalize_model_reply_with_metadata(raw)
    text = str(normalized.get('reply') or '').strip()
    metadata = normalized.get('metadata') if isinstance(normalized.get('metadata'), dict) else {}
    if text in SILENCE_TOKENS or _is_internal_delivery_status(text):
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
    return apply_affinity_delta(
        user_id=uid,
        delta=affinity.get('delta', affinity.get('delta_affinity', 0)),
        delta_affinity=affinity.get('delta_affinity', affinity.get('delta', 0)),
        delta_trust=affinity.get('delta_trust', 0),
        event_type=str(affinity.get('event_type', 'casual') or 'casual'),
        scene_id=str(affinity.get('scene_id', '') or ''),
        branch_flag=str(affinity.get('branch_flag', '') or ''),
        chapter_progress=affinity.get('chapter_progress', None),
        confidence=affinity.get('confidence', 0.5),
        reason_tag=str(affinity.get('reason_tag', 'unclear') or 'unclear'),
        reason=str(affinity.get('reason', '') or ''),
        group_id=str(route.get('group_id') or ''),
        message_id=str(output.get('run_id') or output.get('id') or ''),
    )


def _apply_output_impression(metadata: dict[str, Any], route: dict[str, Any], output: dict[str, Any], speaker_user_id: str) -> dict[str, Any]:
    impression = metadata.get('impression') if isinstance(metadata.get('impression'), dict) else None
    uid = str(speaker_user_id or route.get('user_id') or '').strip()
    if not impression or not uid:
        return {'updated': False, 'reason': 'missing_impression_or_user'}
    return apply_user_impression_delta(
        user_id=uid,
        impression=impression,
        group_id=str(route.get('group_id') or ''),
        message_id=str(output.get('run_id') or output.get('id') or ''),
        source='qqma_mirror_reply',
    )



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


def _mention_user_ids(output: dict[str, Any], route: dict[str, Any], metadata: dict[str, Any] | None = None, turn: dict[str, Any] | None = None) -> list[str]:
    if _is_observed_non_at_output(output, turn):
        return []
    uid = _speaker_user_id(output, route, metadata)
    return [uid] if uid else []


def _scan_route(route: dict[str, Any], *, worker_url: str, dry_run: bool = False) -> int:
    delivered = 0
    route_key = str(route.get('route_key') or '').strip()
    session_id = str(route.get('session_id') or '').strip()
    if not route_key or not session_id:
        return 0
    scene = str(route.get('scene') or '').strip()
    active_run_ids = [str(x).strip() for x in (route.get('active_run_ids') if isinstance(route.get('active_run_ids'), list) else []) if str(x).strip()]
    last_submit_ms = int(route.get('qqma_last_submit_ms') or 0)
    after_ts = int(route.get('last_seen_timestamp_ms') or 0)
    seen_ids = {str(x) for x in (route.get('last_seen_output_ids') if isinstance(route.get('last_seen_output_ids'), list) else []) if str(x).strip()}
    try:
        payload = _post_json(
            f"{worker_url.rstrip('/')}/session-outputs",
            {
                'session_key': session_id,
                'after_timestamp_ms': after_ts,
                'limit': 20,
                'active_run_ids': [str(x) for x in (route.get('active_run_ids') if isinstance(route.get('active_run_ids'), list) else []) if str(x).strip()],
            },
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
        # Main path: only complete a pending run when upstream output carries a
        # concrete run_id that matches an active run. Do not guess completion
        # from run-less interim text (e.g. "Let me check...") because final
        # content may arrive later in the same polling window.
        terminal_run_id = output_run_id if output_run_id in active_run_ids else ''
        if output_run_id and active_run_ids and output_run_id not in active_run_ids and ts <= last_submit_ms:
            update_route_cursor(route_key, output_id=output_id, timestamp_ms=ts)
            extend_route_observe_window(route_key)
            audit(
                'qqma_mirror_stale_output_skipped',
                route_key=route_key,
                session_id=session_id,
                output_id=output_id,
                output_run_id=output_run_id,
                active_run_ids=active_run_ids[:8],
                timestamp_ms=ts,
                last_submit_ms=last_submit_ms,
            )
            continue
        if output_type == 'tool_activity':
            update_route_cursor(route_key, output_id=output_id, timestamp_ms=0)
            mark_route_typing_activity(route_key)
            # Sliding window: every tool activity refreshes observe TTL to keep
            # waiting for delayed final assistant outputs in the same session.
            extend_route_observe_window(route_key, observe_ms=300_000)
            if scene == 'private':
                _send_private_typing_status(route.get('user_id'), route_key=route_key, session_id=session_id, dry_run=dry_run)
            audit('qqma_mirror_tool_activity_observed', route_key=route_key, session_id=session_id, output_id=output_id, timestamp_ms=ts, observe_extend_ms=300000)
            continue
        turn_context = _turn_context_for_output(output, session_id)
        task_type = str((turn_context or {}).get('task_type') or '').strip()
        raw_text = str(output.get('text') or output.get('reply') or '').strip()
        if task_type == 'join_request_review':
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
            update_route_cursor(route_key, output_id=output_id, timestamp_ms=ts)
            if terminal_run_id:
                terminal_run_ids.add(terminal_run_id)
                complete_route_runs(route_key, [terminal_run_id])
            extend_route_observe_window(route_key)
            audit('qqma_mirror_silence_suppressed', route_key=route_key, session_id=session_id, output_id=output_id, timestamp_ms=ts, run_id=terminal_run_id)
            continue
        if dry_run:
            sent = {'success': True, 'dry_run': True}
        elif scene == 'group':
            group_id = str(route.get('group_id') or '').strip()
            text = _append_billing_note(text, turn_context)
            speaker_user_id = _speaker_user_id(output, route, metadata, turn_context)
            mention_ids = _mention_user_ids(output, route, metadata, turn_context)
            item_change_ret = cat_feeding.apply_item_changes_from_qqma(speaker_user_id, metadata.get('item_changes'), source='qqma_mirror_reply')
            if item_change_ret.get('changes'):
                audit('qqma_mirror_cat_feeding_item_changes', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(speaker_user_id), applied=bool(item_change_ret.get('applied')), reason=str(item_change_ret.get('reason') or ''), changes=item_change_ret.get('changes'))
                if not bool(item_change_ret.get('applied')):
                    text = '投喂道具库存不足喵，请先去猫猫士多店购买投喂道具。'
                    metadata['affinity'] = {'delta': 0, 'confidence': 1.0, 'reason_tag': 'cat_feeding_inventory_missing', 'reason': '投喂道具库存不足，未接受投喂'}
            affinity_ret = _apply_output_affinity(metadata, route, output, speaker_user_id)
            audit('qqma_mirror_affinity_applied', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(speaker_user_id), updated=bool(affinity_ret.get('updated', False)), reason=str(affinity_ret.get('reason', '') or ''), new_score=affinity_ret.get('new_score'))
            impression_ret = _apply_output_impression(metadata, route, output, speaker_user_id)
            audit('qqma_mirror_impression_applied', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(speaker_user_id), updated=bool(impression_ret.get('updated', False)), reason=str(impression_ret.get('reason', '') or ''), md_path=str(impression_ret.get('md_path') or ''))
            observed_non_at = _is_observed_non_at_output(output, turn_context)
            audit('qqma_mirror_reply_mentions_resolved', route_key=route_key, session_id=session_id, output_id=output_id, speaker_user_id=safe_user_id(speaker_user_id), mention_user_ids=[safe_user_id(x) for x in mention_ids[:8]], mention_sender=bool(mention_ids), source='observed_non_at_no_mention' if observed_non_at else 'qqma_json_user_id')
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
                    'quote_message_id': str((turn_context or {}).get('inbound_message_id') or '') if observed_non_at else '',
                    'current_turn': turn_context if isinstance(turn_context, dict) else {},
                },
                dedupe_ttl_seconds=3600,
                mention_user_ids=mention_ids,
                mention_sender=bool(mention_ids),
            )
        else:
            user_id = str(route.get('user_id') or '').strip()
            text = _append_billing_note(text, turn_context)
            item_change_ret = cat_feeding.apply_item_changes_from_qqma(user_id, metadata.get('item_changes'), source='qqma_mirror_reply')
            if item_change_ret.get('changes'):
                audit('qqma_mirror_cat_feeding_item_changes', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(user_id), applied=bool(item_change_ret.get('applied')), reason=str(item_change_ret.get('reason') or ''), changes=item_change_ret.get('changes'))
                if not bool(item_change_ret.get('applied')):
                    text = '投喂道具库存不足喵，请先去猫猫士多店购买投喂道具。'
                    metadata['affinity'] = {'delta': 0, 'confidence': 1.0, 'reason_tag': 'cat_feeding_inventory_missing', 'reason': '投喂道具库存不足，未接受投喂'}
            affinity_ret = _apply_output_affinity(metadata, route, output, user_id)
            audit('qqma_mirror_affinity_applied', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(user_id), updated=bool(affinity_ret.get('updated', False)), reason=str(affinity_ret.get('reason', '') or ''), new_score=affinity_ret.get('new_score'))
            impression_ret = _apply_output_impression(metadata, route, output, user_id)
            audit('qqma_mirror_impression_applied', route_key=route_key, session_id=session_id, output_id=output_id, user_id=safe_user_id(user_id), updated=bool(impression_ret.get('updated', False)), reason=str(impression_ret.get('reason', '') or ''), md_path=str(impression_ret.get('md_path') or ''))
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
            sent = send_private_reply(
                user_id,
                text,
                source='qqma_session_mirror',
                context={'session_id': session_id, 'output_id': output_id, 'qqma_reply': True},
                dedupe_ttl_seconds=3600,
            )
            if not bool(sent.get('success', False)) and delivery_signature:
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
        if success or bool(sent.get('skipped', False)):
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
            dry_run=bool(dry_run),
        )
    remaining_typing_run_ids = [rid for rid in active_run_ids if rid not in terminal_run_ids]
    state = str(route.get('qqma_poll_state') or '').strip()
    typing_until_ms = int(route.get('qqma_typing_until_ms') or 0)
    typing_allowed = state == 'pending' or typing_until_ms > int(time.time() * 1000)
    if scene == 'private' and remaining_typing_run_ids and typing_allowed:
        _send_private_typing_status(route.get('user_id'), route_key=route_key, session_id=session_id, dry_run=dry_run)
    return delivered


def scan_once(*, worker_url: str, dry_run: bool = False, max_workers: int = 3) -> int:
    routes = active_routes()
    if not routes:
        audit('qqma_mirror_no_active_routes', worker_url=str(worker_url or ''))
        return 0
    worker_count = max(1, min(int(max_workers or 1), len(routes)))
    if worker_count == 1:
        return sum(_scan_route(route, worker_url=worker_url, dry_run=dry_run) for route in routes)
    delivered = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix='qqma-mirror-poll') as pool:
        futures = [pool.submit(_scan_route, route, worker_url=worker_url, dry_run=dry_run) for route in routes]
        for future in concurrent.futures.as_completed(futures):
            try:
                delivered += int(future.result() or 0)
            except Exception as exc:
                audit('qqma_mirror_route_worker_failed', error_type=exc.__class__.__name__, error_message=str(exc)[:240])
    return delivered

def _loop(worker_url: str, interval_seconds: float, dry_run: bool) -> None:
    audit('qqma_mirror_listener_started', worker_url=worker_url, interval_seconds=interval_seconds, dry_run=bool(dry_run))
    while not STOP.is_set():
        try:
            scan_once(worker_url=worker_url, dry_run=dry_run)
        except Exception as exc:
            audit('qqma_mirror_listener_error', error_type=exc.__class__.__name__, error_message=str(exc)[:240])
        STOP.wait(max(0.1, float(interval_seconds)))
    audit('qqma_mirror_listener_stopped')


def start_listener(*, worker_url: str, interval_seconds: float = 2.0, dry_run: bool = False) -> None:
    global THREAD
    if THREAD and THREAD.is_alive():
        return
    STOP.clear()
    THREAD = threading.Thread(target=_loop, args=(worker_url, interval_seconds, dry_run), name='qqma-session-mirror', daemon=True)
    THREAD.start()


def stop_listener() -> None:
    STOP.set()
