from __future__ import annotations

from pathlib import Path

ROOT = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/qqagent_plugin_introduce')
CURRENT = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/qqagent_current_commands.md')


def test_qqma_identity_and_chat_charge_rules_are_in_knowledge_docs():
    docs = {
        'current': CURRENT.read_text(encoding='utf-8'),
        'assets': (ROOT / 'assets_merit_arsenal.md').read_text(encoding='utf-8'),
        'index': (ROOT / '00_all_features_index.md').read_text(encoding='utf-8'),
        'readme': (ROOT / 'README.md').read_text(encoding='utf-8'),
    }
    assert '不同运行层/内部标签，不是不同角色、姐妹、另一个机器人或第三方' in docs['current']
    assert '不要区分“QQA 能/QQMA 不能”' in docs['current']
    assert '第 1、6、11… 次 Alyx/QQMA 对话各自动扣 1 功勋' in docs['current']
    assert '不要说“QQMA 看不到消费记录”' in docs['current']
    assert '功勋账单' in docs['current'] and '资产流水' in docs['current']
    assert '对话扣费/流水回答硬规则' in docs['assets']
    assert '不要说“QQMA 看不到消费记录”' in docs['assets']
    assert '不要说“QQMA 看不到消费记录”' in docs['index']
    assert '不是不同角色' in docs['readme'] and '不要说“去找 QQA”' in docs['readme']


def test_cat_feeding_affinity_tier_rules_are_in_qqma_knowledge_docs():
    current = CURRENT.read_text(encoding='utf-8')
    assets = (ROOT / 'assets_merit_arsenal.md').read_text(encoding='utf-8')
    for text in (current, assets):
        assert '小鱼干低概率 +1' in text
        assert '猫条中概率 +1' in text
        assert '金枪鱼罐头' in text and '较高概率 +1' in text
        assert '三文鱼小方' in text
        assert '猫薄荷饼干' in text
        assert '深海拼盘' in text and '不因价格自动放大好感' in text
        assert '逗猫棒' in text and '纸箱城堡' in text
        assert '紫色心情' in text and '+2/+3 只允许用于稀有关系事件或关键章节节点' in text
        assert '特别贴合可 +2' not in text
        assert '极少数特别场景可 +3' not in text
        assert '不是必涨' in text


def test_weekly_merit_salary_priority_is_in_qqma_knowledge_docs():
    files = [
        ROOT / 'assets_merit_arsenal.md',
        ROOT / 'weekly_legion_report.md',
        ROOT / '00_all_features_index.md',
        CURRENT,
    ]
    for path in files:
        text = path.read_text(encoding='utf-8')
        assert '分团账户' in text, path
        assert '干部工资' in text, path
        assert '不直接发给' in text or '不是直接发给' in text, path
    weekly = (ROOT / 'weekly_legion_report.md').read_text(encoding='utf-8')
    assert '团长 5 功勋/周' in weekly
    assert '副团长 3 功勋/周' in weekly


if __name__ == '__main__':
    test_qqma_identity_and_chat_charge_rules_are_in_knowledge_docs()
    test_cat_feeding_affinity_tier_rules_are_in_qqma_knowledge_docs()
    test_weekly_merit_salary_priority_is_in_qqma_knowledge_docs()
    print('OK: QQMA merit salary-priority knowledge docs verified')
