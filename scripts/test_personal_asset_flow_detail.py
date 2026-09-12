#!/usr/bin/env python3
from __future__ import annotations

from plugins.economy import runtime_merit as merit_system


def main() -> None:
    old_read = merit_system.read_ledger_for_user
    old_wallet = merit_system.get_wallet
    try:
        merit_system.get_wallet = lambda uid: {'available': 7, 'frozen': 1, 'lifetime_earned': 12, 'lifetime_spent': 5}
        merit_system.read_ledger_for_user = lambda uid, limit=12: [
            {'created_at': '2026-05-18T10:00:00+08:00', 'type': 'checkin', 'balance_before': 6, 'balance_after': 7, 'frozen_before': 1, 'frozen_after': 1, 'reason': '鹿管每日签到'},
            {'created_at': '2026-05-18T11:00:00+08:00', 'type': 'purchase', 'balance_before': 9, 'balance_after': 7, 'frozen_before': 1, 'frozen_after': 1, 'reason': 'farm_shop', 'item_adds': {'farm:seed:玉米': 3}},
            {'created_at': '2026-05-18T12:00:00+08:00', 'type': 'item_change', 'balance_before': 7, 'balance_after': 7, 'frozen_before': 1, 'frozen_after': 1, 'reason': 'farm_plant', 'item_removes': {'farm:seed:玉米': 1}},
        ]
        ret = merit_system.try_handle('我的资产明细', {'user_id': 'u1', 'group_id': 'g1'})
        assert isinstance(ret, dict) and ret.get('handled')
        reply = str(ret.get('reply') or '')
        assert '【个人资产收支明细】u1' in reply
        assert '本页合计：功勋收入 +1｜功勋支出 -2｜道具收入 +3｜道具支出 -1' in reply
        assert '功勋-2；道具收入 +3 farm:seed:玉米' in reply
        assert '道具支出 -1 farm:seed:玉米' in reply
    finally:
        merit_system.read_ledger_for_user = old_read
        merit_system.get_wallet = old_wallet
    print('OK: personal asset flow detail verified')


if __name__ == '__main__':
    main()
