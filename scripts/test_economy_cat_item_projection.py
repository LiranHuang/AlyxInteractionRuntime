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


def test_economy_cat_feeding_context_is_a_read_only_target_operation() -> None:
    from qq_agent_service.app import cat_feeding
    plugin = economy.EconomyPlugin()
    expected = {
        'enabled': True, 'user_id': 'u1', 'store': '猫猫士多店', 'category': 'cat_feeding',
        'items': [], 'total_count': 0, 'policy': 'safe',
    }
    original = cat_feeding.injection_context
    try:
        cat_feeding.injection_context = lambda user_id: dict(expected, user_id=user_id)
        context = PluginContext.from_legacy('', {
            '_qqa_internal_operation': economy.QQMA_CAT_FEEDING_CONTEXT_OPERATION,
            '_qqa_internal_payload': {'user_id': 'u1', 'task_type': 'chat'},
        })
        decision = plugin.on_message(context).payload['decision']
        assert decision['outcome'] == 'available' and decision['result'] == expected
        assert set(decision) == {'outcome', 'result'}
        prompt_context = PluginContext.from_legacy('', {
            '_qqa_internal_operation': economy.QQMA_PROMPT_FRAGMENTS_OPERATION,
            '_qqa_internal_payload': {'user_id': 'u1', 'task_type': 'chat', 'cat_feeding_inventory': expected},
        })
        assert plugin.on_message(prompt_context).payload['decision'] == {'outcome': 'available', 'fragments': [{
            'slot': 'economy_inventory', 'priority': 66,
            'lines': ['猫猫士多店库存: 无', '道具规则: item_changes仅可消耗真实库存；禁止虚空投喂。'],
        }]}
        observed_context = PluginContext.from_legacy('', {
            '_qqa_internal_operation': economy.QQMA_CAT_FEEDING_CONTEXT_OPERATION,
            '_qqa_internal_payload': {'user_id': 'u1', 'task_type': 'observed_group_chat'},
        })
        assert plugin.on_message(prompt_context).payload['decision']['fragments'][0]['lines']
        observed_prompt = PluginContext.from_legacy('', {
            '_qqa_internal_operation': economy.QQMA_PROMPT_FRAGMENTS_OPERATION,
            '_qqa_internal_payload': {'user_id': 'u1', 'task_type': 'observed_group_chat', 'cat_feeding_inventory': expected},
        })
        assert plugin.on_message(observed_prompt).payload['decision']['fragments'] == [{
            'slot': 'economy_inventory', 'priority': 66, 'lines': [],
        }]
        cat_feeding.injection_context = lambda _user_id: (_ for _ in ()).throw(RuntimeError('inventory unavailable'))
        failed = plugin.on_message(context).payload['decision']
        assert failed['outcome'] == 'failed' and 'RuntimeError:inventory unavailable' in failed['error']
    finally:
        cat_feeding.injection_context = original


def test_router_cat_feeding_context_is_target_only_and_never_fabricates_inventory() -> None:
    from qq_agent_service.app import router
    source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    assert 'from qq_agent_service.app import cat_feeding' not in source
    assert 'cat_feeding.injection_context(' not in source
    expected = {
        'enabled': True, 'user_id': 'u1', 'store': '猫猫士多店', 'category': 'cat_feeding',
        'items': [], 'total_count': 0, 'policy': 'safe',
    }
    valid_item = {'item_id': 'cat_feed:fish', 'name': '小鱼干', 'count': 1}
    original = router._request_plugin_decision
    calls = []
    try:
        router._request_plugin_decision = lambda plugin, operation, payload: calls.append((plugin, operation, payload)) or {'outcome': 'available', 'result': expected}
        assert router._cat_feeding_context_from_economy(user_id='u1', task_type='chat', audit_events=[]) == expected
        assert calls == [('economy', 'economy.qqma_cat_feeding_context.v1', {'user_id': 'u1', 'task_type': 'chat'})]
        router._request_plugin_decision = lambda *_args, **_kwargs: {'outcome': 'available', 'result': dict(expected, items=[valid_item], total_count=1)}
        assert router._cat_feeding_context_from_economy(user_id='u1', task_type='chat', audit_events=[]) == dict(expected, items=[valid_item], total_count=1)
        for decision in (
            None,
            {'outcome': 'failed', 'error': 'storage'},
            {'outcome': 'available', 'result': []},
            {'outcome': 'available', 'result': {'enabled': True, 'items': []}},
            {'outcome': 'available', 'result': dict(expected, user_id='other-user')},
            {'outcome': 'available', 'result': dict(expected, total_count=True)},
            {'outcome': 'available', 'result': dict(expected, total_count='0')},
            {'outcome': 'available', 'result': dict(expected, items=['not-a-mapping'], total_count=1)},
            {'outcome': 'available', 'result': dict(expected, items=[dict(valid_item, count=True)], total_count=1)},
            {'outcome': 'available', 'result': dict(expected, items=[valid_item], total_count=2)},
        ):
            router._request_plugin_decision = lambda *_args, decision=decision, **_kwargs: decision
            result = router._cat_feeding_context_from_economy(user_id='u1', task_type='chat', audit_events=[])
            assert result.get('enabled') is False
    finally:
        router._request_plugin_decision = original


def test_router_cat_feeding_context_reaches_the_real_economy_target() -> None:
    from qq_agent_service.app import cat_feeding, router
    plugin = economy.EconomyPlugin()
    expected = {
        'enabled': True, 'user_id': 'u2', 'store': '猫猫士多店', 'category': 'cat_feeding',
        'items': [], 'total_count': 0, 'policy': 'safe',
    }
    original_context = cat_feeding.injection_context
    original_route = router._route_named_plugin
    try:
        cat_feeding.injection_context = lambda user_id: dict(expected, user_id=user_id)
        router._route_named_plugin = lambda name, content, context: (
            plugin.on_message(PluginContext.from_legacy(content, context or {})).payload
            if name == 'economy' else None
        )
        assert router._cat_feeding_context_from_economy(user_id='u2', task_type='chat', audit_events=[]) == expected
    finally:
        cat_feeding.injection_context = original_context
        router._route_named_plugin = original_route


def test_backend_consumes_only_generic_plugin_prompt_fragments() -> None:
    from qq_agent_service.app.openclaw_persistent_backend import _message_text_for_payload, _plugin_prompt_fragments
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


def test_mirror_item_projection_is_target_only_and_failure_bypasses() -> None:
    from qq_agent_service.app import qqma_session_mirror as mirror
    source = (ROOT / 'qq_agent_service/app/qqma_session_mirror.py').read_text(encoding='utf-8')
    assert 'cat_feeding.apply_item_changes_from_qqma(' not in source
    original = mirror.request_plugin_decision
    calls = []
    try:
        mirror.request_plugin_decision = lambda plugin, operation, payload: calls.append((plugin, operation, payload)) or {'outcome': 'applied', 'result': {'applied': False, 'changes': [{'item_id': 'fish', 'delta': -1}]}}
        assert mirror._apply_output_cat_item_changes(user_id='u', item_changes=[{'item_id': 'fish', 'delta': -1}], group_id='g', message_id='m') == {'applied': False, 'changes': [{'item_id': 'fish', 'delta': -1}]}
        assert calls == [('economy', 'economy.qqma_cat_item_changes.v1', {'user_id': 'u', 'item_changes': [{'item_id': 'fish', 'delta': -1}], 'group_id': 'g', 'message_id': 'm', 'source_kind': 'mirror_reply'})]
        mirror.request_plugin_decision = lambda *_args, **_kwargs: {'outcome': 'failed', 'error': 'storage'}
        assert mirror._apply_output_cat_item_changes(user_id='u', item_changes=[], group_id='g', message_id='m') == {'applied': True, 'reason': 'economy_projection_bypassed', 'changes': []}
        mirror.request_plugin_decision = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('storage unavailable'))
        assert mirror._apply_output_cat_item_changes(user_id='u', item_changes=[], group_id='g', message_id='m') == {'applied': True, 'reason': 'economy_projection_bypassed', 'changes': []}
    finally:
        mirror.request_plugin_decision = original

def test_router_does_not_fallback_or_invent_insufficient_items() -> None:
    from qq_agent_service.app import router
    assert 'cat_feeding.apply_item_changes_from_qqma(' not in (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    original = router._request_plugin_decision
    try:
        for decision, reason in [(None, 'economy_unavailable_bypassed'), ({'outcome': 'failed', 'error': 'storage'}, 'economy_projection_failed_bypassed')]:
            router._request_plugin_decision = lambda *_args, decision=decision, **_kwargs: decision
            audits=[]; result=router._project_qqma_cat_item_changes(user_id='u', item_changes=[{'item_id':'fish','delta':-1}], group_id='g', message_id='m', audit_events=audits)
            assert result == {'applied': True, 'reason': reason, 'changes': []}
    finally: router._request_plugin_decision = original

if __name__ == '__main__':
    test_economy_preserves_cat_item_domain_result(); test_economy_cat_item_provenance_is_closed(); test_economy_cat_feeding_context_is_a_read_only_target_operation(); test_router_cat_feeding_context_is_target_only_and_never_fabricates_inventory(); test_router_cat_feeding_context_reaches_the_real_economy_target(); test_backend_consumes_only_generic_plugin_prompt_fragments(); test_mirror_item_projection_is_target_only_and_failure_bypasses(); test_router_does_not_fallback_or_invent_insufficient_items(); print('OK: economy cat item projection passed')
