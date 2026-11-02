from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

from alyx_interaction_runtime.app.message_ids import prompt_message_id
from plugins.memory.user_memory import UserMemoryEntry
import plugins.memory.forward_incident_index as incidents
import plugins.memory.assemble_qqma_memory_prompt as assembler
from alyx_interaction_runtime.app import router
from plugins.memory.plugin import FORWARD_INCIDENT_OPERATION, MemoryPlugin
import plugins.memory.plugin as memory_plugin_module
from alyx_plugin_sdk import PluginContext


def main() -> None:
    assert prompt_message_id('-1475842765') == '-1475842765'
    assert prompt_message_id('snowluma-in--505693051') == '-505693051'
    assert prompt_message_id('alyx-in-internal') == ''

    captured_incident: dict = {}
    original_record = memory_plugin_module.record_forward_incident
    try:
        memory_plugin_module.record_forward_incident = lambda **kwargs: captured_incident.update(kwargs) or {'recorded': True, 'event_id': 'incident-1'}  # type: ignore[assignment]
        result = MemoryPlugin().on_message(PluginContext(content='', extras={
            '_alyx_internal_operation': FORWARD_INCIDENT_OPERATION,
            '_alyx_internal_payload': {
                'user_id': '1239258344', 'group_id': '111840729', 'message_id': '-1475842765',
                'text': '[合并转发聊天记录] 证据', 'forward_ids': ['fwd-a'], 'observed_at': '2026-10-04T09:24:32+02:00',
            },
        })).to_legacy()
        assert isinstance(result, dict) and result.get('decision') == {'outcome': 'success', 'wrote': True}
        assert captured_incident['forward_ids'] == ['fwd-a']
        invalid = MemoryPlugin().on_message(PluginContext(content='', extras={
            '_alyx_internal_operation': FORWARD_INCIDENT_OPERATION,
            '_alyx_internal_payload': {'forward_ids': 'fwd-a'},
        })).to_legacy()
        assert isinstance(invalid, dict) and invalid.get('decision') == {'outcome': 'success', 'wrote': False}
    finally:
        memory_plugin_module.record_forward_incident = original_record

    captured_incident.clear()
    disabled = MemoryPlugin(config={'scope': {'default': 'enabled', 'disabled_groups': ['111840729']}})
    disabled.record_forward_incident = lambda _payload: (_ for _ in ()).throw(AssertionError('disabled group must not be recorded'))
    result = disabled.on_message(PluginContext(content='', extras={
        '_alyx_internal_operation': FORWARD_INCIDENT_OPERATION,
        '_alyx_internal_payload': {'group_id': '111840729', 'forward_ids': ['fwd-a']},
    })).to_legacy()
    assert result['decision'] == {'outcome': 'success', 'wrote': False}
    source = Path(router.__file__).read_text(encoding='utf-8')
    assert "dispatch_configured_admitted_message_observers('expanded-forward-message'" in source
    assert '_record_forward_incident_via_memory' not in source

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


def test_router_emits_forward_observation_without_consuming_context(monkeypatch):
    captured = []
    monkeypatch.setattr(router, '_bot_self_id', lambda: 'bot')
    monkeypatch.setattr(router, 'handle_qqma_session_control', lambda **_kwargs: None)
    monkeypatch.setattr(router, '_dispatch_fail_closed_terminal_commands', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(router, 'load_config', lambda: {})
    monkeypatch.setattr(router, 'is_leader_or_above', lambda _uid: False)
    monkeypatch.setattr(router, '_append_forward_records_context', lambda *_args, **_kwargs: ('提问 展开的转发内容', '原文', '展开的转发内容', []))
    monkeypatch.setattr(router, 'plugin_runtime', lambda: type('Runtime', (), {
        'dispatch_configured_admitted_message_observers': lambda _self, event, payload: captured.append((event, payload)) or 1,
    })())
    monkeypatch.setattr(router, '_dispatch_admitted_message_terminal_handlers', lambda payload, **_kwargs: {'plugin': 'test', 'reply': payload['content']})
    reply, _events = router.handle_message('group', 'user', 'group', '提问', message_id='123', reply_to_bot_mention=True)
    assert reply == '提问 展开的转发内容'
    assert captured[0][0] == 'expanded-forward-message'
    assert captured[0][1]['text'] == '展开的转发内容'
    assert captured[0][1]['group_id'] == 'group' and captured[0][1]['user_id'] == 'user'


if __name__ == '__main__':
    main()
