from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any
from alyx_interaction_runtime.app.runtime_paths import state_root

STATE_PATH = state_root() / 'snowluma_active_account.json'


def read_snowluma_account_state() -> dict[str, Any]:
    """Read the account state owned by the SnowLuma adapter lifecycle."""
    try:
        value = json.loads(STATE_PATH.read_text(encoding='utf-8')) if STATE_PATH.exists() else {}
    except Exception:
        value = {}
    return value if isinstance(value, dict) else {}


def active_snowluma_account_id(*, require_ready: bool = True) -> str:
    state = read_snowluma_account_state()
    if require_ready and not bool(state.get('api_ready')):
        return ''
    return str(state.get('active_self_id') or '').strip()


def snowluma_webui_session() -> tuple[str, str]:
    """Return the reconciler-owned WebUI endpoint and a live credential."""
    state = read_snowluma_account_state()
    base = str(state.get('webui_base') or '').strip().rstrip('/')
    credential = str(state.get('webui_credential') or '').strip()
    expires_at = float(state.get('webui_credential_expires_at') or 0)
    if not base or not credential or expires_at <= time.time() + 30:
        return '', ''
    return base, credential


def bot_user_ids() -> set[str]:
    active = active_snowluma_account_id(require_ready=False)
    return {active} if active else set()


def is_bot_user_id(value: Any) -> bool:
    return str(value or '').strip() in bot_user_ids()


def validate_snowluma_inbound_account(self_id: Any) -> tuple[bool, str, dict[str, Any]]:
    """Reject missing/stale native events before they enter the AIR business path."""
    state = read_snowluma_account_state()
    observed = str(self_id or '').strip()
    active = str(state.get('active_self_id') or '').strip()
    if not observed:
        return False, 'snowluma_self_id_missing', state
    expected = str(state.get('configured_account_id') or active).strip()
    if expected and observed != expected:
        return False, 'snowluma_account_generation_mismatch', state
    if not bool(state.get('api_ready')) or not active:
        return False, 'snowluma_account_not_ready', state
    if observed != active:
        return False, 'snowluma_account_generation_mismatch', state
    return True, '', state
