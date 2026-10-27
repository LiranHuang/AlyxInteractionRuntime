#!/usr/bin/env python3
from __future__ import annotations

import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from qqa_plugin_sdk import PluginContext, PluginServices
from qq_agent_service.app.plugin_service_adapters import MemoryServiceAdapter
from plugins.persona_progression.plugin import PersonaProgressionPlugin, QQMA_PROMPT_FRAGMENTS_OPERATION
from qq_agent_service.app import qqma_session_mirror
from qq_agent_service.app.openclaw_persistent_backend import _message_text_for_payload
from plugins.persona_progression.wardrobe import (
    OWNER_USER_ID,
    add_outfit,
    apply_wardrobe_update,
    get_wardrobe_state,
    set_current_outfit,
)


def _presence_fragment(payload: dict, *, current_text: str) -> dict:
    decision = PersonaProgressionPlugin(services=PluginServices(memory=MemoryServiceAdapter())).on_message(PluginContext.from_legacy('', {
        '_qqa_internal_operation': QQMA_PROMPT_FRAGMENTS_OPERATION,
        '_qqa_internal_payload': {
            'user_id': str((payload.get('current_speaker') or {}).get('user_id') or ''),
            'group_id': str((payload.get('current_speaker') or {}).get('group_id') or ''),
            'current_text': current_text,
            'task_type': str(payload.get('task_type') or ''),
        },
    })).payload['decision']
    fragments = decision['fragments']
    assert len(fragments) == 1
    return {**fragments[0], 'owner': 'persona_progression', 'manifest_position': 0}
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
            fragment = _presence_fragment(payload, current_text=payload['current_user_message'])
            text = '\n'.join(fragment['lines'])
            assert text.count('【Alyx服饰与场景】') == 1
            assert '当前服饰: outfit_002「居家装」' in text
            assert '衣柜可选: 1套（用户明确换装时提供详情）' in text
            assert text.count('outfit_002「居家装」') == 1
            assert 'outfit_001「通勤装」' not in text
            wardrobe_text = '\n'.join(_presence_fragment(payload, current_text='换成衣柜里的通勤装')['lines'])
            assert '- outfit_001「通勤装」' in wardrobe_text
            assert wardrobe_text.count('outfit_002「居家装」') == 1
            assert '当前场景: Alyx 正在客厅和用户聊天 (confidence=0.96)' in text
            assert '- #2 稍后可能一起看电影 (confidence=0.88)' in text
            assert 'scene群共享/私聊隔离' in text
            for required in (
                '#1事实', '#2-3时序待验', '新增写下一连续空槽',
                '空text清除', 'confidence<0.75不写',
            ):
                assert required in text

            payload['plugin_prompt_fragments'] = [fragment]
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
            assert sum(1 for block in blocks if block.get('block_id') == 'plugin:alyx_presence') == 1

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


def test_memory_service_adapter_writes_and_reads_scene_scope() -> None:
    old_scene = os.environ.get('QQMA_POSSIBLE_SCENE_DB_PATH')
    try:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'scene.sqlite3'
            os.environ['QQMA_POSSIBLE_SCENE_DB_PATH'] = str(path)
            memory = MemoryServiceAdapter()

            group = memory.update_possible_scene(
                user_id='u1', group_id='g1',
                scene={'number': 1, 'text': '群共享场景', 'confidence': 0.96},
                source_message_id='source-group',
            )
            private = memory.update_possible_scene(
                user_id='u1', group_id='',
                scene={'number': 1, 'text': 'u1 私聊场景', 'confidence': 0.95},
                source_message_id='source-private',
            )

            assert group['updated'] and private['updated']
            assert memory.get_possible_scenes(user_id='u2', group_id='g1')[0]['text'] == '群共享场景'
            assert memory.get_possible_scenes(user_id='u1', group_id='')[0]['text'] == 'u1 私聊场景'
            assert memory.get_possible_scenes(user_id='u2', group_id='') == []
            with closing(sqlite3.connect(path)) as con:
                rows = con.execute(
                    'SELECT scope, source_message_id FROM possible_scene ORDER BY scope'
                ).fetchall()
            assert rows == [
                ('group:g1', 'source-group'),
                ('private:u1', 'source-private'),
            ]
    finally:
        if old_scene is None:
            os.environ.pop('QQMA_POSSIBLE_SCENE_DB_PATH', None)
        else:
            os.environ['QQMA_POSSIBLE_SCENE_DB_PATH'] = old_scene


def test_add_and_set_current_is_atomic_idempotent_and_owner_authorized() -> None:
    old_wardrobe = os.environ.get('QQMA_ALYX_WARDROBE_PATH')
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ['QQMA_ALYX_WARDROBE_PATH'] = str(Path(tmp) / 'wardrobe.json')
            add_outfit(
                name='通勤装', prompt='墨绿色百褶裙和白色毛衣',
                approved_by_user_id=OWNER_USER_ID, approval_source_message_id='m1',
            )
            command = {
                'action': 'add_and_set_current', 'name': '雪白夜宴黑丝装',
                'prompt': '白色露肩荷叶边短裙，搭配薄透黑丝和黑色一字扣高跟鞋',
            }
            applied = apply_wardrobe_update(
                update=command, approved_by_user_id=OWNER_USER_ID,
                approval_source_message_id='94995638',
            )
            assert applied['updated'] and applied['outfit_id'] == 'outfit_002'
            assert get_wardrobe_state()['current_outfit_id'] == 'outfit_002'
            replayed = apply_wardrobe_update(
                update=command, approved_by_user_id=OWNER_USER_ID,
                approval_source_message_id='94995638',
            )
            assert replayed['updated'] and replayed['action'] == 'set_existing_current'
            assert len(get_wardrobe_state()['outfits']) == 2
            denied = apply_wardrobe_update(
                update={'action': 'set_current', 'id': 'outfit_001'},
                approved_by_user_id='10000', approval_source_message_id='x',
            )
            assert denied == {'updated': False, 'reason': 'unauthorized_approver'}
    finally:
        if old_wardrobe is None:
            os.environ.pop('QQMA_ALYX_WARDROBE_PATH', None)
        else:
            os.environ['QQMA_ALYX_WARDROBE_PATH'] = old_wardrobe


def test_mirror_applies_scene_and_wardrobe_from_one_normalized_output() -> None:
    old_wardrobe = os.environ.get('QQMA_ALYX_WARDROBE_PATH')
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ['QQMA_ALYX_WARDROBE_PATH'] = str(Path(tmp) / 'wardrobe.json')
            add_outfit(
                name='通勤装', prompt='墨绿色百褶裙和白色毛衣',
                approved_by_user_id=OWNER_USER_ID, approval_source_message_id='m1',
            )
            metadata = {
                'scene': {
                    'number': 1, 'text': '暖色休息厅帘幕旁', 'confidence': 0.98,
                    'outfit': {
                        'action': 'add_and_set_current', 'name': '雪白夜宴黑丝装',
                        'prompt': '白色露肩荷叶边短裙，搭配薄透黑丝和黑色一字扣高跟鞋',
                    },
                },
                'affinity': {},
            }
            def target_projection(plugin, operation, payload):
                if operation == 'persona_progression.apply_qqma_possible_scene_metadata.v1':
                    return {'outcome': 'applied', 'result': update_possible_scene(**payload)}
                if operation == 'persona_progression.apply_qqma_wardrobe_metadata.v1':
                    return {'outcome': 'applied', 'result': apply_wardrobe_update(
                        update=payload['update'],
                        approved_by_user_id=payload['approved_by_user_id'],
                        approval_source_message_id=payload['approval_source_message_id'],
                    )}
                raise AssertionError((plugin, operation, payload))

            with patch.object(qqma_session_mirror, 'request_plugin_decision', side_effect=target_projection), patch.object(
                qqma_session_mirror, '_apply_output_affinity', return_value={'updated': False, 'reason': 'test'},
            ):
                result = qqma_session_mirror._apply_output_profile_metadata(
                    metadata,
                    {'route_key': 'group:111840729', 'session_id': 's', 'group_id': '111840729'},
                    {'id': 'resp-test'}, OWNER_USER_ID, '94995638',
                )
            assert result['scene']['updated']
            assert result['wardrobe']['updated']
            assert result['wardrobe']['outfit_id'] == 'outfit_002'
            assert get_wardrobe_state()['current_outfit_id'] == 'outfit_002'
    finally:
        if old_wardrobe is None:
            os.environ.pop('QQMA_ALYX_WARDROBE_PATH', None)
        else:
            os.environ['QQMA_ALYX_WARDROBE_PATH'] = old_wardrobe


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
    test_memory_service_adapter_writes_and_reads_scene_scope()
    test_legacy_per_user_group_scenes_migrate_once_to_group_scope()
    print('PASS: QQMA wardrobe/current outfit/current scene/potential scene injection')
