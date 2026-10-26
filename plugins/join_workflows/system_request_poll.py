from __future__ import annotations

import threading
import time
from typing import Any, TYPE_CHECKING

from qq_agent_service.app.config_service import load_runtime_config
from qq_agent_service.app.group_registry import is_feature_enabled
from qq_agent_service.app.snowluma_client import get_snowluma_client
from plugins.join_workflows import review

if TYPE_CHECKING:
    from plugins.join_workflows.plugin import JoinWorkflowsPlugin


POLL_INTERVAL_SECONDS = 30
POLL_FAILURE_INTERVAL_SECONDS = 60
JOIN_REQUEST_MAX_AGE_SECONDS = 72 * 60 * 60


def _request_id_timestamp_seconds(flag: str) -> float:
    raw = str(flag or '').strip()
    if not raw.isdigit():
        return 0.0
    value = int(raw)
    if value >= 10**15:
        return value / 1_000_000.0
    if value >= 10**12:
        return value / 1_000.0
    if value >= 10**9:
        return float(value)
    return 0.0


def _is_stale_join_row(row: dict[str, Any], now_ts: float | None = None) -> bool:
    timestamp = _request_id_timestamp_seconds(str(row.get('request_id') or row.get('flag') or ''))
    return timestamp > 0 and float(now_ts if now_ts is not None else time.time()) - timestamp > JOIN_REQUEST_MAX_AGE_SECONDS


def _join_rows(body: dict[str, Any]) -> list[dict[str, Any]]:
    data = body.get('data') if isinstance(body, dict) else {}
    if not isinstance(data, dict):
        return []
    rows = data.get('join_requests') or data.get('JoinRequest') or []
    return [row for row in list(rows or []) if isinstance(row, dict)]


def _join_event(row: dict[str, Any]) -> dict[str, Any] | None:
    request_id = str(row.get('request_id') or row.get('flag') or '').strip()
    group_id = str(row.get('group_id') or '').strip()
    user_id = str(row.get('user_id') or row.get('requester_uin') or row.get('invitor_uin') or '').strip()
    comment = str(row.get('comment') or row.get('answer') or row.get('message') or '').strip()
    if not request_id or not group_id or not user_id:
        return None
    return {'post_type': 'request', 'request_type': 'group', 'sub_type': 'add', 'group_id': group_id, 'user_id': user_id, 'flag': request_id, 'comment': comment, 'message': comment}


def _doubt_friend_rows(body: dict[str, Any]) -> list[dict[str, Any]]:
    data = body.get('data') if isinstance(body, dict) else []
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if isinstance(data, dict):
        rows = data.get('requests') or data.get('friend_requests') or data.get('items') or []
        return [row for row in list(rows or []) if isinstance(row, dict)]
    return []


def _friend_event(row: dict[str, Any], source: str) -> dict[str, str] | None:
    flag = str(row.get('flag') or row.get('request_id') or '').strip()
    if not flag:
        return None
    return {
        'flag': flag,
        'user_id': str(row.get('user_id') or row.get('requester_uin') or '').strip(),
        'verification': str(row.get('comment') or row.get('reason') or row.get('answer') or row.get('message') or '').strip(),
        'nickname': str(row.get('nickname') or row.get('requester_nick') or '').strip(),
        'source': source,
    }


class SystemRequestPoller:
    """Single plugin-owned lifecycle for SnowLuma friend and group request polling."""

    def __init__(self, plugin: JoinWorkflowsPlugin) -> None:
        self._plugin = plugin
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _audit(self, event_type: str, **details: Any) -> None:
        self._plugin.services.audit(event_type, **details)

    def poll_doubt_friend_once(self) -> dict[str, Any]:
        response = get_snowluma_client().get_doubt_friends_add_request(count=20)
        body = response.get('body') if isinstance(response.get('body'), dict) else {}
        if not bool(response.get('ok', False)):
            self._audit('friend_request_system_poll_failed', status_code=int(response.get('status_code') or 0), message=str(body.get('message') or body.get('wording') or '')[:160])
            return {'ok': False, 'polled': 0, 'handled': 0, 'skipped': 0}
        rows = _doubt_friend_rows(body)
        handled = skipped = 0
        for row in rows:
            event = _friend_event(row, 'doubt_poll')
            if event is None:
                skipped += 1
                self._audit('friend_request_system_poll_row_skipped', reason='missing_flag', row_keys=sorted(str(key) for key in row.keys())[:20])
                continue
            decision = self._plugin.approve_friend_request(event, 'doubt_friend_request')
            if decision.get('outcome') == 'failed':
                self._audit('friend_request_system_poll_plugin_failed', flag=str(event.get('flag') or ''))
                return {'ok': False, 'polled': len(rows), 'handled': handled, 'skipped': skipped}
            if not (decision.get('outcome') == 'processed' and isinstance(decision.get('result'), dict)):
                skipped += 1
                self._audit('friend_request_system_poll_row_skipped', reason='plugin_unavailable', flag=str(event.get('flag') or ''))
                continue
            handled += 1
        if rows:
            self._audit('friend_request_system_poll_completed', row_count=len(rows), handled=handled, skipped=skipped)
        return {'ok': True, 'polled': len(rows), 'handled': handled, 'skipped': skipped}

    def poll_group_join_once(self) -> dict[str, Any]:
        response = get_snowluma_client().call_background_api('get_group_system_msg', {}, timeout=12)
        body = response.get('body') if isinstance(response.get('body'), dict) else {}
        if not bool(response.get('ok', False)):
            self._audit('join_request_system_poll_failed', status_code=int(response.get('status_code') or 0), message=str(body.get('message') or body.get('wording') or '')[:160])
            return {'ok': False, 'polled': 0, 'handled': 0, 'skipped': 0}
        rows = _join_rows(body)
        handled = skipped = 0
        saw_unchecked = False
        for row in rows:
            if bool(row.get('checked', False)):
                skipped += 1
                continue
            request_id = str(row.get('request_id') or row.get('flag') or '').strip()
            if _is_stale_join_row(row):
                skipped += 1
                self._audit('join_request_system_poll_row_skipped', reason='stale_request_id', flag=request_id, group_id=str(row.get('group_id') or ''), user_id=str(row.get('user_id') or row.get('requester_uin') or row.get('invitor_uin') or ''))
                continue
            status = review.processed_status(request_id)
            if status:
                skipped += 1
                self._audit('join_request_system_poll_row_skipped', reason='already_processed', flag=request_id, existing_status=status, group_id=str(row.get('group_id') or ''), user_id=str(row.get('user_id') or row.get('requester_uin') or row.get('invitor_uin') or ''))
                continue
            saw_unchecked = True
            event = _join_event(row)
            if event is None:
                skipped += 1
                self._audit('join_request_system_poll_row_skipped', reason='missing_required_fields', row_keys=sorted(str(key) for key in row.keys())[:20])
                continue
            group_id, user_id, flag = str(event['group_id']), str(event['user_id']), str(event['flag'])
            if not (is_feature_enabled(group_id, 'join_request_review') or is_feature_enabled(group_id, 'join_request_auto_approve')):
                skipped += 1
                self._audit('join_request_system_poll_group_disabled', group_id=group_id, user_id=user_id, flag=flag)
                continue
            self._audit('join_request_system_poll_dispatch_started', group_id=group_id, user_id=user_id, flag=flag)
            result = self._plugin.handle_group_add_request(event, audit=self._plugin._workflow_audit)
            if not isinstance(result, dict):
                skipped += 1
                self._audit('join_request_system_poll_plugin_unavailable', group_id=group_id, user_id=user_id, flag=flag)
                continue
            handled += 1
        if handled or saw_unchecked:
            self._audit('join_request_system_poll_completed', row_count=len(rows), handled=handled, skipped=skipped)
        return {'ok': True, 'polled': len(rows), 'handled': handled, 'skipped': skipped}

    def _run(self) -> None:
        poll_join_next = False
        while not self._stop.is_set():
            try:
                cleanup = review.cleanup_state()
                self._audit('join_workflows_state_maintenance_completed', **dict(cleanup))
            except Exception as exc:
                self._audit('join_workflows_state_maintenance_failed', error_type=exc.__class__.__name__)
            result: dict[str, Any] = {'ok': False}
            kind = 'join' if poll_join_next else 'friend'
            try:
                if kind == 'join':
                    config = load_runtime_config()
                    enabled = bool((config.get('join_request_review') or {}).get('enabled', False)) if isinstance(config, dict) else False
                    result = self.poll_group_join_once() if enabled else {'ok': True, 'polled': 0, 'handled': 0}
                else:
                    result = self.poll_doubt_friend_once()
            except Exception as exc:
                self._audit('system_request_poll_error', kind=kind, error=str(exc)[:200])
            poll_join_next = not poll_join_next
            self._stop.wait(POLL_INTERVAL_SECONDS if bool(result.get('ok')) else POLL_FAILURE_INTERVAL_SECONDS)

    def start(self) -> str:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return 'already_running'
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name='system-request-poll', daemon=True)
            self._thread.start()
        self._audit('system_request_poll_started', interval_seconds=POLL_INTERVAL_SECONDS, failure_interval_seconds=POLL_FAILURE_INTERVAL_SECONDS, mode='serialized_alternating')
        return 'started'

    def stop(self, timeout_seconds: float = 3.0) -> str:
        with self._lock:
            thread = self._thread
            if thread is None or not thread.is_alive():
                self._thread = None
                self._stop.set()
                return 'not_running'
            self._stop.set()
        thread.join(timeout=max(0.0, float(timeout_seconds)))
        with self._lock:
            if thread.is_alive():
                raise RuntimeError('system_request_poll_stop_timeout')
            self._thread = None
        self._audit('system_request_poll_stopped')
        return 'stopped'
