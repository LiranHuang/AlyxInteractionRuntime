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
    assert 'QQMA recharge controller task' in runner_prompt
    assert 'dedicated minimal recharge prompt' in runner_prompt
    assert 'do not read full reports' in runner_prompt
    assert '已学充值经验' in runner_prompt


def test_recharge_payload_bypasses_normal_context_wrapping() -> None:
    payload = {
        'task_type': 'qqma_recharge_dispatch',
        'current_user_message': '【QQMA recharge minimal task v1】\ncommand_path: /tmp/cmd.json',
        'current_speaker': {'user_id': '534612161', 'nickname': 'Leon'},
        'user_profile_context': {'user_id': '534612161', 'summary': 'should not appear'},
        'quoted_context': {'present': True, 'text': 'quoted should not appear'},
    }
    req = backend._build_worker_request(payload, 45, 'agent:qqmanageragent:recharge', False, 'test', {'timeout_seconds': 45})
    assert req['message'] == payload['current_user_message']
    assert '【当前发言人】' not in req['message']
    assert 'should not appear' not in req['message']
    assert 'quoted should not appear' not in req['message']
    assert 'dedicated minimal recharge prompt' in req['extra_system_prompt']


if __name__ == '__main__':
    test_normal_qqma_turn_keeps_extra_system_prompt_without_runtime_hint_block()
    test_machine_tasks_keep_narrow_system_prompt()
    test_recharge_payload_bypasses_normal_context_wrapping()
    print('ok')
