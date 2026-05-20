#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from qq_agent_service.app import merit_economy


def test_recent_fund_flow_filters_direction(tmp_path: Path) -> None:
    original_path = merit_economy.ECONOMY_PATH
    original_lock = merit_economy.LOCK_PATH
    try:
        merit_economy.ECONOMY_PATH = tmp_path / 'economy_accounts.json'
        merit_economy.LOCK_PATH = tmp_path / 'economy_accounts.lock'
        with merit_economy.EconomyLock():
            data = merit_economy._empty()
            data['fund']['balance'] = 500
            data['transactions'] = [
                {'created_at': '2026-05-20T10:00:00+08:00', 'type': 'in', 'amount': 3, 'source': 'user:u1', 'target': '军团基金', 'reason': '收入测试'},
                {'created_at': '2026-05-20T11:00:00+08:00', 'type': 'out', 'amount': 2, 'source': '军团基金', 'target': 'user:u2', 'reason': '支出测试'},
                {'created_at': '2026-05-20T12:00:00+08:00', 'type': 'other', 'amount': 9, 'source': 'user:u3', 'target': 'user:u4', 'reason': '无关'},
            ]
            merit_economy.save_economy_unlocked(data)
        income = merit_economy.get_fund_recent_flow('income')
        expense = merit_economy.get_fund_recent_flow('expense')
    finally:
        merit_economy.ECONOMY_PATH = original_path
        merit_economy.LOCK_PATH = original_lock
    assert '【军团基金近期收入】' in income
    assert '收入测试' in income
    assert '支出测试' not in income
    assert '【军团基金近期支出】' in expense
    assert '支出测试' in expense
    assert '收入测试' not in expense


if __name__ == '__main__':
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        test_recent_fund_flow_filters_direction(Path(d))
    print('OK: fund recent flow verified')
