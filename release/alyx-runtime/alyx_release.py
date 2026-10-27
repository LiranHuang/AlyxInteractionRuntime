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


def main() -> int:
    parser = argparse.ArgumentParser(description='Render a secret-free Alyx Runtime release plan; no deployment is performed.')
    parser.add_argument('--inbound', required=True)
    parser.add_argument('--llm', required=True)
    parser.add_argument('--mode', choices=sorted(_PLAN_MODES), default='plan')
    parser.add_argument('--persona-path')
    parser.add_argument('--output-root', type=Path, required=True)
    args = parser.parse_args()
    try:
        plan = build_release_plan(
            load_capabilities(),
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
