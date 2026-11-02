from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from alyx_interaction_runtime.app.config_service import get_persona_state_root

SCHEMA_VERSION = 'alyx_wardrobe_v2'
OWNER_USER_ID = '534612161'
MAX_NAME_CHARS = 120
MAX_PROMPT_CHARS = 500


def wardrobe_store_path() -> Path:
    override = str(os.environ.get('QQMA_ALYX_WARDROBE_PATH') or '').strip()
    if override:
        return Path(override).expanduser()
    return get_persona_state_root() / 'alyx_wardrobe.json'


def list_outfits(*, path: Path | None = None) -> list[dict[str, Any]]:
    data = _read_store(path)
    out: list[dict[str, Any]] = []
    for raw in data.get('outfits', []):
        if not isinstance(raw, dict):
            continue
        outfit_id = _clean(raw.get('id'), limit=80)
        name = _clean(raw.get('name'), limit=MAX_NAME_CHARS)
        prompt = _clean(raw.get('prompt'), limit=MAX_PROMPT_CHARS)
        if not outfit_id or not name or not prompt:
            continue
        out.append({
            'id': outfit_id,
            'name': name,
            'prompt': prompt,
            'approved_by_user_id': _clean(raw.get('approved_by_user_id'), limit=80),
            'approval_source_message_id': _clean(raw.get('approval_source_message_id'), limit=80),
            'approved_at': _clean(raw.get('approved_at'), limit=80),
        })
    return out


def get_wardrobe_state(*, path: Path | None = None) -> dict[str, Any]:
    data = _read_store(path)
    outfits = list_outfits(path=path)
    outfit_ids = {str(item.get('id') or '') for item in outfits}
    current_outfit_id = _clean(data.get('current_outfit_id'), limit=80)
    if current_outfit_id not in outfit_ids:
        current_outfit_id = str(outfits[0].get('id') or '') if outfits else ''
    current_outfit = next(
        (dict(item) for item in outfits if str(item.get('id') or '') == current_outfit_id),
        None,
    )
    return {
        'schema_version': SCHEMA_VERSION,
        'current_outfit_id': current_outfit_id,
        'current_outfit': current_outfit,
        'outfits': outfits,
    }


def add_outfit(
    *,
    name: Any,
    prompt: Any,
    approved_by_user_id: Any,
    approval_source_message_id: Any,
    path: Path | None = None,
) -> dict[str, Any]:
    return apply_wardrobe_update(
        update={'action': 'add', 'name': name, 'prompt': prompt},
        approved_by_user_id=approved_by_user_id,
        approval_source_message_id=approval_source_message_id,
        path=path,
    )


def remove_outfit(
    *,
    outfit_id: Any,
    approved_by_user_id: Any,
    approval_source_message_id: Any,
    path: Path | None = None,
) -> dict[str, Any]:
    approver = _clean(approved_by_user_id, limit=80)
    source_message_id = _clean(approval_source_message_id, limit=80)
    target_id = _clean(outfit_id, limit=80)
    if approver != OWNER_USER_ID:
        return {'updated': False, 'reason': 'unauthorized_approver'}
    if not source_message_id:
        return {'updated': False, 'reason': 'missing_approval_source_message_id'}
    outfits = list_outfits(path=path)
    kept = [item for item in outfits if str(item.get('id') or '') != target_id]
    if len(kept) == len(outfits):
        return {'updated': False, 'reason': 'outfit_not_found'}
    state = get_wardrobe_state(path=path)
    current_outfit_id = str(state.get('current_outfit_id') or '')
    if current_outfit_id == target_id:
        current_outfit_id = str(kept[0].get('id') or '') if kept else ''
    _write_store({
        'schema_version': SCHEMA_VERSION,
        'current_outfit_id': current_outfit_id,
        'outfits': kept,
    }, path)
    return {'updated': True, 'outfit_id': target_id, 'path': str(path or wardrobe_store_path())}


def set_current_outfit(
    *,
    outfit_id: Any,
    approved_by_user_id: Any,
    approval_source_message_id: Any,
    path: Path | None = None,
) -> dict[str, Any]:
    return apply_wardrobe_update(
        update={'action': 'set_current', 'id': outfit_id},
        approved_by_user_id=approved_by_user_id,
        approval_source_message_id=approval_source_message_id,
        path=path,
    )


def apply_wardrobe_update(
    *,
    update: Any,
    approved_by_user_id: Any,
    approval_source_message_id: Any,
    path: Path | None = None,
) -> dict[str, Any]:
    """Apply one authorized wardrobe transition with a single atomic store write."""
    approver = _clean(approved_by_user_id, limit=80)
    source_message_id = _clean(approval_source_message_id, limit=80)
    if approver != OWNER_USER_ID:
        return {'updated': False, 'reason': 'unauthorized_approver'}
    if not source_message_id:
        return {'updated': False, 'reason': 'missing_approval_source_message_id'}
    if not isinstance(update, dict):
        return {'updated': False, 'reason': 'invalid_update'}
    action = _clean(update.get('action'), limit=40).lower()
    if action not in {'add', 'add_and_set_current', 'set_current'}:
        return {'updated': False, 'reason': 'unsupported_action'}

    outfits = list_outfits(path=path)
    if action == 'set_current':
        target_id = _clean(update.get('id') or update.get('outfit_id'), limit=80)
        if not any(str(item.get('id') or '') == target_id for item in outfits):
            return {'updated': False, 'reason': 'outfit_not_found'}
        _write_store({'schema_version': SCHEMA_VERSION, 'current_outfit_id': target_id, 'outfits': outfits}, path)
        return {'updated': True, 'action': action, 'outfit_id': target_id, 'path': str(path or wardrobe_store_path())}

    clean_name = _clean(update.get('name'), limit=MAX_NAME_CHARS)
    clean_prompt = _clean(update.get('prompt') or update.get('description'), limit=MAX_PROMPT_CHARS)
    if not clean_name or not clean_prompt:
        return {'updated': False, 'reason': 'missing_name_or_prompt'}
    normalized_prompt = _norm(clean_prompt)
    duplicate = next((item for item in outfits if _norm(item.get('prompt')) == normalized_prompt), None)
    if duplicate:
        duplicate_id = str(duplicate.get('id') or '')
        if action != 'add_and_set_current':
            return {'updated': False, 'reason': 'duplicate_prompt', 'outfit_id': duplicate_id}
        _write_store({'schema_version': SCHEMA_VERSION, 'current_outfit_id': duplicate_id, 'outfits': outfits}, path)
        return {'updated': True, 'action': 'set_existing_current', 'outfit_id': duplicate_id, 'item': duplicate, 'path': str(path or wardrobe_store_path())}

    used_numbers = [
        int(match.group(1))
        for item in outfits
        if (match := re.fullmatch(r'outfit_(\d+)', str(item.get('id') or '')))
    ]
    target_id = f'outfit_{max(used_numbers, default=0) + 1:03d}'
    item = {
        'id': target_id,
        'name': clean_name,
        'prompt': clean_prompt,
        'approved_by_user_id': approver,
        'approval_source_message_id': source_message_id,
        'approved_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    }
    current_id = target_id if action == 'add_and_set_current' or not outfits else str(get_wardrobe_state(path=path).get('current_outfit_id') or '')
    _write_store({
        'schema_version': SCHEMA_VERSION,
        'current_outfit_id': current_id,
        'outfits': [*outfits, item],
    }, path)
    return {'updated': True, 'action': action, 'outfit_id': target_id, 'item': item, 'path': str(path or wardrobe_store_path())}


def _read_store(path: Path | None = None) -> dict[str, Any]:
    target = path or wardrobe_store_path()
    try:
        data = json.loads(target.read_text(encoding='utf-8'))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {'schema_version': SCHEMA_VERSION, 'outfits': []}
    if not isinstance(data, dict) or not isinstance(data.get('outfits'), list):
        return {'schema_version': SCHEMA_VERSION, 'outfits': []}
    return data


def _write_store(data: dict[str, Any], path: Path | None = None) -> None:
    target = path or wardrobe_store_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    tmp.replace(target)


def _clean(value: Any, *, limit: int) -> str:
    return ' '.join(str(value or '').split())[:limit]


def _norm(value: Any) -> str:
    return ' '.join(str(value or '').split()).casefold()
