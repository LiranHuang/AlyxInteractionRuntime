#!/usr/bin/env python3
from __future__ import annotations

import sys
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TEST_ENV = tempfile.TemporaryDirectory(prefix='persona-output-contract-')
_RUNTIME_ROOT = Path(_TEST_ENV.name)
(_RUNTIME_ROOT / 'alyx-runtime.runtime-config.yaml').write_text(
    'safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n',
    encoding='utf-8',
)
(_RUNTIME_ROOT / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: ""}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'snowluma.yaml').write_text('snowluma: {}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'plugins.yaml').write_text(
    (ROOT / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml').read_text(encoding='utf-8'),
    encoding='utf-8',
)
(_RUNTIME_ROOT / 'openclaw.json').write_text('{}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'openclaw').write_text('', encoding='utf-8')
os.environ.update({
    'ALYX_RUNTIME_ROOT': str(_RUNTIME_ROOT),
    'OPENCLAW_CONFIG_PATH': str(_RUNTIME_ROOT / 'openclaw.json'),
    'OPENCLAW_BIN': str(_RUNTIME_ROOT / 'openclaw'),
})

from alyx_plugin_runtime import PluginHost, load_plugin_manifests
from alyx_plugin_sdk import PluginContext, PluginServices
from alyx_interaction_runtime.app.air_model_request import MODEL_RESPONSE_CONTRACT, model_response_contract, validate_model_response
from plugins.persona_progression import plugin as persona_module


class _Profile:
    @staticmethod
    def apply_affinity_delta(**_kwargs):
        return {
            'updated': True,
            'delta': 2,
            'trust_delta': -1,
            'chapter_progress_delta': 3,
            'chapter_unlocked': False,
        }


def _output_context(reply: str, metadata: dict | None = None) -> PluginContext:
    return PluginContext.from_legacy('', {
        '_alyx_internal_operation': persona_module.QQMA_OUTPUT_AFFINITY_OPERATION,
        '_alyx_internal_payload': {
            'state': {
                'reply': reply,
                'metadata': metadata or {
                    'user_id': 'u-1',
                    'affinity': {
                        'delta': 2,
                        'delta_trust': -1,
                        'chapter_progress_delta': 3,
                        'confidence': 0.9,
                    },
                },
                'audit_events': [],
                'media': [],
                'delivery_effects': [],
            },
            'context': {'actor_user_id': 'u-1', 'group_id': 'g-1', 'message_id': 'm-1'},
        },
    })


def test_manifest_contract_validates_and_persona_consumes_affinity() -> None:
    host = PluginHost(
        manifests=load_plugin_manifests(ROOT / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml'),
        services=PluginServices(),
    )
    fields = host.qqma_model_output_fields()
    contract = model_response_contract(fields)
    assert contract['field_owners']['metadata.affinity'] == 'persona_progression'
    response = {
        'contract': MODEL_RESPONSE_CONTRACT,
        'reply': '收到喵',
        'safety': 'ok',
        'reason': '',
        'metadata': {
            'affinity': {
                'delta_affinity': 2,
                'delta_trust': -1,
                'event_type': 'relationship_positive',
                'scene_id': 'test_scene',
                'branch_flag': 'accepted',
                'chapter_progress_delta': 3,
                'confidence': 0.9,
                'reason_tag': 'test',
                'key_memory': '',
                'key_memories': [],
            },
        },
    }
    validate_model_response(response, contract)
    original_load = persona_module.load_user_profile
    original_context = persona_module.get_affinity_context
    try:
        persona_module.load_user_profile = lambda user_id: {'user_id': user_id}
        persona_module.get_affinity_context = lambda _profile: {'status': {
            'score_display': '64', 'stage': '熟悉', 'trust_score': 55, 'chapter_progress': 18,
        }}
        plugin = persona_module.PersonaProgressionPlugin(services=PluginServices(profile=_Profile()))
        decision = plugin.on_message(_output_context(response['reply'], response['metadata'])).payload['decision']
    finally:
        persona_module.load_user_profile = original_load
        persona_module.get_affinity_context = original_context
    assert decision['outcome'] == 'available'
    assert any(event['event_type'] == 'affinity_delta_received' for event in decision['state']['audit_events'])


def test_persona_output_stage_owns_visible_affinity_display() -> None:
    original_load = persona_module.load_user_profile
    original_context = persona_module.get_affinity_context
    try:
        persona_module.load_user_profile = lambda user_id: {'user_id': user_id}
        persona_module.get_affinity_context = lambda _profile: {'status': {
            'score_display': '64', 'stage': '熟悉', 'trust_score': 55, 'chapter_progress': 18,
        }}
        plugin = persona_module.PersonaProgressionPlugin(services=PluginServices(profile=_Profile()))
        decision = plugin.on_message(_output_context('收到喵(好感度: 12 | 普通)')).payload['decision']
    finally:
        persona_module.load_user_profile = original_load
        persona_module.get_affinity_context = original_context

    assert decision['outcome'] == 'available'
    state = decision['state']
    assert state['reply'] == '收到喵\n(好感度: 64 +2 | 熟悉)\n(信任度: 55 -1)\n(剧情进度: 18% +3%)'
    assert any(event['event_type'] == 'persona_affinity_display_applied' for event in state['audit_events'])


def test_generic_outbound_keeps_no_affinity_business_policy() -> None:
    source = (ROOT / 'alyx_interaction_runtime/app/outbound_service.py').read_text(encoding='utf-8')
    for retired_owner in (
        'AFFINITY_' + 'DISPLAY_RE', '_append_' + 'affinity_display', '_affinity_' + 'display_for_reply',
        '_strip_' + 'affinity_display', 'suppress_' + 'affinity_display', 'affinity_' + 'change',
        'load_user_profile(', 'get_affinity_context(',
    ):
        assert retired_owner not in source


if __name__ == '__main__':
    test_manifest_contract_validates_and_persona_consumes_affinity()
    test_persona_output_stage_owns_visible_affinity_display()
    test_generic_outbound_keeps_no_affinity_business_policy()
    print('OK: persona output owns visible affinity display')
