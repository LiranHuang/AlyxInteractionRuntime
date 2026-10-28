from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

from qq_agent_service.app.qqma_memory_v2.message_ids import prompt_message_id
from qq_agent_service.app.qqma_memory_v2.user_memory import UserMemoryEntry
import qq_agent_service.app.qqma_memory_v2.forward_incident_index as incidents
import qq_agent_service.app.qqma_memory_v2.assemble_qqma_memory_prompt as assembler
from qq_agent_service.app import router
from plugins.memory.plugin import FORWARD_INCIDENT_OPERATION, MemoryPlugin
import plugins.memory.plugin as memory_plugin_module
from qqa_plugin_sdk import PluginContext


def main() -> None:
    assert prompt_message_id('-1475842765') == '-1475842765'
    assert prompt_message_id('snowluma-in--505693051') == '-505693051'
    assert prompt_message_id('qqa-in-internal') == ''

    captured_incident: dict = {}
    original_record = memory_plugin_module.record_forward_incident
    try:
        memory_plugin_module.record_forward_incident = lambda **kwargs: captured_incident.update(kwargs) or {'recorded': True, 'event_id': 'incident-1'}  # type: ignore[assignment]
        result = MemoryPlugin().on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': FORWARD_INCIDENT_OPERATION,
            '_qqa_internal_payload': {
                'user_id': '1239258344', 'group_id': '111840729', 'message_id': '-1475842765',
                'text': '[合并转发聊天记录] 证据', 'forward_ids': ['fwd-a'], 'observed_at': '2026-10-04T09:24:32+02:00',
            },
        })).to_legacy()
        assert isinstance(result, dict) and result.get('decision') == {'outcome': 'success', 'recorded': True, 'event_id': 'incident-1'}
        assert captured_incident['forward_ids'] == ['fwd-a']
        invalid = MemoryPlugin().on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': FORWARD_INCIDENT_OPERATION,
            '_qqa_internal_payload': {'forward_ids': 'fwd-a'},
        })).to_legacy()
        assert isinstance(invalid, dict) and invalid.get('decision') == {'outcome': 'success', 'recorded': False, 'event_id': ''}
    finally:
        memory_plugin_module.record_forward_incident = original_record

    original_resolver = router.shared_resolve_configured_admitted_message_action_receipt
    dispatched: dict = {}
    try:
        router.shared_resolve_configured_admitted_message_action_receipt = lambda action, payload: dispatched.update({
            'action': action, 'payload': payload,
        }) or {'outcome': 'success', 'recorded': True, 'event_id': 'incident-1'}  # type: ignore[assignment]
        assert router._record_forward_incident_via_memory(
            user_id='1239258344', group_id='111840729', message_id='-1475842765', text='[合并转发聊天记录] 证据',
            forward_ids=['fwd-a'], observed_at='2026-10-04T09:24:32+02:00',
        ) == {'recorded': True, 'event_id': 'incident-1'}
        assert dispatched['action'] == 'forward-incident-record'
        router.shared_resolve_configured_admitted_message_action_receipt = lambda *_args, **_kwargs: None  # type: ignore[assignment]
        try:
            router._record_forward_incident_via_memory(
                user_id='1239258344', group_id='111840729', message_id='-1475842765', text='[合并转发聊天记录] 证据',
                forward_ids=['fwd-a'], observed_at='2026-10-04T09:24:32+02:00',
            )
            raise AssertionError('failed memory receipt must remain observable to Router fallback')
        except RuntimeError as exc:
            assert str(exc) == 'memory_forward_incident_record_failed'
        router.shared_resolve_configured_admitted_message_action_receipt = lambda *_args, **_kwargs: {'outcome': 'success', 'recorded': 'false', 'event_id': {'bad': 'shape'}}  # type: ignore[assignment]
        try:
            router._record_forward_incident_via_memory(
                user_id='1239258344', group_id='111840729', message_id='-1475842765', text='[合并转发聊天记录] 证据',
                forward_ids=['fwd-a'], observed_at='2026-10-04T09:24:32+02:00',
            )
            raise AssertionError('malformed success receipt must remain observable to Router fallback')
        except RuntimeError as exc:
            assert str(exc) == 'memory_forward_incident_record_failed'
    finally:
        router.shared_resolve_configured_admitted_message_action_receipt = original_resolver

    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / 'forward.sqlite3'
        first = incidents.record_forward_incident(
            user_id='1239258344', group_id='111840729', message_id='-1475842765',
            text='[合并转发聊天记录卡片:id=fwd-a]', forward_ids=['fwd-a'],
            observed_at='2026-10-04T09:24:32+02:00', db_path=db,
        )
        assert first['recorded'] and first['message_id'] == '-1475842765'
        enriched = incidents.record_forward_incident(
            user_id='1239258344', group_id='111840729', message_id='-1475842765',
            text='[合并转发聊天记录] 小矮人 低俗性玩笑 ' + ('细节' * 180), forward_ids=['fwd-a'],
            observed_at='2026-10-04T09:24:32+02:00', db_path=db,
        )
        assert enriched['updated'] and enriched['event_id'] == first['event_id']
        incidents.record_forward_incident(
            user_id='1239258344', group_id='111840729', message_id='1937910253',
            text='[合并转发聊天记录] 成人玩笑 第二条', forward_ids=['fwd-b'],
            observed_at='2026-09-01T14:10:18+02:00', db_path=db,
        )
        incidents.record_forward_incident(
            user_id='1239258344', group_id='111840729', message_id='-505693051',
            text='[合并转发聊天记录] 普通技术讨论 第三条', forward_ids=['fwd-c'],
            observed_at='2026-10-04T11:25:09+02:00', db_path=db,
        )
        no_id = incidents.record_forward_incident(
            user_id='1239258344', group_id='111840729', message_id='',
            text='[合并转发聊天记录卡片:id=fwd-no-id]', forward_ids=['fwd-no-id'],
            observed_at='2026-10-04T12:00:00+02:00', db_path=db,
        )
        no_id_enriched = incidents.record_forward_incident(
            user_id='1239258344', group_id='111840729', message_id='',
            text='[合并转发聊天记录卡片:id=fwd-no-id] 【合并转发聊天记录内容】fwd-no-id 低俗旧记录完整证据',
            forward_ids=['fwd-no-id'], observed_at='2026-10-04T12:00:02+02:00', db_path=db,
        )
        assert no_id_enriched['updated'] and no_id_enriched['event_id'] == no_id['event_id']
        incidents.record_forward_incident(
            user_id='other', group_id='111840729', message_id='7',
            text='[合并转发聊天记录] 不得串用户', forward_ids=['other'], db_path=db,
        )
        secret_token = 'a' * 80
        assert not incidents.record_forward_incident(
            user_id='1239258344', group_id='111840729', message_id='88',
            text=f'[合并转发聊天记录] {secret_token}', forward_ids=['secret'], db_path=db,
        )['recorded']
        assert not incidents.record_forward_incident(
            user_id='1239258344', group_id='111840729', message_id='89',
            text=r'[合并转发聊天记录] local C:\Users\Leon\secret.txt', forward_ids=['path'], db_path=db,
        )['recorded']
        with incidents._connect(db) as con:
            con.execute(
                '''INSERT INTO forward_incidents(event_id,user_id,group_id,message_id,observed_at,forward_ids_json,content_preview,content_hash,content_chars,provenance_status,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                ('unsafe-existing', '1239258344', '111840729', '90', '2026-10-04T13:00:00+02:00', '[]', f'[合并转发聊天记录] {secret_token}', 'unsafe', 90, 'verified_message_id', '2026-10-04T13:00:00+02:00'),
            )
            con.commit()
        recalled = incidents.recall_forward_incidents(
            user_id='1239258344', group_id='111840729', query='多次转发低俗内容历史',
            limit=10, db_path=db, include_legacy_user_memory=False,
        )
        assert len(recalled) == 4, recalled
        assert recalled[0]['message_id'] in {'-1475842765', ''}
        assert any('低俗性玩笑' in item['content'] for item in recalled)
        no_id_item = next(item for item in recalled if '完整证据' in item['content'])
        assert 'fwd-no-id' not in no_id_item['content'], 'opaque card IDs should not consume prompt preview budget'
        assert all(item['subject_user_id'] == '1239258344' for item in recalled)
        assert all(item['group_id'] == '111840729' for item in recalled)
        assert all('a' * 80 not in item['content'] for item in recalled)
        with sqlite3.connect(db) as con:
            assert con.execute("SELECT COUNT(*) FROM forward_incidents WHERE message_id='-1475842765'").fetchone()[0] == 1

        original_loader = incidents.load_user_memory
        try:
            incidents.load_user_memory = lambda _uid: [
                UserMemoryEntry('2026-08-01T00:00:00+02:00', '1239258344', '111840729', '', 'legacy', 0.8, '[合并转发聊天记录] 低俗旧记录'),
                UserMemoryEntry('2026-08-02T00:00:00+02:00', '1239258344', 'other-group', '9', 'legacy', 0.8, '[合并转发聊天记录] 不得跨群'),
            ]
            with_legacy = incidents.recall_forward_incidents(
                user_id='1239258344', group_id='111840729', query='转发低俗历史',
                limit=10, db_path=db, include_legacy_user_memory=True,
            )
            assert len(with_legacy) == 5
            legacy = next(item for item in with_legacy if '低俗旧记录' in item['content'])
            assert legacy['provenance_status'] == 'legacy_unverified'
            assert legacy['message_id'] == ''
        finally:
            incidents.load_user_memory = original_loader

    plan = assembler.build_memory_recall_query_plan(
        user_id='534612161', group_id='111840729',
        current_text='怎么没有喜欢转发低俗内容这类印象',
        subject_context_text='B团长 xuke1940 user_id=1239258344',
        l1_packet={'prompt_messages': []}, use_llm_query_rewrite=False,
        current_speaker={'user_id': '534612161'}, user_profile_context={},
    )
    assert plan['resolved_subject_user_ids'] == ['1239258344'], plan
    assert 'B团长' not in plan['query'], 'quoted text must disambiguate subject without polluting semantic query'

    original_recall = assembler.recall_forward_incidents
    try:
        assembler.recall_forward_incidents = lambda **_kwargs: [
            {'content': '转发事件一', 'subject_user_id': '1239258344', 'group_id': '111840729', 'message_id': '-1', 'observed_at': '2026-10-01', 'source': 'forward_incident_history', 'provenance_status': 'verified_message_id', 'confidence': 0.9},
            {'content': '转发事件二', 'subject_user_id': '1239258344', 'group_id': '111840729', 'message_id': '-2', 'observed_at': '2026-10-02', 'source': 'forward_incident_history', 'provenance_status': 'verified_message_id', 'confidence': 0.9},
        ]
        packet = assembler.assemble_front_prompt(
            user_id='534612161', group_id='111840729',
            current_text='查询多次转发低俗内容历史',
            subject_context_text='quoted user_id=1239258344',
            l1_packet={'prompt_messages': []}, use_llm_query_rewrite=False,
            recalled_l2=[], recalled_l3=[], current_speaker={'user_id': '534612161'},
            user_profile_context={},
        )
        assert packet['l3_subject_user_ids'] == ['1239258344']
        assert '转发事件一' in packet['prompt_text'] and '转发事件二' in packet['prompt_text']
        assert 'provenance_status=verified_message_id' in packet['prompt_text']
    finally:
        assembler.recall_forward_incidents = original_recall

    print('PASS')


if __name__ == '__main__':
    main()
