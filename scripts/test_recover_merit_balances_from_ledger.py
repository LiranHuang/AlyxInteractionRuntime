#!/usr/bin/env python3
from __future__ import annotations

from copy import deepcopy

from scripts.recover_merit_balances_from_ledger import RECOVERY_ID, build_targets, prepare_recovery


def _row(uid: str, before: int, after: int, tx_id: str, *, frozen_before: int = 0, frozen_after: int = 0):
    return {
        'tx_id': tx_id,
        'user_id': uid,
        'balance_before': before,
        'balance_after': after,
        'frozen_before': frozen_before,
        'frozen_after': frozen_after,
    }


def main() -> None:
    rows = [
        _row('123456789', 10, 12, 'a'),
        _row('123456789', 12, 9, 'b'),
        _row('123456789', 0, 1, 'c'),  # canonical snapshot reset is not a ledger delta
        _row('u-test', 0, 100, 'test'),
        _row('10001', 0, 57, 'test-short-id'),
    ]
    targets = build_targets(rows + [{
        **_row('123456789', 1, 10, 'prior-recovery'),
        'type': 'merit_balance_recovery',
        'recovery_id': RECOVERY_ID,
    }])
    assert targets == {
        '123456789': {
            'available': 10,
            'frozen': 0,
            'lifetime_earned': 13,
            'lifetime_spent': 3,
        }
    }, targets

    assets = {
        'version': 1,
        'users': {
            '123456789': {
                'wallet': {'user_id': '123456789', 'available': 1, 'frozen': 0, 'lifetime_earned': 1, 'lifetime_spent': 0},
                'items': {'niuniu:viagra': {'count': 1}},
            }
        },
        'orders': {'keep': {'order_id': 'keep'}},
        'transactions': [],
        'migrations': {},
    }
    restored, txs = prepare_recovery(deepcopy(assets), targets, '2026-09-11T09:30:00+08:00')
    wallet = restored['users']['123456789']['wallet']
    assert wallet['available'] == 10
    assert wallet['lifetime_earned'] == 13
    assert wallet['lifetime_spent'] == 3
    assert restored['users']['123456789']['items'] == assets['users']['123456789']['items']
    assert restored['orders'] == assets['orders']
    assert len(txs) == 1 and txs[0]['balance_before'] == 1 and txs[0]['balance_after'] == 10
    assert restored['migrations'][RECOVERY_ID]

    try:
        prepare_recovery(restored, targets, '2026-09-11T09:31:00+08:00')
    except RuntimeError as exc:
        assert 'already applied' in str(exc)
    else:
        raise AssertionError('recovery must be idempotence-guarded')

    print('OK: ledger balance recovery preserves assets and crosses reset discontinuities')


if __name__ == '__main__':
    main()
