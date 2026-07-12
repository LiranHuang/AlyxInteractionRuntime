#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.app import openclaw_persistent_backend as backend


def test_image_qqma_turn_is_final_reply_only() -> None:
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
    assert 'extra_system_prompt' not in req
    assert 'source_reply_delivery_mode' not in req
    assert backend._extra_system_prompt_for_payload(payload) == ''


def test_normal_qqma_turn_uses_only_minimal_autonomous_interim_system_prompt() -> None:
    payload = {
        'task_type': 'chat',
        'current_user_message': '检查一下配置',
        'current_speaker': {'user_id': '534612161'},
    }
    req = backend._build_worker_request(payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    prompt = req['extra_system_prompt']
    assert prompt == backend.QQMA_AUTONOMOUS_TOOL_INTERIM_SYSTEM_PROMPT
    assert req['source_reply_delivery_mode'] == 'message_tool_only'
    assert 'QQMA dual-output contract' in prompt
    assert 'message(action="send")' in prompt
    assert 'not fixed canned phrases' in prompt
    assert 'Sticker contract for QQMA' not in prompt
    assert backend._extra_system_prompt_for_payload(payload) == backend.QQMA_AUTONOMOUS_TOOL_INTERIM_SYSTEM_PROMPT


def test_machine_tasks_keep_narrow_system_prompt() -> None:
    join_prompt = backend._extra_system_prompt_for_payload({'task_type': 'join_request_review'})
    runner_prompt = backend._extra_system_prompt_for_payload({'task_type': 'qqma_recharge_dispatch'})
    main_control_prompt = backend._extra_system_prompt_for_payload({
        'task_type': 'qqma_recharge_dispatch',
        'recharge_prompt_mode': 'qqma_main_control_runner_ocr_v1',
    })
    assert 'join-request review helper' in join_prompt
    assert 'Recharge tool-loop only' in runner_prompt
    assert 'Runner local OCR/vision owns the normal purchase flow' in runner_prompt
    assert 'status=needs_qqma_intervention' in runner_prompt
    assert 'QQMA is the main controller for this recharge flow inside one session.' in main_control_prompt
    assert 'QQMA must not write or invent bash/python/shell code' in main_control_prompt
    assert 'advance_runner is a single-return tool' in main_control_prompt
    assert 'must auto-return a fresh OCR/page-truth follow-up in the same tool response' in main_control_prompt
    assert 'A macro execution acknowledgement is never a completion signal.' in main_control_prompt
    assert 'Only finish with NO_REPLY after a tool result explicitly says terminal=true' in main_control_prompt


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
    assert 'Recharge tool-loop only' in req['extra_system_prompt']


if __name__ == '__main__':
    test_image_qqma_turn_is_final_reply_only()
    test_normal_qqma_turn_uses_only_minimal_autonomous_interim_system_prompt()
    test_machine_tasks_keep_narrow_system_prompt()
    test_recharge_payload_bypasses_normal_context_wrapping()
    print('ok')
