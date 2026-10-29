from __future__ import annotations

import json
import time
import urllib.request
from typing import Any

from qqa_plugin_sdk import FrameworkBridge

from app.adapter_runtime import active_qq_adapter_runtime
from qq_agent_service.app.acl import grant, is_leader_or_above, is_system_master, revoke_role, role_members
from qq_agent_service.app.audit_logger import audit, preview_text, safe_group_id
from qq_agent_service.app.config_service import PROJECT_ROOT, SERVICE_ROOT, active_agent_session_key, get_active_agent_sessions_path, get_feature_config, load_runtime_config
from qq_agent_service.app.group_registry import get_groups_for_feature, is_feature_enabled
from qq_agent_service.app.manager_client import build_manager_payload
from qq_agent_service.app.model_backend import generate_reply as generate_model_reply
from qq_agent_service.app.outbound_service import build_image_segment, send_group_image, send_group_mixed_text_image, send_group_reply, send_group_segments, send_group_text, send_private_reply
from qq_agent_service.app.qqbot_transport import message_transport
from qq_agent_service.app.reply_normalizer import final_outbound_text_guard
from qq_agent_service.app.snowluma_account_runtime import active_snowluma_account_id
from qq_agent_service.app.state import conversation_key
from qq_agent_service.app.time_service import beijing_iso


def _feature_config(name: str) -> dict[str, Any]:
    value = get_feature_config(name)
    return dict(value) if isinstance(value, dict) else {}


def _worker_post_json(url: str, payload: dict[str, Any], timeout: int, user_agent: str) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    request = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json; charset=utf-8', 'User-Agent': user_agent})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read().decode('utf-8', 'ignore')
    value = json.loads(raw) if raw else {}
    return value if isinstance(value, dict) else {}


def _mark_group_essence(message_id: str) -> dict[str, Any]:
    value = active_qq_adapter_runtime().perform_action('onebot_call', name='set_essence_msg', params={'message_id': int(message_id)}, timeout=12)
    return dict(value) if isinstance(value, dict) else {}


def _group_member_info(group_id: str, user_id: str, refresh: bool) -> dict[str, Any]:
    value = active_qq_adapter_runtime().perform_action('onebot_call', name='get_group_member_info', params={'group_id': int(group_id), 'user_id': int(user_id), 'no_cache': bool(refresh)}, timeout=12)
    return dict(value) if isinstance(value, dict) else {}


def _set_group_card(group_id: str, user_id: str, card: str, timeout_seconds: int) -> dict[str, Any]:
    value = active_qq_adapter_runtime().perform_action('onebot_call', name='/set_group_card', params={'group_id': int(group_id), 'user_id': int(user_id), 'card': str(card)}, timeout=int(timeout_seconds))
    return dict(value) if isinstance(value, dict) else {}


def _list_doubt_friend_requests(count: int) -> dict[str, Any]:
    value = active_qq_adapter_runtime().perform_action('onebot_background_call', name='get_doubt_friends_add_request', params={'count': int(count)}, timeout=12)
    return dict(value) if isinstance(value, dict) else {}


def _list_group_system_messages(timeout_seconds: int) -> dict[str, Any]:
    value = active_qq_adapter_runtime().perform_action('onebot_background_call', name='get_group_system_msg', params={}, timeout=int(timeout_seconds))
    return dict(value) if isinstance(value, dict) else {}


def _kick_group_member(group_id: str, user_id: str, reject_add_request: bool, timeout_seconds: int) -> dict[str, Any]:
    value = active_qq_adapter_runtime().perform_action('onebot_call', name='set_group_kick', params={'group_id': int(group_id), 'user_id': int(user_id), 'reject_add_request': bool(reject_add_request)}, timeout=int(timeout_seconds))
    return dict(value) if isinstance(value, dict) else {}


def _set_friend_add_request(flag: str, approve: bool, remark: str) -> dict[str, Any]:
    value = active_qq_adapter_runtime().perform_action('onebot_call', name='set_friend_add_request', params={'flag': str(flag), 'approve': bool(approve), 'remark': str(remark)}, timeout=12)
    return dict(value) if isinstance(value, dict) else {}


def _set_doubt_friends_add_request(flag: str, approve: bool) -> dict[str, Any]:
    value = active_qq_adapter_runtime().perform_action('onebot_call', name='set_doubt_friends_add_request', params={'flag': str(flag), 'approve': bool(approve)}, timeout=12)
    return dict(value) if isinstance(value, dict) else {}


def _review_group_add_request(group_id: str, user_id: str, request_id: str, approve: bool, reason: str) -> dict[str, Any]:
    selected = active_qq_adapter_runtime()
    transport_name, client = message_transport(group_id, is_group=True, snowluma_client=selected.client)
    if transport_name == 'qqbot':
        value = client.set_group_add_request(group_id, user_id, request_id, approve=bool(approve), reason=str(reason))
        return dict(value) if isinstance(value, dict) else {}
    value = selected.perform_action('onebot_call', name='/set_group_add_request', params={'flag': str(request_id), 'sub_type': 'add', 'approve': bool(approve), 'reason': str(reason)}, timeout=12)
    return dict(value) if isinstance(value, dict) else {}


def _delete_message(message_id: str, group_id: str, user_id: str) -> dict[str, Any]:
    selected = active_qq_adapter_runtime()
    transport_name, client = message_transport(group_id or user_id, is_group=bool(group_id), snowluma_client=selected.client)
    value = client.delete_msg(message_id, group_id=group_id, user_id=user_id) if transport_name == 'qqbot' else selected.perform_action('delete_message', message_id=message_id)
    return dict(value) if isinstance(value, dict) else {}


def _pin_existing_persistent_session_model(session_key: str, model: str, provider: str) -> dict[str, Any]:
    sessions_path = get_active_agent_sessions_path()
    try:
        sessions = json.loads(sessions_path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {'ok': False, 'reason': 'session_store_missing'}
    except Exception as exc:
        return {'ok': False, 'reason': f'session_store_error:{exc.__class__.__name__}'}
    if not isinstance(sessions, dict):
        return {'ok': False, 'reason': 'session_store_invalid'}
    entry = sessions.get(str(session_key))
    if not isinstance(entry, dict):
        return {'ok': False, 'reason': 'session_not_initialized', 'session_key': str(session_key)}
    before = {key: entry.get(key) for key in ('model', 'modelProvider', 'modelOverride')}
    entry.update({'model': str(model), 'modelProvider': str(provider), 'modelOverride': str(model)})
    after = {key: entry.get(key) for key in ('model', 'modelProvider', 'modelOverride')}
    if before != after:
        try:
            sessions_path.write_text(json.dumps(sessions, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        except Exception as exc:
            return {'ok': False, 'reason': f'session_pin_error:{exc.__class__.__name__}'}
    return {'ok': True, 'session_key': str(session_key), 'changed': before != after, **after}


def _legacy_persistent_qqma_submit(payload: dict[str, Any], timeout_seconds: int) -> dict[str, Any]:
    from qq_agent_service.app.openclaw_persistent_backend import generate_reply_via_persistent_session

    return generate_reply_via_persistent_session(payload, timeout_seconds)


def _legacy_persistent_worker_health(worker_url: str, timeout_seconds: int = 5) -> dict[str, Any]:
    from qq_agent_service.app.openclaw_persistent_backend import _probe_worker_health

    return _probe_worker_health(worker_url, timeout_seconds=timeout_seconds)


def _submit_air_model_task(
    payload: dict[str, Any],
    scene: str,
    user_id: str,
    group_id: str,
    message_id: str,
    session_id: str,
) -> dict[str, Any]:
    """Queue a plugin-owned turn without creating a second model transport."""
    from qq_agent_service.app.air_task_runtime import get_air_task_runtime
    from qq_agent_service.app.router import _model_task_delivery_context

    clean_scene = str(scene or '').strip().lower()
    uid = str(user_id or '').strip()
    gid = str(group_id or '').strip()
    mid = str(message_id or '').strip()
    if clean_scene not in {'group', 'private'} or not uid or not mid:
        raise ValueError('AIR plugin model task identity is incomplete')
    if clean_scene == 'group' and not gid:
        raise ValueError('AIR group model task has no group identity')
    if clean_scene == 'private' and gid:
        raise ValueError('AIR private model task cannot carry a group identity')
    account_id = active_snowluma_account_id()
    if not account_id:
        raise RuntimeError('AIR account identity is not ready')
    prepared = dict(payload)
    current_text = str(prepared.get('current_user_message') or prepared.get('content') or '').strip()
    if not current_text:
        raise ValueError('AIR plugin model task has no content')
    speaker = prepared.get('current_speaker') if isinstance(prepared.get('current_speaker'), dict) else {}
    resolved_session_id = str(session_id or '').strip() or conversation_key(uid, gid)
    prepared['message_id'] = mid
    prepared['_air_session_id'] = resolved_session_id
    prepared['_openclaw_ingress'] = {
        'user_trigger': False,
        'transport': 'plugin',
        'account_id': account_id,
        'user_id': uid,
        'group_id': gid,
    }
    delivery_state = {
        'prompt_context': dict(prepared.get('turn_prompt_context') or {}) if isinstance(prepared.get('turn_prompt_context'), dict) else {},
        'delivery_effect': prepared.get('delivery_effect') if isinstance(prepared.get('delivery_effect'), dict) else None,
    }
    delivery_context = _model_task_delivery_context(
        scene=clean_scene, user_id=uid, group_id=gid, content=current_text,
        current_text=current_text, message_id=mid, raw_message_id=mid,
        timestamp=beijing_iso(), transport='plugin', account_id=account_id,
        trusted_identity=True, display_name=str(speaker.get('display_name') or uid),
        sender_card=str(speaker.get('card') or ''), nickname=str(speaker.get('nickname') or ''),
        sender_title=str(speaker.get('title') or speaker.get('special_title') or ''),
        sender_role=str(speaker.get('group_role') or 'user'), raw_text=current_text,
        message_segments=[], ingress_started_at=float(prepared.get('_ingress_started_at') or time.time()),
        reply_to_bot_mention=False, delivery_state=delivery_state,
        task_type=str(prepared.get('task_type') or 'chat'),
    )
    return get_air_task_runtime().submit_model_task(prepared, delivery_context)


def _build_qqma_prompt_payload(**kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Late-bind the generic assembler to avoid a framework-bridge/router import cycle."""
    from qq_agent_service.app.router import _build_qqma_prompt_payload as build_payload
    return build_payload(**kwargs)


def _prepare_qqma_turn_context(**kwargs: Any) -> dict[str, Any]:
    """Expose the single core turn-policy owner through the plugin bridge."""
    from qq_agent_service.app.router import _apply_qqma_turn_entitlement

    audit_events: list[dict[str, Any]] = []
    allowed, reply, state = _apply_qqma_turn_entitlement(
        phase=str(kwargs.get('phase') or 'context'),
        scene=str(kwargs.get('scene') or ''),
        user_id=str(kwargs.get('user_id') or ''),
        group_id=str(kwargs.get('group_id') or ''),
        content=str(kwargs.get('content') or ''),
        message_id=str(kwargs.get('message_id') or ''),
        task_type=str(kwargs.get('task_type') or ''),
        quota_exempt=kwargs.get('quota_exempt') is True,
        quota_exempt_reason=str(kwargs.get('quota_exempt_reason') or ''),
        private_access_requested=kwargs.get('private_access_requested') is True,
        usage_kind=str(kwargs.get('usage_kind') or ''),
        usage_facts=dict(kwargs.get('usage_facts') or {}),
        delivery_state=None,
        audit_events=audit_events,
    )
    return {
        'allowed': bool(allowed),
        'reply': str(reply or ''),
        'prompt_context': dict(state.get('prompt_context') or {}) if isinstance(state, dict) else {},
        'delivery_effect': state.get('delivery_effect') if isinstance(state, dict) else None,
        'audit_events': audit_events,
    }


def _public_asset_url(path: str) -> str:
    """Late-bind the configured asset registry to avoid plugin-runtime cycles."""
    from app.adapters.snowluma_adapter import public_asset_base_url
    from qq_agent_service.app.plugin_dispatch import configured_public_asset_url
    return configured_public_asset_url(path, public_asset_base_url())


def build_framework_bridge() -> FrameworkBridge:
    return FrameworkBridge(
        feature_config=_feature_config,
        project_root=PROJECT_ROOT,
        service_root=SERVICE_ROOT,
        session_key=active_agent_session_key,
        audit_event=lambda event, payload: audit(event, **payload),
        preview_text=preview_text,
        safe_group_id=safe_group_id,
        worker_post_json=_worker_post_json,
        send_group_text=send_group_text,
        mark_group_essence=_mark_group_essence,
        inbound_file_resolver=lambda file_id: active_qq_adapter_runtime().perform_action('resolve_inbound_file', file_id=file_id),
        public_asset_url_resolver=_public_asset_url,
        runtime_config_loader=load_runtime_config,
        self_user_ids_lookup=lambda: active_qq_adapter_runtime().self_user_ids(),
        feature_group_lookup=get_groups_for_feature,
        feature_enabled_lookup=is_feature_enabled,
        leader_or_above_lookup=is_leader_or_above,
        system_master_lookup=is_system_master,
        group_member_info_lookup=_group_member_info,
        group_card_setter=_set_group_card,
        doubt_friend_request_lister=_list_doubt_friend_requests,
        group_system_message_lister=_list_group_system_messages,
        group_member_kicker=_kick_group_member,
        friend_request_setter=_set_friend_add_request,
        doubt_friend_request_setter=_set_doubt_friends_add_request,
        group_add_request_reviewer=_review_group_add_request,
        persistent_qqma_submitter=_legacy_persistent_qqma_submit,
        air_model_task_submitter=_submit_air_model_task,
        qqma_prompt_payload_builder=_build_qqma_prompt_payload,
        group_reply_sender=send_group_reply,
        private_reply_sender=send_private_reply,
        qqma_request_builder=build_manager_payload,
        qqma_turn_context_builder=_prepare_qqma_turn_context,
        qqma_reply_generator=generate_model_reply,
        outbound_text_normalizer=final_outbound_text_guard,
        persistent_worker_health_probe=_legacy_persistent_worker_health,
        existing_persistent_session_model_pinner=_pin_existing_persistent_session_model,
        group_image_sender=send_group_image,
        group_segments_sender=send_group_segments,
        group_mixed_text_image_sender=send_group_mixed_text_image,
        image_segment_builder=build_image_segment,
        message_deleter=_delete_message,
        beijing_iso_factory=beijing_iso,
        acl_role_members_lookup=role_members,
        acl_role_granter=grant,
        acl_role_revoker=revoke_role,
    )
