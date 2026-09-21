from __future__ import annotations

import sys
import os
import tempfile
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qq_agent_service.app.qqma_memory_v2.assemble_qqma_memory_prompt import assemble_front_prompt
from qq_agent_service.app.qqma_memory_v2.build_l1_packet import build_l1_packet_from_contexts, get_possible_scenes, select_l1_prompt_messages, update_possible_scene
from qq_agent_service.app.qqma_memory_v2 import group_recent_context, user_recent_context


def _ts(seconds_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).isoformat()


def _entry(
    text: str,
    *,
    seconds_ago: int,
    source: str = 'user_recent_context',
    role: str = 'user',
    user_id: str = 'u1',
    group_id: str = 'g1',
    message_id: str = '1001',
) -> dict[str, str]:
    return {
        'source': source,
        'role': role,
        'user_id': user_id,
        'group_id': group_id,
        'message_id': message_id,
        'text': text,
        'ts': _ts(seconds_ago),
    }


def test_l1_selects_recent_same_user_and_relevant_old_user_memory() -> None:
    rows = [
        _entry('最近说过先处理任务A，再回来看这个分支。', seconds_ago=120, message_id='2001'),
        _entry('三天前说过 Bosch 工作和 KIT 毕业论文。', seconds_ago=3 * 24 * 3600, message_id='2002'),
        _entry('三天前随口聊了完全无关的午饭。', seconds_ago=3 * 24 * 3600, message_id='2003'),
    ]
    selected = select_l1_prompt_messages(
        rows,
        current_text='Bosch 工作还记得吗，任务A呢',
        current_user_id='u1',
        current_group_id='g1',
    )
    texts = [str(item.get('text') or '') for item in selected]
    assert any('任务A' in text for text in texts), 'L1 should keep recent same-user turn context'
    assert any('Bosch 工作' in text for text in texts), 'L1 should allow old user recent only when it is lexically relevant'
    assert all('午饭' not in text for text in texts), 'L1 must reject stale unrelated same-user chatter'


def test_l1_keeps_the_latest_group_recent_window_without_ttl_filtering() -> None:
    rows = [
        _entry(
            '半小时前群里也提到 Bosch 工作。',
            seconds_ago=30 * 60,
            source='group_recent_context',
            user_id='u2',
            message_id='3001',
        ),
        _entry(
            '刚刚群里提到 Bosch 工作。',
            seconds_ago=60,
            source='group_recent_context',
            user_id='u2',
            message_id='3002',
        ),
    ]
    selected = select_l1_prompt_messages(
        rows,
        current_text='Bosch 工作',
        current_user_id='u1',
        current_group_id='g1',
    )
    texts = [str(item.get('text') or '') for item in selected]
    assert any('刚刚群里' in text for text in texts), 'L1 should keep relevant fresh group context'
    assert any('半小时前' in text for text in texts), 'latest group recent context should not be removed by TTL filtering'


def test_l1_group_recent_window_keeps_only_the_latest_ten_unfiltered_rows() -> None:
    rows = [
        _entry(
            f'群消息 {index}',
            seconds_ago=(12 - index) * 60,
            source='group_recent_context',
            role='assistant' if index % 2 else 'user',
            user_id='bot' if index % 2 else 'u2',
            message_id=str(6000 + index),
        )
        for index in range(12)
    ]
    selected = select_l1_prompt_messages(
        rows,
        current_text='完全无关的新话题',
        current_user_id='u1',
        current_group_id='g1',
    )
    texts = [str(item.get('text') or '') for item in selected]
    assert len(selected) == 10
    assert '群消息 0' not in texts and '群消息 1' not in texts
    assert texts == [f'群消息 {index}' for index in range(2, 12)]
    assert all(item.get('l1_bucket') == 'group_recent_window' for item in selected)


def test_l1_user_recent_assistant_history_only_enters_on_direct_followup() -> None:
    rows = [
        _entry(
            '我刚才说 Bosch 工作可以继续查。',
            seconds_ago=60,
            source='user_recent_context',
            role='assistant',
            user_id='bot',
            message_id='4001',
        )
    ]
    normal = select_l1_prompt_messages(
        rows,
        current_text='Bosch 工作',
        current_user_id='u1',
        current_group_id='g1',
    )
    followup = select_l1_prompt_messages(
        rows,
        current_text='你刚才说 Bosch 工作怎么查',
        current_user_id='u1',
        current_group_id='g1',
    )
    assert not normal, 'assistant history should not enter L1 for ordinary related messages'
    assert followup and followup[0].get('role') == 'assistant', 'assistant history should enter only for direct followup'


def test_l1_group_recent_assistant_history_is_kept_in_latest_window() -> None:
    rows = [
        _entry(
            'Alyx 上一条群回复也属于群聊窗口。',
            seconds_ago=30 * 60,
            source='group_recent_context',
            role='assistant',
            user_id='bot',
            message_id='4002',
        )
    ]
    selected = select_l1_prompt_messages(
        rows,
        current_text='完全无关的新消息',
        current_user_id='u1',
        current_group_id='g1',
    )
    assert selected and selected[0].get('role') == 'assistant'


def test_l1_front_prompt_trusts_selected_ambient_context() -> None:
    packet = build_l1_packet_from_contexts(
        user_id='u1',
        group_id='g1',
        current_text='今天聊点别的',
        user_recent_context={'entries': []},
        group_recent_context={
            'entries': [
                {
                    'role': 'user',
                    'user_id': 'u2',
                    'group_id': 'g1',
                    'message_id': '5001',
                    'text': '一分钟前路过说了一句无关背景。',
                    'ts': _ts(60),
                }
            ]
        },
    )
    assert packet.get('prompt_messages'), 'selector may retain fresh ambient context as a candidate'
    prompt = assemble_front_prompt(
        user_id='u1',
        group_id='g1',
        current_text='今天聊点别的',
        l1_packet=packet,
        recalled_l2=[],
        recalled_l3=[],
    )['prompt_text']
    assert '一分钟前路过' in prompt, 'selected ambient L1 context must survive front rendering'
    assert '【短期记忆】\n- 无' not in prompt


def test_l1_marks_prompt_injected_recent_context_and_skips_it_next_time() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        original_user_root = user_recent_context.get_qqmanager_memory_root
        original_group_root = group_recent_context.get_qqmanager_memory_root
        try:
            user_recent_context.get_qqmanager_memory_root = lambda: root
            group_recent_context.get_qqmanager_memory_root = lambda: root
            user_recent_context.record_user_recent_context(
                'u1', group_id='', scene='private', role='user',
                text='私聊里刚说过只注入一次', message_id='7001',
            )
            group_recent_context.record_group_recent_context(
                'g1', 'u2', role='user', text='群聊里刚说过也只注入一次', message_id='7002',
            )
            first = build_l1_packet_from_contexts(
                user_id='u1', group_id='g1', current_text='换个新话题',
                user_recent_context=user_recent_context.get_user_recent_context('u1', limit=8),
                group_recent_context=group_recent_context.get_group_recent_context('g1', limit=16),
            )
            first_texts = [str(item.get('text') or '') for item in first['prompt_messages']]
            assert '私聊里刚说过只注入一次' in first_texts
            assert '群聊里刚说过也只注入一次' in first_texts
            prompt = assemble_front_prompt(
                user_id='u1', group_id='g1', current_text='换个新话题',
                l1_packet=first, recalled_l2=[], recalled_l3=[],
            )
            injected = prompt['front_prompt']['l1_injected_message_ids']
            assert injected == {'user_recent_context': ['7001'], 'group_recent_context': ['7002']}
            injected_refs = prompt['front_prompt']['l1_injected_message_refs']
            assert injected_refs['user_recent_context'][0]['text'] == '私聊里刚说过只注入一次'
            assert injected_refs['group_recent_context'][0]['text'] == '群聊里刚说过也只注入一次'
            user_recent_context.mark_user_recent_context_prompt_injected('u1', injected_refs['user_recent_context'])
            group_recent_context.mark_group_recent_context_prompt_injected('g1', injected_refs['group_recent_context'])
            second = build_l1_packet_from_contexts(
                user_id='u1', group_id='g1', current_text='下一轮新消息',
                user_recent_context=user_recent_context.get_user_recent_context('u1', limit=8),
                group_recent_context=group_recent_context.get_group_recent_context('g1', limit=16),
            )
            second_texts = [str(item.get('text') or '') for item in second['prompt_messages']]
            assert '私聊里刚说过只注入一次' not in second_texts
            assert '群聊里刚说过也只注入一次' not in second_texts
        finally:
            user_recent_context.get_qqmanager_memory_root = original_user_root
            group_recent_context.get_qqmanager_memory_root = original_group_root


def test_l1_marks_prompt_injected_recent_context_without_message_id() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        original_user_root = user_recent_context.get_qqmanager_memory_root
        original_group_root = group_recent_context.get_qqmanager_memory_root
        try:
            user_recent_context.get_qqmanager_memory_root = lambda: root
            group_recent_context.get_qqmanager_memory_root = lambda: root
            user_recent_context.record_user_recent_context(
                'u1', group_id='', scene='private', role='user',
                text='没有短数字id也只注入一次', message_id='internal-no-prompt-id',
            )
            group_recent_context.record_group_recent_context(
                'g1', 'u2', role='user', text='群聊无短数字id也只注入一次' * 20,
                message_id='internal-no-prompt-id',
            )
            first = build_l1_packet_from_contexts(
                user_id='u1', group_id='g1', current_text='新话题',
                user_recent_context=user_recent_context.get_user_recent_context('u1', limit=8),
                group_recent_context=group_recent_context.get_group_recent_context('g1', limit=16),
            )
            prompt = assemble_front_prompt(
                user_id='u1', group_id='g1', current_text='新话题',
                l1_packet=first, recalled_l2=[], recalled_l3=[],
            )
            assert prompt['front_prompt']['l1_injected_message_ids'] == {'user_recent_context': [], 'group_recent_context': []}
            refs = prompt['front_prompt']['l1_injected_message_refs']
            assert refs['user_recent_context'][0]['text'] == '没有短数字id也只注入一次'
            assert refs['group_recent_context'][0]['text'].startswith('群聊无短数字id也只注入一次')
            assert user_recent_context.mark_user_recent_context_prompt_injected('u1', refs['user_recent_context'])['marked'] == 1
            assert group_recent_context.mark_group_recent_context_prompt_injected('g1', refs['group_recent_context'])['marked'] == 1
            second = build_l1_packet_from_contexts(
                user_id='u1', group_id='g1', current_text='下一轮新消息',
                user_recent_context=user_recent_context.get_user_recent_context('u1', limit=8),
                group_recent_context=group_recent_context.get_group_recent_context('g1', limit=16),
            )
            second_texts = [str(item.get('text') or '') for item in second['prompt_messages']]
            assert '没有短数字id也只注入一次' not in second_texts
            assert not any('群聊无短数字id也只注入一次' in text for text in second_texts)
        finally:
            user_recent_context.get_qqmanager_memory_root = original_user_root
            group_recent_context.get_qqmanager_memory_root = original_group_root


def test_l1_injects_recent_context_image_refs_and_source_facts_once() -> None:
    image_fact = {
        'type': 'qq_chat_image_path',
        'index': 0,
        'path': '/tmp/old-context-image.jpg',
        'source_message_id': '8101',
        'media_ref': 'qq_image:8101:0',
    }
    packet = build_l1_packet_from_contexts(
        user_id='u1', group_id='g1', current_text='换个话题',
        user_recent_context={'entries': []},
        group_recent_context={'entries': [
            {
                'ts': _ts(60), 'role': 'user', 'user_id': 'u2', 'group_id': 'g1',
                'message_id': '8101', 'text': '图片:[media_ref=qq_image:8101:0]',
                'source_facts': [image_fact],
            },
            {
                'ts': _ts(30), 'role': 'user', 'user_id': 'u2', 'group_id': 'g1',
                'message_id': '8102', 'text': '刚才的话题别忘了 图片:[media_ref=qq_image:8102:0]',
                'source_facts': [dict(image_fact, source_message_id='8102', media_ref='qq_image:8102:0')],
            },
        ]},
    )
    assembled = assemble_front_prompt(
        user_id='u1', group_id='g1', current_text='换个话题',
        l1_packet=packet, recalled_l2=[], recalled_l3=[],
    )
    prompt = assembled['prompt_text']
    assert '刚才的话题别忘了' in prompt
    assert '[图片 media_ref=qq_image:8101:0 source_message_id=8101]' in prompt
    assert '[图片 media_ref=qq_image:8102:0 source_message_id=8102]' in prompt
    assert '图片:[media_ref=' not in prompt
    assert '/tmp/old-context-image.jpg' not in prompt
    assert any(item.get('source_facts') for item in packet['group_recent_context'])
    facts = assembled['front_prompt']['l1_image_source_facts']
    assert [item['media_ref'] for item in facts] == ['qq_image:8101:0', 'qq_image:8102:0']
    assert assembled['front_prompt']['l1_injected_message_refs']['group_recent_context'][0]['text'] == '[图片 media_ref=qq_image:8101:0 source_message_id=8101]'


def test_l1_marks_recent_context_image_refs_and_skips_them_next_time() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        original_group_root = group_recent_context.get_qqmanager_memory_root
        try:
            group_recent_context.get_qqmanager_memory_root = lambda: root
            group_recent_context.record_group_recent_context(
                'g1', 'u2', role='user', text='图片:[media_ref=qq_image:8201:0]', message_id='8201',
                source_facts=[{
                    'type': 'qq_chat_image_path', 'index': 0,
                    'path': '/tmp/recent-image-8201.jpg',
                    'source_message_id': '8201', 'media_ref': 'qq_image:8201:0',
                }],
            )
            first = build_l1_packet_from_contexts(
                user_id='u1', group_id='g1', current_text='换个话题',
                user_recent_context={'entries': []},
                group_recent_context=group_recent_context.get_group_recent_context('g1', limit=16),
            )
            assembled = assemble_front_prompt(
                user_id='u1', group_id='g1', current_text='换个话题',
                l1_packet=first, recalled_l2=[], recalled_l3=[],
            )
            assert '[图片 media_ref=qq_image:8201:0 source_message_id=8201]' in assembled['prompt_text']
            refs = assembled['front_prompt']['l1_injected_message_refs']['group_recent_context']
            assert group_recent_context.mark_group_recent_context_prompt_injected('g1', refs)['marked'] == 1
            second = build_l1_packet_from_contexts(
                user_id='u1', group_id='g1', current_text='下一轮',
                user_recent_context={'entries': []},
                group_recent_context=group_recent_context.get_group_recent_context('g1', limit=16),
            )
            assert second['prompt_messages'] == []
        finally:
            group_recent_context.get_qqmanager_memory_root = original_group_root


def test_possible_scene_persists_replaces_and_expires_inside_l1() -> None:
    old_path = os.environ.get('QQMA_POSSIBLE_SCENE_DB_PATH')
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ['QQMA_POSSIBLE_SCENE_DB_PATH'] = str(Path(tmp) / 'scene.sqlite3')
            started = datetime(2026, 8, 11, 6, 0, tzinfo=timezone.utc)
            low = update_possible_scene(user_id='u1', group_id='', scene={'number': 1, 'text': '主人可能在上班', 'confidence': 0.74}, now=started)
            assert not low['updated'] and low['reason'] == 'low_confidence'
            first = update_possible_scene(user_id='u1', group_id='', scene={'number': 1, 'text': '主人正在上班', 'confidence': 0.93}, now=started)
            assert first['updated'] and first['number'] == 1
            invalid_gap = update_possible_scene(user_id='u1', group_id='', scene={'number': 3, 'text': '主人在公司', 'confidence': 0.91}, now=started)
            assert not invalid_gap['updated'] and invalid_gap['reason'] == 'non_contiguous_number'
            second = update_possible_scene(user_id='u1', group_id='', scene={'number': 2, 'text': '主人今晚回家', 'confidence': 0.88}, now=started + timedelta(hours=2))
            assert second['updated'] and len(second['items']) == 2

            scenes = get_possible_scenes(user_id='u1', group_id='', now=started + timedelta(hours=7))
            packet = build_l1_packet_from_contexts(
                user_id='u1',
                group_id='',
                current_text='回来哪里呀',
                user_recent_context={'entries': []},
                group_recent_context={'entries': []},
                possible_scene=scenes,
            )
            prompt = assemble_front_prompt(user_id='u1', group_id='', current_text='回来哪里呀', l1_packet=packet, recalled_l2=[], recalled_l3=[])['prompt_text']
            assert 'possible_scene #1 (confidence=0.93): 主人正在上班' in prompt
            assert 'possible_scene #2 (confidence=0.88): 主人今晚回家' in prompt
            assert prompt.count('【短期记忆】') == 1
            after_first_expiry = get_possible_scenes(user_id='u1', group_id='', now=started + timedelta(hours=13))
            assert after_first_expiry[0]['number'] == 1 and after_first_expiry[0]['text'] == '主人今晚回家'
            assert get_possible_scenes(user_id='u1', group_id='', now=started + timedelta(hours=15)) == []
    finally:
        if old_path is None:
            os.environ.pop('QQMA_POSSIBLE_SCENE_DB_PATH', None)
        else:
            os.environ['QQMA_POSSIBLE_SCENE_DB_PATH'] = old_path


def main() -> None:
    test_l1_selects_recent_same_user_and_relevant_old_user_memory()
    test_l1_keeps_the_latest_group_recent_window_without_ttl_filtering()
    test_l1_group_recent_window_keeps_only_the_latest_ten_unfiltered_rows()
    test_l1_user_recent_assistant_history_only_enters_on_direct_followup()
    test_l1_group_recent_assistant_history_is_kept_in_latest_window()
    test_l1_front_prompt_trusts_selected_ambient_context()
    test_l1_marks_prompt_injected_recent_context_and_skips_it_next_time()
    test_l1_marks_prompt_injected_recent_context_without_message_id()
    test_l1_injects_recent_context_image_refs_and_source_facts_once()
    test_l1_marks_recent_context_image_refs_and_skips_them_next_time()
    test_possible_scene_persists_replaces_and_expires_inside_l1()
    print('ok')


if __name__ == '__main__':
    main()
