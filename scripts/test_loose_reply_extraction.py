from __future__ import annotations

from alyx_interaction_runtime.app.reply_normalizer import final_outbound_text_guard, normalize_model_reply, normalize_model_reply_with_metadata, normalize_outbound_reply


BAD_REPLY = '{reply:"好，主人再试一次", safety:"ok", reason:"casual"}'
TRUNCATED_QUOTED_REPLY = '{"reply":"好，主人再试一次", "safety":"ok"'
UNESCAPED_INNER_QUOTES_REPLY = '{"reply":"（看了看截图）好啦喵～已经把脚本里的"发送至总群"改成"发送至干部群"了！下周一14:00发提醒的时候就会说干部群啦～","safety":"ok","reason":"完成修改","affinity":{"delta":0,"confidence":0.9,"reason_tag":"task_completed","reason":"按要求完成修改"}}'
PLAIN_REPLY = '好，主人再试一次'
MEDIA_PREFIXED_JSON_REPLY = 'MEDIA:/tmp/cat.png\n\n{"user_id":"123456789","reply":"图来了喵","safety":"ok","reason":"image","affinity":{"delta":1,"confidence":0.9,"reason_tag":"image_reply","reason":"带图回复"}}'
MEDIA_SAME_LINE_JSON_REPLY = 'MEDIA:/tmp/cat.png {"reply":"图来了喵","safety":"ok","reason":"image","affinity":{"delta":1,"confidence":0.9,"reason_tag":"image_reply","reason":"带图回复"}}'
EMPTY_JSON_REPLY = '{"user_id":"1310066977","reply":"","safety":"ok","reason":"","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""}}'
EMBEDDED_STICKER_JSON_REPLY = 'This is the "疯狂星期四 v50" meme written in classical Chinese. Quite creative actually. Let me respond in character.\n\n{"user_id":"1239258344","reply":"好家伙，连疯狂星期四v50都能写成古文祭文了是吧？\n[[sticker:cat_meme_tease]]\n你这不是求V50，你这是要开坛作法召唤肯德基祖师爷喵。","safety":"ok","reason":"","affinity":{"delta":0,"confidence":0.5,"reason_tag":"humor","reason":"幽默回应文言文版 v50 梗"}}'
CORRUPTED_SILENCE_FRAGMENT = 'NO_REPLY"""message_confidence": {"score":0.5,"stance":"uncertain"}'


def test_non_json_reply_shell_extracts_reply_text() -> None:
    assert normalize_model_reply(BAD_REPLY) == '好，主人再试一次'
    assert final_outbound_text_guard(BAD_REPLY) == '好，主人再试一次'
    prepared = normalize_outbound_reply(BAD_REPLY)
    assert prepared['reply'] == '好，主人再试一次'
    assert prepared['segments'] == ['好，主人再试一次']


def test_truncated_json_like_reply_extracts_reply_text() -> None:
    assert normalize_model_reply(TRUNCATED_QUOTED_REPLY) == '好，主人再试一次'
    prepared = normalize_outbound_reply(TRUNCATED_QUOTED_REPLY)
    assert prepared['reply'] == '好，主人再试一次'


def test_unescaped_inner_quotes_do_not_truncate_reply() -> None:
    expected = '（看了看截图）好啦喵～已经把脚本里的"发送至总群"改成"发送至干部群"了！下周一14:00发提醒的时候就会说干部群啦～'
    assert normalize_model_reply(UNESCAPED_INNER_QUOTES_REPLY) == expected
    assert final_outbound_text_guard(UNESCAPED_INNER_QUOTES_REPLY) == expected
    prepared = normalize_outbound_reply(UNESCAPED_INNER_QUOTES_REPLY)
    assert prepared['reply'] == expected


def test_plain_text_still_passes_through() -> None:
    assert normalize_model_reply(PLAIN_REPLY) == PLAIN_REPLY
    assert final_outbound_text_guard(PLAIN_REPLY) == PLAIN_REPLY


def test_media_prefixed_json_shell_unwraps_reply_and_keeps_media() -> None:
    expected = '图来了喵\nMEDIA:/tmp/cat.png'
    assert normalize_model_reply(MEDIA_PREFIXED_JSON_REPLY) == expected
    prepared = normalize_outbound_reply(MEDIA_PREFIXED_JSON_REPLY)
    assert prepared['reply'] == expected
    normalized = normalize_model_reply_with_metadata(MEDIA_PREFIXED_JSON_REPLY)
    assert normalized['reply'] == expected
    assert normalized['metadata']['affinity']['delta'] == 1
    assert normalized['metadata']['user_id'] == '123456789'


def test_same_line_media_json_shell_unwraps_reply_and_keeps_media() -> None:
    assert normalize_model_reply(MEDIA_SAME_LINE_JSON_REPLY) == '图来了喵\nMEDIA:/tmp/cat.png'


def test_empty_json_reply_is_silence_not_format_error() -> None:
    assert normalize_model_reply(EMPTY_JSON_REPLY) == 'NO_REPLY'
    normalized = normalize_model_reply_with_metadata(EMPTY_JSON_REPLY)
    assert normalized['reply'] == 'NO_REPLY'
    assert normalized['metadata']['user_id'] == '1310066977'
    outbound = normalize_outbound_reply(normalized['reply'])
    assert outbound['no_reply'] is True
    assert outbound['reply'] == ''


def test_corrupted_silence_fragment_is_not_delivered_as_text() -> None:
    variants = [
        CORRUPTED_SILENCE_FRAGMENT,
        'NO_REPLY","message_confidence":{"score":0.5,"stance":"uncertain"}',
        '__NO_REPLY__ , "affinity":{"delta_affinity":0}',
    ]
    for raw in variants:
        assert normalize_model_reply(raw) == 'NO_REPLY'
        assert normalize_model_reply_with_metadata(raw)['reply'] == 'NO_REPLY'
        outbound = normalize_outbound_reply(raw)
        assert outbound['no_reply'] is True
        assert outbound['reply'] == ''
        assert outbound['segments'] == []

    # The guard is deliberately narrow: ordinary prose that mentions the
    # protocol token must remain visible.
    prose = 'NO_REPLY 是什么意思？'
    assert normalize_model_reply(prose) == prose
    assert normalize_outbound_reply(prose)['reply'] == prose


def test_embedded_json_shell_discards_preamble_and_keeps_sticker_token() -> None:
    expected = '好家伙，连疯狂星期四v50都能写成古文祭文了是吧？\n[[sticker:cat_meme_tease]]\n你这不是求V50，你这是要开坛作法召唤肯德基祖师爷喵。'
    assert normalize_model_reply(EMBEDDED_STICKER_JSON_REPLY) == expected
    prepared = normalize_outbound_reply(EMBEDDED_STICKER_JSON_REPLY)
    assert prepared['reply'] == expected
    assert prepared['json_shell_detected'] is True
    normalized = normalize_model_reply_with_metadata(EMBEDDED_STICKER_JSON_REPLY)
    assert normalized['reply'] == expected
    assert normalized['metadata']['user_id'] == '1239258344'
    assert normalized['metadata']['affinity']['reason_tag'] == 'humor'


if __name__ == '__main__':
    test_non_json_reply_shell_extracts_reply_text()
    test_truncated_json_like_reply_extracts_reply_text()
    test_unescaped_inner_quotes_do_not_truncate_reply()
    test_plain_text_still_passes_through()
    test_media_prefixed_json_shell_unwraps_reply_and_keeps_media()
    test_same_line_media_json_shell_unwraps_reply_and_keeps_media()
    test_empty_json_reply_is_silence_not_format_error()
    test_corrupted_silence_fragment_is_not_delivered_as_text()
    test_embedded_json_shell_discards_preamble_and_keeps_sticker_token()
    print('OK: loose reply extraction verified')


def test_embedded_reply_shell_accepts_plugin_declared_field_names():
    raw = '前缀 {"reply":"你好", "custom_plugin_output":{"x":1}}'
    assert normalize_model_reply(raw) == '你好'


def test_malformed_reply_shell_uses_generic_field_boundary():
    raw = '{"reply":"改成"干部群"了", "custom_plugin_output":{"x":1}}'
    assert normalize_model_reply(raw) == '改成"干部群"了'


def test_only_declared_plugin_metadata_is_preserved_and_reserved_fields_blocked():
    raw = {'reply': 'ok', 'custom_plugin_output': {'v': 1}, 'undeclared': {'v': 2},
           'air_output_action': {'kind': 'poke'}, 'safety': 'raw-private'}
    result = normalize_model_reply_with_metadata(raw, plugin_keys={'custom_plugin_output', 'air_output_action', 'safety'})
    assert result['metadata']['custom_plugin_output'] == {'v': 1}
    assert 'undeclared' not in result['metadata']
    assert 'air_output_action' not in result['metadata']
    assert 'safety' not in result['metadata']


def test_declared_plugin_metadata_survives_malformed_shell():
    raw = '{"reply":"改成"干部群"了", "custom_plugin_output":{"v":1}}'
    result = normalize_model_reply_with_metadata(raw, plugin_keys={'custom_plugin_output'})
    assert result['reply'] == '改成"干部群"了'
    assert result['metadata']['custom_plugin_output'] == {'v': 1}


def test_metadata_declaration_failure_does_not_block_visible_reply(monkeypatch):
    from alyx_interaction_runtime.app import plugin_dispatch
    def fail():
        raise RuntimeError('declaration_unavailable')
    monkeypatch.setattr(plugin_dispatch, 'declared_qqma_model_metadata_keys', fail)
    result = normalize_model_reply_with_metadata({'reply': 'hello', 'scene': {'v': 1}})
    assert result['reply'] == 'hello'
    assert 'scene' not in result['metadata']


def test_configured_plugins_supply_output_and_event_metadata_keys():
    from alyx_interaction_runtime.app.plugin_dispatch import declared_qqma_model_metadata_keys
    keys = declared_qqma_model_metadata_keys()
    assert {'scene', 'affinity', 'item_changes', 'memory_build_evidence', 'meme_learning'} <= keys


def test_silence_with_arbitrary_plugin_metadata_never_leaks():
    assert normalize_model_reply('NO_REPLY","custom_plugin_field":{"value":1}') == 'NO_REPLY'
    assert normalize_model_reply('NO_REPLY foo: bar') == 'NO_REPLY foo: bar'
