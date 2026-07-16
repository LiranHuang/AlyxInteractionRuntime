from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app import qqma_recharge_login_worker as worker


def _page_type_value(payload: dict[str, Any] | None, default: str = 'unknown') -> str:
    return worker._page_type_value(payload, default=default)


def _flow_state_context(paths: dict[str, Path]) -> tuple[dict[str, Any], dict[str, Any]]:
    state = worker._load_flow_state(paths)
    metadata = worker._load_page_fact(paths)
    return state if isinstance(state, dict) else {}, metadata if isinstance(metadata, dict) else {}


def _current_category_label(dispatch: dict[str, Any], metadata: dict[str, Any]) -> str:
    current = str(metadata.get('shop_column') or metadata.get('selected_column') or '').strip()
    if current:
        return current
    candidates = dispatch.get('shop_category_candidates') if isinstance(dispatch.get('shop_category_candidates'), list) else []
    return str(candidates[0] or '').strip() if candidates else ''


def _points_near(a: Any, b: Any, *, tolerance: int = 24) -> bool:
    if not (isinstance(a, list) and isinstance(b, list) and len(a) == 2 and len(b) == 2):
        return False
    try:
        ax, ay = int(a[0]), int(a[1])
        bx, by = int(b[0]), int(b[1])
    except Exception:
        return False
    return abs(ax - bx) <= tolerance and abs(ay - by) <= tolerance


def _skip_click_logout_pending(paths: dict[str, Path]) -> bool:
    return worker._payment_authorization_click_skipped(paths) and not worker._logout_completed(paths)


def _runner_bootstrap_in_progress(paths: dict[str, Path]) -> dict[str, Any] | None:
    status_path = paths.get('status')
    newest_runner_context_mtime = 0.0
    if isinstance(status_path, Path) and status_path.exists():
        newest_runner_context_mtime = max(newest_runner_context_mtime, status_path.stat().st_mtime)
    if not isinstance(status_path, Path) or not status_path.exists():
        return {
            'status': 'runner_bootstrap_in_progress',
            'action': 'advance_runner',
            'reason': 'runner status is not available yet; advance_runner must wait for autonomous login/shop bootstrap to finish',
            'terminal': False,
        }
    try:
        payload = json.loads(status_path.read_text(encoding='utf-8'))
    except Exception:
        payload = {}
    status = str(payload.get('status') or '').strip()
    if status in {'login_runner_ready', 'needs_qqma_intervention'}:
        return None
    for key in ('event', 'intervention_report'):
        state_path = paths.get(key)
        if not isinstance(state_path, Path) or not state_path.exists():
            continue
        newest_runner_context_mtime = max(newest_runner_context_mtime, state_path.stat().st_mtime)
        try:
            state_payload = json.loads(state_path.read_text(encoding='utf-8'))
        except Exception:
            continue
        if str(state_payload.get('status') or '').strip() == 'needs_qqma_intervention':
            return None
    flow_state_path = paths.get('flow_state')
    if isinstance(flow_state_path, Path) and flow_state_path.exists():
        flow_state_mtime = flow_state_path.stat().st_mtime
        flow_state = worker._load_flow_state(paths)
        observed_page_type = _page_type_value(flow_state, default='').strip()
        if flow_state_mtime >= newest_runner_context_mtime and observed_page_type not in {'', 'unknown', 'login_page', 'loading_page'}:
            return None
    return {
        'status': 'runner_bootstrap_in_progress',
        'action': 'advance_runner',
        'runner_status': status or 'unknown',
        'reason': 'autonomous login/shop bootstrap is still runner-owned; advance_runner must not race it',
        'terminal': False,
    }


def _capture_result(paths: dict[str, Path]) -> dict[str, Any]:
    capture_payload = worker._observe_current_page(paths)
    return {
        'status': 'observed' if bool(capture_payload.get('ok')) else 'observe_failed',
        'action': 'observe_page',
        'returncode': int(capture_payload.get('returncode') or 0),
        'post_action_capture': dict(capture_payload),
    }


def _mark_main_control_payment_boundary_started(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    relative_point: list[int] | None,
    result: dict[str, Any] | None = None,
) -> None:
    if not isinstance(relative_point, list) or len(relative_point) != 2:
        return
    flow_state, metadata = _flow_state_context(paths)
    if not metadata:
        return
    targets = worker._main_control_page_click_targets(dispatch, metadata, flow_state if isinstance(flow_state, dict) else {}, paths)
    matched_boundary_target = None
    for target in targets:
        if not isinstance(target, dict):
            continue
        if str(target.get('target_type') or '') not in {'buy_button', 'purchase_option'}:
            continue
        if _points_near(target.get('relative_point'), relative_point):
            matched_boundary_target = target
            break
    if not isinstance(matched_boundary_target, dict):
        return
    state = worker._load_autonomous_state(paths)
    state['main_control_steam_authorization_in_flight'] = {
        'started_at': datetime.now(timezone.utc).isoformat(),
        'target_product_name': str(dispatch.get('target_product_name') or ''),
        'entry_point': [int(relative_point[0]), int(relative_point[1])],
    }
    store_action = result.get('store_action') if isinstance(result, dict) and isinstance(result.get('store_action'), dict) else {}
    for key in ('post_variant_payment_reveal', 'post_buy_payment_reveal', 'post_switch_payment_reveal'):
        reveal = store_action.get(key) if isinstance(store_action.get(key), dict) else {}
        if reveal.get('executed') is True:
            state['main_control_post_checkout_reveal'] = {
                'source': key,
                'page_type': _page_type_value(reveal, default=''),
                'screenshot_path': str(reveal.get('screenshot_path') or ''),
                'movement_verified': reveal.get('movement_verified') is True,
                'attempt_count': int(reveal.get('attempt_index') or 0) + 1,
                'movement_signal': str(reveal.get('movement_signal') or ''),
            }
            break
    worker._save_autonomous_state(paths, state)


def _main_control_page_summary(dispatch: dict[str, Any], metadata: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    summary = {
        'target_product_name': str(dispatch.get('target_product_name') or ''),
        'current_category': _current_category_label(dispatch, metadata),
        'page_type': _page_type_value(metadata),
        'current_screenshot_path': str(metadata.get('image_path') or metadata.get('screenshot_path') or ''),
    }
    return {key: value for key, value in summary.items() if value not in ('', None, [], {})}


def _main_control_page_analysis(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    plan: dict[str, Any],
    paths: dict[str, Path],
    *,
    runner_owned_points: list[dict[str, Any]] | None = None,
    visual_grid: dict[str, Any] | None = None,
) -> dict[str, Any]:
    page_context = worker._main_control_page_context(dispatch, metadata, plan, paths)
    inference = metadata.get('screen_inference') if isinstance(metadata.get('screen_inference'), dict) else {}
    signals = {
        'detail_context': page_context.get('detail_context') is True,
        'detail_variant_visible': page_context.get('detail_variant_visible') is True,
        'detail_buy_visible': page_context.get('detail_buy_visible') is True,
        'payment_page_like': page_context.get('payment_page_like') is True,
        'logout_pending_after_skip_click': page_context.get('logout_pending_after_skip_click') is True,
    }
    analysis = {
        'page_type': str(page_context.get('page_type') or 'unknown'),
        'current_screenshot_path': str(metadata.get('image_path') or metadata.get('screenshot_path') or ''),
        'initial_judgment': {
            'page_type': str(page_context.get('page_type') or 'unknown'),
            'raw_page_type': str(page_context.get('raw_page_type') or 'unknown'),
            'method': str(inference.get('method') or metadata.get('page_type_inference') or ''),
            'confidence': inference.get('confidence'),
            'anchors': inference.get('anchors') or [],
            'hint_rule': 'local initial judgment only; may differ from the actual page and must be verified against the current screenshot before any decision',
        },
        'signals': {key: value for key, value in signals.items() if value},
        'runner_owned_points': runner_owned_points if isinstance(runner_owned_points, list) else [],
    }
    if isinstance(visual_grid, dict) and visual_grid:
        analysis['visual_grid'] = {
            key: visual_grid.get(key)
            for key in ('ok', 'grid_json', 'overlay_image', 'rows', 'cols', 'blockers')
            if key in visual_grid and visual_grid.get(key) not in ('', None, [])
        }
    return {
        key: value for key, value in analysis.items()
        if value not in ('', None, [], {}, {'page_type': 'unknown', 'raw_page_type': 'unknown', 'method': '', 'confidence': None, 'anchors': []})
    }


def _main_control_payment_plan(metadata: dict[str, Any], flow_state: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any]:
    raw_page_type = _page_type_value(metadata, default=_page_type_value(flow_state, default=''))
    if raw_page_type != 'payment_page' and not _skip_click_logout_pending(paths):
        return flow_state
    matched = flow_state.get('matched_target') if isinstance(flow_state.get('matched_target'), dict) else {}
    if not matched:
        return flow_state
    updated = dict(flow_state)
    updated['page_type'] = 'payment_page'
    if _skip_click_logout_pending(paths):
        updated['authorization_boundary_recorded'] = True
    return updated


def _steam_authorization_chain_result(
    *,
    status: str,
    reason: str,
    signal: str,
    required_next_action: str | None = None,
    authorization_result: str = '',
    runner_actions: list[dict[str, Any]] | None = None,
    metadata: dict[str, Any] | None = None,
    flow_state: dict[str, Any] | None = None,
    page_analysis: dict[str, Any] | None = None,
) -> dict[str, Any]:
    flow_state_for_model = dict(flow_state) if isinstance(flow_state, dict) else {}
    result: dict[str, Any] = {
        'status': status,
        'action': 'advance_runner',
        'reason': reason,
        'page_observation': {
            'runner_signal': signal,
            'page_type': _page_type_value(metadata or {}, default=''),
            'current_screenshot_path': str((metadata or {}).get('image_path') or (metadata or {}).get('screenshot_path') or ''),
        },
        'flow_state': flow_state_for_model,
        'observed_metadata': metadata if isinstance(metadata, dict) else {},
    }
    if isinstance(page_analysis, dict) and page_analysis:
        result['page_analysis'] = page_analysis
    if required_next_action:
        result['required_next_action'] = required_next_action
        if required_next_action == 'advance_runner':
            result['decision_prompt'] = 'steam_authorization_chain=runner_owned_in_progress | QQMA must not inspect or act on Steam page details directly | only call advance_runner until runner reports the authorization-chain result'
        elif required_next_action == 'coordinate_click':
            result['decision_prompt'] = 'steam_authorization_chain=qqma_visual_authorization_boundary | read the current Steam screenshot directly | verify target product name, expected USD price, and final green authorize button from the current screenshot before acting | if all three match, issue coordinate_click with agent_decision.page_type=payment_page and target_type=authorize_button on the authorize button | if target product and expected USD price match but the authorize button is still not visible after the runner-owned first reveal, QQMA may issue one bounded scroll_store follow-up from the current payment page before observing again'
        elif required_next_action == 'scroll_store':
            result['decision_prompt'] = 'steam_authorization_chain=qqma_visual_authorization_boundary_followup_scroll | runner-owned first reveal is already complete | read the current Steam screenshot directly | only if target product name and expected USD price already match but the final authorize button is still not visible, issue one bounded scroll_store on payment_page and then re-observe the returned fresh screenshot before any click'
        elif required_next_action == 'logout_account':
            result['decision_prompt'] = 'steam_authorization_chain=authorization_boundary_complete | the Steam authorization boundary is already recorded | QQMA must dispatch logout_account next and then advance_runner only to verify logout'
        elif required_next_action == 'abort_with_report':
            result['decision_prompt'] = 'steam_authorization_chain=visual_authorization_failed | the current Steam authorization screenshot cannot be safely closed into a verified authorize-button click | abort_with_report now for manual handoff; do not logout and do not invent another reveal step'
    if authorization_result:
        result['authorization_result'] = authorization_result
        result['page_observation']['authorization_result'] = authorization_result
    if isinstance(runner_actions, list) and runner_actions:
        result['runner_actions'] = runner_actions
    return result


def _advance_runner_for_main_control_steam_authorization(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    metadata: dict[str, Any],
    flow_state: dict[str, Any],
) -> dict[str, Any] | None:
    state = worker._load_autonomous_state(paths)
    in_flight = isinstance(state.get('main_control_steam_authorization_in_flight'), dict)
    flow_state = _main_control_payment_plan(metadata, flow_state, paths)
    logout_pending = worker._payment_authorization_click_skipped(paths) and not worker._logout_completed(paths)
    observed_page_type = str(
        metadata.get('page_type')
        or flow_state.get('page_type')
        or ''
    ).strip()
    payment_page_observed = observed_page_type == 'payment_page'
    if not in_flight and not logout_pending and not payment_page_observed:
        return None
    if worker._payment_authorization_click_skipped(paths):
        return _steam_authorization_chain_result(status='qqma_main_control_observed', reason='Steam authorization boundary is already recorded under skip-click policy; QQMA must dispatch logout_account next', signal='steam_authorization_chain_complete', required_next_action='logout_account', authorization_result='skip_click_completed', metadata=metadata, flow_state=flow_state, page_analysis=_main_control_page_analysis(dispatch, metadata, flow_state, paths))
    if worker._payment_authorization_completed(paths):
        return _steam_authorization_chain_result(status='qqma_main_control_observed', reason='Steam authorization click is already recorded; QQMA must dispatch logout_account next', signal='steam_authorization_chain_complete', required_next_action='logout_account', authorization_result='confirm_payment_executed', metadata=metadata, flow_state=flow_state, page_analysis=_main_control_page_analysis(dispatch, metadata, flow_state, paths))
    last_reveal = state.get('main_control_post_checkout_reveal') if isinstance(state.get('main_control_post_checkout_reveal'), dict) else {}
    if in_flight and not last_reveal:
        return _steam_authorization_chain_result(status='qqma_main_control_observed', reason='runner is still waiting for the Steam authorization page to stabilize after the buy click; QQMA must keep polling advance_runner until the payment screenshot is ready', signal='steam_authorization_chain_running', required_next_action='advance_runner', metadata=metadata, flow_state=flow_state, page_analysis=_main_control_page_analysis(dispatch, metadata, flow_state, paths))

    if payment_page_observed:
        authorize_visible = bool(flow_state.get('authorization_button_visible'))
        required_action = 'coordinate_click' if authorize_visible else 'scroll_store'
        reason = (
            'runner has already completed the 2s plus downward reveal; QQMA must now use the current Steam screenshot as primary evidence, '
            'verify product name, USD price, and authorize button, then issue coordinate_click on the authorize button'
            if authorize_visible
            else 'runner has already completed the first 2s plus downward reveal; QQMA must read the current Steam screenshot directly and, because the target product/price are already on-screen but the authorize button is still not visible, may issue one bounded payment-page scroll_store follow-up before observing again'
        )
        return _steam_authorization_chain_result(
            status='qqma_main_control_observed',
            reason=reason,
            signal='steam_authorization_visual_handoff_ready',
            required_next_action=required_action,
            metadata=metadata,
            flow_state=flow_state,
            page_analysis=_main_control_page_analysis(dispatch, metadata, flow_state, paths),
        )

    movement_verified = last_reveal.get('movement_verified') if isinstance(last_reveal, dict) else None
    if movement_verified is False:
        reason = 'runner-owned post-buy Steam checkout reveal failed to prove viewport movement; require QQMA intervention immediately and do not continue logout'
    elif isinstance(last_reveal, dict) and last_reveal:
        reason = 'runner recorded a post-buy Steam checkout reveal but did not hand back a usable payment_page screenshot; require QQMA intervention instead of adding another standalone scroll or logging out'
    else:
        reason = 'payment_page was reached without a recorded post-buy Steam checkout reveal result; require QQMA intervention instead of inventing logout or blind scrolls'
    return _steam_authorization_chain_result(status='qqma_main_control_observed', reason=reason, signal='steam_authorization_chain_failed', required_next_action='abort_with_report', authorization_result='authorization_button_not_revealed', metadata=metadata, flow_state=flow_state, page_analysis=_main_control_page_analysis(dispatch, metadata, flow_state, paths))


def _strip_main_control_planner_guidance(metadata: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    page_type = _page_type_value(metadata, default=_page_type_value(plan, default='')).strip()
    if page_type not in {'shop_page', 'product_detail_page'}:
        return plan
    if not isinstance(plan, dict):
        return {}
    updated = dict(plan)
    updated.pop('next_command', None)
    updated.pop('reason', None)
    if page_type == 'shop_page':
        updated.pop('candidates', None)
        updated.pop('matched_candidate', None)
        updated.pop('matched_target', None)
    return updated


def _main_control_suggested_next_tools(dispatch: dict[str, Any], result: dict[str, Any], paths: dict[str, Path]) -> list[str]:
    status = str(result.get('status') or '')
    if status == 'runner_bootstrap_in_progress':
        return ['advance_runner']
    if status != 'qqma_main_control_observed':
        return ['advance_runner']
    required_next_action = str(result.get('required_next_action') or '').strip()
    if required_next_action == 'logout_account':
        return ['logout_account', 'advance_runner']
    if required_next_action == 'abort_with_report':
        return ['abort_with_report']
    suggestions = ['coordinate_click', 'scroll_store', 'advance_runner', 'abort_with_report']
    if required_next_action and required_next_action in suggestions:
        suggestions = [required_next_action] + [tool for tool in suggestions if tool != required_next_action]
    return suggestions


def _main_control_decision_prompt(dispatch: dict[str, Any], metadata: dict[str, Any], plan: dict[str, Any], paths: dict[str, Path]) -> str:
    current_category = _current_category_label(dispatch, metadata)
    blockers = plan.get('blockers') if isinstance(plan.get('blockers'), list) else []
    parts = [
        f'target={str(dispatch.get("target_product_name") or "")}',
        f'expected_usd={str(dispatch.get("expected_usd_price") or dispatch.get("max_usd_price") or "")}',
    ]
    screenshot_path = str(metadata.get('image_path') or metadata.get('screenshot_path') or '').strip()
    if screenshot_path:
        parts.append(f'current_screenshot={screenshot_path}')
        parts.append(f'image_read_rule=read {screenshot_path} directly with the image tool before deciding the next tool')
    if current_category:
        parts.append(f'current_category={current_category}')
    if blockers:
        parts.append('blockers=' + '; '.join(str(item)[:120] for item in blockers[:3]))
    parts.append('evidence_rule=current screenshot is the primary evidence; do not rely on local page_type, OCR summaries, runner-enriched text, prebuilt click targets, or stale coordinates')
    parts.append('click_rule=derive coordinate_click directly from the current screenshot; do not reuse old shop-card or detail/popup coordinates')
    parts.append('movement_rule=scroll_store is the only movement tool; after any coordinate_click or scroll, use the returned fresh screenshot first and only call advance_runner again if the tool response does not already include one')
    if worker._payment_authorization_click_skipped(paths) and not worker._logout_completed(paths):
        parts.append('logout_rule=skip-click authorization boundary is already recorded; issue logout_account now')
    return ' | '.join(parts)


def _advance_runner_for_main_control(dispatch: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any]:
    bootstrap_wait = _runner_bootstrap_in_progress(paths)
    if bootstrap_wait:
        return bootstrap_wait
    capture = _capture_result(paths)
    observation = worker._latest_observation(capture)
    metadata = worker._load_observation_metadata(observation)
    if not metadata:
        return {
            **capture,
            'status': 'qqma_main_control_observed',
            'action': 'advance_runner',
            'flow_state': {},
            'observed_metadata': {},
            'decision_prompt': 'runner capture exists but metadata is unavailable; use the current screenshot path if present and call advance_runner again or abort_with_report.',
            'visual_grid': {},
        }
    store_runner = worker._load_store_page_runner()
    metadata = worker._infer_store_runner_page_type(store_runner, metadata, target_product_name=dispatch.get('target_product_name') or '')
    metadata = worker._canonicalize_product_detail_page_type(dispatch, metadata, paths)
    flow_state = worker._current_flow_state(dispatch, metadata, paths)
    flow_state = _main_control_payment_plan(metadata, flow_state, paths)
    observed_flow_state = dict(flow_state) if isinstance(flow_state, dict) else {}
    payment_boundary_result = _advance_runner_for_main_control_steam_authorization(dispatch, paths, metadata, flow_state)
    if payment_boundary_result:
        return payment_boundary_result
    flow_state = _strip_main_control_planner_guidance(metadata, flow_state)
    worker._write_flow_state(paths, metadata, flow_state)
    worker._write_page_fact(paths, metadata)
    page_context = worker._main_control_page_context(dispatch, metadata, observed_flow_state, paths)
    result = dict(capture)
    result.update({
        'status': 'qqma_main_control_observed',
        'action': 'advance_runner',
        'flow_state': flow_state,
        'observed_metadata': metadata,
        'decision_prompt': _main_control_decision_prompt(dispatch, metadata, flow_state, paths),
    })
    if page_context.get('logout_pending_after_skip_click') is True:
        result['required_next_action'] = 'logout_account'
    return result
