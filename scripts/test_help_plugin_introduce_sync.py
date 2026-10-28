from __future__ import annotations

from pathlib import Path
from dataclasses import replace

from qqa_plugin_sdk import PluginContext
from scripts.help_plugin_test_support import help_services
from plugins.help import policy
from plugins.help.plugin import HelpPlugin
from plugins.pocket_palou import runtime as pocket_palou


def _reply(command: str) -> str:
    reply, kind = policy.get_help_reply(command, '534612161', help_services())
    assert kind and reply, command
    return reply


def test_basic_expanded_restores_plugin_introduce_commands():
    text = _reply('help 展开')
    for token in [
        'WOTB 战绩',
        '查军团成员',
        '鹿锁',
        '牛牛通缉 @用户',
        '口袋帕佬',
        '帕佬对决 @训练师',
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
        'help 口袋帕佬': ['捕捉 @用户 [帕佬球]', '帕佬对决 @训练师', '打工 @帕佬用户'],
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


def test_pocket_palou_topic_help_uses_single_text_owner():
    text = _reply('help 口袋帕佬')
    assert text == pocket_palou.help_text()
    assert '🟡【口袋帕佬】' in text
    assert '🎯 捕捉与逃跑' in text
    assert '🛒 商店' in text
    assert text.count('🟡【口袋帕佬】') == 1
    assert text.count('🎯 捕捉与逃跑') == 1


def test_help_plugin_uses_its_own_policy_and_services_boundary():
    plugin = HelpPlugin(services=help_services())
    result = plugin.on_message(PluginContext(content='help 口袋帕佬', scene='group', user_id='534612161'))
    assert result.reply == pocket_palou.help_text()
    assert result.plugin == 'help'


def test_leader_help_keeps_economy_commands():
    text = _reply('help 团长 展开')
    for token in ['查看军团经济', '军团基金流水', '查看军火库订单', '完成订单 <订单号>']:
        assert token in text


def test_qqma_current_commands_includes_pocket_palou():
    root = Path(__file__).resolve().parents[2]
    text = (root / 'QQManagerAgent' / 'memory' / 'qqagent_current_commands.md').read_text(encoding='utf-8')
    for token in ['pocket_palou（口袋帕佬）', 'help 口袋帕佬', '捕捉 @用户 帕佬球', '神兽帕佬 / 神兽帕佬榜']:
        assert token in text, token


if __name__ == '__main__':
    test_basic_expanded_restores_plugin_introduce_commands()
    test_topic_help_restores_plugin_introduce_commands()
    test_pocket_palou_topic_help_uses_single_text_owner()
    test_help_plugin_uses_its_own_policy_and_services_boundary()
    test_leader_help_keeps_economy_commands()
    test_qqma_current_commands_includes_pocket_palou()
    print('OK: help/plugin introduce sync verified')


def test_help_mention_uses_active_adapter_account():
    for self_id, other_id in [('10001', '10002'), ('10002', '10001')]:
        services = help_services()
        services.framework = replace(services.framework, self_user_ids_lookup=lambda: {self_id})
        plugin = HelpPlugin()
        plugin.setup(services)
        assert plugin.service.is_help_command(f'@{self_id} help')
        assert not plugin.service.is_help_command(f'@{other_id} help')
        assert not plugin.service.is_help_command(f'@{self_id}9 help')
        result = plugin.on_message(PluginContext(content=f'@{self_id} help', user_id='123'))
        assert result.type.value == 'REPLY' and result.reply
        assert not plugin.service.is_help_command('@2267236706 help')
    assert HelpPlugin(services=help_services()).service.is_help_command('help')
