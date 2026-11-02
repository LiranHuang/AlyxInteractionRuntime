from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from alyx_interaction_runtime.app.runtime_paths import state_root
from typing import Any

from alyx_plugin_sdk import FrameworkBridge

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
STATE_DIR = state_root() / 'join_request'
PENDING_CARD_PATH = STATE_DIR / 'pending_card_updates.json'
_FRAMEWORK_BRIDGE: FrameworkBridge | None = None


def configure_framework_bridge(bridge: FrameworkBridge | None) -> None:
    global _FRAMEWORK_BRIDGE
    _FRAMEWORK_BRIDGE = bridge


def _framework_bridge() -> FrameworkBridge:
    if _FRAMEWORK_BRIDGE is None:
        raise RuntimeError('join workflows card rename framework bridge is not configured')
    return _FRAMEWORK_BRIDGE


def _load_json(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _cfg() -> dict[str, Any]:
    cfg = _framework_bridge().runtime_config()
    out = (cfg.get('join_card_rename') or {}) if isinstance(cfg, dict) else {}
    if not out:
        legacy = (cfg.get('join_request') or {}) if isinstance(cfg, dict) else {}
        out = {
            'enabled': bool(legacy.get('enabled', False)),
            'set_card_after_join': bool(legacy.get('set_card_after_join', True)),
            'pending_ttl_hours': 24,
        }
    return out


def _enabled(group_id: str) -> bool:
    c = _cfg()
    if not bool(c.get('enabled', False)):
        return False
    gid = str(group_id or '').strip()
    return bool(
        _framework_bridge().feature_enabled(gid, 'join_card_rename')
        or _framework_bridge().feature_enabled(gid, 'join_request_auto_approve')
    )


def handle_group_increase(event: dict[str, Any], *, audit) -> dict[str, Any]:
    group_id = str(event.get('group_id') or '')
    user_id = str(event.get('user_id') or '')
    audit('join_card_rename_notice_received', {'group_id': group_id, 'user_id': user_id})
    if not _enabled(group_id):
        return {'handled': False, 'matched_pending': False, 'card_update_attempted': False, 'card_update_success': False, 'new_card': '', 'error': 'group_disabled'}
    pending = _load_json(PENDING_CARD_PATH, {})
    pending = pending if isinstance(pending, dict) else {}
    key = f'{group_id}:{user_id}'
    item = pending.get(key) if isinstance(pending.get(key), dict) else None
    audit('join_card_rename_pending_lookup', {'group_id': group_id, 'user_id': user_id, 'matched_pending': bool(item)})
    if not item:
        audit('join_card_rename_no_pending', {'group_id': group_id, 'user_id': user_id})
        return {'handled': True, 'matched_pending': False, 'card_update_attempted': False, 'card_update_success': False, 'new_card': '', 'join_request_comment': '', 'join_request_answer': '', 'error': ''}

    card = str(item.get('card') or '').strip()
    join_request_comment = str(item.get('raw_comment') or '').strip()
    join_request_answer = str(item.get('answer_text') or '').strip()
    if not bool(_cfg().get('set_card_after_join', True)) or not card:
        pending.pop(key, None)
        _save_json(PENDING_CARD_PATH, pending)
        audit('join_card_rename_pending_cleared', {'group_id': group_id, 'user_id': user_id, 'reason': 'rename_disabled_or_empty_card'})
        return {'handled': True, 'matched_pending': True, 'card_update_attempted': False, 'card_update_success': False, 'new_card': card, 'join_request_comment': join_request_comment, 'join_request_answer': join_request_answer, 'error': ''}

    audit('join_card_rename_started', {'group_id': group_id, 'user_id': user_id, 'new_card': card})
    res = _framework_bridge().set_group_card(group_id, user_id, card, timeout_seconds=12)
    ok = bool(res.get('ok', False))
    if ok:
        audit('join_card_rename_success', {'group_id': group_id, 'user_id': user_id, 'new_card': card})
    else:
        audit('join_card_rename_failed', {'group_id': group_id, 'user_id': user_id, 'new_card': card, 'status_code': int(res.get('status_code') or 0)})
    pending.pop(key, None)
    _save_json(PENDING_CARD_PATH, pending)
    audit('join_card_rename_pending_cleared', {'group_id': group_id, 'user_id': user_id, 'at': datetime.utcnow().isoformat()})
    return {'handled': True, 'matched_pending': True, 'card_update_attempted': True, 'card_update_success': ok, 'new_card': card, 'join_request_comment': join_request_comment, 'join_request_answer': join_request_answer, 'error': '' if ok else f"http_{int(res.get('status_code') or 0)}"}
