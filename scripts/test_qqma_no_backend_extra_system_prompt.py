#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from qq_agent_service.app import openclaw_persistent_backend as backend


def test_normal_qqma_turn_restores_backend_runtime_hint() -> None:
    payload = {
        'task_type': 'chat',
        'current_user_message': '检查一下这张图',
        'current_speaker': {'user_id': '534612161'},
        'source_facts': [{'type': 'qq_chat_image_path', 'path': '/tmp/a.jpg'}],
    }
    req = backend._build_worker_request(payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    assert '【QQMA运行提示】' in req['message']
    assert 'Current message has qq_chat_image_path source_facts' in req['message']
    assert '检查一下这张图' in req['message']
    assert 'extra_system_prompt' in req


def test_qqma_prompt_accepts_runtime_hint_block() -> None:
    prompt = '/home/leon/OpenClawWorkspaces/QQManagerAgent/AGENTS.md'
    text = Path(prompt).read_text(encoding='utf-8')
    assert '## Runtime Task Hints' in text
    assert 'ordinary message body under `【QQMA运行提示】`' in text
    assert 'For `observed_group_chat`, default to `NO_REPLY`' in text or 'For `observed_group_chat`, default to `NO_REPLY`.' in text
    assert 'For image `source_facts`, inspect image content' in text


def test_machine_tasks_keep_narrow_system_prompt() -> None:
    join_prompt = backend._extra_system_prompt_for_payload({'task_type': 'join_request_review'})
    runner_prompt = backend._extra_system_prompt_for_payload({'task_type': 'qqma_recharge_dispatch'})
    assert 'join-request review helper' in join_prompt
    assert 'QQMA recharge runner-control task' in runner_prompt


if __name__ == '__main__':
    test_normal_qqma_turn_restores_backend_runtime_hint()
    test_qqma_prompt_accepts_runtime_hint_block()
    test_machine_tasks_keep_narrow_system_prompt()
    print('ok')
