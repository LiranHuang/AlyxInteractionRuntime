from qq_agent_service.app import qqma_session_mirror as mirror

PENDING_FOREVER_MS = 9999999999999


def test_mirror_applies_affinity_and_mentions_json_user_id_before_delivery():
    calls = {'apply': [], 'send': [], 'cursor': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123', 'pending_reply_until_ms': PENDING_FOREVER_MS}
    output = {
        'id': 'out1',
        'run_id': 'run1',
        'timestamp_ms': 100,
        'text': '{"user_id":"10001","reply":"收到啦","safety":"ok","reason":"","affinity":{"delta":2,"confidence":0.95,"reason_tag":"friendly","reason":"礼貌互动"}}',
    }
    old_all = mirror.all_routes
    old_post = mirror._post_json
    old_apply = mirror.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_clear = mirror.clear_route_pending
    try:
        mirror.all_routes = lambda: [route]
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
        mirror.clear_route_pending = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.all_routes = old_all
        mirror._post_json = old_post
        mirror.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.clear_route_pending = old_clear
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


def test_mirror_sends_clean_reply_when_media_precedes_json_shell():
    calls = {'apply': [], 'send': []}
    route = {'route_key': 'private:534612161', 'session_id': 'sess1', 'scene': 'private', 'user_id': '534612161', 'pending_reply_until_ms': PENDING_FOREVER_MS}
    output = {
        'id': 'out-media-json',
        'run_id': 'run-media-json',
        'timestamp_ms': 102,
        'text': 'MEDIA:/tmp/cat.png\n\n{"user_id":"534612161","reply":"图来了喵","safety":"ok","reason":"image","affinity":{"delta":1,"confidence":0.95,"reason_tag":"image_reply","reason":"带图回复"}}',
    }
    old_all = mirror.all_routes
    old_post = mirror._post_json
    old_apply = mirror.apply_affinity_delta
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    old_clear = mirror.clear_route_pending
    try:
        mirror.all_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        def fake_apply(**kwargs):
            calls['apply'].append(kwargs)
            return {'updated': True, 'new_score': 100}
        mirror.apply_affinity_delta = fake_apply
        mirror.send_private_reply = lambda user_id, text, **kwargs: calls['send'].append((user_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        mirror.clear_route_pending = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.all_routes = old_all
        mirror._post_json = old_post
        mirror.apply_affinity_delta = old_apply
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.clear_route_pending = old_clear
    assert delivered == 1
    assert calls['apply'][0]['user_id'] == '534612161'
    assert calls['apply'][0]['delta'] == 1
    assert calls['send'][0][1] == '图来了喵\nMEDIA:/tmp/cat.png'
    assert not calls['send'][0][1].lstrip().startswith('{')


def test_mirror_suppresses_internal_delivery_status_after_tool_reply():
    calls = {'send': [], 'cursor': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123', 'pending_reply_until_ms': PENDING_FOREVER_MS}
    outputs = [
        {'id': 'tool-visible', 'timestamp_ms': 100, 'text': '军团信息查到了喵，主人请看～'},
        {'id': 'internal-status', 'timestamp_ms': 101, 'text': 'No further action needed — already delivered the clan info in the group chat.'},
    ]
    old_all = mirror.all_routes
    old_post = mirror._post_json
    old_apply = mirror.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_clear = mirror.clear_route_pending
    try:
        mirror.all_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': outputs}
        mirror.apply_affinity_delta = lambda **kwargs: {'updated': False, 'reason': 'missing_affinity_or_user'}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        mirror.clear_route_pending = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.all_routes = old_all
        mirror._post_json = old_post
        mirror.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.clear_route_pending = old_clear
    assert delivered == 1
    assert [call[1] for call in calls['send']] == ['军团信息查到了喵，主人请看～']
    assert calls['cursor'] == [('group:123', 'tool-visible', 100), ('group:123', 'internal-status', 101)]


def test_mirror_does_not_guess_mention_when_json_user_id_missing():
    calls = {'apply': [], 'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123', 'pending_reply_until_ms': PENDING_FOREVER_MS}
    output = {'id': 'out2', 'timestamp_ms': 101, 'text': '{"reply":"补充一句","safety":"ok","reason":""}'}
    old_all = mirror.all_routes
    old_post = mirror._post_json
    old_apply = mirror.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_clear = mirror.clear_route_pending
    try:
        mirror.all_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.apply_affinity_delta = lambda **kwargs: calls['apply'].append(kwargs) or {'updated': False, 'reason': 'missing_affinity_or_user'}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        mirror.clear_route_pending = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.all_routes = old_all
        mirror._post_json = old_post
        mirror.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.clear_route_pending = old_clear
    assert delivered == 1
    assert calls['apply'] == []
    assert calls['send'][0][2]['context']['speaker_user_id'] == ''
    assert calls['send'][0][2]['context']['qqma_reply'] is True
    assert calls['send'][0][2]['mention_user_ids'] == []
    assert calls['send'][0][2]['mention_sender'] is False


def test_mirror_skips_non_pending_routes_without_gateway_call():
    calls = {'post': 0}
    old_all = mirror.all_routes
    old_post = mirror._post_json
    try:
        mirror.all_routes = lambda: [{'route_key': 'group:old', 'session_id': 'sess-old', 'scene': 'group', 'group_id': 'old'}]
        mirror._post_json = lambda *a, **k: calls.__setitem__('post', calls['post'] + 1) or {'outputs': []}
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.all_routes = old_all
        mirror._post_json = old_post
    assert delivered == 0
    assert calls['post'] == 0


def test_mirror_keeps_pending_after_silence_until_late_reply_arrives():
    calls = {'send': [], 'cursor': [], 'clear': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123', 'pending_reply_until_ms': PENDING_FOREVER_MS}
    scan_outputs = [
        [{'id': 'quiet', 'timestamp_ms': 100, 'text': 'NO_REPLY'}],
        [{'id': 'late-reply', 'timestamp_ms': 101, 'text': '{"user_id":"10001","reply":"迟到但要发出去喵","safety":"ok","reason":""}'}],
    ]
    old_all = mirror.all_routes
    old_post = mirror._post_json
    old_apply = mirror.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_clear = mirror.clear_route_pending
    try:
        mirror.all_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': scan_outputs.pop(0)}
        mirror.apply_affinity_delta = lambda **kwargs: {'updated': False, 'reason': 'missing_affinity_or_user'}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        mirror.clear_route_pending = lambda route_key: calls['clear'].append(route_key)
        first = mirror.scan_once(worker_url='http://worker')
        second = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.all_routes = old_all
        mirror._post_json = old_post
        mirror.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.clear_route_pending = old_clear
    assert first == 0
    assert second == 1
    assert calls['cursor'] == [('group:123', 'quiet', 100), ('group:123', 'late-reply', 101)]
    assert [call[1] for call in calls['send']] == ['迟到但要发出去喵']
    assert calls['clear'] == ['group:123']


if __name__ == '__main__':
    test_mirror_applies_affinity_and_mentions_json_user_id_before_delivery()
    test_mirror_sends_clean_reply_when_media_precedes_json_shell()
    test_mirror_suppresses_internal_delivery_status_after_tool_reply()
    test_mirror_does_not_guess_mention_when_json_user_id_missing()
    test_mirror_skips_non_pending_routes_without_gateway_call()
    test_mirror_keeps_pending_after_silence_until_late_reply_arrives()
    print('OK: QQMA mirror affinity/user_id routing verified')
