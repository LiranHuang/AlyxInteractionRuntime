"""No desktop/network actions: exercise the shared public-to-runner boundary."""
from types import SimpleNamespace
import subprocess
import asyncio
import json
from unittest.mock import patch

import pytest

from plugins.arsenal import qqma_recharge_tool_runtime as runtime
from plugins.arsenal import qqma_recharge_login_worker as worker
from alyx_interaction_runtime.app.qqma_desktop_action_contract import PUBLIC_PAGE_TYPES, validate_public_action
from plugins.arsenal.recharge_action_payload import recharge_action_payload_from_request_body
from plugins.arsenal.qqma_recharge_main_control_rules import qqma_main_control_dispatch_rulebook_text
from plugins.arsenal.qqma_recharge_runner import validate_runner_command
from scripts import qqma_recharge_tool as tool


def test_verified_logout_manual_abort_closes_with_canonical_terminal_status():
    dispatch = {'source_order_id': 'test-order', 'target_product_name': 'item'}
    command = {'action': 'abort_with_report', 'terminal_status': 'manual_evidence_review',
               'reason': 'manual handoff', 'report': {}}
    with (patch.object(worker, '_logout_completed', return_value=True),
          patch.object(worker, '_sanitize_abort_report_for_terminal', side_effect=lambda _p, report, **_k: report),
          patch.object(worker.arsenal_orders, 'get_order', return_value={'status': worker.arsenal_orders.QQMA_RECHARGE_ACTIVE_STATUS}),
          patch.object(worker, '_notify_masters', return_value=[])):
        result = worker._execute_command(dispatch, {}, command)
    assert result['status'] == 'aborted_by_qqma'
    assert result['report']['requested_terminal_status'] == 'manual_evidence_review'
    assert tool._terminal(result)


@pytest.mark.parametrize('action,fields', [
    ('coordinate_click', {'page_type': 'garage_page', 'grid_cell': 'R03C02:4'}),
    ('waiting', {'page_type': 'loading_page'}),
    ('scroll_store', {'page_type': 'shop_page', 'wheel_delta': 300}),
    ('logout_account', {'page_type': 'garage_page'}),
])
def test_recharge_consumes_the_arsenal_public_contract(action, fields):
    payload = {'action': action, **fields, 'reason': 'current-frame evidence'}
    assert recharge_action_payload_from_request_body(payload) == validate_public_action(action, payload)
    for foreign in ('target_type', 'family_navigation', 'source_category', 'relative_point', 'grid_json'):
        with pytest.raises(ValueError):
            recharge_action_payload_from_request_body({**payload, foreign: 'foreign'})


@pytest.mark.parametrize('delta', [-1800, -120, 120, 1800])
def test_shop_scroll_direction_survives_command_and_runner_validation(delta):
    dispatch = {'task_id': 'test-only', 'source_order_id': 'test-only', 'recharge_flow_mode': 'qqma_intervention_recharge_flow'}
    with patch.object(tool, '_load_page_fact', return_value={}):
        command = tool._command_for('scroll_store', {'page_type': 'shop_page', 'wheel_delta': delta, 'reason': 'reveal card'}, dispatch)
    ok, blockers, normalized = validate_runner_command(command, dispatch)
    assert ok, blockers
    assert normalized['agent_decision']['wheel_delta'] == delta


@pytest.mark.parametrize('page,delta', [('shop_page', 0), ('shop_page', 1801), ('shop_page', True), ('payment_page', 481)])
def test_scroll_rejects_invalid_distance_instead_of_rewriting(page, delta):
    with pytest.raises(ValueError):
        recharge_action_payload_from_request_body({'action': 'scroll_store', 'page_type': page, 'wheel_delta': delta, 'reason': 'test'})


def test_waiting_keeps_model_declaration_and_has_no_recharge_extra_delay():
    payload = {'page_type': 'loading_page', 'reason': 'refresh transition'}
    calls = []
    with patch.object(runtime, '_TOOL_MODULE', SimpleNamespace(run=lambda action, body: calls.append((action, body)) or {'ok': True})):
        runtime.run_recharge_tool_action('waiting', payload)
    assert calls == [('waiting', payload)]
    with patch.object(tool, '_runner_bootstrap_in_progress', return_value={}), patch.object(tool.time, 'sleep') as sleep:
        tool._waiting_for_main_control_loading_page({}, {}, payload)
    sleep.assert_not_called()


def test_garage_and_current_frame_grid_are_bound_without_model_routing():
    assert 'garage_page' in PUBLIC_PAGE_TYPES
    dispatch = {'task_id': 'test-only', 'source_order_id': 'test-only', 'recharge_flow_mode': 'qqma_intervention_recharge_flow'}
    capture = {'grid_json': '/backend/latest-grid.json', 'window_rect': [0, 0, 800, 600]}
    with patch.object(tool, '_flow_state_context', return_value=({}, capture)), patch.object(tool, '_load_page_fact', return_value=capture), patch.object(tool, '_visual_grid_for_screenshot', return_value={'ok': True, 'grid_json': capture['grid_json']}):
        command = tool._command_for('coordinate_click', {'page_type': 'garage_page', 'grid_cell': 'R03C23:4', 'reason': 'enter shop'}, dispatch)
    ok, blockers, _ = validate_runner_command(command, dispatch)
    assert ok, blockers
    assert command['agent_decision']['page_type'] == 'garage_page'
    assert command['agent_decision']['grid_cell'] == 'R03C23:4'
    assert command['agent_decision']['grid_json']
    assert tool._resolve_canonical_target_type({'page_type': 'shop_page', 'grid_cell': 'R03C02', 'reason': 'category'}, {})['target_type'] == 'shop_category'


def test_shared_capture_persists_first_and_next_frame_for_generic_click(tmp_path):
    paths = {'page_fact': tmp_path / 'page_fact.json'}
    dispatch = {'task_id': 'test-only', 'source_order_id': 'test-only', 'recharge_flow_mode': 'qqma_intervention_recharge_flow'}
    assert not paths['page_fact'].exists()
    for frame in ('first', 'next'):
        screenshot = str(tmp_path / f'{frame}.png')
        grid = str(tmp_path / f'{frame}_qqma_grid.json')
        metadata_path = tmp_path / f'{frame}.json'
        metadata_path.write_text(json.dumps({'image_path': screenshot, 'window_rect': [0, 0, 800, 600]}))
        capture = {'ok': True, 'screenshot_path': screenshot, 'metadata_path': str(metadata_path)}
        with patch.object(worker, 'wait_pre_capture_stabilize'), patch.object(worker, '_run_windows_capture_current_page', return_value=subprocess.CompletedProcess([], 0, '{}', '')), patch.object(worker, '_capture_payload', return_value=capture), patch.object(worker, 'audit'):
            worker._observe_current_page(paths, enrich_with_ocr=False)
        assert worker._load_page_fact(paths)['image_path'] == screenshot
        with patch.object(tool, '_artifact_paths', return_value=paths), patch.object(tool, '_visual_grid_for_screenshot', return_value={'ok': True, 'grid_json': grid}) as make_grid:
            command = tool._command_for('coordinate_click', {'page_type': 'task_popup', 'grid_cell': 'R01C01:4', 'reason': 'close visible X'}, dispatch)
        make_grid.assert_called_once_with(screenshot)
        ok, blockers, _ = validate_runner_command(command, dispatch)
        assert ok, blockers
        assert command['agent_decision']['grid_json'].endswith(f'{frame}_qqma_grid.json')
        assert command['agent_decision']['window_rect'] == [0, 0, 800, 600]


def test_public_page_has_no_backend_page_class_or_flow_state():
    capture = {'page_type': 'shop_page', 'ocr_text': 'not model evidence', 'visual_grid': {'ok': True, 'rows': 16, 'cols': 24}}
    with patch.object(tool, '_capture_with_visual_grid', side_effect=lambda value: value), patch.object(tool, '_current_grid_source', return_value={}):
        page = tool._response_page({'action': 'waiting', 'post_action_capture': capture, 'flow_state': {'page_type': 'shop_page'}})
    assert page == runtime.desktop_page_for_model(capture['visual_grid'])


def test_nonterminal_rejection_retains_reason_and_recovery_guidance():
    response = tool._template_response('coordinate_click', {'status': 'command_input_invalid', 'reason': 'bad cell', 'blockers': ['bad cell'], 'decision_prompt': 'correct current-frame cell and continue'}, {}, {}, terminal_override=False)
    compact = runtime.compact_tool_result_text_payload(response)
    assert response['ok'] is False
    assert response['terminal'] is False
    assert compact['execution']['reason'] == 'bad cell'
    assert compact['decision']['tool_guidance'] == 'correct current-frame cell and continue'


def test_shared_recharge_reply_is_compact_and_keeps_payment_guard():
    capture = {'visual_grid': {'ok': True, 'rows': 16, 'cols': 24, 'overlay_image': 'grid.png'}}
    dispatch = {'target_product_name': '必备礼包', 'expected_usd_price': '0.99',
                'final_purchase_execution': {'skip_click_execution': True}}
    with patch.object(tool, '_capture_with_visual_grid', side_effect=lambda value: value):
        response = tool._shared_main_control_response('coordinate_click',
            {'ok': True, 'status': 'store_page_action_executed', 'post_action_capture': capture}, dispatch, {})
    bridge = response['_openclaw_tool_result_bridge']
    assert len(json.dumps(bridge['text_payload'], ensure_ascii=False)) < 700
    assert 'NEVER request or click 最终 Steam 授权' in bridge['text_payload']['decision']['tool_guidance']
    assert 'current_grid_source' not in bridge['text_payload']['page']
    assert len(bridge['images']) == 1


def test_prompt_does_not_request_legacy_model_routing():
    text = qqma_main_control_dispatch_rulebook_text()
    assert 'target_type=' not in text
    assert 'agent_decision.grid_cell' not in text
    assert 'must use wheel_delta=-1800' not in text
    assert '代充不使用 category_complete' in text
    assert '标题 OCR 缺失或冲突不得假定已匹配' not in text


def test_push_dispatch_routes_model_to_same_frame_garage_promo_card():
    push = {'store_entry_hint': 'garage_right_promo_panel'}
    push_text = qqma_main_control_dispatch_rulebook_text(push)
    ordinary_text = qqma_main_control_dispatch_rulebook_text({'store_entry_hint': 'top_right_shop_cart'})

    assert 'push_target_entry:' in push_text
    assert '目标是从车库右侧推送区进入的推送商品，不是商店栏目' in push_text
    assert '不得点击右上角购物车、不得先进入商店' in push_text
    assert 'action=coordinate_click,page_type=garage_page' in push_text
    assert '不要选择抽奖、新闻或其他活动卡' in push_text
    assert '固定 grid_cell' in push_text
    assert '只能用当前截图选择右上角绿色底白色购物车按钮' not in push_text

    assert 'push_target_entry:' not in ordinary_text
    assert '只能用当前截图选择右上角绿色底白色购物车按钮' in ordinary_text


def test_push_followup_reuses_the_same_entry_contract():
    dispatch = {
        'target_product_name': '推送商品',
        'expected_usd_price': '1.99',
        'store_entry_hint': 'garage_right_promo_panel',
    }
    with patch.object(tool, '_payment_authorization_click_skipped', return_value=False), patch.object(tool, '_payment_authorization_completed', return_value=False):
        prompt = tool._main_control_decision_prompt(dispatch, {}, {}, {}, decision_context={'page_type': 'garage_page'})

    assert prompt.count('push_target_entry:') == 1
    assert '不得点击右上角购物车、不得先进入商店' in prompt


def test_main_control_generic_actions_do_not_consult_legacy_category_ledger():
    dispatch = {'recharge_flow_mode': 'qqma_intervention_recharge_flow', 'ingame_shop_category_hint': 'hot'}
    command = {'action': 'scroll_store', 'agent_decision': {'page_type': 'shop_page', 'wheel_delta': -1800}}
    with patch.object(tool, '_priority_category_scan_gate') as priority, patch.object(tool, '_active_category_scan_gate') as active:
        assert tool._priority_category_scan_incomplete_blocked('scroll_store', command, dispatch, {}) is None
        assert tool._abort_before_category_scan_complete_blocked({'action': 'abort_with_report'}, dispatch, {}) is None
    priority.assert_not_called()
    active.assert_not_called()


def test_terminal_abort_does_not_wait_for_desktop_feedback():
    with patch.object(tool, '_latest_recorded_command', side_effect=AssertionError('terminal abort consulted visual feedback')):
        assert tool._pending_feedback_action_block('abort_with_report', {}) is None


def test_terminal_abort_remains_available_when_test_logout_is_pending():
    dispatch = {'target_product_name': 'test target', 'recharge_flow_mode': 'qqma_intervention_recharge_flow'}
    with patch.object(tool, '_resolve_order_and_task_id', return_value=('test', 'test')), patch.object(tool, '_artifact_paths', return_value={}), patch.object(tool, '_append_advance_runner_timing_event'), patch.object(tool, '_cancelled_result', return_value=None), patch.object(tool, '_load_dispatch_override', return_value=dispatch), patch.object(tool, '_existing_terminal_result', return_value=None), patch.object(tool, '_skip_click_logout_pending', return_value=True), patch.object(tool, '_command_for', side_effect=RuntimeError('terminal command reached')):
        with pytest.raises(RuntimeError, match='terminal command reached'):
            tool.run('abort_with_report', {'reason': 'manual stop'})


@pytest.mark.parametrize('action,fields', [
    ('waiting', {'page_type': 'loading_page'}),
    ('coordinate_click', {'page_type': 'shop_page', 'grid_cell': 'R10C10'}),
    ('scroll_store', {'page_type': 'shop_page', 'wheel_delta': 240}),
    ('logout_account', {'page_type': 'garage_page'}),
])
def test_main_control_routes_to_shared_framework_without_legacy_navigation(tmp_path, action, fields):
    dispatch = {'task_id': 'test-shared', 'source_order_id': 'test-shared', 'target_product_name': 'target', 'recharge_flow_mode': 'qqma_intervention_recharge_flow'}
    paths = {'command_history': tmp_path / 'history'}
    capture = {'visual_grid': {'ok': True, 'grid_json': '/same/frame.json', 'overlay_image': '/same/frame.png', 'rows': 16, 'cols': 24}}
    command = {'action': action, 'agent_decision': dict(fields), 'reason': 'visible target'}
    step = {'process': subprocess.CompletedProcess([], 0), 'action_result': {'ok': True, 'executed': action != 'waiting'}, 'capture': capture}
    with patch.object(tool, '_resolve_order_and_task_id', return_value=('test-shared', 'test-shared')), patch.object(tool, '_artifact_paths', return_value=paths), patch.object(tool, '_load_dispatch_override', return_value=dispatch), patch.object(tool, '_cancelled_result', return_value=None), patch.object(tool, '_existing_terminal_result', return_value=None), patch.object(tool, '_append_advance_runner_timing_event'), patch.object(tool, '_skip_click_logout_pending', return_value=False), patch.object(tool.desktop_runtime, 'prepare_command', return_value=command) as prepare, patch.object(tool.desktop_runtime, 'execute_step', return_value=step) as execute, patch.object(worker, '_load_observation_metadata_raw', return_value={}), patch.object(tool, '_advance_runner_for_main_control_steam_authorization', return_value=None), patch.object(worker, '_write_logout_marker'), patch.object(worker, '_auto_terminal_command_after_verified_logout', return_value=None), patch.object(tool, '_logout_completed', return_value=True), patch.object(tool, '_command_for', side_effect=AssertionError('legacy command builder called')), patch.object(tool, '_pending_feedback_action_block', side_effect=AssertionError('legacy gate called')), patch.object(tool, '_priority_category_scan_incomplete_blocked', side_effect=AssertionError('legacy category gate called')), patch.object(tool, '_execute_command', side_effect=AssertionError('legacy generic executor called')), patch.object(tool, '_autofollow_main_control_observation', side_effect=AssertionError('legacy observer called')):
        response = tool.run(action, {**fields, 'reason': 'visible target'})
    assert response['ok'] is True
    prepare.assert_called_once()
    execute.assert_called_once()
    assert execute.call_args.kwargs['execute'] is worker._run_windows_store_page_action
    assert len(response['_openclaw_tool_result_bridge']['images']) == 1
    assert response['_openclaw_tool_result_bridge']['images'][0]['path'] == '/same/frame.png'


def test_shared_main_control_failure_keeps_one_grid_and_does_not_finalize(tmp_path):
    dispatch = {'task_id': 'test-shared', 'source_order_id': 'test-shared', 'recharge_flow_mode': 'qqma_intervention_recharge_flow'}
    capture = {'visual_grid': {'ok': True, 'overlay_image': '/same/frame.png'}}
    step = {'process': subprocess.CompletedProcess([], 0), 'action_result': {'ok': False, 'executed': False, 'blockers': ['rejected']}, 'capture': capture}
    with patch.object(tool, '_skip_click_logout_pending', return_value=False), patch.object(tool, '_existing_terminal_result', return_value=None), patch.object(tool, '_cancelled_result', return_value=None), patch.object(tool.desktop_runtime, 'prepare_command', return_value={'action': 'coordinate_click', 'agent_decision': {}}), patch.object(tool.desktop_runtime, 'execute_step', return_value=step), patch.object(tool, '_advance_runner_for_main_control_steam_authorization') as payment, patch.object(worker, '_write_logout_marker') as logout:
        response = tool._run_shared_main_control_action('coordinate_click', {'page_type': 'shop_page', 'grid_cell': 'R10C10', 'reason': 'visible card'}, dispatch, {'command_history': tmp_path / 'history'})
    assert response['ok'] is False
    assert response['terminal'] is False
    assert response['execution']['executed'] is False
    assert response['decision']['blockers'] == ['rejected']
    assert len(response['_openclaw_tool_result_bridge']['images']) == 1
    payment.assert_not_called()
    logout.assert_not_called()


@pytest.mark.parametrize('action,fields', [
    ('coordinate_click', {'page_type': 'payment_page', 'grid_cell': 'R10C10'}),
    ('logout_account', {'page_type': 'garage_page'}),
])
def test_missing_execution_evidence_cannot_advance_payment_or_logout(tmp_path, action, fields):
    dispatch = {'task_id': 'test-shared', 'source_order_id': 'test-shared', 'recharge_flow_mode': 'qqma_intervention_recharge_flow'}
    capture = {'visual_grid': {'ok': True, 'overlay_image': '/same/frame.png'}}
    step = {'process': subprocess.CompletedProcess([], 0), 'action_result': {}, 'capture': capture}
    with patch.object(tool, '_skip_click_logout_pending', return_value=False), patch.object(tool, '_existing_terminal_result', return_value=None), patch.object(tool, '_cancelled_result', return_value=None), patch.object(tool.desktop_runtime, 'prepare_command', return_value={'action': action, 'agent_decision': fields}), patch.object(tool.desktop_runtime, 'execute_step', return_value=step), patch.object(tool, '_advance_runner_for_main_control_steam_authorization') as payment, patch.object(worker, '_write_payment_authorization_marker') as marker, patch.object(worker, '_write_logout_marker') as logout, patch.object(worker, '_auto_terminal_command_after_verified_logout') as terminal:
        response = tool._run_shared_main_control_action(action, {**fields, 'reason': 'visible target'}, dispatch, {'command_history': tmp_path / 'history'})
    assert response['ok'] is False
    assert response['terminal'] is False
    assert response['execution']['executed'] is False
    assert response['execution']['status'] == 'store_page_action_unconfirmed'
    assert len(response['_openclaw_tool_result_bridge']['images']) == 1
    for hook in (payment, marker, logout, terminal):
        hook.assert_not_called()


def test_authorization_click_requires_fresh_postcondition_before_marker(tmp_path):
    dispatch = {'task_id': 'test-shared', 'source_order_id': 'test-shared', 'recharge_flow_mode': 'qqma_intervention_recharge_flow'}
    fields = {'page_type': 'payment_page', 'grid_cell': 'R11C19', 'reason': 'verified target, USD price and authorize button'}
    capture = {
        'page_type': 'payment_page',
        'screenshot_path': str(tmp_path / 'payment.png'),
        'visual_grid': {'ok': True, 'overlay_image': '/same/frame.png'},
    }
    step = {
        'process': subprocess.CompletedProcess([], 0),
        'action_result': {
            'ok': True,
            'executed': True,
            'flow_state': {'authorization_channel': 'qqma_visual_authorization_click'},
        },
        'capture': capture,
    }
    with patch.object(tool, '_skip_click_logout_pending', return_value=False), patch.object(tool, '_existing_terminal_result', return_value=None), patch.object(tool, '_cancelled_result', return_value=None), patch.object(tool.desktop_runtime, 'prepare_command', return_value={'action': 'coordinate_click', 'agent_decision': fields}), patch.object(tool.desktop_runtime, 'execute_step', return_value=step), patch.object(worker, '_load_observation_metadata_raw', return_value={'page_type': 'payment_page'}), patch.object(worker, '_steam_authorize_button_visible', return_value=True), patch.object(tool, '_advance_runner_for_main_control_steam_authorization', return_value={'decision_prompt': 'ordinary payment guidance'}):
        response = tool._run_shared_main_control_action('coordinate_click', fields, dispatch, {'command_history': tmp_path / 'history', 'event': tmp_path / 'task_runner_event.json'})

    marker = tmp_path / 'task_payment_authorization_marker.json'
    assert response['ok'] is True
    assert response['terminal'] is False
    assert response['execution']['status'] == 'store_page_action_executed'
    assert response['execution']['reason'].startswith('Coordinate click was emitted')
    assert response['decision']['tool_guidance'].startswith('steam_authorization_chain=authorization_click_unconfirmed')
    assert not marker.exists()


def test_authorization_click_records_marker_from_qqma_final_judgment_and_execution(tmp_path):
    worker_paths = {'event': tmp_path / 'task_runner_event.json'}
    with patch.object(
        worker, '_load_observation_metadata_raw', side_effect=AssertionError('backend OCR/page classification must not veto QQMA'),
    ), patch.object(
        worker, '_steam_authorize_button_visible', side_effect=AssertionError('backend must not re-judge the authorize button'),
    ):
        recorded = worker._write_payment_authorization_marker(
            {},
            worker_paths,
            {'status': 'store_page_action_executed', 'action': 'coordinate_click'},
            {
                'executed': True,
                'flow_state': {
                    'authorization_channel': 'qqma_visual_authorization_click',
                    'authorization_button_verified': True,
                    'page_type': 'payment_page',
                },
            },
            post_action_capture={'page_type': 'unknown', 'screenshot_path': '/same/unknown.png'},
        )

    marker = tmp_path / 'task_payment_authorization_marker.json'
    payload = json.loads(marker.read_text(encoding='utf-8'))
    assert recorded is True
    assert worker._payment_authorization_completed(worker_paths) is True
    assert payload['postcondition_verified'] is True
    assert payload['postcondition']['final_judgment_owner'] == 'qqma'
    assert payload['postcondition']['backend_visual_verification'] is False
    assert payload['postcondition']['declared_page_type'] == 'payment_page'


def test_authorization_click_requires_qqma_authorize_button_verdict(tmp_path):
    worker_paths = {'event': tmp_path / 'task_runner_event.json'}
    recorded = worker._write_payment_authorization_marker(
        {},
        worker_paths,
        {'status': 'store_page_action_executed', 'action': 'coordinate_click'},
        {
            'executed': True,
            'flow_state': {
                'authorization_channel': 'qqma_visual_authorization_click',
                'authorization_button_verified': False,
            },
        },
        post_action_capture={'page_type': 'unknown', 'screenshot_path': '/same/unknown.png'},
    )

    assert recorded is False
    assert not (tmp_path / 'task_payment_authorization_marker.json').exists()


def test_purchase_success_receipt_cannot_create_marker_without_executed_authorize_click(tmp_path):
    image = tmp_path / 'purchase-success.png'
    image.write_bytes(b'fresh-frame')
    worker_paths = {'event': tmp_path / 'task_runner_event.json'}
    recorded = worker._write_payment_authorization_marker(
        {},
        worker_paths,
        {'status': 'store_page_action_executed', 'action': 'coordinate_click'},
        {
            'executed': False,
            'flow_state': {
                'authorization_channel': 'qqma_visual_authorization_click',
                'authorization_button_verified': True,
            },
        },
        post_action_capture={'page_type': 'unknown', 'screenshot_path': str(image)},
    )

    assert recorded is False
    assert not (tmp_path / 'task_payment_authorization_marker.json').exists()


def test_verified_login_page_logout_is_idempotent_and_auto_finalizes_without_desktop_input(tmp_path):
    dispatch = {'task_id': 'test-shared', 'source_order_id': 'test-shared', 'recharge_flow_mode': 'qqma_intervention_recharge_flow'}
    capture = {
        'page_type': 'login_page',
        'screenshot_path': '/same/login.png',
        'visual_grid': {'ok': True, 'overlay_image': '/same/login-grid.png'},
    }
    paths = {'command_history': tmp_path / 'history'}
    terminal_command = {'action': 'finalize_purchase_success'}
    with patch.object(tool.desktop_runtime, 'load_current_capture', return_value=capture), patch.object(worker, '_logout_capture_verified', return_value=True), patch.object(worker, '_write_logout_marker') as write_logout, patch.object(worker, '_auto_terminal_command_after_verified_logout', return_value=terminal_command), patch.object(tool, '_execute_command', return_value={'status': 'purchase_completed', 'action': 'finalize_purchase_success'}) as finalize, patch.object(tool.desktop_runtime, 'prepare_command') as prepare, patch.object(tool.desktop_runtime, 'execute_step') as execute:
        response = tool._run_shared_main_control_action(
            'logout_account',
            {'page_type': 'login_page', 'reason': 'credential form proves logout'},
            dispatch,
            paths,
        )

    assert response['terminal'] is True
    assert response['status'] == 'purchase_completed'
    assert response['execution']['verified_logout'] is True
    assert response['execution']['executed'] is False
    write_logout.assert_called_once()
    finalize.assert_called_once_with(dispatch, paths, terminal_command)
    prepare.assert_not_called()
    execute.assert_not_called()


def test_verified_login_page_rejects_back_arrow_click_before_desktop_input(tmp_path):
    dispatch = {'task_id': 'test-shared', 'source_order_id': 'test-shared', 'recharge_flow_mode': 'qqma_intervention_recharge_flow'}
    capture = {
        'page_type': 'login_page',
        'screenshot_path': '/same/login.png',
        'visual_grid': {'ok': True, 'overlay_image': '/same/login-grid.png'},
    }
    with patch.object(tool.desktop_runtime, 'load_current_capture', return_value=capture), patch.object(worker, '_logout_capture_verified', return_value=True), patch.object(tool.desktop_runtime, 'prepare_command') as prepare, patch.object(tool.desktop_runtime, 'execute_step') as execute:
        response = tool._run_shared_main_control_action(
            'coordinate_click',
            {'page_type': 'login_page', 'grid_cell': 'R01C01', 'reason': 'click visible back arrow'},
            dispatch,
            {'command_history': tmp_path / 'history'},
        )

    assert response['ok'] is False
    assert response['terminal'] is False
    assert response['status'] == 'verified_logout_page_click_rejected'
    assert response['execution']['verified_logout'] is True
    assert 'do not use coordinate_click' in response['decision']['tool_guidance']
    prepare.assert_not_called()
    execute.assert_not_called()


def test_verified_login_page_without_payment_marker_freezes_ui_and_names_blocker(tmp_path):
    dispatch = {'task_id': 'test-shared', 'source_order_id': 'test-shared', 'recharge_flow_mode': 'qqma_intervention_recharge_flow'}
    capture = {
        'page_type': 'login_page',
        'screenshot_path': '/same/login.png',
        'visual_grid': {'ok': True, 'overlay_image': '/same/login-grid.png'},
    }
    with patch.object(tool.desktop_runtime, 'load_current_capture', return_value=capture), patch.object(worker, '_logout_capture_verified', return_value=True), patch.object(worker, '_write_logout_marker'), patch.object(worker, '_auto_terminal_command_after_verified_logout', return_value=None), patch.object(tool.desktop_runtime, 'prepare_command') as prepare, patch.object(tool.desktop_runtime, 'execute_step') as execute:
        response = tool._run_shared_main_control_action(
            'logout_account',
            {'page_type': 'login_page', 'reason': 'credential form proves logout'},
            dispatch,
            {'command_history': tmp_path / 'history'},
        )

    assert response['terminal'] is False
    assert response['status'] == 'store_page_logout_verified_terminal_blocked'
    assert response['execution']['verified_logout'] is True
    assert response['execution']['terminal_blocker'] == 'payment_authorization_marker_missing'
    assert 'do not use coordinate_click or logout_account again' in response['decision']['tool_guidance']
    prepare.assert_not_called()
    execute.assert_not_called()


@pytest.mark.parametrize('page,reason', [('payment_page', '关闭授权窗口'), ('product_detail_page', '购买此商品')])
def test_navigation_cannot_overwrite_authorization_evidence(tmp_path, page, reason):
    fields = {'page_type': page, 'grid_cell': 'R01C01', 'reason': reason}
    decision = tool._resolve_canonical_target_type(fields, {})
    if page == 'payment_page':
        assert decision['target_type'] == 'page_exit'
    dispatch = {'task_id': 'test-shared', 'source_order_id': 'test-shared'}
    step = {'process': subprocess.CompletedProcess([], 0), 'action_result': {'ok': True, 'executed': True, 'flow_state': {}}, 'capture': {'visual_grid': {'ok': True, 'overlay_image': '/same/frame.png'}}}
    with patch.object(tool, '_skip_click_logout_pending', return_value=False), patch.object(tool, '_existing_terminal_result', return_value=None), patch.object(tool, '_cancelled_result', return_value=None), patch.object(tool.desktop_runtime, 'prepare_command', return_value={'action': 'coordinate_click', 'agent_decision': decision}), patch.object(tool.desktop_runtime, 'execute_step', return_value=step), patch.object(worker, '_load_observation_metadata_raw', return_value={}), patch.object(tool, '_advance_runner_for_main_control_steam_authorization', return_value=None), patch.object(worker, '_write_payment_authorization_marker') as marker:
        response = tool._run_shared_main_control_action('coordinate_click', fields, dispatch, {'command_history': tmp_path / 'history'})
    assert response['ok'] is True
    marker.assert_not_called()


@pytest.mark.parametrize('has_frame', [True, False])
@pytest.mark.parametrize('confirmed', [True, False])
def test_skip_close_binds_model_declaration_without_backend_visual_judgment(tmp_path, has_frame, confirmed):
    dispatch = {'task_id': 'test-shared', 'source_order_id': 'test-shared', 'final_purchase_execution': {'skip_click_execution': True}}
    fields = {'page_type': 'payment_page', 'grid_cell': 'R03C21', 'reason': 'verified target and USD and visible authorize button; close checkout without authorization'}
    capture = {'screenshot_path': '/same/payment.png', 'visual_grid': {'ok': True, 'overlay_image': '/same/frame.png'}}
    step = {'process': subprocess.CompletedProcess([], 0), 'action_result': {'executed': confirmed}, 'capture': capture}
    with patch.object(tool, '_skip_click_logout_pending', side_effect=AssertionError('test marker must not gate navigation')), patch.object(tool, '_payment_authorization_click_skipped', return_value=False), patch.object(tool, '_existing_terminal_result', return_value=None), patch.object(tool, '_cancelled_result', return_value=None), patch.object(tool.desktop_runtime, 'prepare_command', return_value={'action': 'coordinate_click', 'agent_decision': fields}), patch.object(tool.desktop_runtime, 'load_current_capture', return_value=capture), patch.object(worker, '_load_observation_metadata_raw', return_value={'image_path': '/same/payment.png'} if has_frame else {}), patch.object(worker, '_steam_authorize_button_visible', side_effect=AssertionError('backend cannot declare model visual facts')), patch.object(tool, '_write_skip_click_authorization_boundary_marker') as boundary, patch.object(tool.desktop_runtime, 'execute_step', return_value=step), patch.object(tool, '_advance_runner_for_main_control_steam_authorization', side_effect=AssertionError('legacy payment planner must not guide a skip test')), patch.object(worker, '_write_logout_marker') as logout:
        response = tool._run_shared_main_control_action('coordinate_click', fields, dispatch, {'command_history': tmp_path / 'history'})
    assert response['ok'] is confirmed
    assert boundary.call_count == int(has_frame and confirmed)
    logout.assert_not_called()
    if has_frame and confirmed:
        assert boundary.call_args.args[2]['image_path'] == '/same/payment.png'
        assert boundary.call_args.args[3]['model_declaration'] == fields


def test_payment_page_logout_is_rejected_before_any_input(tmp_path):
    dispatch = {'final_purchase_execution': {'skip_click_execution': True}}
    with patch.object(tool.desktop_runtime, 'execute_step') as execute:
        response = tool._run_shared_main_control_action('logout_account', {'page_type': 'payment_page', 'reason': 'finish test'}, dispatch, {})
    assert response['ok'] is False and response['terminal'] is False
    assert 'does not close checkout' in response['execution']['reason']
    assert 'coordinate_click' in response['decision']['tool_guidance']
    execute.assert_not_called()


def test_skip_order_rejects_authorize_before_any_windows_execution(tmp_path):
    dispatch = {'final_purchase_execution': {'skip_click_execution': True}}
    with patch.object(tool, '_skip_click_logout_pending', return_value=False), patch.object(tool.desktop_runtime, 'prepare_command') as prepare, patch.object(tool.desktop_runtime, 'execute_step') as execute:
        response = tool._run_shared_main_control_action('coordinate_click', {'page_type': 'payment_page', 'grid_cell': 'R11C19', 'reason': '商品与 USD 已核对，点击授权'}, dispatch, {})
    assert response['ok'] is False
    assert response['terminal'] is False
    assert response['execution']['executed'] is False
    assert response['status'] == 'skip_click_authorization_forbidden'
    assert 'NEVER request or click' in response['decision']['tool_guidance']
    prepare.assert_not_called()
    execute.assert_not_called()


def test_http_public_rejection_is_feedback_not_server_failure():
    from plugins.arsenal.plugin import ARSENAL_QQMA_RECHARGE_ACTION_OPERATION, ArsenalPlugin
    plugin = ArsenalPlugin()
    result = plugin.on_message(__import__('alyx_plugin_sdk').PluginContext(content='', extras={
        '_alyx_internal_operation': ARSENAL_QQMA_RECHARGE_ACTION_OPERATION,
        '_alyx_internal_payload': {'request': {'action': 'coordinate_click', 'page_type': 'shop_page', 'grid_cell': 'R03C02', 'reason': 'category', 'target_type': 'shop_category'}},
    })).to_legacy()
    response = result['decision']['body']
    assert response['ok'] is False and response['result']['terminal'] is False
    assert response['result']['executed'] is False and 'target_type' in response['result']['reason']
    assert 'continue' in response['result']['recovery_hint']


def test_http_waiting_preserves_current_frame_declaration():
    from plugins.arsenal.plugin import ARSENAL_QQMA_RECHARGE_ACTION_OPERATION, ArsenalPlugin
    plugin = ArsenalPlugin()
    plugin.service.run_qqma_recharge_action = lambda action, payload: {'ok': True, 'terminal': False, 'action': action, 'payload': payload}
    result = plugin.on_message(__import__('alyx_plugin_sdk').PluginContext(content='', extras={
        '_alyx_internal_operation': ARSENAL_QQMA_RECHARGE_ACTION_OPERATION,
        '_alyx_internal_payload': {'request': {'action': 'waiting', 'page_type': 'loading_page', 'reason': 'transition'}},
    })).to_legacy()
    assert result['decision']['body']['result']['terminal'] is False


def test_http_recharge_plugin_operation_is_the_only_public_adapter():
    from app import main
    source = open(main.__file__, encoding='utf-8').read()
    assert 'def _arsenal_qqma_recharge_action_decision(' not in source
    assert 'def internal_qqma_recharge_action(' not in source


def test_failed_execution_is_not_rewritten_as_successful_observation():
    dispatch = {'recharge_flow_mode': 'qqma_intervention_recharge_flow'}
    result = {'status': 'store_page_action_failed', 'action': 'coordinate_click', 'reason': 'blocked', 'blockers': ['current grid required']}
    capture = {'ok': True, 'screenshot_path': '/test-only/grid.png'}
    with patch.object(tool, '_capture_result', return_value={}), patch.object(tool, '_main_control_followup_from_capture', return_value={'post_action_capture': capture, 'decision_prompt': 'inspect current frame'}), patch.object(tool, '_capture_with_visual_grid', side_effect=lambda value: value):
        merged = tool._autofollow_main_control_observation('coordinate_click', dispatch, {}, result)
    assert merged['status'] == 'store_page_action_failed'
    assert merged['blockers'] == result['blockers']
    assert 'not task completion' in merged['tool_guidance']


def test_desktop_executor_rejection_survives_backend_and_model_projection(tmp_path):
    payload = {'ok': False, 'executed': False, 'blockers': ['window geometry drift']}
    process = SimpleNamespace(returncode=2, stdout=json.dumps(payload), stderr='')
    with patch.object(worker, '_run_windows_store_page_action', return_value=process):
        result = worker._execute_command({}, {'command': tmp_path / 'not-executed.json'}, {'action': 'coordinate_click', 'agent_decision': {'page_type': 'shop_page'}})
    assert result['ok'] is False
    assert result['executed'] is False
    assert result['blockers'] == ['window geometry drift']
    response = tool._template_response('coordinate_click', result, {}, {}, terminal_override=False)
    compact = runtime.compact_tool_result_text_payload(response)
    assert compact['decision']['blockers'] == ['window geometry drift']
    assert compact['execution']['reason'] == 'window geometry drift'
    assert compact['execution']['executed'] is False


def test_purchase_completion_uses_approved_copy_and_random_thanks_family(tmp_path):
    dispatch = {
        'source_order_id': 'ARM20261024210537239A',
        'target_product_name': 'Ambassador高级集装箱 x5',
        'expected_usd_price': '14.99',
        'operator_user_id': '534612161',
    }
    command = {
        'action': 'finalize_purchase_success',
        'purchase_success_evidence': {'summary': '奖励页与售罄证据'},
    }
    completed_order = {'status': 'completed', 'user_id': '1844718750'}

    with (
        patch.object(worker, '_logout_completed', return_value=True),
        patch.object(worker, '_skip_click_terminal_ready', return_value=False),
        patch.object(worker, '_payment_authorization_completed', return_value=True),
        patch.object(worker.arsenal_orders, 'complete_order', return_value=completed_order),
        patch.object(worker, '_notify_masters', return_value=[]) as notify_masters,
        patch.object(worker, '_notify_order_user', return_value={'success': True}) as notify_user,
        patch.object(worker.qqma_recharge_queue, 'dispatch_next_queued_order', return_value=None),
    ):
        result = worker._execute_command(dispatch, {'command': tmp_path / 'command.json'}, command)

    assert result['status'] == 'purchase_completed'
    notify_masters.assert_called_once()
    notify_user.assert_called_once_with(
        completed_order,
        '你的铁血军火库订单已完成：ARM20261024210537239A\n'
        '已安全登出，邮箱凭据也清除干净啦。\n\n'
        '感谢车长的光临喵～Alyx 很开心，期待下次继续为你服务！\n'
        '[[sticker:thanks]]',
        source='qqma_recharge_user_purchase_completed',
    )
