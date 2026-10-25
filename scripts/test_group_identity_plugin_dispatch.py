#!/usr/bin/env python3
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'qq_agent_service')]
from qq_agent_service.app import group_identity_gate as gate
from qq_agent_service.app import router


def main() -> None:
    originals = (gate._load_json, gate._load_bindings_bucket, gate._cache_path, gate._log, router._route_named_plugin)
    writes: list[str] = []
    calls: list[tuple] = []

    class Cache:
        def __init__(self, cached=None): self.cached = cached
        def exists(self): return self.cached is not None
        def read_text(self, **_kwargs): return self.cached
        def write_text(self, *_args, **_kwargs): writes.append('cache_write')

    cache = Cache()
    try:
        gate._load_json = lambda *_args: {}
        gate._load_bindings_bucket = lambda: {'u1': {'nickname': 'Alpha'}}
        gate._cache_path = lambda _gid: cache
        gate._log = lambda *_args, **_kwargs: None

        def valid_dispatch(name, _content, context):
            calls.append((name, context['_qqa_internal_operation'], context['_qqa_internal_payload']))
            if context['_qqa_internal_operation'].endswith('list_members.v1'):
                return {'decision': {'members': [{'user_id': 'u1', 'card': 'Alpha', 'nickname': 'N'}], 'error': ''}}
            return {'decision': {'parsed': {'valid': True, 'game_id': 'Alpha'}}}

        router._route_named_plugin = valid_dispatch
        out = gate.build_group_card_identity_index('g1', force_refresh=True)
        assert out['index']['alpha']['members'][0]['bound_match_card'] is True
        assert calls[0] == ('group_card_audit', 'group_card_audit.list_members.v1', {'group_id': 'g1', 'refresh': True})
        assert calls[1][2]['card'] == 'Alpha' and writes == ['cache_write']

        writes.clear(); calls.clear()
        def malformed_list(name, _content, context):
            calls.append((name, context['_qqa_internal_operation']))
            return {'decision': {'members': 'bad', 'error': ''}}
        router._route_named_plugin = malformed_list
        assert gate.build_group_card_identity_index('g2', force_refresh=True)['error'] == 'group_card_audit_plugin_unavailable'
        assert writes == [] and calls == [('group_card_audit', 'group_card_audit.list_members.v1')]

        writes.clear()
        router._route_named_plugin = lambda *_args, **_kwargs: {'decision': {'members': [], 'error': 'upstream_error'}}
        assert gate.build_group_card_identity_index('g3', force_refresh=True)['error'] == 'upstream_error' and writes == ['cache_write']

        writes.clear()
        router._route_named_plugin = lambda _name, _content, context: {'decision': {'members': [{'user_id': 'u1', 'card': 'Alpha'}], 'error': ''}} if context['_qqa_internal_operation'].endswith('list_members.v1') else {'decision': {'parsed': {'valid': 'yes', 'game_id': 'Alpha'}}}
        assert gate.build_group_card_identity_index('g4', force_refresh=True)['index'] == {}
    finally:
        gate._load_json, gate._load_bindings_bucket, gate._cache_path, gate._log, router._route_named_plugin = originals
    print('OK: group identity index fails closed on malformed plugin decisions')


if __name__ == '__main__':
    main()
