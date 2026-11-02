from __future__ import annotations

from scripts.help_plugin_test_support import help_services
from plugins.help import policy
from plugins.non_at_business import runtime as non_at_group_commands
from alyx_interaction_runtime.app import router as router

merit_system = router.merit_system


def _ctx() -> dict:
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': '534612161',
        'message_segments': [],
    }


def test_direct_mention_router_handles_legion_economy():
    original_is_leader = merit_system.is_leader_or_above
    original_summary = merit_system.get_economy_summary
    try:
        merit_system.is_leader_or_above = lambda _user_id: True
        merit_system.get_economy_summary = lambda: 'ECONOMY_OK'
        result = router.route('查看军团经济', _ctx())
    finally:
        merit_system.is_leader_or_above = original_is_leader
        merit_system.get_economy_summary = original_summary
    assert isinstance(result, dict)
    assert result.get('handled') is True
    assert result.get('reply') == 'ECONOMY_OK'


def test_non_at_router_handles_legion_fund_flow():
    non_at_merit = non_at_group_commands.merit_system
    original_is_leader = non_at_merit.is_leader_or_above
    original_flow = non_at_merit.get_fund_monthly_flow
    try:
        non_at_merit.is_leader_or_above = lambda _user_id: True
        non_at_merit.get_fund_monthly_flow = lambda: 'FLOW_OK'
        result = non_at_group_commands.route('军团基金流水', _ctx())
    finally:
        non_at_merit.is_leader_or_above = original_is_leader
        non_at_merit.get_fund_monthly_flow = original_flow
    assert isinstance(result, dict)
    assert result.get('handled') is True
    assert result.get('reply') == 'FLOW_OK'
    assert result.get('non_at_handler') == 'merit_self_service'


def test_direct_and_non_at_router_handle_recent_fund_income_expense():
    original_direct_leader = merit_system.is_leader_or_above
    original_direct_recent = merit_system.get_fund_recent_flow
    non_at_merit = non_at_group_commands.merit_system
    original_non_at_leader = non_at_merit.is_leader_or_above
    original_non_at_recent = non_at_merit.get_fund_recent_flow
    calls = []
    try:
        merit_system.is_leader_or_above = lambda _user_id: True
        non_at_merit.is_leader_or_above = lambda _user_id: True
        def fake_recent(direction):
            calls.append(direction)
            return f'RECENT_{direction}'
        merit_system.get_fund_recent_flow = fake_recent
        non_at_merit.get_fund_recent_flow = fake_recent
        expense = router.route('军团基金支出', _ctx())
        income = non_at_group_commands.route('军团基金收入', _ctx())
    finally:
        merit_system.is_leader_or_above = original_direct_leader
        merit_system.get_fund_recent_flow = original_direct_recent
        non_at_merit.is_leader_or_above = original_non_at_leader
        non_at_merit.get_fund_recent_flow = original_non_at_recent
    assert expense and expense.get('reply') == 'RECENT_expense'
    assert income and income.get('reply') == 'RECENT_income'
    assert calls == ['expense', 'income']


def test_leader_help_lists_legion_economy_commands():
    reply, kind = policy.get_help_reply('help 团长', '534612161', help_services())
    assert kind == 'help_leader'
    assert reply and '查看军团经济' in reply
    assert '军团基金流水' in reply

    expanded, expanded_kind = policy.get_help_reply('help 团长 展开', '534612161', help_services())
    assert expanded_kind == 'help_leader'
    assert expanded and '军团经济' in expanded
    assert '查看军团基金' in expanded


if __name__ == '__main__':
    test_direct_mention_router_handles_legion_economy()
    test_non_at_router_handles_legion_fund_flow()
    test_direct_and_non_at_router_handle_recent_fund_income_expense()
    test_leader_help_lists_legion_economy_commands()
    print('OK: merit economy routing/help verified')
