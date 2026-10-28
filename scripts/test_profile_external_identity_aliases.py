#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from qq_agent_service.app import user_profile_service as profiles


def test_external_identity_aliases_are_generic_and_non_primary() -> None:
    with tempfile.TemporaryDirectory() as raw_root:
        root = Path(raw_root)
        original_root, original_log = profiles.PROFILE_ROOT, profiles.LOG_PATH
        try:
            profiles.PROFILE_ROOT = root / 'user_profile_v2'
            profiles.LOG_PATH = root / 'qqagent.log'
            profile = profiles.load_user_profile('1975618493')
            profile['display_name'] = 'Primary QQ Name'
            profiles.save_user_profile(profile)
            profiles.link_user_external_identity(
                '1975618493',
                provider='game_network',
                external_id='PLAYER-42',
                aliases=['Game Alias', 'Game Alias'],
                group_id='111840729',
            )
            updated = profiles.load_user_profile('1975618493')
            assert updated['display_name'] == 'Primary QQ Name'
            assert updated['external_ids']['game_network'][0]['aliases'] == ['Game Alias']
            resolved = profiles.resolve_user_id_by_exact_alias(group_id='111840729', alias='Game Alias')
            assert resolved and resolved['user_id'] == '1975618493'
            external = profiles.resolve_user_id_by_external_identity(
                provider='game_network', external_id='PLAYER-42',
            )
            assert external and external['user_id'] == '1975618493'
            profiles.set_user_external_identity(
                '1975618493', provider='game_network', external_id='PLAYER-43', aliases=['Replacement Alias'],
            )
            assert profiles.resolve_user_id_by_external_identity(provider='game_network', external_id='PLAYER-42') is None
            replacement = profiles.resolve_user_id_by_exact_alias(group_id='111840729', alias='Replacement Alias')
            assert replacement and replacement['user_id'] == '1975618493'
            profiles.unlink_user_external_identity('1975618493', provider='game_network')
            assert profiles.resolve_user_id_by_external_identity(provider='game_network', external_id='PLAYER-43') is None
            assert profiles.resolve_user_id_by_exact_alias(group_id='111840729', alias='Replacement Alias') is None
        finally:
            profiles.PROFILE_ROOT, profiles.LOG_PATH = original_root, original_log


if __name__ == '__main__':
    test_external_identity_aliases_are_generic_and_non_primary()
    print('OK: generic external identity aliases are isolated from primary display names')
