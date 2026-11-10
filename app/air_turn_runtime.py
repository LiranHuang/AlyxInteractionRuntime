"""Canonical AIR execution path for one normalized inbound adapter turn."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import threading
import time
from typing import Any, Callable

from app.qqma_delivery_projection import adapter_action_requests, post_primary_delivery_receipts, qqma_output_delivery_effects, reply_target_request, skill_reply_delivery_payload


OUTBOUND_DEDUPE_TTL_SECONDS = 180
MAX_REPLY_SEGMENTS = 8
_PARAGRAPH_BREAK_RE = re.compile(r'\n[ \t]*\n[ \t\n]*')
#: The response contract asks the model to end every message with `。`, so the
#: full stop is the one message boundary AIR cuts on. It stays in the visible
#: text because it is real punctuation the reader should see.
_SENTENCE_BREAK_RE = re.compile(r'(?<=。)[ \t]*\n?[ \t]*')
#: Legacy explicit marker that older prompts, personas and already queued tasks
#: still emit. A `scheme:///` URL or a `file:///` media path is never a break, so
#: the slash run must not follow `:` or another slash. It is a transport marker,
#: never prose, so it is removed instead of kept; retire it once no prompt or
#: persona instructs `///`.
_LEGACY_SEGMENT_MARKER_RE = re.compile(r'(?<![:/])\s*///\s*')
#: A transport directive (MEDIA/AUDIO/VIDEO/FILE) is an attachment order, never
#: prose, so each line becomes its own message instead of riding the last
#: paragraph.
_REPLY_DIRECTIVE_RE = re.compile(r'^[ \t]*(?:MEDIA|AUDIO|VIDEO|FILE)[ \t]*:[ \t]*\S', re.IGNORECASE)


def reply_segment_is_attachment(segment: str) -> bool:
    """True when this segment is a MEDIA/AUDIO/VIDEO/FILE order, not prose."""
    return bool(_REPLY_DIRECTIVE_RE.match(str(segment or '')))


def _isolate_reply_directives(part: str) -> list[str]:
    chunks: list[str] = []
    buffer: list[str] = []
    for line in part.split('\n'):
        if _REPLY_DIRECTIVE_RE.match(line):
            if buffer:
                chunks.append('\n'.join(buffer).strip())
                buffer.clear()
            chunks.append(line.strip())
            continue
        buffer.append(line)
    if buffer:
        chunks.append('\n'.join(buffer).strip())
    return [chunk for chunk in chunks if chunk]


def _cap_prose_segments(segments: list[str], max_segments: int) -> list[str]:
    """Bound the prose messages; attachment directives always keep their own."""
    limit = max(1, int(max_segments))
    prose = [index for index, segment in enumerate(segments) if not _REPLY_DIRECTIVE_RE.match(segment)]
    if len(prose) <= limit:
        return segments
    keep = prose[: max(1, limit - 1)]
    overflow = prose[len(keep):]
    if not overflow:
        return segments
    merged = '\n\n'.join(segments[index] for index in overflow)
    result: list[str] = []
    for index, segment in enumerate(segments):
        if index == overflow[0]:
            result.append(merged)
        elif index in overflow:
            continue
        else:
            result.append(segment)
    return result


def split_model_reply_segments(
    text: str,
    *,
    paragraph_split: bool,
    sentence_split: bool = True,
    max_segments: int = MAX_REPLY_SEGMENTS,
) -> list[str]:
    """Split one model reply into the messages it should become.

    `。` always ends a segment because it is the boundary the response contract
    asks the model for, and it is kept in the visible text. The legacy `///`
    marker also ends a segment but is removed, since it is transport, not prose.
    Blank lines only split when the runtime is configured for it. Every
    MEDIA/AUDIO/VIDEO/FILE directive becomes a standalone message.
    """
    normalized = str(text or '').replace('\r\n', '\n').replace('\r', '\n')
    paragraphs = _PARAGRAPH_BREAK_RE.split(normalized) if paragraph_split else [normalized]
    segments: list[str] = []
    for paragraph in paragraphs:
        for part in _LEGACY_SEGMENT_MARKER_RE.split(paragraph):
            for chunk in (_SENTENCE_BREAK_RE.split(part) if sentence_split else (part,)):
                chunk = chunk.strip()
                if chunk:
                    segments.extend(_isolate_reply_directives(chunk))
    return _cap_prose_segments(segments, max_segments)


def _zero_segment_gap(_segment: str) -> float:
    return 0.0


def reply_segment_gap(segment: str, *, fixed_seconds: float, per_char_seconds: float, max_seconds: float) -> float:
    """Human-like pause before one segment: fixed thinking time plus typing time.

    An attachment order carries no typed characters, so a long container path
    never buys a long pause.
    """
    fixed = max(0.0, float(fixed_seconds or 0.0))
    per_char = max(0.0, float(per_char_seconds or 0.0))
    cap = max(0.0, float(max_seconds or 0.0))
    typed_chars = 0 if reply_segment_is_attachment(segment) else len(str(segment or ''))
    gap = fixed + typed_chars * per_char
    return min(gap, cap) if cap else gap


def _outbound_result_is_terminal(result: Any, *, delivered: bool) -> bool:
    """Stop retrying receipts that the outbound policy has permanently blocked."""
    if delivered:
        return True
    return isinstance(result, dict) and str(result.get('delivery_status') or '').strip().lower() == 'blocked'


def _outbound_terminal_reason(result: Any, *, delivered: bool, terminal: bool) -> str:
    if delivered:
        return 'delivered'
    if terminal and isinstance(result, dict):
        return str(result.get('reason') or '').strip() or 'delivery_blocked'
    return 'delivery_failed'


class AsyncTurnTracker:
    """Track accepted adapter turns until graceful shutdown has drained them."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._active = 0
        self._closing = False

    def submit(self, target: Callable[..., None], *args: Any) -> bool:
        with self._condition:
            if self._closing:
                return False
            self._active += 1

            def run() -> None:
                try:
                    target(*args)
                finally:
                    with self._condition:
                        self._active -= 1
                        self._condition.notify_all()

            try:
                threading.Thread(target=run, daemon=True).start()
            except Exception:
                self._active -= 1
                self._condition.notify_all()
                raise
            return True

    def drain(self, timeout: float) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._condition:
            self._closing = True
            while self._active:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return True


@dataclass(frozen=True, slots=True)
class AdapterTurnRequest:
    envelope: dict[str, Any]
    body: dict[str, Any]
    allow_debug_skip_rate_limit: bool
    raw_text: str
    clean_content: str
    message_segments: list[dict[str, Any]]
    scene: str
    user_id: str
    group_id: str
    display_name: str
    sender_card: str
    nickname: str
    sender_title: str
    sender_role: str
    ingress_started_at: float
    reply_to_bot_mention: bool = False
    ingress_event_id: str = ''


@dataclass(frozen=True, slots=True)
class AirTurnDependencies:
    handle_message: Callable[..., tuple[str, list[dict[str, Any]]]]
    normalize_reply: Callable[[str], dict[str, Any]]
    runtime_from_events: Callable[[list[dict[str, Any]], str, bool], dict[str, Any]]
    direct_reply_marked: Callable[[list[dict[str, Any]]], bool]
    direct_reply_user_id: Callable[[list[dict[str, Any]]], str]
    skill_reply_delivery: Callable[[list[dict[str, Any]]], dict[str, Any]]
    emit_plugin_event: Callable[[str, dict[str, Any]], Any]
    outbound_result_confirms_delivery: Callable[[dict[str, Any]], bool]
    send_group_reply: Callable[..., dict[str, Any]]
    send_private_reply: Callable[..., dict[str, Any]]
    perform_adapter_action: Callable[..., dict[str, Any]]
    dry_run: Callable[[], bool]
    audit: Callable[[str, dict[str, Any]], None]
    adapter_runtime: Any
    #: Pause owed before one follow-up segment. The default keeps library and
    #: test callers immediate; `app.main` supplies the configured pacing.
    segment_gap: Callable[[str], float] = _zero_segment_gap
    sleep: Callable[[float], None] = time.sleep


class AirTurnRuntime:
    """Runs the single Router-to-outbound AIR path for normalized ingress."""

    def __init__(self, dependencies: AirTurnDependencies):
        self._deps = dependencies

    def execute(self, request: AdapterTurnRequest) -> dict[str, Any]:
        deps = self._deps
        envelope = request.envelope
        metadata = envelope.get('metadata', {}) if isinstance(envelope.get('metadata'), dict) else {}
        delivery_context = deps.adapter_runtime.inbound_delivery_projection(envelope)
        inbound_message_id = str(envelope.get('message_id', '') or '')
        deps.audit('perf_marker', {'stage': 'adapter_in', 'message_id': inbound_message_id, 'elapsed_ms': int((time.time() - request.ingress_started_at) * 1000), 'scene': request.scene, 'user_id': request.user_id, 'group_id': request.group_id})
        reply, audit_events = deps.handle_message(
            request.scene, request.user_id, request.group_id, request.clean_content,
            inbound_message_id, '', False, False,
            display_name=request.display_name, raw_text=request.raw_text,
            sender_card=request.sender_card, nickname=request.nickname,
            sender_title=request.sender_title, sender_role=request.sender_role,
            media=envelope.get('media') if isinstance(envelope.get('media'), dict) else {},
            message_segments=request.message_segments,
            timestamp=str(envelope.get('timestamp', '') or ''),
            debug_skip_rate_limit=request.allow_debug_skip_rate_limit,
            dry_run=deps.dry_run(), raw_message_id=str(delivery_context.get('raw_message_id') or ''),
            ingress_started_at=request.ingress_started_at,
            trusted_identity=bool(metadata.get('identity_trusted', False)),
            transport=str(delivery_context.get('transport') or ''),
            reply_to_bot_mention=request.reply_to_bot_mention,
            ingress_event_id=request.ingress_event_id,
            account_id=str(((envelope.get('account_ref') or {}) if isinstance(envelope.get('account_ref'), dict) else {}).get('account_id') or metadata.get('account_id') or metadata.get('native_account_id') or ''),
        )
        deps.audit('perf_marker', {'stage': 'router_done', 'message_id': inbound_message_id, 'elapsed_ms': int((time.time() - request.ingress_started_at) * 1000), 'scene': request.scene, 'user_id': request.user_id, 'group_id': request.group_id})
        return self.deliver(request, reply, audit_events)

    def deliver(
        self,
        request: AdapterTurnRequest,
        reply: str,
        audit_events: list[dict[str, Any]],
        *,
        delivery_source: str = 'router_reply',
        dedupe_ttl_seconds: int | None = None,
        model_output_task_type: str = '',
        model_output_correlation: dict[str, str] | None = None,
        reply_segments: list[str] | None = None,
        split_reply_on_newlines: bool = False,
    ) -> dict[str, Any]:
        """Run the one AIR-owned outbound path for a completed local or MCP turn."""
        deps = self._deps
        envelope = request.envelope
        delivery_context = deps.adapter_runtime.inbound_delivery_projection(envelope)
        inbound_message_id = str(envelope.get('message_id', '') or '')
        for event in audit_events:
            if isinstance(event, dict) and 'event_type' in event:
                deps.audit(event.get('event_type', 'unknown'), event.get('payload', {}))
        post_primary_receipts = post_primary_delivery_receipts(audit_events)

        def release(primary_delivered: bool) -> None:
            for receipt in post_primary_receipts:
                payload = {
                    **receipt,
                    'primary_delivered': bool(primary_delivered),
                    'scene': request.scene,
                    'user_id': request.user_id,
                    'group_id': request.group_id,
                    'message_id': inbound_message_id,
                }
                try:
                    outcomes = deps.emit_plugin_event('air.primary_delivery_completed.v1', payload)
                except Exception as exc:
                    deps.audit('post_primary_delivery_event_failed', {
                        'plugin': receipt['plugin'], 'job_id': receipt['job_id'],
                        'error_type': exc.__class__.__name__,
                    })
                    continue
                deps.audit('post_primary_delivery_event_emitted', {
                    'plugin': receipt['plugin'], 'job_id': receipt['job_id'],
                    'primary_delivered': bool(primary_delivered),
                    'listener_count': len(outcomes) if isinstance(outcomes, list) else 0,
                })

        adapter_actions = adapter_action_requests(
            audit_events, scene=request.scene, group_id=request.group_id,
        )
        if adapter_actions:
            action = adapter_actions[0]
            if deps.dry_run():
                release(False)
                deps.audit('adapter_action_dry_run', {
                    'action': action['action'], 'scene': request.scene,
                    'group_id': request.group_id, 'target_id': action['target_id'],
                })
                return {'terminal': True, 'delivered': False, 'reason': 'dry_run', 'receipt': {}}
            try:
                result = deps.perform_adapter_action(
                    action['action'], target_id=action['target_id'],
                    group_id=action['group_id'],
                    source=f'{delivery_source}:{inbound_message_id}',
                    context=delivery_context,
                    dedupe_ttl_seconds=max(OUTBOUND_DEDUPE_TTL_SECONDS, int(dedupe_ttl_seconds or 0)),
                )
            except Exception:
                release(False)
                raise
            primary_delivered = deps.outbound_result_confirms_delivery(result)
            terminal = _outbound_result_is_terminal(result, delivered=primary_delivered)
            release(primary_delivered)
            deps.audit('adapter_action_completed', {
                'action': action['action'], 'scene': request.scene,
                'group_id': request.group_id, 'target_id': action['target_id'],
                'delivered': bool(primary_delivered), 'terminal': bool(terminal),
            })
            return {
                'terminal': bool(terminal),
                'delivered': bool(primary_delivered),
                'reason': _outbound_terminal_reason(
                    result, delivered=primary_delivered, terminal=terminal,
                ),
                'receipt': dict(result) if isinstance(result, dict) else {},
            }

        normalized_reply = deps.normalize_reply(reply)
        if bool(normalized_reply.get('no_reply', False)):
            release(False)
            deps.audit('no_reply_suppressed', {'scene': request.scene, 'user_id': request.user_id, 'group_id': request.group_id, 'message_id': inbound_message_id, 'reason': 'normalized_no_reply'})
            return {'terminal': True, 'delivered': False, 'reason': 'no_reply', 'receipt': {}}
        raw_reply = str(normalized_reply.get('reply', '') or '').strip()
        if not raw_reply:
            release(False)
            deps.audit('no_reply_suppressed', {'scene': request.scene, 'user_id': request.user_id, 'group_id': request.group_id, 'message_id': inbound_message_id, 'reason': 'empty_normalized_reply'})
            return {'terminal': True, 'delivered': False, 'reason': 'empty_reply', 'receipt': {}}
        explicit_segments = reply_segments is not None
        skill_delivery = deps.skill_reply_delivery(audit_events)
        # The `。` boundary is the model contract. A reply a plugin already laid
        # out itself (menus, offers, receipts) keeps its own layout, so it is
        # only cut by an explicit segment list, exactly as before this rule
        # replaced `///`.
        sentence_split = not (explicit_segments or skill_reply_delivery_payload(audit_events))
        bundle_private_images = (
            request.scene == 'private' and delivery_source == 'router_reply'
            and skill_delivery.get('bundle_text_images') is True
            and not _LEGACY_SEGMENT_MARKER_RE.search(raw_reply)
            and not re.search(r'(?im)^\s*(?:AUDIO|VIDEO|FILE)\s*:', raw_reply)
        )
        requested_segments = [str(item).strip() for item in (reply_segments or []) if isinstance(item, str) and item.strip()]
        if not explicit_segments and not bundle_private_images:
            split_segments = split_model_reply_segments(
                raw_reply,
                paragraph_split=split_reply_on_newlines,
                sentence_split=sentence_split,
            )
            if len(split_segments) > 1:
                requested_segments = split_segments
                deps.audit('air_reply_newline_split', {
                    'scene': request.scene, 'user_id': request.user_id,
                    'group_id': request.group_id, 'message_id': inbound_message_id,
                    'segment_count': len(requested_segments),
                    'split_by': 'marker' if _LEGACY_SEGMENT_MARKER_RE.search(raw_reply)
                    else 'sentence' if sentence_split and _SENTENCE_BREAK_RE.search(raw_reply)
                    else 'media' if any(_REPLY_DIRECTIVE_RE.match(item) for item in split_segments)
                    else 'blank_line',
                })
            else:
                # Without an explicit marker the reply stays byte-identical: the
                # flag only decides whether blank lines become messages.
                if _LEGACY_SEGMENT_MARKER_RE.search(raw_reply):
                    raw_reply = split_segments[0] if split_segments else ''
        segmented_delivery = bool(requested_segments)
        if requested_segments:
            if explicit_segments and (len(requested_segments) > 8 or any(len(item) > 12_000 for item in requested_segments)):
                raise ValueError('AIR reply segments are invalid')
            final_replies = [
                deps.adapter_runtime.format_group_reply(item, request.user_id, request.scene, delivery_context).strip()
                for item in requested_segments
            ]
            final_replies = [item for item in final_replies if item]
            if not final_replies:
                raise ValueError('AIR reply segments are empty after formatting')
        else:
            final_replies = [deps.adapter_runtime.format_group_reply(raw_reply, request.user_id, request.scene, delivery_context).strip() or '这个我现在不太确定喵。']
        final_reply = final_replies[0]
        outbound_target_id = str(request.group_id or request.user_id)
        runtime = deps.runtime_from_events(audit_events, request.scene, deps.dry_run())
        runtime['debug_skip_rate_limit_used'] = bool(request.allow_debug_skip_rate_limit)
        direct_reply = deps.direct_reply_marked(audit_events)
        direct_user_id = deps.direct_reply_user_id(audit_events)
        delivery_effects = qqma_output_delivery_effects(audit_events)
        reply_target = reply_target_request(
            audit_events, scene=request.scene, group_id=request.group_id,
        )
        quoted_message_id = (
            str(reply_target.get('message_id') or '')
            if request.scene == 'group'
            else str(envelope.get('quoted_message_id') or delivery_context.get('raw_message_id') or '')
        )
        allow_send, dedupe_key = _should_send_outbound_once(
            request.scene,
            outbound_target_id,
            inbound_message_id,
            quoted_message_id,
            final_reply,
        )
        if not allow_send:
            deps.audit('outbound_dedupe_skipped', {'scene': request.scene, 'target_id': outbound_target_id, 'inbound_message_id': inbound_message_id, 'quoted_message_id': quoted_message_id, 'dedupe_key': dedupe_key, 'reply_preview': final_reply[:120]})
            release(False)
            deps.audit('unified_runtime_response', {'content': request.clean_content[:120], 'runtime': runtime, 'scene': request.scene})
            return {'terminal': True, 'delivered': False, 'reason': 'dedupe_suppressed', 'receipt': {}}
        envelope_out = {
            'message_id': f"reply-{int(time.time())}-1", 'direction': 'outbound',
            'channel': 'qq_group_default' if request.scene == 'group' else 'qq_friend_default',
            'target': deps.adapter_runtime.outbound_target(request.scene),
            'conversation_ref': {'id': outbound_target_id}, 'content_type': 'text',
            'content': {'text': final_reply}, 'timestamp': envelope.get('timestamp'),
            'source': {'system': 'openclaw', 'adapter': 'alyx_unified'},
            'user_ref': {'id': request.user_id, 'display_name': request.display_name},
            'metadata': ({'quoted_message_id': quoted_message_id} if quoted_message_id else {}),
        }
        if deps.dry_run():
            payload = deps.adapter_runtime.outbound_payload(envelope_out, scene=request.scene)
            deps.audit('outbound_dry_run', {'message_id': envelope_out['message_id'], 'content_type': 'text', 'channel': envelope_out['channel'], 'would_send_payload': payload, 'dedupe_key': dedupe_key})
            release(False)
            deps.audit('unified_runtime_response', {'content': request.clean_content[:120], 'runtime': runtime, 'scene': request.scene})
            return {'terminal': True, 'delivered': False, 'reason': 'dry_run', 'receipt': {}}
        reply_context = {'inbound_message_id': inbound_message_id, 'sender_user_id': request.user_id, 'display_name': request.display_name, 'sender_card': request.sender_card, 'nickname': request.nickname}
        reply_context.update({key: value for key, value in delivery_context.items() if key not in {'raw_message_id', 'quote_message_id'}})
        # Never trust inbound context to assert a router classification.
        reply_context.pop('private_instruction_reply', None)
        if request.scene == 'group' and any(isinstance(event, dict) and event.get('event_type') == 'group_instruction_reply' for event in audit_events):
            reply_context['plugin_event_metadata'] = {'interaction_trigger': {'instruction_interaction': True}}
        if request.scene == 'private' and delivery_source == 'router_reply' and any(isinstance(event, dict) and event.get('event_type') == 'private_instruction_reply' for event in audit_events):
            reply_context['private_instruction_reply'] = True
            reply_context['private_instruction_account_id'] = str(((envelope.get('account_ref') or {}) if isinstance(envelope.get('account_ref'), dict) else {}).get('account_id') or metadata.get('account_id') or metadata.get('native_account_id') or '')
        if quoted_message_id:
            reply_context['quote_message_id'] = quoted_message_id
        elif request.scene == 'group':
            # An inbound message identifies the turn but is not an outbound
            # reply target. Only validated model metadata may request a quote.
            reply_context['suppress_quote'] = True
        if direct_reply:
            reply_context['qqma_reply'] = True
            if direct_user_id:
                reply_context['qqma_reply_user_id'] = direct_user_id
        if bool(skill_delivery.get('suppress_quote')):
            reply_context['suppress_quote'] = True
        send_kwargs: dict[str, Any] = {
            'source': str(delivery_source or 'router_reply'),
            'context': reply_context,
        }
        if dedupe_ttl_seconds is not None:
            send_kwargs['dedupe_ttl_seconds'] = max(1, int(dedupe_ttl_seconds))
        results: list[dict[str, Any]] = []
        try:
            for index, segment in enumerate(final_replies):
                segment_kwargs = dict(send_kwargs)
                if segmented_delivery:
                    segment_kwargs['source'] = f"{send_kwargs['source']}:segment:{index + 1}"
                    if index > 0:
                        segment_kwargs['context'] = {**reply_context, 'suppress_quote': True}
                        # A follow-up segment waits like a person typing: fixed
                        # thinking time plus typing time for its own characters.
                        gap_seconds = max(0.0, float(deps.segment_gap(segment) or 0.0))
                        if gap_seconds:
                            deps.audit('perf_marker', {
                                'stage': 'outbound_segment_gap', 'message_id': inbound_message_id,
                                'segment_index': index + 1, 'segment_count': len(final_replies),
                                'gap_ms': int(gap_seconds * 1000),
                                'scene': request.scene, 'user_id': request.user_id, 'group_id': request.group_id,
                            })
                            deps.sleep(gap_seconds)
                if request.scene == 'group':
                    mention_user_ids = (
                        [str(reply_target['user_id'])]
                        if index == 0 and reply_target.get('mention_user') is True and reply_target.get('user_id')
                        else []
                    )
                    result = deps.send_group_reply(
                        outbound_target_id, segment,
                        **segment_kwargs, mention_user_ids=mention_user_ids, mention_sender=False,
                    )
                else:
                    result = deps.send_private_reply(outbound_target_id, segment, **segment_kwargs)
                results.append(dict(result) if isinstance(result, dict) else {})
                deps.audit('perf_marker', {
                    'stage': 'outbound_send', 'message_id': inbound_message_id,
                    'segment_index': index + 1, 'segment_count': len(final_replies),
                    'elapsed_ms': int((time.time() - request.ingress_started_at) * 1000),
                    'scene': request.scene, 'user_id': request.user_id, 'group_id': request.group_id,
                    'status_code': result.get('status_code') if isinstance(result, dict) else None,
                })
                if not deps.outbound_result_confirms_delivery(result):
                    break
        except Exception:
            release(False)
            raise
        result = results[-1] if results else {}
        primary_delivered = len(results) == len(final_replies) and all(
            deps.outbound_result_confirms_delivery(item) for item in results
        )
        if primary_delivered:
            for effect in delivery_effects:
                effect_context = dict(reply_context)
                effect_context.update({
                    'qqma_reply': False,
                    'qqma_output_delivery_effect_key': effect['delivery_key'],
                })
                try:
                    if request.scene == 'group':
                        effect_result = deps.send_group_reply(
                            outbound_target_id, effect['text'],
                            source=f"{delivery_source}:effect:{effect['delivery_key']}",
                            context=effect_context,
                            dedupe_ttl_seconds=max(3600, int(dedupe_ttl_seconds or 0)),
                            mention_user_ids=None, mention_sender=False,
                        )
                    else:
                        effect_result = deps.send_private_reply(
                            outbound_target_id, effect['text'],
                            source=f"{delivery_source}:effect:{effect['delivery_key']}",
                            context=effect_context,
                            dedupe_ttl_seconds=max(3600, int(dedupe_ttl_seconds or 0)),
                        )
                except Exception as exc:
                    deps.audit('qqma_output_delivery_effect_send_failed', {
                        'message_id': inbound_message_id, 'delivery_key': effect['delivery_key'],
                        'error_type': exc.__class__.__name__,
                    })
                    continue
                deps.audit('qqma_output_delivery_effect_sent', {
                    'message_id': inbound_message_id, 'delivery_key': effect['delivery_key'],
                    'send_success': bool(effect_result.get('success', False)) if isinstance(effect_result, dict) else False,
                })
        task_type = str(model_output_task_type or '').strip()
        if primary_delivered and request.scene == 'group' and task_type:
            correlation = {
                str(key): str(value)[:200]
                for key, value in (model_output_correlation or {}).items()
                if str(key).strip() and str(value).strip()
            }
            try:
                outcomes = deps.emit_plugin_event('air.model_output_delivered.v1', {
                    'group_id': request.group_id,
                    'user_id': request.user_id,
                    'text': raw_reply,
                    'task_type': task_type,
                    'source': 'air_mcp',
                    'correlation': correlation,
                })
                deps.audit('air_model_output_delivered_event_emitted', {
                    'message_id': inbound_message_id,
                    'listener_count': len(outcomes) if isinstance(outcomes, list) else 0,
                })
            except Exception as exc:
                deps.audit('air_model_output_delivered_event_failed', {
                    'message_id': inbound_message_id,
                    'error_type': exc.__class__.__name__,
                })
        terminal = _outbound_result_is_terminal(result, delivered=primary_delivered)
        release(primary_delivered)
        deps.audit('unified_runtime_response', {'content': request.clean_content[:120], 'runtime': runtime, 'scene': request.scene})
        return {
            'terminal': bool(terminal),
            'delivered': bool(primary_delivered),
            'reason': _outbound_terminal_reason(
                result, delivered=primary_delivered, terminal=terminal,
            ),
            'receipt': (
                {'last': dict(result) if isinstance(result, dict) else {}, 'segments': results}
                if segmented_delivery else dict(result) if isinstance(result, dict) else {}
            ),
        }

    def guarded(self, request: AdapterTurnRequest) -> None:
        try:
            self.execute(request)
        except Exception as exc:
            envelope = request.envelope
            self._deps.audit('adapter_message_processing_failed', {
                'message_id': str(envelope.get('message_id', '') or ''),
                'group_id': str(((envelope.get('conversation_ref') or {}) if isinstance(envelope.get('conversation_ref'), dict) else {}).get('id') or ''),
                'user_id': str(((envelope.get('user_ref') or {}) if isinstance(envelope.get('user_ref'), dict) else {}).get('id') or ''),
                'exception_type': exc.__class__.__name__, 'error_preview': str(exc)[:500],
            })


def _normalize_dedupe_content(reply_text: str) -> str:
    return ' '.join(str(reply_text or '').split())


def _outbound_dedupe_key(
    scene: str,
    target_id: str,
    quoted_message_id: str,
    reply_text: str,
) -> str:
    raw = json.dumps({
        'scene': scene,
        'target_id': str(target_id or ''),
        'quoted_message_id': str(quoted_message_id or ''),
        'reply_text': _normalize_dedupe_content(reply_text),
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _should_send_outbound_once(
    scene: str,
    target_id: str,
    inbound_message_id: str,
    quoted_message_id: str,
    reply_text: str,
    ttl_seconds: int = OUTBOUND_DEDUPE_TTL_SECONDS,
) -> tuple[bool, str]:
    del inbound_message_id, ttl_seconds
    return True, _outbound_dedupe_key(scene, target_id, quoted_message_id, reply_text)
