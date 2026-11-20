from __future__ import annotations

import tempfile
import os
import json
from pathlib import Path
from unittest.mock import patch

_ENV = tempfile.TemporaryDirectory(prefix='air-mcp-model-flow-')
_RUNTIME = Path(_ENV.name)
(_RUNTIME / 'alyx-runtime.runtime-config.yaml').write_text(
    'safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n',
    encoding='utf-8',
)
(_RUNTIME / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: ""}\n', encoding='utf-8')
(_RUNTIME / 'snowluma.yaml').write_text('snowluma: {auth: {enabled: false, header_name: X-Test-Token, token: ""}}\n', encoding='utf-8')
(_RUNTIME / 'plugins.yaml').write_text('plugins: []\n', encoding='utf-8')
_OPENCLAW = _RUNTIME / 'openclaw.json'
_OPENCLAW.write_text('{}\n', encoding='utf-8')
_OPENCLAW_BIN = _RUNTIME / 'openclaw'
_OPENCLAW_BIN.write_text('', encoding='utf-8')
os.environ.update({
    'ALYX_RUNTIME_ROOT': str(_RUNTIME),
    'OPENCLAW_CONFIG_PATH': str(_OPENCLAW),
    'OPENCLAW_BIN': str(_OPENCLAW_BIN),
})

from alyx_interaction_runtime.app import framework_bridge, model_backend, router
from alyx_interaction_runtime.app.air_model_request import MODEL_RESPONSE_CONTRACT
from alyx_interaction_runtime.app.air_task_runtime import AirTaskRuntime


def _model_response(reply: str, metadata: dict | None = None) -> str:
    annotation = {
        'contract': MODEL_RESPONSE_CONTRACT, 'safety': 'ok', 'reason': '',
        'metadata': dict(metadata or {}),
    }
    return f"{reply}\n{json.dumps(annotation, ensure_ascii=False)}"


def test_claimed_message_and_moderation_calls_are_ordered_fenced_and_idempotent(tmp_path):
    import pytest
    runtime = AirTaskRuntime(tmp_path / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
    context = {'request': {'scene': 'group', 'envelope': {}}, 'router': {'scene': 'group', 'group_id': '99999'}}
    try:
        runtime.submit('parent', 'alyx', 'g:99999', {'content': 'hello'}, activate=True, delivery_context=context)
        epoch = runtime.claim('alyx', 'dsh')['claim_epoch']
        runtime.bind_session('parent', 'alyx', 'dsh', 'backend', epoch)
        value = {'text': '一。二？！三……四～' + '长' * 20000, 'uid': '123456', 'message_id': '789'}
        first = runtime.send_claimed_tool('parent', 'alyx', 'dsh', epoch, 'call-1', 'message', value)
        again = runtime.send_claimed_tool('parent', 'alyx', 'dsh', epoch, 'call-1', 'message', value)
        assert first['task_id'] == again['task_id']
        with pytest.raises(ValueError):
            runtime.send_claimed_tool('parent', 'alyx', 'dsh', epoch, 'call-1', 'message', {'text': 'changed'})
        runtime.send_claimed_tool('parent', 'alyx', 'dsh', epoch, 'call-2', 'moderation', {'action': 'poke', 'target_user_id': '123456'})
        runtime.send_claimed_tool('parent', 'alyx', 'dsh', epoch, 'call-3', 'message', {'text': '第二条'})
        assert runtime.status('parent', 'alyx')['state'] == 'claimed'
        for index, expected_kind in enumerate(['message', 'moderation', 'message']):
            child = runtime.wait_and_claim_delivery('alyx', 'worker', wait_seconds=0, lane='regular')
            assert child['payload']['tool_kind'] == expected_kind
            assert 'tool_sequence' not in child['payload']
            if index == 0:
                assert child['reply'] == value
            runtime.mark_delivered(child['task_id'], 'alyx', 'worker', {'delivered': True})
    finally:
        runtime.close()


def test_tool_delivery_has_no_artificial_wait_and_keeps_each_target(monkeypatch):
    from app import main
    from scripts.test_air_turn_runtime import _request, _runtime
    from dataclasses import asdict
    runtime, calls = _runtime(suppress_quote=False)
    sleeps = []
    class Store:
        def prepare_delivery(self, _task, _account, _owner, value):
            return value
    monkeypatch.setattr(main, 'get_air_task_runtime', lambda: Store())
    monkeypatch.setattr(main, '_air_turn_dependencies', lambda: runtime._deps)
    monkeypatch.setattr(main, 'reply_segment_gap', lambda text: 2 + len(text) * 0.1)
    monkeypatch.setattr(main.time, 'sleep', sleeps.append)
    task = {
        'task_id': 'child-1', 'account_id': 'alyx', 'delivery_owner': 'worker',
        'backend_session_id': 'backend',
        'payload': {'tool_kind': 'message', 'tool_sequence': 1},
        'reply': {'text': '喵。？！……～', 'uid': '123456', 'message_id': '789'},
        'delivery_context': {'request': asdict(_request()), 'router': {'scene': 'group', 'group_id': 'group-2'}},
    }
    result = main.deliver_completed_air_task(task)
    assert result['delivered'] is True
    assert sleeps == []
    assert calls['group_sends'][0][0][1] == task['reply']['text']
    assert calls['group_sends'][0][1]['mention_user_ids'] == ['123456']
    assert calls['group_sends'][0][1]['context']['quote_message_id'] == '789'


def test_tool_moderation_uses_existing_action_pipeline_once(monkeypatch):
    from app import main
    seen = []
    prepared = []
    class Store:
        def prepare_delivery(self, _task, _account, _owner, value):
            prepared.append(value)
            return value
    monkeypatch.setattr(main, 'get_air_task_runtime', lambda: Store())
    action_result = {'action': 'poke', 'ok': True, 'skipped': False, 'target_user_id': '123456'}
    monkeypatch.setattr(main, 'finalize_model_result', lambda **kwargs: seen.append(kwargs) or ('NO_REPLY', [{
        'event_type': 'qqma_moderation_actions_processed', 'payload': {'results': [action_result]},
    }]))
    monkeypatch.setattr(main, 'audit', lambda *_a, **_k: None)
    task = {
        'task_id': 'action-1', 'account_id': 'alyx', 'delivery_owner': 'worker',
        'payload': {'tool_kind': 'moderation'},
        'reply': {'text': 'NO_REPLY', 'metadata': {'moderation_actions': [{'action': 'poke', 'target_user_id': '123456'}]}},
        'delivery_context': {'request': {'scene': 'group'}, 'router': {'scene': 'group', 'group_id': '99999'}},
    }
    result = main.deliver_completed_air_task(task)
    assert result['reason'] == 'moderation_applied' and result['delivered'] is True
    assert result['receipt']['actions'] == [action_result]
    assert prepared[0]['moderation_started'] is True
    assert seen[0]['result']['metadata']['moderation_actions'][0]['action'] == 'poke'
    assert seen[0]['group_id'] == '99999'
    task['prepared_delivery'] = prepared[0]
    assert main.deliver_completed_air_task(task)['reason'] == 'moderation_outcome_unknown'
    assert len(seen) == 1


def test_claimed_media_is_independent_fenced_and_idempotent(tmp_path, monkeypatch):
    from alyx_interaction_runtime.app import air_task_runtime
    import pytest
    monkeypatch.setattr(air_task_runtime, 'store_outbound_media', lambda _account, media: media or [])
    runtime = AirTaskRuntime(tmp_path / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
    context = {'request': {'scene': 'private', 'envelope': {}}, 'router': {'scene': 'private'}}
    media = [{'kind': 'image', 'path': '/test/a.png', 'name': 'a.png'}]
    try:
        runtime.submit('parent', 'alyx', 'private:1', {'content': 'hello'}, activate=True, delivery_context=context)
        claim = runtime.claim('alyx', 'dsh')
        epoch = claim['claim_epoch']
        runtime.bind_session('parent', 'alyx', 'dsh', 'backend', epoch)
        first = runtime.send_claimed_media('parent', 'alyx', 'dsh', epoch, 'call-1', media)
        again = runtime.send_claimed_media('parent', 'alyx', 'dsh', epoch, 'call-1', media)
        assert first['task_id'] == again['task_id']
        assert runtime.status('parent', 'alyx')['state'] == 'claimed'
        with pytest.raises(ValueError):
            runtime.send_claimed_media('parent', 'alyx', 'dsh', epoch, 'call-1', [{'kind': 'image', 'path': '/test/b.png'}])
        with pytest.raises(ValueError):
            runtime.send_claimed_media('parent', 'alyx', 'other', epoch, 'call-2', media)
        delivery = runtime.claim_delivery('alyx', 'air-outbound')
        assert delivery['task_id'] == first['task_id']
        assert delivery['reply']['media'] == media
        assert delivery['delivery_context']['request']['scene'] == 'private'
        with pytest.raises(ValueError):
            runtime.send_message(account='alyx', owner='dsh', message_id='parent:reply',
                                 session_ref='private:1', backend_session_id='backend',
                                 reply_to='parent', claim_epoch=epoch, output='', sent_media_calls=['unknown'])
        runtime.send_message(account='alyx', owner='dsh', message_id='parent:reply',
                             session_ref='private:1', backend_session_id='backend',
                             reply_to='parent', claim_epoch=epoch, output='', sent_media_calls=['call-1'])
        assert runtime.status('parent', 'alyx')['state'] == 'completed'
        assert runtime.result('parent', 'alyx')['media_already_queued'] is True
    finally:
        runtime.close()


def test_claimed_media_recovers_without_second_delivery_job(tmp_path, monkeypatch):
    from alyx_interaction_runtime.app import air_task_runtime
    monkeypatch.setattr(air_task_runtime, 'store_outbound_media', lambda _account, media: media or [])
    database = tmp_path / 'tasks.sqlite3'
    media = [{'kind': 'file', 'path': '/test/a.txt'}]
    runtime = AirTaskRuntime(database, model_output_fields_provider=lambda: [])
    context = {'request': {'scene': 'private', 'envelope': {}}, 'router': {'scene': 'private'}}
    try:
        runtime.submit('parent', 'alyx', 'private:1', {'content': 'hello'}, activate=True, delivery_context=context)
        epoch = runtime.claim('alyx', 'dsh')['claim_epoch']
        runtime.bind_session('parent', 'alyx', 'dsh', 'backend', epoch)
        child = runtime.send_claimed_media('parent', 'alyx', 'dsh', epoch, 'call-1', media)
        first = runtime.wait_and_claim_delivery('alyx', 'air-outbound-media', wait_seconds=0, lane='media')
        assert first['task_id'] == child['task_id']
    finally:
        runtime.close()
    recovered = AirTaskRuntime(database, model_output_fields_provider=lambda: [])
    try:
        again = recovered.send_claimed_media('parent', 'alyx', 'dsh', epoch, 'call-1', media)
        assert again['task_id'] == child['task_id']
        assert recovered.wait_and_claim_delivery('alyx', 'air-outbound-media', wait_seconds=0, lane='media')['task_id'] == child['task_id']
        assert recovered.wait_and_claim_delivery('alyx', 'other-owner', wait_seconds=0, lane='media') is None
    finally:
        recovered.close()


def test_mcp_media_tool_validates_and_stores_actual_image(tmp_path, monkeypatch):
    import base64
    import io
    from PIL import Image
    from alyx_interaction_runtime.app import air_mcp

    runtime = AirTaskRuntime(tmp_path / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
    monkeypatch.setenv('ALYX_MEDIA_ROOT', str(tmp_path / 'media'))
    monkeypatch.setattr(air_mcp, '_require_account', lambda account: account)
    monkeypatch.setattr(air_mcp, 'get_air_task_runtime', lambda: runtime)
    image = io.BytesIO()
    Image.new('RGB', (2, 2), (1, 2, 3)).save(image, format='PNG')
    data = image.getvalue()
    context = {'request': {'scene': 'private', 'envelope': {}}, 'router': {'scene': 'private'}}
    try:
        runtime.submit('parent', 'alyx', 'private:1', {'content': 'hello'}, activate=True, delivery_context=context)
        epoch = runtime.claim('alyx', 'dsh')['claim_epoch']
        runtime.bind_session('parent', 'alyx', 'dsh', 'backend', epoch)
        item = {'kind': 'image', 'mediaType': 'image/png', 'name': 'a.png', 'data': base64.b64encode(data).decode('ascii')}
        first = air_mcp.message_send_media('parent', 'alyx', 'dsh', epoch, 'call-1', [item])
        assert air_mcp.message_send_media('parent', 'alyx', 'dsh', epoch, 'call-1', [item])['task_id'] == first['task_id']
        delivery = runtime.wait_and_claim_delivery('alyx', 'air-outbound-media', wait_seconds=0, lane='media')
        assert Path(delivery['reply']['media'][0]['path']).read_bytes() == data
        assert runtime.status('parent', 'alyx')['state'] == 'claimed'
        air_mcp.message_send('alyx', 'dsh', 'parent:reply', 'private:1', 'backend', '',
                             reply_to='parent', claim_epoch=epoch, sent_media_calls=['call-1'])
        assert runtime.result('parent', 'alyx')['media_already_queued'] is True
    finally:
        runtime.close()


def test_air_mcp_backend_submits_one_clean_adapter_task() -> None:
    with tempfile.TemporaryDirectory() as td:
        runtime = AirTaskRuntime(Path(td) / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
        payload = {
            'message_id': 'message-1', 'task_type': 'chat', 'content': 'hello',
            '_openclaw_ingress': {'account_id': 'alyx'},
            '_air_session_id': 'g:1:u:2',
            '_air_delivery_context': {'request': {'scene': 'group'}},
        }
        try:
            with patch.dict(os.environ, {'ALYX_MODEL_BACKEND_MODE': 'air_mcp'}), \
                 patch.object(model_backend, 'load_config', lambda: {'model_backend': {'mode': 'air_mcp'}}), \
                 patch.object(model_backend, 'get_air_task_runtime', lambda: runtime):
                result = model_backend.generate_reply(payload, 1)
            assert result['reply_suppressed'] is True
            assert result['backend_used'] == 'air_mcp'
            claimed = runtime.claim('alyx', 'dsh')
            assert claimed is not None
            assert claimed['session_id'] == 'g:1:u:2'
            assert '_air_session_id' not in claimed['payload']
            assert '_air_delivery_context' not in claimed['payload']
            assert claimed['payload']['content'] == 'hello'
            text = claimed['payload']['model_request']['content'][0]['text']
            assert text == 'hello'
            response_instructions = claimed['payload']['model_request']['response_instructions']
            assert 'AIR 模型回复契约' in response_instructions
            assert 'AIR_message_send' in response_instructions
            assert 'AIR_moderation_action' in response_instructions
            assert '直接输出的文本不会发给用户' in response_instructions
        finally:
            runtime.close()


def test_model_backend_rejects_every_parallel_backend_mode() -> None:
    payload = {
        'message_id': 'message-reject', 'task_type': 'chat', 'content': 'hello',
        '_openclaw_ingress': {'account_id': 'alyx'},
        '_air_session_id': 'private:1',
        '_air_delivery_context': {'request': {'scene': 'private'}},
    }
    for mode in ('persistent', 'generic_api', 'direct_model', 'openclaw'):
        with patch.dict(os.environ, {'ALYX_MODEL_BACKEND_MODE': mode}):
            result = model_backend.generate_reply(payload, 1)
        assert result['reply_suppressed'] is True
        assert result['backend_used'] == 'air_mcp'
        assert result['error_type'] == 'air_mcp_required'


def test_plugin_model_turn_uses_same_air_task_and_delivery_owner() -> None:
    with tempfile.TemporaryDirectory() as td:
        runtime = AirTaskRuntime(Path(td) / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
        payload = {
            'task_type': 'newcomer_joined', 'content': 'welcome',
            'current_user_message': 'welcome',
            'current_speaker': {'display_name': 'new user'},
        }
        try:
            with patch.object(framework_bridge, 'active_snowluma_account_id', lambda: '10001'), \
                 patch('alyx_interaction_runtime.app.air_task_runtime.get_air_task_runtime', lambda: runtime):
                submitted = framework_bridge.submit_air_model_task(
                    payload, 'group', '20002', '30003', 'notice-1', '',
                )
            assert submitted['session_id'] == 'group:30003'
            claimed = runtime.claim('10001', 'dsh')
            assert claimed is not None and claimed['task_id'] == submitted['task_id']
            assert claimed['payload']['_openclaw_ingress']['transport'] == 'plugin'
            runtime.bind_session(claimed['task_id'], '10001', 'dsh', 'backend-session', claimed['claim_epoch'])
            runtime.complete(claimed['task_id'], '10001', 'dsh', claimed['claim_epoch'], _model_response('hello'))
            delivery = runtime.claim_delivery('10001', 'air-outbound')
            assert delivery is not None
            assert delivery['delivery_context']['request']['scene'] == 'group'
            assert delivery['delivery_context']['router']['message_id'] == 'notice-1'
        finally:
            runtime.close()


def test_air_mcp_completion_rejects_unversioned_reply() -> None:
    with tempfile.TemporaryDirectory() as td:
        runtime = AirTaskRuntime(Path(td) / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
        runtime.submit('task-1', 'alyx', 'private:1', {'content': 'hello'}, activate=True)
        claim = runtime.claim('alyx', 'dsh')
        assert claim is not None
        runtime.bind_session('task-1', 'alyx', 'dsh', 'backend-session', claim['claim_epoch'])
        try:
            runtime.complete('task-1', 'alyx', 'dsh', claim['claim_epoch'], {'reply': 'legacy reply'})
        except ValueError as exc:
            assert str(exc) == 'AIR model response must be text'
        else:
            raise AssertionError('unversioned AIR completion was accepted')
        assert runtime.status('task-1', 'alyx')['state'] == 'claimed'
        runtime.close()


def test_fenced_contract_completion_keeps_only_the_visible_body() -> None:
    """A model that wraps the AIR JSON in ```json must not leak the fence to QQ."""
    with tempfile.TemporaryDirectory() as td:
        runtime = AirTaskRuntime(Path(td) / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
        runtime.submit('task-fence', 'alyx', 'private:1', {'content': 'hello'}, activate=True)
        claim = runtime.claim('alyx', 'dsh')
        assert claim is not None
        runtime.bind_session('task-fence', 'alyx', 'dsh', 'backend-session', claim['claim_epoch'])
        annotation = {
            'contract': MODEL_RESPONSE_CONTRACT, 'safety': 'ok',
            'reason': 'internal only', 'metadata': {},
        }
        try:
            runtime.complete(
                'task-fence', 'alyx', 'dsh', claim['claim_epoch'],
                '哼 自己菜还怪别人喵。\n```json\n' + json.dumps(annotation, ensure_ascii=False) + '\n```',
            )
            delivery = runtime.claim_delivery('alyx', 'air-outbound')
            assert delivery is not None
            assert delivery['reply']['text'] == '哼 自己菜还怪别人喵。'
            assert delivery['reply']['reason'] == 'internal only'
        finally:
            runtime.close()


def test_validation_reports_a_lost_claim_instead_of_breaking_the_mcp_call() -> None:
    with tempfile.TemporaryDirectory() as td:
        runtime = AirTaskRuntime(Path(td) / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
        runtime.submit('task-gone', 'alyx', 'private:1', {'content': 'hello'}, activate=True)
        claim = runtime.claim('alyx', 'dsh')
        assert claim is not None
        runtime.bind_session('task-gone', 'alyx', 'dsh', 'backend', claim['claim_epoch'])
        runtime.fail('task-gone', 'alyx', 'dsh', claim['claim_epoch'], 'dsh_turn_aborted')
        try:
            assert runtime.validate_completion(
                'task-gone', 'alyx', 'dsh', claim['claim_epoch'],
                _model_response('迟到的回复'),
            ) == {'valid': False, 'reason': 'task_not_active'}
            # A second failure report must stay idempotent after expiry/failure.
            assert runtime.fail('task-gone', 'alyx', 'dsh', claim['claim_epoch'], 'late_cleanup')['state'] == 'failed'
        finally:
            runtime.close()


def test_failed_claim_is_terminal_and_releases_the_adapter_queue() -> None:
    with tempfile.TemporaryDirectory() as td:
        runtime = AirTaskRuntime(Path(td) / 'tasks.sqlite3', model_output_fields_provider=lambda: [])
        runtime.submit('bad-task', 'alyx', 'private:1', {'content': 'legacy'}, activate=True)
        runtime.submit('next-task', 'alyx', 'private:2', {'content': 'next'}, activate=True)
        bad_claim = runtime.claim('alyx', 'dsh')
        assert bad_claim['task_id'] == 'bad-task'
        failed = runtime.fail('bad-task', 'alyx', 'dsh', bad_claim['claim_epoch'], 'model_request_contract_mismatch')
        assert failed['state'] == 'failed'
        assert failed['failure_reason'] == 'model_request_contract_mismatch'
        assert failed['delivery_state'] == 'not_applicable'
        assert runtime.claim('alyx', 'dsh')['task_id'] == 'next-task'
        runtime.close()


def test_candidate_validation_uses_the_task_plugin_schema_without_completing() -> None:
    fields = [{
        'plugin': 'persona_progression', 'field': 'affinity',
        'schema': {
            'type': 'object', 'additionalProperties': False,
            'required': ['delta_affinity'],
            'properties': {'delta_affinity': {'type': 'integer', 'minimum': -3, 'maximum': 3}},
        },
    }]
    with tempfile.TemporaryDirectory() as td:
        runtime = AirTaskRuntime(Path(td) / 'tasks.sqlite3', model_output_fields_provider=lambda: fields)
        submitted = runtime.submit_model_task({
            'message_id': 'validate-task', 'task_type': 'chat', 'content': 'hello',
            '_openclaw_ingress': {'account_id': 'alyx'}, '_air_session_id': 'private:1',
        }, {'scene': 'private'})
        claim = runtime.claim('alyx', 'dsh')
        runtime.bind_session(submitted['task_id'], 'alyx', 'dsh', 'backend-session', claim['claim_epoch'])
        invalid = _model_response('invalid', {'affinity': {'delta_affinity': 9}})
        assert runtime.validate_completion(submitted['task_id'], 'alyx', 'dsh', claim['claim_epoch'], invalid) == {
            'valid': False, 'reason': 'model_response_contract_mismatch',
        }
        assert runtime.status(submitted['task_id'], 'alyx')['state'] == 'claimed'
        valid = _model_response('valid', {'affinity': {'delta_affinity': 1}})
        assert runtime.validate_completion(submitted['task_id'], 'alyx', 'dsh', claim['claim_epoch'], valid) == {
            'valid': True, 'reason': '',
        }
        assert runtime.status(submitted['task_id'], 'alyx')['state'] == 'claimed'
        runtime.close()


def test_air_mcp_completion_uses_the_exact_contract_stored_with_the_task() -> None:
    fields = [{
        'plugin': 'persona_progression', 'field': 'affinity', 'manifest_position': 1,
        'schema': {
            'type': 'object', 'additionalProperties': False,
            'required': ['delta_affinity'],
            'properties': {'delta_affinity': {'type': 'integer', 'minimum': -3, 'maximum': 3}},
        },
    }]
    with tempfile.TemporaryDirectory() as td:
        runtime = AirTaskRuntime(
            Path(td) / 'tasks.sqlite3',
            model_output_fields_provider=lambda: fields,
        )
        submitted = runtime.submit_model_task({
            'message_id': 'message-contract', 'task_type': 'chat', 'content': 'hello',
            '_openclaw_ingress': {'account_id': 'alyx'},
            '_air_session_id': 'private:1',
        }, {'scene': 'private'})
        claimed = runtime.claim('alyx', 'dsh')
        assert claimed is not None
        runtime.bind_session(submitted['task_id'], 'alyx', 'dsh', 'backend-session', claimed['claim_epoch'])
        invalid = _model_response('bad', {'affinity': {'delta_affinity': 8}})
        try:
            runtime.complete(submitted['task_id'], 'alyx', 'dsh', claimed['claim_epoch'], invalid)
        except ValueError as exc:
            assert 'AIR model response schema mismatch' in str(exc)
        else:
            raise AssertionError('task-specific plugin schema was not enforced')
        valid = _model_response('good', {'affinity': {'delta_affinity': 2}})
        runtime.complete(submitted['task_id'], 'alyx', 'dsh', claimed['claim_epoch'], valid)
        assert runtime.result(submitted['task_id'], 'alyx')['metadata']['affinity']['delta_affinity'] == 2
        runtime.close()


def test_new_tasks_recompile_plugin_schema_while_old_tasks_keep_their_snapshot() -> None:
    dynamic_fields: list[dict] = []
    affinity_field = {
        'plugin': 'persona_progression', 'field': 'affinity', 'manifest_position': 1,
        'schema': {
            'type': 'object', 'additionalProperties': False,
            'required': ['delta_affinity'],
            'properties': {'delta_affinity': {'type': 'integer', 'minimum': -3, 'maximum': 3}},
        },
    }
    with tempfile.TemporaryDirectory() as td:
        runtime = AirTaskRuntime(
            Path(td) / 'tasks.sqlite3',
            model_output_fields_provider=lambda: list(dynamic_fields),
        )
        old = runtime.submit_model_task({
            'message_id': 'before-schema-update', 'task_type': 'chat', 'content': 'before',
            '_openclaw_ingress': {'account_id': 'alyx'}, '_air_session_id': 'private:1',
        }, {'scene': 'private'})
        dynamic_fields.append(affinity_field)
        new = runtime.submit_model_task({
            'message_id': 'after-schema-update', 'task_type': 'chat', 'content': 'after',
            '_openclaw_ingress': {'account_id': 'alyx'}, '_air_session_id': 'private:2',
        }, {'scene': 'private'})

        old_task = runtime.claim('alyx', 'dsh')
        assert old_task is not None and old_task['task_id'] == old['task_id']
        assert old_task['payload']['model_request']['response_contract']['field_owners'] == {}
        runtime.bind_session(old['task_id'], 'alyx', 'dsh', 'backend-old', old_task['claim_epoch'])
        old_reply = _model_response('old')
        runtime.complete(old['task_id'], 'alyx', 'dsh', old_task['claim_epoch'], old_reply)

        new_task = runtime.claim('alyx', 'dsh')
        assert new_task is not None and new_task['task_id'] == new['task_id']
        assert new_task['payload']['model_request']['response_contract']['field_owners'] == {
            'metadata.affinity': 'persona_progression',
        }
        runtime.bind_session(new['task_id'], 'alyx', 'dsh', 'backend-new', new_task['claim_epoch'])
        new_reply = _model_response('new', {'affinity': {'delta_affinity': 2}})
        runtime.complete(new['task_id'], 'alyx', 'dsh', new_task['claim_epoch'], new_reply)
        assert runtime.result(new['task_id'], 'alyx')['metadata'] == {'affinity': {'delta_affinity': 2}}
        runtime.close()


def test_model_result_finalizer_is_shared_by_sync_and_mcp_paths() -> None:
    turns: list[tuple] = []
    events: list[dict] = []
    emitted: list[tuple[str, dict]] = []

    def emit(event_type: str, payload: dict, audit: list[dict]) -> None:
        emitted.append((event_type, payload))
        audit.append({'event_type': 'plugin_seen', 'payload': {'event_type': event_type}})

    with patch.object(
        router, '_apply_qqma_turn_entitlement',
        lambda **kwargs: (True, None, kwargs['delivery_state']),
    ), patch.object(
        router, '_emit_plugin_event',
        emit,
    ), patch.object(
        router, '_postprocess_qqma_output',
        lambda **kwargs: (kwargs['reply'] + '-processed', kwargs['metadata'], []),
    ), patch.object(router, '_append_conversation_turn', lambda *args, **kwargs: turns.append(args)):
        reply, observed = router.finalize_model_result(
            payload={'task_type': 'chat', 'debug_backend': 'air_mcp'},
            result={'text': 'answer', 'backend_used': 'dsh', 'metadata': {}},
            scene='group', user_id='user-1', group_id='group-1', content='hello',
            message_id='message-1', current_text='hello',
            delivery_state={'prompt_context': {}, 'delivery_effect': None},
            audit_events=events,
            model_final_origin='air_mcp',
        )
    assert reply == 'answer-processed'
    assert turns[-1][2:] == ('assistant', 'answer-processed')
    assert any(item['event_type'] == 'qqma_direct_reply_ready' for item in observed)
    event = next(payload for event_type, payload in emitted if event_type == 'air.model_final.v1')
    assert event['origin'] == 'air_mcp'
    assert event['reply_text'] == 'answer-processed'
    assert event['turn']['route'] == {
        'scene': 'group', 'group_id': 'group-1', 'user_id': 'user-1',
    }


def test_model_result_finalizer_carries_plugin_completion_to_output_pipeline() -> None:
    observed: list[dict] = []

    def postprocess(**kwargs):
        observed.append(dict(kwargs['turn_context']))
        return kwargs['reply'], kwargs['metadata'], []

    with patch.object(
        router, '_apply_qqma_turn_entitlement',
        lambda **kwargs: (True, None, kwargs['delivery_state']),
    ), patch.object(router, '_emit_plugin_event', lambda *_args, **_kwargs: None), patch.object(
        router, '_postprocess_qqma_output', postprocess,
    ), patch.object(router, '_append_conversation_turn', lambda *_args, **_kwargs: None):
        router.finalize_model_result(
            payload={
                'task_type': 'join_request_review',
                'plugin_completion': {
                    'plugin': 'join_workflows',
                    'operation': 'join_request_review.complete.v1',
                    'flag': 'flag-1',
                },
            },
            result={'text': '{}', 'backend_used': 'dsh', 'metadata': {}},
            scene='group', user_id='user-1', group_id='group-1', content='review',
            message_id='flag-1', current_text='review',
            delivery_state={'prompt_context': {}, 'delivery_effect': None},
            model_final_origin='air_mcp',
        )
    assert observed == [{
        'task_type': 'join_request_review',
        'reply_delivery': {},
        'plugin_completion': {
            'plugin': 'join_workflows',
            'operation': 'join_request_review.complete.v1',
            'flag': 'flag-1',
        },
        'model_final_correlation': {},
    }]


def test_model_result_finalizer_suppresses_plugin_handled_empty_output() -> None:
    turns: list[tuple] = []
    events: list[dict] = []

    with patch.object(
        router, '_apply_qqma_turn_entitlement',
        lambda **kwargs: (True, None, kwargs['delivery_state']),
    ), patch.object(router, '_emit_plugin_event', lambda *_args, **_kwargs: None), patch.object(
        router, '_postprocess_qqma_output',
        lambda **kwargs: ('', {'air_output_disposition': 'handled'}, []),
    ), patch.object(router, '_append_conversation_turn', lambda *args, **kwargs: turns.append(args)):
        reply, observed = router.finalize_model_result(
            payload={'task_type': 'arsenal_catalog_update_dispatch'},
            result={'text': 'machine result', 'backend_used': 'dsh', 'metadata': {}},
            scene='private', user_id='user-1', group_id=None, content='catalog task',
            message_id='catalog-1', current_text='catalog task',
            delivery_state={'prompt_context': {}, 'delivery_effect': None},
            audit_events=events,
            model_final_origin='air_mcp',
        )

    assert reply == 'NO_REPLY'
    assert turns[-1][2:] == ('assistant', 'NO_REPLY')
    assert not any(item['event_type'] == 'qqma_direct_reply_ready' for item in observed)
    assert any(item['event_type'] == 'qqma_plugin_handled_output_suppressed' for item in observed)


def test_model_result_finalizer_keeps_fallback_for_unhandled_empty_output() -> None:
    with patch.object(
        router, '_apply_qqma_turn_entitlement',
        lambda **kwargs: (True, None, kwargs['delivery_state']),
    ), patch.object(router, '_emit_plugin_event', lambda *_args, **_kwargs: None), patch.object(
        router, '_postprocess_qqma_output', lambda **kwargs: ('', {}, []),
    ), patch.object(router, '_append_conversation_turn', lambda *_args, **_kwargs: None):
        reply, _observed = router.finalize_model_result(
            payload={'task_type': 'chat'},
            result={'text': 'answer', 'backend_used': 'dsh', 'metadata': {}},
            scene='private', user_id='user-1', group_id=None, content='hello',
            message_id='message-1', current_text='hello',
            delivery_state={'prompt_context': {}, 'delivery_effect': None},
        )

    assert reply == '我这边生成回复格式异常喵，请稍后再试。'


def test_private_poke_tool_reaches_transport_and_keeps_real_receipt(tmp_path, monkeypatch):
    from app import main
    from plugins.moderation.plugin import ModerationPlugin
    from plugins.moderation import actions
    from alyx_interaction_runtime.app import snowluma_client
    plugin = ModerationPlugin()
    api_calls = []
    events = []
    client = snowluma_client.SnowlumaClientService.__new__(snowluma_client.SnowlumaClientService)
    monkeypatch.setattr(actions, 'get_snowluma_client', lambda: client)
    monkeypatch.setattr(actions, 'audit', lambda *_a, **_k: None)
    monkeypatch.setattr(snowluma_client, 'audit', lambda *_a, **_k: None)
    monkeypatch.setattr(main, 'audit', lambda name, payload: events.append((name, payload)))
    monkeypatch.setattr(router, '_apply_qqma_turn_entitlement', lambda **kw: (True, '', kw['delivery_state']))
    monkeypatch.setattr(router, '_emit_plugin_event', lambda *_a, **_k: None)
    monkeypatch.setattr(router, '_append_conversation_turn', lambda *_a, **_k: None)
    monkeypatch.setattr(router, 'run_qqma_output_postprocessors', lambda state, context: plugin.qqma_output_actions({'state': state, 'context': context})['state'])
    monkeypatch.setattr(router, 'resolve_qqma_output_delivery_effects', lambda *_a, **_k: [])
    for api_ok in (True, False):
        def call_api(action, payload, timeout):
            api_calls.append((action, payload, timeout))
            return {'ok': api_ok, 'status_code': 200 if api_ok else 503, 'body': {'retcode': 0 if api_ok else 1200}}
        client.call_api = call_api
        runtime = AirTaskRuntime(tmp_path / ('success.sqlite3' if api_ok else 'failure.sqlite3'), model_output_fields_provider=lambda: [])
        monkeypatch.setattr(main, 'get_air_task_runtime', lambda: runtime)
        try:
            context = {'request': {'scene': 'private'}, 'router': {
                'scene': 'private', 'group_id': '', 'user_id': '534612161',
                'delivery_state': {'prompt_context': {}, 'delivery_effect': None},
            }}
            runtime.submit('poke-parent', '2267236706', 'private:534612161', {}, activate=True, delivery_context=context)
            epoch = runtime.claim('2267236706', 'dsh')['claim_epoch']
            runtime.bind_session('poke-parent', '2267236706', 'dsh', 'private-backend', epoch)
            runtime.send_claimed_tool('poke-parent', '2267236706', 'dsh', epoch, 'poke-call', 'moderation', {'action': 'poke'})
            child = runtime.wait_and_claim_delivery('2267236706', 'worker', wait_seconds=0, lane='regular')
            child['account_id'] = '2267236706'
            child['delivery_owner'] = 'worker'
            outcome = main.deliver_completed_air_task(child)
            assert outcome['delivered'] is api_ok
            assert outcome['reason'] == ('moderation_applied' if api_ok else 'moderation_not_applied')
            receipt = outcome['receipt']['actions'][0]
            assert receipt['target_user_id'] == '534612161' and receipt['group_id'] == ''
            assert receipt['ok'] is api_ok and receipt['retcode'] == (0 if api_ok else 1200)
            assert runtime.status('poke-parent', '2267236706')['state'] == 'claimed'
            assert any(name == 'qqma_moderation_actions_processed' for name, _ in events)
        finally:
            runtime.close()
    assert api_calls == [('send_poke', {'user_id': 534612161}, 5)] * 2


