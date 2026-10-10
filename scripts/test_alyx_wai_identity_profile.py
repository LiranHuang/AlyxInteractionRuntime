#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / 'qq_agent_service/config/plugins.yaml'
PROFILE_NAMES = ('alyx_sfw', 'alyx_nsfw')
REQUIRED_HAIR_TOKENS = (
    'very pale white-silver short airy rounded bob hair',
    'cheek-to-chin length',
    'soft layered ends',
    'light tousled volume',
    'feathery piecey bangs',
    'delicate face-framing strands no longer than chin',
    'a few gentle outward flips',
    'uniform white-silver hair from roots to tips',
)
REJECTED_HAIR_TOKENS = (
    'short fluffy bob hair',
    'black hair',
    'dark hair tips',
    'black streaks',
    'two-tone hair',
    'long hair',
    'shoulder-length hair',
    'hime cut',
    'sleek blunt bob',
    'helmet hair',
    'flat hair',
    'perfectly straight blunt ends',
)


def _alyx_profiles() -> dict[str, dict]:
    document = yaml.safe_load(CONFIG.read_text(encoding='utf-8'))
    comfyui = next(item for item in document['plugins'] if item.get('name') == 'comfyui_wai')
    profiles = comfyui['config']['profiles']
    return {name: profiles[name] for name in PROFILE_NAMES}


def test_alyx_profiles_share_the_latter_reference_hairstyle() -> None:
    profiles = _alyx_profiles()
    prompts = [str(profiles[name]['identity_prompt']) for name in PROFILE_NAMES]
    assert prompts[0] == prompts[1], 'SFW and NSFW Alyx identity prompts must stay aligned'
    for token in REQUIRED_HAIR_TOKENS:
        assert all(token in prompt for prompt in prompts), token
    assert all('short fluffy bob hair' not in prompt for prompt in prompts)


def test_alyx_profiles_reject_former_and_drifted_hair_styles() -> None:
    profiles = _alyx_profiles()
    for name in PROFILE_NAMES:
        negative = str(profiles[name]['negative_prompt'])
        for token in REJECTED_HAIR_TOKENS[1:]:
            assert token in negative, f'{name}: {token}'


if __name__ == '__main__':
    test_alyx_profiles_share_the_latter_reference_hairstyle()
    test_alyx_profiles_reject_former_and_drifted_hair_styles()
    print('OK: Alyx SFW/NSFW profiles use the latter-reference hairstyle')
