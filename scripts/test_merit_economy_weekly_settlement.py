#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from qq_agent_service.app import merit_economy as economy


def _patch_paths(td: str):
    old_economy = economy.ECONOMY_PATH
    old_lock = economy.LOCK_PATH
    economy.ECONOMY_PATH = Path(td) / 'economy_accounts.json'
    economy.LOCK_PATH = Path(td) / 'economy_accounts.lock'
    return old_economy, old_lock


def test_legacy_weekly_settlement_is_reconciled_before_resettlement():
    with tempfile.TemporaryDirectory() as td:
        old_economy, old_lock = _patch_paths(td)
        try:
            with economy.EconomyLock():
                data = economy.load_economy_unlocked()
                economy._tx(data, 'weekly_merit_settlement', 8, source='HHC-A', target='军团基金', reason='legacy tax', week_id='2026-W21')
                economy._tx(data, 'weekly_merit_settlement', 40, source='军团基金', target='HHC-A', reason='legacy production', week_id='2026-W21')
                economy.save_economy_unlocked(data)
            result = economy.settle_weekly_economy(
                '2026-W21',
                [{'subgroup': 'HHC-A', 'received_at': '2026-05-18T00:00:00+00:00', 'image_validation': {'completed_rewards': 10}}],
                [],
                [],
            )
            assert result.get('already_settled') is None
            assert result.get('legacy_reconciled') is True
            with economy.EconomyLock():
                data = economy.load_economy_unlocked()
            assert len(data.get('transactions') or []) == 2
            assert data.get('weeks', {}).get('2026-W21', {}).get('settled') is True
        finally:
            economy.ECONOMY_PATH = old_economy
            economy.LOCK_PATH = old_lock



def test_legacy_weekly_settlement_can_finish_missing_salary_flow():
    with tempfile.TemporaryDirectory() as td:
        old_economy, old_lock = _patch_paths(td)
        old_grant = economy.grant_merit
        try:
            economy.grant_merit = lambda uid, amount, reason, operator, tx_type='salary': ({'available': amount}, {'tx_id': f'merit-{uid}'})
            with economy.EconomyLock():
                data = economy.load_economy_unlocked()
                acct = economy._subgroup(data, 'HHC-A')
                acct['balance'] = 40
                acct['total_in'] = 40
                economy._tx(data, 'weekly_merit_settlement', 8, source='HHC-A', target='军团基金', reason='legacy tax', week_id='2026-W21')
                economy._tx(data, 'weekly_merit_settlement', 40, source='军团基金', target='HHC-A', reason='legacy production', week_id='2026-W21')
                economy.save_economy_unlocked(data)
            result = economy.settle_weekly_economy('2026-W21', [], ['leader1'], [])
            assert result.get('already_settled') is None
            assert result.get('legacy_reconciled') is True
            assert result.get('salary_rows', [{}])[0].get('economy_tx_id')
            with economy.EconomyLock():
                data = economy.load_economy_unlocked()
            assert [row.get('type') for row in data.get('transactions') or []].count('subgroup_salary_pool_deduct') == 1
            assert [row.get('type') for row in data.get('transactions') or []].count('salary_grant') == 1
        finally:
            economy.grant_merit = old_grant
            economy.ECONOMY_PATH = old_economy
            economy.LOCK_PATH = old_lock

def test_weekly_salary_grant_records_economy_flow():
    with tempfile.TemporaryDirectory() as td:
        old_economy, old_lock = _patch_paths(td)
        old_grant = economy.grant_merit
        try:
            economy.grant_merit = lambda uid, amount, reason, operator, tx_type='salary': ({'available': amount}, {'tx_id': f'merit-{uid}'})
            result = economy.settle_weekly_economy(
                '2026-W22',
                [{'subgroup': 'HHC-A', 'received_at': '2026-05-25T00:00:00+00:00', 'image_validation': {'completed_rewards': 10}}],
                ['leader1'],
                ['deputy1'],
            )
            assert result.get('settled') is True
            assert len(result.get('salary_rows') or []) == 2
            assert all(row.get('economy_tx_id') for row in result.get('salary_rows') or [])
            with economy.EconomyLock():
                data = economy.load_economy_unlocked()
            salary_txs = [row for row in data.get('transactions') or [] if row.get('type') == 'salary_grant']
            assert len(salary_txs) == 2
            assert {row.get('target') for row in salary_txs} == {'user:leader1', 'user:deputy1'}
        finally:
            economy.grant_merit = old_grant
            economy.ECONOMY_PATH = old_economy
            economy.LOCK_PATH = old_lock


if __name__ == '__main__':
    test_legacy_weekly_settlement_is_reconciled_before_resettlement()
    test_legacy_weekly_settlement_can_finish_missing_salary_flow()
    test_weekly_salary_grant_records_economy_flow()
    print('ok')
