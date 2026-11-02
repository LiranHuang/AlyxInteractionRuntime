from __future__ import annotations

import copy
from typing import Any

from alyx_plugin_sdk import PluginContext, PluginResult, PluginServices
from plugins.wotb.group_identity_gate import build_group_card_identity_index
from plugins.wotb import runtime as wotb_runtime
from plugins.wotb import news_watcher


WOTB_HANDLER_KEY = 'plugins.wotb.runtime.try_handle'
_WOTB_CACHE_TTL_DEFAULT = int(wotb_runtime.CACHE_TTL_SECONDS)
WOTB_QQMA_PROMPT_FRAGMENTS_OPERATION = 'wotb.qqma_prompt_fragments.v1'
WOTB_PRIORITY_HANDLE_OPERATION = 'wotb.priority_handle.v1'
WOTB_COMMAND_CLASSIFICATION_OPERATION = 'wotb.command_classification.v1'
WOTB_ADMITTED_MESSAGE_TERMINAL_OPERATION = 'wotb.admitted_message_terminal.v1'
WOTB_CHAT_GATE_OPERATION = 'wotb.chat_gate_identity_check.v1'
WOTB_CHAT_GATE_BYPASS_OPERATION = 'wotb.chat_gate_bypass_decision.v1'
WOTB_CHAT_GATE_APPLICABILITY_OPERATION = 'wotb.chat_gate_applicability.v1'
WOTB_CHAT_GATE_DECISION_OPERATION = 'wotb.chat_gate_decision.v1'
WOTB_JOIN_CARD_GAME_ID_CANDIDATES_OPERATION = 'wotb.join_card_game_id_candidates.v1'
WOTB_NEWS_WATCHER_START_OPERATION = 'wotb.news_watcher_start.v1'
WOTB_NEWS_WATCHER_STOP_OPERATION = 'wotb.news_watcher_stop.v1'
WOTB_NEWS_REVIEW_OUTPUT_OPERATION = 'wotb.news_review_output.v1'
WOTB_COMPARE_OUTPUT_OPERATION = 'wotb.compare_output.v1'


def _starts_with_any(text: str, prefixes: tuple[str, ...]) -> bool:
    return any(text.startswith(prefix) for prefix in prefixes)


def _looks_like_wotb(text: str, context: dict[str, Any]) -> bool:
    if not text:
        return False
    return bool(wotb_runtime._looks_like_wotb_command(text, context))  # noqa: SLF001


class WotbRouteService:
    """Typed WOTB boundary used by ingress before general dispatch."""
    def binding_for_user(self, user_id: str | None) -> dict[str, Any] | None:
        uid = str(user_id or '').strip()
        if not uid:
            return None
        bindings = wotb_runtime._load_bindings()  # noqa: SLF001
        bucket = bindings.get('global') if isinstance(bindings, dict) else {}
        item = bucket.get(uid) if isinstance(bucket, dict) else None
        return item if isinstance(item, dict) else None

    def bindings_for_user(self, user_id: str | None) -> list[dict[str, Any]]:
        """Return the global row first, followed by other scope rows."""
        uid = str(user_id or '').strip()
        if not uid:
            return []
        bindings = wotb_runtime._load_json(wotb_runtime.BINDINGS_PATH, {})  # noqa: SLF001
        if not isinstance(bindings, dict):
            return []
        buckets = [bindings.get('global')] + [value for key, value in bindings.items() if key != 'global']
        return [row for bucket in buckets if isinstance(bucket, dict)
                for row in [bucket.get(uid)] if isinstance(row, dict)]

    def global_binding_for_user(self, user_id: str | None) -> dict[str, Any] | None:
        uid = str(user_id or '').strip()
        if not uid:
            return None
        bindings = wotb_runtime._load_json(wotb_runtime.BINDINGS_PATH, {})  # noqa: SLF001
        bucket = bindings.get('global') if isinstance(bindings, dict) else None
        item = bucket.get(uid) if isinstance(bucket, dict) else None
        return item if isinstance(item, dict) else None

    def suggest_auto_bind_for_unbound(self, context: dict[str, Any], content: str = '') -> str:
        return wotb_runtime.suggest_auto_bind_for_unbound(context, content)

    def clan_member_role(
        self,
        server: str,
        clan_id_or_tag: int | str | None,
        player_id_or_nickname: int | str,
    ) -> dict[str, Any]:
        return wotb_runtime.fetch_clan_member_role(server, clan_id_or_tag, player_id_or_nickname)

    def bind_entry(self, context: dict[str, Any]) -> str | dict[str, Any] | None:
        return wotb_runtime.try_handle('绑定WOTB账号', dict(context) if isinstance(context, dict) else {})

    def is_identity_bypass_command_text(self, text: str) -> bool:
        return bool(wotb_runtime.is_identity_bypass_command_text(text))

    def chat_gate_bypass_decision(self, text: str, *, help_command: bool, acl_command: bool) -> str:
        """Decide whether the WoTB identity gate is inapplicable to this turn.

        Help and ACL parsing stay with their canonical owners.  The framework
        supplies those already-classified facts; this plugin owns the final
        bypass policy together with its binding-confirmation grammar.
        """
        if not str(text or '').strip() or help_command is True or acl_command is True:
            return 'bypass'
        return 'bypass' if self.is_identity_bypass_command_text(text) else 'enforce'

    def chat_gate_identity_check(self, context: dict[str, Any], content: str = '') -> dict[str, Any]:
        return wotb_runtime.chat_gate_wotb_identity_check(context, content)

    def handle_priority(self, content: str, context: dict[str, Any]) -> dict[str, Any] | None:
        result = wotb_runtime.maybe_handle_unbind_command(content, context)
        if isinstance(result, dict) and result.get('handled'):
            return result
        result = wotb_runtime.maybe_handle_auto_bind_confirmation(content, context)
        return result if isinstance(result, dict) and result.get('handled') else None

    def looks_like_command(self, text: str, context: dict[str, Any]) -> bool:
        return bool(wotb_runtime._looks_like_wotb_command(text, context))  # noqa: SLF001

    def extract_game_id_candidates_from_card(self, text: str) -> list[str]:
        return wotb_runtime.extract_game_id_candidates_from_card(text)

    def __init__(self, services: PluginServices) -> None:
        self._services = services

    def start_news_watcher(self, config: dict[str, Any]) -> dict[str, Any]:
        return wotb_runtime.start_news_watcher(config, bridge=self._services.framework_bridge())

    def stop_news_watcher(self) -> None:
        wotb_runtime.stop_news_watcher()


class WotbPlugin:
    name = 'wotb'
    priority = 30

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()
        self.service = WotbRouteService(self.services)
        self._configure_runtime_services()
        self._apply_runtime_config()

    def setup(self, services: PluginServices) -> None:
        self.services = services
        self.service = WotbRouteService(self.services)
        self._configure_runtime_services()
        self._apply_runtime_config()

    def _configure_runtime_services(self) -> None:
        try:
            profile_service = self.services.plugin_service('persona_progression')
        except Exception:
            profile_service = None
        wotb_runtime.configure_profile_service(profile_service)
        try:
            economy_service = self.services.economy_service()
        except Exception:
            economy_service = None
        wotb_runtime.configure_economy_service(economy_service)
        framework = self.services.framework
        wotb_runtime.configure_model_task_submitter(
            getattr(framework, 'submit_air_model_task', None),
        )

    def _apply_runtime_config(self) -> None:
        raw_provider = str(self.config.get('query_provider') or 'api_only')
        provider = {
            'frontend_then_blitzstars': 'api_plus_frontend',
            'frontend_only': 'api_plus_frontend',
            'blitzstars_only': 'api_only',
        }.get(raw_provider, raw_provider)
        if provider not in {'api_only', 'api_plus_frontend'}:
            provider = 'api_only'
        wotb_runtime.QUERY_PROVIDER = provider
        try:
            ttl = int(self.config.get('player_cache_ttl_seconds') or _WOTB_CACHE_TTL_DEFAULT)
        except (TypeError, ValueError):
            ttl = _WOTB_CACHE_TTL_DEFAULT
        wotb_runtime.CACHE_TTL_SECONDS = max(60, ttl)

    def _qqma_prompt_fragments(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Render the optional WoTB identity block without extending AIR payloads."""
        user_id = str(payload.get('user_id') or '').strip()
        task_type = str(payload.get('task_type') or '').strip()
        if not user_id or task_type in {'group_proactive_topic', 'observed_group_chat'}:
            return {'outcome': 'available', 'fragments': []}
        binding = self.service.binding_for_user(user_id)
        if not isinstance(binding, dict) or not str(binding.get('nickname') or '').strip():
            lines = ['【WoTB绑定】', '状态=未绑定']
        else:
            nickname = str(binding.get('nickname') or '').strip()[:80]
            region = str(binding.get('region') or binding.get('server') or '').strip().upper()[:24]
            clan_tag = str(binding.get('clan_tag') or '').strip()[:40]
            parts = [f'昵称={nickname}']
            if region:
                parts.append(f'服务器={region}')
            if clan_tag:
                parts.append(f'军团={clan_tag}')
            lines = ['【WoTB绑定】', '；'.join(parts)]
        return {'outcome': 'available', 'fragments': [{
            'slot': 'wotb_binding', 'priority': 58, 'lines': lines,
        }]}

    @staticmethod
    def _binding_health() -> dict[str, int]:
        try:
            bindings = wotb_runtime._load_bindings()  # noqa: SLF001
        except Exception:
            return {'scopes': 0, 'bindings': 0}
        scopes = [bucket for bucket in bindings.values() if isinstance(bucket, dict)] if isinstance(bindings, dict) else []
        return {'scopes': len(scopes), 'bindings': sum(len(bucket) for bucket in scopes)}

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get('_alyx_internal_operation') or '')
        payload = context.extras.get('_alyx_internal_payload')
        payload = payload if isinstance(payload, dict) else {}
        if operation == WOTB_NEWS_REVIEW_OUTPUT_OPERATION:
            state = payload.get('state') if isinstance(payload.get('state'), dict) else None
            output_context = payload.get('context') if isinstance(payload.get('context'), dict) else {}
            if state is None or not isinstance(state.get('metadata'), dict) or not isinstance(state.get('audit_events'), list):
                return PluginResult.pass_(plugin=self.name, reason='news_review_output_state_invalid')
            task_type = str(output_context.get('task_type') or '').strip()
            if task_type != 'wotb_news_review':
                return PluginResult.pass_(plugin=self.name, reason='news_review_output_not_applicable')
            raw_output = str(output_context.get('raw_output_text') or state.get('reply') or '')
            turn_context = output_context.get('turn_context') if isinstance(output_context.get('turn_context'), dict) else {}
            completion = turn_context.get('plugin_completion') if isinstance(turn_context.get('plugin_completion'), dict) else {}
            try:
                outcome = news_watcher.complete_news_review(completion, raw_output)
            except Exception as exc:
                outcome = {'status': 'completion_failed'}
                self.services.audit('wotb_news_review_output_failed', error_type=exc.__class__.__name__)
            state['reply'] = ''
            state['metadata']['air_output_disposition'] = 'handled'
            state['audit_events'].append({
                'event_type': 'wotb_news_review_output_completed',
                'payload': {'status': str(outcome.get('status') or ''), 'sent': int(outcome.get('sent') or 0)},
            })
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'state': state}})
        if operation == WOTB_COMPARE_OUTPUT_OPERATION:
            state = payload.get('state') if isinstance(payload.get('state'), dict) else None
            output_context = payload.get('context') if isinstance(payload.get('context'), dict) else {}
            if state is None or not isinstance(state.get('metadata'), dict) or not isinstance(state.get('audit_events'), list):
                return PluginResult.pass_(plugin=self.name, reason='compare_output_state_invalid')
            if str(output_context.get('task_type') or '').strip() != 'wotb_compare':
                return PluginResult.pass_(plugin=self.name, reason='compare_output_not_applicable')
            turn_context = output_context.get('turn_context') if isinstance(output_context.get('turn_context'), dict) else {}
            completion = turn_context.get('plugin_completion') if isinstance(turn_context.get('plugin_completion'), dict) else {}
            outcome = wotb_runtime.complete_compare_evaluation(
                completion,
                str(output_context.get('raw_output_text') or state.get('reply') or ''),
            )
            state['reply'] = str(outcome.get('reply_text') or '')
            state['metadata']['air_output_disposition'] = 'handled'
            state['audit_events'].append({
                'event_type': 'wotb_compare_output_completed',
                'payload': {'status': str(outcome.get('status') or '')},
            })
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'state': state}})
        if operation == WOTB_NEWS_WATCHER_START_OPERATION:
            try:
                result = self.service.start_news_watcher(self.services.framework_bridge().feature_config('wotb_news'))
            except Exception as exc:
                return PluginResult.reply_('', plugin=self.name, payload={'wotb_operation': operation, 'decision': {'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}'}})
            if not isinstance(result, dict):
                return PluginResult.reply_('', plugin=self.name, payload={'wotb_operation': operation, 'decision': {'outcome': 'failed', 'error': 'plugin_result_invalid'}})
            return PluginResult.reply_('', plugin=self.name, payload={'wotb_operation': operation, 'decision': {'outcome': 'started', 'result': dict(result)}})
        if operation == WOTB_NEWS_WATCHER_STOP_OPERATION:
            try:
                self.service.stop_news_watcher()
            except Exception as exc:
                return PluginResult.reply_('', plugin=self.name, payload={'wotb_operation': operation, 'decision': {'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}'}})
            return PluginResult.reply_('', plugin=self.name, payload={'wotb_operation': operation, 'decision': {'outcome': 'stopped'}})
        if operation == WOTB_QQMA_PROMPT_FRAGMENTS_OPERATION:
            return PluginResult.reply_('', plugin=self.name, payload={
                'wotb_operation': operation,
                'decision': self._qqma_prompt_fragments(payload),
            })
        if operation == WOTB_PRIORITY_HANDLE_OPERATION:
            decision = {'result': self.service.handle_priority(str(payload.get('content') or ''), payload.get('context') if isinstance(payload.get('context'), dict) else {})}
            return PluginResult.reply_('', plugin=self.name, payload={'wotb_operation': operation, 'decision': decision})
        if operation == WOTB_COMMAND_CLASSIFICATION_OPERATION:
            decision = {'matches': self.service.looks_like_command(str(payload.get('text') or ''), payload.get('context') if isinstance(payload.get('context'), dict) else {})}
            return PluginResult.reply_('', plugin=self.name, payload={'wotb_operation': operation, 'decision': decision})
        if operation == WOTB_ADMITTED_MESSAGE_TERMINAL_OPERATION:
            command_text = str(payload.get('mention_stripped_content') or '').strip()
            execution_context = dict(payload)
            execution_context.pop('mention_stripped_content', None)
            priority_context = dict(execution_context)
            priority_context.pop('recent', None)
            group_id = str(execution_context.get('group_id') or '')
            # This terminal hook sees every admitted @/reply turn.  The WoTB
            # identity gate is a WoTB-command policy, never a prerequisite for
            # ordinary conversation to reach QQMA.
            try:
                priority = self.service.handle_priority(str(execution_context.get('content') or ''), priority_context)
            except Exception as exc:
                self.services.audit('wotb_priority_handler_error', error_type=exc.__class__.__name__, message_id=context.message_id)
                priority = None
            if isinstance(priority, dict) and priority.get('handled'):
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                    'outcome': 'handled', 'reply': str(priority.get('reply') or ''),
                }})

            if not self.service.looks_like_command(command_text, execution_context):
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'pass'}})

            if (
                str(execution_context.get('scene') or '') == 'group'
                and self.services.framework_bridge().feature_enabled(group_id, 'chat_gate')
            ):
                try:
                    bypass = self.service.chat_gate_bypass_decision(
                        command_text,
                        help_command=payload.get('help_command') is True,
                        acl_command=False,
                    )
                    if bypass != 'bypass' and payload.get('trusted_identity') is not True:
                        gate = self.service.chat_gate_identity_check(execution_context, str(execution_context.get('content') or ''))
                        if not isinstance(gate, dict) or not isinstance(gate.get('allowed'), bool):
                            raise RuntimeError('chat_gate_invalid_receipt')
                        if gate['allowed'] is False:
                            reply = str(gate.get('reply') or '').strip()
                            if not reply:
                                raise RuntimeError('chat_gate_missing_denial_reply')
                            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                                'outcome': 'handled', 'reply': reply,
                            }})
                        warn = str(gate.get('warn') or '').strip()
                        if warn:
                            self.services.audit('chat_gate_identity_warn', group_id=group_id, user_id=context.user_id, warn=warn[:160])
                except Exception as exc:
                    self.services.audit(
                        'wotb_service_error_gate_closed', group_id=group_id,
                        user_id=context.user_id, message_id=context.message_id,
                        error_type=exc.__class__.__name__,
                    )
                    return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                        'outcome': 'handled', 'reply': '身份验证服务暂不可用，请稍后再试。',
                    }})
            self.services.audit(
                'wotb_hard_route_triggered',
                content=command_text[:120],
                message_id=context.message_id,
                group_id=context.group_id,
                user_id=context.user_id,
            )
            result = wotb_runtime.try_handle(str(execution_context.get('content') or context.content), execution_context)
            if isinstance(result, dict) and result.get('handled') is True and isinstance(result.get('reply'), str):
                reply = result['reply']
            elif isinstance(result, str) and result.strip():
                reply = result
            else:
                return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'pass'}})
            self.services.audit(
                'wotb_hard_route_handled',
                handled=True,
                has_reply=bool(reply),
                message_id=context.message_id,
                group_id=context.group_id,
                user_id=context.user_id,
            )
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {
                'outcome': 'handled',
                'reply': reply,
                'audit_events': [
                    {
                        'event_type': 'wotb_hard_route_triggered',
                        'payload': {'content': command_text[:120], 'message_id': context.message_id},
                    },
                    {
                        'event_type': 'wotb_hard_route_handled',
                        'payload': {'handled': True, 'has_reply': bool(reply), 'message_id': context.message_id},
                    },
                ],
            }})
        if operation == WOTB_CHAT_GATE_BYPASS_OPERATION:
            outcome = self.service.chat_gate_bypass_decision(
                str(payload.get('text') or ''),
                help_command=payload.get('help_command') is True,
                acl_command=payload.get('acl_command') is True,
            )
            return PluginResult.reply_('', plugin=self.name, payload={
                'wotb_operation': operation,
                'decision': {'outcome': outcome},
            })
        if operation == WOTB_CHAT_GATE_OPERATION:
            gate_context = payload.get('context') if isinstance(payload.get('context'), dict) else {}
            try:
                decision = {'gate': self.service.chat_gate_identity_check(gate_context, str(payload.get('content') or ''))}
            except Exception as exc:
                decision = {'outcome': 'failed', 'error': f'{exc.__class__.__name__}:{str(exc)[:200]}' }
            return PluginResult.reply_('', plugin=self.name, payload={'wotb_operation': operation, 'decision': decision})
        if operation == WOTB_CHAT_GATE_APPLICABILITY_OPERATION:
            gate_context = payload.get('context') if isinstance(payload.get('context'), dict) else {}
            try:
                group_id = str(gate_context.get('group_id') or '')
                applies = str(gate_context.get('scene') or '') == 'group' and self.services.framework_bridge().feature_enabled(group_id, 'chat_gate')
                decision = {'outcome': 'apply' if applies else 'pass'}
            except Exception:
                decision = {'outcome': 'unavailable'}
            return PluginResult.reply_('', plugin=self.name, payload={'wotb_operation': operation, 'decision': decision})
        if operation == WOTB_CHAT_GATE_DECISION_OPERATION:
            gate_context = payload.get('context') if isinstance(payload.get('context'), dict) else {}
            try:
                group_id = str(gate_context.get('group_id') or '')
                if self.service.chat_gate_bypass_decision(
                    str(payload.get('bypass_text') or ''),
                    help_command=payload.get('help_command') is True,
                    acl_command=payload.get('acl_command') is True,
                ) == 'bypass':
                    decision = {'outcome': 'allow'}
                elif payload.get('trusted_identity') is True:
                    self.services.audit(
                        'chat_gate_identity_trusted_adapter_bypass',
                        group_id=group_id,
                        user_id=str(gate_context.get('user_id') or ''),
                        identity_source='qqbot_explicit_mapping',
                    )
                    decision = {'outcome': 'allow'}
                else:
                    gate = self.service.chat_gate_identity_check(gate_context, str(payload.get('content') or ''))
                    if not isinstance(gate, dict) or not isinstance(gate.get('allowed'), bool):
                        decision = {'outcome': 'unavailable'}
                    elif gate['allowed'] is False:
                        reply = str(gate.get('reply') or '').strip()
                        decision = {'outcome': 'handled', 'reply': reply} if reply else {'outcome': 'unavailable'}
                    else:
                        warn = str(gate.get('warn') or '').strip()
                        if warn:
                            self.services.audit('chat_gate_identity_warn', group_id=group_id, user_id=str(gate_context.get('user_id') or ''), warn=warn[:160])
                            decision = {'outcome': 'allow', 'warn': warn}
                        else:
                            decision = {'outcome': 'allow'}
            except Exception:
                decision = {'outcome': 'unavailable'}
            return PluginResult.reply_('', plugin=self.name, payload={'wotb_operation': operation, 'decision': decision})
        if operation == WOTB_JOIN_CARD_GAME_ID_CANDIDATES_OPERATION:
            candidates = self.service.extract_game_id_candidates_from_card(str(payload.get('text') or ''))
            if not isinstance(candidates, list) or not all(isinstance(item, str) for item in candidates):
                return PluginResult.pass_(plugin=self.name, reason='join_card_game_id_candidates_invalid')
            return PluginResult.reply_('', plugin=self.name, payload={'wotb_operation': operation, 'decision': {'candidates': list(candidates)}})
        legacy_context = context.to_legacy()
        text = str(context.content or '').strip()
        if not _looks_like_wotb(text, legacy_context):
            return PluginResult.pass_(plugin=self.name, reason='not_wotb')
        self.services.audit(
            'wotb_plugin_claimed',
            message_id=context.message_id,
            group_id=context.group_id,
            user_id=context.user_id,
            command=text[:80],
        )
        result = wotb_runtime.try_handle(text, legacy_context)
        return PluginResult.from_legacy(result, plugin=self.name)

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        return PluginResult.pass_(plugin=self.name)

    def on_tick(self) -> None:
        return None

    def shutdown(self) -> None:
        return None

    @staticmethod
    def _identity_gate_health(group_id: str) -> dict[str, Any]:
        result = build_group_card_identity_index(group_id, force_refresh=True)
        index = result.get('index') if isinstance(result.get('index'), dict) else {}
        members = [
            member
            for bucket in index.values()
            if isinstance(bucket, dict)
            for member in list(bucket.get('members') or [])
            if isinstance(member, dict)
        ]
        return {
            'group_id': str(group_id),
            'error': str(result.get('error') or ''),
            'identity_keys': len(index),
            'members': len(members),
            'duplicates': sum(1 for bucket in index.values() if isinstance(bucket, dict) and bucket.get('duplicate')),
            'binding_mismatches': sum(1 for member in members if member.get('bound_match_card') is False),
            'unbound_cards': sum(1 for member in members if not member.get('bound_game_id')),
        }

    def _repair_binding(self, params: dict[str, Any]) -> dict[str, Any]:
        user_id = str(params.get('user_id') or '').strip()
        nickname = str(params.get('nickname') or '').strip()
        server = wotb_runtime.normalize_server(str(params.get('server') or 'asia')) or 'asia'
        account_id = int(params.get('account_id') or 0)
        if not user_id.isdigit() or not nickname or account_id <= 0:
            raise ValueError('invalid_binding_repair_params')
        before = copy.deepcopy(wotb_runtime._find_binding_for_user({}, user_id) or {})  # noqa: SLF001
        reply = wotb_runtime._finalize_bind_candidate(  # noqa: SLF001
            {'user_id': 'admin_console', 'group_id': '', 'sender_card': 'admin_console'},
            user_id,
            {
                'nickname': nickname, 'canonical_nickname': nickname,
                'account_id': account_id, 'player_id': str(account_id),
                'region': server, 'server': server,
            },
            target_display_name=str(params.get('display_name') or user_id),
            allow_replace=True,
            bypass_daily_limit=True,
        )
        after = copy.deepcopy(wotb_runtime._find_binding_for_user({}, user_id) or {})  # noqa: SLF001
        self.services.audit('wotb_admin_binding_repaired', target_user_id=user_id, server=server, account_id=str(account_id))
        return {'updated': bool(after), 'before': before, 'after': after, 'reply': reply}

    def admin_schema(self) -> dict[str, Any]:
        return {
            'name': self.name,
            'title': 'WOTB',
            'description': 'World of Tanks Blitz query, binding, and identity-gate management.',
            'page': {
                'featured': True,
                'order': 10,
                'icon': '◎',
                'nav_label': 'WOTB',
                'eyebrow': 'WOTB OPERATIONS',
            },
            'settings': [
                {
                    'key': 'query_provider',
                    'type': 'select',
                    'label': 'Query provider',
                    'options': ['api_only', 'api_plus_frontend'],
                    'default': str(wotb_runtime.QUERY_PROVIDER),
                },
                {
                    'key': 'player_cache_ttl_seconds',
                    'type': 'number',
                    'label': 'Player cache TTL seconds',
                    'min': 60,
                    'default': int(self.config.get('player_cache_ttl_seconds') or _WOTB_CACHE_TTL_DEFAULT),
                },
            ],
            'actions': [
                {'key': 'inspect_binding_health', 'label': '检查绑定健康度', 'danger': False},
                {
                    'key': 'inspect_identity_gate',
                    'label': '检查 Identity Gate',
                    'danger': False,
                    'fields': [
                        {'key': 'group_id', 'type': 'string', 'label': 'QQ群号', 'required': True},
                    ],
                },
                {
                    'key': 'repair_user_binding',
                    'label': '修复用户绑定',
                    'danger': True,
                    'fields': [
                        {'key': 'user_id', 'type': 'string', 'label': 'QQ用户ID', 'required': True},
                        {'key': 'nickname', 'type': 'string', 'label': 'WOTB 昵称', 'required': True},
                        {'key': 'server', 'type': 'select', 'label': '服务器', 'options': ['asia', 'eu', 'na'], 'default': 'asia', 'required': True},
                        {'key': 'account_id', 'type': 'number', 'label': 'WOTB Account ID', 'min': 1, 'required': True},
                        {'key': 'display_name', 'type': 'string', 'label': 'QQ显示名', 'required': False},
                    ],
                },
            ],
            'status': {
                'handler': WOTB_HANDLER_KEY,
                'state_dir': str(self.services.state_dir or ''),
                'query_provider': str(wotb_runtime.QUERY_PROVIDER),
                'player_cache_ttl_seconds': int(wotb_runtime.CACHE_TTL_SECONDS),
                **self._binding_health(),
            },
        }

    def admin_action(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        values = params or {}
        if action == 'inspect_binding_health':
            return self._binding_health()
        if action == 'inspect_identity_gate':
            return self._identity_gate_health(str(values.get('group_id') or ''))
        if action == 'repair_user_binding':
            return self._repair_binding(values)
        raise ValueError('unknown_action')


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> WotbPlugin:
    return WotbPlugin(config=config, services=services)
