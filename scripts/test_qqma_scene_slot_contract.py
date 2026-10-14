#!/usr/bin/env python3
from __future__ import annotations

import os
import sqlite3
import tempfile
from contextlib import closing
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
from qq_agent_service.app.qqma_memory_v2.build_l1_packet import (
    _ensure_possible_scene_schema,
    get_possible_scenes,
    update_possible_scene,
)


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
                'current_speaker': {'user_id': 'u2', 'group_id': 'g1'},
                'user_profile_context': {'user_id': 'u2'},
            }
            text = '\n'.join(_alyx_presence_prompt_lines(payload, current_text=payload['current_user_message']))
            assert text.count('【Alyx服饰与场景】') == 1
            assert '当前服饰: outfit_002「居家装」' in text
            assert '衣柜可选: 1套（用户明确换装时提供详情）' in text
            assert text.count('outfit_002「居家装」') == 1
            assert 'outfit_001「通勤装」' not in text
            wardrobe_text = '\n'.join(_alyx_presence_prompt_lines(payload, current_text='换成衣柜里的通勤装'))
            assert '- outfit_001「通勤装」' in wardrobe_text
            assert wardrobe_text.count('outfit_002「居家装」') == 1
            assert '当前场景: Alyx 正在客厅和用户聊天 (confidence=0.96)' in text
            assert '- #2 稍后可能一起看电影 (confidence=0.88)' in text
            assert '群聊场景按群共享，私聊按用户隔离' in text
            for required in (
                '#1 当前场景可作事实',
                '#2-3 是按时间排列的待验证假设',
                '新增潜在场景只写下一个连续空槽',
                '结束时用空 text 清除',
                'confidence<0.75、不写入',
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

            assert update_possible_scene(
                user_id='u2', group_id='g1',
                scene={'number': 1, 'text': 'Alyx 已经坐到放映室', 'confidence': 0.97},
                now=started + timedelta(minutes=2),
            )['updated']
            assert get_possible_scenes(user_id='u1', group_id='g1', now=started + timedelta(minutes=3))[0]['text'] == 'Alyx 已经坐到放映室'
            assert get_possible_scenes(user_id='u3', group_id='g2', now=started + timedelta(minutes=3)) == []

            assert update_possible_scene(
                user_id='u1', group_id='',
                scene={'number': 1, 'text': 'Alyx 在私聊里陪 u1', 'confidence': 0.95},
                now=started + timedelta(minutes=3),
            )['updated']
            assert get_possible_scenes(user_id='u2', group_id='', now=started + timedelta(minutes=4)) == []
    finally:
        if old_wardrobe is None:
            os.environ.pop('QQMA_ALYX_WARDROBE_PATH', None)
        else:
            os.environ['QQMA_ALYX_WARDROBE_PATH'] = old_wardrobe
        if old_scene is None:
            os.environ.pop('QQMA_POSSIBLE_SCENE_DB_PATH', None)
        else:
            os.environ['QQMA_POSSIBLE_SCENE_DB_PATH'] = old_scene


def test_legacy_per_user_group_scenes_migrate_once_to_group_scope() -> None:
    old_scene = os.environ.get('QQMA_POSSIBLE_SCENE_DB_PATH')
    try:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'scene.sqlite3'
            os.environ['QQMA_POSSIBLE_SCENE_DB_PATH'] = str(path)
            started = datetime.now(timezone.utc) - timedelta(minutes=10)
            with closing(sqlite3.connect(path)) as con:
                _ensure_possible_scene_schema(con)
                rows = [
                    ('group:g1:user:u1', 1, '旧用户场景', 0.91, started.isoformat(), started.isoformat(), (started + timedelta(hours=12)).isoformat(), 'm1'),
                    ('group:g1:user:u2', 1, '最近的群场景', 0.97, started.isoformat(), (started + timedelta(minutes=2)).isoformat(), (started + timedelta(hours=12)).isoformat(), 'm2'),
                ]
                con.executemany(
                    'INSERT INTO possible_scene(scope, number, text, confidence, created_at, updated_at, expires_at, source_message_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                    rows,
                )
                con.commit()

            migrated = get_possible_scenes(user_id='u3', group_id='g1', now=started + timedelta(minutes=3))
            assert migrated[0]['text'] == '最近的群场景'
            assert update_possible_scene(
                user_id='u3', group_id='g1',
                scene={'number': 1, 'text': '', 'confidence': 0.99},
                now=started + timedelta(minutes=4),
            )['updated']
            assert get_possible_scenes(user_id='u1', group_id='g1', now=started + timedelta(minutes=5)) == []
            with closing(sqlite3.connect(path)) as con:
                assert con.execute("SELECT COUNT(*) FROM possible_scene_scope_migration WHERE scope = 'group:g1'").fetchone()[0] == 1
                assert con.execute("SELECT COUNT(*) FROM possible_scene WHERE scope LIKE 'group:g1:user:%'").fetchone()[0] == 2
    finally:
        if old_scene is None:
            os.environ.pop('QQMA_POSSIBLE_SCENE_DB_PATH', None)
        else:
            os.environ['QQMA_POSSIBLE_SCENE_DB_PATH'] = old_scene


if __name__ == '__main__':
    test_wardrobe_and_scene_state_have_one_prompt_owner()
    test_legacy_per_user_group_scenes_migrate_once_to_group_scope()
    print('PASS: QQMA wardrobe/current outfit/current scene/potential scene injection')
