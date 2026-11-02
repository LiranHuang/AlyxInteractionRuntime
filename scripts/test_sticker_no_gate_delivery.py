#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
import tempfile
import types
from pathlib import Path

_TEST_RUNTIME = tempfile.TemporaryDirectory()
_TEST_OPENCLAW_CONFIG = Path(_TEST_RUNTIME.name) / 'openclaw.json'
_TEST_OPENCLAW_CONFIG.write_text('{}', encoding='utf-8')
_TEST_RUNTIME_ROOT = Path(_TEST_RUNTIME.name) / 'air-runtime'
_TEST_RUNTIME_ROOT.mkdir()
for _name in ('alyx-runtime.runtime-config.yaml', 'alyx-runtime.bridge.yaml', 'snowluma.yaml', 'plugins.yaml'):
    (_TEST_RUNTIME_ROOT / _name).write_text('{}\n', encoding='utf-8')
# Persona imports configuration helpers transitively.  This focused semantic
# test owns a minimal inert AIR root so it never depends on live service state.
os.environ['OPENCLAW_CONFIG_PATH'] = str(_TEST_OPENCLAW_CONFIG)
os.environ['ALYX_RUNTIME_ROOT'] = str(_TEST_RUNTIME_ROOT)
# The test exercises the outbound-token operation only; its unrelated profile
# history dependency is substituted before importing the full persona plugin.
_profile_module = types.ModuleType('plugins.persona_progression.profile_state')
_profile_module.CHAPTER_STORYLINE = []
_profile_module.load_user_profile = lambda *_args, **_kwargs: {}
sys.modules[_profile_module.__name__] = _profile_module

from alyx_plugin_sdk import PluginContext, PluginServices
from plugins.persona_progression.plugin import OUTBOUND_PRESENTATION_TOKEN_OPERATION, PersonaProgressionPlugin
from plugins.persona_progression import sticker_presentation

TOKEN = '[[sticker:alyx_bestfriend_osakaka_shy_bedroom]]'
STICKER_ROOT = Path(__file__).resolve().parents[1] / 'alyx_interaction_runtime' / 'assets' / 'stickers'


def _resolve(token: str, affinity_level: str = 'neutral') -> Path:
    sticker_id = token.replace('[[sticker:', '').replace(']]', '').replace('[sticker:', '').replace(']', '')
    relative = sticker_presentation.resolve_sticker_asset(sticker_id, affinity_level=affinity_level)
    assert relative
    path = (STICKER_ROOT / relative).resolve()
    assert path.exists() and path.is_file()
    return path


def test_private_sticker_semantics_are_persona_owned() -> None:
    path = _resolve(TOKEN, affinity_level='best_friend')
    assert path.name in {
        'alyx_uneasy_clutch_blush_01.jpg',
        'alyx_uneasy_clutch_blush_02.jpg',
        'alyx_uneasy_clutch_blush_03.jpg',
    }


def test_neutral_sticker_semantics_are_not_core_gated() -> None:
    path = _resolve(TOKEN, affinity_level='neutral')
    assert path.name in {
        'alyx_uneasy_clutch_blush_01.jpg',
        'alyx_uneasy_clutch_blush_02.jpg',
        'alyx_uneasy_clutch_blush_03.jpg',
    }


def test_persona_operation_owns_affinity_lookup_for_private_and_group_contexts() -> None:
    class Profile:
        def __init__(self) -> None:
            self.user_ids: list[str] = []

        def current_affinity_level(self, *, user_id: str) -> str:
            self.user_ids.append(user_id)
            return 'best_friend' if user_id == 'private-user' else 'neutral'

    profile = Profile()
    plugin = PersonaProgressionPlugin(services=PluginServices(profile=profile))
    for context, expected_user in (
        ({'user_id': 'private-user', 'is_group': False}, 'private-user'),
        ({'speaker_user_id': 'group-user', 'is_group': True}, 'group-user'),
    ):
        result = plugin.on_message(PluginContext(
            content='',
            extras={
                '_alyx_internal_operation': OUTBOUND_PRESENTATION_TOKEN_OPERATION,
                '_alyx_internal_payload': {
                    'namespace': 'sticker',
                    'token_id': 'alyx_bestfriend_osakaka_shy_bedroom',
                    'context': context,
                },
            },
        ))
        decision = result.payload.get('decision') if isinstance(result.payload, dict) else {}
        assert decision.get('outcome') == 'resolved'
        assert (STICKER_ROOT / decision['asset']['path']).is_file()
        assert profile.user_ids[-1] == expected_user


def test_live_cat_shy_alias_resolves_to_persona_asset() -> None:
    assert sticker_presentation.has_sticker_token('害羞喵 [sticker:cat_shy]')
    assert _resolve('[sticker:cat_shy]').exists()


def test_observed_legacy_sticker_tokens_resolve_to_persona_assets() -> None:
    observed = [
        'cat_smug', 'cat_smile', 'cat_peek', 'cat_ready', 'alyx_blush_shy_love',
        'alyx_shy_blush', 'alyx_heart_overflow', 'alyx_happy_tail', '害羞', '可爱', '笑哭',
    ]
    for sticker_id in observed:
        assert _resolve(f'[sticker:{sticker_id}]').exists(), sticker_id


if __name__ == '__main__':
    test_private_sticker_semantics_are_persona_owned()
    test_neutral_sticker_semantics_are_not_core_gated()
    test_persona_operation_owns_affinity_lookup_for_private_and_group_contexts()
    test_live_cat_shy_alias_resolves_to_persona_asset()
    test_observed_legacy_sticker_tokens_resolve_to_persona_assets()
    print('OK: persona-owned sticker semantics verified')
