from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from app.qqma_delivery_projection import runtime_from_events
from plugins.memory.static_knowledge import read_static_knowledge, search_static_knowledge
from plugins.memory.plugin import MemoryPlugin, STATIC_KNOWLEDGE_READ_OPERATION, STATIC_KNOWLEDGE_SEARCH_OPERATION
from qqa_plugin_sdk import PluginContext
from qq_agent_service.app.openclaw_persistent_backend import _sanitize_manager_tool_observation


ROOT = Path(__file__).resolve().parents[1]
RETIRED_IDENTIFIERS = tuple('_'.join(parts) for parts in (('knowledge', 'base', 'search'), ('knowledge', 'base', 'read')))
ACTIVE_SOURCES = (
    ROOT / 'qq_agent_service' / 'node_helpers' / 'openclaw_gateway_worker.js',
    ROOT / 'qq_agent_service' / 'app' / 'openclaw_persistent_backend.py',
    ROOT / 'app' / 'main.py',
    ROOT / 'plugins' / 'memory' / 'static_knowledge.py',
    ROOT / 'qq_agent_service' / 'app' / 'manager_core.py',
)


def test_retired_openclaw_knowledge_tool_identifiers_are_absent_from_active_runtime() -> None:
    for path in ACTIVE_SOURCES:
        text = path.read_text(encoding='utf-8')
        assert all(identifier not in text for identifier in RETIRED_IDENTIFIERS), path


def test_static_knowledge_interface_is_explicitly_not_an_openclaw_tool() -> None:
    assert callable(search_static_knowledge)
    assert callable(read_static_knowledge)
    module = sys.modules[search_static_knowledge.__module__]
    assert all(not hasattr(module, identifier) for identifier in RETIRED_IDENTIFIERS)


def test_static_knowledge_is_reached_through_memory_plugin_operations() -> None:
    plugin = MemoryPlugin()
    search = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': STATIC_KNOWLEDGE_SEARCH_OPERATION,
        '_qqa_internal_payload': {'query': ''},
    })).to_legacy()
    read = plugin.on_message(PluginContext(content='', extras={
        '_qqa_internal_operation': STATIC_KNOWLEDGE_READ_OPERATION,
        '_qqa_internal_payload': {'source': ''},
    })).to_legacy()
    assert search and search['decision']['outcome'] == 'success'
    assert search['decision']['result']['error']['code'] == 'empty_query'
    assert read and read['decision']['outcome'] == 'success'
    assert read['decision']['result']['error']['code'] == 'empty_relative_path'
    manager_source = (ROOT / 'qq_agent_service' / 'app' / 'manager_core.py').read_text(encoding='utf-8')
    assert 'plugins.memory.static_knowledge' not in manager_source
    assert "request_plugin_decision('memory', operation, payload)" in manager_source


def test_knowledge_task_classification_is_scoped_to_memory_plugin() -> None:
    from qq_agent_service.app import manager_client
    from qqa_core.plugin_host import PluginHost
    from qqa_plugin_sdk import PluginManifest

    manifest = PluginManifest(name='memory', module='plugins.memory', config={'router_capabilities': [
        {'name': 'message-task-classification', 'operation': 'memory.classify_task.v1'},
    ]})
    plugin = MemoryPlugin(config={'scope': {'default': 'disabled', 'enabled_groups': ['g1']}})
    host = PluginHost([manifest])
    host.plugins = [type('Loaded', (), {'manifest': manifest, 'instance': plugin, 'name': 'memory', 'priority': 47})()]
    request = {'content': '铁血军团是什么', 'group_id': 'g1', 'user_id': 'u1'}
    assert host.resolve_configured_router_capability('message-task-classification', request) == {'task_type': 'knowledge_native'}
    assert host.resolve_configured_router_capability('message-task-classification', {**request, 'group_id': 'g2'}) is None
    assert host.resolve_configured_router_capability('message-task-classification', {**request, 'content': '今天天气'}) is None
    manifest.enabled = False
    assert host.resolve_configured_router_capability('message-task-classification', request) is None
    assert manager_client.classify_task_type('铁血军团是什么') != 'knowledge_native'


def test_memory_plugin_owns_index_and_legacy_caller_fails_closed(monkeypatch, tmp_path) -> None:
    from plugins.memory import knowledge_index, static_knowledge
    from qq_agent_service.app import manager_core

    kb = tmp_path / 'knowledge'
    index = tmp_path / 'index'
    kb.mkdir()
    content = '# 铁血规则\n铁血军团加入规则需要审核。' + ('资料' * 5000)
    (kb / 'rules.md').write_text(content, encoding='utf-8')
    for name, path in {
        'KB_ROOT': kb, 'MANIFEST_PATH': kb / 'manifest.json', 'ALIASES_PATH': kb / 'aliases.json',
        'INDEX_DIR': index, 'DOC_INDEX_PATH': index / 'documents.json', 'CHUNK_INDEX_PATH': index / 'chunks.json',
        'VECTOR_INDEX_PATH': index / 'tfidf_index.json', 'INDEX_META_PATH': index / 'index.json',
    }.items():
        monkeypatch.setattr(knowledge_index, name, path)
    monkeypatch.setattr(static_knowledge, 'KB_ROOT', kb)
    monkeypatch.setattr(static_knowledge, 'MANIFEST_PATH', kb / 'manifest.json')
    monkeypatch.setattr(static_knowledge, 'ALIASES_PATH', kb / 'aliases.json')
    plugin = MemoryPlugin()
    def request(operation, payload):
        return plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': operation, '_qqa_internal_payload': payload,
        })).to_legacy()['decision']
    manifest = request('memory.manifest_rebuild.v1', {})['result']
    assert [row['path'] for row in manifest['documents']] == ['rules.md']
    assert knowledge_index.load_knowledge_manifest() == manifest
    assert (kb / 'aliases.json').is_file()
    assert request('memory.legacy_gate.v1', {'text': '铁血军团是什么'})['result']['matches']
    assert not request('memory.legacy_gate.v1', {'text': '今天天气不错'})['result']['matches']
    assert request('memory.legacy_trigger.v1', {'text': '铁血规则是什么'})['result']['triggered']
    assert not request('memory.legacy_trigger.v1', {'text': '今天天气不错'})['result']['triggered']
    kind = request('memory.legacy_query_kind.v1', {'text': '知识库有哪些内容'})['result']
    assert kind == {'reference': True, 'specific': False}
    listing = request('memory.legacy_listing.v1', {'text': '知识库有哪些内容', 'enabled': True})['result']
    assert 'rules' in listing['reply'] and any(e['event_type'] == 'knowledge_base_listing_reply' for e in listing['events'])
    assert request('memory.legacy_listing.v1', {'text': '知识库有哪些内容', 'enabled': False})['result']['reply'] is None
    assert static_knowledge.read_static_knowledge('rules.md', max_chars=None)['content'] == content
    assert not static_knowledge.read_static_knowledge('../outside.md', max_chars=None)['ok']
    assert len(static_knowledge.read_static_knowledge('rules.md')['content']) == static_knowledge.MAX_FILE_CHARS
    rebuilt = request('memory.index_rebuild.v1', {})['result']
    assert rebuilt['documents_indexed'] == 1 and rebuilt['chunks_indexed'] >= 1
    found = knowledge_index.search_knowledge_base('铁血规则')
    assert found['ok'] and any(row['source'] == 'rules.md' for row in found['results'])
    native = request('memory.legacy_native_search.v1', {'content': '铁血规则', 'mode': 'hybrid'})['result']
    assert native['status']['called'] and native['status']['hit']
    assert any(row['source'] == 'rules.md' and '审核' in row['cleaned_snippet'] for row in native['context'])
    assert knowledge_index._clean_knowledge_snippet('# 标题\n内容有效')[0] == '内容有效'
    prepared = request('memory.legacy_answer_prepare.v1', {
        'content': '铁血规则是什么', 'normalized': '铁血规则是什么', 'context': native['context'],
        'config': {'max_draft_chars': 100}, 'source_facts_enabled': True, 'answer_draft_enabled': True,
    })['result']
    assert prepared['source_facts'][0]['source'] == 'rules.md'
    assert 'rules' in prepared['answer_draft'] and len(prepared['answer_draft']) <= 100
    checked = request('memory.legacy_answer_validate.v1', {
        'content': '铁血规则是什么', 'context': native['context'], 'source_facts': prepared['source_facts'], 'reply': '可能指动漫',
    })['result']
    assert '没有正确引用' in checked['reply']
    assert any(event['event_type'] == 'knowledge_rewrite_rejected' for event in checked['events'])
    checked = request('memory.legacy_answer_validate.v1', {
        'content': '铁血规则是什么', 'context': native['context'], 'source_facts': prepared['source_facts'], 'reply': 'rules 中有审核规则',
    })['result']
    assert checked['reply'] == 'rules 中有审核规则'
    assert any(event['event_type'] == 'knowledge_answer_validated' for event in checked['events'])
    monkeypatch.setattr(manager_core, '_log', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(manager_core, 'load_config', lambda: {'knowledge_base': {'mode': 'qqagent_inject'}})
    monkeypatch.setattr(manager_core, 'request_plugin_decision', lambda _plugin, operation, payload: request(operation, payload))
    reply, listing_events = manager_core.build_knowledge_base_listing_reply('知识库有哪些内容')
    assert reply == listing['reply'] and listing_events == listing['events']
    native_context, native_events, native_status = manager_core._kb_native_search_context('铁血规则')
    assert native_context == native['context'] and native_status['hit']
    assert any(event['event_type'] == 'qqma_knowledge_search_hit' for event in native_events)
    context, _events, _version = manager_core.build_knowledge_context('铁血规则是什么')
    assert any(row.get('source') == 'rules.md' and '审核' in row.get('snippet', '') for row in context)
    sent = []
    monkeypatch.setattr(manager_core, 'generate_llm_reply', lambda payload, _timeout: sent.append(payload) or {'reply': '可能指动漫', 'backend_used': 'test'})
    reply, events = manager_core.generate_reply('铁血规则是什么', [], 'u1', '')
    assert sent[0]['source_facts'] and sent[0]['answer_draft']
    assert '没有正确引用' in reply
    assert any(event['event_type'] == 'knowledge_rewrite_rejected' for event in events)
    monkeypatch.setattr(manager_core, 'load_config', lambda: {'knowledge_base': {'mode': 'qqagent_vector_retrieval'}})
    vector_context, _events, version = manager_core.build_knowledge_context('铁血规则')
    assert version == 'qqagent-vector' and any(row.get('source') == 'rules.md' for row in vector_context)
    monkeypatch.setattr(manager_core, 'request_plugin_decision', lambda *_args, **_kwargs: None)
    assert manager_core.build_knowledge_context('铁血规则') == ([], [], 'unavailable')
    monkeypatch.setattr(manager_core, 'rebuild_knowledge_manifest', lambda: (_ for _ in ()).throw(AssertionError('disabled plugin must not rebuild')))
    reply, _events = manager_core.generate_reply('重建知识库索引', [], manager_core.MASTER_USER_ID, '')
    assert '不可用' in reply


def test_legacy_manager_dialogue_does_not_write_retired_memory(monkeypatch) -> None:
    from qq_agent_service.app import manager_core

    monkeypatch.setattr(manager_core, 'load_config', lambda: {'knowledge_base': {'mode': 'native_tool'}})
    monkeypatch.setattr(manager_core, '_knowledge_trigger_details', lambda _content: {'triggered': False})
    monkeypatch.setattr(manager_core, 'generate_llm_reply', lambda _payload, _timeout: {'reply': 'ok', 'backend_used': 'test'})
    monkeypatch.setattr(Path, 'write_text', lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('unexpected memory file write')))
    reply, events = manager_core.generate_reply('你好', [{'content': '历史对话'}] * 40, 'u1', '')
    assert reply == 'ok'
    assert not any(event['event_type'] == 'long_term_memory_periodic_update' for event in events)


def test_disabled_memory_scope_does_not_intercept_group_dialogue(monkeypatch) -> None:
    from qq_agent_service.app import manager_core

    plugin = MemoryPlugin(config={'scope': {'default': 'disabled', 'enabled_groups': ['enabled'], 'disabled_groups': ['disabled']}})
    def dispatch(_plugin, operation, payload):
        return plugin.on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': operation, '_qqa_internal_payload': payload,
        })).to_legacy()['decision']
    monkeypatch.setattr(manager_core, 'request_plugin_decision', dispatch)
    monkeypatch.setattr(manager_core, 'load_config', lambda: {'knowledge_base': {'mode': 'native_tool'}})
    monkeypatch.setattr(manager_core, 'is_feature_enabled', lambda *_args: False)
    monkeypatch.setattr(manager_core, '_knowledge_trigger_details', lambda _content: {'triggered': True, 'mode': 'test', 'matched_terms': []})
    calls = []
    monkeypatch.setattr(manager_core, 'generate_llm_reply', lambda payload, _timeout: calls.append(payload) or {'reply': 'ok', 'backend_used': 'test'})
    reply, events = manager_core.generate_reply('铁血军团是什么', [], 'u1', 'disabled')
    assert reply == 'ok' and len(calls) == 1
    assert not any(event['event_type'] == 'knowledge_feature_denied' for event in events)
    assert calls[0]['knowledge_context'] == [] and calls[0]['knowledge_memory_miss'] is False
    reply, _events = manager_core.generate_reply('重建知识库索引', [], 'u1', 'disabled')
    assert reply == 'ok' and len(calls) == 2 and calls[1]['task_type'] == 'chat'
    reply, events = manager_core.generate_reply('铁血军团是什么', [], 'u1', 'enabled')
    assert '未开启知识库' in reply and len(calls) == 2
    assert any(event['event_type'] == 'knowledge_feature_denied' for event in events)


def test_generic_observation_survives_without_retired_tool_fields() -> None:
    observation = _sanitize_manager_tool_observation({
        'memory_search_called': True,
        'memory_get_called': False,
        'memory_hit': True,
        'knowledge_hit': True,
        'tool_names': ['web_search', 'custom_current_tool'],
        'tool_call_count': 2,
        'knowledge_sources': ['knowledge_base/legion/rules.md'],
        'tool_arguments': [{'tool_name': 'web_search', 'args': {'source': 'knowledge_base/legion/rules.md'}}],
        'execution_trace_present': True,
        'tool_summary_present': True,
        'system_tools_visible': True,
    })
    assert observation['tool_names'] == ['web_search', 'custom_current_tool']
    assert observation['knowledge_sources'] == ['knowledge_base/legion/rules.md']
    assert observation['knowledge_hit'] is True
    assert all(identifier + '_called' not in observation for identifier in RETIRED_IDENTIFIERS)

    runtime = runtime_from_events([{'event_type': 'manager_tool_observation', 'payload': observation}], 'chat', False)
    assert runtime['manager_tools']['tool_names'] == ['web_search', 'custom_current_tool']
    assert runtime['manager_tools']['knowledge_hit'] is True
    assert all(identifier + '_called' not in runtime['manager_tools'] for identifier in RETIRED_IDENTIFIERS)


def test_worker_keeps_generic_tool_and_source_observation() -> None:
    script = '''
import { extractManagerToolObservation } from './qq_agent_service/node_helpers/openclaw_gateway_worker.js';
const observation = extractManagerToolObservation({ result: { meta: {
  systemPromptReport: { tools: { entries: [{ name: 'web_search' }, { name: 'custom_current_tool' }] } },
  executionTrace: { toolCalls: [{ toolName: 'web_search', arguments: { source: 'knowledge_base/legion/rules.md' } }] }
} } });
const retired = [['knowledge', 'base', 'search'].join('_'), ['knowledge', 'base', 'read'].join('_')];
if (!observation.system_tools_visible || observation.tool_call_count !== 1 || !observation.tool_names.includes('web_search') || !observation.tool_names.includes('custom_current_tool') || observation.knowledge_sources[0] !== 'knowledge_base/legion/rules.md' || observation.knowledge_hit !== true || retired.some((name) => Object.hasOwn(observation, `${name}_called`))) process.exit(1);
process.stdout.write(JSON.stringify(observation));
'''
    result = subprocess.run(['node', '--input-type=module', '--eval', script], cwd=ROOT, text=True, capture_output=True, check=True)
    assert json.loads(result.stdout)['tool_call_count'] == 1


def main() -> None:
    test_retired_openclaw_knowledge_tool_identifiers_are_absent_from_active_runtime()
    test_static_knowledge_interface_is_explicitly_not_an_openclaw_tool()
    test_static_knowledge_is_reached_through_memory_plugin_operations()
    test_generic_observation_survives_without_retired_tool_fields()
    test_worker_keeps_generic_tool_and_source_observation()
    print('OK: retired OpenClaw knowledge-tool cleanup verified')


if __name__ == '__main__':
    main()
