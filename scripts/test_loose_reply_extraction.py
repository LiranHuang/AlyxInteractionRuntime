from __future__ import annotations

from qq_agent_service.app.output_filter import prepare_reply
from qq_agent_service.app.reply_normalizer import final_outbound_text_guard, normalize_model_reply


BAD_REPLY = '{reply:"好，主人再试一次", safety:"ok", reason:"casual"}'
TRUNCATED_QUOTED_REPLY = '{"reply":"好，主人再试一次", "safety":"ok"'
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


def test_plain_text_still_passes_through() -> None:
    assert normalize_model_reply(PLAIN_REPLY) == PLAIN_REPLY
    assert final_outbound_text_guard(PLAIN_REPLY) == PLAIN_REPLY


if __name__ == '__main__':
    test_non_json_reply_shell_extracts_reply_text()
    test_truncated_json_like_reply_extracts_reply_text()
    test_plain_text_still_passes_through()
    print('OK: loose reply extraction verified')
