#!/usr/bin/env python3
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'qq_agent_service')]
from qq_agent_service.app import group_identity_gate as gate

def main():
    original_route, original_load, original_cache = gate._load_json, gate._load_bindings_bucket, gate._cache_path
    calls = []
    class Cache:
        def exists(self): return False
        def write_text(self, *_args, **_kwargs): calls.append('cache_write')
    try:
        gate._load_json = lambda *_args: {}
        gate._load_bindings_bucket = lambda: {'u1': {'nickname': 'Alpha'}}
        gate._cache_path = lambda _gid: Cache()
        from qq_agent_service.app import router
        original_dispatch = router._route_named_plugin
        def dispatch(name, _content, context):
            calls.append((name, context['_qqa_internal_operation'], context['_qqa_internal_payload']))
            if context['_qqa_internal_operation'].endswith('list_members.v1'):
                return {'decision': {'members': [{'user_id': 'u1', 'card': 'Alpha', 'nickname': 'N'}], 'error': ''}}
            return {'decision': {'parsed': {'valid': True, 'game_id': 'Alpha'}}}
        router._route_named_plugin = dispatch
        out = gate.build_group_card_identity_index('g1', force_refresh=True)
        assert out['index']['alpha']['members'][0]['bound_match_card'] is True
        assert calls[0] == ('group_card_audit', 'group_card_audit.list_members.v1', {'group_id': 'g1', 'refresh': True})
        router._route_named_plugin = lambda *_args, **_kwargs: None
        calls.clear()
        unavailable = gate.build_group_card_identity_index('g2', force_refresh=True)
        assert unavailable['error'] == 'group_card_audit_plugin_unavailable' and calls == []
        router._route_named_plugin = original_dispatch
    finally:
        gate._load_json, gate._load_bindings_bucket, gate._cache_path = original_route, original_load, original_cache
    print('OK: group identity index uses named plugin dispatch')

if __name__ == '__main__': main()
