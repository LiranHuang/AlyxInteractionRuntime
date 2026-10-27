import time

from qq_agent_service.app import qqma_session_mirror as mirror
from plugins.persona_progression import plugin as persona_progression


def test_mirror_moderation_event_keeps_dry_run_and_rejects_malformed_results():
    from types import SimpleNamespace
    from qqa_plugin_sdk import PluginResult

    calls = []
    old_emit = mirror.emit_plugin_event
    try:
        mirror.emit_plugin_event = lambda event_type, payload: calls.append((event_type, payload)) or [
            SimpleNamespace(plugin='moderation', result=PluginResult.handoff(payload={'results': [{'ok': True}]})),
        ]
        assert mirror._moderation_event_results(
            [{'action': 'mute'}], group_id='123', source_user_id='10001', source_message_id='out1', dry_run=True,
        ) == [{'ok': True}]
        assert calls == [(
            'qqa.qqma_moderation_actions.v1',
            {'actions': [{'action': 'mute'}], 'group_id': '123', 'user_id': '10001', 'message_id': 'out1', 'dry_run': True},
        )]
        mirror.emit_plugin_event = lambda *_args, **_kwargs: [
            SimpleNamespace(plugin='moderation', result=PluginResult.handoff(payload={'results': ['bad']})),
        ]
        assert mirror._moderation_event_results(
            [{'action': 'mute'}], group_id='123', source_user_id='10001', source_message_id='out1', dry_run=False,
        ) == []
    finally:
        mirror.emit_plugin_event = old_emit


def test_mirror_writes_structured_scene_through_l1_owner():
    calls = []
    old_request = mirror.request_plugin_decision
    old_affinity = mirror._apply_output_affinity
    try:
        def fake_request(plugin, operation, payload):
            assert (plugin, operation) == (
                'persona_progression', 'persona_progression.apply_qqma_possible_scene_metadata.v1',
            )
            calls.append(payload)
            return {'outcome': 'applied', 'result': {'updated': True, 'number': 1}}

        mirror.request_plugin_decision = fake_request
        mirror._apply_output_affinity = lambda *args, **kwargs: {'updated': False}
        result = mirror._apply_output_profile_metadata(
            {'reason': '主人明确说正在上班。', 'scene': {'number': 1, 'text': '主人正在上班', 'confidence': 0.93}},
            {'route_key': 'private:534612161', 'session_id': 'sess-scene', 'user_id': '534612161', 'group_id': ''},
            {'id': 'out-scene'},
            '534612161',
        )
    finally:
        mirror.request_plugin_decision = old_request
        mirror._apply_output_affinity = old_affinity
    assert result['scene']['updated'] is True
    assert calls == [{
        'user_id': '534612161',
        'group_id': '',
        'scene': {'number': 1, 'text': '主人正在上班', 'confidence': 0.93},
        'source_message_id': 'out-scene',
    }]


def test_mirror_profile_projections_are_target_only_and_nonterminal():
    source = __import__('pathlib').Path(mirror.__file__).read_text(encoding='utf-8')
    assert 'build_l1_packet import update_possible_scene' not in source
    assert 'alyx_wardrobe import apply_wardrobe_update' not in source
    calls = []
    old_request = mirror.request_plugin_decision
    old_affinity = mirror._apply_output_affinity
    try:
        def fake_request(plugin, operation, payload):
            calls.append((plugin, operation, payload))
            if operation.endswith('possible_scene_metadata.v1'):
                return {'outcome': 'applied', 'result': {'updated': True, 'number': 1}}
            if operation.endswith('wardrobe_metadata.v1'):
                return {'outcome': 'applied', 'result': {'updated': True, 'action': 'set_current', 'outfit_id': 'o1'}}
            raise AssertionError(operation)

        mirror.request_plugin_decision = fake_request
        mirror._apply_output_affinity = lambda *_args, **_kwargs: {'updated': False}
        result = mirror._apply_output_profile_metadata(
            {'scene': {'number': 1, 'text': '场景', 'confidence': 0.95, 'outfit': {'action': 'set_current', 'id': 'o1'}}},
            {'route_key': 'group:g', 'session_id': 's', 'user_id': 'u', 'group_id': 'g', 'message_id': 'm'},
            {'id': 'out1'}, 'u', 'approval1',
        )
        assert result['scene']['updated'] and result['wardrobe']['updated']
        assert calls == [
            ('persona_progression', 'persona_progression.apply_qqma_possible_scene_metadata.v1', {'user_id': 'u', 'group_id': 'g', 'scene': {'number': 1, 'text': '场景', 'confidence': 0.95, 'outfit': {'action': 'set_current', 'id': 'o1'}}, 'source_message_id': 'out1'}),
            ('persona_progression', 'persona_progression.apply_qqma_wardrobe_metadata.v1', {'update': {'action': 'set_current', 'id': 'o1'}, 'approved_by_user_id': 'u', 'approval_source_message_id': 'approval1', 'group_id': 'g', 'user_id': 'u', 'message_id': 'out1'}),
        ]
        mirror.request_plugin_decision = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('plugin runtime unavailable'))
        result = mirror._apply_output_profile_metadata({}, {'route_key': 'private:u', 'session_id': 's', 'user_id': 'u'}, {'id': 'out2'}, 'u')
        assert result['scene'] == {'updated': False, 'reason': 'scene_metadata_failed'}
    finally:
        mirror.request_plugin_decision = old_request
        mirror._apply_output_affinity = old_affinity


def test_mirror_profile_typed_failure_receipts_keep_stage_audits():
    old_request = mirror.request_plugin_decision
    old_affinity = mirror._apply_output_affinity
    old_audit = mirror.audit
    audits = []
    try:
        def typed_failure(_plugin, operation, _payload):
            if operation.endswith('possible_scene_metadata.v1'):
                return {'outcome': 'failed', 'error': 'RuntimeError:scene store unavailable'}
            if operation.endswith('wardrobe_metadata.v1'):
                return {'outcome': 'failed', 'error': 'ValueError:wardrobe store unavailable'}
            raise AssertionError(operation)

        mirror.request_plugin_decision = typed_failure
        mirror._apply_output_affinity = lambda *_args, **_kwargs: {'updated': False}
        mirror.audit = lambda event_type, **payload: audits.append((event_type, payload))
        result = mirror._apply_output_profile_metadata(
            {'scene': {'outfit': {'action': 'set_current', 'id': 'o1'}}},
            {'route_key': 'group:g', 'session_id': 's', 'user_id': 'u', 'group_id': 'g'},
            {'id': 'out-typed'}, 'u', 'approval-typed',
        )
    finally:
        mirror.request_plugin_decision = old_request
        mirror._apply_output_affinity = old_affinity
        mirror.audit = old_audit
    assert result['scene'] == {'updated': False, 'reason': 'scene_metadata_failed'}
    assert result['wardrobe'] == {'updated': False, 'reason': 'wardrobe_metadata_failed'}
    failed = [(payload['stage'], payload['error_type'], payload['error_message']) for event, payload in audits if event == 'qqma_mirror_profile_metadata_failed']
    assert failed == [
        ('scene', 'RuntimeError', 'RuntimeError:scene store unavailable'),
        ('wardrobe', 'ValueError', 'ValueError:wardrobe store unavailable'),
    ]


def test_mirror_sends_private_chapter_unlock_notice_from_affinity_result():
    calls = []
    old_send = mirror.send_private_reply
    old_notice = mirror._chapter_unlock_notice_text
    try:
        mirror._chapter_unlock_notice_text = lambda uid, ret: f'【章节解锁】{uid}:{ret["chapter"]}'
        mirror.send_private_reply = lambda user_id, text, **kwargs: calls.append((user_id, text, kwargs)) or {'success': True}
        sent = mirror._send_chapter_unlock_notice(
            route={'route_key': 'private:534612161', 'session_id': 'sess1', 'user_id': '534612161'},
            user_id='534612161',
            affinity_ret={'chapter_unlocked': True, 'chapter': 4},
            session_id='sess1',
            output_id='out1',
        )
    finally:
        mirror.send_private_reply = old_send
        mirror._chapter_unlock_notice_text = old_notice

    assert sent['success'] is True
    assert calls == [(
        '534612161',
        '【章节解锁】534612161:4',
        {
            'source': 'qqma_chapter_unlock_notice',
            'context': {
                'session_id': 'sess1',
                'output_id': 'out1',
                'qqma_reply': False,
                'suppress_affinity_display': True,
                'chapter_unlock_notice': True,
            },
            'dedupe_ttl_seconds': 3600,
        },
    )]


def test_chapter_unlock_notice_is_persona_owned_and_mirror_fail_closed():
    from qqa_plugin_sdk import PluginContext, PluginResultType

    plugin = persona_progression.PersonaProgressionPlugin()
    old_notice = persona_progression.get_chapter_unlock_notice_text
    old_request = mirror.request_plugin_decision
    try:
        calls = []
        persona_progression.get_chapter_unlock_notice_text = lambda user_id, affinity_ret: calls.append((user_id, affinity_ret)) or '【章节解锁】C4'
        result = plugin.on_message(PluginContext.from_legacy('', {
            '_qqa_internal_operation': persona_progression.CHAPTER_UNLOCK_NOTICE_OPERATION,
            '_qqa_internal_payload': {'user_id': 'u-1', 'affinity_ret': {'chapter_unlocked': True, 'chapter': 4}},
        }))
        assert result.type == PluginResultType.REPLY
        assert result.payload['decision'] == {'outcome': 'available', 'result': {'text': '【章节解锁】C4'}}
        assert calls == [('u-1', {'chapter_unlocked': True, 'chapter': 4})]

        requests = []
        def available(plugin_name, operation, payload):
            requests.append((plugin_name, operation, payload))
            return {'outcome': 'available', 'result': {'text': '【章节解锁】C4'}}
        mirror.request_plugin_decision = available
        assert mirror._chapter_unlock_notice_text('u-1', {'chapter_unlocked': True, 'chapter': 4}) == '【章节解锁】C4'
        assert requests == [('persona_progression', persona_progression.CHAPTER_UNLOCK_NOTICE_OPERATION, {
            'user_id': 'u-1', 'affinity_ret': {'chapter_unlocked': True, 'chapter': 4},
        })]

        for decision in (None, {'outcome': 'failed', 'error': 'store unavailable'}, {'outcome': 'available', 'result': {'text': 1}}, {'outcome': 'available', 'result': {'text': '', 'extra': True}}):
            mirror.request_plugin_decision = lambda *_args, decision=decision, **_kwargs: decision
            assert mirror._chapter_unlock_notice_text('u-1', {'chapter_unlocked': True}) == ''
        mirror.request_plugin_decision = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('dispatch unavailable'))
        assert mirror._chapter_unlock_notice_text('u-1', {'chapter_unlocked': True}) == ''
    finally:
        persona_progression.get_chapter_unlock_notice_text = old_notice
        mirror.request_plugin_decision = old_request

    source = __import__('pathlib').Path(mirror.__file__).read_text(encoding='utf-8')
    assert 'get_chapter_unlock_notice_text' not in source


def test_mirror_applies_affinity_and_mentions_json_user_id_before_delivery():
    calls = {'apply': [], 'send': [], 'cursor': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out1',
        'run_id': 'run1',
        'timestamp_ms': 100,
        'text': '{"user_id":"10001","reply":"收到啦","safety":"ok","reason":"","affinity":{"delta":2,"confidence":0.95,"reason_tag":"friendly","reason":"礼貌互动"}}',
    }
    old_active = mirror.active_routes
    old_expire = mirror.expire_pending_routes_without_final
    old_post = mirror._post_json
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror.expire_pending_routes_without_final = lambda: []
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        def fake_apply(**kwargs):
            calls['apply'].append(kwargs)
            return {'updated': True, 'new_score': 52}
        persona_progression.apply_affinity_delta = fake_apply
        def fake_send(group_id, text, **kwargs):
            calls['send'].append((group_id, text, kwargs))
            return {'success': True}
        mirror.send_group_reply = fake_send
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror.expire_pending_routes_without_final = old_expire
        mirror._post_json = old_post
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['apply'][0]['user_id'] == '10001'
    assert calls['apply'][0]['delta'] == 2
    assert calls['apply'][0]['message_id'] == 'out1'
    assert calls['send'][0][1] == '收到啦'
    assert calls['send'][0][2]['context']['speaker_user_id'] == '10001'
    assert calls['send'][0][2]['context']['qqma_reply'] is True
    assert calls['send'][0][2]['mention_user_ids'] == ['10001']
    assert calls['send'][0][2]['mention_sender'] is True
    assert calls['cursor'] == [('group:123', 'out1', 100)]


def test_mirror_hides_daily_access_billing_note_from_turn_context_before_delivery():
    calls = {'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out-billed',
        'run_id': 'run-billed',
        'timestamp_ms': 100,
        'text': '{"user_id":"10001","reply":"可以下载 Epic 启动器喵","safety":"ok","reason":"help"}',
    }
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {'task_type': 'chat', 'speaker_user_id': '10001', 'billing_note': '已自动扣除 1 功勋与Alyx对话。当前可用对话次数5，可用功勋 9。'}
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['send'][0][1] == '可以下载 Epic 启动器喵'


def test_mirror_keeps_extra_usage_billing_note_after_hiding_daily_access_note():
    calls = {'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out-extra-billed',
        'run_id': 'run-extra-billed',
        'timestamp_ms': 100,
        'text': '{"user_id":"10001","reply":"画好了喵","safety":"ok","reason":"image"}',
    }
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {
            'task_type': 'chat',
            'speaker_user_id': '10001',
            'billing_note': '图片生成额外扣除 1 功勋。当前可用功勋 8。',
            'billing_note_delivery_safe': True,
        }
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['send'][0][1] == '画好了喵\n（图片生成额外扣除 1 功勋。当前可用功勋 8。）'


def test_mirror_delivers_assistant_interim_without_completing_run_or_billing_note():
    calls = {'send': [], 'cursor': [], 'complete': [], 'requests': []}
    route = {
        'route_key': 'group:123',
        'session_id': 'sess1',
        'scene': 'group',
        'group_id': '123',
        'active_run_ids': ['run-stream'],
        'qqma_poll_until_ms': 9_999_999_999_999,
    }
    outputs_by_call = [[
        {
            'id': 'out-interim',
            'run_id': 'run-stream',
            'timestamp_ms': 100,
            'output_type': 'assistant_interim',
            'text': '收到，我先查一下喵',
        },
    ], [
        {
            'id': 'out-final',
            'run_id': 'run-stream',
            'timestamp_ms': 200,
            'text': '{"user_id":"10001","reply":"查好了喵","safety":"ok","reason":"","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""}}',
        },
    ]]
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_complete = mirror.complete_route_runs
    old_claim_interim = mirror.claim_route_interim_delivery
    try:
        mirror.active_routes = lambda: [route]
        def fake_post(_url, payload, **_kwargs):
            calls['requests'].append(payload)
            return {'outputs': outputs_by_call.pop(0) if outputs_by_call else []}
        mirror._post_json = fake_post
        mirror.turn_for_run = lambda run_id: {
            'run_id': run_id,
            'task_type': 'chat',
            'speaker_user_id': '10001',
            'inbound_message_id': '987654',
            'billing_note': '已自动扣除 1 功勋与Alyx对话。',
            'reply_delivery': {
                'mention_user_ids': ['10001'],
                'mention_sender': True,
                'direct_bot_mention': True,
                'quote_message_id': '987654',
            },
        }
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        mirror.complete_route_runs = lambda route_key, run_ids: calls['complete'].append((route_key, tuple(run_ids)))
        mirror.claim_route_interim_delivery = lambda *args, **kwargs: True
        delivered = mirror.scan_once(worker_url='http://worker')
        delivered += mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.complete_route_runs = old_complete
        mirror.claim_route_interim_delivery = old_claim_interim
    assert delivered == 2
    assert [call[1] for call in calls['send']] == [
        '收到，我先查一下喵',
        '查好了喵',
    ]
    assert calls['send'][0][2]['mention_user_ids'] == []
    assert calls['send'][0][2]['mention_user_ids'] == []
    assert calls['send'][0][2]['context']['suppress_quote'] is True
    assert calls['send'][0][2]['context']['suppress_affinity_display'] is True
    assert calls['send'][0][2]['context']['quote_message_id'] == ''
    assert calls['send'][1][2]['context'].get('suppress_quote') is not True
    assert calls['send'][1][2]['context'].get('suppress_affinity_display') is not True
    assert calls['send'][1][2]['context']['quote_message_id'] == '987654'
    assert calls['cursor'] == [('group:123', 'out-interim', 100), ('group:123', 'out-final', 200)]
    assert calls['complete'] == [('group:123', ('run-stream',))]
    assert calls['requests'][0]['active_run_ids'] == ['run-stream']
    assert calls['requests'][0]['active_run_contexts'][0]['run_id'] == 'run-stream'


def test_mirror_suppresses_stale_interims_when_final_arrives_in_same_poll():
    calls = {'send': [], 'cursor': [], 'complete': [], 'affinity': [], 'impression': []}
    route = {
        'route_key': 'group:123',
        'session_id': 'sess1',
        'scene': 'group',
        'group_id': '123',
        'active_run_ids': ['run-stream'],
        'qqma_poll_until_ms': 9_999_999_999_999,
    }
    outputs = [
        {
            'id': 'out-short-1',
            'run_id': 'run-stream',
            'timestamp_ms': 100,
            'text': '短回复确认：我开始查喵',
        },
        {
            'id': 'out-short-2',
            'timestamp_ms': 150,
            'text': '短回复汇报：第一步工具结束，继续下一步喵',
        },
        {
            'id': 'out-final',
            'run_id': 'run-stream',
            'timestamp_ms': 200,
            'text': '{"user_id":"10001","reply":"最终 JSON 正常结束喵","safety":"ok","reason":"","affinity":{"delta":1,"confidence":0.9,"reason_tag":"helpful_fix","reason":"完成链路修复"},"impression":{"profile_ops":[],"confidence":0.5,"reason":""},"item_changes":[]}',
        },
    ]
    submitted_at_ms = int(time.time() * 1000)
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_latest = mirror.latest_turn_for_session_before
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_complete = mirror.complete_route_runs
    old_claim_interim = mirror.claim_route_interim_delivery
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': outputs}
        mirror.turn_for_run = lambda run_id: {
            'run_id': run_id,
            'task_type': 'chat',
            'speaker_user_id': '10001',
            'submitted_at_ms': submitted_at_ms,
            'billing_note': '已自动扣除 1 功勋与Alyx对话。',
            'reply_delivery': {
                'mention_user_ids': ['10001'],
                'mention_sender': True,
            },
        }
        mirror.latest_turn_for_session_before = lambda session_id, timestamp_ms: {
            'run_id': 'run-stream',
            'task_type': 'chat',
            'speaker_user_id': '10001',
            'submitted_at_ms': submitted_at_ms,
            'billing_note': '已自动扣除 1 功勋与Alyx对话。',
            'reply_delivery': {
                'mention_user_ids': ['10001'],
                'mention_sender': True,
            },
        }
        persona_progression.apply_affinity_delta = lambda **kwargs: calls['affinity'].append(kwargs) or {'updated': True, 'new_score': 53}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        mirror.complete_route_runs = lambda route_key, run_ids: calls['complete'].append((route_key, tuple(run_ids)))
        mirror.claim_route_interim_delivery = lambda *args, **kwargs: True
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        mirror.latest_turn_for_session_before = old_latest
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.complete_route_runs = old_complete
        mirror.claim_route_interim_delivery = old_claim_interim
    assert delivered == 1
    assert [call[1] for call in calls['send']] == [
        '最终 JSON 正常结束喵',
    ]
    assert len(calls['affinity']) == 1
    assert calls['affinity'][0]['user_id'] == '10001'
    assert calls['affinity'][0]['delta'] == 1
    assert calls['cursor'] == [
        ('group:123', 'out-short-1', 0),
        ('group:123', 'out-short-2', 0),
        ('group:123', 'out-final', 200),
    ]
    assert calls['complete'] == [('group:123', ('run-stream',))]


def test_mirror_keeps_interim_when_same_batch_terminal_is_silent():
    calls = {'send': [], 'cursor': [], 'complete': [], 'affinity': [], 'impression': []}
    route = {
        'route_key': 'private:10001',
        'session_id': 'sess1',
        'scene': 'private',
        'user_id': '10001',
        'active_run_ids': ['run-stream'],
        'qqma_poll_until_ms': 9_999_999_999_999,
    }
    outputs = [
        {
            'id': 'out-short',
            'run_id': 'run-stream',
            'timestamp_ms': 100,
            'text': '工具没挂上，我继续查原因喵',
        },
        {
            'id': 'out-final',
            'run_id': 'run-stream',
            'timestamp_ms': 200,
            'text': '{"user_id":"10001","reply":"NO_REPLY","safety":"ok","reason":"silent terminal","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"impression":{"profile_ops":[],"confidence":0.5,"reason":""},"item_changes":[]}',
        },
    ]
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_latest = mirror.latest_turn_for_session_before
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    old_complete = mirror.complete_route_runs
    old_claim_interim = mirror.claim_route_interim_delivery
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': outputs}
        mirror.turn_for_run = lambda run_id: {
            'run_id': run_id,
            'task_type': 'chat',
            'speaker_user_id': '10001',
        }
        mirror.latest_turn_for_session_before = lambda session_id, timestamp_ms: {
            'run_id': 'run-stream',
            'task_type': 'chat',
            'speaker_user_id': '10001',
        }
        persona_progression.apply_affinity_delta = lambda **kwargs: calls['affinity'].append(kwargs) or {'updated': False}
        mirror.send_private_reply = lambda user_id, text, **kwargs: calls['send'].append((user_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        mirror.complete_route_runs = lambda route_key, run_ids: calls['complete'].append((route_key, tuple(run_ids)))
        mirror.claim_route_interim_delivery = lambda *args, **kwargs: True
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        mirror.latest_turn_for_session_before = old_latest
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.complete_route_runs = old_complete
        mirror.claim_route_interim_delivery = old_claim_interim
    assert delivered == 1
    assert [call[1] for call in calls['send']] == ['工具没挂上，我继续查原因喵']
    assert calls['cursor'] == [
        ('private:10001', 'out-short', 100),
        ('private:10001', 'out-final', 200),
    ]
    assert calls['complete'] == [('private:10001', ('run-stream',))]


def test_mirror_suppresses_billing_note_when_reply_user_differs_from_charged_user():
    calls = {'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out-billed-mismatch',
        'run_id': 'run-billed-mismatch',
        'timestamp_ms': 100,
        'text': '{"user_id":"534612161","reply":"入账了喵","safety":"ok","reason":""}',
    }
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {'task_type': 'chat', 'speaker_user_id': '1975618493', 'billing_note': '图片生成额外扣除 1 功勋。当前可用功勋 8。', 'billing_note_delivery_safe': True}
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['send'][0][1] == '入账了喵'
    assert calls['send'][0][2]['context']['speaker_user_id'] == '534612161'
    assert calls['send'][0][2]['mention_user_ids'] == []


def test_mirror_mentions_original_speaker_for_direct_bot_mention_even_without_json_user_id():
    calls = {'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess-direct', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out-direct-mention',
        'run_id': 'run-direct-mention',
        'timestamp_ms': 100,
        'text': '{"reply":"收到，马上看喵","safety":"ok","reason":""}',
    }
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {
            'task_type': 'chat',
            'speaker_user_id': '534612161',
            'reply_delivery': {
                'direct_bot_mention': True,
                'mention_user_ids': ['534612161'],
                'mention_sender': True,
                'mention_source': 'qq_at_segment',
            },
        }
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['send'][0][1] == '收到，马上看喵'
    assert calls['send'][0][2]['context']['speaker_user_id'] == '534612161'
    assert calls['send'][0][2]['mention_user_ids'] == []
    assert calls['send'][0][2]['mention_sender'] is False


def test_mirror_direct_bot_mention_quotes_inbound_message_not_json_metadata():
    calls = {'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess-direct', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out-direct-mention-metadata',
        'run_id': 'run-direct-mention-metadata',
        'timestamp_ms': 100,
        'text': '{"user_id":"10001","message_id":"777888","reply":"跟 140 比，907 更偏舒服偷炮和拉扯喵","safety":"ok","reason":"direct answer"}',
    }
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {
            'task_type': 'chat',
            'speaker_user_id': '10001',
            'inbound_message_id': '333444',
            'reply_delivery': {
                'direct_bot_mention': True,
                'mention_source': 'qq_at_segment',
            },
        }
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    kwargs = calls['send'][0][2]
    assert kwargs['context']['quote_message_id'] == '333444'
    assert kwargs['context']['observed_reply_delivery'] == 'snowluma_quote_no_at'
    assert kwargs['mention_user_ids'] == []
    assert kwargs['mention_sender'] is False


def test_mirror_prefers_json_user_id_when_runless_output_matches_newer_turn():
    calls = {'send': []}
    route = {'route_key': 'group:111840729', 'session_id': 'sess-overlap', 'scene': 'group', 'group_id': '111840729'}
    output = {
        'id': 'out-overlap',
        'timestamp_ms': 300,
        'text': '{"user_id":"2316835012","reply":"只看被引用这句，不是色情内容。","safety":"ok","reason":""}',
    }
    old_active = mirror.active_routes
    old_expire = mirror.expire_pending_routes_without_final
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_latest = mirror.latest_turn_for_session_before
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror.expire_pending_routes_without_final = lambda: []
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {}
        mirror.latest_turn_for_session_before = lambda session_id, timestamp_ms: {
            'task_type': 'chat',
            'speaker_user_id': '534612161',
            'reply_delivery': {
                'direct_bot_mention': True,
                'mention_user_ids': ['534612161'],
                'mention_sender': True,
                'mention_source': 'qq_at_segment',
            },
        }
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror.expire_pending_routes_without_final = old_expire
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        mirror.latest_turn_for_session_before = old_latest
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['send'][0][2]['context']['speaker_user_id'] == '2316835012'
    assert calls['send'][0][2]['mention_user_ids'] == []
    assert calls['send'][0][2]['mention_sender'] is False


def test_mirror_does_not_merge_delivery_and_json_user_mentions():
    mention_ids = mirror._mention_user_ids(
        {'id': 'out-dual-target'},
        {'group_id': '111840729'},
        {'user_id': '395664505'},
        {
            'task_type': 'chat',
            'speaker_user_id': '212478406',
            'reply_delivery': {
                'mention_user_ids': ['212478406'],
                'mention_sender': True,
            },
        },
    )
    assert mention_ids == []



def test_mirror_observed_non_at_applies_affinity_without_mentioning_speaker():
    calls = {'apply': [], 'send': [], 'cursor': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out-observed',
        'run_id': 'run-observed',
        'timestamp_ms': 101,
        'text': '{"user_id":"10001","reply":"这梗有点会玩喵","safety":"ok","reason":"social","affinity":{"delta":1,"confidence":0.8,"reason_tag":"playful_banter","reason":"活跃玩梗互动"}}',
    }
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {'task_type': 'observed_group_chat', 'speaker_user_id': '10001', 'inbound_message_id': '987654'}
        persona_progression.apply_affinity_delta = lambda **kwargs: calls['apply'].append(kwargs) or {'updated': True, 'new_score': 53}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['apply'][0]['user_id'] == '10001'
    assert calls['send'][0][1] == '这梗有点会玩喵'
    assert calls['send'][0][2]['context']['speaker_user_id'] == '10001'
    assert calls['send'][0][2]['context']['task_type'] == 'observed_group_chat'
    assert calls['send'][0][2]['context']['lane'] == 'observed'
    assert calls['send'][0][2]['context']['quote_message_id'] == '987654'
    assert calls['send'][0][2]['context']['observed_reply_delivery'] == 'snowluma_quote_no_at'
    assert calls['send'][0][2]['mention_user_ids'] == []
    assert calls['send'][0][2]['mention_sender'] is False
    assert calls['cursor'] == [('group:123', 'out-observed', 101)]


def test_mirror_no_reply_rejects_legacy_impression_without_delivery():
    calls = {'affinity': [], 'send': [], 'cursor': [], 'audit': []}
    route = {'route_key': 'group:123:observed_chat_abcd', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out-observed-no-reply-profile',
        'run_id': 'run-observed-no-reply-profile',
        'timestamp_ms': 101,
        'text': '{"user_id":"10001","reply":"NO_REPLY","safety":"ok","reason":"profile only","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"impression":{"profile_ops":[{"op":"add","category":"habit","polarity":"neutral","text":"用户习惯手洗衣服，不太使用公共洗衣机。","confidence":0.82}],"confidence":0.82,"reason":"用户透露稳定生活习惯"},"item_changes":[]}',
    }
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_affinity = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_complete = mirror.complete_route_runs
    old_extend = mirror.extend_route_observe_window
    old_audit = mirror.audit
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {'task_type': 'observed_group_chat', 'speaker_user_id': '10001', 'inbound_message_id': '987654'}
        persona_progression.apply_affinity_delta = lambda **kwargs: calls['affinity'].append(kwargs) or {'updated': False, 'reason': 'no_delta'}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        mirror.complete_route_runs = lambda *a, **k: None
        mirror.extend_route_observe_window = lambda *a, **k: None
        mirror.audit = lambda event_type, **payload: calls['audit'].append((event_type, payload))
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_affinity
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.complete_route_runs = old_complete
        mirror.extend_route_observe_window = old_extend
        mirror.audit = old_audit
    assert delivered == 0
    assert calls['send'] == []
    assert calls['affinity'][0]['user_id'] == '10001'
    assert calls['cursor'] == [('group:123:observed_chat_abcd', 'out-observed-no-reply-profile', 101)]
    assert not any('impression' in event for event, _payload in calls['audit'])
    assert any(event == 'qqma_mirror_silence_suppressed' and payload.get('metadata_applied') is False for event, payload in calls['audit'])


def test_mirror_observed_non_at_without_output_run_id_uses_session_timestamp_fallback():
    calls = {'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out-observed-no-run',
        'timestamp_ms': 200,
        'text': '{"user_id":"10001","reply":"对的喵～ 打满 30 场就行。","safety":"ok","reason":"","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""}}',
    }
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_latest = mirror.latest_turn_for_session_before
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {}
        mirror.latest_turn_for_session_before = lambda session_id, timestamp_ms: {'task_type': 'observed_group_chat', 'speaker_user_id': '10001'}
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        mirror.latest_turn_for_session_before = old_latest
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['send'][0][2]['mention_user_ids'] == []
    assert calls['send'][0][2]['mention_sender'] is False


def test_mirror_proactive_topic_quotes_metadata_message_id_with_at_fallback():
    calls = {'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out-topic',
        'run_id': 'run-topic',
        'timestamp_ms': 210,
        'text': '{"user_id":"10001","message_id":"555002","reply":"这个接得上喵","safety":"ok","reason":"topic","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""}}',
    }
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {
            'task_type': 'group_proactive_topic',
            'speaker_user_id': '',
            'reply_delivery': {
                'proactive_group_topic': True,
                'mention_sender': False,
                'mention_user_ids': [],
                'quote_from_metadata_message_id': True,
            },
        }
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    kwargs = calls['send'][0][2]
    assert kwargs['context']['quote_message_id'] == '555002'
    assert kwargs['context']['observed_reply_delivery'] == 'snowluma_quote_with_at'
    assert kwargs['mention_user_ids'] == ['10001']
    assert kwargs['mention_sender'] is True


def test_mirror_normal_group_final_ignores_model_metadata_message_id_for_quote():
    calls = {'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out-normal-quote',
        'run_id': 'run-normal-quote',
        'timestamp_ms': 220,
        'text': '{"user_id":"10001","message_id":"555777","reply":"引用当前触发消息喵","safety":"ok","reason":"direct","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""}}',
    }
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {
            'task_type': 'chat',
            'speaker_user_id': '10001',
            'inbound_message_id': '999999',
            'reply_delivery': {},
        }
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    kwargs = calls['send'][0][2]
    assert kwargs['context']['quote_message_id'] == ''
    assert kwargs['context']['observed_reply_delivery'] == ''
    assert kwargs['context']['inbound_message_id'] == '999999'
    assert kwargs['mention_user_ids'] == ['10001']
    assert kwargs['mention_sender'] is True


def test_mirror_direct_bot_mention_quotes_current_turn_even_when_model_metadata_lags():
    calls = {'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {
        'id': 'out-direct-current-quote',
        'run_id': 'run-direct-current-quote',
        'timestamp_ms': 225,
        'text': '{"user_id":"10001","message_id":"555777","reply":"这次引用当前消息喵","safety":"ok","reason":"direct","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""}}',
    }
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {
            'task_type': 'chat',
            'speaker_user_id': '10001',
            'inbound_message_id': '555779',
            'reply_delivery': {
                'direct_bot_mention': True,
                'quote_message_id': '555779',
            },
        }
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    kwargs = calls['send'][0][2]
    assert kwargs['context']['quote_message_id'] == '555779'
    assert kwargs['context']['observed_reply_delivery'] == 'snowluma_quote_no_at'
    assert kwargs['mention_user_ids'] == []
    assert kwargs['mention_sender'] is False


def test_mirror_suppresses_proactive_topic_interim_outputs():
    calls = {'send': [], 'cursor': [], 'claims': []}
    route = {
        'route_key': 'group:123',
        'session_id': 'sess1',
        'scene': 'group',
        'group_id': '123',
        'active_run_ids': ['run-topic'],
        'qqma_poll_until_ms': 9_999_999_999_999,
    }
    outputs = [
        {'id': 'out-topic-short', 'run_id': 'run-topic', 'timestamp_ms': 100, 'output_type': 'assistant_interim', 'text': 'tick 不该发这条短回复'},
        {'id': 'out-topic-final', 'run_id': 'run-topic', 'timestamp_ms': 200, 'text': '{"user_id":"10001","reply":"NO_REPLY","safety":"ok","reason":"tick silent","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""}}'},
    ]
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_claim_interim = mirror.claim_route_interim_delivery
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': outputs}
        mirror.turn_for_run = lambda run_id: {
            'run_id': run_id,
            'task_type': 'group_proactive_topic',
            'speaker_user_id': '',
            'reply_delivery': {'proactive_group_topic': True},
        }
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        mirror.claim_route_interim_delivery = lambda *args, **kwargs: calls['claims'].append(args) or True
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.claim_route_interim_delivery = old_claim_interim
    assert delivered == 0
    assert calls['send'] == []
    assert ('group:123', 'out-topic-short', 0) in calls['cursor']
    assert ('group:123', 'out-topic-final', 200) in calls['cursor']
    assert calls['claims'] == []


def test_mirror_final_reply_only_interim_does_not_advance_timestamp_cursor():
    calls = {'send': [], 'cursor': [], 'complete': [], 'requests': []}
    route = {
        'route_key': 'group:123',
        'session_id': 'sess1',
        'scene': 'group',
        'group_id': '123',
        'active_run_ids': ['run-topic'],
        'qqma_poll_until_ms': 9_999_999_999_999,
        'last_seen_timestamp_ms': 50,
    }
    outputs_by_call = [[
        {'id': 'out-topic-short', 'run_id': 'run-topic', 'timestamp_ms': 100, 'output_type': 'assistant_interim', 'text': 'NO_REPLY'},
    ], [
        {'id': 'out-topic-final', 'run_id': 'run-topic', 'timestamp_ms': 120, 'text': '{"user_id":"10001","message_id":"555777","reply":"这条 tick 最终回复应该发出","safety":"ok","reason":"topic","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""}}'},
    ]]
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_complete = mirror.complete_route_runs
    old_claim_interim = mirror.claim_route_interim_delivery
    old_time = mirror.time.time
    try:
        mirror.active_routes = lambda: [route]

        def fake_post(_url, payload, **_kwargs):
            calls['requests'].append(payload)
            return {'outputs': outputs_by_call.pop(0) if outputs_by_call else []}

        mirror._post_json = fake_post
        mirror.turn_for_run = lambda run_id: {
            'run_id': run_id,
            'task_type': 'group_proactive_topic',
            'speaker_user_id': '',
            'inbound_message_id': 'proactive-topic-123-50',
            'submitted_at_ms': 50,
            'reply_delivery': {
                'proactive_group_topic': True,
                'final_reply_only': True,
                'quote_from_metadata_message_id': True,
            },
        }
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        mirror.complete_route_runs = lambda route_key, run_ids: calls['complete'].append((route_key, tuple(run_ids)))
        mirror.claim_route_interim_delivery = lambda *args, **kwargs: True
        mirror.time.time = lambda: 0.06
        delivered = mirror.scan_once(worker_url='http://worker')
        delivered += mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.complete_route_runs = old_complete
        mirror.claim_route_interim_delivery = old_claim_interim
        mirror.time.time = old_time
    assert delivered == 1
    assert calls['requests'][0]['after_timestamp_ms'] == 50
    assert calls['requests'][1]['after_timestamp_ms'] == 50
    assert calls['cursor'][0] == ('group:123', 'out-topic-short', 0)
    assert calls['cursor'][-1] == ('group:123', 'out-topic-final', 120)
    assert [call[1] for call in calls['send']] == ['这条 tick 最终回复应该发出']
    assert calls['complete'] == [('group:123', ('run-topic',))]


def test_mirror_pending_route_polls_enough_outputs_to_reach_final_after_tool_noise():
    calls = {'send': [], 'cursor': [], 'complete': [], 'requests': []}
    route = {
        'route_key': 'group:123',
        'session_id': 'sess1',
        'scene': 'group',
        'group_id': '123',
        'active_run_ids': ['run-topic'],
        'qqma_poll_until_ms': 9_999_999_999_999,
        'last_seen_timestamp_ms': 50,
    }
    outputs = [
        {
            'id': f'out-tool-{idx}',
            'timestamp_ms': 100 + idx,
            'output_type': 'tool_activity',
            'text': 'NO_REPLY',
        }
        for idx in range(25)
    ]
    outputs.append({
        'id': 'out-topic-final',
        'run_id': 'run-topic',
        'timestamp_ms': 200,
        'text': '{"user_id":"10001","message_id":"555777","reply":"最终 tick 回复不能被工具状态挤出分页","safety":"ok","reason":"topic","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""}}',
    })
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_complete = mirror.complete_route_runs
    old_time = mirror.time.time
    try:
        mirror.active_routes = lambda: [route]

        def fake_post(_url, payload, **_kwargs):
            calls['requests'].append(payload)
            return {'outputs': outputs[: int(payload.get('limit') or 20)]}

        mirror._post_json = fake_post
        mirror.turn_for_run = lambda run_id: {
            'run_id': run_id,
            'task_type': 'group_proactive_topic',
            'speaker_user_id': '',
            'inbound_message_id': 'proactive-topic-123-50',
            'submitted_at_ms': 50,
            'reply_delivery': {
                'proactive_group_topic': True,
                'final_reply_only': True,
                'quote_from_metadata_message_id': True,
            },
        }
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        mirror.complete_route_runs = lambda route_key, run_ids: calls['complete'].append((route_key, tuple(run_ids)))
        mirror.time.time = lambda: 0.06
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.complete_route_runs = old_complete
        mirror.time.time = old_time
    assert delivered == 1
    assert calls['requests'][0]['limit'] >= 26
    assert [call[1] for call in calls['send']] == ['最终 tick 回复不能被工具状态挤出分页']
    assert calls['complete'] == [('group:123', ('run-topic',))]
    assert calls['cursor'][-1] == ('group:123', 'out-topic-final', 200)


def test_mirror_suppresses_expired_proactive_topic_final_before_delivery():
    calls = {'send': [], 'cursor': [], 'complete': [], 'affinity': []}
    route = {
        'route_key': 'group:123',
        'session_id': 'sess1',
        'scene': 'group',
        'group_id': '123',
        'active_run_ids': ['run-topic'],
        'qqma_poll_until_ms': 1_785_662_970_000,
    }
    output = {
        'id': 'out-topic-stale',
        'run_id': 'run-topic',
        'timestamp_ms': 1_785_662_969_000,
        'text': '{"user_id":"10001","message_id":"555002","reply":"这条过期就不能补发","safety":"ok","reason":"topic","affinity":{"delta":1,"confidence":0.9,"reason_tag":"topic","reason":"late"}}',
    }
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_complete = mirror.complete_route_runs
    old_time = mirror.time.time
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {
            'run_id': run_id,
            'task_type': 'group_proactive_topic',
            'speaker_user_id': '',
            'inbound_message_id': 'proactive-topic-123-1785662937546',
            'submitted_at_ms': 1_785_662_951_000,
            'reply_delivery': {
                'proactive_group_topic': True,
                'freshness_ttl_seconds': 20,
                'quote_from_metadata_message_id': True,
            },
        }
        persona_progression.apply_affinity_delta = lambda **kwargs: calls['affinity'].append(kwargs) or {'updated': True}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        mirror.complete_route_runs = lambda route_key, run_ids: calls['complete'].append((route_key, tuple(run_ids)))
        mirror.time.time = lambda: 1_785_662_969.0
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.complete_route_runs = old_complete
        mirror.time.time = old_time
    assert delivered == 0
    assert calls['send'] == []
    assert calls['affinity'] == []
    assert calls['cursor'] == [('group:123', 'out-topic-stale', 1_785_662_969_000)]
    assert calls['complete'] == [('group:123', ('run-topic',))]


def test_mirror_delivers_proactive_topic_final_despite_later_assistant_context_once():
    calls = {'send': [], 'cursor': [], 'complete': [], 'affinity': [], 'moderation': []}
    route = {
        'route_key': 'group:123',
        'session_id': 'sess1',
        'scene': 'group',
        'group_id': '123',
        'active_run_ids': ['run-topic'],
        'qqma_poll_until_ms': 9_999_999_999_999,
    }
    output = {
        'id': 'out-topic-answered-source',
        'run_id': 'run-topic',
        'timestamp_ms': 200,
        'text': '{"user_id":"10001","message_id":"555002","reply":"后面有别的回复也不能吞掉这条 tick","safety":"ok","reason":"topic","affinity":{"delta":1,"confidence":0.9,"reason_tag":"topic","reason":"valid"},"moderation_actions":[{"action":"mute","target_user_id":"10001","duration_seconds":60,"reason":"direct insult"}]}',
    }
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_complete_terminal = mirror._complete_terminal_route_runs
    old_moderation = mirror._moderation_event_results
    old_time = mirror.time.time
    had_recent_context_reader = hasattr(mirror, 'get_group_recent_context')
    old_recent_context_reader = getattr(mirror, 'get_group_recent_context', None)
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {
            'run_id': run_id,
            'task_type': 'group_proactive_topic',
            'speaker_user_id': '',
            'inbound_message_id': 'proactive-topic-123-1785662937546',
            'submitted_at_ms': 100,
            'reply_delivery': {
                'proactive_group_topic': True,
                'freshness_ttl_seconds': 60,
                'quote_from_metadata_message_id': True,
            },
        }
        mirror.get_group_recent_context = lambda group_id, limit=120: {
            'entries': [
                {'role': 'user', 'message_id': '555002', 'user_id': '10001', 'text': '原话题'},
                {'role': 'assistant', 'user_id': '2267236706', 'text': '无关的后续回复'},
                {'role': 'user', 'message_id': '555003', 'user_id': '10002', 'text': '后续群消息'},
            ]
        }
        persona_progression.apply_affinity_delta = lambda **kwargs: calls['affinity'].append(kwargs) or {'updated': True}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        def fake_cursor(route_key, output_id, timestamp_ms):
            calls['cursor'].append((route_key, output_id, timestamp_ms))
            route.setdefault('last_seen_output_ids', []).append(output_id)
        mirror.update_route_cursor = fake_cursor
        mirror._complete_terminal_route_runs = lambda route_key, run_ids, **kwargs: calls['complete'].append((route_key, tuple(run_ids), kwargs))
        mirror._moderation_event_results = lambda actions, **kwargs: calls['moderation'].append((actions, kwargs)) or [{'ok': True}]
        mirror.time.time = lambda: 0.2
        delivered = mirror.scan_once(worker_url='http://worker')
        delivered += mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror._complete_terminal_route_runs = old_complete_terminal
        mirror._moderation_event_results = old_moderation
        mirror.time.time = old_time
        if had_recent_context_reader:
            mirror.get_group_recent_context = old_recent_context_reader
        else:
            delattr(mirror, 'get_group_recent_context')
    assert delivered == 1, (delivered, calls, route)
    assert [call[1] for call in calls['send']] == ['后面有别的回复也不能吞掉这条 tick']
    assert len(calls['affinity']) == 1
    assert len(calls['moderation']) == 1
    assert calls['moderation'][0][0] == [{'action': 'mute', 'target_user_id': '10001', 'duration_seconds': 60, 'reason': 'direct insult'}]
    assert calls['cursor'] == [
        ('group:123', 'out-topic-answered-source', 200),
        ('group:123', 'out-topic-answered-source', 200),
    ]
    assert calls['complete'] == [('group:123', ('run-topic',), {'status': 'final_delivered', 'output_id': 'out-topic-answered-source'})]


def test_mirror_has_no_contextual_proactive_source_answer_suppression_owner():
    source = __import__('pathlib').Path(mirror.__file__).read_text(encoding='utf-8')
    assert '_group_message_has_later_assistant_reply' not in source
    assert 'answered_source_suppressed' not in source
    assert 'qqma_mirror_proactive_topic_answered_source_suppressed' not in source


def test_mirror_suppresses_final_only_image_interim_outputs():
    calls = {'send': [], 'cursor': [], 'claims': []}
    route = {
        'route_key': 'group:123',
        'session_id': 'sess1',
        'scene': 'group',
        'group_id': '123',
        'active_run_ids': ['run-image'],
        'qqma_poll_until_ms': 9_999_999_999_999,
    }
    outputs = [
        {'id': 'out-image-short', 'run_id': 'run-image', 'timestamp_ms': 100, 'output_type': 'assistant_interim', 'text': '我先看图喵'},
        {'id': 'out-image-final', 'run_id': 'run-image', 'timestamp_ms': 200, 'text': '{"user_id":"10001","reply":"最终看图回复","safety":"ok","reason":"","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""}}'},
    ]
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_claim_interim = mirror.claim_route_interim_delivery
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': outputs}
        mirror.turn_for_run = lambda run_id: {
            'run_id': run_id,
            'task_type': 'chat',
            'speaker_user_id': '10001',
            'reply_delivery': {'final_reply_only': True},
        }
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        mirror.claim_route_interim_delivery = lambda *args, **kwargs: calls['claims'].append(args) or True
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.claim_route_interim_delivery = old_claim_interim
    assert delivered == 1
    assert [call[1] for call in calls['send']] == ['最终看图回复']
    assert ('group:123', 'out-image-short', 0) in calls['cursor']
    assert calls['claims'] == []


def test_mirror_sends_clean_reply_when_media_precedes_json_shell():
    calls = {'apply': [], 'send': []}
    route = {'route_key': 'private:534612161', 'session_id': 'sess1', 'scene': 'private', 'user_id': '534612161'}
    output = {
        'id': 'out-media-json',
        'run_id': 'run-media-json',
        'timestamp_ms': 102,
        'text': 'MEDIA:/tmp/cat.png\n\n{"user_id":"534612161","reply":"图来了喵","safety":"ok","reason":"image","affinity":{"delta":1,"confidence":0.95,"reason_tag":"image_reply","reason":"带图回复"}}',
    }
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_private_reply
    old_cursor = mirror.update_route_cursor
    old_claim = mirror.claim_route_delivery_signature
    old_release = mirror.release_route_delivery_signature
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        def fake_apply(**kwargs):
            calls['apply'].append(kwargs)
            return {'updated': True, 'new_score': 100}
        persona_progression.apply_affinity_delta = fake_apply
        mirror.send_private_reply = lambda user_id, text, **kwargs: calls['send'].append((user_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        mirror.claim_route_delivery_signature = lambda *a, **k: True
        mirror.release_route_delivery_signature = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_private_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.claim_route_delivery_signature = old_claim
        mirror.release_route_delivery_signature = old_release
    assert delivered == 1
    assert calls['apply'][0]['user_id'] == '534612161'
    assert calls['apply'][0]['delta'] == 1
    assert calls['send'][0][1] == '图来了喵\nMEDIA:/tmp/cat.png'
    assert not calls['send'][0][1].lstrip().startswith('{')


def test_group_media_send_failure_releases_delivery_signature():
    calls = {'send': [], 'released': []}
    route = {'route_key': 'group:111840729', 'session_id': 'sess1', 'scene': 'group', 'group_id': '111840729'}
    output = {
        'id': 'out-group-media-failed',
        'run_id': 'run-group-media-failed',
        'timestamp_ms': 103,
        'text': '{"user_id":"534612161","reply":"图来了\\nMEDIA:/tmp/missing.png","safety":"ok","reason":"","affinity":{"delta_affinity":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"impression":{"profile_ops":[],"confidence":0.5,"reason":""},"item_changes":[]}',
    }
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_claim = mirror.claim_route_delivery_signature
    old_release = mirror.release_route_delivery_signature
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False, 'reason': 'no_delta'}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': False, 'reason': 'missing_file'}
        mirror.update_route_cursor = lambda *a, **k: None
        mirror.claim_route_delivery_signature = lambda *a, **k: True
        mirror.release_route_delivery_signature = lambda route_key, signature: calls['released'].append((route_key, signature))
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.claim_route_delivery_signature = old_claim
        mirror.release_route_delivery_signature = old_release
    assert delivered == 0
    assert len(calls['send']) == 1
    assert 'allow_group_media_caption' not in calls['send'][0][2]['context']
    assert calls['released']
    assert calls['released'][0][0] == 'group:111840729'


def test_mirror_suppresses_internal_delivery_status_after_tool_reply():
    calls = {'send': [], 'cursor': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    outputs = [
        {'id': 'tool-visible', 'timestamp_ms': 100, 'text': '军团信息查到了喵，主人请看～'},
        {'id': 'internal-status', 'timestamp_ms': 101, 'text': 'No further action needed — already delivered the clan info in the group chat.'},
    ]
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': outputs}
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False, 'reason': 'missing_affinity_or_user'}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert [call[1] for call in calls['send']] == ['军团信息查到了喵，主人请看～']
    assert calls['cursor'] == [('group:123', 'tool-visible', 100), ('group:123', 'internal-status', 101)]


def test_mirror_does_not_guess_mention_when_json_user_id_missing():
    calls = {'apply': [], 'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {'id': 'out2', 'timestamp_ms': 101, 'text': '{"reply":"补充一句","safety":"ok","reason":""}'}
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        persona_progression.apply_affinity_delta = lambda **kwargs: calls['apply'].append(kwargs) or {'updated': False, 'reason': 'missing_affinity_or_user'}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['apply'] == []
    assert calls['send'][0][2]['context']['speaker_user_id'] == ''
    assert calls['send'][0][2]['context']['qqma_reply'] is True
    assert calls['send'][0][2]['mention_user_ids'] == []
    assert calls['send'][0][2]['mention_sender'] is False


def test_mirror_passes_active_run_contexts_without_filtering_worker_outputs():
    calls = {'send': [], 'cursor': [], 'payloads': []}
    route = {
        'route_key': 'group:123',
        'session_id': 'sess1',
        'scene': 'group',
        'group_id': '123',
        'active_run_ids': ['run-new'],
        'qqma_poll_until_ms': 9_999_999_999_999,
        'qqma_last_submit_ms': 500,
    }
    output = {
        'id': 'out-old',
        'run_id': 'run-old',
        'timestamp_ms': 480,
        'text': '{"user_id":"10001","reply":"这是上一轮回复","safety":"ok"}',
    }
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda _url, payload, **_k: calls['payloads'].append(payload) or {'outputs': [output]}
        mirror.send_group_reply = lambda *a, **k: calls['send'].append((a, k)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert len(calls['send']) == 1
    assert calls['cursor'] == [('group:123', 'out-old', 480)]
    assert calls['payloads'][0]['active_run_ids'] == ['run-new']
    assert calls['payloads'][0]['active_run_contexts'][0]['run_id'] == 'run-new'


def test_mirror_logs_delivery_mismatch_when_send_result_context_missing():
    calls = {'audit': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {'id': 'out-mismatch', 'run_id': 'run-mismatch', 'timestamp_ms': 105, 'text': '{"user_id":"10001","reply":"收到","safety":"ok"}'}
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_send = mirror.send_group_reply
    old_apply = persona_progression.apply_affinity_delta
    old_audit = mirror.audit
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.send_group_reply = lambda *a, **k: {'success': True}
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.audit = lambda event_type, **payload: calls['audit'].append((event_type, payload))
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.send_group_reply = old_send
        persona_progression.apply_affinity_delta = old_apply
        mirror.audit = old_audit
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert any(e == 'mirror_delivery_mismatch' and p.get('reason') == 'send_result_context_missing' for e, p in calls['audit'])


def test_mirror_non_observed_falls_back_to_turn_speaker_when_json_user_id_missing():
    calls = {'apply': [], 'send': []}
    route = {'route_key': 'group:123', 'session_id': 'sess1', 'scene': 'group', 'group_id': '123'}
    output = {'id': 'out2b', 'run_id': 'run2b', 'timestamp_ms': 102, 'text': '{"reply":"补充一句","safety":"ok","reason":""}'}
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': [output]}
        mirror.turn_for_run = lambda run_id: {'task_type': 'chat', 'speaker_user_id': '10001'}
        persona_progression.apply_affinity_delta = lambda **kwargs: calls['apply'].append(kwargs) or {'updated': False, 'reason': 'no_delta'}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda *a, **k: None
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
    assert delivered == 1
    assert calls['apply'][0]['user_id'] == '10001'
    assert calls['apply'][0]['message_id'] == 'out2b'
    assert calls['send'][0][2]['context']['speaker_user_id'] == '10001'
    assert calls['send'][0][2]['mention_user_ids'] == []
    assert calls['send'][0][2]['mention_sender'] is False


def test_mirror_suppresses_interim_outputs_after_two_per_run():
    calls = {'send': [], 'cursor': [], 'claims': []}
    route = {
        'route_key': 'group:123',
        'session_id': 'sess1',
        'scene': 'group',
        'group_id': '123',
        'active_run_ids': ['run-stream'],
        'qqma_poll_until_ms': 9_999_999_999_999,
    }
    outputs = [
        {'id': 'out-short-1', 'run_id': 'run-stream', 'timestamp_ms': 100, 'output_type': 'assistant_interim', 'text': '第一条短回复'},
        {'id': 'out-short-2', 'run_id': 'run-stream', 'timestamp_ms': 150, 'output_type': 'assistant_interim', 'text': '第二条短回复'},
        {'id': 'out-short-3', 'run_id': 'run-stream', 'timestamp_ms': 180, 'output_type': 'assistant_interim', 'text': '第三条不该发'},
    ]
    claim_counts = {}
    old_active = mirror.active_routes
    old_post = mirror._post_json
    old_turn = mirror.turn_for_run
    old_apply = persona_progression.apply_affinity_delta
    old_send = mirror.send_group_reply
    old_cursor = mirror.update_route_cursor
    old_complete = mirror.complete_route_runs
    old_claim_interim = mirror.claim_route_interim_delivery
    try:
        mirror.active_routes = lambda: [route]
        mirror._post_json = lambda *a, **k: {'outputs': outputs}
        mirror.turn_for_run = lambda run_id: {'run_id': run_id, 'task_type': 'chat', 'speaker_user_id': '10001'}
        persona_progression.apply_affinity_delta = lambda **kwargs: {'updated': False}
        mirror.send_group_reply = lambda group_id, text, **kwargs: calls['send'].append((group_id, text, kwargs)) or {'success': True}
        mirror.update_route_cursor = lambda route_key, output_id, timestamp_ms: calls['cursor'].append((route_key, output_id, timestamp_ms))
        mirror.complete_route_runs = lambda route_key, run_ids: None

        def fake_claim(route_key, run_id, output_id, **kwargs):
            calls['claims'].append((route_key, run_id, output_id))
            claim_counts[run_id] = claim_counts.get(run_id, 0) + 1
            return claim_counts[run_id] <= 2

        mirror.claim_route_interim_delivery = fake_claim
        delivered = mirror.scan_once(worker_url='http://worker')
    finally:
        mirror.active_routes = old_active
        mirror._post_json = old_post
        mirror.turn_for_run = old_turn
        persona_progression.apply_affinity_delta = old_apply
        mirror.send_group_reply = old_send
        mirror.update_route_cursor = old_cursor
        mirror.complete_route_runs = old_complete
        mirror.claim_route_interim_delivery = old_claim_interim
    assert delivered == 2
    assert [call[1] for call in calls['send']] == ['第一条短回复', '第二条短回复']
    assert ('group:123', 'out-short-3', 0) in calls['cursor']
    assert calls['claims'] == [
        ('group:123', 'run-stream', 'out-short-1'),
        ('group:123', 'run-stream', 'out-short-2'),
        ('group:123', 'run-stream', 'out-short-3'),
    ]


if __name__ == '__main__':
    test_mirror_moderation_event_keeps_dry_run_and_rejects_malformed_results()
    test_mirror_writes_structured_scene_through_l1_owner()
    test_mirror_applies_affinity_and_mentions_json_user_id_before_delivery()
    test_mirror_hides_daily_access_billing_note_from_turn_context_before_delivery()
    test_mirror_keeps_extra_usage_billing_note_after_hiding_daily_access_note()
    test_mirror_delivers_assistant_interim_without_completing_run_or_billing_note()
    test_mirror_suppresses_stale_interims_when_final_arrives_in_same_poll()
    test_mirror_keeps_interim_when_same_batch_terminal_is_silent()
    test_mirror_mentions_original_speaker_for_direct_bot_mention_even_without_json_user_id()
    test_mirror_prefers_json_user_id_when_runless_output_matches_newer_turn()
    test_mirror_observed_non_at_applies_affinity_without_mentioning_speaker()
    test_mirror_no_reply_rejects_legacy_impression_without_delivery()
    test_mirror_observed_non_at_without_output_run_id_uses_session_timestamp_fallback()
    test_mirror_proactive_topic_quotes_metadata_message_id_with_at_fallback()
    test_mirror_normal_group_final_ignores_model_metadata_message_id_for_quote()
    test_mirror_direct_bot_mention_quotes_current_turn_even_when_model_metadata_lags()
    test_mirror_suppresses_proactive_topic_interim_outputs()
    test_mirror_final_reply_only_interim_does_not_advance_timestamp_cursor()
    test_mirror_pending_route_polls_enough_outputs_to_reach_final_after_tool_noise()
    test_mirror_suppresses_expired_proactive_topic_final_before_delivery()
    test_mirror_delivers_proactive_topic_final_despite_later_assistant_context_once()
    test_mirror_has_no_contextual_proactive_source_answer_suppression_owner()
    test_mirror_suppresses_final_only_image_interim_outputs()
    test_mirror_sends_clean_reply_when_media_precedes_json_shell()
    test_group_media_send_failure_releases_delivery_signature()
    test_mirror_suppresses_internal_delivery_status_after_tool_reply()
    test_mirror_does_not_guess_mention_when_json_user_id_missing()
    test_mirror_passes_active_run_contexts_without_filtering_worker_outputs()
    test_mirror_logs_delivery_mismatch_when_send_result_context_missing()
    test_mirror_non_observed_falls_back_to_turn_speaker_when_json_user_id_missing()
    test_mirror_suppresses_interim_outputs_after_two_per_run()
    print('OK: QQMA mirror affinity/user_id routing verified')
