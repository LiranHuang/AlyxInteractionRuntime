#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.persona_progression import plugin as persona_progression
from qqa_plugin_sdk import PluginContext, PluginServices
from qq_agent_service.app import router


class FakeWAI:
    def __init__(self) -> None:
        self.requests: list[dict] = []

    def generate(self, request: dict) -> dict:
        self.requests.append(dict(request))
        return {'ok': True, 'contract': request['contract'], 'prompt_id': 'cutscene-1', 'media_path': '/tmp/cutscene-test.png'}


class FakeProfile:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def cutscene_story_context(self, **kwargs) -> dict:
        self.calls.append(dict(kwargs))
        return {'storyline': {}, 'chapter_progress': 0}


def _context(payload: dict) -> PluginContext:
    return PluginContext.from_legacy('', {
        '_qqa_internal_operation': persona_progression.QQMA_CUTSCENE_OPERATION,
        '_qqa_internal_payload': payload,
    })


def main() -> None:
    fake = FakeWAI()
    profile = FakeProfile()
    audit_events: list[dict] = []
    plugin = persona_progression.PersonaProgressionPlugin(services=PluginServices(
        profile=profile,
        service_lookup=lambda name: fake if name == 'comfyui_wai' else None,
        logger=lambda event_type, payload: audit_events.append({'event_type': event_type, 'payload': payload}),
    ))
    original_decision = router._request_plugin_decision
    try:
        decision = plugin.on_message(_context({
            'user_id': 'u-cutscene', 'group_id': 'g1', 'message_id': 'm1',
            'effective_affinity': {'event_type': 'relationship_positive', 'scene_id': 'cat_toy_teaser_wand'},
            'affinity_result': {
                'updated': True, 'chapter_progress': 28, 'chapter_unlocked': True,
                'scene_id': 'cat_toy_teaser_wand',
                'chapter_unlock_event': {'field': 'chapter_1_to_2_unlock', 'evidence': 'verified interaction'},
            },
        })).payload['decision']
        assert decision == {'outcome': 'generated', 'result': {
            'media_path': '/tmp/cutscene-test.png', 'scene_id': 'cat_toy_teaser_wand',
            'chapter_progress': 28, 'chapter_unlocked': True,
        }}
        assert len(fake.requests) == 1
        request = fake.requests[0]
        assert request['contract'] == 'qqma_cutscene'
        assert request['profile'] == 'alyx_sfw'
        assert request['output_dir'] == str(persona_progression.CUTSCENE_OUTPUT_DIR)
        assert request['filename_prefix'] == 'alyx_chapter_cutscene'
        assert request['timeout_seconds'] == 240
        assert 'Chapter unlock: yes' in request['prompt']
        assert any(event['event_type'] == 'cutscene_generation_started' for event in audit_events)
        assert any(event['event_type'] == 'cutscene_generation_succeeded' for event in audit_events)
        assert profile.calls == [{'user_id': 'u-cutscene'}]

        router._request_plugin_decision = lambda *_args, **_kwargs: decision
        assert router._persona_generated_media_path(
            user_id='u-cutscene', group_id='g1', message_id='m1',
            effective_affinity={'event_type': 'relationship_positive'}, affinity_result={'updated': True},
        ) == '/tmp/cutscene-test.png'
        for malformed in (None, {}, {'outcome': 'generated', 'result': {}}, {'outcome': 'pass'}):
            router._request_plugin_decision = lambda *_args, malformed=malformed, **_kwargs: malformed
            assert router._persona_generated_media_path(
                user_id='u-cutscene', group_id='g1', message_id='m2',
                effective_affinity={'event_type': 'relationship_positive'}, affinity_result={'updated': True},
            ) == ''
        source = Path(router.__file__).read_text(encoding='utf-8')
        for retired in ('from qq_agent_service.app.user_profile_service import', '_chapter_by_progress', '_try_force_cutscene_media', 'CUTSCENE_OUTPUT_DIR', 'comfyui_wai.generate.v1'):
            assert retired not in source, f'router retained persona cutscene policy: {retired}'
        persona_source = Path(persona_progression.__file__).read_text(encoding='utf-8')
        cutscene_method = persona_source[persona_source.index('    def _generate_qqma_cutscene'):persona_source.index('    def _qqma_identity_augmentation')]
        assert 'self.services.profile_service().cutscene_story_context' in cutscene_method
        assert 'load_user_profile(' not in cutscene_method
        assert 'get_affinity_context(' not in cutscene_method
        print('OK: persona plugin owns cutscene policy and router maps only strict media receipts')
    finally:
        router._request_plugin_decision = original_decision


if __name__ == '__main__':
    main()
