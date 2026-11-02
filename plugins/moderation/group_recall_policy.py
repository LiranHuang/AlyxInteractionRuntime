from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable

from alyx_plugin_sdk import FrameworkBridge
from alyx_interaction_runtime.app.config_service import get_state_root

MAIN_GROUP_ID = '111840729'
MAIN_GROUP_IMAGE_RECALL_USER_ID = '2742375406'
TARGET_GROUP_MESSAGE_RECALL_USER_ID = '1736651719'
STATE_PATH = get_state_root() / 'group_message_recall_restrictions.json'
RECALL_DELETE_ATTEMPTS = 3
RECALL_DELETE_RETRY_DELAY_SECONDS = 0.35
_FRAMEWORK_BRIDGE: FrameworkBridge | None = None


def configure_framework_bridge(bridge: FrameworkBridge | None) -> None:
    global _FRAMEWORK_BRIDGE
    _FRAMEWORK_BRIDGE = bridge


def _framework_bridge() -> FrameworkBridge:
    if _FRAMEWORK_BRIDGE is None:
        raise RuntimeError('moderation group recall framework bridge is not configured')
    return _FRAMEWORK_BRIDGE


class GroupRecallPolicy:
    def __init__(self, audit: Callable[..., None]) -> None:
        self._audit = audit

    def _has_image(self, media: dict[str, Any], segments: list[Any]) -> bool:
        return bool(media.get('images')) or any(isinstance(seg, dict) and str(seg.get('type') or '') == 'image' for seg in segments)

    def _restricted_ids(self) -> set[str]:
        try:
            if STATE_PATH.exists():
                data = json.loads(STATE_PATH.read_text(encoding='utf-8'))
                values = data.get('restricted_user_ids') if isinstance(data, dict) else None
                if isinstance(values, list):
                    return {str(value).strip() for value in values if str(value).strip()}
        except Exception as exc:
            self._audit('target_group_message_recall_state_load_failed', error_type=exc.__class__.__name__, error=str(exc)[:200])
        return set()

    def _save_restricted_ids(self, user_ids: set[str], *, reason: str, operator_user_id: str) -> None:
        payload = {'restricted_user_ids': sorted({str(value).strip() for value in user_ids if str(value).strip()}), 'updated_at': _framework_bridge().beijing_iso(), 'reason': reason, 'operator_user_id': operator_user_id}
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    def _delete(self, message_id: str, *, group_id: str, user_id: str, reason: str, dry_run: bool) -> dict[str, Any]:
        if dry_run:
            return {'ok': True, 'dry_run': True, 'attempts': 1}
        last: dict[str, Any] = {}
        for attempt in range(1, RECALL_DELETE_ATTEMPTS + 1):
            try:
                result = _framework_bridge().delete_message(message_id, group_id=group_id, user_id=user_id)
            except Exception as exc:
                result = {'ok': False, 'error': f'framework_bridge_error:{exc.__class__.__name__}'}
            last = dict(result) if isinstance(result, dict) else {'ok': False, 'error': 'invalid_delete_msg_result'}
            last['attempts'] = attempt
            if bool(last.get('ok')):
                return last
            if attempt < RECALL_DELETE_ATTEMPTS:
                self._audit('recall_delete_retry_scheduled', group_id=group_id, user_id=user_id, message_id=message_id, reason=reason, attempt=attempt, status_code=int(last.get('status_code') or 0), error=str(last.get('error') or '')[:120])
                time.sleep(RECALL_DELETE_RETRY_DELAY_SECONDS)
        return last

    def _recall(self, *, group_id: str, user_id: str, message_id: str, reason: str, dry_run: bool) -> dict[str, Any]:
        if not message_id:
            self._audit(f'{reason}_missing_message_id', group_id=group_id, user_id=user_id)
            return {'handled': True, 'action': 'recall_missing_message_id', 'reason': reason}
        result = self._delete(message_id, group_id=group_id, user_id=user_id, reason=reason, dry_run=dry_run)
        self._audit('main_group_target_image_recalled' if reason == 'main_group_target_image_recall' else 'target_group_message_recalled', group_id=group_id, user_id=user_id, message_id=message_id, ok=bool(result.get('ok')), dry_run=dry_run, status_code=int(result.get('status_code') or 0), attempts=int(result.get('attempts') or 1))
        return {'handled': True, 'action': 'delete_msg', 'reason': reason, 'ok': bool(result.get('ok'))}

    def evaluate(self, payload: dict[str, Any]) -> dict[str, Any]:
        scene = str(payload.get('scene') or '')
        group_id = str(payload.get('group_id') or '').strip()
        user_id = str(payload.get('user_id') or '').strip()
        text = str(payload.get('text') or '')
        if scene == 'private':
            normalized = re.sub(r'\s+', '', text.lower())
            if user_id != TARGET_GROUP_MESSAGE_RECALL_USER_ID:
                return {'group_result': {'handled': False, 'reason': 'not_group'}, 'unlock_result': {'handled': False, 'reason': 'not_target_private'}}
            matched = all(term in normalized for term in ('忏悔', '不该', '乱编')) and any(term in normalized for term in ('hhc', '铁血')) and any(term in normalized for term in ('野史', '故事'))
            if not matched:
                return {'group_result': {'handled': False, 'reason': 'not_group'}, 'unlock_result': {'handled': False, 'reason': 'confession_not_matched'}}
            restricted = self._restricted_ids()
            if user_id not in restricted:
                self._audit('target_group_message_recall_unlock_noop', user_id=user_id, reason='already_unlocked')
                return {'group_result': {'handled': False, 'reason': 'not_group'}, 'unlock_result': {'handled': True, 'unlocked': False, 'reason': 'already_unlocked'}}
            restricted.discard(user_id)
            self._save_restricted_ids(restricted, reason='private_hhc_story_confession', operator_user_id=user_id)
            self._audit('target_group_message_recall_unlocked', user_id=user_id, reason='private_hhc_story_confession')
            return {'group_result': {'handled': False, 'reason': 'not_group'}, 'unlock_result': {'handled': True, 'unlocked': True, 'reason': 'private_hhc_story_confession'}}
        if scene != 'group':
            return {'group_result': {'handled': False, 'reason': 'not_group'}, 'unlock_result': {'handled': False, 'reason': 'not_target_private'}}
        message_id = str(payload.get('message_id') or '').strip()
        dry_run = payload.get('dry_run') is True
        if user_id in self._restricted_ids() and group_id:
            return {'group_result': self._recall(group_id=group_id, user_id=user_id, message_id=message_id, reason='target_group_message_recall', dry_run=dry_run), 'unlock_result': {'handled': False, 'reason': 'not_target_private'}}
        media = payload.get('media') if isinstance(payload.get('media'), dict) else {}
        segments = payload.get('message_segments') if isinstance(payload.get('message_segments'), list) else []
        if group_id == MAIN_GROUP_ID and user_id == MAIN_GROUP_IMAGE_RECALL_USER_ID and self._has_image(media, segments):
            return {'group_result': self._recall(group_id=group_id, user_id=user_id, message_id=message_id, reason='main_group_target_image_recall', dry_run=dry_run), 'unlock_result': {'handled': False, 'reason': 'not_target_private'}}
        return {'group_result': {'handled': False, 'reason': 'not_target'}, 'unlock_result': {'handled': False, 'reason': 'not_target_private'}}
