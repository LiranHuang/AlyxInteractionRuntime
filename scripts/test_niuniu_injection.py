#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from qq_agent_service.skills import niuniu_duel as n


def run() -> dict:
    out = {'tests_passed': 0, 'tests_failed': 0, 'failed_tests': []}

    def test_case(name, fn):
        try:
            fn()
            out['tests_passed'] += 1
        except Exception as exc:
            out['tests_failed'] += 1
            out['failed_tests'].append({'name': name, 'error': str(exc)})

    def t_injection_amount_scales_with_niuniu_length():
        small = n._injection_amount_ml(20, roll=0.5)
        large = n._injection_amount_ml(180, roll=0.5)
        assert small > 0
        assert large > small

    def t_inject_reply_records_total_and_avatar_media():
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            orig_state, orig_lock = n.STATE_PATH, n.LOCK_PATH
            old_enabled = n.is_feature_enabled
            try:
                n.STATE_PATH = base / 'niuniu_duel.json'
                n.LOCK_PATH = base / 'niuniu_duel.lock'
                n.is_feature_enabled = lambda group_id, feature: True
                with n._StateLock():
                    data = n._load_unlocked()
                    group = n._group(data, 'g1')
                    actor = n._user(group, 'g1', '10001', '甲')
                    actor['power'] = 100
                    n._user(group, 'g1', '10002', '乙')
                    n._save_unlocked(data)
                ret = n.try_handle('注入', {
                    'scene': 'group',
                    'group_id': 'g1',
                    'user_id': '10001',
                    'display_name': '甲',
                    'message_segments': [],
                })
                assert ret and ret.get('handled') is True
                assert ret.get('allow_group_media_caption') is True
                reply = ret.get('reply') or ''
                assert '【注入】' in reply
                assert '脱氧核糖核酸' in reply
                assert '牛牛长度 100' in reply
                assert 'MEDIA:https://q1.qlogo.cn/g?b=qq&nk=10002&s=640' in reply
                rank = n._inject_rank_reply('g1')
                assert '今日注入排行榜' in rank
                assert '乙' in rank and 'mL' in rank
            finally:
                n.STATE_PATH = orig_state
                n.LOCK_PATH = orig_lock
                n.is_feature_enabled = old_enabled

    test_case('injection_amount_scales_with_niuniu_length', t_injection_amount_scales_with_niuniu_length)
    test_case('inject_reply_records_total_and_avatar_media', t_inject_reply_records_total_and_avatar_media)
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
