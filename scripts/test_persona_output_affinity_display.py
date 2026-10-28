#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qqa_plugin_sdk import PluginContext, PluginServices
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


def _output_context(reply: str) -> PluginContext:
    return PluginContext.from_legacy('', {
        '_qqa_internal_operation': persona_module.QQMA_OUTPUT_AFFINITY_OPERATION,
        '_qqa_internal_payload': {
            'state': {
                'reply': reply,
                'metadata': {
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
    source = (ROOT / 'qq_agent_service/app/outbound_service.py').read_text(encoding='utf-8')
    for retired_owner in (
        'AFFINITY_' + 'DISPLAY_RE', '_append_' + 'affinity_display', '_affinity_' + 'display_for_reply',
        '_strip_' + 'affinity_display', 'suppress_' + 'affinity_display', 'affinity_' + 'change',
        'load_user_profile(', 'get_affinity_context(',
    ):
        assert retired_owner not in source


if __name__ == '__main__':
    test_persona_output_stage_owns_visible_affinity_display()
    test_generic_outbound_keeps_no_affinity_business_policy()
    print('OK: persona output owns visible affinity display')
