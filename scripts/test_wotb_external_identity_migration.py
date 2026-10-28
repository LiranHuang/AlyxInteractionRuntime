#!/usr/bin/env python3
from __future__ import annotations

from plugins.wotb.external_identity_migration import backfill_external_identities, binding_identity_rows


def test_plugin_owned_backfill_is_idempotent_and_dry_run_safe() -> None:
    bindings = {'global': {
        'u1': {'account_id': '42', 'qq_display_name': 'QQ Name', 'nickname': 'Tank_Player'},
        'u2': {'player_id': '99', 'nickname': 'Other_Player'},
        'bad': {'nickname': 'missing'},
    }}
    rows, skipped = binding_identity_rows(bindings)
    assert rows == [
        {'user_id': 'u1', 'provider': 'wotb', 'external_id': '42', 'aliases': ['QQ Name', 'Tank_Player']},
        {'user_id': 'u2', 'provider': 'wotb', 'external_id': '99', 'aliases': ['Other_Player']},
    ]
    assert skipped == 1

    identities: dict[tuple[str, str, str], dict] = {}
    calls: list[dict] = []
    lookup = lambda **kwargs: identities.get((kwargs['user_id'], kwargs['provider'], kwargs['external_id']))

    def set_identity(**kwargs):
        calls.append(dict(kwargs))
        identities[(kwargs['user_id'], kwargs['provider'], kwargs['external_id'])] = {'id': kwargs['external_id']}
        return {'user_id': kwargs['user_id']}

    assert backfill_external_identities(bindings, lookup=lookup, set_identity=set_identity, dry_run=True) == {
        'binding_rows': 2, 'skipped_invalid': 1, 'existing': 0, 'would_create': 2,
    }
    assert calls == []
    assert backfill_external_identities(bindings, lookup=lookup, set_identity=set_identity, dry_run=False) == {
        'binding_rows': 2, 'skipped_invalid': 1, 'existing': 0, 'created': 2,
    }
    assert len(calls) == 2
    assert backfill_external_identities(bindings, lookup=lookup, set_identity=set_identity, dry_run=False) == {
        'binding_rows': 2, 'skipped_invalid': 1, 'existing': 2, 'created': 0,
    }
    assert len(calls) == 2


if __name__ == '__main__':
    test_plugin_owned_backfill_is_idempotent_and_dry_run_safe()
    print('OK: WoTB generic external identity migration is idempotent')
