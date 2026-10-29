#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.memory.plugin import MemoryPlugin  # noqa: E402
from qqa_core.plugin_host import build_default_plugin_host  # noqa: E402
from qqa_plugin_sdk import PluginContext, PluginServices  # noqa: E402
from qq_agent_service.app import router as router  # noqa: E402


EXPECTED_ORDER = [
    'wotb', 'economy', 'arsenal', 'deer', 'niuniu', 'pocket_palou',
    'zombie', 'farm', 'team_match', 'title', 'comfyui_wai', 'soulx_singing', 'cosyvoice_tts', 'weekly_legion_report', 'multimodal_companion', 'meme_learning', 'memory',
    'all_members_counter', 'join_request_admin', 'group_card_audit',
    'ping', 'summarize', 'help', 'join_workflows', 'non_at_business', 'interaction_trigger', 'alyx_daily_welfare', 'persona_progression', 'moderation', 'startup_wake_notice', 'acl_admin',
]


class FakeMemoryService:
    def status(self) -> dict:
        return {
            'ok': True,
            'l2_active': {'row_count': 12},
            'l2_vector_index': {'fresh': True},
            'profiles': {'user_profile_v2_files': 3, 'group_profile_v2_files': 2},
        }

    def recall_l2(self, *, user_id: str, group_id: str = '', query: str, top_k: int = 8, min_score: float = 0.0) -> dict:
        return {'items': [{'text': f'{query} recalled', 'score': 0.9}], 'top_k': top_k, 'min_score': min_score}

    def inspect_l2(self, *, user_id: str = '', group_id: str = '', status: str = 'active', limit: int = 20) -> dict:
        return {'items': [{'text': 'stable memory'}], 'limit': limit, 'status': status}

    def daily_audit(self, *, now: float) -> dict:
        return {'warnings': [], 'report_path': '/tmp/memory-audit.json'}


def _ctx(content: str = '记忆状态', user_id: str = '534612161') -> dict:
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': user_id,
        'self_id': '2267236706',
        'message_id': 'memory-plugin-test-1',
        'content': content,
    }


def test_configured_plugin_order() -> None:
    host = build_default_plugin_host(services=PluginServices())
    host.load()
    assert [loaded.name for loaded in host.plugins][: len(EXPECTED_ORDER)] == EXPECTED_ORDER


def test_memory_plugin_status_and_pass_behavior() -> None:
    plugin = MemoryPlugin(config={'owner_user_ids': ['534612161']}, services=PluginServices(memory=FakeMemoryService()))
    status = plugin.on_message(PluginContext.from_legacy('记忆状态', _ctx('记忆状态')))
    assert status.type.value == 'REPLY'
    assert status.plugin == 'memory'
    assert status.payload['memory_action'] == 'status'
    assert 'L2 active=12' in status.reply
    normal = plugin.on_message(PluginContext.from_legacy('普通聊天消息', _ctx('普通聊天消息')))
    assert normal.type.value == 'PASS'
    denied = plugin.on_message(PluginContext.from_legacy('记忆状态', _ctx('记忆状态', user_id='123')))
    assert denied.type.value == 'BLOCK'


def test_memory_plugin_recall_inspect_and_audit() -> None:
    plugin = MemoryPlugin(config={'owner_user_ids': ['534612161'], 'debug_top_k': 5, 'inspect_limit': 3}, services=PluginServices(memory=FakeMemoryService()))
    recall = plugin.on_message(PluginContext.from_legacy('记忆召回 Bosch 项目', _ctx('记忆召回 Bosch 项目')))
    assert recall.type.value == 'REPLY'
    assert recall.payload['memory_action'] == 'recall_l2'
    assert 'Bosch 项目 recalled' in recall.reply
    inspected = plugin.on_message(PluginContext.from_legacy('查看稳定记忆', _ctx('查看稳定记忆')))
    assert inspected.payload['memory_action'] == 'inspect_l2'
    audited = plugin.on_message(PluginContext.from_legacy('记忆审计', _ctx('记忆审计')))
    assert audited.payload['memory_action'] == 'daily_audit'


def test_plugin_host_routes_memory_through_canonical_chain() -> None:
    result = router._route_plugins('记忆状态', _ctx('记忆状态'))
    assert isinstance(result, dict)
    assert result.get('plugin') == 'memory'
    assert result.get('memory_action') in {'status', 'status_failed'}


def test_memory_admin_schema() -> None:
    plugin = MemoryPlugin(config={'owner_user_ids': ['534612161']}, services=PluginServices(memory=FakeMemoryService()))
    schema = plugin.admin_schema()
    assert schema['name'] == 'memory'
    assert any(action['key'] == 'debug_l2_recall' for action in schema['actions'])
    assert schema['status']['service'] == 'qqa_plugin_sdk.MemoryService'


def test_memory_plugin_owns_delivered_output_context() -> None:
    calls: list[tuple] = []
    original_group_memory = __import__('plugins.memory.plugin', fromlist=['append_group_memory']).append_group_memory
    original_group_recent = __import__('plugins.memory.plugin', fromlist=['record_group_recent_context']).record_group_recent_context
    try:
        import plugins.memory.plugin as module
        module.append_group_memory = lambda *args, **kwargs: calls.append(('memory', args, kwargs)) or True
        module.record_group_recent_context = lambda *args, **kwargs: calls.append(('recent', args, kwargs)) or True
        result = MemoryPlugin(services=PluginServices()).on_event({'event_type': 'air.outbound_delivered.v1', 'payload': {
            'scene': 'group', 'group_id': 'g1', 'user_id': 'bot', 'text': 'delivered', 'message_id': 'm1',
            'display_name': 'Alyx', 'sender_card': 'Alyx', 'nickname': 'Alyx',
        }})
    finally:
        import plugins.memory.plugin as module
        module.append_group_memory = original_group_memory
        module.record_group_recent_context = original_group_recent
    assert result.payload['outbound_context'] == {'outcome': 'success', 'wrote': True}
    assert calls[0][0] == 'memory' and calls[1][0] == 'recent'


def test_memory_plugin_owns_qqma_prompt_contribution() -> None:
    class PromptMemoryService:
        def assemble_front_prompt(self, **kwargs):
            assert kwargs['user_id'] == '42'
            return {
                'prompt_text': '【临时记忆】\n- remembered',
                'front_prompt': {
                    'l1_injected_message_refs': {'user_recent_context': ['100']},
                    'l1_image_source_facts': [{'type': 'qq_chat_image_path', 'path': '/tmp/recalled.jpg'}],
                },
            }

        def mark_l1_prompt_injected(self, **kwargs):
            assert kwargs['injected_refs'] == {'user_recent_context': ['100']}
            return {'user': 1, 'group': 0}

    plugin = MemoryPlugin(services=PluginServices(memory=PromptMemoryService()))
    result = plugin.on_message(PluginContext.from_legacy('', {
        '_qqa_internal_operation': 'memory.qqma_prompt_fragments.v1',
        '_qqa_internal_payload': {
            'task_type': 'chat', 'current_text': 'hello', 'message_id': '123', 'group_id': '',
            'current_speaker': {'user_id': '42', 'group_id': ''},
        },
    })).to_legacy()
    decision = result['decision']
    assert [item['slot'] for item in decision['fragments']] == ['memory_l1_l2_l3', 'memory_build']
    assert decision['source_facts'] == [{'type': 'qq_chat_image_path', 'path': '/tmp/recalled.jpg'}]


def test_memory_query_addressee_tracks_active_adapter_without_local_fallback(tmp_path) -> None:
    from types import SimpleNamespace
    from plugins.memory.assemble_qqma_memory_prompt import build_memory_recall_query_plan
    captured = []
    class Memory:
        def assemble_front_prompt(self, **kwargs):
            captured.append(kwargs['assistant_user_id'])
            return {'prompt_text': 'memory', 'front_prompt': {}}
    active = {'ids': {'10001'}}
    bridge = SimpleNamespace(self_user_ids=lambda: set(active['ids']))
    plugin = MemoryPlugin(services=PluginServices(memory=Memory(), framework=bridge))
    payload = {'task_type': 'chat', 'current_text': '你是谁', 'current_speaker': {'user_id': '10003', 'group_id': ''}}
    for identities, expected in [({'10001'}, '10001'), ({'10002'}, '10002'), (set(), ''), ({'10001', '10002'}, '')]:
        active['ids'] = identities
        assert plugin.qqma_prompt_contributions(payload)['outcome'] == 'available'
        assert captured[-1] == expected
        plan = build_memory_recall_query_plan(user_id=None, group_id='', current_text='你是谁', l1_packet={},
            profile_root=tmp_path, alias_index_path=tmp_path / 'absent.json', use_llm_query_rewrite=False, assistant_user_id=expected)
        assert plan['addressed_agent_identity_packet']['agent_id'] == expected


def test_memory_plugin_adds_optional_tick_recall_without_owning_batch_context() -> None:
    class TickMemoryService:
        def assemble_tick_prompt(self, **kwargs):
            assert kwargs['group_id'] == '314'
            assert kwargs['task_type'] == 'group_proactive_topic'
            assert kwargs['batch_message_ids'] == ['100']
            return {
                'prompt_text': '【临时记忆】\n- tick context',
                'recall_prompt_text': '【稳定记忆】\n- recalled context\n【长期记忆】\n- 无',
                'l1_injected_message_refs': ['100'],
                'l1_image_source_facts': [{'type': 'qq_chat_image_path', 'path': '/tmp/tick.jpg'}],
            }

        def mark_l1_prompt_injected(self, **kwargs):
            assert kwargs == {
                'user_id': '', 'group_id': '314',
                'injected_refs': {'group_recent_context': ['100']},
            }
            return {'user': 0, 'group': 1}

    plugin = MemoryPlugin(services=PluginServices(memory=TickMemoryService()))
    decision = plugin.on_message(PluginContext.from_legacy('', {
        '_qqa_internal_operation': 'memory.qqma_prompt_fragments.v1',
        '_qqa_internal_payload': {
            'task_type': 'group_proactive_topic', 'current_text': 'topic',
            'group': {'group_id': '314'}, 'group_recent_context': {'group_id': '314'},
            'batch_message_ids': ['100'],
        },
    })).to_legacy()['decision']
    assert decision['fragments'] == [{
        'slot': 'memory_tick', 'priority': 30,
        'lines': ['【稳定记忆】', '- recalled context', '【长期记忆】', '- 无'],
    }]
    assert 'source_facts' not in decision


if __name__ == '__main__':
    test_configured_plugin_order()
    test_memory_plugin_status_and_pass_behavior()
    test_memory_plugin_recall_inspect_and_audit()
    test_plugin_host_routes_memory_through_canonical_chain()
    test_memory_admin_schema()
    test_memory_plugin_owns_delivered_output_context()
    test_memory_plugin_owns_qqma_prompt_contribution()
    test_memory_plugin_adds_optional_tick_recall_without_owning_batch_context()
    print('OK: memory plugin verified')
