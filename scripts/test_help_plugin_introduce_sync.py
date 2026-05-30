from __future__ import annotations

from qq_agent_service.app.manager_core import get_help_reply


def _reply(command: str) -> str:
    reply, kind = get_help_reply(command, '534612161')
    assert kind and reply, command
    return reply


def test_basic_expanded_restores_plugin_introduce_commands():
    text = _reply('help 展开')
    for token in [
        'WOTB 战绩',
        '查军团成员',
        '鹿锁',
        '牛牛通缉 @用户',
        '农场加工',
        '农场专精',
        '基地仓库',
        '结盟 @用户',
        '功勋账单',
        '我的订单',
    ]:
        assert token in text


def test_topic_help_restores_plugin_introduce_commands():
    expectations = {
        'help WOTB账号': ['绑定闪击战账号', '查clan', '比较战绩'],
        'help 鹿管签到': ['看🦌', '锁鹿', '鹿管解锁'],
        'help 牛牛决斗': ['购买 <道具>', '牛牛通缉 @用户', '牛牛菜单'],
        'help 末日': ['基地仓库', '资源池', '取消结盟 @用户'],
        'help 群等级': ['每日对话次数规则'],
        'help 用户画像与好感度': ['清除我的画像'],
        'help 军团周报': ['修正本周 <分团> 最高贡献 <玩家名>', '转发周报到主群', '周报生产先进分团账户', '优先承担本分团干部工资'],
        'help 入群审核': ['查看加群审核记录', '查看待设置名片', '清理过期加群记录'],
        'help 管理': ['军团经济', '订单', 'help 团长'],
    }
    for command, tokens in expectations.items():
        text = _reply(command)
        for token in tokens:
            assert token in text, (command, token, text)


def test_leader_help_keeps_economy_commands():
    text = _reply('help 团长 展开')
    for token in ['查看军团经济', '军团基金流水', '查看军火库订单', '完成订单 <订单号>']:
        assert token in text


if __name__ == '__main__':
    test_basic_expanded_restores_plugin_introduce_commands()
    test_topic_help_restores_plugin_introduce_commands()
    test_leader_help_keeps_economy_commands()
    print('OK: help/plugin introduce sync verified')
