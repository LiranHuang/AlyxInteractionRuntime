#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / 'alyx_interaction_runtime/config/plugins.yaml'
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
REQUIRED_SHARED_BODY_TOKENS = (
    'natural medium breasts',
    'proportional C-cup bust',
)
REQUIRED_NSFW_ANATOMY_TOKENS = (
    'anatomically correct adult body',
    'anatomically correct adult female external genital anatomy',
)
REQUIRED_NSFW_NEGATIVE_TOKENS = (
    'disembodied hand',
    'extra hand',
    'extra arm',
    'featureless crotch',
    'smooth crotch',
    'missing vulva',
    'censored genitals',
    'mosaic',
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


def test_alyx_profiles_share_the_canonical_body_proportions() -> None:
    profiles = _alyx_profiles()
    for name in PROFILE_NAMES:
        identity = str(profiles[name]['identity_prompt'])
        negative = str(profiles[name]['negative_prompt'])
        for token in REQUIRED_SHARED_BODY_TOKENS:
            assert token in identity, f'{name}: {token}'
        for token in ('flat chest', 'large breasts', 'oversized breasts', 'disproportionate breasts'):
            assert token in negative, f'{name}: {token}'


def test_nsfw_profile_preserves_adult_anatomy_without_leaking_to_sfw() -> None:
    profiles = _alyx_profiles()
    nsfw_suffix = str(profiles['alyx_nsfw']['positive_suffix'])
    sfw_suffix = str(profiles['alyx_sfw']['positive_suffix'])
    nsfw_negative = str(profiles['alyx_nsfw']['negative_prompt'])
    for token in REQUIRED_NSFW_ANATOMY_TOKENS:
        assert token in nsfw_suffix, token
        assert token not in sfw_suffix, token
    for token in REQUIRED_NSFW_NEGATIVE_TOKENS:
        assert token in nsfw_negative, token


if __name__ == '__main__':
    test_alyx_profiles_share_the_latter_reference_hairstyle()
    test_alyx_profiles_reject_former_and_drifted_hair_styles()
    test_alyx_profiles_share_the_canonical_body_proportions()
    test_nsfw_profile_preserves_adult_anatomy_without_leaking_to_sfw()
    print('OK: Alyx SFW/NSFW profiles use the canonical identity and NSFW anatomy contract')
