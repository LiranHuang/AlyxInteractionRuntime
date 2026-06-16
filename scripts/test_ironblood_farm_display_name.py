#!/usr/bin/env python3
from __future__ import annotations

import json

from qq_agent_service.skills import ironblood_farm as farm


def run() -> dict:
    out = {'tests_passed': 0, 'tests_failed': 0, 'failed_tests': []}

    def test_case(name, fn):
        try:
            fn()
            out['tests_passed'] += 1
        except Exception as exc:
            out['tests_failed'] += 1
            out['failed_tests'].append({'name': name, 'error': str(exc)})

    def t_prefers_sender_card_over_numeric_display_name():
        ctx = {
            'display_name': '1239258344',
            'sender_card': 'B团 xuke1940',
            'nickname': 'xuke',
        }
        assert farm._display_name(ctx, '1239258344') == 'B团 xuke1940'

    def t_uses_nickname_when_display_name_is_user_id():
        ctx = {
            'display_name': '1239258344',
            'nickname': 'xuke',
        }
        assert farm._display_name(ctx, '1239258344') == 'xuke'

    def t_keeps_non_numeric_display_name_without_card():
        ctx = {
            'display_name': 'M团 LeonYellow',
            'nickname': 'LeonYellow',
        }
        assert farm._display_name(ctx, '534612161') == 'M团 LeonYellow'

    def t_target_display_name_prefers_at_card_over_stale_numeric_name():
        ctx = {
            'group_id': '321734968',
            'message_segments': [
                {'type': 'at', 'data': {'qq': '1239258344', 'card': 'B团 xuke1940', 'name': 'xuke'}},
            ],
        }
        assert farm._target_display_name(ctx, '1239258344', '1239258344') == 'B团 xuke1940'

    def t_target_display_name_uses_profile_when_not_mentioned():
        orig = farm.load_user_profile
        try:
            farm.load_user_profile = lambda uid: {
                'user_id': uid,
                'groups_seen': {'321734968': {'last_card': 'B团 xuke1940', 'display_name': uid}},
                'display_name': uid,
            }
            assert farm._target_display_name({'group_id': '321734968'}, '1239258344', '1239258344') == 'B团 xuke1940'
        finally:
            farm.load_user_profile = orig

    test_case('prefers_sender_card_over_numeric_display_name', t_prefers_sender_card_over_numeric_display_name)
    test_case('uses_nickname_when_display_name_is_user_id', t_uses_nickname_when_display_name_is_user_id)
    test_case('keeps_non_numeric_display_name_without_card', t_keeps_non_numeric_display_name_without_card)
    test_case('target_display_name_prefers_at_card_over_stale_numeric_name', t_target_display_name_prefers_at_card_over_stale_numeric_name)
    test_case('target_display_name_uses_profile_when_not_mentioned', t_target_display_name_uses_profile_when_not_mentioned)
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
