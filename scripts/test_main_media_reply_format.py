#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from app import main
from app.qqma_delivery_projection import (
    direct_reply_payload,
    direct_reply_user_id,
    events_mark_direct_reply,
    outbound_result_confirms_delivery,
    post_primary_delivery_receipts,
    runtime_from_events,
    skill_reply_delivery_payload,
)


def test_group_media_reply_is_not_prefixed_before_outbound_parser() -> None:
    reply = 'MEDIA:/tmp/assets.jpg'
    formatted = main.QQ_ADAPTER_RUNTIME.format_group_reply(reply, '534612161', 'group')
    assert formatted == reply
    assert not formatted.startswith('@LeonYellow MEDIA:')


def test_group_audio_reply_is_not_prefixed_before_outbound_parser() -> None:
    reply = 'AUDIO:/tmp/voice.wav'
    formatted = main.QQ_ADAPTER_RUNTIME.format_group_reply(reply, '534612161', 'group')
    assert formatted == reply
    assert not formatted.startswith('@LeonYellow AUDIO:')


def test_group_text_reply_still_gets_plain_mention_prefix() -> None:
    formatted = main.QQ_ADAPTER_RUNTIME.format_group_reply('收到喵', '534612161', 'group')
    assert formatted == '@534612161 收到喵'


def test_group_text_reply_keeps_explicit_qq_at_prefix() -> None:
    formatted = main.QQ_ADAPTER_RUNTIME.format_group_reply('@1677023143 收到喵', '534612161', 'group')
    assert formatted == '@1677023143 收到喵'


def test_group_captioned_media_keeps_standalone_media_line() -> None:
    formatted = main.QQ_ADAPTER_RUNTIME.format_group_reply('资产图来了\nMEDIA:/tmp/assets.jpg', '534612161', 'group')
    assert formatted == '@534612161 资产图来了\nMEDIA:/tmp/assets.jpg'


def test_observed_quote_context_uses_adapter_raw_message_id() -> None:
    ctx = main._observed_quote_reply_context(
        {
            'message_id': 'snowluma-in-internal-id',
            'metadata': {'raw_message_id': 1481369826},
        },
        user_id='389465980',
    )
    assert ctx['inbound_message_id'] == 'snowluma-in-internal-id'
    assert ctx['quote_message_id'] == '1481369826'


def test_skill_reply_delivery_payload_reads_suppress_quote() -> None:
    payload = skill_reply_delivery_payload([
        {'event_type': 'skill_reply_delivery', 'payload': {'suppress_quote': True}},
    ])
    assert payload == {'suppress_quote': True}


def test_qqma_delivery_projection_preserves_delivery_receipts_and_event_defaults() -> None:
    events = [
        None,
        {'event_type': 'qqma_direct_reply_ready', 'payload': 'malformed'},
        {'event_type': 'qqma_direct_reply_ready', 'payload': {'reply_user_id': ' 42 ', 'reply': 'first'}},
        {'event_type': 'qqma_direct_reply_ready', 'payload': {'reply_user_id': '99', 'reply': 'second'}},
        {'event_type': 'post_primary_delivery_deferred', 'payload': {}},
        {'event_type': 'post_primary_delivery_deferred', 'payload': {'plugin': 'arsenal', 'job_id': 'job-1', 'owns_job': True}},
        {'event_type': 'manager_tool_observation', 'payload': {
            'tool_names': [str(index) for index in range(12)],
            'knowledge_sources': [str(index) for index in range(12)],
            'tool_call_count': 3,
        }},
    ]
    assert direct_reply_payload(events) == {}
    assert events_mark_direct_reply(events) is False
    assert direct_reply_user_id(events) == ''
    assert post_primary_delivery_receipts(events) == [{'plugin': 'arsenal', 'job_id': 'job-1', 'owns_job': True}]
    runtime = runtime_from_events(events, 'group', True)
    assert runtime['route_type'] == 'chat' and runtime['dry_run'] is True
    assert runtime['manager_tools']['tool_names'] == [str(index) for index in range(10)]
    assert runtime['manager_tools']['knowledge_sources'] == [str(index) for index in range(10)]
    assert outbound_result_confirms_delivery({'success': True}) is True
    assert outbound_result_confirms_delivery({'success': True, 'skipped': True}) is False
    assert outbound_result_confirms_delivery({'success': True, 'reason': 'duplicate_suppressed'}) is False

    direct_events = [{'event_type': 'qqma_direct_reply_ready', 'payload': {'reply_user_id': ' 42 ', 'reply': 'first'}}]
    assert direct_reply_payload(direct_events) == {'reply_user_id': ' 42 ', 'reply': 'first'}
    assert events_mark_direct_reply(direct_events) is True
    assert direct_reply_user_id(direct_events) == '42'

    root = Path(__file__).resolve().parents[1]
    main_source = (root / 'app' / 'main.py').read_text(encoding='utf-8')
    projection_source = (root / 'app' / 'qqma_delivery_projection.py').read_text(encoding='utf-8')
    assert 'weekly_report_rate_limit_bypassed' not in projection_source
    assert 'weekly_legion_report' not in projection_source
    retired_main_implementations = (
        '_runtime_from_events',
        '_qqma_direct_reply_payload',
        '_events_mark_qqma_direct_reply',
        '_qqma_direct_reply_user_id',
        '_skill_reply_delivery_payload',
        '_private_main_menu_proactive_job',
        '_outbound_result_confirms_delivery',
        '_tail_runtime_from_log',
    )
    assert all(f'def {name}' not in main_source for name in retired_main_implementations)
    assert 'from app.main' not in projection_source
    assert 'qq_agent_service.app.router' not in projection_source
    assert 'plugins.' not in projection_source
    assert 'private_main_menu_proactive_job' not in projection_source


def test_main_composes_but_does_not_own_air_turn_execution() -> None:
    root = Path(__file__).resolve().parents[1]
    main_source = (root / 'app' / 'main.py').read_text(encoding='utf-8')
    air_source = (root / 'app' / 'air_turn_runtime.py').read_text(encoding='utf-8')
    assert 'from app.air_turn_runtime import AdapterTurnRequest, AirTurnDependencies, AirTurnRuntime' in main_source
    assert 'def _process_adapter_message_async(' not in main_source
    assert 'def _process_adapter_message_guarded(' not in main_source
    assert 'def _legacy_process_adapter_message_async(' not in main_source
    for retired in ('OUTBOUND_DEDUPE_PATH', 'OUTBOUND_DEDUPE_TTL_SECONDS', '_normalize_dedupe_content', '_outbound_dedupe_key', '_should_send_outbound_once'):
        assert retired not in main_source
    assert 'class AirTurnRuntime:' in air_source
    assert 'def execute(self, request: AdapterTurnRequest)' in air_source


if __name__ == '__main__':
    test_group_media_reply_is_not_prefixed_before_outbound_parser()
    test_group_audio_reply_is_not_prefixed_before_outbound_parser()
    test_group_text_reply_still_gets_plain_mention_prefix()
    test_group_captioned_media_keeps_standalone_media_line()
    test_observed_quote_context_uses_adapter_raw_message_id()
    test_skill_reply_delivery_payload_reads_suppress_quote()
    test_qqma_delivery_projection_preserves_delivery_receipts_and_event_defaults()
    test_main_composes_but_does_not_own_air_turn_execution()
    print('OK: main media reply formatting verified')
