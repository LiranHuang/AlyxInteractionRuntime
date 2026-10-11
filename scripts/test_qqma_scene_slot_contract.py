#!/usr/bin/env python3
from __future__ import annotations

import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from qq_agent_service.app.openclaw_persistent_backend import _alyx_presence_prompt_lines, _message_text_for_payload
from qq_agent_service.app.qqma_memory_v2.alyx_wardrobe import (
    OWNER_USER_ID,
    add_outfit,
    get_wardrobe_state,
    set_current_outfit,
)
from qq_agent_service.app.qqma_memory_v2.build_l1_packet import update_possible_scene


def test_wardrobe_and_scene_state_have_one_prompt_owner() -> None:
    old_wardrobe = os.environ.get('QQMA_ALYX_WARDROBE_PATH')
    old_scene = os.environ.get('QQMA_POSSIBLE_SCENE_DB_PATH')
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ['QQMA_ALYX_WARDROBE_PATH'] = str(Path(tmp) / 'wardrobe.json')
            os.environ['QQMA_POSSIBLE_SCENE_DB_PATH'] = str(Path(tmp) / 'scene.sqlite3')
            first = add_outfit(
                name='通勤装', prompt='白色露肩麻花毛衣、墨绿百褶裙',
                approved_by_user_id=OWNER_USER_ID, approval_source_message_id='m1',
            )
            second = add_outfit(
                name='居家装', prompt='奶油色针织开衫、深色内搭',
                approved_by_user_id=OWNER_USER_ID, approval_source_message_id='m2',
            )
            assert first['updated'] and second['updated']
            assert set_current_outfit(
                outfit_id='outfit_002', approved_by_user_id=OWNER_USER_ID,
                approval_source_message_id='m3',
            )['updated']
            assert get_wardrobe_state()['current_outfit_id'] == 'outfit_002'

            started = datetime.now(timezone.utc) - timedelta(minutes=5)
            assert update_possible_scene(
                user_id='u1', group_id='g1',
                scene={'number': 1, 'text': 'Alyx 正在客厅和用户聊天', 'confidence': 0.96},
                now=started,
            )['updated']
            assert update_possible_scene(
                user_id='u1', group_id='g1',
                scene={'number': 2, 'text': '稍后可能一起看电影', 'confidence': 0.88},
                now=started + timedelta(minutes=1),
            )['updated']

            payload = {
                'task_type': 'chat',
                'current_user_message': '继续刚才的话题',
                'current_speaker': {'user_id': 'u1', 'group_id': 'g1'},
                'user_profile_context': {'user_id': 'u1'},
            }
            text = '\n'.join(_alyx_presence_prompt_lines(payload))
            assert text.count('【Alyx服饰与场景】') == 1
            assert '当前服饰: outfit_002「居家装」' in text
            assert '- outfit_001「通勤装」' in text
            assert '- outfit_002（当前）「居家装」' in text
            assert '当前场景: Alyx 正在客厅和用户聊天 (confidence=0.96)' in text
            assert '- #2 稍后可能一起看电影 (confidence=0.88)' in text
            for required in (
                'number=1 维护当前场景',
                'number=2..3 维护按时间顺序排列的潜在场景',
                '新潜在场景只追加到下一个连续空槽',
                '明确结束场景时用空 text 清除对应槽位',
                'confidence 必须低于 0.75',
            ):
                assert required in text

            with patch(
                'qq_agent_service.app.openclaw_persistent_backend._qqma_memory_v2_context_lines',
                return_value=['【临时记忆】', '- 无', '【稳定记忆】', '- 无', '【长期记忆】', '- 无'],
            ):
                compiled = _message_text_for_payload(payload)
            assert compiled.count('【Alyx服饰与场景】') == 1
            assert compiled.count('当前服饰: outfit_002「居家装」') == 1
            assert compiled.count('当前场景: Alyx 正在客厅和用户聊天') == 1
            assert 'possible_scene #' not in compiled
            blocks = (payload.get('_prompt_plan') or {}).get('blocks') or []
            assert sum(1 for block in blocks if block.get('block_id') == 'alyx_presence') == 1
    finally:
        if old_wardrobe is None:
            os.environ.pop('QQMA_ALYX_WARDROBE_PATH', None)
        else:
            os.environ['QQMA_ALYX_WARDROBE_PATH'] = old_wardrobe
        if old_scene is None:
            os.environ.pop('QQMA_POSSIBLE_SCENE_DB_PATH', None)
        else:
            os.environ['QQMA_POSSIBLE_SCENE_DB_PATH'] = old_scene


if __name__ == '__main__':
    test_wardrobe_and_scene_state_have_one_prompt_owner()
    print('PASS: QQMA wardrobe/current outfit/current scene/potential scene injection')
