#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys
import os
import types

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / 'alyx_interaction_runtime'))

def _install_moderation_stub() -> None:
    actions = types.ModuleType('plugins.moderation.actions')
    actions.apply_qqma_moderation_actions = lambda *args, **kwargs: []
    actions.normalize_moderation_actions = lambda value=None: []
    moderation = types.ModuleType('plugins.moderation')
    moderation.__path__ = []
    moderation.actions = actions
    moderation.apply_qqma_moderation_actions = actions.apply_qqma_moderation_actions
    moderation.normalize_moderation_actions = actions.normalize_moderation_actions
    sys.modules.setdefault('plugins.moderation', moderation)
    sys.modules.setdefault('plugins.moderation.actions', actions)


_install_moderation_stub()

from plugins.wotb import runtime as wotb_stats  # noqa: E402


class FakeClient:
    role_calls = 0
    period_calls = 0
    top_calls = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return None

    def fetch_player_profile(self, server, account_id):
        return {
            '_id': int(account_id),
            'nickname': 'FastUser',
            'region': server,
            'last_battle_time': 1728658886,
            'statistics': {'all': {'battles': 100}, 'special': {'winrate': 55.5, 'dpb': 1234}, 'wn8': 2000},
            'clan': {'id': 357, 'tag': 'HHC', 'name': 'HHC_中国铁血军团'},
        }

    def fetch_wg_account_profile(self, server, account_id):
        profile = self.fetch_player_profile(server, account_id)
        profile['source'] = 'wg/account/info'
        return profile

    def fetch_player_clan_info(self, profile):
        clan = profile['clan']
        return {'clan_id': clan['id'], 'clan_tag': clan['tag'], 'clan_name': clan['name']}

    def fetch_clan_member_role(self, server, clan_id_or_tag, account_id):
        FakeClient.role_calls += 1
        return {'ok': True, 'role': 'Private', 'role_raw': 'private', 'joined_at': 1, 'source': 'test'}

    def fetch_player_recent_activity(self, profile):
        return {'activity_status': '7 天内活跃'}

    def fetch_player_period_stats(self, account_id):
        FakeClient.period_calls += 1
        return {'30d': {'battles': 1}}

    def fetch_player_top_tanks(self, account_id, limit=3):
        FakeClient.top_calls += 1
        return [{'tank_name': 'T', 'battles': 1}]


class EmptyCoreClient(FakeClient):
    def fetch_player_profile(self, server, account_id):
        return {
            '_id': int(account_id),
            'nickname': 'EmptyCoreUser',
            'region': server,
            'statistics': {'all': {}, 'special': {}},
            'clan': {'id': 357, 'tag': 'HHC', 'name': 'HHC_中国铁血军团'},
        }


class WgAccountInfoWithoutClanClient(FakeClient):
    role_calls = 0

    def fetch_wg_account_profile(self, server, account_id):
        profile = super().fetch_wg_account_profile(server, account_id)
        profile['clan'] = {}
        return profile

    def fetch_player_clan_info(self, profile):
        return {'clan_id': None, 'clan_tag': None, 'clan_name': None}

    def fetch_clan_member_role(self, server, clan_id_or_tag, account_id):
        WgAccountInfoWithoutClanClient.role_calls += 1
        assert clan_id_or_tag is None
        return {
            'ok': True,
            'clan_id': 357,
            'clan_tag': 'HHC',
            'clan_name': 'HHC_中国铁血军团',
            'role': 'Private',
            'role_raw': 'private',
            'joined_at': 1,
            'source': 'wg/clans/accountinfo',
            'fetched_at': '2026-09-11T00:00:00+00:00',
        }


def main() -> None:
    original_client = wotb_stats.BlitzStarsClient
    original_snapshot = wotb_stats._binding_role_snapshot_for_account  # noqa: SLF001
    original_browser = wotb_stats._fetch_player_profile_with_browser  # noqa: SLF001
    original_frontend_quick = wotb_stats.fetch_frontend_last_battle_quick
    original_frontend_env = os.environ.get('WOTB_ENABLE_FRONTEND_QUERY')
    browser_calls = []

    def fake_browser(url, nickname, server):
        browser_calls.append((url, nickname, server))
        return {
            '_id': 123,
            'nickname': 'FastUser',
            'region': 'asia',
            'clan': {'tag': 'HHC2', 'name': 'Rendered Clan'},
            'statistics': {'all': {'battles': 100}, 'special': {'winrate': 55.5, 'dpb': 1234}, 'wn8': 2000},
        }

    try:
        wotb_stats.fetch_frontend_last_battle_quick = lambda **_kwargs: {'ok': False}  # noqa: SLF001
        wotb_stats.BlitzStarsClient = FakeClient
        wotb_stats._binding_role_snapshot_for_account = lambda _aid, _server=None: {  # noqa: SLF001
            'clan_tag': 'HHC',
            'clan_name': '',
            'role': 'Private',
            'role_raw': 'private',
            'joined_at': 1,
            'role_source': 'binding_snapshot',
            'role_error': '',
        }
        wotb_stats._fetch_player_profile_with_browser = fake_browser  # noqa: SLF001
        bundle = wotb_stats._api_build_profile('asia', 123, top_tank_limit=0)  # noqa: SLF001
        assert bundle['profile']['nickname'] == 'FastUser'
        assert bundle['clan_info']['clan_tag'] == 'HHC'
        assert bundle['clan_info']['clan_name'] == 'HHC_中国铁血军团'
        assert bundle['clan_info']['role'] == 'Private'
        assert bundle['clan_info']['role_source'] == 'test'
        assert bundle['period_stats'] == {'30d': None, '60d': None, '90d': None}
        assert bundle['top_tanks'] == []
        assert FakeClient.role_calls == 1
        assert FakeClient.period_calls == 0
        assert FakeClient.top_calls == 0

        formatted = wotb_stats._format_profile_reply({
            **bundle,
            '_profile_source': 'api_plus_browser_rendered_clan',
            '_realtime_profile_fetched': True,
        })
        assert '军团：\nHHC / HHC_中国铁血军团' in formatted
        assert '职位：成员 / Private' in formatted

        os.environ.pop('WOTB_ENABLE_FRONTEND_QUERY', None)
        browser_calls.clear()
        daily = wotb_stats._build_profile_bundle('asia', 'FastUser', 123, purpose=wotb_stats.WOTB_QUERY_PURPOSE_DAILY_FAST)  # noqa: SLF001
        assert daily['_query_purpose'] == wotb_stats.WOTB_QUERY_PURPOSE_DAILY_FAST
        assert daily['_profile_source'] == 'wg_account_info'
        assert daily['clan_info']['clan_tag'] == 'HHC'
        assert daily['clan_info']['clan_name'] == 'HHC_中国铁血军团'

        WgAccountInfoWithoutClanClient.role_calls = 0
        wotb_stats.BlitzStarsClient = WgAccountInfoWithoutClanClient
        daily_from_wg_clans = wotb_stats._build_profile_bundle('asia', 'FastUser', 789, purpose=wotb_stats.WOTB_QUERY_PURPOSE_DAILY_FAST)  # noqa: SLF001
        assert daily_from_wg_clans['_profile_source'] == 'wg_account_info'
        assert daily_from_wg_clans['clan_info']['clan_id'] == 357
        assert daily_from_wg_clans['clan_info']['clan_tag'] == 'HHC'
        assert daily_from_wg_clans['clan_info']['clan_name'] == 'HHC_中国铁血军团'
        assert daily_from_wg_clans['clan_info']['role'] == 'Private'
        assert daily_from_wg_clans['clan_info']['role_source'] == 'wg/clans/accountinfo'
        assert WgAccountInfoWithoutClanClient.role_calls == 1
        formatted_wg_clans = wotb_stats._format_profile_reply(daily_from_wg_clans)
        assert '军团：\nHHC / HHC_中国铁血军团' in formatted_wg_clans
        assert '职位：成员 / Private' in formatted_wg_clans

        wotb_stats.BlitzStarsClient = FakeClient
        no_change = wotb_stats._record_clan_change(  # noqa: SLF001
            {'scene': 'group', 'group_id': 'g', 'user_id': 'u'},
            {'clan': {'clan_tag': 'HHC', 'clan_name': 'HHC_中国铁血军团', 'role': 'Private', 'role_raw': 'private'}},
            daily['profile'],
            daily,
        )
        assert no_change.startswith('军团变动：无变化')
        assert browser_calls == []

        os.environ['WOTB_ENABLE_FRONTEND_QUERY'] = '1'
        wotb_stats.BlitzStarsClient = EmptyCoreClient
        recovered = wotb_stats._build_profile_bundle('asia', 'EmptyCoreUser', 456, purpose=wotb_stats.WOTB_QUERY_PURPOSE_DAILY_FAST)  # noqa: SLF001
        assert recovered['_query_purpose'] == wotb_stats.WOTB_QUERY_PURPOSE_DAILY_FAST
        assert recovered['_field_sources']['battles'] == 'frontend_dom'
        assert browser_calls == [('https://www.blitzstars.com/player/asia/EmptyCoreUser', 'EmptyCoreUser', 'asia')]

        os.environ.pop('WOTB_ENABLE_FRONTEND_QUERY', None)
        browser_calls.clear()
        wotb_stats.BlitzStarsClient = FakeClient
        review = wotb_stats._build_profile_bundle('asia', 'FastUser', 123, purpose=wotb_stats.WOTB_QUERY_PURPOSE_JOIN_REVIEW_AUTHORITATIVE)  # noqa: SLF001
        assert review['_query_purpose'] == wotb_stats.WOTB_QUERY_PURPOSE_JOIN_REVIEW_AUTHORITATIVE
        assert review['_profile_source'] == 'api_plus_browser_rendered_clan'
        assert review['clan_info']['clan_tag'] == 'HHC2'
        assert len(browser_calls) == 1
        print('ok')
    finally:
        wotb_stats.BlitzStarsClient = original_client
        wotb_stats._binding_role_snapshot_for_account = original_snapshot  # noqa: SLF001
        wotb_stats._fetch_player_profile_with_browser = original_browser  # noqa: SLF001
        wotb_stats.fetch_frontend_last_battle_quick = original_frontend_quick
        if original_frontend_env is None:
            os.environ.pop('WOTB_ENABLE_FRONTEND_QUERY', None)
        else:
            os.environ['WOTB_ENABLE_FRONTEND_QUERY'] = original_frontend_env


if __name__ == '__main__':
    main()
