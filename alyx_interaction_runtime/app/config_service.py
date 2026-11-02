from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

import yaml
from alyx_interaction_runtime.app.snowluma_account_runtime import active_snowluma_account_id
from alyx_interaction_runtime.app.runtime_paths import (
    artifact_root,
    audit_root,
    hot_state_root,
    runner_request_root,
    service_log_root,
    state_root,
    windows_runtime_root,
)

SERVICE_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = SERVICE_ROOT.parent
WORKSPACE_ROOT = Path(os.getenv('OPENCLAW_WORKSPACE_ROOT') or PROJECT_ROOT.parent).resolve()
RUNTIME_CONFIG_FILENAME = 'alyx-runtime.runtime-config.yaml'
BRIDGE_CONFIG_FILENAME = 'alyx-runtime.bridge.yaml'
SNOWLUMA_CONFIG_FILENAME = 'snowluma.yaml'
NAPCAT_CONFIG_FILENAME = 'napcat.yaml'
PLUGIN_CONFIG_FILENAME = 'plugins.yaml'
_AGENT_ID_PATTERN = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')
QQMA_MEMORY_MODEL_ID = 'openai/gpt-5.6-luna'
_RUNTIME_CONFIG_CACHE_LOCK = threading.RLock()
_RUNTIME_CONFIG_CACHE_KEY: tuple[str, int, int] | None = None
_RUNTIME_CONFIG_CACHE_VALUE: dict[str, Any] = {}
_RUNTIME_ROOT_VALIDATION_CACHE: tuple[tuple[str, int, int], ...] | None = None


class RuntimeConfigError(RuntimeError):
    """The requested runtime configuration cannot be used safely."""


def get_state_root() -> Path:
    return state_root()


def get_hot_state_root() -> Path:
    return hot_state_root()


def get_service_log_root() -> Path:
    return service_log_root()


def get_audit_root() -> Path:
    return audit_root()


def get_artifact_root() -> Path:
    return artifact_root()


def get_windows_runtime_root() -> Path:
    return windows_runtime_root()


def get_runner_request_root() -> Path:
    return runner_request_root()


def _resolve_regular_file(candidate: Path, error_prefix: str) -> Path:
    """Resolve a selected configuration file without a fallback on errors."""
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise RuntimeConfigError(f'{error_prefix}_path_unavailable') from exc
    if not resolved.is_file():
        raise RuntimeConfigError(f'{error_prefix}_path_not_file')
    return resolved


def _validate_yaml_mapping(path: Path, error_prefix: str) -> None:
    try:
        value = yaml.safe_load(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise RuntimeConfigError(f'{error_prefix}_yaml_unreadable') from exc
    if not isinstance(value, dict):
        raise RuntimeConfigError(f'{error_prefix}_yaml_not_mapping')


def _validate_runtime_root_layout(root: Path) -> None:
    """Validate a changed external root once, without parsing it on each turn."""
    global _RUNTIME_ROOT_VALIDATION_CACHE
    resolved: list[tuple[Path, str]] = []
    selected = str(os.getenv('ALYX_INBOUND_ADAPTER') or 'snowluma').strip().lower()
    provider_files = {
        'snowluma': (SNOWLUMA_CONFIG_FILENAME, 'snowluma_config'),
        'napcat': (NAPCAT_CONFIG_FILENAME, 'napcat_config'),
    }
    if selected not in provider_files:
        raise RuntimeConfigError('inbound_adapter_unsupported')
    for filename, error_prefix in (
        (RUNTIME_CONFIG_FILENAME, 'runtime_config'),
        (BRIDGE_CONFIG_FILENAME, 'bridge_config'),
        provider_files[selected],
        (PLUGIN_CONFIG_FILENAME, 'plugin_config'),
    ):
        resolved.append((_resolve_regular_file(root / filename, error_prefix), error_prefix))
    try:
        cache_key = tuple((str(path), int(path.stat().st_mtime_ns), int(path.stat().st_size)) for path, _ in resolved)
    except OSError as exc:
        raise RuntimeConfigError('runtime_root_path_unavailable') from exc
    with _RUNTIME_CONFIG_CACHE_LOCK:
        if cache_key == _RUNTIME_ROOT_VALIDATION_CACHE:
            return
        for path, error_prefix in resolved:
            _validate_yaml_mapping(path, error_prefix)
        _RUNTIME_ROOT_VALIDATION_CACHE = cache_key


def resolve_runtime_root() -> Path:
    """Return the one required external configuration root for AIR."""
    configured = str(os.getenv('ALYX_RUNTIME_ROOT') or '').strip()
    if not configured:
        raise RuntimeConfigError('runtime_root_required')
    try:
        root = Path(configured).expanduser().resolve(strict=True)
    except OSError as exc:
        raise RuntimeConfigError('runtime_root_unavailable') from exc
    if not root.is_dir():
        raise RuntimeConfigError('runtime_root_not_directory')
    _validate_runtime_root_layout(root)
    return root


def _reject_legacy_file_overrides() -> None:
    """Reject mixed-source configuration before any runtime side effect occurs."""
    names = (
        'ALYX_RUNTIME_CONFIG_PATH',
        'ALYX_RUNTIME_BRIDGE_CONFIG_PATH',
        'ALYX_RUNTIME_SNOWLUMA_CONFIG_PATH',
    )
    if any(str(os.getenv(name) or '').strip() for name in names):
        raise RuntimeConfigError('legacy_single_file_override_forbidden')


def _resolve_runtime_root_file(root_filename: str, error_prefix: str) -> Path:
    _reject_legacy_file_overrides()
    return _resolve_regular_file(resolve_runtime_root() / root_filename, error_prefix)


def resolve_runtime_config_path() -> Path:
    """Resolve runtime configuration from the sole AIR runtime root."""
    return _resolve_runtime_root_file(RUNTIME_CONFIG_FILENAME, 'runtime_config')


def resolve_bridge_config_path() -> Path:
    """Resolve bridge configuration from the sole AIR runtime root."""
    return _resolve_runtime_root_file(BRIDGE_CONFIG_FILENAME, 'bridge_config')


def get_qqbot_adapter_config_path() -> Path:
    """Return an explicit future QQBot config; SnowLuma never falls back to it."""
    configured = str(os.getenv('ALYX_QQBOT_CONFIG_PATH') or '').strip()
    if not configured:
        raise RuntimeConfigError('qqbot_config_required')
    return _resolve_regular_file(Path(configured).expanduser(), 'qqbot_config')


def get_snowluma_adapter_config_path() -> Path:
    """Return SnowLuma configuration from the sole AIR runtime root."""
    return _resolve_runtime_root_file(SNOWLUMA_CONFIG_FILENAME, 'snowluma_config')


def get_napcat_adapter_config_path() -> Path:
    """Return NapCat configuration only when NapCat is explicitly selected."""
    if str(os.getenv('ALYX_INBOUND_ADAPTER') or 'snowluma').strip().lower() != 'napcat':
        raise RuntimeConfigError('napcat_adapter_not_selected')
    return _resolve_runtime_root_file(NAPCAT_CONFIG_FILENAME, 'napcat_config')


def resolve_plugin_config_path() -> Path:
    """Return the configured plugin manifest from the sole AIR runtime root."""
    return _resolve_runtime_root_file(PLUGIN_CONFIG_FILENAME, 'plugin_config')


def resolve_openclaw_config_path() -> Path:
    """Resolve the explicitly mounted OpenClaw configuration domain."""
    configured = str(os.getenv('OPENCLAW_CONFIG_PATH') or '').strip()
    if not configured:
        raise RuntimeConfigError('openclaw_config_required')
    return _resolve_regular_file(Path(configured).expanduser(), 'openclaw_config')


# Optional test/operator injection point. Runtime resolution is lazy so modules
# that do not consume OpenClaw state can be imported without that domain mounted.
OPENCLAW_CONFIG_PATH: Path | None = None


def _openclaw_config_path() -> Path:
    return OPENCLAW_CONFIG_PATH.resolve(strict=True) if OPENCLAW_CONFIG_PATH is not None else resolve_openclaw_config_path()


def get_openclaw_cli_path() -> Path:
    """Return the explicitly configured OpenClaw CLI without host-local fallback."""
    configured = str(os.getenv('OPENCLAW_BIN') or '').strip()
    if not configured:
        raise RuntimeConfigError('openclaw_bin_required')
    return _resolve_regular_file(Path(configured).expanduser(), 'openclaw_bin')


def load_runtime_config() -> dict[str, Any]:
    """Load runtime YAML once per file version and isolate caller mutations."""
    global _RUNTIME_CONFIG_CACHE_KEY, _RUNTIME_CONFIG_CACHE_VALUE
    try:
        path = resolve_runtime_config_path()
        stat = path.stat()
        cache_key = (str(path), int(stat.st_mtime_ns), int(stat.st_size))
        with _RUNTIME_CONFIG_CACHE_LOCK:
            if cache_key != _RUNTIME_CONFIG_CACHE_KEY:
                data = yaml.safe_load(path.read_text(encoding='utf-8'))
                if not isinstance(data, dict):
                    raise RuntimeConfigError('runtime_config_not_mapping')
                _RUNTIME_CONFIG_CACHE_VALUE = data
                _RUNTIME_CONFIG_CACHE_KEY = cache_key
            return copy.deepcopy(_RUNTIME_CONFIG_CACHE_VALUE)
    except RuntimeConfigError:
        raise
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise RuntimeConfigError('runtime_config_unreadable') from exc


def group_message_access_decision(group_id: str | int | None) -> tuple[bool, str]:
    """Return the canonical AIR group message ingress/egress decision."""
    gid = str(group_id or '').strip()
    if not gid:
        return False, 'missing_group_id'
    cfg = load_runtime_config()
    acl = cfg.get('acl') if isinstance(cfg.get('acl'), dict) else {}
    allowed_groups = {str(item).strip() for item in (acl.get('allowed_groups') or []) if str(item).strip()}
    if gid not in allowed_groups:
        return False, 'group_not_allowed'
    return True, ''


def private_message_access_decision() -> tuple[bool, str]:
    """Return the instance-wide private-message ingress/egress decision."""
    cfg = load_runtime_config()
    acl = cfg.get('acl') if isinstance(cfg.get('acl'), dict) else {}
    enabled = acl.get('private_messages_enabled', True)
    if not isinstance(enabled, bool):
        return False, 'private_messages_config_invalid'
    if not enabled:
        return False, 'private_messages_disabled'
    return True, ''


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
    """Return the single OpenClaw agent selected for every AIR model lane."""
    runtime = get_feature_config('agent_runtime')
    agent_id = str(runtime.get('active_agent_id') or '').strip().lower()
    if not _AGENT_ID_PATTERN.fullmatch(agent_id):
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
    """Return AlyxInteractionRuntime's local session model pin store.

    OpenClaw 2026.9 no longer accepts the legacy per-agent
    ``sessions/sessions.json`` store at gateway startup. AlyxInteractionRuntime still needs a
    tiny local map for model-pin hints and slash-command status, so keep it in
    the service state directory instead of recreating the removed legacy file.
    """
    return get_state_root() / 'openclaw_session_model_pins.json'


def normalize_model_id(model_id: str, provider: str = '') -> str:
    """Return one canonical ``provider/model`` identifier."""
    raw = str(model_id or '').strip()
    if not raw:
        return ''
    if '/' in raw:
        return raw
    clean_provider = str(provider or '').strip() or 'openai'
    return f'{clean_provider}/{raw}'


def _session_model_entry(session_key: str) -> dict[str, Any]:
    key = str(session_key or '').strip()
    if not key:
        return {}
    path = get_active_agent_sessions_path()
    try:
        data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    except Exception:
        return {}
    entry = data.get(key) if isinstance(data, dict) else None
    return dict(entry) if isinstance(entry, dict) else {}


def session_model_override(session_key: str) -> str:
    """Read the sole AlyxInteractionRuntime session-model pin as a canonical model ID."""
    entry = _session_model_entry(session_key)
    if not entry:
        return ''
    return normalize_model_id(
        str(entry.get('modelOverride') or entry.get('model') or ''),
        str(entry.get('providerOverride') or entry.get('modelProvider') or ''),
    )


def _qqma_agent_config() -> tuple[dict[str, Any], dict[str, Any]]:
    """Read the selected agent's OpenClaw model configuration."""
    try:
        cfg = json.loads(_openclaw_config_path().read_text(encoding='utf-8'))
    except Exception:
        return {}, {}
    agents = cfg.get('agents') if isinstance(cfg.get('agents'), dict) else {}
    entries = agents.get('entries') if isinstance(agents.get('entries'), dict) else {}
    selected = entries.get(get_active_chat_agent_id())
    qqma = selected if isinstance(selected, dict) else {}
    return cfg if isinstance(cfg, dict) else {}, qqma


def available_qqma_models() -> list[str]:
    """Return QQMA's configured model-policy allowlist, in configured order."""
    _cfg, qqma = _qqma_agent_config()
    policy = qqma.get('modelPolicy') if isinstance(qqma.get('modelPolicy'), dict) else {}
    allow = policy.get('allow') if isinstance(policy.get('allow'), list) else []
    return list(dict.fromkeys(normalize_model_id(str(model).strip()) for model in allow if str(model).strip()))


def current_qqma_primary_model() -> str:
    """Return the OpenClaw QQMA agent primary model."""
    _cfg, qqma = _qqma_agent_config()
    model_cfg = qqma.get('model') if isinstance(qqma.get('model'), dict) else {}
    return normalize_model_id(str(model_cfg.get('primary') or '').strip())


def set_qqma_primary_model(model_id: str) -> bool:
    """Persist QQMA's OpenClaw agent default model when policy allows it."""
    canonical = normalize_model_id(model_id)
    if not canonical or canonical not in set(available_qqma_models()):
        return False
    try:
        cfg = json.loads(_openclaw_config_path().read_text(encoding='utf-8'))
    except Exception:
        return False
    if not isinstance(cfg, dict):
        return False
    agents = cfg.setdefault('agents', {})
    if not isinstance(agents, dict):
        return False
    entries = agents.setdefault('entries', {})
    if not isinstance(entries, dict):
        return False
    qqma = entries.setdefault(get_active_chat_agent_id(), {})
    if not isinstance(qqma, dict):
        return False
    model_cfg = qqma.setdefault('model', {})
    if not isinstance(model_cfg, dict):
        return False
    model_cfg['primary'] = canonical
    openclaw_config_path = _openclaw_config_path()
    openclaw_config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = openclaw_config_path.with_suffix(openclaw_config_path.suffix + '.tmp')
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(openclaw_config_path)
    return True


def user_session_model_override(session_key: str) -> str:
    """Return a user-selected QQMA model only when it is still policy-allowed."""
    entry = _session_model_entry(session_key)
    if not entry:
        return ''
    if str(entry.get('modelOverrideSource') or '').strip().lower() != 'user':
        return ''
    model = normalize_model_id(
        str(entry.get('modelOverride') or entry.get('model') or ''),
        str(entry.get('providerOverride') or entry.get('modelProvider') or ''),
    )
    if not model:
        return ''
    allowed = set(available_qqma_models())
    return model if model in allowed else ''


def set_session_model_override(session_key: str, model_id: str, *, source: str = 'user') -> bool:
    """Persist the sole AlyxInteractionRuntime session-model pin in normalized split fields."""
    key = str(session_key or '').strip()
    canonical = normalize_model_id(model_id)
    provider, _, model = canonical.partition('/')
    if not key or not provider or not model:
        return False
    path = get_active_agent_sessions_path()
    try:
        data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    entry = data.get(key) if isinstance(data.get(key), dict) else {'label': key}
    entry = dict(entry)
    entry.update({
        'label': str(entry.get('label') or key),
        'model': model,
        'modelProvider': provider,
        'modelOverride': canonical,
        'providerOverride': provider,
        'modelOverrideSource': str(source or 'system'),
        'updatedAt': int(time.time() * 1000),
    })
    data[key] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    tmp.replace(path)
    return True


def get_active_agent_session_artifacts_dir() -> Path:
    return get_artifact_root() / 'sessions' / get_active_chat_agent_id()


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
    state_root = get_state_root()
    project_fallback = state_root / 'agents' / agent_id / 'workspace'
    memory_fallback = project_fallback / 'memory'
    plugin_state_root = state_root / 'plugins'
    project_root = _resolve_configured_path(str(agent_cfg.get('project_root', '') or ''), project_fallback)
    memory_root = _resolve_configured_path(str(agent_cfg.get('memory_root', '') or ''), memory_fallback)
    knowledge_root = _resolve_configured_path(str(agent_cfg.get('knowledge_root', '') or ''), memory_fallback / 'knowledge_base')
    memory_knowledge_root = _resolve_configured_path(str(agent_cfg.get('memory_knowledge_root', '') or ''), memory_fallback / 'knowledge_base')
    group_memory_root = _resolve_configured_path(str(agent_cfg.get('group_memory_root', '') or ''), memory_root / 'group_memory')
    persona_state_root = _resolve_configured_path(
        str(agent_cfg.get('persona_state_root', '') or ''),
        plugin_state_root / 'persona_progression',
    )
    arsenal_knowledge_root = _resolve_configured_path(
        str(agent_cfg.get('arsenal_knowledge_root', '') or ''),
        plugin_state_root / 'arsenal' / 'knowledge_base',
    )
    weekly_report_context_root = _resolve_configured_path(
        str(agent_cfg.get('weekly_report_context_root', '') or ''),
        plugin_state_root / 'weekly_legion_report' / 'group_memory',
    )
    return {
        'project_root': project_root,
        'memory_root': memory_root,
        'knowledge_root': knowledge_root,
        'memory_knowledge_root': memory_knowledge_root,
        'group_memory_root': group_memory_root,
        'persona_state_root': persona_state_root,
        'arsenal_knowledge_root': arsenal_knowledge_root,
        'weekly_report_context_root': weekly_report_context_root,
    }


def get_qqmanager_project_root() -> Path:
    return get_state_root() / 'agents' / 'workspace'


def get_qqmanager_memory_root() -> Path:
    return get_state_root() / 'plugins' / 'memory'


def get_qqmanager_knowledge_root() -> Path:
    return get_state_root() / 'plugins' / 'memory' / 'knowledge_base'


def get_qqmanager_memory_knowledge_root() -> Path:
    return get_state_root() / 'plugins' / 'memory' / 'knowledge_base'


def get_qqmanager_group_memory_root() -> Path:
    return get_state_root() / 'plugins' / 'memory' / 'group_memory'


def get_persona_state_root() -> Path:
    return get_state_root() / 'plugins' / 'persona_progression'


def get_arsenal_knowledge_root() -> Path:
    return get_state_root() / 'plugins' / 'arsenal' / 'knowledge_base'


def get_weekly_report_context_root() -> Path:
    return get_state_root() / 'plugins' / 'weekly_legion_report' / 'group_memory'


def get_bot_identity() -> dict[str, str]:
    """Return the QQ bot identity used for first-party outbound records."""
    active_id = active_snowluma_account_id()
    if active_id:
        return {'self_id': active_id, 'name': 'Alyx'}
    for path in (resolve_bridge_config_path(), get_snowluma_adapter_config_path()):
        try:
            data = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
            if not isinstance(data, dict):
                continue
            candidates = [data]
            accounts = ((data.get('snowluma') or {}).get('accounts') if isinstance(data.get('snowluma'), dict) else None) or (data.get('accounts') if isinstance(data.get('accounts'), dict) else None)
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
    return {'self_id': '', 'name': 'Alyx'}
