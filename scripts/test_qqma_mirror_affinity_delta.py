from qq_agent_service.app import qqma_session_mirror as mirror


def test_mirror_applies_affinity_before_delivery():
    calls = {'apply': [], 'send': [], 'cursor': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out1',
        'run_id': 'run1',
        'timestamp_ms': 100,
        'text': '{"reply":"收到啦","safety":"ok","reason":"","affinity":{"delta":2,"confidence":0.95,"reason_tag":"friendly","reason":"礼貌互动"}}',
    }
    old_all = mirror.all_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_latest_turn = mirror.latest_turn_for_session
    old_apply = mirror.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.all_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {'session_id': 'sess1', 'speaker_user_id': 'u1'}
        mirror.latest_turn_for_session = lambda session_id: {}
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
        mirror.all_routes = old_all
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        mirror.latest_turn_for_session = old_latest_turn
        mirror.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['apply'][0]['user_id'] == 'u1'
    assert calls['apply'][0]['delta'] == 2
    assert calls['apply'][0]['message_id'] == 'run1'
    assert calls['send'][0][1] == '收到啦'
    assert calls['send'][0][2]['context']['speaker_user_id'] == 'u1'
    assert calls['send'][0][2]['context']['qqma_reply'] is True
    assert calls['cursor'] == [('group:123', 'out1', 100)]


def test_mirror_sends_clean_reply_when_media_precedes_json_shell():
    calls = {'apply': [], 'send': []}
    route = {'route_key': 'private:534612161', 'session_id': 'sess1', 'scene': 'private', 'user_id': '534612161'}
    output = {
        'id': 'out-media-json',
        'run_id': 'run-media-json',
        'timestamp_ms': 102,
        'text': 'MEDIA:/tmp/cat.png\n\n{"reply":"图来了喵","safety":"ok","reason":"image","affinity":{"delta":1,"confidence":0.95,"reason_tag":"image_reply","reason":"带图回复"}}',
    }
    old_all = mirror.all_routes
    old_post = mirror._post_json
    old_apply = mirror.apply_affinity_delta
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.all_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        def fake_apply(**kwargs):
            calls['apply'].append(kwargs)
            return {'updated': True, 'new_score': 100}
        mirror.apply_affinity_delta = fake_apply
        mirror.send_private_reply = lambda user_id, text, **kwargs: calls['send'].append((user_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.all_routes = old_all
        mirror._post_json = old_post
        mirror.apply_affinity_delta = old_apply
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['apply'][0]['delta'] == 1
    assert calls['send'][0][1] == '图来了喵\nMEDIA:/tmp/cat.png'
    assert not calls['send'][0][1].lstrip().startswith('{')


def test_mirror_uses_latest_session_turn_when_output_has_no_run_id():
    calls = {'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {'id': 'out2', 'timestamp_ms': 101, 'text': '{"reply":"补充一句","safety":"ok","reason":""}'}
    old_all = mirror.all_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_latest_turn = mirror.latest_turn_for_session
    old_apply = mirror.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.all_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {}
        mirror.latest_turn_for_session = lambda session_id: {'session_id': 'sess1', 'speaker_user_id': 'u2'}
        mirror.apply_affinity_delta = lambda **kwargs: {'updated': False, 'reason': 'no_delta'}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.all_routes = old_all
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        mirror.latest_turn_for_session = old_latest_turn
        mirror.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['send'][0][2]['context']['speaker_user_id'] == 'u2'
    assert calls['send'][0][2]['context']['qqma_reply'] is True
    assert calls['send'][0][2]['mention_user_ids'] == ['u2']


if __name__ == '__main__':
    test_mirror_applies_affinity_before_delivery()
    test_mirror_sends_clean_reply_when_media_precedes_json_shell()
    test_mirror_uses_latest_session_turn_when_output_has_no_run_id()
    print('OK: QQMA mirror affinity delta verified')
