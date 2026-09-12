#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from plugins.zombie import runtime as zombie_base


def main() -> None:
    old_feature = zombie_base.is_feature_enabled
    old_state = zombie_base.STATE_PATH
    old_lock = zombie_base.LOCK_PATH
    old_conflict = zombie_base._recent_conflict
    try:
        with tempfile.TemporaryDirectory() as tmp:
            zombie_base.STATE_PATH = Path(tmp) / 'zombie_base.json'
            zombie_base.LOCK_PATH = Path(tmp) / 'zombie_base.lock'
            zombie_base.is_feature_enabled = lambda group_id, feature: True
            zombie_base._recent_conflict = lambda *a, **k: ''
            for idx, (cmd, area) in enumerate([
                ('探索 居民区', '居民区'),
                ('探索 警局', '警局'),
                ('探索 超市', '超市'),
                ('探索：超市', '超市'),
                ('搜刮 地铁', '地铁站'),
            ]):
                ctx = {'scene': 'group', 'group_id': '894271601', 'user_id': f'u{idx}', 'sender_card': 'Tester'}
                ret = zombie_base.try_handle(cmd, ctx)
                assert isinstance(ret, dict) and ret.get('handled'), cmd
                reply = str(ret.get('reply') or '')
                assert f'【最后据点｜探索{area}】' in reply, (cmd, reply)
                assert '未知区域' not in reply, (cmd, reply)
    finally:
        zombie_base.is_feature_enabled = old_feature
        zombie_base.STATE_PATH = old_state
        zombie_base.LOCK_PATH = old_lock
        zombie_base._recent_conflict = old_conflict
    print('OK: zombie base exploration commands verified')


if __name__ == '__main__':
    main()
