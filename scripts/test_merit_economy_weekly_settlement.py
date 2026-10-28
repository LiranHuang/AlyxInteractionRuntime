#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from plugins.economy.state import merit_economy as economy


def _patch_paths(td: str):
    old_economy = economy.ECONOMY_PATH
    old_lock = economy.LOCK_PATH
    old_bindings = economy.WOTB_BINDINGS_PATH
    economy.ECONOMY_PATH = Path(td) / 'economy_accounts.json'
    economy.LOCK_PATH = Path(td) / 'economy_accounts.lock'
    economy.WOTB_BINDINGS_PATH = Path(td) / 'bindings.json'
    return old_economy, old_lock, old_bindings


def test_legacy_weekly_settlement_is_reconciled_before_resettlement():
    with tempfile.TemporaryDirectory() as td:
        old_economy, old_lock, old_bindings = _patch_paths(td)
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
            economy.WOTB_BINDINGS_PATH = old_bindings



def test_legacy_weekly_settlement_can_finish_missing_salary_flow():
    with tempfile.TemporaryDirectory() as td:
        old_economy, old_lock, old_bindings = _patch_paths(td)
        old_grant = economy.grant_merit
        old_plan = economy._build_salary_plan
        try:
            economy.grant_merit = lambda uid, amount, reason, operator, tx_type='salary': ({'available': amount}, {'tx_id': f'merit-{uid}'})
            economy._build_salary_plan = lambda leaders, deputies: [{'user_id': 'leader1', 'role': 'leader', 'amount': economy.LEADER_WEEKLY_SALARY, 'subgroup': 'HHC-A'}]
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
            economy._build_salary_plan = old_plan
            economy.ECONOMY_PATH = old_economy
            economy.LOCK_PATH = old_lock
            economy.WOTB_BINDINGS_PATH = old_bindings

def test_legacy_weekly_settlement_flow_repair_removes_fund_payout():
    with tempfile.TemporaryDirectory() as td:
        old_economy, old_lock, old_bindings = _patch_paths(td)
        try:
            with economy.EconomyLock():
                data = economy.load_economy_unlocked()
                fund = data['fund']
                fund['balance'] = 352
                fund['total_out'] = 148
                acct = economy._subgroup(data, 'HHC-A')
                acct['balance'] = 40
                acct['total_in'] = 40
                economy._tx(data, 'weekly_merit_settlement', 10, source='HHC-A', target='军团基金', reason='tax', week_id='2026-W21')
                economy._tx(data, 'weekly_merit_settlement', 40, source='军团基金', target='HHC-A', reason='production', week_id='2026-W21')
                economy.save_economy_unlocked(data)
            result = economy.repair_legacy_weekly_settlement_flows('2026-W21')
            assert result.get('changed') is True
            with economy.EconomyLock():
                data = economy.load_economy_unlocked()
            fund = data['fund']
            assert fund.get('balance') == 352
            assert fund.get('total_out') == 148
            prod = [row for row in data.get('transactions') or [] if row.get('type') == 'subgroup_weekly_production']
            assert len(prod) == 1
            assert prod[0].get('source') == '2026-W21任务进度'
            assert prod[0].get('target') == '分团账户:HHC-A'
            assert data.get('subgroups', {}).get('HHC-A', {}).get('tax_paid') == 10
            assert data.get('weeks', {}).get('2026-W21', {}).get('legacy_flow_repaired') is True
            again = economy.settle_weekly_economy('2026-W21', [], [], [])
            assert again.get('already_settled') is True
        finally:
            economy.ECONOMY_PATH = old_economy
            economy.LOCK_PATH = old_lock
            economy.WOTB_BINDINGS_PATH = old_bindings


def test_settled_week_with_missing_salary_completes_salary_only():
    with tempfile.TemporaryDirectory() as td:
        old_economy, old_lock, old_bindings = _patch_paths(td)
        old_grant = economy.grant_merit
        old_plan = economy._build_salary_plan
        try:
            economy.grant_merit = lambda uid, amount, reason, operator, tx_type='salary': ({'available': amount}, {'tx_id': f'merit-{uid}'})
            economy._build_salary_plan = lambda leaders, deputies: [
                {'user_id': 'leader1', 'role': 'leader', 'amount': economy.LEADER_WEEKLY_SALARY, 'subgroup': 'HHC-A'},
                {'user_id': 'deputy1', 'role': 'deputy', 'amount': economy.DEPUTY_WEEKLY_SALARY, 'subgroup': 'HHC-A'},
            ]
            with economy.EconomyLock():
                data = economy.load_economy_unlocked()
                acct = economy._subgroup(data, 'HHC-A')
                acct['balance'] = 20
                acct['total_in'] = 25
                acct['tax_paid'] = 5
                acct['total_out'] = 5
                data['weeks']['2026-W21'] = {
                    'version': economy.WEEKLY_ECONOMY_VERSION,
                    'settled': True,
                    'settled_at': '2026-05-19T00:32:20+08:00',
                    'production_rows': [{'subgroup': 'HHC-A', 'production': 25, 'tax': 5, 'net': 20}],
                    'tax_rows': [{'subgroup': 'HHC-A', 'amount': 5}],
                    'salary_deduct_rows': [],
                    'salary_rows': [],
                    'leader_salary': economy.LEADER_WEEKLY_SALARY,
                    'deputy_salary': economy.DEPUTY_WEEKLY_SALARY,
                }
                economy.save_economy_unlocked(data)
            result = economy.settle_weekly_economy('2026-W21', [], ['leader1'], ['deputy1'])
            assert result.get('salary_completion_repaired') is True
            assert len(result.get('salary_rows') or []) == 2
            assert all(row.get('economy_tx_id') for row in result.get('salary_rows') or [])
            with economy.EconomyLock():
                data = economy.load_economy_unlocked()
            tx_types = [row.get('type') for row in data.get('transactions') or []]
            assert tx_types.count('subgroup_weekly_production') == 0
            assert tx_types.count('weekly_tax') == 0
            assert tx_types.count('subgroup_salary_pool_deduct') == 1
            assert tx_types.count('salary_grant') == 2
            assert data['subgroups']['HHC-A']['salary_paid'] == economy.LEADER_WEEKLY_SALARY + economy.DEPUTY_WEEKLY_SALARY
        finally:
            economy.grant_merit = old_grant
            economy._build_salary_plan = old_plan
            economy.ECONOMY_PATH = old_economy
            economy.LOCK_PATH = old_lock
            economy.WOTB_BINDINGS_PATH = old_bindings



def test_weekly_salary_grant_records_economy_flow():
    with tempfile.TemporaryDirectory() as td:
        old_economy, old_lock, old_bindings = _patch_paths(td)
        old_grant = economy.grant_merit
        old_plan = economy._build_salary_plan
        try:
            economy.grant_merit = lambda uid, amount, reason, operator, tx_type='salary': ({'available': amount}, {'tx_id': f'merit-{uid}'})
            economy._build_salary_plan = lambda leaders, deputies: [
                {'user_id': 'leader1', 'role': 'leader', 'amount': economy.LEADER_WEEKLY_SALARY, 'subgroup': 'HHC-A'},
                {'user_id': 'deputy1', 'role': 'deputy', 'amount': economy.DEPUTY_WEEKLY_SALARY, 'subgroup': 'HHC-A'},
            ]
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
            economy._build_salary_plan = old_plan
            economy.ECONOMY_PATH = old_economy
            economy.LOCK_PATH = old_lock
            economy.WOTB_BINDINGS_PATH = old_bindings


def test_weekly_contribution_rewards_require_at_least_one_hundred_score():
    with tempfile.TemporaryDirectory() as td:
        old_economy, old_lock, old_bindings = _patch_paths(td)
        old_grant = economy.grant_merit
        grants = []
        try:
            economy.WOTB_BINDINGS_PATH.write_text(
                '{"global":{"u1":{"nickname":"Ace"},"u2":{"nickname":"Bravo"},"u3":{"nickname":"Charlie"},"u4":{"nickname":"Delta"}}}',
                encoding='utf-8',
            )

            def grant(uid, amount, reason, operator, tx_type='weekly_contribution_reward'):
                grants.append((uid, amount, reason, operator, tx_type))
                return {'available': amount}, {'tx_id': f'merit-{uid}-{amount}'}

            economy.grant_merit = grant
            result = economy.settle_weekly_economy(
                '2026-W24',
                [{
                    'subgroup': 'HHC-A',
                    'received_at': '2026-06-08T00:00:00+00:00',
                    'image_validation': {
                        'completed_rewards': 10,
                        'ranking_members': [
                            {'rank': 1, 'name': 'Ace', 'score': '100'},
                            {'rank': 2, 'name': 'Bravo', 'score': '99'},
                            {'rank': 3, 'name': 'Charlie', 'score': '148'},
                        ],
                    },
                }],
                [],
                [],
            )
            rows = result.get('contribution_reward_rows') or []
            skipped = result.get('contribution_reward_skipped_rows') or []
            assert [(row.get('user_id'), row.get('amount')) for row in rows] == [('u1', 3), ('u3', 1)]
            assert any(row.get('name') == 'Bravo' and row.get('reason') == 'score_below_or_equal_threshold' for row in skipped)
            assert all((row.get('score') or 0) > economy.CONTRIBUTION_REWARD_MIN_SCORE_EXCLUSIVE for row in rows)
            assert [(uid, amount, tx_type) for uid, amount, _reason, _operator, tx_type in grants] == [
                ('u1', 3, 'weekly_contribution_reward'),
                ('u3', 1, 'weekly_contribution_reward'),
            ]
            with economy.EconomyLock():
                data = economy.load_economy_unlocked()
            reward_txs = [row for row in data.get('transactions') or [] if row.get('type') == 'subgroup_contribution_reward_deduct']
            assert len(reward_txs) == 2
            assert data['subgroups']['HHC-A']['balance'] == 36
        finally:
            economy.grant_merit = old_grant
            economy.ECONOMY_PATH = old_economy
            economy.LOCK_PATH = old_lock
            economy.WOTB_BINDINGS_PATH = old_bindings


def test_salary_is_same_subgroup_all_or_nothing():
    with tempfile.TemporaryDirectory() as td:
        old_economy, old_lock, old_bindings = _patch_paths(td)
        old_grant = economy.grant_merit
        old_plan = economy._build_salary_plan
        grants = []
        try:
            economy.grant_merit = lambda uid, amount, reason, operator, tx_type='salary': (grants.append(uid) or ({'available': amount}, {'tx_id': f'merit-{uid}'}))
            economy._build_salary_plan = lambda leaders, deputies: [
                {'user_id': 'a_leader', 'role': 'leader', 'amount': economy.LEADER_WEEKLY_SALARY, 'subgroup': 'HHC-A'},
                {'user_id': 'a_deputy', 'role': 'deputy', 'amount': economy.DEPUTY_WEEKLY_SALARY, 'subgroup': 'HHC-A'},
                {'user_id': 'hq_leader', 'role': 'leader', 'amount': economy.LEADER_WEEKLY_SALARY, 'subgroup': 'HHC'},
                {'user_id': 'hq_deputy', 'role': 'deputy', 'amount': economy.DEPUTY_WEEKLY_SALARY, 'subgroup': 'HHC'},
            ]
            result = economy.settle_weekly_economy(
                '2026-W23',
                [
                    {'subgroup': 'HHC-A', 'received_at': '2026-06-01T00:00:00+00:00', 'image_validation': {'completed_rewards': 1}},
                    {'subgroup': 'HHC', 'received_at': '2026-06-01T00:00:00+00:00', 'image_validation': {'completed_rewards': 10}},
                ],
                ['a_leader', 'hq_leader'],
                ['a_deputy', 'hq_deputy'],
            )
            # HHC-A net balance is 4 (production 5, tax 1), below 5+3, so no partial salary.
            assert {row.get('subgroup'): row.get('amount') for row in result.get('salary_deduct_rows') or []} == {'HHC': 8}
            assert {row.get('user_id') for row in result.get('salary_rows') or []} == {'hq_leader', 'hq_deputy'}
            assert set(grants) == {'hq_leader', 'hq_deputy'}
            skipped = result.get('salary_skipped_rows') or []
            assert any(row.get('subgroup') == 'HHC-A' and row.get('reason') == 'insufficient_subgroup_balance' for row in skipped)
        finally:
            economy.grant_merit = old_grant
            economy._build_salary_plan = old_plan
            economy.ECONOMY_PATH = old_economy
            economy.LOCK_PATH = old_lock
            economy.WOTB_BINDINGS_PATH = old_bindings


def test_salary_subgroup_uses_weekly_hq_canonical_account():
    assert economy._normalize_salary_subgroup('HHC') == 'HHC'
    assert economy._normalize_salary_subgroup('总部') == 'HHC'
    assert economy._normalize_salary_subgroup('HHC总部') == 'HHC'
    assert economy._normalize_salary_subgroup('A团') == 'HHC-A'
    assert economy._normalize_salary_subgroup('HHC-A') == 'HHC-A'


if __name__ == '__main__':
    test_legacy_weekly_settlement_is_reconciled_before_resettlement()
    test_legacy_weekly_settlement_can_finish_missing_salary_flow()
    test_legacy_weekly_settlement_flow_repair_removes_fund_payout()
    test_settled_week_with_missing_salary_completes_salary_only()
    test_weekly_salary_grant_records_economy_flow()
    test_weekly_contribution_rewards_require_at_least_one_hundred_score()
    test_salary_is_same_subgroup_all_or_nothing()
    test_salary_subgroup_uses_weekly_hq_canonical_account()
    print('ok')
