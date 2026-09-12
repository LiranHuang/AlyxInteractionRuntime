#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from plugins.wotb import runtime as wotb_stats  # noqa: E402


def main() -> None:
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
        reply = wotb_stats._handle_delegate_bind_command(context, '帮他绑定账号 @TargetUser FastBindUser')  # noqa: SLF001
        assert reply == '绑定成功：FastBindUser / ASIA'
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
