#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from qq_agent_service.skills import weekly_legion_report as weekly


def _mentioned_ctx(group_id: str, user_id: str = '534612161') -> dict:
    return {
        'group_id': group_id,
        'user_id': user_id,
        'raw_text': '@Alyx',
        'has_bot_mention': True,
        'message_segments': [{'type': 'at', 'data': {'qq': '2267236706'}}],
    }


def _patch(obj, name, value):
    old = getattr(obj, name)
    setattr(obj, name, value)
    return old


def test_followup_prompt_appended_once():
    text = weekly._with_weekly_followup_prompt('周报正文')
    assert '周报正文' in text
    assert '1. 转发到主群' in text
    assert '2. 结算本周功勋奖励' in text
    assert weekly._with_weekly_followup_prompt(text) == text


def test_main_group_id_uses_single_weekly_report_config_owner():
    old_cfg = weekly._load_qqagent_cfg
    old_allowed = weekly._weekly_allowed_group_ids
    try:
        weekly._weekly_allowed_group_ids = lambda: {'1072756612'}
        weekly._load_qqagent_cfg = lambda: {'weekly_report': {
            'main_group_id': '111840729',
            'target_main_group_id': '469117293',
            'forward_main_group_id': '894271601',
        }}
        assert weekly._weekly_main_group_id() == '111840729'

        weekly._load_qqagent_cfg = lambda: {'weekly_report': {
            'target_main_group_id': '469117293',
            'forward_main_group_id': '894271601',
        }}
        assert weekly._weekly_main_group_id() == '1072756612'
    finally:
        weekly._load_qqagent_cfg = old_cfg
        weekly._weekly_allowed_group_ids = old_allowed


def test_forward_uses_stored_report_text_without_followup_prompt():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_current_week = weekly.current_week_id
        old_is_feature = weekly.is_feature_enabled
        old_role = weekly.is_leader_or_above
        old_main_group = weekly._weekly_main_group_id
        old_mixed = weekly.send_group_mixed_text_image
        try:
            weekly.STATE_BASE = Path(td)
            weekly.current_week_id = lambda now=None: '2026-W21'
            weekly.is_feature_enabled = lambda group_id, feature: True
            weekly.is_leader_or_above = lambda user_id: True
            weekly._weekly_main_group_id = lambda: '469117293'
            sent = []
            weekly.send_group_mixed_text_image = lambda group_id, text, image, **kw: sent.append((group_id, text, image, kw)) or {'success': True}
            gid = '1072756612'
            wd = weekly.week_dir('2026-W21', gid)
            wd.mkdir(parents=True)
            image = wd / 'weekly_report_collage.jpg'
            image.write_bytes(b'fake image')
            weekly._save_json(weekly.metadata_path('2026-W21', gid), {
                'week_id': '2026-W21',
                'group_id': gid,
                'items': [],
                'finalized_at': '2026-05-18T00:00:00+00:00',
                'finalized_by': '534612161',
                'final_report_text': '周报正文',
                'final_image_path': str(image),
            })
            result = weekly.try_handle('转发到主群', _mentioned_ctx(gid))
            assert '已将本周汇报内容和长图转发到主群 469117293' in result
            assert sent and sent[0][0] == '469117293'
            assert sent[0][1] == '周报正文'
            assert '结算本周功勋奖励' not in sent[0][1]
        finally:
            weekly.STATE_BASE = old_state
            weekly.current_week_id = old_current_week
            weekly.is_feature_enabled = old_is_feature
            weekly.is_leader_or_above = old_role
            weekly._weekly_main_group_id = old_main_group
            weekly.send_group_mixed_text_image = old_mixed


def test_forward_requires_mixed_text_image_send():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_current_week = weekly.current_week_id
        old_is_feature = weekly.is_feature_enabled
        old_role = weekly.is_leader_or_above
        old_main_group = weekly._weekly_main_group_id
        old_mixed = weekly.send_group_mixed_text_image
        old_text = weekly.send_group_text
        old_image = weekly.send_group_image
        try:
            weekly.STATE_BASE = Path(td)
            weekly.current_week_id = lambda now=None: '2026-W21'
            weekly.is_feature_enabled = lambda group_id, feature: True
            weekly.is_leader_or_above = lambda user_id: True
            weekly._weekly_main_group_id = lambda: '469117293'
            calls = {'mixed': 0, 'text': 0, 'image': 0}
            weekly.send_group_mixed_text_image = lambda *args, **kwargs: calls.__setitem__('mixed', calls['mixed'] + 1) or {'success': False, 'error': 'mixed unavailable'}
            weekly.send_group_text = lambda *args, **kwargs: calls.__setitem__('text', calls['text'] + 1) or {'success': True}
            weekly.send_group_image = lambda *args, **kwargs: calls.__setitem__('image', calls['image'] + 1) or {'success': True}
            gid = '1072756612'
            wd = weekly.week_dir('2026-W21', gid)
            wd.mkdir(parents=True)
            image = wd / 'weekly_report_collage.jpg'
            image.write_bytes(b'fake image')
            weekly._save_json(weekly.metadata_path('2026-W21', gid), {
                'week_id': '2026-W21',
                'group_id': gid,
                'items': [],
                'finalized_at': '2026-05-18T00:00:00+00:00',
                'finalized_by': '534612161',
                'final_report_text': '周报正文',
                'final_image_path': str(image),
            })
            result = weekly.try_handle('转发到主群', _mentioned_ctx(gid))
            assert '转发到主群失败喵' in result
            assert calls == {'mixed': 1, 'text': 0, 'image': 0}
        finally:
            weekly.STATE_BASE = old_state
            weekly.current_week_id = old_current_week
            weekly.is_feature_enabled = old_is_feature
            weekly.is_leader_or_above = old_role
            weekly._weekly_main_group_id = old_main_group
            weekly.send_group_mixed_text_image = old_mixed
            weekly.send_group_text = old_text
            weekly.send_group_image = old_image


def test_settlement_command_requires_finalized_report_and_passes_effective_validation():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_current_week = weekly.current_week_id
        old_is_feature = weekly.is_feature_enabled
        old_role = weekly.is_leader_or_above
        old_members = weekly.role_members
        old_settle = weekly.settle_weekly_economy
        try:
            weekly.STATE_BASE = Path(td)
            weekly.current_week_id = lambda now=None: '2026-W21'
            weekly.is_feature_enabled = lambda group_id, feature: True
            weekly.is_leader_or_above = lambda user_id: True
            weekly.role_members = lambda role: ['leader1'] if role == 'leader' else ['deputy1']
            captured = {}
            def fake_settle(week_id, submissions, leaders, deputies):
                captured['week_id'] = week_id
                captured['submissions'] = submissions
                captured['leaders'] = leaders
                captured['deputies'] = deputies
                return {'settled': True, 'production_rows': [{'production': 14, 'tax': 2}], 'salary_rows': [{'amount': 5}, {'amount': 3}]}
            weekly.settle_weekly_economy = fake_settle
            gid = '1072756612'
            weekly._save_json(weekly.metadata_path('2026-W21', gid), {
                'week_id': '2026-W21',
                'group_id': gid,
                'finalized_at': '2026-05-18T00:00:00+00:00',
                'finalized_by': '534612161',
                'items': [{
                    'subgroup': 'HHC-A',
                    'download_status': 'downloaded',
                    'received_at': '2026-05-18T00:00:00+00:00',
                    'image_validation': {'is_valid': True, 'completed_rewards': 1, 'total_rewards': 10},
                    'manual_corrections': {'progress': {'detected_progress': '7/10', 'completed_rewards': 7, 'total_rewards': 10}},
                }],
            })
            result = weekly.try_handle('结算功勋奖励', _mentioned_ctx(gid))
            assert '本周功勋奖励已结算发放' in result
            assert captured['week_id'] == '2026-W21'
            assert captured['leaders'] == ['leader1']
            assert captured['deputies'] == ['deputy1']
            assert captured['submissions'][0]['image_validation']['completed_rewards'] == 7
        finally:
            weekly.STATE_BASE = old_state
            weekly.current_week_id = old_current_week
            weekly.is_feature_enabled = old_is_feature
            weekly.is_leader_or_above = old_role
            weekly.role_members = old_members
            weekly.settle_weekly_economy = old_settle


if __name__ == '__main__':
    test_followup_prompt_appended_once()
    test_forward_uses_stored_report_text_without_followup_prompt()
    test_forward_requires_mixed_text_image_send()
    test_settlement_command_requires_finalized_report_and_passes_effective_validation()
    print('ok')
