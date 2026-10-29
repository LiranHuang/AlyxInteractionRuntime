from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass(slots=True)
class PluginManifest:
    name: str
    module: str
    display_name: str = ''
    factory: str = 'create_plugin'
    priority: int = 100
    enabled: bool = True
    config: dict[str, Any] = field(default_factory=dict)
    permissions: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)
    state_dir: str = ''
    # A plugin may opt into serving its own generated files through the neutral
    # AIR public-asset boundary. The host owns validation of this declaration.
    public_asset_roots: Any = None
    # Opt-in capability declaration consumed by the neutral QQMA prompt
    # collector.  It stays opaque at manifest parsing time so a malformed
    # contributor cannot prevent the rest of the runtime from starting; the
    # plugin host applies the closed collection contract when it enumerates
    # contributors.
    qqma_prompt_injection: Any = None
    # A plugin may opt into providing one bounded execution profile for a
    # model turn it owns. AIR interprets only transport-neutral fields (such
    # as a dedicated session lane or direct image input); task semantics and
    # prompt text remain exclusively plugin-owned.
    qqma_execution_profile: Any = None
    # Opt-in pre-render context contributor. The host validates this closed
    # declaration before target-loading the plugin for one QQMA turn.
    qqma_prompt_context_enrichment: Any = None
    # One plugin may provide a user-bound identity augmentation for a QQMA
    # turn.  This is deliberately separate from ordinary prompt context so a
    # plugin cannot claim core identity or Worker compatibility fields.
    qqma_identity_augmentation: Any = None
    # Ordered, target-only QQMA output stages.  Unlike prompt contributors,
    # these stages receive and return a narrow mutable output state so one
    # plugin's validated result may become the next stage's input.
    qqma_output_postprocessors: Any = None
    # Metadata consumed by this plugin from model-final events.
    qqma_event_metadata_keys: Any = None
    # JSON Schema fragments for model-produced metadata fields owned by this
    # plugin. AIR merges enabled, non-conflicting declarations into the one
    # response contract carried by each durable model task.
    qqma_model_output_schema: Any = None
    # Closed plugin-owned token namespaces rendered by the neutral outbound
    # presentation layer (for example, persona stickers).
    outbound_presentation_tokens: Any = None
    # One manifest-declared plugin may terminate a normalized inbound turn
    # before QQMA with a bounded, plugin-owned conversational reply.
    pre_qqma_terminal_command: Any = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'PluginManifest':
        display_name = ''
        if 'display_name' in data:
            raw_display_name = data['display_name']
            if not isinstance(raw_display_name, str):
                raise ValueError('display_name must be a string')
            display_name = raw_display_name.strip()
            if not display_name or any(ord(char) < 32 for char in display_name):
                raise ValueError('display_name is invalid')
        return cls(
            name=str(data.get('name') or '').strip(),
            display_name=display_name,
            module=str(data.get('module') or '').strip(),
            factory=str(data.get('factory') or 'create_plugin').strip(),
            priority=int(data.get('priority') or 100),
            enabled=bool(data.get('enabled', True)),
            config=dict(data.get('config') or {}),
            permissions=[str(item) for item in (data.get('permissions') or [])],
            depends_on=[str(item).strip() for item in (data.get('depends_on') or []) if str(item).strip()],
            state_dir=str(data.get('state_dir') or '').strip(),
            public_asset_roots=data.get('public_asset_roots'),
            qqma_prompt_injection=data.get('qqma_prompt_injection'),
            qqma_execution_profile=data.get('qqma_execution_profile'),
            qqma_prompt_context_enrichment=data.get('qqma_prompt_context_enrichment'),
            qqma_identity_augmentation=data.get('qqma_identity_augmentation'),
            qqma_output_postprocessors=data.get('qqma_output_postprocessors'),
            qqma_event_metadata_keys=data.get('qqma_event_metadata_keys'),
            qqma_model_output_schema=data.get('qqma_model_output_schema'),
            outbound_presentation_tokens=data.get('outbound_presentation_tokens'),
            pre_qqma_terminal_command=data.get('pre_qqma_terminal_command'),
        )

    @classmethod
    def from_yaml_file(cls, path: str | Path) -> 'PluginManifest':
        raw = yaml.safe_load(Path(path).read_text(encoding='utf-8')) or {}
        if not isinstance(raw, dict):
            raise ValueError(f'invalid plugin manifest: {path}')
        return cls.from_dict(raw)
