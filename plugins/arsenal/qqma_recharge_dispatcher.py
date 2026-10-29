from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

from plugins.arsenal import qqma_recharge_session_lifecycle

from plugins.arsenal.qqma_recharge_main_control_rules import (
    QQMA_MAIN_CONTROL_TOOL_NAMES_LINE,
    qqma_main_control_dispatch_header,
    qqma_main_control_dispatch_rulebook_text,
)

# Stable direct QQManagerAgent recharge lane. Order/run identity belongs in
# dispatch/state/artifact records and prompts, never in the session key.
RECHARGE_SESSION_KEY_PREFIX = 'agent:qqmanageragent:qqma-recharge'
QQAGENT_ROOT = Path(__file__).resolve().parents[2]
RECHARGE_SESSION_SUBMIT_TIMEOUT_SECONDS = 8
RECHARGE_SESSION_PERSISTENT_UNAVAILABLE_RETRY_COUNT = 2
RECHARGE_SESSION_PERSISTENT_UNAVAILABLE_RETRY_DELAY_SECONDS = 1.0
RECHARGE_MAIN_CONTROL_FIRST_CAPTURE_TIMEOUT_SECONDS = 120.0
AUTONOMOUS_PROMPT_MODE = 'minimal_runner_tool_v1'
MAIN_CONTROL_PROMPT_MODE = 'qqma_main_control_runner_vision_v1'
RECHARGE_TOOL_COMMAND_TEMPLATE = (
    'cd /home/leon/OpenClawWorkspaces/QQAgent '
    '&& PYTHONPATH=/home/leon/OpenClawWorkspaces/QQAgent '
    'python3 scripts/qqma_recharge_tool.py --tool <tool_name>'
)


def _image_source_for_path(path: Path, *, source: str, role: str) -> dict[str, Any]:
    mime_type = 'image/png' if path.suffix.lower() == '.png' else 'image/jpeg'
    return {
        'type': 'qq_chat_image_path',
        'path': str(path),
        'name': path.name,
        'mimeType': mime_type,
        'mime_type': mime_type,
        'source': source,
        'image_context': 'current_user_message',
        'role': role,
    }


def _recharge_session_key_for_order(source_order_id: str) -> str:
    """Return the one direct recharge lane; order identity stays in dispatch."""
    return RECHARGE_SESSION_KEY_PREFIX


def _submit_to_recharge_session(
    content: str,
    *,
    operator_user_id: str,
    source_order_id: str,
    recharge_prompt_mode: str = AUTONOMOUS_PROMPT_MODE,
    timeout_seconds: int = RECHARGE_SESSION_SUBMIT_TIMEOUT_SECONDS,
    source_facts: list[dict[str, Any]] | None = None,
    task_type: str = 'qqma_recharge_dispatch',
) -> dict[str, Any]:
    from qq_agent_service.app import model_backend

    session_key = _recharge_session_key_for_order(source_order_id)
    payload = {
        'task_type': str(task_type or 'qqma_recharge_dispatch'),
        # One identity per submission, retained across the bounded retry loop.
        'idempotency_key': f'arsenal-recharge:{uuid.uuid4().hex}',
        'recharge_prompt_mode': str(recharge_prompt_mode or AUTONOMOUS_PROMPT_MODE),
        'content': content,
        'raw_content': content,
        'current_user_message': content,
        'persistent_submit_only': True,
        'persistent_session_key': session_key,
        'user': {'user_id': str(operator_user_id or '')},
        'current_speaker': {'user_id': str(operator_user_id or '')},
    }
    if source_facts:
        payload['source_facts'] = source_facts
    result: dict[str, Any] = {}
    attempts_remaining = max(0, int(RECHARGE_SESSION_PERSISTENT_UNAVAILABLE_RETRY_COUNT))
    while True:
        result = model_backend.generate_reply(payload, timeout_seconds=timeout_seconds)
        reason = str(result.get('reason') or '')
        run_id = str(result.get('run_id') or '')
        submitted = reason != 'dsh_submission_unconfirmed' and bool(run_id or result.get('reply_suppressed') or reason == 'submitted_to_qqma_session')
        if reason != 'persistent_unavailable' or submitted or attempts_remaining <= 0:
            break
        attempts_remaining -= 1
        time.sleep(RECHARGE_SESSION_PERSISTENT_UNAVAILABLE_RETRY_DELAY_SECONDS)
    if str(result.get('reason') or '') in {'persistent_unavailable'}:
        submitted = False
    return {
        'submitted': submitted,
        'session_key': str(result.get('session_key') or session_key),
        'run_id': str(result.get('run_id') or ''),
        'candidate_run_id': str(result.get('candidate_run_id') or ''),
        'reason': str(result.get('reason') or ''),
    }


def _lines(*items: object) -> str:
    return '\n'.join(str(item).rstrip() for item in items if str(item).strip()) + '\n'


def _unread_instruction_memory_packet(user_id: str) -> dict[str, Any]:
    try:
        from qq_agent_service.app.plugin_dispatch import configured_plugin_service
        return configured_plugin_service('memory').assemble_unread_instruction_prompt(user_id=user_id)
    except Exception:
        return {'prompt_text': '', 'front_prompt': {'owner': 'assemble_front_prompt'}}


def _consume_instruction_memory_packet(user_id: str, packet: dict[str, Any]) -> None:
    try:
        from qq_agent_service.app.plugin_dispatch import configured_plugin_service
        configured_plugin_service('memory').consume_instruction_prompt(user_id=user_id, packet=packet)
    except Exception:
        # A memory-write failure must not turn an accepted model run into an
        # unknown submission.  The unread rows can safely be retried later.
        pass


def _product_family_line(dispatch: dict[str, Any]) -> str:
    family = dispatch.get('product_family') if isinstance(dispatch.get('product_family'), dict) else {}
    members = family.get('members') if isinstance(family.get('members'), list) else []
    member_names = [str(item or '').strip() for item in members if str(item or '').strip()]
    if len(member_names) < 2:
        return ''
    label = str(family.get('label') or family.get('key') or '').strip() or 'product_family'
    return f'product_family: {label} => {", ".join(member_names)}'


def _main_control_capture_ready_for_injection(metadata_path: Path | None) -> bool:
    if metadata_path is None or not metadata_path.exists() or not metadata_path.is_file():
        return True
    try:
        payload = json.loads(metadata_path.read_text(encoding='utf-8'))
    except Exception:
        return True
    if not isinstance(payload, dict):
        return True
    blockers = payload.get('blockers') if isinstance(payload.get('blockers'), list) else []
    blocker_text = ' '.join(str(item).strip() for item in blockers if str(item).strip())
    if 'No visible window matched title keyword' in blocker_text:
        return False
    capture_mode = str(payload.get('capture_mode') or '').strip().lower()
    window_title = str(payload.get('window_title') or '').strip()
    if capture_mode == 'fullscreen' and not window_title:
        return False
    return True


def _main_control_initial_screenshot_source_fact(dispatch: dict[str, Any]) -> dict[str, Any]:
    from plugins.arsenal.qqma_recharge_login_worker import (
        QQMA_WAITING_FOR_JUDGMENT_PAGE_TYPE,
        _artifact_paths,
        _local_artifact_path,
        _main_control_capture_for_qqma,
        _post_login_observation_capture,
        _visual_grid_for_screenshot,
    )

    task_id = str(dispatch.get('task_id') or '').strip()
    if not task_id:
        return {}
    paths = _artifact_paths(task_id)
    status_path = paths.get('status')
    if not isinstance(status_path, Path):
        return {}
    capture: dict[str, Any] = {}
    deadline = time.monotonic() + RECHARGE_MAIN_CONTROL_FIRST_CAPTURE_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if not status_path.exists():
            time.sleep(1.0)
            continue
        try:
            status_payload = json.loads(status_path.read_text(encoding='utf-8'))
        except Exception:
            status_payload = {}
        post_login = status_payload.get('post_login_observation') if isinstance(status_payload, dict) and isinstance(status_payload.get('post_login_observation'), dict) else {}
        if not bool(post_login.get('ready_for_first_qqma_decision')):
            time.sleep(1.0)
            continue
        capture = _main_control_capture_for_qqma(_post_login_observation_capture(post_login))
        screenshot_path = _local_artifact_path(str(capture.get('screenshot_path') or ''))
        if isinstance(screenshot_path, Path) and screenshot_path.exists() and screenshot_path.is_file():
            metadata_path = _local_artifact_path(str(capture.get('metadata_path') or ''))
            if not _main_control_capture_ready_for_injection(metadata_path):
                time.sleep(1.0)
                continue
            fact = _image_source_for_path(
                screenshot_path,
                source='qqma_recharge_dispatch_initial_raw_screenshot',
                role='visual_judgment',
            )
            if metadata_path and metadata_path.exists() and metadata_path.is_file():
                fact['metadata_path'] = str(metadata_path)
            page_type = str(capture.get('page_type') or '').strip()
            if page_type:
                fact['page_type'] = page_type if page_type != 'unknown' else QQMA_WAITING_FOR_JUDGMENT_PAGE_TYPE
            visual_grid = _visual_grid_for_screenshot(str(screenshot_path))
            if isinstance(visual_grid, dict) and visual_grid:
                fact['visual_grid'] = {
                    key: visual_grid.get(key)
                    for key in ('ok', 'grid_json', 'overlay_image', 'rows', 'cols', 'command_usage', 'blockers')
                    if visual_grid.get(key) not in ('', None, [], {})
                }
            return fact
        time.sleep(1.0)
    return {}


def _main_control_initial_source_facts(initial_fact: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(initial_fact, dict) or not str(initial_fact.get('path') or '').strip():
        return []
    visual_grid = initial_fact.get('visual_grid') if isinstance(initial_fact.get('visual_grid'), dict) else {}
    overlay_path = Path(str(visual_grid.get('overlay_image') or '')).expanduser()
    if overlay_path.exists() and overlay_path.is_file():
        return [_image_source_for_path(
            overlay_path,
            source='qqma_recharge_dispatch_initial_screenshot_grid',
            role='visual_judgment_and_grid_cell_selection',
        )]
    return []


def _main_control_initial_handoff_text(initial_fact: dict[str, Any]) -> str:
    if not isinstance(initial_fact, dict) or not str(initial_fact.get('path') or '').strip():
        return ''
    visual_grid = initial_fact.get('visual_grid') if isinstance(initial_fact.get('visual_grid'), dict) else {}
    lines = []
    if visual_grid:
        overlay_image = str(visual_grid.get('overlay_image') or '').strip()
        grid_json = str(visual_grid.get('grid_json') or '').strip()
        rows = visual_grid.get('rows')
        cols = visual_grid.get('cols')
        if overlay_image:
            lines.append(f'首帧网格图: {overlay_image}（唯一真实界面参考；用于视觉判断和选择 grid_cell）')
        if grid_json:
            suffix = f'；网格={rows}x{cols}' if rows and cols else ''
            lines.append(f'首帧网格仅用于视觉参考：{grid_json}{suffix}；动作只填写当前截图选择的 grid_cell，不要回传网格数据。')
            lines.append('grid_cell 可写 RxxCyy 或 RxxCyy:1..4；1=左上，2=右上，3=左下，4=右下。')
            lines.append('关闭/返回活动、轮播、促销页、详情页、商店页或弹窗统一用 coordinate_click，并填写当前截图判定的 page_type 与 grid_cell；按当前截图点击左上区域可见的 ← 或 X；若弹出“拒绝本次邀请”，用 coordinate_click 点击“确认”。')
    return _lines(*lines)


def submit_recharge_dispatch(
    dispatch: dict[str, Any],
    *,
    operator_user_id: str,
    runner_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Submit a validated recharge dispatch to the QQMA recharge session."""
    if not isinstance(dispatch, dict):
        return {'submitted': False, 'reason': 'dispatch_not_dict'}
    task_id = str(dispatch.get('task_id') or '').strip()
    source_order_id = str(dispatch.get('source_order_id') or '').strip()
    if not task_id or not source_order_id:
        return {'submitted': False, 'reason': 'missing_task_id_or_order_id'}

    runner_started = bool((runner_info or {}).get('started'))
    runner_pid = str((runner_info or {}).get('pid') or '').strip()
    runner_mode = str((runner_info or {}).get('mode') or '').strip()
    flow_mode = str(dispatch.get('recharge_flow_mode') or '').strip()
    main_control = flow_mode == 'qqma_intervention_recharge_flow'
    recharge_prompt_mode = MAIN_CONTROL_PROMPT_MODE if main_control else AUTONOMOUS_PROMPT_MODE
    runner_line = (
        (
            f'runner：已由订单入口自主启动 pid={runner_pid} mode={runner_mode or "autonomous_login_bootstrap"}；当前会话由 QQMA 主控视觉判页与选点，runner 只负责观察、执行与落盘'
            if main_control
            else f'runner：已由订单入口自主启动 pid={runner_pid} mode={runner_mode or "autonomous_login_bootstrap"}；默认由 runner 本地 OCR/视觉跑完整代充链路'
        )
        if runner_started
        else 'runner：订单入口未能启动；只监控 runner_event，不要自行启动登录'
    )
    control = dispatch.get('qqma_runner_control') if isinstance(dispatch.get('qqma_runner_control'), dict) else {}
    tool_script = str(control.get('qqma_recharge_tool') or (QQAGENT_ROOT / 'scripts' / 'qqma_recharge_tool.py'))
    tool_names_line = (
        QQMA_MAIN_CONTROL_TOOL_NAMES_LINE
        if main_control
        else 'tool_names: dismiss_popup, retry_server_connect, coordinate_click, scroll_store, return_to_shop, select_product, select_product_variant, switch_purchase_page, click_product_buy, logout_account, abort_with_report'
    )
    initial_screenshot_fact = _main_control_initial_screenshot_source_fact(dispatch) if main_control else {}
    initial_screenshot_handoff = _main_control_initial_handoff_text(initial_screenshot_fact) if main_control else ''
    customer_user_id = str(dispatch.get('user_id') or '').strip()
    instruction_memory = _unread_instruction_memory_packet(customer_user_id)
    message = _lines(
        str(instruction_memory.get('prompt_text') or ''),
        *(qqma_main_control_dispatch_header(
            dispatch,
            runner_started=runner_started,
            runner_pid=runner_pid,
            runner_mode=runner_mode,
            tool_script=tool_script,
        ) if main_control else [
            '【QQMA recharge runner-monitor task v2】',
            '唯一会话：订单入口已启动 runner；QQMA 从现在开始监控 runner_event/intervention_report。',
            f'tool_script: {tool_script}',
            f'调用：{RECHARGE_TOOL_COMMAND_TEMPLATE}，stdin JSON。',
        ]),
        tool_names_line,
        (qqma_main_control_dispatch_rulebook_text(dispatch) if main_control else '默认只监控：runner 本地 OCR/视觉自主推进；不要主动接管。'),
        initial_screenshot_handoff,
        (
            ''
            if main_control
            else '只有 runner_event/intervention_report 明确 status=needs_qqma_intervention 时，才按 recommended_actions/allowed_commands 调工具处理瓶颈。'
        ),
        (
            ''
            if main_control
            else 'terminal report 出现后停止本单。登录、常规滚动、支付 skip、logout 优先由 runner 自主完成。'
        ),
        f'task_id: {task_id}',
        f'order_id: {source_order_id}',
        f'target_product_name: {dispatch.get("target_product_name")}',
        f'ingame_shop_category_hint: {dispatch.get("ingame_shop_category_hint")}',
        f'shop_category_candidates: {dispatch.get("shop_category_candidates")}',
        _product_family_line(dispatch),
        f'store_entry_hint: {dispatch.get("store_entry_hint")}',
        f'max_usd_price: {dispatch.get("max_usd_price")}',
        f'target_usd: {dispatch.get("expected_usd_price") or dispatch.get("max_usd_price")}',
        f'skip_click_execution: {bool((dispatch.get("final_purchase_execution") or {}).get("skip_click_execution"))}',
        runner_line,
    )
    submit_kwargs: dict[str, Any] = {
        'operator_user_id': str(operator_user_id or ''),
        'source_order_id': source_order_id,
        'recharge_prompt_mode': recharge_prompt_mode,
    }
    if main_control and initial_screenshot_fact:
        submit_kwargs['source_facts'] = _main_control_initial_source_facts(initial_screenshot_fact)
    if main_control and not initial_screenshot_fact:
        return {
            'submitted': False,
            'session_key': _recharge_session_key_for_order(source_order_id),
            'run_id': '',
            'reason': 'main_control_first_capture_not_ready',
        }
    lease = qqma_recharge_session_lifecycle.acquire_submission(
        dispatch, operator_user_id=str(operator_user_id or ''),
    )
    if not lease.get('acquired'):
        return {
            'submitted': False,
            'session_key': _recharge_session_key_for_order(source_order_id),
            'run_id': '',
            'reason': str(lease.get('reason') or 'fixed_recharge_session_lane_busy'),
        }
    with qqma_recharge_session_lifecycle.submission_execution(dispatch) as submit_claim:
        if not submit_claim.get('ok'):
            return {
                'submitted': False,
                'session_key': _recharge_session_key_for_order(source_order_id),
                'run_id': '',
                'reason': str(submit_claim.get('reason') or 'fixed_recharge_session_submit_in_flight'),
            }
        try:
            result = _submit_to_recharge_session(
                message,
                **submit_kwargs,
            )
            if bool(result.get('submitted')) and str(instruction_memory.get('prompt_text') or '').strip():
                _consume_instruction_memory_packet(customer_user_id, instruction_memory)
        except Exception as exc:
            qqma_recharge_session_lifecycle.mark_submission_unknown(dispatch, error=exc)
            raise
        binding = qqma_recharge_session_lifecycle.bind_submission(dispatch, result, execution_owned=True)
        if not binding.get('ok'):
            binding_reason = str(binding.get('reason') or 'recharge_session_submission_unbound')
            if bool(result.get('submitted')) and str(result.get('run_id') or '').strip():
                # Gateway accepted this run.  A later lifecycle read mismatch is a
                # cleanup hold, not evidence that the caller may submit it again.
                result = {**result, 'session_lifecycle_pending': True, 'session_lifecycle_reason': binding_reason}
            else:
                result = {**result, 'submitted': False, 'reason': binding_reason}
    return result
