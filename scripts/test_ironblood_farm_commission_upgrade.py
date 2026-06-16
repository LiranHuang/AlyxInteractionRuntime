#!/usr/bin/env python3
from __future__ import annotations

import json

from qq_agent_service.skills import ironblood_farm as farm


def run() -> dict:
    out = {'tests_passed': 0, 'tests_failed': 0, 'failed_tests': []}

    def test_case(name, fn):
        try:
            fn()
            out['tests_passed'] += 1
        except Exception as exc:
            out['tests_failed'] += 1
            out['failed_tests'].append({'name': name, 'error': str(exc)})

    def t_workshop_lv5_and_recipe_distribution():
        assert farm.BUILDINGS['加工坊']['max'] == 5
        assert len(farm.BUILDINGS['加工坊']['costs']) == 5
        levels = {int(recipe.get('level') or 0) for recipe in farm.PROCESS_RECIPES.values()}
        assert levels == {1, 2, 3, 4, 5}, levels
        assert farm.PROCESS_RECIPES['突击口粮']['level'] == 5
        assert farm.PROCESS_RECIPES['夜光鳐烧']['level'] == 5

    def t_weekly_commission_added_to_board():
        u = {'user_id': 'u1', 'npc_meta': {}, 'buildings': {}, 'house': {}, 'fields': [], 'farm_coins': 0}
        board = farm._daily_commission_board('u1', u, '2026-05-30')
        items = [x for x in board.get('list', []) if isinstance(x, dict)]
        weekly = [x for x in items if x.get('kind') == 'weekly']
        assert len(weekly) == 1
        req = weekly[0].get('req') or {}
        assert len(req) == 5, req
        levels = {int(farm.PROCESS_RECIPES[name]['level']) for name in req}
        assert levels == {1, 2, 3, 4, 5}, req
        assert sum(int(v) for v in req.values()) >= 9, req
        assert weekly[0].get('farm_coins', 0) >= 220
        assert u['npc_weekly_commission']['version'] == farm.WEEKLY_COMMISSION_VERSION

    def t_existing_board_replaces_stale_weekly_item():
        u = {'user_id': 'u1', 'npc_meta': {}, 'buildings': {}, 'house': {}, 'fields': [], 'farm_coins': 0, 'stats': {}, 'npc_commission_board': {
            'date': '2026-05-31',
            'accepted_id': 'w1',
            'accepted_ids': ['w1'],
            'completed_ids': [],
            'list': [
                {'id': 'c1', 'npc': '日委托', 'req': {'小麦': 1}, 'farm_coins': 10, 'done': False},
                {'id': 'w1', 'kind': 'weekly', 'npc': '周委托｜军团后勤部', 'req': {'夜光鳐烧': 3, '蓝晶鲑排': 2, '虹鳟沙拉': 2, '装甲鲟鱼排': 4, '辣椒炖鱼': 1}, 'farm_coins': 947, 'done': False},
            ],
        }}
        board = farm._daily_commission_board('u1', u, '2026-05-31')
        weekly = [x for x in board['list'] if x.get('id') == 'w1'][0]
        req = weekly.get('req') or {}
        levels = {int(farm.PROCESS_RECIPES[name]['level']) for name in req}
        assert levels == {1, 2, 3, 4, 5}, req
        assert '蓝晶鲑排' not in req or len([name for name in req if int(farm.PROCESS_RECIPES[name]['level']) == 5]) == 1
        assert board['accepted_ids'] == ['w1']

    def t_complete_commission_adds_npc_relation():
        u = {'user_id': 'u1', 'npc_meta': {}, 'buildings': {}, 'house': {}, 'fields': [], 'farm_coins': 0, 'stats': {}}
        board = {'date': '2026-05-31', 'list': [], 'accepted_id': 'c1', 'accepted_ids': ['c1'], 'completed_ids': []}
        item = {'id': 'c1', 'npc': '巡逻小队', 'req': {'胡萝卜浓汤': 1}, 'farm_coins': 10, 'done': False}
        orig_count = farm._warehouse_count_base
        orig_remove = farm._warehouse_remove_bases
        try:
            farm._warehouse_count_base = lambda uid, name: 1
            farm._warehouse_remove_bases = lambda uid, req, reason='': None
            ok, reply = farm._complete_commission_item('u1', u, board, item, '2026-05-31')
        finally:
            farm._warehouse_count_base = orig_count
            farm._warehouse_remove_bases = orig_remove
        assert ok is True
        assert 'NPC好感 +1' in reply
        assert farm._npc_relation_info(u, '巡逻小队')[:2] == ('陌生', 1)
        assert board['completed_ids'] == ['c1']

    def t_complete_weekly_commission_adds_more_npc_relation():
        u = {'user_id': 'u1', 'npc_meta': {}, 'buildings': {}, 'house': {}, 'fields': [], 'farm_coins': 0, 'stats': {}}
        board = {'date': '2026-05-31', 'list': [], 'accepted_id': 'w1', 'accepted_ids': ['w1'], 'completed_ids': []}
        item = {'id': 'w1', 'kind': 'weekly', 'npc': '周委托｜军团后勤部', 'req': {'军需面包': 1}, 'farm_coins': 10, 'done': False}
        orig_count = farm._warehouse_count_base
        orig_remove = farm._warehouse_remove_bases
        try:
            farm._warehouse_count_base = lambda uid, name: 1
            farm._warehouse_remove_bases = lambda uid, req, reason='': None
            ok, reply = farm._complete_commission_item('u1', u, board, item, '2026-05-31')
        finally:
            farm._warehouse_count_base = orig_count
            farm._warehouse_remove_bases = orig_remove
        assert ok is True
        assert 'NPC好感 +3' in reply
        assert farm._npc_relation_info(u, '周委托｜军团后勤部')[:2] == ('陌生', 3)

    def t_accept_multiple_and_auto_complete_ready_one():
        u = {'user_id': 'u1', 'npc_meta': {}, 'buildings': {}, 'house': {}, 'fields': [], 'farm_coins': 0, 'stats': {}}
        board = {'date': farm._today(), 'list': [
            {'id': 'c1', 'npc': '委托A', 'req': {'小麦': 1}, 'farm_coins': 10, 'done': False},
            {'id': 'c2', 'npc': '委托B', 'req': {'土豆': 2}, 'farm_coins': 10, 'done': False},
        ], 'accepted_id': '', 'accepted_ids': [], 'completed_ids': []}
        orig_board = farm._daily_commission_board
        orig_count = farm._warehouse_count_base
        orig_remove = farm._warehouse_remove_bases
        try:
            farm._daily_commission_board = lambda uid, user, today: board
            stock = {'小麦': 1, '土豆': 0}
            farm._warehouse_count_base = lambda uid, name: int(stock.get(name, 0))
            def remove(uid, req, reason=''):
                for k, v in req.items():
                    if stock.get(k, 0) < v:
                        raise farm.WarehouseError('missing')
                for k, v in req.items():
                    stock[k] = stock.get(k, 0) - v
            farm._warehouse_remove_bases = remove
            first = farm._npc_accept_commission('u1', u, '接委托 1')
            assert '自动交付' in first and board['list'][0]['done'] is True
            second = farm._npc_accept_commission('u1', u, '接委托 2')
            assert '已接取' in second and '缺：土豆×2' in second
            assert board['accepted_ids'] == ['c2'], board['accepted_ids']
        finally:
            farm._daily_commission_board = orig_board
            farm._warehouse_count_base = orig_count
            farm._warehouse_remove_bases = orig_remove

    test_case('workshop_lv5_and_recipe_distribution', t_workshop_lv5_and_recipe_distribution)
    test_case('weekly_commission_added_to_board', t_weekly_commission_added_to_board)
    test_case('existing_board_replaces_stale_weekly_item', t_existing_board_replaces_stale_weekly_item)
    test_case('complete_commission_adds_npc_relation', t_complete_commission_adds_npc_relation)
    test_case('complete_weekly_commission_adds_more_npc_relation', t_complete_weekly_commission_adds_more_npc_relation)
    test_case('accept_multiple_and_auto_complete_ready_one', t_accept_multiple_and_auto_complete_ready_one)
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
