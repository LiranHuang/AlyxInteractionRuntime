from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from qq_agent_service.app import qqma_recharge_login_worker as worker


def _purchase_plan_context(paths: dict[str, Path]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    payload = worker._load_purchase_plan(paths)
    plan = payload.get('purchase_plan') if isinstance(payload.get('purchase_plan'), dict) else payload
    metadata = worker._load_observation_metadata({
        'screen_id': payload.get('screen_id') if isinstance(payload, dict) else '',
        'metadata_path': payload.get('metadata_path') if isinstance(payload, dict) else '',
        'screenshot_path': payload.get('screenshot_path') if isinstance(payload, dict) else '',
    })
    return payload if isinstance(payload, dict) else {}, plan if isinstance(plan, dict) else {}, metadata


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


def _latest_screenshot_path(result: dict[str, Any]) -> str:
    capture = result.get('post_action_capture') if isinstance(result.get('post_action_capture'), dict) else {}
    store_action = result.get('store_action') if isinstance(result.get('store_action'), dict) else {}
    purchase_plan = result.get('purchase_plan') if isinstance(result.get('purchase_plan'), dict) else {}
    for container in (
        capture,
        store_action,
        store_action.get('post_variant_payment_reveal') if isinstance(store_action.get('post_variant_payment_reveal'), dict) else {},
        store_action.get('post_buy_payment_reveal') if isinstance(store_action.get('post_buy_payment_reveal'), dict) else {},
        purchase_plan.get('post_variant_payment_reveal') if isinstance(purchase_plan.get('post_variant_payment_reveal'), dict) else {},
        purchase_plan.get('post_buy_payment_reveal') if isinstance(purchase_plan.get('post_buy_payment_reveal'), dict) else {},
    ):
        path = str(container.get('screenshot_path') or container.get('image_path') or '').strip()
        if path:
            return path
    return ''


def _steam_authorize_button_visible(result: dict[str, Any]) -> bool:
    path = worker._local_artifact_path(_latest_screenshot_path(result))
    if not path or not path.exists():
        return False
    try:
        from PIL import Image

        image = Image.open(path).convert('RGB')
    except Exception:
        return False
    width, height = image.size
    crop = image.crop((round(width * 0.72), round(height * 0.40), round(width * 0.97), round(height * 0.82)))
    green_pixels = 0
    for red, green, blue in crop.getdata():
        if green >= 100 and red >= 80 and blue <= 60 and green > red + 8:
            green_pixels += 1
    return green_pixels >= 900


def _payment_reveal_attempt_count(paths: dict[str, Path]) -> int:
    history_dir = paths.get('command_history')
    count = 0
    if history_dir and history_dir.exists():
        for path in history_dir.glob('*.json'):
            try:
                payload = json.loads(path.read_text(encoding='utf-8'))
            except Exception:
                continue
            if isinstance(payload, dict) and str(payload.get('action') or '') == 'reveal_payment_authorize':
                count += 1
    state = worker._load_autonomous_state(paths)
    state_count = int(state.get('payment_authorize_reveal_attempts') or 0)
    return max(count, state_count)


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
    purchase_plan_path = paths.get('purchase_plan')
    if isinstance(purchase_plan_path, Path) and purchase_plan_path.exists():
        purchase_plan_mtime = purchase_plan_path.stat().st_mtime
        purchase_plan_payload = worker._load_purchase_plan(paths)
        plan = purchase_plan_payload.get('purchase_plan') if isinstance(purchase_plan_payload.get('purchase_plan'), dict) else {}
        observed_screen_id = str(purchase_plan_payload.get('screen_id') or plan.get('screen_id') or '').strip()
        if purchase_plan_mtime >= newest_runner_context_mtime and observed_screen_id not in {'', 'unknown', 'login_page', 'loading_page'}:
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
    _payload, plan, metadata = _purchase_plan_context(paths)
    if not metadata:
        return
    targets = _main_control_page_targets(dispatch, metadata, plan if isinstance(plan, dict) else {}, paths)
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
        'buy_target_label': str(matched_boundary_target.get('label') or ''),
    }
    store_action = result.get('store_action') if isinstance(result, dict) and isinstance(result.get('store_action'), dict) else {}
    for key in ('post_variant_payment_reveal', 'post_buy_payment_reveal', 'post_switch_payment_reveal'):
        reveal = store_action.get(key) if isinstance(store_action.get(key), dict) else {}
        if reveal.get('executed') is True:
            state['payment_authorize_reveal_attempted'] = True
            state['payment_authorize_reveal_attempts'] = max(int(state.get('payment_authorize_reveal_attempts') or 0), 1)
            state['main_control_post_checkout_reveal'] = {
                'source': key,
                'screen_id': str(reveal.get('screen_id') or ''),
                'screenshot_path': str(reveal.get('screenshot_path') or ''),
            }
            break
    worker._save_autonomous_state(paths, state)


def _main_control_internal_screen_class(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    plan: dict[str, Any],
    paths: dict[str, Path],
) -> str:
    raw_screen_id = str(metadata.get('screen_id') or plan.get('screen_id') or 'unknown').strip() or 'unknown'
    if _skip_click_logout_pending(paths):
        return 'logout_pending_after_skip_click'
    if raw_screen_id != 'unknown':
        return raw_screen_id
    screenshot_path = str(metadata.get('image_path') or metadata.get('screenshot_path') or '')
    ocr_text = str(metadata.get('ocr_text') or '').lower()
    runner = worker._load_store_page_runner()
    try:
        detail_variant = runner.visual_target_detail_variant_candidate(dispatch, metadata)
    except Exception:
        detail_variant = None
    if isinstance(detail_variant, dict):
        return 'product_detail_variant_page'
    try:
        detail_buy = runner.visual_target_detail_buy_candidate(dispatch, metadata)
    except Exception:
        detail_buy = None
    if isinstance(detail_buy, dict):
        return 'product_detail_variant_page'
    candidates = plan.get('candidates') if isinstance(plan.get('candidates'), list) else []
    for candidate in candidates[:12]:
        if not isinstance(candidate, dict):
            continue
        if candidate.get('variant_label') or candidate.get('price_text') or candidate.get('price_usd') or candidate.get('usd_price'):
            return 'product_detail_variant_page'
    matched = plan.get('matched_candidate') if isinstance(plan.get('matched_candidate'), dict) else {}
    if matched and ('$' in ocr_text or 'usd' in ocr_text):
        return 'payment_page_like'
    if screenshot_path:
        if worker._looks_like_wotb_login_page(screenshot_path) or worker._looks_like_wotb_logged_out_start_page(screenshot_path):
            return 'login_page'
    return 'unknown'


def _main_control_page_targets(
    dispatch: dict[str, Any],
    metadata: dict[str, Any],
    plan: dict[str, Any],
    paths: dict[str, Path],
) -> list[dict[str, Any]]:
    screen_class = _main_control_internal_screen_class(dispatch, metadata, plan, paths)
    screenshot_path = str(metadata.get('image_path') or metadata.get('screenshot_path') or '')
    runner = worker._load_store_page_runner()
    targets: list[dict[str, Any]] = []

    def add_target(
        target_type: str,
        label: str,
        point: Any,
        *,
        price_text: str = '',
        category: str = '',
        reason: str = '',
    ) -> None:
        if not isinstance(point, list) or len(point) != 2:
            return
        try:
            relative_point = [int(point[0]), int(point[1])]
        except Exception:
            return
        target = {'target_type': target_type, 'label': str(label or '').strip(), 'relative_point': relative_point}
        if price_text:
            target['price_text'] = str(price_text)
        if category:
            target['category'] = str(category)
        if reason:
            target['reason'] = str(reason)
        targets.append(target)

    if screen_class in {'news_popup', 'product_popup'}:
        add_target('popup_close', 'close_popup', worker._top_left_close_point(screenshot_path), reason='close popup via visible top-left X')
    elif screen_class == 'task_popup':
        confirm_point = worker._center_green_confirm_popup_point(screenshot_path)
        add_target('popup_primary', 'confirm_popup', confirm_point, reason='green confirmation anchor in current popup')
        add_target('popup_close', 'close_popup', worker._top_left_close_point(screenshot_path), reason='fallback top-left close anchor')
    elif screen_class in {'lobby_page', 'profile_page'}:
        shop_entry_point = None
        if hasattr(runner, 'top_right_shop_cart_entry_point'):
            try:
                shop_entry_point = runner.top_right_shop_cart_entry_point(metadata)
            except Exception:
                shop_entry_point = None
        add_target('shop_entry', 'enter_shop', shop_entry_point, reason='top-right shop entry inferred from current screenshot')

    if screen_class in {'shop_page', 'product_page'}:
        for category in ([str(item or '').strip() for item in dispatch.get('shop_category_candidates') or []] + [str(dispatch.get('ingame_shop_category_hint') or '').strip()]):
            if not category:
                continue
            try:
                category_point = runner.category_point_from_metadata(metadata, category, allow_fallback=False)
            except Exception:
                category_point = {}
            if isinstance(category_point, dict) and category_point.get('ok'):
                add_target(
                    'category',
                    str(category_point.get('label') or category),
                    category_point.get('relative_point'),
                    category=str(category_point.get('category') or category),
                    reason=str(category_point.get('reason') or 'category rail point verified from current screenshot'),
                )
        candidates = plan.get('candidates') if isinstance(plan.get('candidates'), list) else []
        for candidate in candidates[:12]:
            if not isinstance(candidate, dict):
                continue
            add_target(
                'product_card',
                str(candidate.get('product_name') or candidate.get('name') or ''),
                candidate.get('relative_center') or candidate.get('center') or candidate.get('click_point'),
                price_text=str(candidate.get('price_text') or candidate.get('price_usd') or candidate.get('usd_price') or ''),
                reason='visible OCR candidate in current shop viewport',
            )

    if screen_class in {'product_detail_page', 'product_detail_variant_page'}:
        visual_variant = runner.visual_target_detail_variant_candidate(dispatch, metadata)
        if isinstance(visual_variant, dict):
            add_target(
                'purchase_option',
                str(visual_variant.get('variant_label') or visual_variant.get('product_name') or dispatch.get('target_product_name') or ''),
                runner.candidate_relative_point(visual_variant),
                price_text=str(visual_variant.get('price_text') or visual_variant.get('price_usd') or visual_variant.get('usd_price') or ''),
                reason='runner visual fallback found the target xN purchase option on the current detail page',
            )
        candidates = plan.get('candidates') if isinstance(plan.get('candidates'), list) else []
        for candidate in candidates[:12]:
            if not isinstance(candidate, dict):
                continue
            label = str(candidate.get('variant_label') or candidate.get('product_name') or candidate.get('name') or '')
            target_type = 'purchase_option' if candidate.get('variant_label') or candidate.get('price_text') else 'detail_target'
            add_target(
                target_type,
                label,
                candidate.get('relative_center') or candidate.get('center') or candidate.get('click_point'),
                price_text=str(candidate.get('price_text') or candidate.get('price_usd') or candidate.get('usd_price') or ''),
                reason='visible OCR purchase option / detail candidate',
            )
        visual_buy_candidate = runner.visual_target_detail_buy_candidate(dispatch, metadata)
        if isinstance(visual_buy_candidate, dict):
            add_target(
                'buy_button',
                str(visual_buy_candidate.get('variant_label') or visual_buy_candidate.get('product_name') or dispatch.get('target_product_name') or 'buy'),
                runner.candidate_relative_point(visual_buy_candidate),
                price_text=str(visual_buy_candidate.get('price_text') or visual_buy_candidate.get('price_usd') or visual_buy_candidate.get('usd_price') or ''),
                reason='green buy button visual anchor on current detail page',
            )
        add_target('buy_button', 'buy', runner.green_product_buy_button_point(screenshot_path), reason='fallback green buy button point on current detail page')
    return targets


def _main_control_page_summary(dispatch: dict[str, Any], metadata: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    ocr_text = str(metadata.get('ocr_text') or '').strip()
    summary = {
        'target_product_name': str(dispatch.get('target_product_name') or ''),
        'current_category': _current_category_label(dispatch, metadata),
        'ocr_excerpt': ocr_text[:400],
    }
    if isinstance(plan.get('matched_candidate'), dict):
        matched = plan['matched_candidate']
        summary['matched_candidate'] = {
            'product_name': str(matched.get('product_name') or matched.get('name') or ''),
            'price_text': str(matched.get('price_text') or matched.get('price_usd') or matched.get('usd_price') or ''),
            'relative_point': matched.get('relative_center') or matched.get('center') or matched.get('click_point'),
        }
    return {key: value for key, value in summary.items() if value not in ('', None, [], {})}


def _main_control_payment_plan(metadata: dict[str, Any], plan: dict[str, Any], paths: dict[str, Path]) -> dict[str, Any]:
    raw_screen_id = str(metadata.get('screen_id') or plan.get('screen_id') or '')
    if raw_screen_id != 'payment_page' and not _skip_click_logout_pending(paths):
        return plan
    matched = plan.get('matched_candidate') if isinstance(plan.get('matched_candidate'), dict) else {}
    if not matched:
        return plan
    if _skip_click_logout_pending(paths):
        updated = dict(plan)
        updated['screen_id'] = 'payment_page'
        updated['authorization_button_visible'] = True
        updated['next_command'] = 'logout_account'
        updated['reason'] = 'skip-click authorization boundary is already recorded; stop re-checking payment_page and perform verified logout immediately'
        return updated
    reveal_attempts = _payment_reveal_attempt_count(paths)
    state = worker._load_autonomous_state(paths)
    post_checkout_reveal_executed = isinstance(state.get('main_control_post_checkout_reveal'), dict)
    authorize_visible = _steam_authorize_button_visible({
        'post_action_capture': {'screen_id': 'payment_page', 'screenshot_path': str(metadata.get('image_path') or metadata.get('screenshot_path') or '')},
        'purchase_plan': plan,
    })
    updated = dict(plan)
    updated['authorization_button_visible'] = authorize_visible
    updated['reveal_payment_authorize_attempts'] = reveal_attempts
    if not authorize_visible:
        updated['next_command'] = 'logout_account'
        if post_checkout_reveal_executed:
            updated['reason'] = 'runner already consumed the only allowed post-buy 5s plus one downward reveal inside the same buy action; the authorize button is still not visible, so do not emit any standalone payment reveal and logout instead'
            return updated
        updated['reason'] = 'payment_page was reached without a recorded post-buy reveal result; standalone payment reveals are removed, so do not create a separate reveal step here and logout instead'
        return updated
    return updated


def _main_control_fast_click_target(plan: dict[str, Any], page_targets: list[dict[str, Any]], screen_class: str) -> dict[str, Any] | None:
    if screen_class not in {'shop_page', 'product_page'}:
        return None
    matched = plan.get('matched_candidate') if isinstance(plan.get('matched_candidate'), dict) else {}
    if not matched:
        return None
    matched_name = str(matched.get('product_name') or matched.get('name') or '').strip()
    matched_point = matched.get('relative_center') or matched.get('center') or matched.get('click_point')
    for target in page_targets:
        if not isinstance(target, dict):
            continue
        if str(target.get('target_type') or '') != 'product_card':
            continue
        if matched_name and str(target.get('label') or '').strip() != matched_name:
            continue
        target_point = target.get('relative_point')
        if isinstance(matched_point, list) and _points_near(target_point, matched_point, tolerance=12):
            return target
    return None


def _steam_authorization_chain_result(
    *,
    status: str,
    reason: str,
    signal: str,
    required_next_action: str | None = None,
    authorization_result: str = '',
    runner_actions: list[dict[str, Any]] | None = None,
    metadata: dict[str, Any] | None = None,
    plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    plan_for_model = dict(plan) if isinstance(plan, dict) else {}
    plan_for_model.pop('next_command', None)
    plan_for_model.pop('reason', None)
    result: dict[str, Any] = {
        'status': status,
        'action': 'advance_runner',
        'reason': reason,
        'ocr_page_summary': {'runner_signal': signal, 'ocr_excerpt': str((metadata or {}).get('ocr_text') or '')[:220]},
        'ocr_click_targets': [],
        'purchase_plan': plan_for_model,
        'observed_metadata': metadata if isinstance(metadata, dict) else {},
    }
    if required_next_action:
        result['required_next_action'] = required_next_action
        if required_next_action == 'advance_runner':
            result['decision_prompt'] = 'steam_authorization_chain=runner_owned_in_progress | QQMA must not inspect or act on Steam page details directly | only call advance_runner until runner reports the authorization-chain result'
        elif required_next_action == 'logout_account':
            result['decision_prompt'] = 'steam_authorization_chain=runner_owned_complete | runner has finished confirm_payment/skip-click handling | QQMA must dispatch logout_account next and then advance_runner only to verify logout'
    if authorization_result:
        result['authorization_result'] = authorization_result
        result['ocr_page_summary']['authorization_result'] = authorization_result
    if isinstance(runner_actions, list) and runner_actions:
        result['runner_actions'] = runner_actions
    return result


def _advance_runner_for_main_control_steam_authorization(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    metadata: dict[str, Any],
    plan: dict[str, Any],
) -> dict[str, Any] | None:
    state = worker._load_autonomous_state(paths)
    in_flight = isinstance(state.get('main_control_steam_authorization_in_flight'), dict)
    plan = _main_control_payment_plan(metadata, plan, paths)
    screen_class = _main_control_internal_screen_class(dispatch, metadata, plan, paths)
    if not in_flight and screen_class not in {'payment_page', 'payment_page_like', 'loading_page', 'login_page', 'logout_pending_after_skip_click'}:
        return None
    if worker._payment_authorization_click_skipped(paths):
        return _steam_authorization_chain_result(status='runner_owned_steam_authorization_chain_complete', reason='runner completed the Steam authorization boundary under skip-click policy; QQMA must dispatch logout_account next', signal='steam_authorization_chain_complete', required_next_action='logout_account', authorization_result='skip_click_completed', metadata=metadata, plan=plan)
    if worker._payment_authorization_completed(paths):
        return _steam_authorization_chain_result(status='runner_owned_steam_authorization_chain_complete', reason='runner completed the Steam authorization click path; QQMA must dispatch logout_account next', signal='steam_authorization_chain_complete', required_next_action='logout_account', authorization_result='confirm_payment_executed', metadata=metadata, plan=plan)
    if screen_class not in {'payment_page', 'payment_page_like'}:
        return _steam_authorization_chain_result(status='runner_owned_steam_authorization_chain_running', reason='runner is waiting for the Steam authorization page to stabilize before continuing the boundary sequence', signal='steam_authorization_chain_running', required_next_action='advance_runner', metadata=metadata, plan=plan)

    matched = plan.get('matched_candidate') if isinstance(plan.get('matched_candidate'), dict) else {}
    authorize_visible = plan.get('authorization_button_visible') is True
    runner_actions: list[dict[str, Any]] = []
    command = worker._autonomous_confirm_payment_command(dispatch, matched, metadata) if matched and authorize_visible else None
    if command:
        worker._save_autonomous_state(paths, state)
        step_result = worker._execute_local_first_runner_command(dispatch, paths, command)
        runner_actions.append({'action': str(command.get('action') or ''), 'status': str(step_result.get('status') or '')})
        latest_capture = _capture_result(paths)
        observation = worker._latest_observation(latest_capture)
        refreshed_metadata = worker._load_observation_metadata(observation)
        if refreshed_metadata:
            runner = worker._load_store_page_runner()
            refreshed_metadata = runner.infer_screen_id(runner.enrich_metadata_with_ocr(refreshed_metadata, target_product_name=dispatch.get('target_product_name')))
            refreshed_plan = _main_control_payment_plan(refreshed_metadata, worker._current_purchase_plan(dispatch, refreshed_metadata), paths)
            worker._write_current_purchase_plan(paths, refreshed_metadata, refreshed_plan)
            metadata = refreshed_metadata
            plan = refreshed_plan
        if worker._payment_authorization_click_skipped(paths):
            return _steam_authorization_chain_result(status='runner_owned_steam_authorization_chain_complete', reason='runner completed the Steam authorization boundary under skip-click policy; QQMA must dispatch logout_account next', signal='steam_authorization_chain_complete', required_next_action='logout_account', authorization_result='skip_click_completed', runner_actions=runner_actions, metadata=metadata, plan=plan)
        if worker._payment_authorization_completed(paths):
            return _steam_authorization_chain_result(status='runner_owned_steam_authorization_chain_complete', reason='runner completed the Steam authorization click path; QQMA must dispatch logout_account next', signal='steam_authorization_chain_complete', required_next_action='logout_account', authorization_result='confirm_payment_executed', runner_actions=runner_actions, metadata=metadata, plan=plan)
        return _steam_authorization_chain_result(status='runner_owned_steam_authorization_chain_running', reason='runner is executing the Steam authorization chain; QQMA must keep polling advance_runner until the boundary finishes', signal='steam_authorization_chain_running', required_next_action='advance_runner', runner_actions=runner_actions, metadata=metadata, plan=plan)
    return _steam_authorization_chain_result(status='runner_owned_steam_authorization_chain_complete', reason='runner does not emit standalone payment reveals on payment_page; the only allowed reveal is the immediate post-buy 5s plus one downward scroll, so QQMA must dispatch logout_account next when the authorize button is still absent', signal='steam_authorization_chain_complete', required_next_action='logout_account', authorization_result='authorization_button_not_revealed', metadata=metadata, plan=plan)


def _strip_main_control_planner_guidance(metadata: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    screen_id = str(metadata.get('screen_id') or plan.get('screen_id') or '').strip()
    if screen_id not in {'shop_page', 'product_page', 'product_detail_page', 'product_popup'}:
        return plan
    if not isinstance(plan, dict):
        return {}
    updated = dict(plan)
    updated.pop('next_command', None)
    updated.pop('reason', None)
    return updated


def _main_control_suggested_next_tools(dispatch: dict[str, Any], result: dict[str, Any], paths: dict[str, Path]) -> list[str]:
    status = str(result.get('status') or '')
    if status == 'runner_bootstrap_in_progress':
        return ['advance_runner']
    if status == 'runner_owned_steam_authorization_chain_running':
        return ['advance_runner']
    if status == 'runner_owned_steam_authorization_chain_complete':
        return ['logout_account', 'advance_runner']
    if status != 'qqma_main_control_observed':
        return ['advance_runner']
    plan = result.get('purchase_plan') if isinstance(result.get('purchase_plan'), dict) else {}
    metadata = result.get('observed_metadata') if isinstance(result.get('observed_metadata'), dict) else {}
    screen_class = _main_control_internal_screen_class(dispatch, metadata, plan, paths)
    if screen_class == 'logout_pending_after_skip_click':
        return ['logout_account', 'advance_runner']
    if screen_class in {'payment_page', 'payment_page_like'} and isinstance(plan.get('matched_candidate'), dict):
        return ['advance_runner']
    by_screen = {
        'loading_page': ['advance_runner'],
        'news_popup': ['coordinate_click', 'advance_runner'],
        'task_popup': ['coordinate_click', 'advance_runner'],
        'product_popup': ['coordinate_click', 'advance_runner'],
        'lobby_page': ['coordinate_click', 'advance_runner'],
        'profile_page': ['coordinate_click', 'advance_runner'],
        'shop_page': ['coordinate_click', 'scroll_store', 'advance_runner'],
        'product_page': ['coordinate_click', 'scroll_store', 'advance_runner'],
        'product_detail_page': ['coordinate_click', 'advance_runner'],
        'product_detail_variant_page': ['coordinate_click', 'advance_runner'],
        'payment_page': ['advance_runner'],
        'payment_page_like': ['advance_runner'],
        'logout_pending_after_skip_click': ['logout_account', 'advance_runner'],
        'human_verification_page': ['abort_with_report', 'advance_runner'],
        'unknown': ['advance_runner', 'abort_with_report'],
    }
    suggestions: list[str] = []
    for tool in by_screen.get(screen_class, by_screen['unknown']):
        if tool not in suggestions:
            suggestions.append(tool)
    return suggestions


def _main_control_decision_prompt(dispatch: dict[str, Any], metadata: dict[str, Any], plan: dict[str, Any], paths: dict[str, Path]) -> str:
    screen_class = _main_control_internal_screen_class(dispatch, metadata, plan, paths)
    current_category = _current_category_label(dispatch, metadata)
    blockers = plan.get('blockers') if isinstance(plan.get('blockers'), list) else []
    matched = plan.get('matched_candidate') if isinstance(plan.get('matched_candidate'), dict) else {}
    matched_name = str(matched.get('product_name') or matched.get('name') or '')
    matched_price = str(matched.get('price_text') or matched.get('price_usd') or matched.get('usd_price') or '')
    ocr_text = str(metadata.get('ocr_text') or '').strip()
    parts = [f'target={str(dispatch.get("target_product_name") or "")}', f'expected_usd={str(dispatch.get("expected_usd_price") or dispatch.get("max_usd_price") or "")}']
    if ocr_text:
        parts.append(f'ocr_excerpt={ocr_text[:220]}')
    if current_category:
        parts.append(f'current_category={current_category}')
    if matched_name:
        matched_text = f'matched_candidate={matched_name}'
        if matched_price:
            matched_text += f' @ {matched_price}'
        parts.append(matched_text)
    if blockers:
        parts.append('blockers=' + '; '.join(str(item)[:120] for item in blockers[:3]))
    if screen_class in {'shop_page', 'product_page'}:
        parts.append('category_scan_rule=the minimum local scan rule applies only when the current category has not yet hit the target product; once a visible target product is matched, click that product into detail immediately; only when the current category still has no target hit may QQMA continue scroll_store/advance_runner, and before that minimum scan finishes do not switch early to a fallback category or abort_with_report')
    if screen_class == 'product_detail_variant_page':
        parts.append('detail_rule=current OCR/visual evidence shows a detail variant page; do not reuse old shop-card coordinates; choose only current visible xN/USD variant targets on this page and then advance_runner again')
    if screen_class in {'payment_page', 'payment_page_like', 'loading_page', 'login_page'}:
        parts.append('steam_boundary_rule=after QQMA clicks the detail-page buy button, runner owns the Steam authorization chain; QQMA must not issue reveal_payment_authorize or confirm_payment, and should only poll advance_runner until runner reports the chain complete')
    if screen_class == 'logout_pending_after_skip_click':
        parts.append('payment_boundary_rule=skip-click authorization boundary is already recorded; do not keep observing the same Steam payment page; issue logout_account now and then advance_runner only to verify logout')
    parts.append('rules=QQMA must choose only from runner OCR/plan; no self-vision; all pre-payment clicks must use coordinate_click on current OCR-visible targets; scroll_store is the only movement tool; reveal_payment_authorize/confirm_payment/logout_account stay runner-owned after the buy click boundary; after any coordinate_click or scroll, call advance_runner only when the returned tool response does not already contain fresh OCR/page truth.')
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
            'purchase_plan': {},
            'observed_metadata': {},
            'decision_prompt': 'runner capture exists but metadata is unavailable; call advance_runner again or abort_with_report.',
            'visual_grid': {},
        }
    store_runner = worker._load_store_page_runner()
    metadata = store_runner.infer_screen_id(store_runner.enrich_metadata_with_ocr(metadata, target_product_name=dispatch.get('target_product_name')))
    plan = worker._current_purchase_plan(dispatch, metadata)
    plan = _main_control_payment_plan(metadata, plan, paths)
    payment_boundary_result = _advance_runner_for_main_control_steam_authorization(dispatch, paths, metadata, plan)
    if payment_boundary_result:
        return payment_boundary_result
    plan = _strip_main_control_planner_guidance(metadata, plan)
    worker._write_current_purchase_plan(paths, metadata, plan)
    visual_grid = worker._visual_grid_for_screenshot(str(metadata.get('image_path') or metadata.get('screenshot_path') or ''))
    page_targets = _main_control_page_targets(dispatch, metadata, plan, paths)
    page_summary = _main_control_page_summary(dispatch, metadata, plan)
    screen_class = _main_control_internal_screen_class(dispatch, metadata, plan, paths)
    fast_click_target = _main_control_fast_click_target(plan, page_targets, screen_class)
    result = dict(capture)
    result.update({
        'status': 'qqma_main_control_observed',
        'action': 'advance_runner',
        'purchase_plan': plan,
        'observed_metadata': metadata,
        'ocr_page_summary': page_summary,
        'ocr_click_targets': [fast_click_target] if fast_click_target else page_targets,
        'visual_grid': {} if fast_click_target else visual_grid,
        'decision_prompt': _main_control_decision_prompt(dispatch, metadata, plan, paths),
    })
    if fast_click_target:
        result['required_next_action'] = 'coordinate_click'
        result['decision_prompt'] = 'fast_click_rule=current OCR already matched the exact visible target product card; issue coordinate_click on the single matched target immediately, then advance_runner for fresh OCR'
    if screen_class == 'logout_pending_after_skip_click':
        result['required_next_action'] = 'logout_account'
    return result
