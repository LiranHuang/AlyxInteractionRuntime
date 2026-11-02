from __future__ import annotations

import ast
import hashlib
import time
import json
from typing import Any
from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices


JOIN_WORKFLOWS_GROUP_ADD_REQUEST_OPERATION = 'join_workflows.group_add_request.v1'
JOIN_WORKFLOWS_GROUP_INCREASE_OPERATION = 'join_workflows.group_increase.v1'
JOIN_WORKFLOWS_NEWCOMER_FOLLOWUP_ACTIVE_OPERATION = 'join_workflows.newcomer_followup_active.v1'
JOIN_WORKFLOWS_NEWCOMER_FOLLOWUP_SUBMIT_OPERATION = 'join_workflows.newcomer_followup_submit.v1'
JOIN_WORKFLOWS_FRIEND_REQUEST_APPROVAL_OPERATION = 'join_workflows.friend_request_approval.v1'
JOIN_WORKFLOWS_SYSTEM_REQUEST_POLL_START_OPERATION = 'join_workflows.system_request_poll_lifecycle_start.v1'
JOIN_WORKFLOWS_SYSTEM_REQUEST_POLL_STOP_OPERATION = 'join_workflows.system_request_poll_lifecycle_stop.v1'
JOIN_WORKFLOWS_DIVISION_JOIN_NOTICE_OPERATION = 'join_workflows.division_join_notice.v1'
JOIN_WORKFLOWS_QQMA_EXECUTION_PROFILE_OPERATION = 'join_workflows.qqma_execution_profile.v1'
JOIN_WORKFLOWS_OUTPUT_GUARD_OPERATION = 'join_workflows.qqma_output_guard.v1'
MAIN_GROUP_ID = '111840729'
MAIN_GROUP_ALLOWED_INVITER_ID = '534612161'


def _outbound_dry_run(framework) -> bool:
    config = framework.runtime_config()
    return bool((config.get('staging', {}) or {}).get('outbound_dry_run', False) or (config.get('outbound', {}) or {}).get('dry_run', False))


def _is_review_output(text: str) -> bool:
    value = str(text or '').strip()
    if not (value.startswith('{') and value.endswith('}')):
        return False
    try:
        payload = json.loads(value)
    except Exception:
        try:
            payload = ast.literal_eval(value)
        except Exception:
            return False
    if not isinstance(payload, dict) or any(key in payload for key in ('reply', 'user_id', 'safety', 'affinity', 'item_changes')):
        return False
    return (str(payload.get('suggested_decision') or '').strip().lower() in {'approve', 'manual_review', 'reject'}
            and isinstance(payload.get('parsed'), dict) and 'confidence' in payload
            and any(key in payload for key in ('risk_flags', 'recommended_card', 'reason')))


def _qqma_execution_profile(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Keep join-review model instructions and review facts inside this plugin."""
    if str(payload.get('task_type') or '').strip() != 'join_request_review':
        return None
    review_payload = payload.get('join_request_review_payload')
    if not isinstance(review_payload, dict):
        return None
    return {
        'session_lane': 'join_request_review',
        'delivery_policy': {'suppress_final_output': True},
        'extra_system_prompt': (
            'You are the QQ group join-request review helper. Output exactly one JSON object only; no Markdown, no prose, no code fences. '
            'Schema: {"suggested_decision":"approve|manual_review|reject","confidence":0.0,"parsed":{"division_hint":"","game_id":"","likely_standard_division":"","likely_clan_tag":""},"risk_flags":[],"reason":"","recommended_card":""}. '
            'Use the injected 【入群审核上下文】 as the source of truth. For external group 894271601, approve when WOTB lookup found a plausible game ID and the reason is reasonable; if a game ID is present but the reason says the applicant was removed from or rejected by the main group, choose manual_review unless a separate hard reject rule is proven. For core group 111840729, require matching managed clan/division and verified game ID. If uncertain, manual_review; never invent missing facts.'
        ),
        'request_context': {'join_request_review_payload': dict(review_payload)},
        'prompt_fragments': [{
            'slot': 'join_review',
            'priority': 70,
            'lines': ['【入群审核上下文】', json.dumps(review_payload, ensure_ascii=False, indent=2, sort_keys=True)[:5000]],
        }],
    }


class JoinWorkflowsPlugin:
    """Canonical owner for join-request and group-increase workflows."""

    name = 'join_workflows'
    priority = 57

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        from plugins.join_workflows.system_request_poll import SystemRequestPoller
        self._system_request_poller = SystemRequestPoller(self)

    def setup(self, services: PluginServices) -> None:
        self.services = services
        from plugins.join_workflows import card_rename, newcomer_followup, review, welcome
        framework = services.framework_bridge()
        card_rename.configure_framework_bridge(framework)
        newcomer_followup.configure_framework_bridge(framework)
        review.configure_framework_bridge(framework)
        welcome.configure_framework_bridge(framework)

    def _workflow_audit(self, event_type: str, details: dict[str, Any]) -> None:
        self.services.audit(str(event_type), **(dict(details) if isinstance(details, dict) else {}))

    @staticmethod
    def _friend_request_event(event: dict[str, Any]) -> dict[str, str]:
        return {
            'flag': str(event.get('flag') or event.get('request_id') or '').strip(),
            'user_id': str(event.get('user_id') or event.get('requester_uin') or '').strip(),
            'verification': str(event.get('comment') or event.get('reason') or event.get('answer') or event.get('message') or '').strip(),
            'nickname': str(event.get('nickname') or event.get('requester_nick') or '').strip(),
            'source': 'webhook',
        }

    @staticmethod
    def _group_add_request_event(event: dict[str, Any]) -> dict[str, Any]:
        normalized = dict(event)
        normalized.setdefault('user_id', normalized.get('requester_uin') or normalized.get('invitor_uin') or '')
        normalized.setdefault('flag', normalized.get('request_id') or '')
        normalized.setdefault('comment', normalized.get('answer') or normalized.get('message') or '')
        return normalized

    @staticmethod
    def _onebot_inbound_response(status: int, body: dict[str, Any]) -> PluginResult:
        return PluginResult.reply_('', plugin='join_workflows', payload={'decision': {
            'outcome': 'onebot_inbound_hook_response', 'status': status, 'body': body,
        }})

    def _friend_request_inbound_response(self, event: dict[str, Any]) -> PluginResult:
        decision = self.approve_friend_request(event, 'friend_request')
        if isinstance(decision, dict) and set(decision) == {'outcome', 'error'} and decision.get('outcome') == 'failed' and isinstance(decision.get('error'), str) and decision['error'].strip():
            return self._onebot_inbound_response(502, {
                'accepted': True, 'handled': False, 'reason': 'join_workflows_friend_request_approval_failed',
            })
        response = decision.get('result') if isinstance(decision, dict) and set(decision) == {'outcome', 'result'} and decision.get('outcome') == 'processed' else None
        if isinstance(response, dict) and response.get('accepted') is True and response.get('handled') is True:
            if response.get('status') == 'failed' and response.get('reason') == 'missing_flag' and set(response) == {'accepted', 'handled', 'status', 'reason'}:
                return self._onebot_inbound_response(200, dict(response))
            if response.get('status') in {'approved', 'failed'} and set(response) == {'accepted', 'handled', 'status', 'result'} and isinstance(response.get('result'), dict):
                return self._onebot_inbound_response(200, dict(response))
        return PluginResult.pass_(plugin=self.name, reason='invalid_friend_request_approval_result')

    def handle_unauthorized_inviter(self, event: dict[str, Any], *, audit) -> dict[str, Any]:
        group_id = str(event.get('group_id') or '').strip()
        user_id = str(event.get('user_id') or '').strip()
        operator_id = next((str(event.get(key) or '').strip() for key in ('operator_id', 'inviter_id', 'invitor_uin') if str(event.get(key) or '').strip()), '')
        if group_id != MAIN_GROUP_ID:
            return {'handled': False, 'status': 'not_main_group'}
        if str(event.get('sub_type') or '').strip().lower() != 'invite':
            audit('main_group_invite_guard_skipped', {'group_id': group_id, 'user_id': user_id, 'reason': 'not_invite_increase', 'sub_type': str(event.get('sub_type') or ''), 'operator_id': operator_id})
            return {'handled': False, 'status': 'not_invite_increase', 'operator_id': operator_id}
        if not user_id:
            audit('main_group_invite_guard_skipped', {'group_id': group_id, 'reason': 'missing_user_id', 'operator_id': operator_id})
            return {'handled': False, 'status': 'missing_user_id'}
        if not operator_id:
            audit('main_group_invite_guard_skipped', {'group_id': group_id, 'user_id': user_id, 'reason': 'missing_operator_id'})
            return {'handled': False, 'status': 'missing_operator_id'}
        if operator_id == MAIN_GROUP_ALLOWED_INVITER_ID:
            audit('main_group_invite_guard_allowed', {'group_id': group_id, 'user_id': user_id, 'operator_id': operator_id})
            return {'handled': False, 'status': 'allowed_inviter', 'operator_id': operator_id}

        audit('main_group_invite_guard_kick_started', {'group_id': group_id, 'user_id': user_id, 'operator_id': operator_id})
        if _outbound_dry_run(self.services.framework_bridge()):
            audit('main_group_invite_guard_kick_dry_run', {'group_id': group_id, 'user_id': user_id, 'operator_id': operator_id})
            return {'handled': True, 'status': 'dry_run_kicked_unauthorized_inviter', 'operator_id': operator_id, 'success': True}
        try:
            result = self.services.framework_bridge().kick_group_member(group_id, user_id, reject_add_request=False, timeout_seconds=12)
        except Exception as exc:
            audit('main_group_invite_guard_kick_failed', {'group_id': group_id, 'user_id': user_id, 'operator_id': operator_id, 'error_type': exc.__class__.__name__, 'error': str(exc)[:200]})
            return {'handled': True, 'status': 'kick_failed', 'operator_id': operator_id, 'success': False, 'error': exc.__class__.__name__}
        success = bool(result.get('ok')) or str(result.get('status', '')).lower() == 'ok' or int(result.get('status_code') or 0) == 200
        audit('main_group_invite_guard_kick_finished', {'group_id': group_id, 'user_id': user_id, 'operator_id': operator_id, 'success': success, 'status_code': int(result.get('status_code') or 0), 'error': str(result.get('error') or '')[:120]})
        return {'handled': True, 'status': 'kicked_unauthorized_inviter' if success else 'kick_failed', 'operator_id': operator_id, 'success': success}

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_alyx_internal_operation') or '')
        payload = context.extras.get('_alyx_internal_payload')
        payload = payload if isinstance(payload, dict) else {}
        if operation == JOIN_WORKFLOWS_OUTPUT_GUARD_OPERATION:
            state = payload.get('state') if isinstance(payload.get('state'), dict) else None
            output_context = payload.get('context') if isinstance(payload.get('context'), dict) else {}
            if state is None or not isinstance(state.get('metadata'), dict) or not isinstance(state.get('audit_events'), list):
                return PluginResult.pass_(plugin=self.name, reason='output_guard_state_invalid')
            raw_output = str(output_context.get('raw_output_text') or state.get('reply') or '')
            task_type = str(output_context.get('task_type') or '').strip()
            turn_context = output_context.get('turn_context') if isinstance(output_context.get('turn_context'), dict) else {}
            completion = turn_context.get('plugin_completion') if isinstance(turn_context.get('plugin_completion'), dict) else {}
            if task_type == 'join_request_review' and completion.get('operation') == 'join_request_review.complete.v1':
                from plugins.join_workflows import review
                try:
                    outcome = review.complete_join_request_review(
                        completion,
                        raw_output,
                        audit=self._workflow_audit,
                        framework=self.services.framework_bridge(),
                    )
                except Exception as exc:
                    self.services.audit('join_review_output_completion_failed', error_type=exc.__class__.__name__)
                    try:
                        outcome = review.complete_join_request_review(
                            completion,
                            '',
                            audit=self._workflow_audit,
                            framework=self.services.framework_bridge(),
                        )
                    except Exception as fallback_exc:
                        outcome = {'status': 'completion_failed'}
                        self.services.audit('join_review_output_fail_closed_failed', error_type=fallback_exc.__class__.__name__)
                state['reply'] = ''
                state['metadata']['air_output_disposition'] = 'handled'
                state['audit_events'].append({
                    'event_type': 'join_review_output_completed',
                    'payload': {'status': str(outcome.get('status') or '')},
                })
            elif _is_review_output(raw_output):
                state['reply'] = ''
                state['metadata']['air_output_disposition'] = 'handled'
                state['audit_events'].append({'event_type': 'join_review_output_suppressed', 'payload': {}})
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'state': state}})
        if operation == JOIN_WORKFLOWS_QQMA_EXECUTION_PROFILE_OPERATION:
            profile = _qqma_execution_profile(payload)
            if profile is None:
                return PluginResult.pass_(plugin=self.name, reason='execution_profile_not_applicable')
            return PluginResult.reply_('', plugin=self.name, payload={
                'join_workflows_operation': operation,
                'decision': {'outcome': 'available', 'profile': profile},
            })
        if operation in {JOIN_WORKFLOWS_SYSTEM_REQUEST_POLL_START_OPERATION, JOIN_WORKFLOWS_SYSTEM_REQUEST_POLL_STOP_OPERATION}:
            try:
                outcome = self._system_request_poller.start() if operation == JOIN_WORKFLOWS_SYSTEM_REQUEST_POLL_START_OPERATION else self._system_request_poller.stop()
            except Exception as exc:
                return PluginResult.reply_('', plugin=self.name, payload={'join_workflows_operation': operation, 'decision': {'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}'}})
            return PluginResult.reply_('', plugin=self.name, payload={'join_workflows_operation': operation, 'decision': {'outcome': outcome}})
        if operation == JOIN_WORKFLOWS_NEWCOMER_FOLLOWUP_ACTIVE_OPERATION:
            from plugins.join_workflows import newcomer_followup
            gid, uid = str(payload.get('group_id') or ''), str(payload.get('user_id') or '')
            eligible = payload.get('scene') == 'group' and payload.get('has_bot_mention') is True
            item = newcomer_followup.active_item(gid, uid) if eligible else None
            decision = {'active': item is not None}
            if item is not None:
                message_id = str(payload.get('message_id') or '')
                seed = message_id or f'{gid}:{uid}:{int(time.time() * 1000)}'
                decision['directive'] = {
                    'task_type': 'newcomer_group_chat',
                    'bypass_entitlement': True,
                    'context': {
                        'newcomer_followup': {'enabled': True, 'route': 'direct_mention_newcomer_session', 'quota_bypass': 'active_newcomer_followup'},
                        'observed_subsession_lane': 'observed_newcomer_' + hashlib.sha256(seed.encode('utf-8')).hexdigest()[:8],
                    },
                    'audit_event': {'event_type': 'newcomer_direct_qqma_quota_bypassed', 'payload': {'group_id': gid, 'user_id': uid, 'message_id': message_id, 'task_type': 'newcomer_group_chat'}},
                }
            return PluginResult.reply_('', plugin=self.name, payload={
                'join_workflows_operation': operation,
                'decision': decision,
            })
        if operation == JOIN_WORKFLOWS_DIVISION_JOIN_NOTICE_OPERATION:
            correlation = payload.get('correlation') if isinstance(payload.get('correlation'), dict) else {}
            try:
                from plugins.join_workflows.division_join_notice import maybe_notify_division_leader
                result = maybe_notify_division_leader(
                    framework=self.services.framework_bridge(),
                    group_id=str(payload.get('group_id') or ''),
                    user_id=str(payload.get('user_id') or ''),
                    text=str(payload.get('text') or ''),
                    task_type=str(payload.get('task_type') or ''),
                    source=str(payload.get('source') or 'qqma_reply'),
                )
                if not isinstance(result, dict):
                    raise TypeError('division_join_notice_result_invalid')
                self.services.audit('division_join_notice_checked', result=dict(result), **correlation)
                return PluginResult.reply_('', plugin=self.name, payload={
                    'join_workflows_operation': operation,
                    'decision': {'outcome': 'processed', 'result': dict(result)},
                })
            except Exception as exc:
                self.services.audit('division_join_notice_failed', error_type=exc.__class__.__name__, **correlation)
                return PluginResult.reply_('', plugin=self.name, payload={
                    'join_workflows_operation': operation,
                    'decision': {'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}'},
                })
        if operation == JOIN_WORKFLOWS_FRIEND_REQUEST_APPROVAL_OPERATION:
            event = self._friend_request_event(payload.get('event') if isinstance(payload.get('event'), dict) else {})
            if payload.get('hook') and str(payload.get('hook')) != 'request.friend':
                return PluginResult.pass_(plugin=self.name, reason='friend_request_approval_channel_invalid')
            self.services.audit('join_workflows_inbound_hook_received', hook='request.friend', user_id=event['user_id'], flag=event['flag'])
            return self._friend_request_inbound_response(event)
        if operation == JOIN_WORKFLOWS_NEWCOMER_FOLLOWUP_SUBMIT_OPERATION:
            try:
                from plugins.join_workflows import newcomer_followup
                result = newcomer_followup.submit_newcomer_non_at_message(
                    group_id=str(payload.get('group_id') or ''),
                    user_id=str(payload.get('user_id') or ''),
                    text=str(payload.get('text') or ''),
                    message_id=str(payload.get('message_id') or ''),
                    recent=list(payload.get('recent') or []) if isinstance(payload.get('recent'), list) else [],
                    current_speaker=dict(payload.get('current_speaker') or {}) if isinstance(payload.get('current_speaker'), dict) else None,
                )
                if not isinstance(result, dict):
                    raise TypeError('newcomer_followup_submit_result_invalid')
            except Exception as exc:
                self.services.audit('join_workflows_newcomer_followup_submit_failed', error_type=exc.__class__.__name__)
                return PluginResult.reply_('', plugin=self.name, payload={
                    'join_workflows_operation': operation,
                    'decision': {'outcome': 'failed', 'error': str(exc)[:300] or exc.__class__.__name__},
                })
            return PluginResult.reply_('', plugin=self.name, payload={
                'join_workflows_operation': operation,
                'decision': {'result': dict(result)},
            })
        if operation == JOIN_WORKFLOWS_GROUP_ADD_REQUEST_OPERATION:
            raw_event = payload.get('event')
            if not isinstance(raw_event, dict) or (payload.get('hook') and str(payload.get('hook')) != 'request.group_add'):
                return PluginResult.pass_(plugin=self.name, reason='invalid_group_add_request_event')
            event = self._group_add_request_event(raw_event)

            try:
                self.services.audit('join_workflows_inbound_hook_received', hook='request.group_add', group_id=str(event.get('group_id') or ''), user_id=str(event.get('user_id') or ''), flag=str(event.get('flag') or ''))
                result = self.handle_group_add_request(dict(event), audit=self._workflow_audit)
            except Exception as exc:
                self.services.audit(
                    'join_workflows_group_add_request_failed',
                    error_type=exc.__class__.__name__,
                )
                return PluginResult.pass_(plugin=self.name, reason='group_add_request_failed')
            if not isinstance(result, dict):
                return PluginResult.pass_(plugin=self.name, reason='invalid_group_add_request_result')
            return self._onebot_inbound_response(200, dict(result))
        if operation == JOIN_WORKFLOWS_GROUP_INCREASE_OPERATION:
            event = payload.get('event')
            if not isinstance(event, dict) or (payload.get('hook') and str(payload.get('hook')) != 'notice.group_increase'):
                return PluginResult.pass_(plugin=self.name, reason='invalid_group_increase_event')
            try:
                self.services.audit('join_workflows_inbound_hook_received', hook='notice.group_increase', group_id=str(event.get('group_id') or ''), user_id=str(event.get('user_id') or ''))
                invite_guard_result = self.handle_unauthorized_inviter(dict(event), audit=self._workflow_audit)
                if isinstance(invite_guard_result, dict) and invite_guard_result.get('handled') is True:
                    return self._onebot_inbound_response(200, {
                        'accepted': True, 'handled': True, 'invite_guard_result': dict(invite_guard_result),
                    })
                result = self.handle_group_increase(dict(event), audit=self._workflow_audit)
            except Exception as exc:
                self.services.audit('join_workflows_group_increase_failed', error_type=exc.__class__.__name__)
                return PluginResult.pass_(plugin=self.name, reason='group_increase_failed')
            if not isinstance(result, dict):
                return PluginResult.pass_(plugin=self.name, reason='invalid_group_increase_result')
            body = {'accepted': True, 'handled': True}
            body.update(result)
            return self._onebot_inbound_response(200, body)
        return PluginResult.pass_(plugin=self.name, reason='event_workflow_only')

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        """Consume delivered AIR output through the existing notice operation."""
        if str(event.get('event_type') or '') != 'air.model_output_delivered.v1':
            return PluginResult.pass_(plugin=self.name, reason='event_not_owned')
        payload = event.get('payload') if isinstance(event.get('payload'), dict) else {}
        self.on_message(PluginContext.from_legacy('', {
            '_alyx_internal_operation': JOIN_WORKFLOWS_DIVISION_JOIN_NOTICE_OPERATION,
            '_alyx_internal_payload': dict(payload),
        }))
        return PluginResult.handoff(plugin=self.name, reason='division_join_notice_checked')

    def handle_group_add_request(self, event: dict[str, Any], *, audit) -> dict[str, Any]:
        from plugins.join_workflows import review
        try:
            framework = self.services.framework_bridge()
        except RuntimeError as exc:
            self.services.audit('join_workflows_framework_bridge_unavailable', error_type=exc.__class__.__name__)
            framework = None
        return review.handle_group_add_request(event, audit=audit, framework=framework)

    def approve_friend_request(self, event: dict[str, Any], channel: str) -> dict[str, Any]:
        flag = str(event.get('flag') or '').strip()
        user_id = str(event.get('user_id') or '').strip()
        verification = str(event.get('verification') or '')
        source = str(event.get('source') or ('doubt_poll' if channel == 'doubt_friend_request' else 'webhook'))
        self.services.audit('friend_request_auto_approve_started', source=source, user_id=user_id, flag=flag, verification_preview=verification[:120], verification_empty=not bool(verification))
        if not flag:
            self.services.audit('friend_request_auto_approve_failed', source=source, user_id=user_id, reason='missing_flag')
            return {'outcome': 'processed', 'result': {'accepted': True, 'handled': True, 'status': 'failed', 'reason': 'missing_flag'}}
        try:
            framework = self.services.framework_bridge()
            result = framework.set_doubt_friends_add_request(flag, approve=True) if channel == 'doubt_friend_request' else framework.set_friend_add_request(flag, approve=True, remark='')
            if not isinstance(result, dict):
                raise TypeError('friend_request_approval_result_invalid')
        except Exception as exc:
            return {'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}'}
        self.services.audit('friend_request_auto_approve_response', source=source, user_id=user_id, flag=flag, ok=bool(result.get('ok')), status_code=result.get('status_code'), error=str(result.get('error') or '')[:160])
        return {'outcome': 'processed', 'result': {'accepted': True, 'handled': True, 'status': 'approved' if bool(result.get('ok')) else 'failed', 'result': result}}

    def handle_group_increase(self, event: dict[str, Any], *, audit) -> dict[str, Any]:
        from plugins.join_workflows import card_rename, welcome
        rename_result = card_rename.handle_group_increase(event, audit=audit)
        welcome_result = welcome.handle_group_increase(event, rename_result=rename_result, audit=audit)
        return {'rename_result': rename_result, 'welcome_result': welcome_result}


def create_plugin(config=None, services=None):
    return JoinWorkflowsPlugin(config=config, services=services)
