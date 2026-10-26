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
    test_economy_preserves_cat_item_domain_result(); test_economy_cat_item_provenance_is_closed(); test_mirror_item_projection_is_target_only_and_failure_bypasses(); test_router_does_not_fallback_or_invent_insufficient_items(); print('OK: economy cat item projection passed')
