from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from typing import Any
import urllib.request

from qq_agent_service.app.audit_logger import audit, preview_text, safe_group_id, safe_user_id
from qq_agent_service.app.outbound_service import send_group_reply, send_private_reply
from qq_agent_service.app.state import append_turn


def _post_json(url: str, payload: dict[str, Any], timeout_seconds: int) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(url, data=body, headers={'Content-Type': 'application/json; charset=utf-8'}, method='POST')
    with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
        return json.loads(resp.read().decode('utf-8'))


def start_qqma_deferred_relay(
    *,
    scene: str,
    user_id: str,
    group_id: str,
    message_id: str,
    task_type: str,
    worker_url: str,
    session_key: str,
    latest_assistant_timestamp: int | float = 0,
    timeout_seconds: int = 240,
    poll_interval_ms: int = 2500,
) -> None:
    target_id = str(group_id or user_id or '')
    if not target_id or not session_key:
        audit('qqma_deferred_relay_skipped', scene=scene, user_id=safe_user_id(user_id), group_id=safe_group_id(group_id), message_id=str(message_id or ''), reason='missing_target_or_session')
        return

    def _runner() -> None:
        try:
            audit('qqma_deferred_relay_started', scene=scene, user_id=safe_user_id(user_id), group_id=safe_group_id(group_id), message_id=str(message_id or ''), task_type=str(task_type or ''), session_key=session_key, min_assistant_timestamp=int(float(latest_assistant_timestamp or 0)))
            payload = {
                'session_key': session_key,
                'min_assistant_timestamp': float(latest_assistant_timestamp or 0),
                'timeout_seconds': int(timeout_seconds),
                'poll_interval_ms': int(poll_interval_ms),
            }
            result = _post_json(f"{worker_url.rstrip('/')}/poll-final", payload, timeout_seconds=int(timeout_seconds) + 20)
            reply = str(result.get('reply', '') or '').strip()
            if not bool(result.get('ok')) or not reply:
                audit('qqma_deferred_relay_no_reply', scene=scene, user_id=safe_user_id(user_id), group_id=safe_group_id(group_id), message_id=str(message_id or ''), session_key=session_key, attempts=result.get('attempts'), error_type=str(result.get('error_type', '') or ''))
                return
            if scene == 'group':
                send_result = send_group_reply(target_id, reply, source='qqma_deferred_relay', context={'inbound_message_id': str(message_id or ''), 'sender_user_id': str(user_id or '')}, mention_sender=True)
            else:
                send_result = send_private_reply(target_id, reply, source='qqma_deferred_relay', context={'inbound_message_id': str(message_id or '')})
            append_turn(user_id, group_id, 'assistant', reply)
            audit('qqma_deferred_relay_sent', scene=scene, user_id=safe_user_id(user_id), group_id=safe_group_id(group_id), message_id=str(message_id or ''), session_key=session_key, reply_preview=preview_text(reply, 160), send_success=bool(send_result.get('success', False)), sent_at=datetime.now(timezone.utc).isoformat())
        except Exception as exc:
            audit('qqma_deferred_relay_failed', scene=scene, user_id=safe_user_id(user_id), group_id=safe_group_id(group_id), message_id=str(message_id or ''), session_key=session_key, error_type=exc.__class__.__name__, error_message=str(exc)[:300])

    threading.Thread(target=_runner, daemon=True).start()
