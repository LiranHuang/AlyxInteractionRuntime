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
    try:
        plugin.qqma_cat_item_changes = lambda **kwargs: dict(expected)
        context = PluginContext.from_legacy('', {'_qqa_internal_operation': economy.QQMA_CAT_ITEM_CHANGES_OPERATION, '_qqa_internal_payload': {'user_id': 'u1', 'item_changes': expected['changes']}})
        assert plugin.on_message(context).payload['decision'] == {'outcome': 'applied', 'result': expected}
    finally: plugin.qqma_cat_item_changes = original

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
    test_economy_preserves_cat_item_domain_result(); test_router_does_not_fallback_or_invent_insufficient_items(); print('OK: economy cat item projection passed')
