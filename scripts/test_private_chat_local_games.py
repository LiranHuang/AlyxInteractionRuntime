from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
import json
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
from plugins.deer import runtime as deer_checkin
from plugins.arsenal import runtime as ironblood_arsenal
from plugins.farm import runtime as ironblood_farm
from plugins.niuniu import runtime as niuniu_duel
from plugins.non_at_business import runtime as non_at_group_commands
from alyx_interaction_runtime.app import router as router
from plugins.zombie import runtime as zombie_base


class Patch:
    def __init__(self, obj, name: str, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = None

    def __enter__(self):
        self.old = getattr(self.obj, self.name)
        setattr(self.obj, self.name, self.value)
        return self

    def __exit__(self, exc_type, exc, tb):
        setattr(self.obj, self.name, self.old)


def _private_ctx() -> dict:
    return {'scene': 'private', 'user_id': '123456', 'group_id': '', 'nickname': 'Tester'}


def _group_ctx() -> dict:
    return {'scene': 'group', 'group_id': '999999', 'user_id': '123456', 'nickname': 'Tester'}


def _reply(result) -> str:
    assert isinstance(result, dict) and result.get('handled'), result
    return str(result.get('reply') or '')


def _shop_front_slot(series_key: str) -> str:
    for entry in ironblood_arsenal.arsenal_catalog.shop_front_entries():
        if str(entry.get('series_key') or '') == series_key:
            return str(entry.get('slot'))
    raise AssertionError(f'missing shop front series: {series_key}')


def _qqma_alyx_tool(content: str, *, scene: str = 'private', user_id: str = '123456') -> dict:
    payload = {
        'content': content,
        'scene': scene,
        'user_id': user_id,
        'group_id': '' if scene == 'private' else '999999',
        'message_id': f'unit-{user_id}-{content}',
        'display_name': 'Tester',
        'nickname': 'Tester',
        'dry_run': True,
    }
    proc = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'qqma_alyx_tool.py')],
        input=json.dumps(payload, ensure_ascii=False),
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout)


def test_private_chat_routes_local_game_help_commands() -> None:
    router.route('#', _private_ctx())
    assert '牛牛' in _reply(router.route('牛牛帮助', _private_ctx()))
    assert '最后据点' in _reply(router.route('末日帮助', _private_ctx()))
    assert '铁血农场' in _reply(router.route('农场帮助', _private_ctx()))
    assert '鹿管签到' in _reply(router.route('鹿管帮助', _private_ctx()))

    menu = ironblood_arsenal.private_main_menu_reply()
    assert '8. 铁血农场\n9. 牛牛决斗\n10. 末日生存' in menu, menu
    assert '鹿管签到：发送 鹿管 / 签到' not in menu, menu
    assert '你好呀！我是Alyx，你的军团助手 (≧ω≦)/~' in menu, menu
    assert '回复0或#返回当前主菜单\n回复88关闭聊天模式\n即将进入Alyx聊天模式❤️' in menu, menu

    arsenal = _reply(router.route('6', _private_ctx()))
    assert '【铁血军火库】' in arsenal, arsenal
    assert '1. 查看商品' in arsenal, arsenal
    assert '查看商品 / 查看商品' not in arsenal, arsenal
    assert '定制头衔卡' not in arsenal, arsenal
    assert '军团服务' in _reply(router.route('#', _private_ctx()))


def test_qqma_alyx_tool_routes_private_menu_and_commands() -> None:
    ironblood_arsenal._clear_session(_private_ctx()['user_id'])
    arsenal = _qqma_alyx_tool('6')
    assert arsenal.get('handled') is True, arsenal
    assert arsenal.get('action') == 'arsenal_menu', arsenal
    assert '【铁血军火库】' in str(arsenal.get('reply') or ''), arsenal

    farm = _qqma_alyx_tool('农场帮助', user_id='123457')
    assert farm.get('handled') is True, farm
    assert '铁血农场' in str(farm.get('reply') or ''), farm

    menu = _qqma_alyx_tool('#', user_id='123458')
    assert menu.get('handled') is True, menu
    assert menu.get('action') == 'arsenal_main_menu', menu
    assert '军团服务' in str(menu.get('reply') or ''), menu
    close = _qqma_alyx_tool('88', user_id='123458')
    assert close.get('handled') is True, close
    assert close.get('action') == 'main_menu_qqma_closed', close
    assert '已关闭 Alyx 对话模式' in str(close.get('reply') or ''), close
    ironblood_arsenal._clear_session(_private_ctx()['user_id'])
    ironblood_arsenal._clear_session('123457')
    ironblood_arsenal._clear_session('123458')
    ironblood_arsenal._clear_session('123458')


def test_qqma_alyx_tool_routes_private_natural_arsenal_purchase_intent() -> None:
    user_id = '123459'
    ironblood_arsenal._clear_session(user_id)
    ironblood_arsenal.activate_private_main_menu_chat(user_id)

    reply = _qqma_alyx_tool('我要买 Lorraine 40 t', user_id=user_id)

    assert reply.get('handled') is True, reply
    assert reply.get('action') == 'arsenal_natural_product_intent', reply
    text = str(reply.get('reply') or '')
    assert 'Alyx 已选中：Lorraine 40 t' in text, text
    assert '请选择下单方式' in text, text
    ironblood_arsenal._clear_session(user_id)


def test_qqma_alyx_tool_routes_natural_purchase_without_tier_prefix() -> None:
    user_id = '123460'
    ironblood_arsenal._clear_session(user_id)
    ironblood_arsenal.activate_private_main_menu_chat(user_id)

    reply = _qqma_alyx_tool('我要买 Lorraine 40 t 礼包', user_id=user_id)

    assert reply.get('handled') is True, reply
    assert reply.get('action') == 'arsenal_natural_product_intent', reply
    text = str(reply.get('reply') or '')
    assert 'Alyx 已选中：Lorraine 40 t' in text, text
    assert '请选择下单方式' in text, text
    ironblood_arsenal._clear_session(user_id)


def test_qqma_alyx_tool_does_not_guess_pronoun_only_purchase_intent() -> None:
    user_id = '123461'
    ironblood_arsenal._clear_session(user_id)
    ironblood_arsenal.activate_private_main_menu_chat(user_id)

    reply = _qqma_alyx_tool('买那个礼包', user_id=user_id)

    assert reply.get('handled') is False, reply
    ironblood_arsenal._clear_session(user_id)


def test_qqma_alyx_tool_routes_private_open_order_query_to_arsenal_master_list() -> None:
    user_id = '534612161'
    ironblood_arsenal._clear_session(user_id)
    ironblood_arsenal.activate_private_main_menu_chat(user_id)

    reply = _qqma_alyx_tool('目前未完成订单有哪些', user_id=user_id)

    assert reply.get('handled') is True, reply
    assert reply.get('action') == 'arsenal_master_orders', reply
    assert str(reply.get('reply') or '').strip(), reply
    ironblood_arsenal._clear_session(user_id)


def test_qqma_alyx_tool_routes_group_commands_through_group_gates() -> None:
    arsenal = _qqma_alyx_tool('军火库', scene='group', user_id='223457')
    assert arsenal.get('handled') is True, arsenal
    assert arsenal.get('action') == 'arsenal_group_menu', arsenal
    assert '【铁血军火库】' in str(arsenal.get('reply') or ''), arsenal

    farm = _qqma_alyx_tool('农场', scene='group', user_id='223458')
    assert farm.get('handled') is True, farm
    assert farm.get('action') == 'ironblood_farm_disabled', farm
    assert '暂未在本群开启' in str(farm.get('reply') or ''), farm


def test_private_chat_routes_deer_checkin_and_niuniu_profile() -> None:
    router.route('#', _private_ctx())
    with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
        root = Path(td)
        stack.enter_context(Patch(deer_checkin, 'STATE_PATH', root / 'deer_checkin.json'))
        stack.enter_context(Patch(deer_checkin, 'LOCK_PATH', root / 'deer_checkin.lock'))
        stack.enter_context(Patch(deer_checkin, 'IMAGE_DIR', root / 'deer_checkin_images'))
        stack.enter_context(Patch(deer_checkin, '_load_wotb_binding', lambda user_id: {'nickname': 'Tester'}))
        stack.enter_context(Patch(deer_checkin, '_grant_deer_merit', lambda user_id, streak, monthly_full_attendance=False: (1, 0, 999)))
        stack.enter_context(Patch(deer_checkin, '_asset_has_deer_merit_grant', lambda user_id, date_key: False))
        stack.enter_context(Patch(deer_checkin, '_mark_deer_merit_granted', lambda *args, **kwargs: None))
        stack.enter_context(Patch(deer_checkin, '_download_avatar', lambda user_id: None))
        stack.enter_context(Patch(niuniu_duel, 'STATE_PATH', root / 'niuniu_duel.json'))
        stack.enter_context(Patch(niuniu_duel, 'LOCK_PATH', root / 'niuniu_duel.lock'))

        deer_reply = _reply(router.route('鹿管', _private_ctx()))
        assert '今日第' in deer_reply and '鹿管签到' in deer_reply, deer_reply

        calendar_reply = _reply(router.route('看鹿', _private_ctx()))
        assert 'MEDIA:' in calendar_reply and '鹿管日历' in calendar_reply, calendar_reply

        niuniu_reply = _reply(router.route('牛牛', _private_ctx()))
        assert '牛牛' in niuniu_reply, niuniu_reply


def test_farm_newbie_help_keeps_beginner_commands_only() -> None:
    text = _reply(router.route('农场帮助', _private_ctx()))

    for expected in (
        '【铁血农场｜新手教学】',
        '怎么开始',
        '常用指令',
        '卖出和查看',
        '发送“help 铁血农场 展开”查看完整指令列表。',
    ):
        assert expected in text, text

    for advanced in (
        '升级建筑',
        '农场加工',
        '选择专精',
        '后勤提交',
        '农场灾害',
        '农场小屋',
        '农场图鉴',
        '农场排行',
        '农场电视',
        '偶遇',
        '打窝',
    ):
        assert advanced not in text, text

    assert text.count('发送“help 铁血农场 展开”查看完整指令列表。') == 1, text


def test_group_feature_gates_remain_for_local_games() -> None:
    with ExitStack() as stack:
        stack.enter_context(Patch(niuniu_duel, 'is_feature_enabled', lambda group_id, feature: False))
        stack.enter_context(Patch(zombie_base, 'is_feature_enabled', lambda group_id, feature: False))
        stack.enter_context(Patch(ironblood_farm, 'is_feature_enabled', lambda group_id, feature: False))
        stack.enter_context(Patch(deer_checkin, 'is_feature_enabled', lambda group_id, feature: False))

        assert router.route('牛牛', _group_ctx()) is None
        assert router.route('鹿管', _group_ctx()) is None
        assert '暂未在本群开启' in _reply(router.route('末日', _group_ctx()))
        assert '暂未在本群开启' in _reply(router.route('农场', _group_ctx()))


def test_non_at_group_arsenal_routes_to_private_safety() -> None:
    ironblood_arsenal._clear_session(_group_ctx()['user_id'])
    reply = _reply(non_at_group_commands.route('军火库', _group_ctx()))
    assert '【铁血军火库】' in reply, reply
    assert '定制头衔卡' not in reply, reply
    products = _reply(non_at_group_commands.route('1', _group_ctx()))
    assert '【铁血军火库｜精选商品】' in products, products
    assert '定制头衔卡' not in products, products
    gold = _reply(non_at_group_commands.route(_shop_front_slot('gold'), _group_ctx()))
    assert '【金币/金券】' in gold, gold
    back = _reply(non_at_group_commands.route('0', _group_ctx()))
    assert '【铁血军火库｜精选商品】' in back, back
    gold_shortcut = _reply(non_at_group_commands.route('金币商品', _group_ctx()))
    assert '【金币/金券】' in gold_shortcut, gold_shortcut
    shortcut_back = _reply(non_at_group_commands.route('0', _group_ctx()))
    assert '【铁血军火库｜精选商品】' in shortcut_back, shortcut_back
    assert non_at_group_commands.route('金币', _group_ctx()) is None
    personal = _reply(non_at_group_commands.route('我的订单', _group_ctx()))
    assert '只支持私聊' in personal, personal
    ironblood_arsenal._clear_session(_group_ctx()['user_id'])


if __name__ == '__main__':
    test_private_chat_routes_local_game_help_commands()
    test_qqma_alyx_tool_routes_private_menu_and_commands()
    test_qqma_alyx_tool_routes_private_natural_arsenal_purchase_intent()
    test_qqma_alyx_tool_routes_natural_purchase_without_tier_prefix()
    test_qqma_alyx_tool_does_not_guess_pronoun_only_purchase_intent()
    test_qqma_alyx_tool_routes_private_open_order_query_to_arsenal_master_list()
    test_qqma_alyx_tool_routes_group_commands_through_group_gates()
    test_private_chat_routes_deer_checkin_and_niuniu_profile()
    test_farm_newbie_help_keeps_beginner_commands_only()
    test_group_feature_gates_remain_for_local_games()
    test_non_at_group_arsenal_routes_to_private_safety()
    print('OK: private chat local games route through AIR skills')
