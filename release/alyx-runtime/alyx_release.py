#!/usr/bin/env python3
"""Render a secret-free, dry-run-only Alyx Runtime release plan.

This planner owns the public capability matrix.  It intentionally does not
install dependencies, contact providers, write service units, or manage a
running AIR deployment.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from pathlib import PurePosixPath
import re
import shutil
import subprocess
import sys
from typing import Any
from typing import Callable

import yaml


BUNDLE_ROOT = Path(__file__).resolve().parent
CAPABILITIES_PATH = BUNDLE_ROOT / 'capabilities.yaml'
ENVIRONMENT_TEMPLATE_PATH = BUNDLE_ROOT / 'templates' / 'alyx-runtime.env.template'
RUNTIME_CONFIG_TEMPLATE_PATH = BUNDLE_ROOT / 'templates' / 'alyx-runtime.runtime-config.yaml.template'
BRIDGE_CONFIG_TEMPLATE_PATH = BUNDLE_ROOT / 'templates' / 'alyx-runtime.bridge.yaml.template'
SNOWLUMA_CONFIG_TEMPLATE_PATH = BUNDLE_ROOT / 'templates' / 'snowluma.yaml.template'
NAPCAT_CONFIG_TEMPLATE_PATH = BUNDLE_ROOT / 'templates' / 'napcat.yaml.template'
PLUGIN_CONFIG_TEMPLATE_PATH = BUNDLE_ROOT / 'templates' / 'plugins.yaml.template'
PLAN_FILENAME = 'alyx-runtime-release-plan.json'
ENVIRONMENT_FILENAME = 'alyx-runtime.env'
RUNTIME_CONFIG_FILENAME = 'alyx-runtime.runtime-config.yaml'
BRIDGE_CONFIG_FILENAME = 'alyx-runtime.bridge.yaml'
SNOWLUMA_CONFIG_FILENAME = 'snowluma.yaml'
NAPCAT_CONFIG_FILENAME = 'napcat.yaml'
PLUGIN_CONFIG_FILENAME = 'plugins.yaml'
INSTANCE_SECRET_FILENAME = 'secrets.env'
INSTANCE_SECRET_KEYS = (
    'ALYX_MCP_TOKEN',
    'ALYX_SNOWLUMA_WEBHOOK_TOKEN',
    'ALYX_SNOWLUMA_API_TOKEN',
)
_INBOUND_CONFIG_TEMPLATE_PATHS = {
    'snowluma': SNOWLUMA_CONFIG_TEMPLATE_PATH,
    'napcat': NAPCAT_CONFIG_TEMPLATE_PATH,
}
_INBOUND_CONFIG_FILENAMES = {
    'snowluma': SNOWLUMA_CONFIG_FILENAME,
    'napcat': NAPCAT_CONFIG_FILENAME,
}
_MATURITY_VALUES = {'implemented', 'planned', 'experimental'}
_PERSONA_MODE_VALUES = {'native_persona', 'generic_persona_injection_required'}
_PLAN_MODES = {'plan', 'deploy'}
_PERSONA_PATH_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/-]*$')
_INSTANCE_NAME_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,62}$')
_IMAGE_TAG_RE = re.compile(r'^[0-9a-f]{7,64}$')
HOST_RUNTIME_FILES = (
    'scripts/steam_wotb_windows_runner_host.py',
    'scripts/steam_wotb_store_page_runner.py',
    'scripts/steam_wotb_capture_sample.py',
    'scripts/steam_wotb_login_once.py',
    'scripts/steam_wotb_purchase_planner.py',
    'scripts/steam_wotb_safe_action_plan.py',
    'scripts/steam_wotb_screen_recognizer.py',
    'plugins/__init__.py',
    'plugins/arsenal/__init__.py',
    'plugins/arsenal/qqma_recharge_post_action.py',
)


def adopted_image_tag() -> str:
    configured = str(os.getenv('ALYX_IMAGE_TAG') or '').strip().lower()
    if configured:
        if not _IMAGE_TAG_RE.fullmatch(configured):
            raise ReleaseContractError('invalid_adopted_image_tag')
        return configured
    repository_root = BUNDLE_ROOT.parents[1].resolve()
    result = subprocess.run(
        ['git', '-C', str(repository_root), 'rev-parse', 'HEAD'],
        capture_output=True, text=True, check=False,
    )
    revision = str(result.stdout or '').strip().lower()
    if result.returncode != 0 or not _IMAGE_TAG_RE.fullmatch(revision):
        raise ReleaseContractError('adopted_image_tag_required')
    return revision
_ENV_KEY_RE = re.compile(r'^[A-Z][A-Z0-9_]*$')


class ReleaseContractError(ValueError):
    """The requested release plan is absent from the canonical capability contract."""


class ReleaseDeploymentError(RuntimeError):
    """A validated Compose phase failed without exposing command output or secrets."""


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def materialize_host_runtime(instance_root: Path, revision: str) -> Path:
    """Copy the immutable Windows runner closure into one versioned instance root."""
    clean_revision = str(revision or '').strip().lower()
    if not _IMAGE_TAG_RE.fullmatch(clean_revision):
        raise ReleaseContractError('invalid_host_runtime_revision')
    repository_root = BUNDLE_ROOT.parents[1].resolve()
    destination_root = instance_root.resolve() / 'host-runtime' / clean_revision
    if destination_root.exists():
        raise ReleaseContractError('host_runtime_revision_exists')
    destination_root.mkdir(parents=True, exist_ok=False)
    manifest_entries: list[dict[str, str]] = []
    try:
        for relative_text in HOST_RUNTIME_FILES:
            relative = Path(relative_text)
            source = (repository_root / relative).resolve(strict=True)
            if repository_root not in source.parents or not source.is_file():
                raise ReleaseContractError(f'host_runtime_source_invalid:{relative.as_posix()}')
            destination = destination_root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
            manifest_entries.append({
                'path': relative.as_posix(),
                'sha256': _file_sha256(destination),
            })
        (destination_root / 'manifest.json').write_text(json.dumps({
            'schema': 'air.host-runtime.v1',
            'revision': clean_revision,
            'files': manifest_entries,
        }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    except Exception:
        shutil.rmtree(destination_root, ignore_errors=True)
        raise
    return destination_root


def load_capabilities(path: Path = CAPABILITIES_PATH) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    if not isinstance(raw, dict) or raw.get('schema_version') != 1:
        raise ReleaseContractError('invalid_capability_schema')
    for section in ('inbound', 'llm'):
        entries = raw.get(section)
        if not isinstance(entries, dict) or not entries:
            raise ReleaseContractError(f'invalid_{section}_capabilities')
    persona_modes = raw.get('persona_modes')
    if not isinstance(persona_modes, dict) or set(persona_modes) != _PERSONA_MODE_VALUES:
        raise ReleaseContractError('invalid_persona_modes')
    for section in ('inbound', 'llm'):
        for name, entry in raw[section].items():
            if not isinstance(name, str) or not isinstance(entry, dict):
                raise ReleaseContractError(f'invalid_{section}_entry')
            if entry.get('maturity') not in _MATURITY_VALUES:
                raise ReleaseContractError(f'invalid_{section}_maturity:{name}')
            if not isinstance(entry.get('production_deployable'), bool):
                raise ReleaseContractError(f'invalid_{section}_production_flag:{name}')
            requirements = entry.get('requirements')
            if not isinstance(requirements, list) or not all(isinstance(item, str) and item.strip() for item in requirements):
                raise ReleaseContractError(f'invalid_{section}_requirements:{name}')
    for name, entry in raw['llm'].items():
        if entry.get('persona_mode') not in _PERSONA_MODE_VALUES:
            raise ReleaseContractError(f'invalid_llm_persona_mode:{name}')
    return raw


def _entry(capabilities: dict[str, Any], section: str, name: str) -> dict[str, Any]:
    value = capabilities.get(section, {}).get(name)
    if not isinstance(value, dict):
        raise ReleaseContractError(f'unknown_{section}:{name}')
    return value


def _inbound_config_filename(inbound_id: str) -> str:
    """Resolve the one external adapter file admitted by the selected inbound."""
    try:
        return _INBOUND_CONFIG_FILENAMES[inbound_id]
    except KeyError as exc:
        raise ReleaseContractError(f'inbound_configuration_unsupported:{inbound_id}') from exc


def _validated_persona_path(persona_path: str | None) -> str:
    """Return one dotenv-safe, release-state-relative persona document path."""
    if persona_path is None:
        return 'state/persona/persona.md'
    candidate = str(persona_path)
    if not candidate.strip():
        raise ReleaseContractError('persona_path_required')
    if candidate != candidate.strip() or not _PERSONA_PATH_RE.fullmatch(candidate):
        raise ReleaseContractError('invalid_persona_path')
    path = PurePosixPath(candidate)
    parts = path.parts
    if (
        candidate != path.as_posix()
        or len(parts) < 3
        or parts[:2] != ('state', 'persona')
        or any(part in {'.', '..'} for part in parts)
    ):
        raise ReleaseContractError('invalid_persona_path')
    return candidate


def build_release_plan(
    capabilities: dict[str, Any],
    *,
    inbound_id: str,
    llm_id: str,
    mode: str = 'plan',
    persona_path: str | None = None,
) -> dict[str, Any]:
    if mode not in _PLAN_MODES:
        raise ReleaseContractError(f'unknown_plan_mode:{mode}')
    inbound = _entry(capabilities, 'inbound', inbound_id)
    llm = _entry(capabilities, 'llm', llm_id)
    persona_mode = str(llm['persona_mode'])
    requirements = [*inbound['requirements'], *llm['requirements']]
    deployable = bool(inbound['production_deployable'] and llm['production_deployable'])
    if mode == 'deploy' and not deployable:
        raise ReleaseContractError('selection_not_production_deployable')
    persona: dict[str, str] | None = None
    if persona_mode == 'generic_persona_injection_required':
        clean_path = _validated_persona_path(persona_path)
        persona = {
            'mode': persona_mode,
            'storage_path': clean_path,
            'injection': 'provider_adapter_must_attach_persona_to_each_request',
        }
    inbound_config_filename = _inbound_config_filename(inbound_id)
    return {
        'schema_version': 1,
        'product': capabilities['product']['name'],
        'mode': mode,
        'dry_run': True,
        'selection': {'inbound': inbound_id, 'llm': llm_id},
        'maturity': {'inbound': inbound['maturity'], 'llm': llm['maturity']},
        'production_deployable': deployable,
        'runtime_identity': {'agent_id': 'alyx'},
        'persona': persona,
        'external_runtime_root': {
            'artifacts': [RUNTIME_CONFIG_FILENAME, BRIDGE_CONFIG_FILENAME, inbound_config_filename, PLUGIN_CONFIG_FILENAME],
            'status': 'operator_template',
            'deployment_complete': False,
        },
        'requirements': requirements,
        'actions': [
            'rendered_secret_free_plan_only',
            'no_provider_calls',
            'no_credential_probe',
            'no_service_management',
            'no_github_mutation',
        ],
    }


def _render_environment(plan: dict[str, Any]) -> str:
    persona = plan.get('persona')
    persona_line = ''
    if isinstance(persona, dict):
        persona_line = f"ALYX_RUNTIME_PERSONA_PATH={persona['storage_path']}"
    template = ENVIRONMENT_TEMPLATE_PATH.read_text(encoding='utf-8')
    return (
        template.replace('{{ inbound_id }}', str(plan['selection']['inbound']))
        .replace('{{ llm_id }}', str(plan['selection']['llm']))
        .replace('{{ persona_mode }}', 'generic_persona_injection_required' if isinstance(persona, dict) else 'native_persona')
        .replace('{{ runtime_root }}', '.')
        .replace('{{ persona_line }}', persona_line)
    )


def render_release_plan(plan: dict[str, Any], output_root: Path) -> dict[str, Path]:
    runtime_identity = _mapping(plan.get('runtime_identity'))
    active_agent_id = str(runtime_identity.get('agent_id') or '').strip().lower()
    if not _INSTANCE_NAME_RE.fullmatch(active_agent_id):
        raise ReleaseContractError('invalid_runtime_agent_id')
    target = output_root.resolve()
    target.mkdir(parents=True, exist_ok=True)
    plan_path = target / PLAN_FILENAME
    environment_path = target / ENVIRONMENT_FILENAME
    runtime_config_path = target / RUNTIME_CONFIG_FILENAME
    bridge_config_path = target / BRIDGE_CONFIG_FILENAME
    inbound_id = str(_mapping(plan.get('selection')).get('inbound') or '')
    inbound_config_filename = _inbound_config_filename(inbound_id)
    inbound_template_path = _INBOUND_CONFIG_TEMPLATE_PATHS.get(inbound_id)
    if inbound_template_path is None:
        raise ReleaseContractError(f'inbound_configuration_unsupported:{inbound_id}')
    inbound_config_path = target / inbound_config_filename
    plugin_config_path = target / PLUGIN_CONFIG_FILENAME
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    environment_path.write_text(_render_environment(plan), encoding='utf-8')
    runtime_config_path.write_text(
        RUNTIME_CONFIG_TEMPLATE_PATH.read_text(encoding='utf-8').replace('{{ active_agent_id }}', active_agent_id),
        encoding='utf-8',
    )
    bridge_config_path.write_text(BRIDGE_CONFIG_TEMPLATE_PATH.read_text(encoding='utf-8'), encoding='utf-8')
    inbound_config_path.write_text(inbound_template_path.read_text(encoding='utf-8'), encoding='utf-8')
    plugin_config_path.write_text(PLUGIN_CONFIG_TEMPLATE_PATH.read_text(encoding='utf-8'), encoding='utf-8')
    return {
        'plan': plan_path,
        'environment': environment_path,
        'runtime_config': runtime_config_path,
        'bridge_config': bridge_config_path,
        'inbound_config': inbound_config_path,
        'plugin_config': plugin_config_path,
    }


def provision_instance(
    capabilities: dict[str, Any], *, inbound_id: str, llm_id: str,
    instance_name: str, instance_root: Path, ingress_port: int, mcp_port: int,
) -> dict[str, Any]:
    """Create one external AIR instance with exactly two public listeners."""
    plan = build_release_plan(capabilities, inbound_id=inbound_id, llm_id=llm_id, mode='deploy')
    if not _INSTANCE_NAME_RE.fullmatch(instance_name):
        raise ReleaseContractError('invalid_instance_name')
    plan['runtime_identity'] = {'agent_id': instance_name}
    ports = (int(ingress_port), int(mcp_port))
    if any(port < 1 or port > 65535 for port in ports) or len(set(ports)) != 2:
        raise ReleaseContractError('invalid_instance_ports')
    raw_root = str(instance_root)
    if any(char in raw_root for char in ('\r', '\n', '$', '"', "'", '#', '=', ' ', '\t')):
        raise ReleaseContractError('invalid_instance_root')
    requested = instance_root.expanduser()
    if requested.exists() or requested.is_symlink():
        raise ReleaseContractError('instance_root_exists')
    target = requested.resolve()
    repository_root = BUNDLE_ROOT.parents[1].resolve()
    if target == repository_root or repository_root in target.parents:
        raise ReleaseContractError('instance_root_inside_repository')
    if any(char in str(target) for char in ('\r', '\n', '$', '"', "'", '#', '=', ' ', '\t')):
        raise ReleaseContractError('invalid_instance_root')
    created = False
    try:
        target.mkdir(parents=True, exist_ok=False)
        created = True
        runtime_root = target / 'runtime'
        runtime_root.mkdir()
        (target / 'openclaw').mkdir()
        (target / 'state').mkdir()
        (target / 'hot').mkdir()
        (target / 'artifacts').mkdir()
        (target / 'logs').mkdir()
        (target / 'logs' / 'service').mkdir()
        (target / 'logs' / 'audit').mkdir()
        (target / 'media').mkdir()
        (target / 'host-runtime').mkdir()
        image_tag = adopted_image_tag()
        host_runtime_root = materialize_host_runtime(target, image_tag)
        (target / 'host-runner').mkdir()
        (target / 'host-runner' / 'requests').mkdir()
        (target / 'migration-backups').mkdir()
        rendered = render_release_plan(plan, runtime_root)
        (target / 'openclaw' / 'openclaw.json').write_text('{"gateway": {}}\n', encoding='utf-8')
        environment = '\n'.join((
            f'ALYX_INSTANCE={instance_name}',
            f'ALYX_INBOUND_ADAPTER={inbound_id}',
            f'ALYX_RUNTIME_ROOT_HOST={runtime_root}',
            f'ALYX_OPENCLAW_CONFIG_ROOT_HOST={target / "openclaw"}',
            f'ALYX_STATE_ROOT_HOST={target / "state"}',
            f'ALYX_HOT_STATE_ROOT_HOST={target / "hot"}',
            f'ALYX_SERVICE_LOG_ROOT_HOST={target / "logs" / "service"}',
            f'ALYX_AUDIT_ROOT_HOST={target / "logs" / "audit"}',
            f'ALYX_MEDIA_ROOT_HOST={target / "media"}',
            f'ALYX_ARTIFACT_ROOT_HOST={target / "artifacts"}',
            f'ALYX_WINDOWS_RUNTIME_ROOT_HOST={host_runtime_root}',
            f'ALYX_RUNNER_REQUEST_ROOT_HOST={target / "host-runner" / "requests"}',
            f'ALYX_INGRESS_HOST_PORT={ports[0]}',
            f'ALYX_MCP_HOST_PORT={ports[1]}',
            'ALYX_SNOWLUMA_CONFIG_HOST=replace-with-snowluma-config',
            'ALYX_DSH_PROFILE_CONFIG_HOST=replace-with-dsh-profile-config',
            'ALYX_DSH_INSTANCE_ID=replace-with-dsh-instance-id',
            f'ALYX_IMAGE_TAG={image_tag}',
            'ALYX_OPENCLAW_VERSION=2026.10.5',
            '',
        ))
        env_path = target / 'compose.env'
        env_path.write_text(environment, encoding='utf-8')
        (target / 'NEXT_STEPS.txt').write_text(
            'This is provisioned external instance input, not a deployed service.\n'
            f'Fill runtime/{_inbound_config_filename(inbound_id)}, runtime/alyx-runtime.runtime-config.yaml,\n'
            'runtime/plugins.yaml outside Git, then initialize the instance-owned secrets.env with\n'
            'ALYX_MCP_TOKEN, ALYX_SNOWLUMA_WEBHOOK_TOKEN, and ALYX_SNOWLUMA_API_TOKEN.\n'
            'Port A receives inbound events; port B is the sole model-platform MCP interface.\n'
            f'All writable mounts remain below this instance root; host-runtime/{image_tag} is read-only in AIR.\n', encoding='utf-8')
    except Exception:
        if created and target.exists():
            shutil.rmtree(target)
        raise
    return {
        'provisioned': True, 'deployed': False,
        'selection': {'inbound': inbound_id, 'llm': llm_id}, 'instance_name': instance_name,
        'instance_root': str(target), 'runtime_root': str(runtime_root),
        'openclaw_root': str(target / 'openclaw'), 'environment': str(env_path),
        'runtime_files': {name: str(path) for name, path in rendered.items() if name.endswith('config') or name == 'plugin_config'},
    }


def _compose_environment(path: Path) -> dict[str, str]:
    """Read the narrow dotenv subset emitted by the provisioner, fail closed otherwise."""
    if not path.is_file():
        raise ReleaseContractError('compose_environment_missing')
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding='utf-8').splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        if '=' not in line:
            raise ReleaseContractError('compose_environment_invalid')
        key, value = line.split('=', 1)
        if not _ENV_KEY_RE.fullmatch(key) or not value or value != value.strip():
            raise ReleaseContractError('compose_environment_invalid')
        if key in values:
            raise ReleaseContractError('compose_environment_duplicate_key')
        values[key] = value
    return values


def _require_real_environment_value(values: dict[str, str], key: str) -> str:
    value = str(values.get(key) or '').strip()
    if not value or 'replace-with' in value.lower():
        raise ReleaseContractError(f'compose_environment_placeholder:{key}')
    return value


def _mapping(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ReleaseContractError('runtime_configuration_invalid')
    return value


def _validated_deploy_instance(
    capabilities: dict[str, Any], *, inbound_id: str, llm_id: str, instance_root: Path,
) -> tuple[Path, dict[str, str]]:
    # Preserve the capability matrix as the authoritative allow-list.
    build_release_plan(capabilities, inbound_id=inbound_id, llm_id=llm_id, mode='deploy')
    requested = instance_root.expanduser()
    if not requested.exists() or requested.is_symlink():
        raise ReleaseContractError('instance_root_missing')
    root = requested.resolve()
    repository_root = BUNDLE_ROOT.parents[1].resolve()
    if root == repository_root or repository_root in root.parents:
        raise ReleaseContractError('instance_root_inside_repository')
    values = _compose_environment(root / 'compose.env')
    if _require_real_environment_value(values, 'ALYX_INBOUND_ADAPTER') != inbound_id:
        raise ReleaseContractError('compose_environment_inbound_mismatch')
    instance = _require_real_environment_value(values, 'ALYX_INSTANCE')
    if not _INSTANCE_NAME_RE.fullmatch(instance):
        raise ReleaseContractError('compose_environment_invalid_instance_name')
    image_tag = _require_real_environment_value(values, 'ALYX_IMAGE_TAG').lower()
    if not _IMAGE_TAG_RE.fullmatch(image_tag):
        raise ReleaseContractError('compose_environment_invalid_image_tag')
    try:
        ingress_port = int(_require_real_environment_value(values, 'ALYX_INGRESS_HOST_PORT'))
        mcp_port = int(_require_real_environment_value(values, 'ALYX_MCP_HOST_PORT'))
    except ValueError as exc:
        raise ReleaseContractError('compose_environment_invalid_port') from exc
    if any(port < 1 or port > 65535 for port in (ingress_port, mcp_port)) or ingress_port == mcp_port:
        raise ReleaseContractError('compose_environment_invalid_port')
    secrets = _compose_environment(root / INSTANCE_SECRET_FILENAME)
    if set(secrets) != set(INSTANCE_SECRET_KEYS):
        raise ReleaseContractError('instance_secret_environment_invalid')
    mcp_token = str(secrets.get('ALYX_MCP_TOKEN') or '').strip()
    if len(mcp_token) < 24:
        raise ReleaseContractError('instance_secret_mcp_token_too_short')
    if not str(secrets.get('ALYX_SNOWLUMA_WEBHOOK_TOKEN') or '').strip():
        raise ReleaseContractError('instance_secret_snowluma_webhook_token_missing')
    if not str(secrets.get('ALYX_SNOWLUMA_API_TOKEN') or '').strip():
        raise ReleaseContractError('instance_secret_snowluma_api_token_missing')
    expected_paths = {
        'ALYX_RUNTIME_ROOT_HOST': root / 'runtime',
        'ALYX_OPENCLAW_CONFIG_ROOT_HOST': root / 'openclaw',
        'ALYX_STATE_ROOT_HOST': root / 'state',
        'ALYX_HOT_STATE_ROOT_HOST': root / 'hot',
        'ALYX_SERVICE_LOG_ROOT_HOST': root / 'logs' / 'service',
        'ALYX_AUDIT_ROOT_HOST': root / 'logs' / 'audit',
        'ALYX_MEDIA_ROOT_HOST': root / 'media',
        'ALYX_ARTIFACT_ROOT_HOST': root / 'artifacts',
        'ALYX_WINDOWS_RUNTIME_ROOT_HOST': root / 'host-runtime' / image_tag,
        'ALYX_RUNNER_REQUEST_ROOT_HOST': root / 'host-runner' / 'requests',
    }
    for key, expected in expected_paths.items():
        configured = Path(_require_real_environment_value(values, key)).expanduser().resolve()
        if configured != expected.resolve():
            raise ReleaseContractError(f'compose_environment_cross_instance_path:{key}')
        if not configured.is_dir():
            raise ReleaseContractError(f'compose_environment_mount_missing:{key}')
    runtime = root / 'runtime'
    inbound_config_filename = _inbound_config_filename(inbound_id)
    for name in (RUNTIME_CONFIG_FILENAME, BRIDGE_CONFIG_FILENAME, inbound_config_filename, PLUGIN_CONFIG_FILENAME):
        if not (runtime / name).is_file():
            raise ReleaseContractError(f'runtime_artifact_missing:{name}')
    try:
        runtime_config = yaml.safe_load((runtime / RUNTIME_CONFIG_FILENAME).read_text(encoding='utf-8'))
        bridge = yaml.safe_load((runtime / BRIDGE_CONFIG_FILENAME).read_text(encoding='utf-8'))
        inbound_config = yaml.safe_load((runtime / inbound_config_filename).read_text(encoding='utf-8'))
        plugins = yaml.safe_load((runtime / PLUGIN_CONFIG_FILENAME).read_text(encoding='utf-8'))
    except (OSError, yaml.YAMLError) as exc:
        raise ReleaseContractError('runtime_configuration_invalid') from exc
    if not isinstance(runtime_config, dict) or not isinstance(bridge, dict) or not isinstance(inbound_config, dict) or not isinstance(plugins, dict):
        raise ReleaseContractError('runtime_configuration_invalid')
    acl = _mapping(runtime_config.get('acl'))
    agent_runtime = _mapping(runtime_config.get('agent_runtime'))
    active_agent_id = str(agent_runtime.get('active_agent_id') or '').strip().lower()
    if not _INSTANCE_NAME_RE.fullmatch(active_agent_id):
        raise ReleaseContractError('runtime_agent_identity_invalid')
    if active_agent_id != instance:
        raise ReleaseContractError('runtime_agent_identity_mismatch')
    model_backend = _mapping(runtime_config.get('model_backend'))
    if str(model_backend.get('mode') or '').strip().lower() != 'air_mcp':
        raise ReleaseContractError('runtime_model_backend_not_air_mcp')
    retired_backend_keys = {
        'persistent_backend', 'qqma_session_mirror', 'openclaw_fallback', 'direct_model',
    }
    if retired_backend_keys.intersection(runtime_config):
        raise ReleaseContractError('runtime_retired_backend_configuration')
    external_dependencies = runtime_config.get('external_dependencies', {})
    if not isinstance(external_dependencies, dict) or any(str(key).strip().lower() != active_agent_id for key in external_dependencies):
        raise ReleaseContractError('runtime_cross_instance_dependency')
    trigger = _mapping(bridge.get('trigger'))
    if not isinstance(acl.get('allowed_groups'), list) or not acl['allowed_groups']:
        raise ReleaseContractError('runtime_acl_incomplete')
    bridge_self_id = str(trigger.get('self_id') or '').strip()
    if not bridge_self_id:
        raise ReleaseContractError('runtime_bridge_incomplete')
    if inbound_id == 'snowluma':
        adapter = _mapping(inbound_config.get('snowluma'))
        auth = _mapping(adapter.get('auth'))
        accounts = _mapping(adapter.get('accounts'))
        account = _mapping(accounts.get('default'))
        mapping = _mapping(adapter.get('mapping'))
        if (
            auth.get('enabled') is not True
            or not str(auth.get('header_name') or '').strip()
            or not str(account.get('self_id') or '').strip().isdigit()
            or not str(adapter.get('onebot_base') or '').strip().startswith(('http://', 'https://'))
            or not str(mapping.get('private_scene_route') or '').strip()
            or not str(mapping.get('group_scene_route') or '').strip()
        ):
            raise ReleaseContractError('runtime_snowluma_incomplete')
        if bridge_self_id != str(account.get('self_id') or '').strip():
            raise ReleaseContractError('runtime_snowluma_identity_mismatch')
    elif inbound_id == 'napcat':
        adapter = _mapping(inbound_config.get('napcat'))
        auth = _mapping(adapter.get('auth'))
        self_id = str(adapter.get('self_id') or '').strip()
        if (
            not self_id.isdigit()
            or not str(adapter.get('onebot_base') or '').strip().startswith(('http://', 'https://'))
            or not str(adapter.get('access_token') or '').strip()
            or auth.get('enabled') is not True
            or not str(auth.get('header_name') or '').strip()
            or not str(auth.get('token') or '').strip()
        ):
            raise ReleaseContractError('runtime_napcat_incomplete')
        if bridge_self_id != self_id:
            raise ReleaseContractError('runtime_napcat_identity_mismatch')
    else:
        raise ReleaseContractError(f'inbound_configuration_unsupported:{inbound_id}')
    if not isinstance(plugins.get('plugins'), list) or not plugins['plugins']:
        raise ReleaseContractError('runtime_plugins_incomplete')
    openclaw_path = root / 'openclaw' / 'openclaw.json'
    if not openclaw_path.is_file():
        raise ReleaseContractError('openclaw_configuration_missing')
    try:
        openclaw = json.loads(openclaw_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReleaseContractError('openclaw_configuration_invalid') from exc
    if not isinstance(openclaw, dict) or not openclaw:
        raise ReleaseContractError('openclaw_configuration_invalid')
    return root, values


def deploy_instance(
    capabilities: dict[str, Any], *, inbound_id: str, llm_id: str, instance_root: Path,
    command_runner: Callable[[list[str]], Any] | None = None,
) -> dict[str, Any]:
    """Validate and start one fully configured AIR instance via Compose.

    This intentionally never provisions providers, prints environment content,
    or stops an existing deployment.  Tests inject ``command_runner``.
    """
    root, values = _validated_deploy_instance(
        capabilities, inbound_id=inbound_id, llm_id=llm_id, instance_root=instance_root,
    )
    compose = [
        'docker', 'compose',
        '--env-file', str(root / 'compose.env'),
        '--env-file', str(root / INSTANCE_SECRET_FILENAME),
        '-f', str(BUNDLE_ROOT.parents[1] / 'compose.yaml'),
    ]
    def run(argv: list[str]) -> Any:
        if command_runner is not None:
            return command_runner(argv)
        return subprocess.run(argv, check=False, capture_output=True, text=True)
    completed: list[str] = []
    secret_preflight = [
        sys.executable,
        str(BUNDLE_ROOT.parents[1] / 'scripts' / 'air_instance_secrets.py'),
        'preflight', '--instance-root', str(root), '--instance-env', str(root / 'compose.env'),
    ]
    for phase, argv in (
        ('preflight', secret_preflight),
        ('config', [*compose, 'config']),
        ('up', [*compose, 'up', '-d', '--build']),
        ('ps', [*compose, 'ps']),
    ):
        error_prefix = 'instance_secret_preflight' if phase == 'preflight' else f'compose_{phase}'
        try:
            result = run(argv)
        except OSError as exc:
            raise ReleaseDeploymentError(f'{error_prefix}_execution_failed:{exc.__class__.__name__}') from exc
        if int(getattr(result, 'returncode', 0)) != 0:
            raise ReleaseDeploymentError(f'{error_prefix}_failed')
        completed.append(phase)
    return {
        'compose_started': True,
        'selection': {'inbound': inbound_id, 'llm': llm_id},
        'instance_name': values['ALYX_INSTANCE'],
        'instance_root': str(root),
        'compose_phases': completed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description='Render an AIR plan or validate and start one completed external instance.')
    parser.add_argument('--inbound', required=True)
    parser.add_argument('--llm', required=True)
    parser.add_argument('--mode', choices=sorted(_PLAN_MODES), default='plan')
    parser.add_argument('--persona-path')
    parser.add_argument('--output-root', type=Path)
    parser.add_argument('--provision-instance-root', type=Path)
    parser.add_argument('--apply-instance-root', type=Path)
    parser.add_argument('--instance-name')
    parser.add_argument('--ingress-port', type=int)
    parser.add_argument('--mcp-port', type=int)
    args = parser.parse_args()
    try:
        capabilities = load_capabilities()
        if args.provision_instance_root is not None and args.apply_instance_root is not None:
            raise ReleaseContractError('provision_and_apply_are_mutually_exclusive')
        if args.apply_instance_root is not None:
            receipt = deploy_instance(capabilities, inbound_id=str(args.inbound), llm_id=str(args.llm), instance_root=args.apply_instance_root)
            print(json.dumps({'ok': True, **receipt}, ensure_ascii=False))
            return 0
        if args.provision_instance_root is not None:
            if not args.instance_name or args.ingress_port is None or args.mcp_port is None:
                raise ReleaseContractError('instance_name_and_two_ports_required')
            receipt = provision_instance(
                capabilities, inbound_id=str(args.inbound), llm_id=str(args.llm),
                instance_name=str(args.instance_name), instance_root=args.provision_instance_root,
                ingress_port=int(args.ingress_port), mcp_port=int(args.mcp_port),
            )
            print(json.dumps({'ok': True, **receipt}, ensure_ascii=False))
            return 0
        if args.output_root is None:
            raise ReleaseContractError('output_root_required')
        plan = build_release_plan(
            capabilities,
            inbound_id=str(args.inbound),
            llm_id=str(args.llm),
            mode=str(args.mode),
            persona_path=args.persona_path,
        )
        outputs = render_release_plan(plan, args.output_root)
    except ReleaseContractError as exc:
        parser.error(str(exc))
    print(json.dumps({'ok': True, 'dry_run': True, 'outputs': {name: str(path) for name, path in outputs.items()}}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
