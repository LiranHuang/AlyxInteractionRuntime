#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.skills import non_at_group_commands
from qq_agent_service.skills import weekly_legion_report as weekly


def _ctx(text: str) -> dict:
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': '534612161',
        'content': text,
        'raw_text': text,
        'message_segments': [],
    }


def test_direct_subgroup_progress_prompts_for_image_without_at():
    old_feature = weekly.is_feature_enabled
    old_deputy = weekly.is_deputy_or_above
    try:
        weekly.is_feature_enabled = lambda group_id, feature: True
        weekly.is_deputy_or_above = lambda user_id: True
        for text, subgroup in [('A团进度', 'HHC-A'), ('总部进度', 'HHC')]:
            assert weekly.is_direct_weekly_subgroup_upload_command(text, text, [])
            reply = weekly.try_handle(text, _ctx(text))
            assert reply == f'请同时发送 {subgroup} 进度截图喵。'
            routed = non_at_group_commands.route(text, _ctx(text))
            assert routed and routed.get('handled') is True
            assert routed.get('non_at_handler') == 'weekly_control'
            assert routed.get('reply') == f'请同时发送 {subgroup} 进度截图喵。'
    finally:
        weekly.is_feature_enabled = old_feature
        weekly.is_deputy_or_above = old_deputy


def test_plain_progress_chat_does_not_trigger_weekly_upload():
    old_feature = weekly.is_feature_enabled
    try:
        weekly.is_feature_enabled = lambda group_id, feature: True
        text = '今天进度怎么样'
        assert not weekly.is_direct_weekly_subgroup_upload_command(text, text, [])
        assert weekly.try_handle(text, _ctx(text)) is None
        routed = non_at_group_commands.route(text, _ctx(text))
        assert not (routed and routed.get('non_at_handler') == 'weekly_control')
    finally:
        weekly.is_feature_enabled = old_feature


if __name__ == '__main__':
    test_direct_subgroup_progress_prompts_for_image_without_at()
    test_plain_progress_chat_does_not_trigger_weekly_upload()
    print('ok')
