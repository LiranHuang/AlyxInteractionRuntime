from qq_agent_service.app import qqma_session_mirror as mirror


def test_mirror_applies_affinity_and_mentions_json_user_id_before_delivery():
    calls = {'apply': [], 'send': [], 'cursor': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out1',
        'run_id': 'run1',
        'timestamp_ms': 100,
        'text': '{"user_id":"10001","reply":"收到啦","safety":"ok","reason":"","affinity":{"delta":2,"confidence":0.95,"reason_tag":"friendly","reason":"礼貌互动"}}',
    }
    old_all = mirror.active_routes
    old_post = mirror._post_json
    old_apply = mirror.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        def fake_apply(**kwargs):
            calls['apply'].append(kwargs)
            return {'updated': True, 'new_score': 52}
        mirror.apply_affinity_delta = fake_apply
        def fake_send(group_id, text, **kwargs):
            calls['send'].append((group_id, text, kwargs))
            return {'success': True}
        mirror.send_group_reply = fake_send
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_all
        mirror._post_json = old_post
        mirror.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['apply'][0]['user_id'] == '10001'
    assert calls['apply'][0]['delta'] == 2
    assert calls['apply'][0]['message_id'] == 'run1'
    assert calls['send'][0][1] == '收到啦'
    assert calls['send'][0][2]['context']['speaker_user_id'] == '10001'
    assert calls['send'][0][2]['context']['qqma_reply'] is True
    assert calls['send'][0][2]['mention_user_ids'] == ['10001']
    assert calls['send'][0][2]['mention_sender'] is True
    assert calls['cursor'] == [('group:123', 'out1', 100)]


def test_mirror_appends_billing_note_from_turn_context_before_delivery():
    calls = {'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out-billed',
        'run_id': 'run-billed',
        'timestamp_ms': 100,
        'text': '{"user_id":"10001","reply":"可以下载 Epic 启动器喵","safety":"ok","reason":"help"}',
    }
    old_all = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = mirror.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {'task_type': 'chat', 'speaker_user_id': '10001', 'billing_note': '已自动扣除 1 功勋与Alyx对话。当前可用对话次数5，可用功勋 9。'}
        mirror.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_all
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        mirror.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['send'][0][1] == '可以下载 Epic 启动器喵\n（已自动扣除 1 功勋与Alyx对话。当前可用对话次数5，可用功勋 9。）'


def test_mirror_observed_non_at_applies_affinity_without_mentioning_speaker():
    calls = {'apply': [], 'send': [], 'cursor': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out-observed',
        'run_id': 'run-observed',
        'timestamp_ms': 101,
        'text': '{"user_id":"10001","reply":"这梗有点会玩喵","safety":"ok","reason":"social","affinity":{"delta":1,"confidence":0.8,"reason_tag":"playful_banter","reason":"活跃玩梗互动"}}',
    }
    old_all = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = mirror.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {'task_type': 'observed_group_chat', 'speaker_user_id': '10001'}
        mirror.apply_affinity_delta = lambda **kwargs: calls['apply'].append(kwargs) or {'updated': True, 'new_score': 53}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_all
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        mirror.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['apply'][0]['user_id'] == '10001'
    assert calls['send'][0][1] == '这梗有点会玩喵'
    assert calls['send'][0][2]['context']['speaker_user_id'] == '10001'
    assert calls['send'][0][2]['context']['task_type'] == 'observed_group_chat'
    assert calls['send'][0][2]['context']['lane'] == 'observed'
    assert calls['send'][0][2]['mention_user_ids'] == []
    assert calls['send'][0][2]['mention_sender'] is False
    assert calls['cursor'] == [('group:123', 'out-observed', 101)]


def test_mirror_observed_non_at_without_output_run_id_uses_session_timestamp_fallback():
    calls = {'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out-observed-no-run',
        'timestamp_ms': 200,
        'text': '{"user_id":"10001","reply":"对的喵～ 打满 30 场就行。","safety":"ok","reason":"","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""}}',
    }
    old_all = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_latest = mirror.latest_turn_for_session_before
    old_apply = mirror.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {}
        mirror.latest_turn_for_session_before = lambda session_id, timestamp_ms: {'task_type': 'observed_group_chat', 'speaker_user_id': '10001'}
        mirror.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_all
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        mirror.latest_turn_for_session_before = old_latest
        mirror.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['send'][0][2]['mention_user_ids'] == []
    assert calls['send'][0][2]['mention_sender'] is False


def test_mirror_sends_clean_reply_when_media_precedes_json_shell():
    calls = {'apply': [], 'send': []}
    route = {'route_key': 'private:534612161', 'session_id': 'sess1', 'scene': 'private', 'user_id': '534612161'}
    output = {
        'id': 'out-media-json',
        'run_id': 'run-media-json',
        'timestamp_ms': 102,
        'text': 'MEDIA:/tmp/cat.png\n\n{"user_id":"534612161","reply":"图来了喵","safety":"ok","reason":"image","affinity":{"delta":1,"confidence":0.95,"reason_tag":"image_reply","reason":"带图回复"}}',
    }
    old_all = mirror.active_routes
    old_post = mirror._post_json
    old_apply = mirror.apply_affinity_delta
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        def fake_apply(**kwargs):
            calls['apply'].append(kwargs)
            return {'updated': True, 'new_score': 100}
        mirror.apply_affinity_delta = fake_apply
        mirror.send_private_reply = lambda user_id, text, **kwargs: calls['send'].append((user_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_all
        mirror._post_json = old_post
        mirror.apply_affinity_delta = old_apply
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['apply'][0]['user_id'] == '534612161'
    assert calls['apply'][0]['delta'] == 1
    assert calls['send'][0][1] == '图来了喵\nMEDIA:/tmp/cat.png'
    assert not calls['send'][0][1].lstrip().startswith('{')


def test_mirror_suppresses_internal_delivery_status_after_tool_reply():
    calls = {'send': [], 'cursor': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    outputs = [
        {'id': 'tool-visible', 'timestamp_ms': 100, 'text': '军团信息查到了喵，主人请看～'},
        {'id': 'internal-status', 'timestamp_ms': 101, 'text': 'No further action needed — already delivered the clan info in the group chat.'},
    ]
    old_all = mirror.active_routes
    old_post = mirror._post_json
    old_apply = mirror.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': outputs}
        mirror.apply_affinity_delta = lambda **kwargs: {'updated': False, 'reason': 'missing_affinity_or_user'}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_all
        mirror._post_json = old_post
        mirror.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert [call[1] for call in calls['send']] == ['军团信息查到了喵，主人请看～']
    assert calls['cursor'] == [('group:123', 'tool-visible', 100), ('group:123', 'internal-status', 101)]


def test_mirror_does_not_guess_mention_when_json_user_id_missing():
    calls = {'apply': [], 'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {'id': 'out2', 'timestamp_ms': 101, 'text': '{"reply":"补充一句","safety":"ok","reason":""}'}
    old_all = mirror.active_routes
    old_post = mirror._post_json
    old_apply = mirror.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.apply_affinity_delta = lambda **kwargs: calls['apply'].append(kwargs) or {'updated': False, 'reason': 'missing_affinity_or_user'}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_all
        mirror._post_json = old_post
        mirror.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['apply'] == []
    assert calls['send'][0][2]['context']['speaker_user_id'] == ''
    assert calls['send'][0][2]['context']['qqma_reply'] is True
    assert calls['send'][0][2]['mention_user_ids'] == []
    assert calls['send'][0][2]['mention_sender'] is False


def test_mirror_skips_stale_previous_run_output_when_new_run_is_active():
    calls = {'send': [], 'cursor': []}
    route = {
        'route_key': 'group:123',
        'session_id': 'sess1',
        'scene': 'group',
        'group_id': '123',
        'active_run_ids': ['run-new'],
        'qqma_last_submit_ms': 500,
    }
    output = {
        'id': 'out-old',
        'run_id': 'run-old',
        'timestamp_ms': 480,
        'text': '{"user_id":"10001","reply":"这是上一轮回复","safety":"ok"}',
    }
    old_all = mirror.active_routes
    old_post = mirror._post_json
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.send_group_reply = lambda *a, **k: calls['send'].append((a, k)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_all
        mirror._post_json = old_post
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 0
    assert calls['send'] == []
    assert calls['cursor'] == [('group:123', 'out-old', 480)]


def test_mirror_logs_delivery_mismatch_when_send_result_context_missing():
    calls = {'audit': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {'id': 'out-mismatch', 'run_id': 'run-mismatch', 'timestamp_ms': 105, 'text': '{"user_id":"10001","reply":"收到","safety":"ok"}'}
    old_all = mirror.active_routes
    old_post = mirror._post_json
    old_send = mirror.send_group_reply
    old_apply = mirror.apply_affinity_delta
    old_audit = mirror.audit
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.send_group_reply = lambda *a, **k: {'success': True}
        mirror.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.audit = lambda event_type, **payload: calls['audit'].append((event_type, payload))
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_all
        mirror._post_json = old_post
        mirror.send_group_reply = old_send
        mirror.apply_affinity_delta = old_apply
        mirror.audit = old_audit
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert any(e == 'mirror_delivery_mismatch' and p.get('reason') == 'send_result_context_missing' for e, p in calls['audit'])


def test_mirror_private_tool_activity_emits_progress_note():
    calls = {'note': 0}
    route = {'route_key': 'private:12345', 'session_id': 'sess-private', 'scene': 'private', 'user_id': '12345', 'active_run_ids': ['run-x'], 'qqma_poll_state': 'pending', 'qqma_typing_until_ms': 9999999999999}
    outputs = [{'id': 'tool-1', 'output_type': 'tool_activity', 'run_id': 'run-x', 'timestamp_ms': 100, 'text': 'NO_REPLY'}]
    old_all = mirror.active_routes
    old_post = mirror._post_json
    old_send_private = mirror.send_private_reply
    old_typing = mirror._send_private_typing_status
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': outputs}
        mirror.send_private_reply = lambda user_id, text, **kwargs: calls.__setitem__('note', calls['note'] + 1) or {'success': True, 'session_id': kwargs.get('context', {}).get('session_id', ''), 'output_id': kwargs.get('context', {}).get('output_id', '')}
        mirror._send_private_typing_status = lambda *a, **k: True
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_all
        mirror._post_json = old_post
        mirror.send_private_reply = old_send_private
        mirror._send_private_typing_status = old_typing
    assert delivered == 0
    assert calls['note'] >= 1


def test_mirror_non_observed_falls_back_to_turn_speaker_when_json_user_id_missing():
    calls = {'apply': [], 'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {'id': 'out2b', 'run_id': 'run2b', 'timestamp_ms': 102, 'text': '{"reply":"补充一句","safety":"ok","reason":""}'}
    old_all = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = mirror.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {'task_type': 'chat', 'speaker_user_id': '10001'}
        mirror.apply_affinity_delta = lambda **kwargs: calls['apply'].append(kwargs) or {'updated': False, 'reason': 'no_delta'}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_all
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        mirror.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['apply'] == []
    assert calls['send'][0][2]['context']['speaker_user_id'] == '10001'
    assert calls['send'][0][2]['mention_user_ids'] == ['10001']
    assert calls['send'][0][2]['mention_sender'] is True


if __name__ == '__main__':
    test_mirror_applies_affinity_and_mentions_json_user_id_before_delivery()
    test_mirror_appends_billing_note_from_turn_context_before_delivery()
    test_mirror_observed_non_at_applies_affinity_without_mentioning_speaker()
    test_mirror_observed_non_at_without_output_run_id_uses_session_timestamp_fallback()
    test_mirror_sends_clean_reply_when_media_precedes_json_shell()
    test_mirror_suppresses_internal_delivery_status_after_tool_reply()
    test_mirror_does_not_guess_mention_when_json_user_id_missing()
    test_mirror_skips_stale_previous_run_output_when_new_run_is_active()
    test_mirror_logs_delivery_mismatch_when_send_result_context_missing()
    test_mirror_private_tool_activity_emits_progress_note()
    test_mirror_non_observed_falls_back_to_turn_speaker_when_json_user_id_missing()
    print('OK: QQMA mirror affinity/user_id routing verified')
