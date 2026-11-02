#!/usr/bin/env python3
from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
from pathlib import Path

from alyx_interaction_runtime.app import openclaw_persistent_backend as backend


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


def test_normal_qqma_turn_does_not_enable_ambient_tools() -> None:
    payload = {
        'task_type': 'chat',
        'current_user_message': '检查一下配置',
        'current_speaker': {'user_id': '534612161'},
    }
    req = backend._build_worker_request(payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    assert 'extra_system_prompt' not in req
    assert 'source_reply_delivery_mode' not in req
    assert backend._extra_system_prompt_for_payload(payload) == ''


def test_upstream_private_identity_crosses_real_worker_boundary() -> None:
    payload = {
        'task_type': 'chat',
        'current_user_message': '记住我喜欢蓝色',
        'user': {'user_id': 'user-100', 'role': 'user'},
        'group': {'group_id': '', 'allowed': True},
        'current_speaker': {'user_id': 'user-100'},
        '_openclaw_ingress': {
            'user_trigger': True,
            'transport': 'qqbot',
            'account_id': 'bot-account',
            'user_id': 'user-100',
            'group_id': '',
        },
    }
    req = backend._build_worker_request(
        payload, 45, 'agent:qqmanageragent:qqbot:direct:user-100', False, 'test', {'timeout_seconds': 45},
    )
    assert req['openclaw_identity'] == {
        'channel': 'webchat',
        'source_channel': 'qqbot',
        'source_transport': 'qqbot',
        'chat_type': 'direct',
        'to': 'user-100',
        'peer_id': 'user-100',
        'sender_id': 'user-100',
        'source_account_id': 'bot-account',
    }

    script = f"""
import {{ runFlow }} from {json.dumps(backend.WORKER_PATH.as_uri())};
const request = JSON.parse(process.env.QQMA_TEST_REQUEST);
const calls = [];
const caller = async (method, params) => {{
  calls.push({{ method, params }});
  if (method === 'agent') return {{ runId: 'identity-test-run' }};
  return null;
}};
await runFlow(caller, request);
process.stdout.write(JSON.stringify(calls));
"""
    env = dict(os.environ)
    env['QQMA_TEST_REQUEST'] = json.dumps({**req, 'submit_only': True})
    completed = subprocess.run(
        ['node', '--input-type=module', '-e', script], env=env, text=True, capture_output=True, check=False,
    )
    assert completed.returncode == 0, completed.stderr
    calls = json.loads(completed.stdout)
    params = next(call['params'] for call in calls if call['method'] == 'agent')
    assert params['sessionKey'] == 'agent:qqmanageragent:qqbot:direct:user-100'
    assert params['channel'] == 'webchat'
    assert params['to'] == 'user-100'
    assert 'accountId' not in params
    assert 'groupId' not in params


def test_upstream_group_identity_uses_group_scope_and_sender_remains_explicit() -> None:
    payload = {
        'task_type': 'chat',
        'current_user_message': '群聊消息',
        'user': {'user_id': 'sender-200', 'role': 'user'},
        'group': {'group_id': 'group-300', 'allowed': True},
        '_openclaw_ingress': {'user_trigger': True, 'account_id': 'bot-account'},
    }
    req = backend._build_worker_request(
        payload, 45, 'agent:qqmanageragent:qqbot:group:group-300', False, 'test', {'timeout_seconds': 45},
    )
    assert req['openclaw_identity']['chat_type'] == 'group'
    assert req['openclaw_identity']['to'] == 'group-300'
    assert req['openclaw_identity']['group_id'] == 'group-300'
    assert req['openclaw_identity']['sender_id'] == 'sender-200'


def test_machine_payload_does_not_impersonate_user_ingress() -> None:
    payload = {
        'task_type': 'qqma_recharge_dispatch',
        'current_user_message': 'machine task',
        'user': {'user_id': 'user-100', 'role': 'user'},
        'group': {'group_id': '', 'allowed': True},
    }
    req = backend._build_worker_request(
        payload, 45, 'agent:qqmanageragent:qqbot:direct:user-100', False, 'test', {'timeout_seconds': 45},
    )
    assert 'openclaw_identity' not in req


def test_snowluma_self_id_is_not_forwarded_as_qqbot_account() -> None:
    payload = {
        'task_type': 'chat',
        'current_user_message': '普通私聊',
        'user': {'user_id': '10001', 'role': 'user'},
        'group': {'group_id': '', 'allowed': True},
        '_openclaw_ingress': {
            'user_trigger': True,
            'transport': 'snowluma',
            'account_id': '2267236706',
        },
    }
    req = backend._build_worker_request(
        payload, 45, 'agent:qqmanageragent:qqbot:direct:10001', False, 'test', {'timeout_seconds': 45},
    )
    assert req['openclaw_identity']['channel'] == 'webchat'
    assert req['openclaw_identity']['source_channel'] == 'qqbot'
    assert req['openclaw_identity']['source_transport'] == 'snowluma'
    assert 'source_account_id' not in req['openclaw_identity']


def test_capability_wording_does_not_enable_unrelated_tool_calls() -> None:
    payload = {
        'task_type': 'chat',
        'current_user_message': '普通聊天：说说你能做什么，不要测试 ClawHub capability。',
        'current_speaker': {'user_id': '534612161'},
    }
    req = backend._build_worker_request(payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    assert 'extra_system_prompt' not in req
    assert 'source_reply_delivery_mode' not in req
    assert 'tools_allow' not in req


def test_gateway_worker_cannot_forward_message_tool_only_mode() -> None:
    worker = (backend.BASE / 'node_helpers/openclaw_gateway_worker.js').read_text(encoding='utf-8')
    assert 'agentParams.sourceReplyDeliveryMode' not in worker


def test_segmented_reply_wording_does_not_enable_message_tool_or_clawhub() -> None:
    payload = {
        'task_type': 'chat',
        'current_user_message': '测试一下，你现在分段回复我消息，包括两个短回复+一个final answer',
        'current_speaker': {'user_id': '534612161'},
    }
    req = backend._build_worker_request(payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    assert 'source_reply_delivery_mode' not in req
    assert 'extra_system_prompt' not in req


def test_machine_tasks_keep_narrow_system_prompt() -> None:
    join_prompt = backend._extra_system_prompt_for_payload({'task_type': 'join_request_review'})
    runner_prompt = backend._extra_system_prompt_for_payload({'task_type': 'qqma_recharge_dispatch'})
    catalog_prompt = backend._extra_system_prompt_for_payload({'task_type': 'arsenal_catalog_update_dispatch'})
    main_control_prompt = backend._extra_system_prompt_for_payload({
        'task_type': 'qqma_recharge_dispatch',
        'recharge_prompt_mode': 'qqma_main_control_runner_vision_v1',
    })
    assert 'join-request review helper' in join_prompt
    assert 'Recharge tool-loop only' in runner_prompt
    assert 'Runner local OCR/vision owns the normal purchase flow' in runner_prompt
    assert 'status=needs_qqma_intervention' in runner_prompt
    assert 'QQMA decides the next action in this session' in main_control_prompt
    assert 'Only tool: qqma_recharge_action' in main_control_prompt
    assert 'call qqma_recharge_action directly' in main_control_prompt
    assert 'No image tool, action JSON, shell, or command_path.' in main_control_prompt
    assert 'runner executes and returns fresh screenshots/tool guidance' in main_control_prompt
    assert len(main_control_prompt) < 420
    assert 'sole coordinate-reading rule' in catalog_prompt
    assert 'Click recovery contract' in catalog_prompt
    assert 'do not correct or retry within this run' not in catalog_prompt
    assert 'preceding row' not in catalog_prompt
    assert 'row label below a control' not in catalog_prompt
    assert '1 top-left' not in catalog_prompt
    assert 'QQMA never submits an inventory' in catalog_prompt
    assert 'observe_shop_viewport' not in catalog_prompt
    assert 'product_evidence_key' not in catalog_prompt
    assert 'backend independently maintains and audits its private OCR ledger' in catalog_prompt
    assert 'coordinate_click cannot open products' in catalog_prompt
    assert 'including the model-selected rail' in catalog_prompt
    assert 'Tool-result text intentionally omits page_type' in catalog_prompt
    assert 'waiting observes loading/blank transitions or refreshes a frame required by rejection recovery' in catalog_prompt
    assert 'nonterminal backend rejection does not end the task' in catalog_prompt
    assert 'no price marker, occluded/partial price, or uncertain USD/gold/free status -> click detail first' not in catalog_prompt
    assert 'coordinate_click' in catalog_prompt
    assert 'close_page' not in catalog_prompt
    assert 'back_to_shop' not in catalog_prompt
    assert 'Allowed tool: arsenal_catalog_action' in catalog_prompt
    assert 'recording_product is an action inside that tool, never a top-level tool' in catalog_prompt
    assert 'Backend binds the latest capture/grid' in catalog_prompt
    assert 'Allowed tools: arsenal_catalog_action and recording_product' not in catalog_prompt
    assert 'A reason is not a substitute for recording_product' in catalog_prompt
    assert 'Follow each tool variant schema for its fields' in catalog_prompt
    assert 'coordinate_click is for non-product controls' in catalog_prompt
    assert 'open_product_detail is the only shop product-card action' in catalog_prompt
    assert 'nonzero integer wheel_delta within [-1800,1800]' in catalog_prompt
    assert 'small positive steps (e.g. +240)' in catalog_prompt
    assert 'scroll_store accepts action+page_type+wheel_delta=-1800' not in catalog_prompt
    assert 'actual QQMA page class' in catalog_prompt
    assert 'target_type=shop_category' not in catalog_prompt
    assert 'grid_json=当前工具回包 page.capture.visual_grid.grid_json' not in catalog_prompt
    assert 'Before opening a product card, its visible title and USD price must both be readable' not in catalog_prompt
    assert 'NO_REPLY' not in catalog_prompt
    assert 'visual_judgment' not in catalog_prompt
    assert 'grid_cell_selection' not in catalog_prompt
    assert 'clean image' not in catalog_prompt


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


def test_recharge_main_control_worker_request_uses_real_internal_tool_allowlist() -> None:
    payload = {
        'task_type': 'qqma_recharge_dispatch',
        'recharge_prompt_mode': 'qqma_main_control_runner_vision_v1',
        'current_user_message': '【QQMA recharge main-control task v1】',
        'current_speaker': {'user_id': '534612161'},
    }
    req = backend._build_worker_request(payload, 45, 'agent:qqmanageragent:recharge', False, 'test', {'timeout_seconds': 45})
    assert req['agent_id'] == backend.QQMA_RECHARGE_MAIN_CONTROL_AGENT_ID
    assert 'tools_allow' not in req


def test_arsenal_catalog_worker_request_restricts_runtime_tools() -> None:
    payload = {
        'task_type': 'arsenal_catalog_update_dispatch',
        'recharge_prompt_mode': 'qqma_main_control_runner_vision_v1',
        'current_user_message': '【QQMA arsenal catalog update task v2】',
        'current_speaker': {'user_id': '534612161'},
    }
    req = backend._build_worker_request(
        payload, 45, 'agent:qqmanageragent:arsenal-catalog-update:test', False, 'test', {'timeout_seconds': 45},
    )
    assert req['agent_id'] == backend.QQMA_RECHARGE_MAIN_CONTROL_AGENT_ID
    assert 'tools_allow' not in req
    worker_source = backend.WORKER_PATH.read_text(encoding='utf-8')
    runner_source = (backend.WORKER_PATH.parents[1] / 'app/arsenal_catalog_update_runner.py').read_text(encoding='utf-8')
    assert "'operator.admin'" in worker_source
    assert "caller('sessions.create'" not in worker_source
    assert "caller('sessions.patch'" not in worker_source
    assert 'inheritedToolAllow: toolsAllow' not in worker_source
    assert 'agentParams.toolsAllow' not in worker_source
    assert "worker_tools_allow_requested" in worker_source
    assert "direct_agent_tool_registry" in worker_source
    assert "active_agent_session_key('subagent:arsenal-catalog-update')" not in runner_source
    plugin_manifest = (backend.WORKER_PATH.parents[2] / 'plugins/qqma-recharge-action/openclaw.plugin.json').read_text(encoding='utf-8')
    assert '"arsenal_catalog_action"' in plugin_manifest


def test_direct_catalog_request_crosses_worker_boundary_without_subagent_tools_allow() -> None:
    payload = {
        'task_type': 'arsenal_catalog_update_dispatch',
        'current_user_message': '【QQMA arsenal catalog update task v2】',
        'current_speaker': {'user_id': '534612161'},
    }
    request = backend._build_worker_request(
        payload, 45, 'agent:qqmanageragent:arsenal-catalog-update', False, 'test', {'timeout_seconds': 45},
    )
    manifest = json.loads((backend.WORKER_PATH.parents[2] / 'plugins/qqma-recharge-action/openclaw.plugin.json').read_text(encoding='utf-8'))
    assert 'arsenal_catalog_action' in manifest['contracts']['tools']
    assert 'tools_allow' not in request

    # Exercise the real runFlow boundary. A gateway that receives either the
    # old request field or subagent-only agent parameter must reject it.
    script = f"""
import {{ runFlow }} from {json.dumps(backend.WORKER_PATH.as_uri())};
const request = JSON.parse(process.env.QQMA_TEST_REQUEST);
const calls = [];
const caller = async (method, params) => {{
  calls.push({{ method, params }});
  if (method === 'agent') {{
    if ('toolsAllow' in params || 'tools_allow' in params) throw new Error('tools_allow_requires_subagent_session');
    return {{ runId: 'test-run' }};
  }}
  return null;
}};
await runFlow(caller, request);
process.stdout.write(JSON.stringify(calls));
"""
    env = {**os.environ, 'QQMA_TEST_REQUEST': json.dumps(request)}
    result = subprocess.run(
        ['node', '--input-type=module', '--eval', script],
        cwd=backend.WORKER_PATH.parents[2], env=env, capture_output=True, text=True, check=True,
    )
    calls = json.loads(result.stdout)
    agent_call = next(call for call in calls if call['method'] == 'agent')
    assert 'toolsAllow' not in agent_call['params']
    assert agent_call['params']['agentId'] == 'qqmanageragent'


def test_recharge_dispatch_with_initial_screenshot_forces_direct_image_attachment_on_first_submit() -> None:
    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / 'first.png'
        image.write_bytes(b'png')
        payload = {
            'task_type': 'qqma_recharge_dispatch',
            'recharge_prompt_mode': 'qqma_main_control_runner_vision_v1',
            'current_user_message': '【QQMA recharge main-control task v1】',
            'current_speaker': {'user_id': '534612161'},
            'source_facts': [{'type': 'qq_chat_image_path', 'path': str(image), 'name': image.name, 'mimeType': 'image/png'}],
        }
        req = backend._build_worker_request(payload, 45, 'agent:qqmanageragent:recharge:first-submit', False, 'test', {'timeout_seconds': 45})

    assert req['image_input_mode'] == 'model_direct'
    assert len(req.get('attachments') or []) == 1
    assert req['attachments'][0]['type'] == 'image'
    assert req['attachments'][0]['mimeType'] == 'image/png'
    assert req['attachments'][0]['fileName'] == 'first.png'
    assert req['attachments'][0]['content'] == 'cG5n'
    assert 'images' not in req
    assert 'image_tool_sources' not in req


def test_catalog_dispatch_attaches_only_the_latest_current_grid_image() -> None:
    with tempfile.TemporaryDirectory() as td:
        clean = Path(td) / 'clean.png'
        first_grid = Path(td) / 'first-grid.png'
        latest_grid = Path(td) / 'latest-grid.png'
        clean.write_bytes(b'clean')
        first_grid.write_bytes(b'first-grid')
        latest_grid.write_bytes(b'latest-grid')
        payload = {
            'task_type': 'arsenal_catalog_update_dispatch',
            'current_user_message': '【QQMA arsenal catalog update task v2】',
            'source_facts': [
                {'type': 'qq_chat_image_path', 'path': str(clean), 'name': clean.name, 'mimeType': 'image/png', 'role': 'legacy_clean'},
                {'type': 'qq_chat_image_path', 'path': str(clean), 'name': clean.name, 'mimeType': 'image/png', 'role': 'legacy_clean'},
                {'type': 'qq_chat_image_path', 'path': str(clean), 'name': clean.name, 'mimeType': 'image/png', 'role': 'legacy_clean'},
                {'type': 'qq_chat_image_path', 'path': str(clean), 'name': clean.name, 'mimeType': 'image/png', 'role': 'legacy_clean'},
                {'type': 'qq_chat_image_path', 'path': str(first_grid), 'name': first_grid.name, 'mimeType': 'image/png', 'role': 'grid_cell_selection'},
                {'type': 'qq_chat_image_path', 'path': str(latest_grid), 'name': latest_grid.name, 'mimeType': 'image/png', 'role': 'grid_cell_selection'},
            ],
            'attachments': [
                {'type': 'qq_chat_image_path', 'path': str(clean), 'name': clean.name, 'mimeType': 'image/png', 'role': 'legacy_clean'},
            ],
        }
        req = backend._build_worker_request(
            payload, 45, 'agent:qqmanageragent:arsenal-catalog-update:first-submit', False, 'test', {'timeout_seconds': 45},
        )

    assert req['image_input_mode'] == 'model_direct'
    assert [item['fileName'] for item in req.get('attachments') or []] == ['latest-grid.png']
    assert [item['path'] for item in req['source_facts']] == [str(latest_grid)]
    assert 'image_tool_sources' not in req


def test_recharge_direct_image_attachment_compresses_large_grid_for_inline_delivery() -> None:
    from PIL import Image

    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / 'grid.png'
        img = Image.new('RGB', (96, 96))
        pixels = img.load()
        for y in range(96):
            for x in range(96):
                pixels[x, y] = ((x * 13 + y * 7) % 256, (x * 3 + y * 17) % 256, (x * 29 + y * 5) % 256)
        img.save(image, 'PNG')
        original_bytes = image.read_bytes()
        original_limit = backend._DIRECT_IMAGE_INLINE_MAX_BYTES
        try:
            backend._DIRECT_IMAGE_INLINE_MAX_BYTES = 256
            payload = {
                'task_type': 'qqma_recharge_dispatch',
                'recharge_prompt_mode': 'qqma_main_control_runner_vision_v1',
                'current_user_message': '【QQMA recharge main-control task v1】',
                'source_facts': [{'type': 'qq_chat_image_path', 'path': str(image), 'name': image.name, 'mimeType': 'image/png'}],
            }
            req = backend._build_worker_request(payload, 45, 'agent:qqmanageragent:recharge:grid-inline', False, 'test', {'timeout_seconds': 45})
        finally:
            backend._DIRECT_IMAGE_INLINE_MAX_BYTES = original_limit

    attachment = req['attachments'][0]
    assert attachment['mimeType'] == 'image/jpeg'
    assert attachment['fileName'] == 'grid.inline.jpg'
    assert base64.b64decode(attachment['content']) != original_bytes


if __name__ == '__main__':
    test_image_qqma_turn_is_final_reply_only()
    test_normal_qqma_turn_does_not_enable_ambient_tools()
    test_capability_wording_does_not_enable_unrelated_tool_calls()
    test_gateway_worker_cannot_forward_message_tool_only_mode()
    test_segmented_reply_wording_does_not_enable_message_tool_or_clawhub()
    test_machine_tasks_keep_narrow_system_prompt()
    test_recharge_payload_bypasses_normal_context_wrapping()
    test_recharge_main_control_worker_request_uses_real_internal_tool_allowlist()
    test_arsenal_catalog_worker_request_restricts_runtime_tools()
    test_recharge_dispatch_with_initial_screenshot_forces_direct_image_attachment_on_first_submit()
    test_recharge_direct_image_attachment_compresses_large_grid_for_inline_delivery()
    print('ok')
