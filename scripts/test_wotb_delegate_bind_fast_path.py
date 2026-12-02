#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'alyx_interaction_runtime'))
sys.path.insert(0, str(ROOT))

from scripts import help_plugin_test_support as _test_support  # noqa: F401,E402
from plugins.wotb import runtime as wotb_stats  # noqa: E402


def _test_finalize_uses_resolved_identity_without_profile_hydrate() -> None:
    original_bindings_path = wotb_stats.BINDINGS_PATH
    original_build_profile_bundle = wotb_stats._build_profile_bundle  # noqa: SLF001
    original_update_snapshot = wotb_stats._update_binding_snapshot  # noqa: SLF001
    original_auto_grant = wotb_stats.wotb_binding._auto_grant_role_after_bind  # noqa: SLF001
    original_fix_card = wotb_stats.wotb_binding._maybe_fix_group_card_after_bind  # noqa: SLF001
    events: list[tuple[str, dict]] = []
    original_log = wotb_stats._log
    with tempfile.TemporaryDirectory() as tmp:
        try:
            wotb_stats.BINDINGS_PATH = Path(tmp) / 'bindings.json'
            wotb_stats._build_profile_bundle = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('binding finalize must not hydrate realtime profile'))  # noqa: SLF001
            wotb_stats._update_binding_snapshot = lambda *args, **kwargs: None  # noqa: SLF001
            wotb_stats.wotb_binding._auto_grant_role_after_bind = lambda *args, **kwargs: ''  # noqa: SLF001
            wotb_stats.wotb_binding._maybe_fix_group_card_after_bind = lambda *args, **kwargs: ''  # noqa: SLF001
            wotb_stats._log = lambda event, payload=None: events.append((event, dict(payload or {})))
            wotb_stats.wotb_binding.configure(wotb_stats.__dict__)

            reply = wotb_stats._finalize_bind_candidate(  # noqa: SLF001
                {'scene': 'group', 'group_id': '111840729', 'user_id': '534612161'},
                '3674074744',
                {
                    'nickname': 'GodofIs7',
                    'canonical_nickname': 'GodofIs7',
                    'region': 'asia',
                    'server': 'asia',
                    'account_id': 3009093195,
                    'player_id': '3009093195',
                },
                target_display_name='HHC-VGod',
                allow_replace=True,
                bypass_daily_limit=True,
            )
            data = wotb_stats._load_json(wotb_stats.BINDINGS_PATH, {})  # noqa: SLF001
        finally:
            wotb_stats.BINDINGS_PATH = original_bindings_path
            wotb_stats._build_profile_bundle = original_build_profile_bundle  # noqa: SLF001
            wotb_stats._update_binding_snapshot = original_update_snapshot  # noqa: SLF001
            wotb_stats.wotb_binding._auto_grant_role_after_bind = original_auto_grant  # noqa: SLF001
            wotb_stats.wotb_binding._maybe_fix_group_card_after_bind = original_fix_card  # noqa: SLF001
            wotb_stats._log = original_log
            wotb_stats.wotb_binding.configure(wotb_stats.__dict__)

    binding = data[wotb_stats.GLOBAL_BINDINGS_KEY]['3674074744']
    assert '绑定成功' in reply
    assert binding['nickname'] == 'GodofIs7'
    assert binding['region'] == 'asia'
    assert str(binding['account_id']) == '3009093195'
    assert any(event == 'wotb_bind_profile_hydrate_skipped' for event, _ in events)
    assert not any(event == 'wotb_bind_profile_bundle_unavailable' for event, _ in events)


def main() -> None:
    _test_finalize_uses_resolved_identity_without_profile_hydrate()
    calls: list[dict] = []
    original_resolve = wotb_stats.resolve_wotb_account_candidates
    original_finalize = wotb_stats._finalize_bind_candidate  # noqa: SLF001
    original_binding_finalize = wotb_stats.wotb_binding._finalize_bind_candidate  # noqa: SLF001
    original_is_leader = wotb_stats._is_leader_or_above  # noqa: SLF001
    original_is_seen = wotb_stats._is_seen_bind_message  # noqa: SLF001
    original_mark_seen = wotb_stats._mark_seen_bind_message  # noqa: SLF001
    try:
        def fake_resolve(query: str, **kwargs):
            calls.append({'query': query, **kwargs})
            return [{
                'nickname': 'FastBindUser',
                'canonical_nickname': 'FastBindUser',
                'region': 'asia',
                'server': 'asia',
                'account_id': 123456,
                '_id': 123456,
                'player_id': '123456',
            }]

        def fake_finalize(context, user_id, chosen, **kwargs):
            assert user_id == '2598066179'
            assert chosen['account_id'] == 123456
            assert kwargs['allow_replace'] is True
            assert kwargs['bypass_daily_limit'] is True
            return '绑定成功：FastBindUser / ASIA'

        wotb_stats.resolve_wotb_account_candidates = fake_resolve
        wotb_stats._finalize_bind_candidate = fake_finalize  # noqa: SLF001
        wotb_stats.wotb_binding._finalize_bind_candidate = fake_finalize  # noqa: SLF001
        wotb_stats._is_leader_or_above = lambda _uid: True  # noqa: SLF001
        wotb_stats._is_seen_bind_message = lambda _message_id: False  # noqa: SLF001
        wotb_stats._mark_seen_bind_message = lambda _message_id: None  # noqa: SLF001
        wotb_stats.wotb_binding.configure(wotb_stats.__dict__)

        context = {
            'scene': 'group',
            'group_id': '111840729',
            'user_id': '534612161',
            'message_id': 'fast-bind-test-1',
            'self_id': '2267236706',
            'message_segments': [{'type': 'at', 'data': {'qq': '2598066179', 'name': 'TargetUser', 'display': 'TargetUser'}}],
        }
        for command in (
            '帮他绑定账号 @TargetUser FastBindUser',
            '代绑@TargetUser FastBindUser',
            '代绑 @2598066179 FastBindUser ASIA',
            '代绑账号 @TargetUser FastBindUser',
            '代绑WOTB账号 @TargetUser FastBindUser',
        ):
            assert wotb_stats._looks_like_wotb_command(command, context)
            assert wotb_stats.is_identity_bypass_command_text(command)
            reply = wotb_stats.try_handle(command, context)
            assert reply == {'handled': True, 'reply': '绑定成功：FastBindUser / ASIA'}
        for selection in ('代绑第1个', '代绑 ASIA', '代绑 EU'):
            assert wotb_stats._parse_delegate_bind_command(context, selection) is None
            assert wotb_stats._looks_like_wotb_command(selection, context)
            assert wotb_stats.is_identity_bypass_command_text(selection)
        assert not wotb_stats._looks_like_wotb_command('代绑指令是啥来着', context)
        wotb_stats._is_leader_or_above = lambda _uid: False
        count = len(calls)
        denied = wotb_stats.try_handle('代绑@TargetUser FastBindUser', context)
        assert '只有团长及以上' in denied['reply']
        assert len(calls) == count
        assert calls and calls[0]['context'] == 'proxy_bind_fast'
        assert calls[0]['hydrate'] is False
        assert calls[0]['requester_id'] == '534612161'
        assert calls[0]['target_user_id'] == '2598066179'
        print('ok')
    finally:
        wotb_stats.resolve_wotb_account_candidates = original_resolve
        wotb_stats._finalize_bind_candidate = original_finalize  # noqa: SLF001
        wotb_stats.wotb_binding._finalize_bind_candidate = original_binding_finalize  # noqa: SLF001
        wotb_stats._is_leader_or_above = original_is_leader  # noqa: SLF001
        wotb_stats._is_seen_bind_message = original_is_seen  # noqa: SLF001
        wotb_stats._mark_seen_bind_message = original_mark_seen  # noqa: SLF001
        wotb_stats.wotb_binding.configure(wotb_stats.__dict__)


if __name__ == '__main__':
    main()
