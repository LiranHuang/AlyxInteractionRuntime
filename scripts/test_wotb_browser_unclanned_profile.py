#!/usr/bin/env python3
from __future__ import annotations

from plugins.wotb import resolver as wotb_resolver
from plugins.wotb import runtime as wotb_stats


def main() -> None:
    events: list[tuple[str, dict]] = []

    class FakePage:
        def goto(self, *args, **kwargs):
            return None

        def wait_for_timeout(self, *args, **kwargs):
            return None

        def inner_text(self, selector: str) -> str:
            assert selector == 'body'
            return '''Players
BlitzStars
ASIA
BlitzStars

trexbina3

(asia)

Last battle 1h 9m ago

Career stats overview
WINRATE

53.09%

BATTLES

2,882

AVG DAMAGE

1,079

WN8

1,866

Very Good
'''

    class FakeBrowser:
        def new_page(self):
            return FakePage()

        def close(self):
            return None

    class FakeChromium:
        def launch(self, headless=True):
            return FakeBrowser()

    class FakePlaywright:
        chromium = FakeChromium()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return None

    import playwright.sync_api

    original = playwright.sync_api.sync_playwright
    try:
        playwright.sync_api.sync_playwright = lambda: FakePlaywright()
        profile = wotb_resolver.fetch_player_profile_with_browser(
            'https://www.blitzstars.com/player/asia/trexbina3',
            'trexbina3',
            'asia',
            log=lambda e, p: events.append((e, dict(p))),
            safe_int=lambda x: int(str(x).replace(',', '')) if x not in (None, '') else None,
            safe_float=lambda x: float(str(x).replace(',', '')) if x not in (None, '') else None,
        )
    finally:
        playwright.sync_api.sync_playwright = original

    assert profile is not None
    assert profile['nickname'] == 'trexbina3'
    assert profile['region'] == 'asia'
    assert profile['clan']['tag'] == ''
    assert profile['statistics']['all']['battles'] == 2882
    assert profile['statistics']['special']['winrate'] == 53.09
    assert profile['statistics']['special']['dpb'] == 1079
    assert profile['statistics']['wn8'] == 1866.0
    assert any(e == 'wotb_player_browser_fallback_success' for e, _ in events)
    original_resolve = wotb_stats.resolve_wotb_player
    try:
        wotb_stats.resolve_wotb_player = lambda *args, **kwargs: {
            'query_raw': 'trexbina3',
            'query_normalized': 'trexbina3',
            'server': 'asia',
            'selected': {
                'canonical_nickname': 'trexbina3',
                'nickname': 'trexbina3',
                'region': 'asia',
                'server': 'asia',
                'matched_by': 'browser_rendered_profile',
                'browser_profile': profile,
            },
            'candidates': [{
                'canonical_nickname': 'trexbina3',
                'nickname': 'trexbina3',
                'region': 'asia',
                'server': 'asia',
                'matched_by': 'browser_rendered_profile',
                'browser_profile': profile,
            }],
        }
        candidates = wotb_stats.resolve_wotb_account_candidates('trexbina3', context='stats_query', preferred_region='asia', hydrate=False)
    finally:
        wotb_stats.resolve_wotb_player = original_resolve
    assert len(candidates) == 1
    assert candidates[0]['canonical_nickname'] == 'trexbina3'
    assert candidates[0]['battles'] == 2882
    assert candidates[0]['browser_profile']['clan']['tag'] == ''

    reply = wotb_stats._query_profile_by_candidate(
        {'scene': 'group', 'user_id': 'u', 'group_id': 'g'},
        {
            'canonical_nickname': 'trexbina3',
            'region': 'asia',
            'account_id': 0,
            'browser_profile': profile,
        },
        force_refresh=True,
        source='unit_test',
    )
    assert 'trexbina3 / ASIA' in reply
    assert '场次：2,882' in reply
    assert '胜率：53.09%' in reply
    assert '场均伤害：1,079' in reply
    assert 'WN8: 1,866' in reply
    assert '军团：\n暂无' in reply
    print('ok')


if __name__ == '__main__':
    main()
