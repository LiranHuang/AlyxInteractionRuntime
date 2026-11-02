from __future__ import annotations

from copy import deepcopy
import importlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import yaml

from alyx_plugin_runtime import PluginRuntime, load_plugin_manifests
from alyx_plugin_sdk import PluginServices
from alyx_interaction_runtime.app.air_task_runtime import get_air_task_runtime
from alyx_interaction_runtime.app.audit_logger import AUDIT_PATH, audit, read_tail_lines
from alyx_interaction_runtime.app.config_service import get_state_root, load_runtime_config
from alyx_interaction_runtime.app.snowluma_account_runtime import read_snowluma_account_state

SERVICE_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = SERVICE_ROOT.parent
PREFERENCES_PATH = get_state_root() / 'admin_ui' / 'preferences.json'
CONSOLE_ROOT = PROJECT_ROOT / 'admin_ui'
_CONFIG_LOCK = threading.RLock()
_ALLOWED_THEMES = {'dark', 'light', 'system'}
_ALLOWED_ACCENTS = {'cyan', 'violet', 'rose', 'amber', 'green'}
_ALLOWED_DENSITIES = {'comfortable', 'compact'}
_DISPATCH_TAIL_LINES = 4000
_DISPATCH_TAIL_MAX_BYTES = 8 * 1024 * 1024
_DISPATCH_CACHE_TTL_SECONDS = 2.0
_DISPATCH_CACHE_LOCK = threading.Lock()
_DISPATCH_CACHE: dict[str, Any] = {'expires_at': 0.0, 'limit': 0, 'value': None}


class PluginActionUnavailableError(RuntimeError):
    """Raised when an admin action has no enabled, loaded plugin owner."""


class PluginActionExecutionError(RuntimeError):
    """Raised when a declared plugin admin action fails after admission."""


def _schema_resources(schema: dict[str, Any], action_keys: set[str]) -> dict[str, Any]:
    """Publish only resources backed by this plugin's declared generic actions."""
    normalized = deepcopy(schema)
    page = normalized.get('page')
    if not isinstance(page, dict):
        return normalized
    raw_resources = page.get('resources')
    if not isinstance(raw_resources, list):
        return normalized
    resources: list[dict[str, Any]] = []
    for raw in raw_resources:
        if not isinstance(raw, dict):
            continue
        read_action = str(raw.get('read_action') or '').strip()
        save_action = str(raw.get('save_action') or '').strip()
        delete_action = str(raw.get('delete_action') or '').strip()
        editable = raw.get('editable') is True
        if not read_action or read_action not in action_keys:
            continue
        if editable and not save_action:
            continue
        if (save_action and save_action not in action_keys) or (delete_action and delete_action not in action_keys):
            continue
        if set(raw) - {
            'key', 'title', 'read_action', 'save_action', 'delete_action', 'items_path', 'editable',
            'identity_key', 'columns', 'fields',
        }:
            continue
        resources.append(deepcopy(raw))
    page['resources'] = resources
    normalized['page'] = page
    return normalized


def _plugin_version(name: str) -> str:
    path = PROJECT_ROOT / 'plugins' / str(name) / 'plugin.yaml'
    try:
        raw = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
        return str(raw.get('version') or 'local')
    except Exception:
        return 'local'


def _plugin_instance(runtime: PluginRuntime, manifest: Any) -> Any:
    host = runtime.host()
    if not host.plugins:
        host.load()
    for loaded in host.plugins:
        if loaded.name == manifest.name:
            return loaded.instance
    module = importlib.import_module(manifest.module)
    factory = getattr(module, manifest.factory)
    raw_state_dir = str(manifest.state_dir or '').strip()
    if raw_state_dir:
        relative_state_dir = Path(raw_state_dir)
        if relative_state_dir.is_absolute():
            raise ValueError(f'plugin_state_dir_must_be_relative:{raw_state_dir}')
        state_dir = (get_state_root() / relative_state_dir).resolve()
        state_dir.relative_to(get_state_root())
    else:
        state_dir = runtime.services.state_dir or get_state_root()
    services = PluginServices(
        config=manifest.config,
        state_dir=state_dir,
        logger=runtime.services.logger,
        transport=runtime.services.transport,
        backend=runtime.services.backend,
        storage=runtime.services.storage,
        scheduler=runtime.services.scheduler,
        media=runtime.services.media,
        economy=runtime.services.economy,
        memory=runtime.services.memory,
        profile=runtime.services.profile,
        multimodal=runtime.services.multimodal,
    )
    return factory(manifest.config, services)


def plugin_catalog(runtime: PluginRuntime) -> dict[str, Any]:
    manifests = load_plugin_manifests(runtime.config_path)
    items: list[dict[str, Any]] = []
    for manifest in manifests:
        schema: dict[str, Any] = {}
        schema_error = ''
        try:
            instance = _plugin_instance(runtime, manifest)
            provider = getattr(instance, 'admin_schema', None)
            if callable(provider):
                candidate = provider()
                if isinstance(candidate, dict):
                    schema = candidate
            action_handler = callable(getattr(instance, 'admin_action', None))
            declared_actions = list(schema.get('actions') or []) if isinstance(schema, dict) else []
            if declared_actions and not action_handler:
                schema = dict(schema)
                schema['actions'] = []
                status = dict(schema.get('status') or {})
                status['admin_actions'] = 'handler_missing'
                schema['status'] = status
            if isinstance(schema, dict):
                action_keys = {
                    str(item.get('key') or '').strip()
                    for item in list(schema.get('actions') or [])
                    if isinstance(item, dict) and str(item.get('key') or '').strip()
                }
                schema = _schema_resources(schema, action_keys)
        except Exception as exc:
            schema_error = exc.__class__.__name__
            action_handler = False
        items.append({
            'name': manifest.name,
            'display_name': manifest.display_name,
            'module': manifest.module,
            'version': _plugin_version(manifest.name),
            'enabled': bool(manifest.enabled),
            'priority': int(manifest.priority),
            'permissions': list(manifest.permissions),
            'state_dir': manifest.state_dir,
            'schema': schema,
            'schema_error': schema_error,
            'action_handler': bool(action_handler),
        })
    return {
        'plugins': items,
        'summary': {
            'configured': len(items),
            'enabled': sum(1 for item in items if item['enabled']),
            'disabled': sum(1 for item in items if not item['enabled']),
            'schema_driven': sum(1 for item in items if item['schema']),
        },
    }


def _set_nested(config: dict[str, Any], dotted_key: str, value: Any) -> None:
    parts = [part for part in str(dotted_key).split('.') if part]
    if not parts:
        raise ValueError('invalid_setting_key')
    node = config
    for part in parts[:-1]:
        current = node.get(part)
        if not isinstance(current, dict):
            current = {}
            node[part] = current
        node = current
    node[parts[-1]] = value


def _validate_setting(spec: dict[str, Any], value: Any) -> Any:
    kind = str(spec.get('type') or 'text')
    if kind == 'boolean':
        if not isinstance(value, bool):
            raise ValueError('expected_boolean')
        return value
    if kind == 'number':
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError('expected_number')
        if spec.get('min') is not None and value < spec['min']:
            raise ValueError('below_minimum')
        if spec.get('max') is not None and value > spec['max']:
            raise ValueError('above_maximum')
        return value
    if kind == 'select':
        options = list(spec.get('options') or [])
        if value not in options:
            raise ValueError('invalid_option')
        return value
    if kind in {'group_list', 'string_list'}:
        if not isinstance(value, list):
            raise ValueError('expected_list')
        return [str(item).strip() for item in value if str(item).strip()]
    if kind in {'text', 'string'}:
        if not isinstance(value, str):
            raise ValueError('expected_string')
        return value
    raise ValueError(f'unsupported_setting_type:{kind}')


def update_plugin(runtime: PluginRuntime, plugin_name: str, payload: dict[str, Any], *, actor: str = '') -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError('invalid_payload')
    if runtime.config_path:
        config_path = Path(runtime.config_path)
    else:
        from alyx_interaction_runtime.app.config_service import resolve_plugin_config_path
        config_path = resolve_plugin_config_path()
    if not os.access(config_path, os.W_OK):
        raise PermissionError('plugin_config_read_only')
    with _CONFIG_LOCK:
        raw = yaml.safe_load(config_path.read_text(encoding='utf-8')) or {}
        entries = raw.get('plugins')
        if not isinstance(entries, list):
            raise ValueError('invalid_plugin_config')
        target = next((entry for entry in entries if isinstance(entry, dict) and str(entry.get('name')) == plugin_name), None)
        if target is None:
            raise KeyError(plugin_name)

        manifest = next(item for item in load_plugin_manifests(config_path) if item.name == plugin_name)
        instance = _plugin_instance(runtime, manifest)
        schema_provider = getattr(instance, 'admin_schema', None)
        schema = schema_provider() if callable(schema_provider) else {}
        setting_specs = {
            str(item.get('key')): item
            for item in list((schema or {}).get('settings') or [])
            if isinstance(item, dict) and item.get('key')
        }

        changed: list[str] = []
        if 'enabled' in payload:
            if not isinstance(payload['enabled'], bool):
                raise ValueError('enabled_must_be_boolean')
            status = schema.get('status') if isinstance(schema, dict) and isinstance(schema.get('status'), dict) else {}
            if payload['enabled'] and status.get('activation_ready') is False:
                raise ValueError('plugin_not_ready_for_activation')
            target['enabled'] = payload['enabled']
            changed.append('enabled')
        if 'priority' in payload:
            priority = payload['priority']
            if isinstance(priority, bool) or not isinstance(priority, int):
                raise ValueError('priority_must_be_integer')
            if priority < 0 or priority > 10000:
                raise ValueError('priority_out_of_range')
            target['priority'] = priority
            changed.append('priority')

        settings = payload.get('settings') or {}
        if not isinstance(settings, dict):
            raise ValueError('settings_must_be_mapping')
        config = target.get('config')
        if not isinstance(config, dict):
            config = {}
            target['config'] = config
        for key, value in settings.items():
            spec = setting_specs.get(str(key))
            if spec is None:
                raise ValueError(f'unknown_setting:{key}')
            _set_nested(config, str(key), _validate_setting(spec, value))
            changed.append(f'config.{key}')
        if not changed:
            raise ValueError('no_changes')

        temp_path = config_path.with_suffix(config_path.suffix + '.tmp')
        temp_path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding='utf-8')
        os.replace(temp_path, config_path)
        runtime.reset()
        audit('admin_plugin_config_updated', plugin=plugin_name, changed=changed, actor=str(actor or 'admin'))
    return {'success': True, 'plugin': plugin_name, 'changed': changed}


def run_plugin_action(
    runtime: PluginRuntime,
    plugin_name: str,
    action: str,
    *,
    params: dict[str, Any] | None = None,
    actor: str = '',
) -> dict[str, Any]:
    manifest = next((item for item in load_plugin_manifests(runtime.config_path) if item.name == plugin_name), None)
    if manifest is None:
        raise KeyError(plugin_name)
    if not manifest.enabled:
        raise PluginActionUnavailableError('plugin_unavailable')
    try:
        instance = runtime.host().get_plugin(plugin_name)
    except Exception as exc:
        audit('admin_plugin_action_unavailable', plugin=plugin_name, action=action, error_type=exc.__class__.__name__)
        raise PluginActionUnavailableError('plugin_unavailable') from exc
    if instance is None:
        raise PluginActionUnavailableError('plugin_unavailable')
    schema_provider = getattr(instance, 'admin_schema', None)
    try:
        schema = schema_provider() if callable(schema_provider) else {}
    except Exception as exc:
        audit('admin_plugin_action_schema_failed', plugin=plugin_name, action=action, error_type=exc.__class__.__name__)
        raise PluginActionExecutionError('plugin_action_schema_failed') from exc
    action_spec = next((
        item for item in list((schema or {}).get('actions') or [])
        if isinstance(item, dict) and str(item.get('key')) == action
    ), None)
    if action_spec is None:
        raise ValueError('unknown_action')
    raw_params = params or {}
    if not isinstance(raw_params, dict):
        raise ValueError('action_params_must_be_mapping')
    field_specs = {
        str(item.get('key')): item
        for item in list(action_spec.get('fields') or [])
        if isinstance(item, dict) and item.get('key')
    }
    unknown = sorted(set(str(key) for key in raw_params) - set(field_specs))
    if unknown:
        raise ValueError(f'unknown_action_param:{unknown[0]}')
    validated: dict[str, Any] = {}
    for key, spec in field_specs.items():
        if key not in raw_params:
            if bool(spec.get('required', False)):
                raise ValueError(f'missing_action_param:{key}')
            continue
        value = _validate_setting(spec, raw_params[key])
        if bool(spec.get('required', False)) and (
            (isinstance(value, str) and not value.strip())
            or (isinstance(value, list) and not value)
        ):
            raise ValueError(f'empty_action_param:{key}')
        validated[key] = value
    handler = getattr(instance, 'admin_action', None)
    audit('admin_plugin_action_requested', plugin=plugin_name, action=action, actor=str(actor or 'admin'), param_keys=sorted(validated))
    if not callable(handler):
        audit('admin_plugin_action_rejected', plugin=plugin_name, action=action, reason='handler_missing')
        raise ValueError('action_not_implemented')
    try:
        result = handler(action, validated)
    except ValueError:
        audit('admin_plugin_action_rejected', plugin=plugin_name, action=action, reason='invalid_action_input')
        raise
    except Exception as exc:
        audit('admin_plugin_action_failed', plugin=plugin_name, action=action, error_type=exc.__class__.__name__)
        raise PluginActionExecutionError('plugin_action_failed') from exc
    audit('admin_plugin_action_completed', plugin=plugin_name, action=action, success=True)
    return {'success': True, 'plugin': plugin_name, 'action': action, 'result': result}


def runtime_status(runtime: PluginRuntime) -> dict[str, Any]:
    host = runtime.host()
    if not host.plugins:
        host.load()
    snowluma = read_snowluma_account_state()
    runtime_config = load_runtime_config()
    mode = str(
        os.environ.get('ALYX_MODEL_BACKEND_MODE')
        or (runtime_config.get('model_backend') or {}).get('mode')
        or ''
    ).strip().lower()
    task_store_ready = False
    task_store_error = ''
    try:
        task_store_ready = get_air_task_runtime().path.is_file()
    except Exception as exc:
        task_store_error = exc.__class__.__name__
    return {
        'service': {'status': 'ok', 'plugin_count': len(host.plugins)},
        'air_mcp': {
            'status': 'ok' if mode == 'air_mcp' and task_store_ready else 'down',
            'mode': mode,
            'contract': 'air-mcp.v1',
            'task_store': 'ready' if task_store_ready else 'unavailable',
            'last_error': task_store_error,
        },
        'snowluma': {
            'status': 'ok' if bool(snowluma.get('api_ready')) else 'down',
            'account_id': str(snowluma.get('active_self_id') or snowluma.get('account_id') or ''),
        },
        'timestamp': int(time.time()),
    }


def _event_node(event: str) -> str:
    value = str(event or '').lower()
    if value.startswith('plugin_dispatch'):
        return 'plugin'
    if 'inbound' in value or 'ingress' in value:
        return 'ingress'
    if 'outbound' in value or 'send_' in value or value.endswith('_send'):
        return 'outbound'
    if value.startswith('snowluma_'):
        return 'snowluma'
    if 'qqma' in value or 'openclaw' in value or 'backend' in value:
        return 'qqma'
    return ''


def _build_recent_dispatches(limit: int) -> dict[str, Any]:
    selected = {'plugin_dispatch_handled', 'plugin_dispatch_error', 'plugin_dispatch_passed'}
    rows: list[dict[str, Any]] = []
    pipeline: list[dict[str, Any]] = []
    latency_values: dict[str, list[float]] = {}
    for line in reversed(read_tail_lines(
        AUDIT_PATH,
        max_lines=_DISPATCH_TAIL_LINES,
        max_bytes=_DISPATCH_TAIL_MAX_BYTES,
    )):
        try:
            item = json.loads(line)
        except Exception:
            continue
        event = str(item.get('event') or item.get('event_type') or '')
        payload = item.get('payload') if isinstance(item.get('payload'), dict) else item
        timestamp = item.get('at') or item.get('timestamp') or item.get('timestamp_ms') or ''
        node = _event_node(event)
        latency = next(
            (
                float(payload[key])
                for key in ('duration_ms', 'elapsed_ms', 'latency_ms', 'transport_duration_ms', 'snowluma_duration_ms')
                if isinstance(payload.get(key), (int, float))
            ),
            None,
        )
        if node and latency is not None:
            latency_values.setdefault(node, []).append(latency)
        if event in selected and len(rows) < limit:
            rows.append({
                'event': event,
                'at': timestamp,
                'plugin': str(payload.get('plugin') or ''),
                'result_type': str(payload.get('result_type') or ''),
                'reason': str(payload.get('reason') or ''),
                'error_type': str(payload.get('error_type') or ''),
            })
        if node and len(pipeline) < limit:
            pipeline.append({
                'event': event,
                'at': timestamp,
                'node': node,
                'status': 'error' if ('error' in event or payload.get('ok') is False) else 'ok',
                'latency_ms': latency,
            })
    latency_by_node = {
        node: {
            'count': len(values),
            'average_ms': round(sum(values) / len(values), 1),
            'max_ms': round(max(values), 1),
        }
        for node, values in latency_values.items()
        if values
    }
    return {'dispatches': rows, 'pipeline': pipeline, 'latency_by_node': latency_by_node}


def recent_dispatches(limit: int = 80) -> dict[str, Any]:
    bounded_limit = max(1, min(int(limit), 200))
    now = time.monotonic()
    with _DISPATCH_CACHE_LOCK:
        cached = _DISPATCH_CACHE.get('value')
        if (
            cached is not None
            and int(_DISPATCH_CACHE.get('limit') or 0) == bounded_limit
            and float(_DISPATCH_CACHE.get('expires_at') or 0.0) > now
        ):
            return cached
        value = _build_recent_dispatches(bounded_limit)
        _DISPATCH_CACHE.update({
            'expires_at': now + _DISPATCH_CACHE_TTL_SECONDS,
            'limit': bounded_limit,
            'value': value,
        })
        return value


def _normalized_preferences(raw: dict[str, Any]) -> dict[str, Any]:
    theme = str(raw.get('theme') or 'light')
    accent = str(raw.get('accent') or 'cyan')
    density = str(raw.get('density') or ('compact' if raw.get('compact') else 'comfortable'))
    panels = raw.get('panels') if isinstance(raw.get('panels'), dict) else {}
    return {
        'theme': theme if theme in _ALLOWED_THEMES else 'light',
        'accent': accent if accent in _ALLOWED_ACCENTS else 'cyan',
        'density': density if density in _ALLOWED_DENSITIES else 'comfortable',
        'compact': density == 'compact',
        'panels': {
            'latency': panels.get('latency') is not False,
            'recent': panels.get('recent') is not False,
        },
    }


def load_preferences() -> dict[str, Any]:
    try:
        raw = json.loads(PREFERENCES_PATH.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raw = {}
    return _normalized_preferences(raw if isinstance(raw, dict) else {})


def save_preferences(payload: dict[str, Any], *, actor: str = '') -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError('invalid_preferences')
    theme = str(payload.get('theme') or 'light')
    accent = str(payload.get('accent') or 'cyan')
    density = str(payload.get('density') or ('compact' if payload.get('compact') else 'comfortable'))
    if theme not in _ALLOWED_THEMES:
        raise ValueError('invalid_theme')
    if accent not in _ALLOWED_ACCENTS:
        raise ValueError('invalid_accent')
    if density not in _ALLOWED_DENSITIES:
        raise ValueError('invalid_density')
    panels = payload.get('panels') if isinstance(payload.get('panels'), dict) else {}
    for key in panels:
        if key not in {'latency', 'recent'}:
            raise ValueError(f'unknown_panel:{key}')
        if not isinstance(panels[key], bool):
            raise ValueError(f'invalid_panel:{key}')
    data = _normalized_preferences({
        'theme': theme,
        'accent': accent,
        'density': density,
        'panels': panels,
    })
    PREFERENCES_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp_path = PREFERENCES_PATH.with_suffix('.tmp')
    temp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(temp_path, PREFERENCES_PATH)
    audit(
        'admin_console_preferences_updated',
        actor=str(actor or 'admin'),
        theme=data['theme'],
        accent=data['accent'],
        density=data['density'],
        panels=data['panels'],
    )
    return data
