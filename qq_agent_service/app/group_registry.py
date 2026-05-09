from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from qq_agent_service.app.config_service import load_runtime_config

SERVICE_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = SERVICE_ROOT.parent
RUNTIME_CONFIG_PATH = SERVICE_ROOT / 'config' / 'config.yaml'
ROOT_CONFIG_PATH = PROJECT_ROOT / 'config' / 'qqagent.yaml'
LOG_PATH = SERVICE_ROOT / 'logs' / 'qqagent.log'

_LAST_REGISTRY_SIGNATURE = ''


def _log(event_type: str, payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'event_type': event_type, 'payload': payload}, ensure_ascii=False) + '\n')


def _normalize_group_id(group_id: str | int | None) -> str:
    return str(group_id or '').strip()


def _normalize_registry(raw: Any) -> dict[str, dict[str, Any]]:
    registry: dict[str, dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return registry
    for key, value in raw.items():
        gid = _normalize_group_id(key)
        if not gid or not isinstance(value, dict):
            continue
        item = dict(value)
        item['group_id'] = gid
        item['features'] = dict(item.get('features') or {}) if isinstance(item.get('features'), dict) else {}
        registry[gid] = item
    return registry


def _load_registry() -> tuple[dict[str, dict[str, Any]], str]:
    global _LAST_REGISTRY_SIGNATURE
    runtime = load_runtime_config()
    runtime_registry = _normalize_registry(((runtime.get('groups') or {}).get('registry')))
    registry = runtime_registry
    source = 'runtime' if runtime_registry else 'none'
    signature = json.dumps({'source': source, 'groups': sorted(registry)}, ensure_ascii=False, sort_keys=True)
    if signature != _LAST_REGISTRY_SIGNATURE:
        _LAST_REGISTRY_SIGNATURE = signature
        _log('group_registry_loaded', {'source': source, 'group_count': len(registry), 'group_ids': sorted(registry)})
    return registry, source


def _legacy_chat_allowed_groups() -> set[str]:
    runtime = load_runtime_config()
    groups: set[str] = set()
    for item in ((runtime.get('acl') or {}).get('allowed_groups') or []):
        gid = _normalize_group_id(item)
        if gid:
            groups.add(gid)
    return groups


def get_group_config(group_id: str | int | None) -> dict[str, Any]:
    gid = _normalize_group_id(group_id)
    if not gid:
        return {}
    registry, _ = _load_registry()
    item = registry.get(gid)
    return dict(item) if isinstance(item, dict) else {}


def is_group_enabled(group_id: str | int | None) -> bool:
    gid = _normalize_group_id(group_id)
    if not gid:
        return False
    cfg = get_group_config(gid)
    if cfg:
        return bool(cfg.get('enabled', False))
    legacy_groups = _legacy_chat_allowed_groups()
    allowed = gid in legacy_groups
    _log('group_registry_fallback_used', {'group_id': gid, 'feature': 'chat', 'allowed': allowed, 'source': 'legacy'})
    return allowed


def is_feature_enabled(group_id: str | int | None, feature_name: str) -> bool:
    gid = _normalize_group_id(group_id)
    feature = str(feature_name or '').strip()
    if not gid or not feature:
        return False
    cfg = get_group_config(gid)
    source = 'registry'
    allowed = bool(cfg.get('enabled', False) and bool((cfg.get('features') or {}).get(feature, False))) if cfg else False
    payload = {'group_id': gid, 'feature': feature, 'allowed': allowed, 'source': source}
    _log('group_feature_check', payload)
    _log('group_feature_allowed' if allowed else 'group_feature_denied', payload)
    return allowed


def get_groups_for_feature(feature_name: str) -> list[str]:
    feature = str(feature_name or '').strip()
    registry, _ = _load_registry()
    rows = [gid for gid, cfg in registry.items() if bool(cfg.get('enabled', False) and bool((cfg.get('features') or {}).get(feature, False)))]
    return sorted(rows)


def require_feature_or_reply(group_id: str | int | None, feature_name: str, reply_text: str = '该功能在本群未开启喵。') -> tuple[bool, str]:
    allowed = is_feature_enabled(group_id, feature_name)
    return allowed, '' if allowed else str(reply_text or '该功能在本群未开启喵。')


def get_test_groups() -> list[str]:
    registry, _ = _load_registry()
    return sorted([gid for gid, cfg in registry.items() if str(cfg.get('type') or '').strip() == 'test'])


def get_official_groups() -> list[str]:
    registry, _ = _load_registry()
    return sorted([gid for gid, cfg in registry.items() if str(cfg.get('type') or '').strip().startswith('official')])
