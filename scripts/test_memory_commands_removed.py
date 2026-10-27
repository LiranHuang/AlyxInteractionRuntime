from __future__ import annotations

from scripts.help_plugin_test_support import help_services
from qq_agent_service.app.manager_core import classify_task_type
from plugins.help import policy
from plugins.non_at_business.runtime import route as non_at_route
from qq_agent_service.app.router import route as skill_route


def test_memory_commands_are_not_qqa_skills() -> None:
    ctx = {'scene': 'group', 'group_id': '1072756612', 'user_id': '534612161'}
    for text in ['记住 这件事', '记住：这件事', '记忆 这件事', '查看我的记忆', '记忆清理预览', '执行记忆清理']:
        assert skill_route(text, ctx) is None, text
        assert non_at_route(text, ctx) is None, text


def test_memory_words_route_as_normal_chat_or_safe_other_task() -> None:
    assert classify_task_type('记住：这件事') in {'chat', 'chat_long'}
    assert classify_task_type('记忆 这件事') in {'chat', 'chat_long'}
    assert classify_task_type('查看我的记忆') in {'chat', 'chat_long'}
    assert classify_task_type('重建知识库索引') == 'knowledge_rebuild_command'


def test_help_no_longer_advertises_qqa_memory_commands() -> None:
    services = help_services()
    basic, _ = policy.get_help_reply('help 展开', '534612161', services)
    master, _ = policy.get_help_reply('help master 534612161 展开', '534612161', services)
    combined = f'{basic}\n{master}'
    for forbidden in ['我的记忆', '查看我的记忆', '清除我的记忆', '记忆清理预览', '执行记忆清理', '查看记忆', '更新记忆', '记住：<内容>', '忘记：<内容>']:
        assert forbidden not in combined, forbidden


if __name__ == '__main__':
    test_memory_commands_are_not_qqa_skills()
    test_memory_words_route_as_normal_chat_or_safe_other_task()
    test_help_no_longer_advertises_qqa_memory_commands()
    print('OK: QQA memory commands removed')
