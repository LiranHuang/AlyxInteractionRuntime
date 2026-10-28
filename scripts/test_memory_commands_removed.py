from __future__ import annotations

from scripts.help_plugin_test_support import help_services
from qq_agent_service.app.manager_client import classify_task_type
from plugins.help import policy


def test_memory_words_route_as_normal_chat_or_safe_other_task() -> None:
    assert classify_task_type('记住：这件事') in {'chat', 'chat_long'}
    assert classify_task_type('记忆 这件事') in {'chat', 'chat_long'}
    assert classify_task_type('查看我的记忆') in {'chat', 'chat_long'}
    assert classify_task_type('重建知识库索引') == 'chat'


def test_help_no_longer_advertises_qqa_memory_commands() -> None:
    services = help_services()
    basic, _ = policy.get_help_reply('help 展开', '534612161', services)
    master, _ = policy.get_help_reply('help master 534612161 展开', '534612161', services)
    combined = f'{basic}\n{master}'
    for forbidden in ['我的记忆', '查看我的记忆', '清除我的记忆', '记忆清理预览', '执行记忆清理', '查看记忆', '更新记忆', '记住：<内容>', '忘记：<内容>']:
        assert forbidden not in combined, forbidden


if __name__ == '__main__':
    test_memory_words_route_as_normal_chat_or_safe_other_task()
    test_help_no_longer_advertises_qqa_memory_commands()
    print('OK: QQA memory commands removed')
