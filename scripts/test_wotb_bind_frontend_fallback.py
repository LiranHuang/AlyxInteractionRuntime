#!/usr/bin/env python3
from __future__ import annotations

from plugins.wotb import frontend_realtime as wotb_frontend_realtime
from qq_agent_service.app import wotb_binding
from qq_agent_service.app.wotb_blitzstars_client import BlitzStarsClient, BlitzStarsUnavailable
from plugins.wotb import runtime as wotb_stats


def test_search_player_by_nickname_uses_wg_account_list_when_blitzstars_search_empty() -> None:
    calls: list[tuple[str, str | None]] = []

    class FakeClient(BlitzStarsClient):
        @staticmethod
        def _load_public_app_ids() -> dict[str, str]:
            return {'asia': 'app-asia', 'eu': 'app-eu', 'com': 'app-com'}

        def post_json(self, path: str, payload: dict) -> object:
            calls.append(('post_json', payload.get('region')))
            raise BlitzStarsUnavailable('cloudflare')

        def get_json_url(self, url: str, *, expect_json: bool = True) -> object:
            calls.append(('get_json_url', 'asia' if 'api.wotblitz.asia' in url else 'other'))
            assert 'search=Design_Ation' in url
            return {
                'status': 'ok',
                'data': [{'nickname': 'Design_Ation', 'account_id': 3013814897}],
            }

    client = FakeClient()
    rows = client.search_player_by_nickname('Design_Ation', 'asia')
    assert rows == [{
        'account_id': 3013814897,
        'player_id': '3013814897',
        '_id': 3013814897,
        'nickname': 'Design_Ation',
        'server': 'asia',
        'region': 'asia',
        'statistics': {},
        'clan': {},
        'source': 'wg_account_list',
    }]
    assert calls == [('post_json', 'asia'), ('get_json_url', 'asia')]


def test_fetch_player_profile_uses_wg_account_info_when_blitzstars_profile_empty() -> None:
    calls: list[str] = []

    class FakeClient(BlitzStarsClient):
        def _resolve_candidate(self, server: str, player_id_or_nickname: int | str):
            from qq_agent_service.app.wotb_blitzstars_client import BlitzStarsCandidate
            return BlitzStarsCandidate(account_id=3013814897, nickname='Design_Ation', server='asia')

        def fetch_profile(self, account_id: int | str) -> dict:
            calls.append('blitzstars_profile')
            raise BlitzStarsUnavailable('cloudflare')

        @staticmethod
        def _load_public_app_ids() -> dict[str, str]:
            return {'asia': 'app-asia'}

        def get_json_url(self, url: str, *, expect_json: bool = True) -> object:
            calls.append('wg_account_info')
            assert 'account_id=3013814897' in url
            return {
                'status': 'ok',
                'data': {
                    '3013814897': {
                        'account_id': 3013814897,
                        'nickname': 'Design_Ation',
                        'last_battle_time': 1784188965,
                        'statistics': {'all': {'battles': 1305, 'wins': 950, 'damage_dealt': 3526012}},
                    },
                },
            }

    profile = FakeClient().fetch_player_profile('asia', 3013814897)
    assert profile['_id'] == 3013814897
    assert profile['nickname'] == 'Design_Ation'
    assert profile['region'] == 'asia'
    assert profile['source'] == 'wg/account/info'
    assert profile['statistics']['all']['battles'] == 1305
    assert round(profile['statistics']['special']['winrate'], 2) == 72.80
    assert calls == ['blitzstars_profile', 'wg_account_info']


def test_account_candidate_resolver_accepts_wg_account_list_fallback() -> None:
    original_resolve = wotb_stats.resolve_wotb_player
    original_fetch = wotb_stats.fetch_player_profile_frontend
    original_log = wotb_stats._log
    events: list[tuple[str, dict]] = []

    def fake_resolve(query, *args, **kwargs):
        assert query == 'Design_Ation'
        return {
            'selected': None,
            'candidates': [{
                'nickname': 'Design_Ation',
                'account_id': 3013814897,
                'region': 'asia',
                'source': 'wg_account_list',
            }],
        }

    try:
        wotb_stats.resolve_wotb_player = fake_resolve
        wotb_stats.fetch_player_profile_frontend = lambda **_kwargs: {'ok': False}
        wotb_stats._log = lambda event, payload=None: events.append((event, dict(payload or {})))
        candidates = wotb_stats.resolve_wotb_account_candidates(
            'Design_Ation',
            context='self_bind',
            preferred_region='asia',
            hydrate=False,
        )
    finally:
        wotb_stats.resolve_wotb_player = original_resolve
        wotb_stats.fetch_player_profile_frontend = original_fetch
        wotb_stats._log = original_log

    assert len(candidates) == 1
    assert candidates[0]['account_id'] == 3013814897
    assert candidates[0]['canonical_nickname'] == 'Design_Ation'
    assert candidates[0]['region'] == 'asia'
    assert candidates[0]['source'] == 'wg_account_list'
    assert not any(event == 'wotb_account_candidates_frontend_fallback_started' for event, _ in events)


def test_bind_auto_selects_raw_exact_candidate_instead_of_pending_list() -> None:
    original_env = dict(wotb_binding._ENV)
    original_finalize = wotb_binding._finalize_bind_candidate
    finalized: list[dict] = []
    pending: list[dict] = []

    exact = {
        'nickname': 'Design_Ation',
        'canonical_nickname': 'Design_Ation',
        'account_id': 3013814897,
        'region': 'asia',
        'server': 'asia',
        'raw_exact_match': True,
        'score': 1150.0,
    }
    fuzzy = {
        'nickname': 'Designation_N',
        'canonical_nickname': 'Designation_N',
        'account_id': 1,
        'region': 'asia',
        'server': 'asia',
        'raw_exact_match': False,
        'score': 159.0,
    }

    try:
        wotb_binding._finalize_bind_candidate = lambda context, user_id, chosen, **kwargs: finalized.append(chosen) or 'BOUND'
        wotb_binding.configure({
            '_load_pending_entry': lambda kind, context: (None, False),
            '_parse_server_and_name': wotb_stats._parse_server_and_name,
            'resolve_wotb_account_candidates': lambda *args, **kwargs: [exact, fuzzy],
            '_should_auto_select_stats_candidate': wotb_stats._should_auto_select_stats_candidate,
            '_store_pending_entry': lambda *args, **kwargs: pending.append({'args': args, 'kwargs': kwargs}),
        })
        reply = wotb_binding._bind_account({'user_id': 'u1', 'group_id': 'g1'}, 'Design_Ation')
    finally:
        wotb_binding._finalize_bind_candidate = original_finalize
        wotb_binding.configure(original_env)

    assert reply == 'BOUND'
    assert finalized == [exact]
    assert pending == []


def test_plain_bind_with_mention_routes_to_admin_bind_and_dedupes_nickname() -> None:
    original_resolve = wotb_stats.resolve_wotb_account_candidates
    original_finalize = wotb_stats._finalize_bind_candidate
    original_binding_finalize = wotb_stats.wotb_binding._finalize_bind_candidate
    original_is_leader = wotb_stats._is_leader_or_above
    calls: list[dict] = []
    finalized: list[tuple[str, dict]] = []
    candidate = {
        'nickname': 'Design_Ation',
        'canonical_nickname': 'Design_Ation',
        'account_id': 3013814897,
        'region': 'asia',
        'server': 'asia',
        'raw_exact_match': True,
        'score': 1150.0,
    }

    def fake_resolve(query: str, **kwargs):
        calls.append({'query': query, **kwargs})
        return [candidate]

    def fake_finalize(context, user_id, chosen, **kwargs):
        finalized.append((user_id, chosen))
        return 'BOUND_TARGET'

    try:
        wotb_stats.resolve_wotb_account_candidates = fake_resolve
        wotb_stats._finalize_bind_candidate = fake_finalize
        wotb_stats.wotb_binding._finalize_bind_candidate = fake_finalize
        wotb_stats._is_leader_or_above = lambda _uid: True
        wotb_stats.wotb_binding.configure(wotb_stats.__dict__)
        ctx = {
            'scene': 'group',
            'group_id': '111840729',
            'user_id': 'leader1',
            'self_id': '2267236706',
            'message_segments': [{'type': 'at', 'data': {'qq': 'target1', 'name': 'A团'}}],
        }
        reply = wotb_stats.try_handle('绑定 @A团 Design_Ation Design_Ation', ctx)
    finally:
        wotb_stats.resolve_wotb_account_candidates = original_resolve
        wotb_stats._finalize_bind_candidate = original_finalize
        wotb_stats.wotb_binding._finalize_bind_candidate = original_binding_finalize
        wotb_stats._is_leader_or_above = original_is_leader
        wotb_stats.wotb_binding.configure(wotb_stats.__dict__)

    assert reply == 'BOUND_TARGET'
    assert calls[0]['query'] == 'Design_Ation'
    assert calls[0]['target_user_id'] == 'target1'
    assert finalized == [('target1', candidate)]


def test_profile_bundle_prefers_live_clan_role_over_stale_binding_snapshot() -> None:
    original_client = wotb_stats.BlitzStarsClient
    original_cached_role = wotb_stats._binding_role_snapshot_for_account

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return None

        def fetch_player_profile(self, server, account_id):
            return {
                '_id': 2037083685,
                'nickname': 'Marcomok_EXP',
                'region': 'asia',
                'statistics': {'all': {'battles': 39989}, 'special': {'winrate': 60.489, 'dpb': 2126.25}, 'wn8': 2803},
                'clan': {'id': 76151, 'tag': 'ANARK', 'name': 'Anarchist Association'},
            }

        def fetch_player_clan_info(self, profile):
            clan = profile['clan']
            return {'clan_id': clan['id'], 'clan_tag': clan['tag'], 'clan_name': clan['name'], 'role': None, 'role_raw': None, 'joined_at': None}

        def fetch_clan_member_role(self, server, clan_id_or_tag, account_id):
            return {
                'ok': True,
                'clan_tag': 'ANARK',
                'clan_name': 'Anarchist Association',
                'role': 'Private',
                'role_raw': 'private',
                'joined_at': 1784720444,
                'source': 'wg/clans/accountinfo',
                'fetched_at': '2026-08-02T11:42:45+00:00',
            }

        def fetch_player_recent_activity(self, profile):
            return {'activity_status': '7 天内活跃'}

    try:
        wotb_stats.BlitzStarsClient = FakeClient
        wotb_stats._binding_role_snapshot_for_account = lambda *_args, **_kwargs: {
            'clan_tag': '1STAR',
            'clan_name': 'BRIGADIER GENERAL',
            'role': 'Private',
            'role_raw': 'private',
            'joined_at': 1778668434,
            'role_source': 'binding_snapshot',
        }
        bundle = wotb_stats._api_build_profile('asia', 2037083685)
    finally:
        wotb_stats.BlitzStarsClient = original_client
        wotb_stats._binding_role_snapshot_for_account = original_cached_role

    clan = bundle['clan_info']
    assert clan['clan_tag'] == 'ANARK'
    assert clan['clan_name'] == 'Anarchist Association'
    assert clan['joined_at'] == 1784720444
    assert clan['role_source'] == 'wg/clans/accountinfo'


def main() -> None:
    original_resolve = wotb_stats.resolve_wotb_player
    original_fetch = wotb_stats.fetch_player_profile_frontend
    original_log = wotb_stats._log
    events: list[tuple[str, dict]] = []

    def fake_resolve(*args, **kwargs):
        return {'selected': None, 'candidates': []}

    def fake_browser_profile_without_account_id(*args, **kwargs):
        return {
            'selected': None,
            'candidates': [{
                'nickname': 'DesignAtion',
                'region': 'asia',
                'source': 'browser_rendered_profile',
                'browser_profile': {
                    'nickname': 'DesignAtion',
                    'statistics': {'all': {'battles': 2468}},
                },
            }],
        }

    def fake_fetch_player_profile_frontend(*, nickname=None, account_id=None, server='asia', timeout_ms=12000, log=None, allow_dom=True):
        assert nickname == 'DesignAtion'
        assert server == 'asia'
        return {
            'ok': True,
            'source': 'frontend_network_merged',
            'account_id': '',
            'nickname': nickname,
            'profile': {
                'account_id': 123456789,
                'nickname': 'DesignAtion',
                'region': 'asia',
                'battles': 2468,
                'winrate': 57.89,
                'avg_damage': 1800,
                'wn8': 2345,
                'clan_tag': 'HHC-M',
                'clan_name': '铁血_M',
            },
        }

    try:
        wotb_stats.resolve_wotb_player = fake_resolve
        wotb_stats.fetch_player_profile_frontend = fake_fetch_player_profile_frontend
        wotb_stats._log = lambda event, payload=None: events.append((event, dict(payload or {})))

        candidates = wotb_stats.resolve_wotb_account_candidates(
            'DesignAtion',
            context='card_auto_bind',
            preferred_region='asia',
            hydrate=False,
        )
        assert len(candidates) == 1
        top = candidates[0]
        assert top['account_id'] == 123456789
        assert top['canonical_nickname'] == 'DesignAtion'
        assert top['region'] == 'asia'
        assert top['battles'] == 2468
        assert top['winrate'] == 57.89
        assert top['clan']['tag'] == 'HHC-M'
        assert top['source'] == 'blitzstars_frontend_rendered'
        assert any(event == 'wotb_account_candidates_frontend_fallback_success' for event, _ in events)

        events.clear()
        wotb_stats.resolve_wotb_player = fake_browser_profile_without_account_id
        candidates = wotb_stats.resolve_wotb_account_candidates(
            'DesignAtion',
            context='card_auto_bind',
            preferred_region='asia',
            hydrate=False,
        )
        assert len(candidates) == 1
        assert candidates[0]['account_id'] == 123456789
        assert candidates[0]['source'] == 'blitzstars_frontend_rendered'
        assert any(event == 'wotb_account_candidates_frontend_fallback_success' for event, _ in events)

        events.clear()
        wotb_stats.resolve_wotb_player = fake_resolve
        no_browser = wotb_stats.resolve_wotb_account_candidates(
            'DesignAtion',
            context='card_auto_bind',
            preferred_region='asia',
            hydrate=False,
            allow_browser_profile=False,
        )
        assert no_browser == []
        assert not any(event == 'wotb_account_candidates_frontend_fallback_started' for event, _ in events)
    finally:
        wotb_stats.resolve_wotb_player = original_resolve
        wotb_stats.fetch_player_profile_frontend = original_fetch
        wotb_stats._log = original_log

    merged, sources, _, _ = wotb_frontend_realtime.merge_frontend_network_candidates(
        [{
            'account_id': 987654321,
            'nickname': 'RenderedName',
            'region': 'asia',
            'statistics': {'all': {'battles': 1357}, 'special': {'winrate': 51.2}, 'wn8': 1800},
            '_url': 'https://www.blitzstars.com/api/top/player/987654321',
        }],
        None,
        'RenderedName',
        log=lambda *_: None,
    )
    assert merged['account_id'] == 987654321
    assert merged['nickname'] == 'RenderedName'
    assert merged['region'] == 'asia'
    assert sources['account_id'].startswith('frontend_network:')
    print('ok')


if __name__ == '__main__':
    main()
