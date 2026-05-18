from __future__ import annotations

from qq_agent_service.app.output_filter import prepare_reply
from qq_agent_service.app.reply_normalizer import final_outbound_text_guard, normalize_model_reply


BAD_REPLY = '{reply:"好，主人再试一次", safety:"ok", reason:"casual"}'
TRUNCATED_QUOTED_REPLY = '{"reply":"好，主人再试一次", "safety":"ok"'
UNESCAPED_INNER_QUOTES_REPLY = '{"reply":"（看了看截图）好啦喵～已经把脚本里的"发送至总群"改成"发送至干部群"了！下周一14:00发提醒的时候就会说干部群啦～","safety":"ok","reason":"完成修改","affinity":{"delta":0,"confidence":0.9,"reason_tag":"task_completed","reason":"按要求完成修改"}}'
PLAIN_REPLY = '好，主人再试一次'


def test_non_json_reply_shell_extracts_reply_text() -> None:
    assert normalize_model_reply(BAD_REPLY) == '好，主人再试一次'
    assert final_outbound_text_guard(BAD_REPLY) == '好，主人再试一次'
    prepared = prepare_reply(BAD_REPLY, task_type='chat', content='再试一次', scene='group')
    assert prepared['reply'] == '好，主人再试一次'
    assert prepared['segments'] == ['好，主人再试一次']


def test_truncated_json_like_reply_extracts_reply_text() -> None:
    assert normalize_model_reply(TRUNCATED_QUOTED_REPLY) == '好，主人再试一次'
    prepared = prepare_reply(TRUNCATED_QUOTED_REPLY, task_type='chat', content='再试一次', scene='group')
    assert prepared['reply'] == '好，主人再试一次'


def test_unescaped_inner_quotes_do_not_truncate_reply() -> None:
    expected = '（看了看截图）好啦喵～已经把脚本里的"发送至总群"改成"发送至干部群"了！下周一14:00发提醒的时候就会说干部群啦～'
    assert normalize_model_reply(UNESCAPED_INNER_QUOTES_REPLY) == expected
    assert final_outbound_text_guard(UNESCAPED_INNER_QUOTES_REPLY) == expected
    prepared = prepare_reply(UNESCAPED_INNER_QUOTES_REPLY, task_type='chat', content='改成干部群', scene='private')
    assert prepared['reply'] == expected


def test_plain_text_still_passes_through() -> None:
    assert normalize_model_reply(PLAIN_REPLY) == PLAIN_REPLY
    assert final_outbound_text_guard(PLAIN_REPLY) == PLAIN_REPLY


if __name__ == '__main__':
    test_non_json_reply_shell_extracts_reply_text()
    test_truncated_json_like_reply_extracts_reply_text()
    test_unescaped_inner_quotes_do_not_truncate_reply()
    test_plain_text_still_passes_through()
    print('OK: loose reply extraction verified')
