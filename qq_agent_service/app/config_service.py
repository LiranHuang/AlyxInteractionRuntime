from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from qq_agent_service.app.napcat_account_runtime import active_napcat_account_id

SERVICE_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = SERVICE_ROOT.parent
WORKSPACE_ROOT = Path(os.getenv('OPENCLAW_WORKSPACE_ROOT') or PROJECT_ROOT.parent).resolve()
RUNTIME_CONFIG_PATH = SERVICE_ROOT / 'config' / 'config.yaml'
SUPPORTED_CHAT_AGENT_IDS = {'qqmanageragent', 'leon'}
def load_runtime_config() -> dict[str, Any]:
    try:
        data = yaml.safe_load(RUNTIME_CONFIG_PATH.read_text(encoding='utf-8')) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def get_config_section(name: str, default: Any = None) -> Any:
    cfg = load_runtime_config()
    value = cfg.get(str(name or '').strip())
    return default if value is None else value


def get_feature_config(feature_name: str) -> dict[str, Any]:
    value = get_config_section(feature_name, {})
    return value if isinstance(value, dict) else {}


def get_roles_config() -> dict[str, Any]:
    return get_feature_config('roles')


def get_persistent_backend_config() -> dict[str, Any]:
    return get_feature_config('persistent_backend')


def get_active_chat_agent_id() -> str:
    """Return the single OpenClaw agent selected for every QQA model lane."""
    runtime = get_feature_config('agent_runtime')
    agent_id = str(runtime.get('active_agent_id') or '').strip().lower()
    if agent_id not in SUPPORTED_CHAT_AGENT_IDS:
        raise ValueError(f'invalid active_agent_id: {agent_id}')
    return agent_id


def active_agent_session_key(suffix: str = 'main') -> str:
    clean_suffix = str(suffix or 'main').strip().strip(':') or 'main'
    return f'agent:{get_active_chat_agent_id()}:{clean_suffix}'


def active_agent_session_prefix() -> str:
    return f'agent:{get_active_chat_agent_id()}:'


def session_key_matches_active_agent(session_key: str) -> bool:
    return str(session_key or '').strip().startswith(active_agent_session_prefix())


def get_active_agent_sessions_path() -> Path:
    return Path.home() / '.openclaw' / 'agents' / get_active_chat_agent_id() / 'sessions' / 'sessions.json'


def get_wotb_config() -> dict[str, Any]:
    return get_feature_config('wotb_identity')


def get_join_request_config() -> dict[str, Any]:
    return get_feature_config('join_request')


def get_team_match_config() -> dict[str, Any]:
    return get_feature_config('team_match')


def _resolve_configured_path(raw: str, fallback: Path) -> Path:
    candidate = str(raw or '').strip()
    if not candidate:
        return fallback
    p = Path(candidate)
    if not p.is_absolute():
        p = WORKSPACE_ROOT / candidate
    return p


def get_external_dependency_roots() -> dict[str, Path]:
    cfg = load_runtime_config()
    external_cfg = cfg.get('external_dependencies', {}) if isinstance(cfg, dict) else {}
    agent_id = get_active_chat_agent_id()
    agent_cfg = external_cfg.get(agent_id, {}) if isinstance(external_cfg, dict) else {}
    if not isinstance(agent_cfg, dict):
        agent_cfg = {}
    workspace_name = 'QQManagerAgent' if agent_id == 'qqmanageragent' else 'Leon'
    project_fallback = PROJECT_ROOT.parent / workspace_name
    memory_fallback = project_fallback / 'memory'
    project_root = _resolve_configured_path(str(agent_cfg.get('project_root', '') or ''), project_fallback)
    memory_root = _resolve_configured_path(str(agent_cfg.get('memory_root', '') or ''), memory_fallback)
    knowledge_root = _resolve_configured_path(str(agent_cfg.get('knowledge_root', '') or ''), memory_fallback / 'knowledge_base')
    wotb_state_root = _resolve_configured_path(str(agent_cfg.get('wotb_state_root', '') or ''), memory_fallback / 'wotb')
    memory_knowledge_root = _resolve_configured_path(str(agent_cfg.get('memory_knowledge_root', '') or ''), memory_fallback / 'knowledge_base')
    group_memory_root = _resolve_configured_path(str(agent_cfg.get('group_memory_root', '') or ''), memory_root / 'group_memory')
    return {
        'project_root': project_root,
        'memory_root': memory_root,
        'knowledge_root': knowledge_root,
        'wotb_state_root': wotb_state_root,
        'memory_knowledge_root': memory_knowledge_root,
        'group_memory_root': group_memory_root,
    }


def get_qqmanager_project_root() -> Path:
    return get_external_dependency_roots()['project_root']


def get_qqmanager_memory_root() -> Path:
    return get_external_dependency_roots()['memory_root']


def get_qqmanager_knowledge_root() -> Path:
    return get_external_dependency_roots()['knowledge_root']


def get_qqmanager_wotb_state_root() -> Path:
    return get_external_dependency_roots()['wotb_state_root']


def get_qqmanager_memory_knowledge_root() -> Path:
    return get_external_dependency_roots()['memory_knowledge_root']


def get_qqmanager_group_memory_root() -> Path:
    return get_external_dependency_roots()['group_memory_root']


def get_bot_identity() -> dict[str, str]:
    """Return the QQ bot identity used for first-party outbound records."""
    active_id = active_napcat_account_id()
    if active_id:
        return {'self_id': active_id, 'name': 'Alyx'}
    for path in (PROJECT_ROOT / 'config' / 'bridge.yaml', PROJECT_ROOT / 'config' / 'adapters' / 'napcat.yaml'):
        try:
            data = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
            if not isinstance(data, dict):
                continue
            candidates = [data]
            accounts = ((data.get('napcat') or {}).get('accounts') if isinstance(data.get('napcat'), dict) else None) or (data.get('accounts') if isinstance(data.get('accounts'), dict) else None)
            if isinstance(accounts, dict) and isinstance(accounts.get('default'), dict):
                candidates.append(accounts['default'])
            for item in candidates:
                if not isinstance(item, dict):
                    continue
                self_id = str(item.get('self_id') or '').strip()
                if self_id:
                    return {'self_id': self_id, 'name': str(item.get('name') or 'Alyx').strip() or 'Alyx'}
        except Exception:
            continue
    return {'self_id': '2267236706', 'name': 'Alyx'}


def get_wotb_bindings_path() -> Path:
    cfg = load_runtime_config()
    wotb_cfg = cfg.get('wotb', {}) if isinstance(cfg, dict) else {}
    if isinstance(wotb_cfg, dict):
        raw = str(wotb_cfg.get('bindings_path', '') or '').strip()
        if raw:
            return _resolve_configured_path(raw, get_qqmanager_wotb_state_root() / 'bindings.json')
    return get_qqmanager_wotb_state_root() / 'bindings.json'
