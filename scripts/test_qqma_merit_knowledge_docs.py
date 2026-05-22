from __future__ import annotations

from pathlib import Path

ROOT = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/qqagent_plugin_introduce')
CURRENT = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/qqagent_current_commands.md')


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
    assert '团长 10 功勋/周' in weekly
    assert '副团长 5 功勋/周' in weekly


if __name__ == '__main__':
    test_weekly_merit_salary_priority_is_in_qqma_knowledge_docs()
    print('OK: QQMA merit salary-priority knowledge docs verified')
