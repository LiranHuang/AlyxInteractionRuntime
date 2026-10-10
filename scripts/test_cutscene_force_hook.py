#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.app import router


class FakeWAI:
    def __init__(self) -> None:
        self.requests: list[dict] = []

    def generate(self, request: dict) -> dict:
        self.requests.append(dict(request))
        return {'ok': True, 'contract': request['contract'], 'prompt_id': 'cutscene-1', 'media_path': '/tmp/cutscene-test.png'}


def main() -> None:
    fake = FakeWAI()
    old_service = router._plugin_service
    old_profile = router.load_user_profile
    old_affinity = router.get_affinity_context
    try:
        router._plugin_service = lambda name: fake if name == 'comfyui_wai' else None
        router.load_user_profile = lambda _user_id: {}
        router.get_affinity_context = lambda _profile: {'storyline': {}}
        events: list[dict] = []
        media = router._try_force_cutscene_media(
            target_user_id='u-cutscene',
            affinity_meta={'event_type': 'relationship_positive', 'scene_id': 'cat_toy_teaser_wand'},
            apply_ret={
                'updated': True,
                'chapter_progress': 28,
                'chapter_unlocked': True,
                'scene_id': 'cat_toy_teaser_wand',
                'chapter_unlock_event': {'field': 'chapter_1_to_2_unlock', 'evidence': 'verified interaction'},
            },
            group_id='g1',
            message_id='m1',
            audit_events=events,
        )
        assert media == '/tmp/cutscene-test.png'
        assert len(fake.requests) == 1
        request = fake.requests[0]
        assert request['contract'] == 'qqma_cutscene'
        assert request['profile'] == 'alyx_sfw'
        assert request['output_dir'] == str(router.CUTSCENE_OUTPUT_DIR)
        assert request['filename_prefix'] == 'alyx_chapter_cutscene'
        assert request['timeout_seconds'] == 240
        assert 'Chapter unlock: yes' in request['prompt']
        started = next(event for event in events if event.get('event_type') == 'cutscene_generation_started')
        assert started['payload']['route'] == 'comfyui_wai_plugin'
        assert any(event.get('event_type') == 'cutscene_generation_succeeded' for event in events)
        print('OK: cutscene uses the sole comfyui_wai plugin service')
    finally:
        router._plugin_service = old_service
        router.load_user_profile = old_profile
        router.get_affinity_context = old_affinity


if __name__ == '__main__':
    main()
