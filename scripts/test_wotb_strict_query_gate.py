#!/usr/bin/env python3
from __future__ import annotations

from scripts import help_plugin_test_support as _test_support  # noqa: F401
from plugins.wotb import runtime as wotb_stats
from alyx_interaction_runtime.app import router


def test_strict_query_gate_rejects_natural_language_tail() -> None:
    ctx = {'scene': 'group', 'group_id': '111840729', 'user_id': 'u1'}
    assert wotb_stats._looks_like_wotb_command('查询我对你token的贡献', ctx) is False  # noqa: SLF001
    assert wotb_stats._looks_like_wotb_command('查战绩 Token_LM 的贡献', ctx) is False  # noqa: SLF001


def test_strict_query_gate_accepts_clean_nickname_queries() -> None:
    ctx = {'scene': 'group', 'group_id': '111840729', 'user_id': 'u1'}
    assert wotb_stats._looks_like_wotb_command('查询 Token_LM', ctx) is True  # noqa: SLF001
    assert wotb_stats._looks_like_wotb_command('查战绩 Token_LM EU', ctx) is True  # noqa: SLF001
    assert wotb_stats._looks_like_wotb_command('查战绩__BHWH__', ctx) is True  # noqa: SLF001
    assert wotb_stats._looks_like_wotb_command('查战绩_BHWH_', ctx) is True  # noqa: SLF001


def test_prefix_parse_requires_single_queryable_nickname() -> None:
    assert wotb_stats._parse_strict_prefixed_player_query('查询 Token_LM', ('查询',)) == ('Token_LM', None)  # noqa: SLF001
    assert wotb_stats._parse_strict_prefixed_player_query('查询 Token_LM EU', ('查询',)) == ('Token_LM', 'eu')  # noqa: SLF001
    assert wotb_stats._parse_strict_prefixed_player_query('查战绩__BHWH__', wotb_stats.QUERY_PREFIXES) == ('__BHWH__', None)  # noqa: SLF001
    assert wotb_stats._parse_strict_prefixed_player_query('查战绩_BHWH_', wotb_stats.QUERY_PREFIXES) == ('_BHWH_', None)  # noqa: SLF001
    assert wotb_stats._parse_strict_prefixed_player_query('查询 Token_LM 的贡献', ('查询',)) is None  # noqa: SLF001


def test_detail_narrative_request_does_not_enter_wotb_route() -> None:
    ctx = {'scene': 'group', 'group_id': '111840729', 'user_id': 'u1'}
    text = '详细论述@M团 Ark_Lappland_2021 的是非功过，不需要查询他的战绩，不偏不倚的细说他在HHC效命的生平'
    assert wotb_stats._parse_detail_command(text) == (False, '')  # noqa: SLF001
    assert wotb_stats._looks_like_wotb_command(text, ctx) is False  # noqa: SLF001
    assert wotb_stats.try_handle(text, ctx) is None


def test_detail_stats_route_still_accepts_explicit_detail_commands() -> None:
    assert wotb_stats._parse_detail_command('详细') == (True, '')  # noqa: SLF001
    assert wotb_stats._parse_detail_command('详细战绩 Ark_Lappland_2021') == (True, 'Ark_Lappland_2021')  # noqa: SLF001


def test_plain_quality_compare_does_not_enter_wotb_compare_route() -> None:
    ctx = {'scene': 'group', 'group_id': '1072756612', 'user_id': '534612161'}
    text = '而且你自己比较你生成的长图和我发给你的这个参考图，完全是两个质量'
    assert wotb_stats._looks_like_compare_command(text, ctx) is False  # noqa: SLF001
    assert wotb_stats._looks_like_wotb_command(text, ctx) is False  # noqa: SLF001
    assert wotb_stats.try_handle(text, ctx) is None


def test_compare_route_accepts_explicit_player_nicknames() -> None:
    ctx = {'scene': 'group', 'group_id': '111840729', 'user_id': 'u1'}
    assert wotb_stats._looks_like_compare_command('对比 LeonYellow 和 youvery6', ctx) is True  # noqa: SLF001
    assert wotb_stats._looks_like_wotb_command('对比 LeonYellow 和 youvery6', ctx) is True  # noqa: SLF001


def test_compare_route_accepts_mentioned_users() -> None:
    ctx = {
        'scene': 'group',
        'group_id': '111840729',
        'user_id': 'u1',
        'message_segments': [
            {'type': 'at', 'data': {'qq': '1001', 'name': 'Alice'}},
            {'type': 'at', 'data': {'qq': '1002', 'name': 'Bob'}},
        ],
    }
    assert wotb_stats._looks_like_compare_command('比较 @Alice 和 @Bob', ctx) is True  # noqa: SLF001


def test_query_by_name_does_not_hydrate_candidate_bundles() -> None:
    seen_kwargs: dict[str, object] = {}
    old_resolve = wotb_stats.resolve_wotb_account_candidates
    old_daily_pass = wotb_stats._with_wotb_stats_daily_pass  # noqa: SLF001
    old_query_profile = wotb_stats._query_profile_by_candidate  # noqa: SLF001

    def fake_resolve(query: str, **kwargs: object) -> list[dict[str, object]]:
        seen_kwargs.update(kwargs)
        return [{
            'nickname': query,
            'canonical_nickname': query,
            'region': 'asia',
            'server': 'asia',
            'account_id': 123,
            'battles': 1,
        }]

    try:
        wotb_stats.resolve_wotb_account_candidates = fake_resolve  # type: ignore[assignment]
        wotb_stats._with_wotb_stats_daily_pass = lambda _ctx, fn, feature='': fn()  # type: ignore[assignment]  # noqa: SLF001
        wotb_stats._query_profile_by_candidate = lambda _ctx, candidate, **_kwargs: f"ok:{candidate.get('nickname')}"  # type: ignore[assignment]  # noqa: SLF001
        reply = wotb_stats._query_by_name({'scene': 'group', 'group_id': '1072756612', 'user_id': '534612161'}, '__BHWH__', None)  # noqa: SLF001
    finally:
        wotb_stats.resolve_wotb_account_candidates = old_resolve  # type: ignore[assignment]
        wotb_stats._with_wotb_stats_daily_pass = old_daily_pass  # type: ignore[assignment]  # noqa: SLF001
        wotb_stats._query_profile_by_candidate = old_query_profile  # type: ignore[assignment]  # noqa: SLF001

    assert reply == 'ok:__BHWH__'
    assert seen_kwargs.get('hydrate') is False
    assert seen_kwargs.get('hydrate_include_bundle') in {None, False}


def test_strict_leading_underscore_query_uses_single_raw_candidate_search() -> None:
    seen_queries: list[str] = []
    old_resolve_player = wotb_stats.resolve_wotb_player

    def fake_resolve_player(query: str, **_kwargs: object) -> dict[str, object]:
        seen_queries.append(query)
        return {'candidates': [{
            'nickname': '__BHWH__',
            'canonical_nickname': '__BHWH__',
            'region': 'asia',
            'server': 'asia',
            'account_id': 123,
        }]}

    try:
        wotb_stats.resolve_wotb_player = fake_resolve_player  # type: ignore[assignment]
        candidates = wotb_stats.resolve_wotb_account_candidates('__BHWH__', context='stats_query', hydrate=False)
    finally:
        wotb_stats.resolve_wotb_player = old_resolve_player  # type: ignore[assignment]

    assert wotb_stats._normalize_account_query_for_candidates('__BHWH__') == '__BHWH__'  # noqa: SLF001
    assert seen_queries == ['__BHWH__']
    assert candidates and candidates[0]['nickname'] == '__BHWH__'
    assert candidates[0]['raw_exact_match'] is True


def test_qqbot_self_mention_bind_command_enters_wotb_hard_route(monkeypatch) -> None:
    seen: list[tuple[str, str]] = []
    def fake_terminal_handler(payload: dict, *, phase: str):
        seen.append((phase, str(payload.get('mention_stripped_content') or '')))
        if phase == 'post_context':
            return {
                'plugin': 'wotb', 'reply': 'BOUND',
                'audit_events': [
                    {'event_type': 'wotb_hard_route_triggered', 'payload': {'content': str(payload['mention_stripped_content']), 'message_id': str(payload['message_id'])}},
                    {'event_type': 'wotb_hard_route_handled', 'payload': {'handled': True, 'has_reply': True, 'message_id': str(payload['message_id'])}},
                ],
            }
        return None

    monkeypatch.setattr(router, '_dispatch_admitted_message_terminal_handlers', fake_terminal_handler)
    monkeypatch.setattr(router, '_wotb_chat_gate_applicability', lambda _context: 'pass')
    monkeypatch.setattr(router, '_request_plugin_decision', lambda _plugin, operation, _payload: {'result': None} if operation == 'wotb.priority_handle.v1' else None)
    monkeypatch.setattr(router, '_emit_plugin_event', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(router, '_resolve_pre_qqma_terminal_command', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(router, '_record_user_seen', lambda *args, **kwargs: None)
    monkeypatch.setattr(router, '_bot_self_id', lambda: '2267236706')
    reply, events = router.handle_message(
        'group',
        'qqname_52673c41ee45e17efb73',
        '111840729',
        '@Alyx 绑定WOTB账号 finalending',
        message_id='qqbot-bind-repro',
        raw_text='@2267236706 绑定WOTB账号 finalending',
        message_segments=[
            {'type': 'at', 'data': {'qq': '2267236706'}},
            {'type': 'text', 'data': {'text': ' 绑定WOTB账号 finalending'}},
        ],
        display_name='沙威玛哦沙威玛哦沙威玛',
        sender_card='沙威玛哦沙威玛哦沙威玛',
        nickname='沙威玛哦沙威玛哦沙威玛',
        dry_run=True,
        debug_skip_rate_limit=True,
        transport='qqbot',
        trusted_identity=True,
    )

    assert reply == 'BOUND'
    assert ('post_context', '绑定WOTB账号 finalending') in seen
    assert any(event.get('event_type') == 'wotb_hard_route_triggered' for event in events)
    assert any(event.get('event_type') == 'wotb_hard_route_handled' for event in events)


if __name__ == '__main__':
    test_strict_query_gate_rejects_natural_language_tail()
    test_strict_query_gate_accepts_clean_nickname_queries()
    test_prefix_parse_requires_single_queryable_nickname()
    test_detail_narrative_request_does_not_enter_wotb_route()
    test_detail_stats_route_still_accepts_explicit_detail_commands()
    test_plain_quality_compare_does_not_enter_wotb_compare_route()
    test_compare_route_accepts_explicit_player_nicknames()
    test_compare_route_accepts_mentioned_users()
    test_query_by_name_does_not_hydrate_candidate_bundles()
    test_strict_leading_underscore_query_uses_single_raw_candidate_search()
    print('OK: WOTB strict query gate verified')
