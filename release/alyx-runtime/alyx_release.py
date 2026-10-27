#!/usr/bin/env python3
"""Render a secret-free, dry-run-only Alyx Runtime release plan.

This planner owns the public capability matrix.  It intentionally does not
install dependencies, contact providers, write service units, or manage a
running QQAgent deployment.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from pathlib import PurePosixPath
import re
import shutil
from typing import Any

import yaml


BUNDLE_ROOT = Path(__file__).resolve().parent
CAPABILITIES_PATH = BUNDLE_ROOT / 'capabilities.yaml'
ENVIRONMENT_TEMPLATE_PATH = BUNDLE_ROOT / 'templates' / 'alyx-runtime.env.template'
RUNTIME_CONFIG_TEMPLATE_PATH = BUNDLE_ROOT / 'templates' / 'alyx-runtime.runtime-config.yaml.template'
BRIDGE_CONFIG_TEMPLATE_PATH = BUNDLE_ROOT / 'templates' / 'alyx-runtime.bridge.yaml.template'
SNOWLUMA_CONFIG_TEMPLATE_PATH = BUNDLE_ROOT / 'templates' / 'snowluma.yaml.template'
PLUGIN_CONFIG_TEMPLATE_PATH = BUNDLE_ROOT / 'templates' / 'plugins.yaml.template'
PLAN_FILENAME = 'alyx-runtime-release-plan.json'
ENVIRONMENT_FILENAME = 'alyx-runtime.env'
RUNTIME_CONFIG_FILENAME = 'alyx-runtime.runtime-config.yaml'
BRIDGE_CONFIG_FILENAME = 'alyx-runtime.bridge.yaml'
SNOWLUMA_CONFIG_FILENAME = 'snowluma.yaml'
PLUGIN_CONFIG_FILENAME = 'plugins.yaml'
_MATURITY_VALUES = {'implemented', 'planned', 'experimental'}
_PERSONA_MODE_VALUES = {'native_persona', 'generic_persona_injection_required'}
_PLAN_MODES = {'plan', 'deploy'}
_PERSONA_PATH_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/-]*$')
_INSTANCE_NAME_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,62}$')


class ReleaseContractError(ValueError):
    """The requested release plan is absent from the canonical capability contract."""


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
    return {
        'schema_version': 1,
        'product': capabilities['product']['name'],
        'mode': mode,
        'dry_run': True,
        'selection': {'inbound': inbound_id, 'llm': llm_id},
        'maturity': {'inbound': inbound['maturity'], 'llm': llm['maturity']},
        'production_deployable': deployable,
        'persona': persona,
        'external_runtime_root': {
            'artifacts': [RUNTIME_CONFIG_FILENAME, BRIDGE_CONFIG_FILENAME, SNOWLUMA_CONFIG_FILENAME, PLUGIN_CONFIG_FILENAME],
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
    target = output_root.resolve()
    target.mkdir(parents=True, exist_ok=True)
    plan_path = target / PLAN_FILENAME
    environment_path = target / ENVIRONMENT_FILENAME
    runtime_config_path = target / RUNTIME_CONFIG_FILENAME
    bridge_config_path = target / BRIDGE_CONFIG_FILENAME
    snowluma_config_path = target / SNOWLUMA_CONFIG_FILENAME
    plugin_config_path = target / PLUGIN_CONFIG_FILENAME
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    environment_path.write_text(_render_environment(plan), encoding='utf-8')
    runtime_config_path.write_text(RUNTIME_CONFIG_TEMPLATE_PATH.read_text(encoding='utf-8'), encoding='utf-8')
    bridge_config_path.write_text(BRIDGE_CONFIG_TEMPLATE_PATH.read_text(encoding='utf-8'), encoding='utf-8')
    snowluma_config_path.write_text(SNOWLUMA_CONFIG_TEMPLATE_PATH.read_text(encoding='utf-8'), encoding='utf-8')
    plugin_config_path.write_text(PLUGIN_CONFIG_TEMPLATE_PATH.read_text(encoding='utf-8'), encoding='utf-8')
    return {
        'plan': plan_path,
        'environment': environment_path,
        'runtime_config': runtime_config_path,
        'bridge_config': bridge_config_path,
        'snowluma_config': snowluma_config_path,
        'plugin_config': plugin_config_path,
    }


def provision_instance(
    capabilities: dict[str, Any], *, inbound_id: str, llm_id: str,
    instance_name: str, instance_root: Path, qqa_port: int,
) -> dict[str, Any]:
    """Create an external, operator-completed AIR instance skeleton only."""
    if inbound_id != 'snowluma' or llm_id != 'openclaw':
        raise ReleaseContractError('selection_not_production_deployable')
    plan = build_release_plan(capabilities, inbound_id=inbound_id, llm_id=llm_id, mode='deploy')
    if not _INSTANCE_NAME_RE.fullmatch(instance_name):
        raise ReleaseContractError('invalid_instance_name')
    if not 1 <= int(qqa_port) <= 65535:
        raise ReleaseContractError('invalid_qqa_port')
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
        rendered = render_release_plan(plan, runtime_root)
        environment = '\n'.join((
            f'ALYX_INSTANCE={instance_name}',
            f'ALYX_QQA_PORT={int(qqa_port)}',
            f'ALYX_RUNTIME_ROOT_HOST={runtime_root}',
            f'ALYX_OPENCLAW_CONFIG_HOST={target / "openclaw"}',
            'QQAGENT_GATEWAY_URL=replace-with-instance-gateway-url',
            'OPENCLAW_GATEWAY_TOKEN=replace-with-secret-store-value',
            'QQAGENT_WORKER_SESSION_KEY=replace-with-instance-session-key',
            'ALYX_IMAGE_TAG=local',
            'ALYX_OPENCLAW_VERSION=2026.10.5',
            '',
        ))
        env_path = target / 'compose.env'
        env_path.write_text(environment, encoding='utf-8')
        (target / 'NEXT_STEPS.txt').write_text(
            'This is provisioned external instance input, not a deployed service.\n'
            'Fill runtime/snowluma.yaml, runtime/alyx-runtime.runtime-config.yaml,\n'
            'runtime/plugins.yaml, openclaw/openclaw.json and compose.env outside Git.\n'
            'Then follow deploy/docker/README.md manually.\n', encoding='utf-8')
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


def main() -> int:
    parser = argparse.ArgumentParser(description='Render a secret-free Alyx Runtime release plan; no deployment is performed.')
    parser.add_argument('--inbound', required=True)
    parser.add_argument('--llm', required=True)
    parser.add_argument('--mode', choices=sorted(_PLAN_MODES), default='plan')
    parser.add_argument('--persona-path')
    parser.add_argument('--output-root', type=Path)
    parser.add_argument('--provision-instance-root', type=Path)
    parser.add_argument('--instance-name')
    parser.add_argument('--qqa-port', type=int)
    args = parser.parse_args()
    try:
        capabilities = load_capabilities()
        if args.provision_instance_root is not None:
            if not args.instance_name or args.qqa_port is None:
                raise ReleaseContractError('instance_name_and_qqa_port_required')
            receipt = provision_instance(
                capabilities, inbound_id=str(args.inbound), llm_id=str(args.llm),
                instance_name=str(args.instance_name), instance_root=args.provision_instance_root, qqa_port=int(args.qqa_port),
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
