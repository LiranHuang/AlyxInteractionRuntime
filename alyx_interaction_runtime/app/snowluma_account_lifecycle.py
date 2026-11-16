from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from typing import Any

import httpx
import yaml

from alyx_interaction_runtime.app.config_service import get_snowluma_adapter_config_path
from alyx_interaction_runtime.app.snowluma_account_runtime import STATE_PATH


DEFAULT_POLL_SECONDS = 30.0
TRANSIENT_PROBE_GRACE_SECONDS = 60.0


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _load_adapter_config() -> dict[str, Any]:
    path = get_snowluma_adapter_config_path()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return data if isinstance(data, dict) else {}


def snowluma_connection() -> dict[str, str]:
    root = _load_adapter_config()
    cfg = root.get("snowluma") if isinstance(root.get("snowluma"), dict) else root
    accounts = cfg.get("accounts") if isinstance(cfg.get("accounts"), dict) else {}
    default_account = accounts.get("default") if isinstance(accounts.get("default"), dict) else {}
    return {
        "webui_base": str(cfg.get("webui_base") or "http://127.0.0.1:6099/api").rstrip("/"),
        "onebot_base": str(cfg.get("onebot_base") or default_account.get("api_base") or cfg.get("api_base") or "http://127.0.0.1:3001").rstrip("/"),
        "configured_account_id": str(cfg.get("account_id") or default_account.get("self_id") or "").strip(),
        "access_token": str(os.environ.get("ALYX_SNOWLUMA_API_TOKEN") or cfg.get("access_token") or default_account.get("token") or "").strip(),
    }


def read_state() -> dict[str, Any]:
    try:
        value = json.loads(STATE_PATH.read_text(encoding="utf-8")) if STATE_PATH.exists() else {}
    except Exception:
        value = {}
    return value if isinstance(value, dict) else {}


def write_state(**updates: Any) -> dict[str, Any]:
    current = read_state()
    current.update(updates)
    current["updated_at"] = _now()
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = STATE_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.chmod(0o600)
    temporary.replace(STATE_PATH)
    return current


def _action(action: str, payload: dict[str, Any], timeout: float = 5.0) -> dict[str, Any]:
    cfg = snowluma_connection()
    headers = {"Content-Type": "application/json"}
    if cfg["access_token"]:
        headers["Authorization"] = f"Bearer {cfg['access_token']}"
    response = httpx.post(
        f"{cfg['onebot_base']}/{action.lstrip('/')}",
        json=dict(payload or {}),
        headers=headers,
        timeout=timeout,
        trust_env=False,
    )
    body = response.json() if response.text else {}
    if response.status_code != 200 or not isinstance(body, dict):
        raise RuntimeError(f"snowluma_action_failed:{action}:http_{response.status_code}")
    return body


def reconcile_once() -> dict[str, Any]:
    cfg = snowluma_connection()
    login = _action("get_login_info", {})
    login_data = login.get("data") if isinstance(login.get("data"), dict) else {}
    account_id = str(login_data.get("user_id") or "").strip()
    nickname = str(login_data.get("nickname") or login_data.get("nick") or "").strip()
    status = _action("get_status", {})
    status_data = status.get("data") if isinstance(status.get("data"), dict) else {}
    online = bool(status_data.get("online")) or str(status.get("status") or "").lower() == "ok"
    configured = cfg["configured_account_id"]
    if not account_id.isdigit() or not online or (configured and account_id != configured):
        return write_state(
            active_self_id="",
            nickname="",
            api_ready=False,
            reconcile_status="snowluma_login_account_unresolved" if not account_id.isdigit() or not online else "snowluma_configured_account_mismatch",
            observed_self_id=account_id,
            webui_base=cfg["webui_base"],
            webui_credential="",
            webui_credential_expires_at=0,
        )

    previous = read_state()
    generation = int(previous.get("generation") or 0)
    if str(previous.get("active_self_id") or "") != account_id:
        generation += 1
    ready = bool(status_data.get("online")) and bool(status_data.get("good", True))
    updates: dict[str, Any] = {
        "active_self_id": account_id,
        "observed_self_id": account_id,
        "nickname": nickname,
        "generation": generation,
        "api_ready": ready,
        "webui_base": cfg["webui_base"],
        "webui_credential": "",
        "webui_credential_expires_at": 0,
        "webhook_expected": ready,
        "reconcile_status": "ready" if ready else "snowluma_probe_failed",
        "runtime": "snowluma",
        "error": "",
    }
    was_ready = bool(previous.get("api_ready")) and str(previous.get("active_self_id") or "") == account_id
    if ready and not was_ready:
        updates["ready_since_at"] = _now()
        updates["ready_since_epoch"] = time.time()
    elif ready:
        for key in ("ready_since_at", "ready_since_epoch"):
            if key in previous:
                updates[key] = previous[key]
    if ready:
        updates["last_verified_epoch"] = time.time()
    return write_state(**updates)


def record_error(exc: BaseException) -> dict[str, Any]:
    previous = read_state()
    verified_age = time.time() - float(previous.get("last_verified_epoch") or 0)
    # A short transport failure is not evidence of logout or account rotation.
    # Explicit offline/mismatched probes still revoke readiness immediately.
    retain_ready = (
        isinstance(exc, httpx.TransportError)
        and bool(previous.get("api_ready"))
        and bool(previous.get("active_self_id"))
        and 0 <= verified_age <= TRANSIENT_PROBE_GRACE_SECONDS
    )
    return write_state(
        api_ready=retain_ready,
        reconcile_status="probe_degraded" if retain_ready else "reconcile_error",
        error=f"{exc.__class__.__name__}: {exc}",
    )


async def run_account_lifecycle(stop: asyncio.Event) -> None:
    interval = max(1.0, float(os.environ.get("ALYX_SNOWLUMA_ACCOUNT_POLL_SECONDS", DEFAULT_POLL_SECONDS)))
    last_summary = ""
    while not stop.is_set():
        try:
            state = await asyncio.to_thread(reconcile_once)
            summary = json.dumps(
                {
                    "active_self_id": state.get("active_self_id"),
                    "generation": state.get("generation"),
                    "api_ready": state.get("api_ready"),
                    "reconcile_status": state.get("reconcile_status"),
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            if summary != last_summary:
                print(summary, flush=True)
                last_summary = summary
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await asyncio.to_thread(record_error, exc)
            print(f"reconcile_error: {exc.__class__.__name__}: {exc}", flush=True)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass
