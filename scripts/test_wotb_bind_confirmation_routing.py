#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qqa_plugin_sdk import PluginContext  # noqa: E402
from plugins.wotb.plugin import WOTB_CHAT_GATE_BYPASS_OPERATION, WotbPlugin  # noqa: E402
from plugins.wotb import runtime as wotb_stats  # noqa: E402


def _chat_gate_bypass(plugin: WotbPlugin, text: str, *, help_command: object = False, acl_command: object = False) -> dict:
    routed = plugin.on_message(PluginContext(
        content='',
        extras={
            '_qqa_internal_operation': WOTB_CHAT_GATE_BYPASS_OPERATION,
            '_qqa_internal_payload': {
                'text': text,
                'help_command': help_command,
                'acl_command': acl_command,
            },
        },
    )).to_legacy()
    assert isinstance(routed, dict)
    decision = routed.get('decision')
    assert isinstance(decision, dict)
    return decision


def main() -> None:
    assert wotb_stats.fetch_player_profile_frontend.__module__ == 'plugins.wotb.frontend_realtime'  # noqa: SLF001
    assert not (ROOT / 'qq_agent_service' / 'app' / 'wotb_frontend_realtime.py').exists()

    formatter_module_path = Path(wotb_stats.wotb_formatter.__file__).resolve()  # noqa: SLF001
    assert formatter_module_path == ROOT / 'plugins' / 'wotb' / 'formatter.py'
    assert not (ROOT / 'qq_agent_service' / 'app' / 'wotb_formatter.py').exists()

    pending_module_path = Path(wotb_stats.wotb_pending.__file__).resolve()  # noqa: SLF001
    assert pending_module_path == ROOT / 'plugins' / 'wotb' / 'pending.py'
    assert not (ROOT / 'qq_agent_service' / 'app' / 'wotb_pending.py').exists()

    plugin = WotbPlugin()
    normal_chat = '可是军团群就是我的家，群友都是我的家人怎么办'
    assert not wotb_stats._is_auto_bind_confirmation_text(normal_chat)  # noqa: SLF001
    assert not wotb_stats.is_identity_bypass_command_text(normal_chat)
    assert _chat_gate_bypass(plugin, normal_chat) == {'outcome': 'enforce'}
    assert wotb_stats.maybe_handle_auto_bind_confirmation(normal_chat, {'scene': 'group', 'group_id': '111840729', 'user_id': '534612161'}) is None

    for text in ['确认绑定', '确认绑定第1个', '绑定这个', '就这个', '是我的', '是我的账号']:
        assert wotb_stats._is_auto_bind_confirmation_text(text), text  # noqa: SLF001
        assert wotb_stats.is_identity_bypass_command_text(text), text
        assert _chat_gate_bypass(plugin, text) == {'outcome': 'bypass'}, text

    for text in ['替 @A团 _BA_Ushio_Noa_ 确认绑定', '替@A团_BA_Ushio_Noa_确认绑定第1个']:
        assert wotb_stats._is_auto_bind_confirmation_text(text), text  # noqa: SLF001
        assert wotb_stats.is_identity_bypass_command_text(text), text
        assert _chat_gate_bypass(plugin, text) == {'outcome': 'bypass'}, text

    assert _chat_gate_bypass(plugin, '', help_command=False, acl_command=False) == {'outcome': 'bypass'}
    assert _chat_gate_bypass(plugin, normal_chat, help_command=True, acl_command=False) == {'outcome': 'bypass'}
    assert _chat_gate_bypass(plugin, normal_chat, help_command=False, acl_command=True) == {'outcome': 'bypass'}
    assert _chat_gate_bypass(plugin, normal_chat, help_command='true', acl_command=1) == {'outcome': 'enforce'}

    for text in ['这是我的家', '群友都是我的家人', '这个就是我的家', '他是我的队友']:
        assert not wotb_stats._is_auto_bind_confirmation_text(text), text  # noqa: SLF001
        assert not wotb_stats.is_identity_bypass_command_text(text), text

    assert not wotb_stats._looks_like_query_selection('76')  # noqa: SLF001
    assert not wotb_stats._looks_like_clan_selection('76')  # noqa: SLF001
    assert not wotb_stats._looks_like_bind_selection('76')  # noqa: SLF001
    assert not wotb_stats._looks_like_bind_selection('第76个')  # noqa: SLF001
    assert not wotb_stats._looks_like_bind_selection('选76')  # noqa: SLF001
    assert not wotb_stats._looks_like_bind_selection('选择第76个')  # noqa: SLF001
    assert wotb_stats._looks_like_bind_selection('绑定第1个')  # noqa: SLF001
    assert wotb_stats._looks_like_bind_selection('确认绑定第1个')  # noqa: SLF001
    assert not wotb_stats._looks_like_bind_selection('第1个', allow_generic=True)  # noqa: SLF001
    assert wotb_stats._looks_like_bind_selection('选择第1个', allow_generic=True)  # noqa: SLF001

    assert wotb_stats.try_handle('76', {'scene': 'group', 'group_id': '111840729', 'user_id': '534612161'}) is None
    assert wotb_stats.is_unbind_command('解绑账号 @3667897338')
    assert wotb_stats.is_unbind_command('解除 @3667897338 绑定')
    assert not wotb_stats.is_unbind_command('解除 @1558650100 禁言')

    original_is_leader = wotb_stats.wotb_binding._is_leader_or_above  # noqa: SLF001
    original_unbind_target = wotb_stats.wotb_binding._unbind_target  # noqa: SLF001
    unbind_calls: list[tuple[str, str]] = []
    try:
        wotb_stats.wotb_binding._is_leader_or_above = lambda uid: uid == '534612161'  # noqa: SLF001
        wotb_stats.wotb_binding._unbind_target = lambda ctx, target: (unbind_calls.append((str(ctx.get('user_id')), target)) or (True, True))  # noqa: SLF001
        assert wotb_stats.try_handle('解除 @3667897338 绑定', {'scene': 'group', 'group_id': '111840729', 'user_id': '534612161'}) == {
            'handled': True,
            'reply': '已解除 @3667897338 的 WOTB 账号绑定喵。',
        }
        assert unbind_calls == [('534612161', '3667897338')]
    finally:
        wotb_stats.wotb_binding._is_leader_or_above = original_is_leader  # noqa: SLF001
        wotb_stats.wotb_binding._unbind_target = original_unbind_target  # noqa: SLF001

    original_has_pass = wotb_stats._has_wotb_stats_daily_pass  # noqa: SLF001
    original_fund_receive = wotb_stats.fund_receive_user
    original_day = wotb_stats.beijing_date_str
    charges: list[tuple[str, int, str, str, str]] = []
    try:
        wotb_stats.beijing_date_str = lambda: '2026-05-18'
        wotb_stats._has_wotb_stats_daily_pass = lambda _uid, _day: False  # noqa: SLF001
        wotb_stats.fund_receive_user = lambda uid, amount, reason, operator, tx_type='fund_receive': (charges.append((uid, amount, reason, operator, tx_type)) or ({'available': 9}, {'tx_id': 'tx_test'}))
        reply = wotb_stats._with_wotb_stats_daily_pass({'user_id': 'u1', 'group_id': 'g1'}, lambda: '有效战绩结果')  # noqa: SLF001
        assert reply == '有效战绩结果\n\n已扣除 1 功勋用于今日战绩查询通行，剩余 9 功勋。今日后续 WOTB 战绩查询不再重复扣除。'
        assert charges == [('u1', 1, '战绩查询日通行：2026-05-18（WOTB 战绩查询）', 'wotb_stats', 'wotb_stats_daily_pass')]

        charges.clear()
        wotb_stats._has_wotb_stats_daily_pass = lambda _uid, _day: False  # noqa: SLF001
        dict_reply = wotb_stats._with_wotb_stats_daily_pass({'user_id': 'u1', 'group_id': 'g1'}, lambda: {'handled': True, 'reply': '对比结果'}, feature='WOTB 战绩对比')  # noqa: SLF001
        assert dict_reply == {'handled': True, 'reply': '对比结果\n\n已扣除 1 功勋用于今日战绩查询通行，剩余 9 功勋。今日后续 WOTB 战绩查询不再重复扣除。'}
        assert charges == [('u1', 1, '战绩查询日通行：2026-05-18（WOTB 战绩对比）', 'wotb_stats', 'wotb_stats_daily_pass')]

        charges.clear()
        wotb_stats._has_wotb_stats_daily_pass = lambda _uid, _day: True  # noqa: SLF001
        reply = wotb_stats._with_wotb_stats_daily_pass({'user_id': 'u1', 'group_id': 'g1'}, lambda: '当天已解锁结果')  # noqa: SLF001
        assert reply == '当天已解锁结果'
        assert charges == []

        wotb_stats._has_wotb_stats_daily_pass = lambda _uid, _day: False  # noqa: SLF001
        reply = wotb_stats._with_wotb_stats_daily_pass({'user_id': 'u1', 'group_id': 'g1'}, lambda: '')  # noqa: SLF001
        assert reply == ''
        assert charges == []
    finally:
        wotb_stats._has_wotb_stats_daily_pass = original_has_pass  # noqa: SLF001
        wotb_stats.fund_receive_user = original_fund_receive
        wotb_stats.beijing_date_str = original_day

    print('ok')


if __name__ == '__main__':
    main()
