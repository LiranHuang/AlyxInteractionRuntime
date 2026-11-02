from __future__ import annotations

from scripts.help_plugin_test_support import help_services
from alyx_interaction_runtime.app.manager_client import classify_task_type
from plugins.help import policy


def test_memory_words_route_as_normal_chat_or_safe_other_task() -> None:
    assert classify_task_type('记住：这件事') in {'chat', 'chat_long'}
    assert classify_task_type('记忆 这件事') in {'chat', 'chat_long'}
    assert classify_task_type('查看我的记忆') in {'chat', 'chat_long'}
    assert classify_task_type('重建知识库索引') == 'chat'


def test_help_no_longer_advertises_alyx_memory_commands() -> None:
    services = help_services()
    basic, _ = policy.get_help_reply('help 展开', '534612161', services)
    master, _ = policy.get_help_reply('help master 534612161 展开', '534612161', services)
    combined = f'{basic}\n{master}'
    for forbidden in ['我的记忆', '查看我的记忆', '清除我的记忆', '记忆清理预览', '执行记忆清理', '查看记忆', '更新记忆', '记住：<内容>', '忘记：<内容>']:
        assert forbidden not in combined, forbidden
    for stale in ['重建资料索引', '查看 worker 状态', '查看最近错误', '查看功能开关', '查看群注册表', '用户画像 / 好感度维护']:
        assert stale not in master, stale
    for owned in ['查看系统状态', '重置本群上下文', '干部列表', '授权团长 @用户', '撤销副团长 @用户']:
        assert owned in master, owned


if __name__ == '__main__':
    test_memory_words_route_as_normal_chat_or_safe_other_task()
    test_help_no_longer_advertises_alyx_memory_commands()
    print('OK: AIR memory commands removed')
