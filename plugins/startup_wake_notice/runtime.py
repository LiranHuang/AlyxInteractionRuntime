from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from alyx_plugin_sdk import FrameworkBridge
from alyx_interaction_runtime.app.config_service import get_state_root


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STATE_DIR = get_state_root()
_STATE_DIR = DEFAULT_STATE_DIR
_AUDIT: Callable[..., None] = lambda *_args, **_kwargs: None
_FRAMEWORK: FrameworkBridge | None = None


def configure(*, state_dir: str | Path | None = None, audit: Callable[..., None] | None = None, framework: FrameworkBridge | None = None) -> None:
    global _STATE_DIR, _AUDIT, _FRAMEWORK
    candidate = Path(state_dir) if state_dir else DEFAULT_STATE_DIR
    _STATE_DIR = candidate if candidate.is_absolute() else PROJECT_ROOT / candidate
    _AUDIT = audit or (lambda *_args, **_kwargs: None)
    _FRAMEWORK = framework


def _audit(event_type: str, **details: Any) -> None:
    _AUDIT(event_type, **details)


def _framework() -> FrameworkBridge:
    if _FRAMEWORK is None:
        raise RuntimeError('startup wake notice framework bridge is not configured')
    return _FRAMEWORK


def _state_path() -> Path:
    return _STATE_DIR / 'startup_wake_notice.json'


def _lock_path() -> Path:
    return _STATE_DIR / 'startup_wake_notice.lock'


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _today_in_tz(tz_name: str) -> str:
    try:
        return datetime.now(ZoneInfo(str(tz_name or 'Asia/Shanghai'))).strftime('%Y-%m-%d')
    except Exception:
        return datetime.now().strftime('%Y-%m-%d')


def _is_primary_runtime(config: dict[str, Any]) -> bool:
    staging = config.get('staging', {}) if isinstance(config.get('staging'), dict) else {}
    outbound = config.get('outbound', {}) if isinstance(config.get('outbound'), dict) else {}
    if bool(staging.get('outbound_dry_run', False) or outbound.get('dry_run', False) or staging.get('enabled', False)):
        return False
    bridge = config.get('bridge', {}) if isinstance(config.get('bridge'), dict) else {}
    outbound_url = str(bridge.get('outbound_url', '') or '')
    return not outbound_url or ':18910' in outbound_url


def _targets(feature: dict[str, Any]) -> list[str]:
    raw = list(feature.get('groups', []) or []) if isinstance(feature, dict) else []
    if raw:
        return [str(item).strip() for item in raw if str(item).strip()]
    return _framework().feature_groups('startup_wake_notice')


def _feature_config() -> dict[str, Any]:
    value = _framework().feature_config('startup_wake_notice')
    return dict(value) if isinstance(value, dict) else {}


def run_once() -> None:
    config = _framework().runtime_config()
    feature = _feature_config()
    if not bool(feature.get('enabled', False)):
        return
    if not _is_primary_runtime(config):
        _audit('startup_wake_notice_skipped_not_primary_runtime')
        return

    lock_path = _lock_path()
    lock_fd: int | None = None
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        _audit('startup_wake_notice_lock_skip')
        return
    except Exception as exc:
        _audit('startup_wake_notice_failed', error=str(exc)[:200])
        return

    try:
        tz_name = str(feature.get('timezone', 'Asia/Shanghai') or 'Asia/Shanghai')
        date_key = _today_in_tz(tz_name)
        message = str(feature.get('message', '') or '').strip()
        targets = _targets(feature)
        _audit('startup_wake_notice_started', date=date_key, timezone=tz_name, targets=targets)
        if not message:
            _audit('startup_wake_notice_no_message', date=date_key, timezone=tz_name)
            return
        if not targets:
            _audit('startup_wake_notice_no_targets', date=date_key, timezone=tz_name)
            return

        state = _read_json(_state_path())
        last_date = str(state.get('last_sent_date', '') or '')
        sent_groups = state.get('sent_groups', {}) if isinstance(state.get('sent_groups'), dict) else {}
        if last_date != date_key:
            sent_groups = {}

        updated = False
        for group_id in targets:
            if not _framework().feature_enabled(group_id, 'startup_wake_notice'):
                _audit('startup_wake_notice_skipped_group_disabled', date=date_key, timezone=tz_name, group_id=group_id, success=False)
                continue
            if isinstance(sent_groups.get(group_id), dict):
                _audit('startup_wake_notice_skipped_already_sent', date=date_key, timezone=tz_name, group_id=group_id, success=True)
                continue
            _audit('startup_wake_notice_send_attempt', date=date_key, timezone=tz_name, group_id=group_id, success=False)
            result = _framework().send_group_text(group_id, message, source='startup_wake_notice', context={'date': date_key, 'timezone': tz_name})
            success = bool(result.get('success', False)) if isinstance(result, dict) else False
            retcode = result.get('retcode') if isinstance(result, dict) else None
            if success:
                sent_groups[group_id] = {'sent_at': _now_iso(), 'retcode': retcode if retcode is not None else 0}
                updated = True
                _audit('startup_wake_notice_sent', date=date_key, timezone=tz_name, group_id=group_id, success=True, retcode=retcode if retcode is not None else 0)
            else:
                _audit('startup_wake_notice_failed', date=date_key, timezone=tz_name, group_id=group_id, success=False, retcode=retcode if retcode is not None else -1)

        if updated:
            _write_json(_state_path(), {'last_sent_date': date_key, 'timezone': tz_name, 'sent_groups': sent_groups})
            _audit('startup_wake_notice_state_written', date=date_key, timezone=tz_name, sent_group_count=len(sent_groups))
    finally:
        if lock_fd is not None:
            with contextlib.suppress(Exception):
                os.close(lock_fd)
        with contextlib.suppress(Exception):
            lock_path.unlink(missing_ok=True)


def _thread_entry(delay_seconds: int) -> None:
    try:
        time.sleep(max(0, int(delay_seconds)))
        run_once()
    except Exception as exc:
        _audit('startup_wake_notice_failed', error=str(exc)[:200])


def lifecycle_start() -> str:
    feature = _feature_config()
    if not bool(feature.get('enabled', False)):
        return 'disabled'
    delay_seconds = int(feature.get('send_after_startup_seconds', 10) or 10)
    threading.Thread(target=_thread_entry, args=(delay_seconds,), name='startup-wake-notice', daemon=True).start()
    return 'scheduled'
