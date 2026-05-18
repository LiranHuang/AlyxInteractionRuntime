#!/usr/bin/env python3
from qq_agent_service.app.output_filter import prepare_reply


def test_media_directive_paths_survive_output_safety_filter():
    raw = (
        '这些猫猫给主人看看喵\n'
        'MEDIA:/home/leon/OpenClawWorkspaces/QQManagerAgent/test_cat1.jpg\n'
        '普通路径 /home/leon/secret.txt 应该继续被过滤'
    )
    result = prepare_reply(raw, task_type='chat', content='猫猫表情', scene='private')
    reply = result['reply']
    assert 'MEDIA:/home/leon/OpenClawWorkspaces/QQManagerAgent/test_cat1.jpg' in reply
    assert '/home/leon/secret.txt' not in reply
    assert '普通路径 [已过滤] 应该继续被过滤' in reply


if __name__ == '__main__':
    test_media_directive_paths_survive_output_safety_filter()
    print('OK: output filter MEDIA directives verified')
