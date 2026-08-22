#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace

from qq_agent_service.app import router
from qq_agent_service.app import user_profile_service as ups


def _seed_profile(uid: str) -> None:
    profile = ups._default_profile(uid)
    aff = ups._ensure_affinity(profile)
    aff['score'] = 72
    aff['affinity_score'] = 72
    aff['trust_score'] = 70
    aff['chapter_progress'] = 18
    aff['chapter'] = 1
    profile['affinity'] = aff
    ups.save_user_profile(profile)


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_root = ups.PROFILE_ROOT
        old_log = ups.LOG_PATH
        ups.PROFILE_ROOT = Path(td)
        ups.LOG_PATH = Path(td) / 'profile.log'
        try:
            _seed_profile('u-cutscene')
            old_run = router.subprocess.run

            def fake_run(cmd, capture_output, text, timeout):
                assert cmd[:5] == ['python3', str(router.WAI_GENERATE_IMAGE_SCRIPT), '--provider', 'comfyui', 'generate']
                assert '--model' in cmd and cmd[cmd.index('--model') + 1] == 'wai-illustrious-v17'
                assert 'filename_prefix=alyx_chapter_cutscene' in cmd
                return SimpleNamespace(returncode=0, stdout='ComfyUI prompt_id: abc\nSaved: /tmp/cutscene-test.png (123.4 KB)\n\nDone! 1 image(s) saved.\n', stderr='')

            router.subprocess.run = fake_run
            events = []
            media = router._try_force_cutscene_media(
                target_user_id='u-cutscene',
                affinity_meta={
                    'event_type': 'relationship_positive',
                    'scene_id': 'chapter_1_first_observe',
                    'chapter_progress': 18,
                },
                apply_ret={'updated': True, 'chapter_progress': 18},
                group_id='g1',
                message_id='m1',
                audit_events=events,
            )
            assert media == '/tmp/cutscene-test.png'
            assert any(e.get('event_type') == 'cutscene_generation_started' for e in events)
            assert any(e.get('event_type') == 'cutscene_generation_succeeded' for e in events)
            started = next(e for e in events if e.get('event_type') == 'cutscene_generation_started')
            assert started['payload']['route'] == 'wai-illustrious-v17'

            events_unlock = []
            media_unlock = router._try_force_cutscene_media(
                target_user_id='u-cutscene',
                affinity_meta={'event_type': 'relationship_positive', 'scene_id': 'cat_toy_teaser_wand'},
                apply_ret={
                    'updated': True,
                    'chapter_progress': 28,
                    'chapter_unlocked': True,
                    'scene_id': 'cat_toy_teaser_wand',
                    'chapter_unlock_event': {
                        'field': 'chapter_1_to_2_unlock',
                        'event_id': 'chapter_1_first_observe',
                        'interaction_type': 'specific_item',
                        'evidence': '真实消耗逗猫棒完成门槛互动',
                        'image_prompt': 'Alyx 和用户头像一起完成门槛互动',
                    },
                },
                group_id='g1',
                message_id='m-unlock',
                audit_events=events_unlock,
            )
            assert media_unlock == '/tmp/cutscene-test.png'
            unlock_started = next(e for e in events_unlock if e.get('event_type') == 'cutscene_generation_started')
            assert unlock_started['payload']['chapter_unlocked'] is True

            events2 = []
            media2 = router._try_force_cutscene_media(
                target_user_id='u-cutscene',
                affinity_meta={'event_type': 'relationship_positive', 'scene_id': 'cat_feed_dried_fish'},
                apply_ret={'updated': True, 'chapter_progress': 5},
                group_id='g1',
                message_id='m2',
                audit_events=events2,
            )
            assert media2 == ''
            assert not any(e.get('event_type', '').startswith('cutscene_generation_') for e in events2)

            print('OK: cutscene force hook verified')
        finally:
            router.subprocess.run = old_run
            ups.PROFILE_ROOT = old_root
            ups.LOG_PATH = old_log


if __name__ == '__main__':
    main()
