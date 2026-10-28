#!/usr/bin/env python3
from __future__ import annotations
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path: sys.path.insert(0, str(ROOT))
from plugins.economy import plugin as economy
from qqa_plugin_sdk import PluginContext

def test_economy_preserves_cat_item_domain_result() -> None:
    plugin = economy.EconomyPlugin(); original = plugin.qqma_cat_item_changes
    expected = {'applied': False, 'reason': 'insufficient_items', 'changes': [{'item_id': 'fish', 'delta': -1}]}
    calls = []
    try:
        plugin.qqma_cat_item_changes = lambda **kwargs: calls.append(kwargs) or dict(expected)
        context = PluginContext.from_legacy('', {'_qqa_internal_operation': economy.QQMA_CAT_ITEM_CHANGES_OPERATION, '_qqa_internal_payload': {'user_id': 'u1', 'item_changes': expected['changes'], 'source_kind': 'mirror_reply'}})
        assert plugin.on_message(context).payload['decision'] == {'outcome': 'applied', 'result': expected}
        assert calls == [{'user_id': 'u1', 'item_changes': expected['changes'], 'source_kind': 'mirror_reply'}]
    finally: plugin.qqma_cat_item_changes = original


def test_economy_cat_item_provenance_is_closed() -> None:
    from qq_agent_service.app import cat_feeding
    plugin = economy.EconomyPlugin()
    original = cat_feeding.apply_item_changes_from_qqma
    calls = []
    try:
        cat_feeding.apply_item_changes_from_qqma = lambda user_id, item_changes, *, source: calls.append((user_id, item_changes, source)) or {'applied': True, 'changes': []}
        plugin.qqma_cat_item_changes(user_id='u1', item_changes=[], source_kind='direct_reply')
        plugin.qqma_cat_item_changes(user_id='u2', item_changes=[], source_kind='mirror_reply')
        try:
            plugin.qqma_cat_item_changes(user_id='u3', item_changes=[], source_kind='untrusted')
        except ValueError as exc:
            assert str(exc) == 'invalid_cat_item_source_kind'
        else:
            raise AssertionError('invalid source kind was accepted')
    finally:
        cat_feeding.apply_item_changes_from_qqma = original
    assert calls == [
        ('u1', [], 'qqma_direct_reply'),
        ('u2', [], 'qqma_mirror_reply'),
    ]


def test_economy_output_stage_owns_cat_store_wording() -> None:
    from qq_agent_service.app import cat_feeding
    plugin = economy.EconomyPlugin()
    original_wording = cat_feeding.canonicalize_cat_store_terms
    original_changes = plugin.qqma_cat_item_changes
    try:
        cat_feeding.canonicalize_cat_store_terms = lambda text: f'canonical:{text}'
        plugin.qqma_cat_item_changes = lambda **_kwargs: {'applied': True, 'changes': []}
        result = plugin.qqma_output_cat_items({
            'state': {'reply': '去猫猫商店', 'metadata': {}, 'audit_events': [], 'media': [], 'delivery_effects': []},
            'context': {'actor_user_id': 'u1', 'group_id': 'g1', 'message_id': 'm1'},
        })
        assert result['reply'] == 'canonical:去猫猫商店'
    finally:
        cat_feeding.canonicalize_cat_store_terms = original_wording
        plugin.qqma_cat_item_changes = original_changes


def test_economy_context_enrichment_is_read_only_and_reuses_one_snapshot() -> None:
    from qq_agent_service.app import cat_feeding
    plugin = economy.EconomyPlugin()
    expected = {
        'enabled': True, 'user_id': 'u1', 'store': '猫猫士多店', 'category': 'cat_feeding',
        'items': [], 'total_count': 0, 'policy': 'safe',
    }
    original = cat_feeding.injection_context
    calls = []
    try:
        cat_feeding.injection_context = lambda user_id: calls.append(user_id) or dict(expected, user_id=user_id)
        context = PluginContext.from_legacy('', {
            '_qqa_internal_operation': economy.QQMA_PROMPT_CONTEXT_OPERATION,
            '_qqa_internal_payload': {'user_id': 'u1', 'task_type': 'chat'},
        })
        decision = plugin.on_message(context).payload['decision']
        assert decision == {
            'outcome': 'available', 'context': expected,
            'worker_context': {'cat_feeding_inventory': expected},
        }
        assert calls == ['u1']
        prompt_context = PluginContext.from_legacy('', {
            '_qqa_internal_operation': economy.QQMA_PROMPT_FRAGMENTS_OPERATION,
            '_qqa_internal_payload': {'user_id': 'u1', 'task_type': 'chat', 'plugin_contexts': {'economy': expected}},
        })
        assert plugin.on_message(prompt_context).payload['decision'] == {'outcome': 'available', 'fragments': [{
            'slot': 'economy_inventory', 'priority': 66,
            'lines': ['猫猫士多店库存: 无', '道具规则: item_changes仅可消耗真实库存；禁止虚空投喂。'],
        }]}
        observed_context = PluginContext.from_legacy('', {
            '_qqa_internal_operation': economy.QQMA_PROMPT_CONTEXT_OPERATION,
            '_qqa_internal_payload': {'user_id': 'u1', 'task_type': 'observed_group_chat'},
        })
        assert plugin.on_message(observed_context).payload['decision'] == {
            'outcome': 'available', 'context': {}, 'worker_context': {},
        }
        assert calls == ['u1']
        tick_context = PluginContext.from_legacy('', {
            '_qqa_internal_operation': economy.QQMA_PROMPT_CONTEXT_OPERATION,
            '_qqa_internal_payload': {'user_id': '', 'task_type': 'group_proactive_topic'},
        })
        assert plugin.on_message(tick_context).payload['decision'] == {
            'outcome': 'available', 'context': {}, 'worker_context': {},
        }
        assert calls == ['u1']
        assert plugin.on_message(prompt_context).payload['decision']['fragments'][0]['lines']
        observed_prompt = PluginContext.from_legacy('', {
            '_qqa_internal_operation': economy.QQMA_PROMPT_FRAGMENTS_OPERATION,
            '_qqa_internal_payload': {'user_id': 'u1', 'task_type': 'observed_group_chat', 'plugin_contexts': {'economy': expected}},
        })
        assert plugin.on_message(observed_prompt).payload['decision']['fragments'] == [{
            'slot': 'economy_inventory', 'priority': 66, 'lines': [],
        }]
        cat_feeding.injection_context = lambda _user_id: (_ for _ in ()).throw(RuntimeError('inventory unavailable'))
        failed = plugin.on_message(context).payload['decision']
        assert failed['outcome'] == 'failed' and 'RuntimeError:inventory unavailable' in failed['error']
    finally:
        cat_feeding.injection_context = original


def test_generic_context_collector_routes_economy_once_and_isolates_malformed_receipts() -> None:
    from qq_agent_service.app.plugin_dispatch import collect_qqma_prompt_context
    plugin = economy.EconomyPlugin()
    expected = {
        'enabled': True, 'user_id': 'u1', 'store': '猫猫士多店', 'category': 'cat_feeding',
        'items': [], 'total_count': 0, 'policy': 'safe',
    }
    calls = []
    original = plugin.qqma_cat_feeding_context
    try:
        plugin.qqma_cat_feeding_context = lambda *, user_id: dict(expected, user_id=user_id)
        class Runtime:
            @staticmethod
            def qqma_prompt_context_enrichers():
                return [{'plugin': 'economy', 'operation': economy.QQMA_PROMPT_CONTEXT_OPERATION, 'worker_context_keys': ['cat_feeding_inventory']}]
            @staticmethod
            def dispatch_named_legacy(name, content, context):
                calls.append((name, context))
                return plugin.on_message(PluginContext.from_legacy(content, context or {})).payload
        contexts, worker = collect_qqma_prompt_context({'user_id': 'u1', 'task_type': 'chat'}, runtime=Runtime())
        assert contexts == {'economy': expected}
        assert worker == {'cat_feeding_inventory': expected}
        assert len(calls) == 1
        valid_item = {'item_id': 'cat_feed:fish', 'name': '小鱼干', 'count': 1}
        invalid_snapshots = (
            dict(expected, user_id='other-user'),
            {'enabled': True, 'user_id': 'u1'},
            dict(expected, total_count=True),
            dict(expected, total_count='0'),
            dict(expected, items=['not-a-mapping'], total_count=1),
            dict(expected, items=[dict(valid_item, count=True)], total_count=1),
            dict(expected, items=[valid_item], total_count=2),
        )
        for snapshot in invalid_snapshots:
            plugin.qqma_cat_feeding_context = lambda *, user_id, snapshot=snapshot: snapshot
            assert collect_qqma_prompt_context({'user_id': 'u1', 'task_type': 'chat'}, runtime=Runtime()) == ({}, {})
            prompt = plugin.on_message(PluginContext.from_legacy('', {
                '_qqa_internal_operation': economy.QQMA_PROMPT_FRAGMENTS_OPERATION,
                '_qqa_internal_payload': {'user_id': 'u1', 'task_type': 'chat', 'plugin_contexts': {'economy': snapshot}},
            })).payload['decision']
            assert prompt == {'outcome': 'available', 'fragments': []}
    finally:
        plugin.qqma_cat_feeding_context = original
    malformed = collect_qqma_prompt_context(
        {'user_id': 'u1'},
        runtime=type('Runtime', (), {'qqma_prompt_context_enrichers': staticmethod(lambda: [{'plugin': 'economy', 'operation': 'economy.qqma_prompt_context.v1', 'worker_context_keys': ['cat_feeding_inventory']}]), 'dispatch_named_legacy': staticmethod(lambda *_args: {'decision': {'outcome': 'available', 'context': {}, 'worker_context': {'session_key': 'forbidden'}}})})(),
    )
    assert malformed == ({}, {})


def test_context_enrichment_manifest_is_closed_and_worker_keys_are_unique() -> None:
    from qqa_core.plugin_host import PluginHost
    from qqa_plugin_sdk import PluginManifest
    host = PluginHost(manifests=[
        PluginManifest.from_dict({
            'name': 'economy', 'module': 'plugins.economy.plugin', 'enabled': True,
            'qqma_prompt_context_enrichment': {
                'operation': 'economy.qqma_prompt_context.v1',
                'worker_context_keys': ['cat_feeding_inventory'],
            },
        }),
        PluginManifest.from_dict({
            'name': 'duplicate', 'module': 'plugins.duplicate.plugin', 'enabled': True,
            'qqma_prompt_context_enrichment': {
                'operation': 'duplicate.qqma_prompt_context.v1',
                'worker_context_keys': ['cat_feeding_inventory'],
            },
        }),
        PluginManifest.from_dict({
            'name': 'reserved', 'module': 'plugins.reserved.plugin', 'enabled': True,
            'qqma_prompt_context_enrichment': {
                'operation': 'reserved.qqma_prompt_context.v1',
                'worker_context_keys': ['session_key'],
            },
        }),
    ])
    assert host.qqma_prompt_context_enrichers() == [{
        'plugin': 'economy', 'operation': 'economy.qqma_prompt_context.v1',
        'worker_context_keys': ['cat_feeding_inventory'], 'priority': 100,
        'manifest_position': 0,
    }]


def test_backend_consumes_only_generic_plugin_prompt_fragments() -> None:
    from qq_agent_service.app.openclaw_persistent_backend import _message_text_for_payload, _plugin_prompt_fragments, _plugin_worker_context
    backend_source = (ROOT / 'qq_agent_service/app/openclaw_persistent_backend.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app import cat_feeding' not in backend_source
    assert 'cat_feeding.injection_lines(' not in backend_source
    assert 'def _cat_feeding_inventory_lines(' not in backend_source
    assert "slot='relationship'" not in backend_source
    payload = {'plugin_prompt_fragments': [
        {'slot': 'economy_inventory', 'priority': 66, 'lines': ['猫猫士多店库存: 小鱼干×1', '道具规则: item_changes仅可消耗真实库存；禁止虚空投喂。'], 'owner': 'economy', 'manifest_position': 1},
        {'slot': 'other', 'priority': 20, 'lines': ['kept'], 'owner': 'other', 'manifest_position': 2},
    ]}
    assert [fragment['slot'] for fragment in _plugin_prompt_fragments(payload)] == ['other', 'economy_inventory']
    collision_payload = {
        'task_type': 'chat', 'current_user_message': '测试动态片段命名隔离',
        'current_speaker': {'user_id': 'u1', 'group_id': 'g1'},
        'plugin_prompt_fragments': [
            {'slot': 'relationship', 'priority': 66, 'lines': ['插件关系块'], 'owner': 'future_plugin', 'manifest_position': 1},
            {'slot': 'current_message', 'priority': 67, 'lines': ['插件当前消息块'], 'owner': 'future_plugin_2', 'manifest_position': 2},
        ],
    }
    from unittest.mock import patch
    with patch('qq_agent_service.app.openclaw_persistent_backend._qqma_memory_v2_context_lines', return_value=[]):
        rendered = _message_text_for_payload(collision_payload)
    assert '插件关系块' in rendered and '插件当前消息块' in rendered
    blocks = collision_payload['_prompt_plan']['blocks']
    assert any(block['block_id'] == 'plugin:relationship' for block in blocks)
    assert any(block['block_id'] == 'plugin:current_message' for block in blocks)
    assert _plugin_worker_context({'plugin_worker_context': {
        'cat_feeding_inventory': {'enabled': True}, 'session_key': 'must_not_override',
    }}) == {'cat_feeding_inventory': {'enabled': True}}
    assert 'def _cat_feeding_context_from_economy(' not in (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')


def test_mirror_item_projection_is_target_only_and_failure_bypasses() -> None:
    from qq_agent_service.app import qqma_session_mirror as mirror
    source = (ROOT / 'qq_agent_service/app/qqma_session_mirror.py').read_text(encoding='utf-8')
    assert 'cat_feeding.apply_item_changes_from_qqma(' not in source
    assert '_apply_output_cat_item_changes' not in source
    original = mirror.run_qqma_output_postprocessors
    calls = []
    try:
        def postprocess(state, context):
            calls.append((state, context))
            return {
                **state,
                'audit_events': [{'event_type': 'economy_item_change_applied', 'payload': {'item_id': 'fish'}}],
            }

        mirror.run_qqma_output_postprocessors = postprocess
        reply, metadata, events, effects = mirror._postprocess_final_output(
            {'text': 'received'},
            {'scene': 'group', 'group_id': 'g', 'user_id': 'u', 'route_key': 'route'},
            {'task_type': 'chat'}, output_id='out', output_type='final', terminal_run_id='run', timestamp_ms=1,
        )
        assert reply == 'received' and metadata.get('reason') == '' and effects == []
        assert events == [{'event_type': 'economy_item_change_applied', 'payload': {'item_id': 'fish'}}]
        assert len(calls) == 1
        assert calls[0][1]['source_kind'] == 'mirror_reply'
        assert calls[0][1]['actor_user_id'] == 'u'

        mirror.run_qqma_output_postprocessors = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('storage unavailable'))
        reply, metadata, events, effects = mirror._postprocess_final_output(
            {'text': 'received'},
            {'scene': 'group', 'group_id': 'g', 'user_id': 'u', 'route_key': 'route'},
            {'task_type': 'chat'}, output_id='out', output_type='final', terminal_run_id='run', timestamp_ms=1,
        )
        assert reply == 'received' and metadata.get('reason') == '' and events == [] and effects == []
    finally:
        mirror.run_qqma_output_postprocessors = original

def test_router_does_not_fallback_or_invent_insufficient_items() -> None:
    from qq_agent_service.app import router
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert 'cat_feeding.apply_item_changes_from_qqma(' not in source
    assert not hasattr(router, '_project_qqma_cat_item_changes')

if __name__ == '__main__':
    test_economy_preserves_cat_item_domain_result(); test_economy_cat_item_provenance_is_closed(); test_economy_output_stage_owns_cat_store_wording(); test_economy_context_enrichment_is_read_only_and_reuses_one_snapshot(); test_generic_context_collector_routes_economy_once_and_isolates_malformed_receipts(); test_context_enrichment_manifest_is_closed_and_worker_keys_are_unique(); test_backend_consumes_only_generic_plugin_prompt_fragments(); test_mirror_item_projection_is_target_only_and_failure_bypasses(); test_router_does_not_fallback_or_invent_insufficient_items(); print('OK: economy cat item projection passed')
