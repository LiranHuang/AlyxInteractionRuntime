#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.app import openclaw_persistent_backend as backend


def test_normal_qqma_turn_keeps_extra_system_prompt_without_runtime_hint_block() -> None:
    payload = {
        'task_type': 'chat',
        'current_user_message': '检查一下这张图',
        'current_speaker': {'user_id': '534612161'},
        'source_facts': [{'type': 'qq_chat_image_path', 'path': '/tmp/a.jpg'}],
    }
    req = backend._build_worker_request(payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    assert '检查一下这张图' in req['message']
    assert '【QQMA运行提示】' not in req['message']
    assert 'Current message has qq_chat_image_path source_facts' not in req['message']
    assert 'extra_system_prompt' in req
    assert 'Output contract for QQMA' in req['extra_system_prompt']


def test_machine_tasks_keep_narrow_system_prompt() -> None:
    join_prompt = backend._extra_system_prompt_for_payload({'task_type': 'join_request_review'})
    runner_prompt = backend._extra_system_prompt_for_payload({'task_type': 'qqma_recharge_dispatch'})
    assert 'join-request review helper' in join_prompt
    assert 'QQMA recharge runner-control task' in runner_prompt


if __name__ == '__main__':
    test_normal_qqma_turn_keeps_extra_system_prompt_without_runtime_hint_block()
    test_machine_tasks_keep_narrow_system_prompt()
    print('ok')
