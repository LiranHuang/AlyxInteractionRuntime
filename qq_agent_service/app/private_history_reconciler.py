from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from qq_agent_service.app.audit_logger import audit, preview_text, safe_user_id

SERVICE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE_PATH = SERVICE_ROOT / 'state' / 'private_history_reconcile.json'
Dispatch = Callable[[dict[str, Any]], bool]


def _response_data(response: dict[str, Any]) -> Any:
    body = response.get('body') if isinstance(response, dict) else {}
    return body.get('data') if isinstance(body, dict) else None


def _history_rows(response: dict[str, Any]) -> list[dict[str, Any]]:
    data = _response_data(response)
    if isinstance(data, dict):
        rows = data.get('messages') or data.get('message_list') or data.get('items') or []
    else:
        rows = data if isinstance(data, list) else []
    return [row for row in list(rows or []) if isinstance(row, dict)]


def _friend_ids(response: dict[str, Any]) -> list[str]:
    data = _response_data(response)
    rows = data if isinstance(data, list) else ((data or {}).get('friends') if isinstance(data, dict) else [])
    result: list[str] = []
    for row in list(rows or []):
        if not isinstance(row, dict):
            continue
        user_id = str(row.get('user_id') or row.get('uin') or row.get('qq') or '').strip()
        if user_id and user_id not in result:
            result.append(user_id)
    return result


def _message_id(row: dict[str, Any]) -> str:
    return str(row.get('message_id') or row.get('id') or '').strip()


def _message_time(row: dict[str, Any]) -> float:
    try:
        return float(row.get('time') or row.get('timestamp') or 0)
    except (TypeError, ValueError):
        return 0.0


def _sender_id(row: dict[str, Any]) -> str:
    sender = row.get('sender') if isinstance(row.get('sender'), dict) else {}
    return str(sender.get('user_id') or sender.get('uin') or row.get('user_id') or '').strip()


def _raw_message(row: dict[str, Any]) -> str:
    raw = row.get('raw_message')
    if raw not in (None, ''):
        return str(raw)
    message = row.get('message')
    if isinstance(message, str):
        return message
    if isinstance(message, list):
        parts: list[str] = []
        for segment in message:
            if not isinstance(segment, dict):
                continue
            data = segment.get('data') if isinstance(segment.get('data'), dict) else {}
            if str(segment.get('type') or '') == 'text':
                parts.append(str(data.get('text') or ''))
        return ''.join(parts)
    return ''


def _build_event(row: dict[str, Any], *, user_id: str, self_id: str) -> dict[str, Any]:
    sender = row.get('sender') if isinstance(row.get('sender'), dict) else {}
    message = row.get('message')
    if not isinstance(message, (str, list)):
        message = _raw_message(row)
    return {
        'time': int(_message_time(row) or time.time()),
        'self_id': int(self_id) if str(self_id).isdigit() else self_id,
        'post_type': 'message',
        'message_type': 'private',
        'sub_type': str(row.get('sub_type') or 'friend'),
        'message_id': row.get('message_id') or row.get('id'),
        'user_id': int(user_id) if str(user_id).isdigit() else user_id,
        'target_id': int(self_id) if str(self_id).isdigit() else self_id,
        'message': message,
        'raw_message': _raw_message(row),
        'sender': dict(sender),
        'source': 'snowluma_history_reconcile',
        '_qqagent_history_reconciled': True,
    }


class PrivateHistoryReconciler:
    def __init__(
        self,
        *,
        client: Any,
        config: dict[str, Any],
        priority_user_ids: list[str],
        auth_header: str,
        auth_token: str,
        state_path: Path = DEFAULT_STATE_PATH,
        dispatch: Dispatch | None = None,
    ) -> None:
        self.client = client
        self.config = dict(config or {})
        self.priority_user_ids = list(dict.fromkeys(str(x).strip() for x in priority_user_ids if str(x).strip()))
        self.auth_header = str(auth_header or 'Authorization')
        self.auth_token = str(auth_token or '')
        self.state_path = Path(state_path)
        self.dispatch = dispatch or self._dispatch_http
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self._state_lock = threading.RLock()
        self._friends: list[str] = []
        self._friend_index = 0

    @property
    def self_id(self) -> str:
        return str(getattr(self.client, 'snowluma_account_id', '') or '').strip()

    def _load_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_path.read_text(encoding='utf-8'))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_state(self, state: dict[str, Any]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(self.state_path.suffix + '.tmp')
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
        tmp.replace(self.state_path)

    def _dispatch_http(self, event: dict[str, Any]) -> bool:
        headers = {'x-qqagent-transport': 'snowluma_history'}
        if self.auth_token:
            headers[self.auth_header] = self.auth_token
        try:
            response = httpx.post(
                str(self.config.get('webhook_url') or 'http://127.0.0.1:18910/api/v1/webhooks/snowluma'),
                json=event,
                headers=headers,
                timeout=float(self.config.get('dispatch_timeout_seconds') or 5),
            )
            if response.status_code < 200 or response.status_code >= 300:
                return False
            body = response.json() if response.text else {}
            return bool(isinstance(body, dict) and body.get('accepted'))
        except Exception as exc:
            audit('private_history_reconcile_dispatch_failed', error=preview_text(str(exc), 200))
            return False

    def refresh_friends(self) -> bool:
        response = self.client.get_friend_list()
        if not bool(response.get('ok')):
            audit('private_history_reconcile_friend_list_failed', error=str(response.get('error') or 'api_failed'))
            return False
        friends = [user_id for user_id in _friend_ids(response) if user_id != self.self_id]
        self._friends = friends
        self._friend_index = self._friend_index % max(1, len(friends))
        audit('private_history_reconcile_friend_list_refreshed', friend_count=len(friends))
        return True

    def reconcile_user(self, user_id: str, *, now: float | None = None) -> dict[str, int | bool]:
        uid = str(user_id or '').strip()
        if not uid or uid == self.self_id:
            return {'ok': False, 'seeded': False, 'recovered': 0}
        response = self.client.get_friend_msg_history(uid, count=int(self.config.get('history_count') or 50))
        if not bool(response.get('ok')):
            audit('private_history_reconcile_poll_failed', user_id=safe_user_id(uid), error=str(response.get('error') or 'api_failed'))
            return {'ok': False, 'seeded': False, 'recovered': 0}

        rows = sorted(_history_rows(response), key=lambda row: (_message_time(row), _message_id(row)))
        timestamp = float(now if now is not None else time.time())
        max_age = max(30, int(self.config.get('replay_max_age_seconds') or 900))
        max_seen = max(50, int(self.config.get('max_seen_per_user') or 300))
        recovered = 0
        with self._state_lock:
            state = self._load_state()
            users = state.setdefault('users', {})
            user_state = users.get(uid) if isinstance(users.get(uid), dict) else {}
            initialized = bool(user_state.get('initialized'))
            seen = [str(x) for x in list(user_state.get('seen_message_ids') or []) if str(x)]
            seen_set = set(seen)

            if not initialized:
                for row in rows:
                    mid = _message_id(row)
                    if mid:
                        seen.append(mid)
                        seen_set.add(mid)
                users[uid] = {
                    'initialized': True,
                    'seen_message_ids': seen[-max_seen:],
                    'last_poll_ts': timestamp,
                }
                self._save_state(state)
                audit('private_history_reconcile_seeded', user_id=safe_user_id(uid), message_count=len(rows))
                return {'ok': True, 'seeded': True, 'recovered': 0}

            for row in rows:
                mid = _message_id(row)
                if not mid or mid in seen_set:
                    continue
                sender_id = _sender_id(row)
                age = timestamp - _message_time(row) if _message_time(row) > 0 else max_age + 1
                if sender_id == uid and -30 <= age <= max_age:
                    event = _build_event(row, user_id=uid, self_id=self.self_id)
                    if self.dispatch(event):
                        recovered += 1
                        seen.append(mid)
                        seen_set.add(mid)
                        audit(
                            'private_history_message_recovered',
                            user_id=safe_user_id(uid),
                            message_id=mid,
                            age_seconds=max(0, int(age)),
                            content_preview=preview_text(_raw_message(row), 120),
                        )
                    continue
                seen.append(mid)
                seen_set.add(mid)

            users[uid] = {
                'initialized': True,
                'seen_message_ids': seen[-max_seen:],
                'last_poll_ts': timestamp,
            }
            self._save_state(state)
        return {'ok': True, 'seeded': False, 'recovered': recovered}

    def _loop(self) -> None:
        priority_interval = max(30.0, float(self.config.get('priority_interval_seconds') or 30))
        rotation_interval = max(60.0, float(self.config.get('rotation_interval_seconds') or 60))
        refresh_interval = max(60.0, float(self.config.get('friend_list_refresh_seconds') or 300))
        next_priority = 0.0
        next_rotation = 0.0
        next_refresh = 0.0
        while not self.stop_event.is_set():
            now = time.monotonic()
            did_history_poll = False
            try:
                if now >= next_refresh:
                    self.refresh_friends()
                    next_refresh = now + refresh_interval
                if now >= next_priority:
                    for user_id in self.priority_user_ids:
                        self.reconcile_user(user_id)
                    next_priority = time.monotonic() + priority_interval
                    if next_rotation == 0.0:
                        next_rotation = time.monotonic() + rotation_interval
                    did_history_poll = True
                if not did_history_poll and now >= next_rotation and self._friends:
                    user_id = self._friends[self._friend_index % len(self._friends)]
                    self._friend_index = (self._friend_index + 1) % len(self._friends)
                    if user_id not in self.priority_user_ids:
                        self.reconcile_user(user_id)
                    next_rotation = time.monotonic() + rotation_interval
            except Exception as exc:
                audit('private_history_reconcile_loop_error', error=preview_text(str(exc), 200))
            self.stop_event.wait(0.5)

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._loop, name='private-history-reconcile', daemon=True)
        self.thread.start()
        audit(
            'private_history_reconcile_started',
            priority_user_count=len(self.priority_user_ids),
            priority_interval_seconds=max(30.0, float(self.config.get('priority_interval_seconds') or 30)),
            rotation_interval_seconds=max(60.0, float(self.config.get('rotation_interval_seconds') or 60)),
        )

    def stop(self) -> None:
        self.stop_event.set()
        audit('private_history_reconcile_stopped')


_RECONCILER: PrivateHistoryReconciler | None = None


def start_private_history_reconciler(**kwargs: Any) -> PrivateHistoryReconciler:
    global _RECONCILER
    if _RECONCILER is None:
        _RECONCILER = PrivateHistoryReconciler(**kwargs)
    _RECONCILER.start()
    return _RECONCILER


def stop_private_history_reconciler() -> None:
    if _RECONCILER is not None:
        _RECONCILER.stop()
