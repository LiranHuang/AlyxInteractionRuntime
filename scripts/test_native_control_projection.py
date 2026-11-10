import time

import pytest
from fastapi.testclient import TestClient

from scripts.test_non_at_tick_only_flow import _load_main
from alyx_interaction_runtime.app import qqma_session_control as control
from alyx_interaction_runtime.app import outbound_service as outbound
from alyx_interaction_runtime.app import state


@pytest.mark.parametrize('command', ['/status', '/new'])
def test_source_projection_is_exact_and_static(monkeypatch, command):
    monkeypatch.setattr(control, 'is_system_master', lambda _uid: True)
    monkeypatch.setattr(control, '_status_reply', lambda *_a: 'secret-session dynamic')
    monkeypatch.setattr(control, '_rotate_session', lambda *_a: ('secret-old', 'secret-new'))
    monkeypatch.setattr(control, '_log', lambda *_a: None)
    monkeypatch.setattr(control.control_reservations, 'matches', lambda *_a, **_k: False)
    args = dict(scene='private', user_id='123', group_id='', message_id='1', transport='snowluma')
    result = control.handle_qqma_session_control(content=command, **args)
    assert result['unread_projection'] == {'command': command, 'reply': control.NATIVE_UNREAD_REPLIES[command]}
    assert 'secret' not in repr(result['unread_projection'])
    for suffix in [' extra', '@bot', '\nsecret', ' ']:
        result = control.handle_qqma_session_control(content=command + suffix, **args)
        assert not result or 'unread_projection' not in result


@pytest.mark.parametrize('scene', ['group', 'private'])
@pytest.mark.parametrize('state_name', ['success', 'unknown', 'skipped', 'failed', 'trailing'])
def test_webhook_projection_after_confirmed_delivery(monkeypatch, tmp_path, scene, state_name):
    runtime_root = tmp_path / 'runtime'
    runtime_root.mkdir()
    for name, text in {'plugins.yaml': 'plugins: []\n', 'alyx-runtime.runtime-config.yaml': 'safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n', 'alyx-runtime.bridge.yaml': 'trigger: {self_id: ""}\n', 'snowluma.yaml': 'snowluma: {auth: {enabled: false, header_name: X-Token, token: test}, mapping: {group_scene_route: group, private_scene_route: private}}\n'}.items():
        (runtime_root / name).write_text(text, encoding='utf-8')
    openclaw = tmp_path / 'openclaw.json'
    openclaw.write_text('{}', encoding='utf-8')
    binary = tmp_path / 'openclaw'
    binary.write_text('', encoding='utf-8')
    from alyx_interaction_runtime.app import plugin_dispatch
    prior_runtime = plugin_dispatch._PLUGIN_RUNTIME
    monkeypatch.setenv('ALYX_RUNTIME_ROOT', str(runtime_root))
    monkeypatch.setenv('OPENCLAW_CONFIG_PATH', str(openclaw))
    monkeypatch.setenv('OPENCLAW_BIN', str(binary))
    # _load_main mutates the process-wide dispatcher for its temporary config.
    main = _load_main()
    monkeypatch.setattr(plugin_dispatch, '_PLUGIN_RUNTIME', prior_runtime)
    main.QQ_ADAPTER_RUNTIME = main.QQ_ADAPTER_RUNTIME.with_auth_enabled(False).with_inbound_account_validator(lambda _id: (True, '', {'generation': 1}))
    monkeypatch.setattr(main, 'group_message_access_decision', lambda *_a: (True, ''))
    monkeypatch.setattr(main, 'private_message_access_decision', lambda: (True, ''))
    monkeypatch.setattr(main, '_message_user_reception_gate', lambda *_a: (True, ''))
    monkeypatch.setattr(main, 'should_suppress_duplicate_inbound', lambda **_k: False)
    monkeypatch.setattr(main, 'archive_admitted_message', lambda *_a: {})
    monkeypatch.setattr(main, 'audit', lambda *_a, **_k: None)
    monkeypatch.setattr(control, 'is_system_master', lambda _uid: True)
    monkeypatch.setattr(control, '_status_reply', lambda *_a: 'private dynamic secret')
    monkeypatch.setattr(control.control_reservations, 'matches', lambda *_a, **_k: False)
    writes, sends = [], []
    class Runtime:
        def dispatch_configured_admitted_message_ingress_gates(self, *_a): return None
        def dispatch_configured_admitted_message_observers(self, action, payload):
            writes.append(('user-group', payload['raw_text']))
            return 1
        def dispatch_configured_admitted_message_action(self, action, payload): writes.append(('user-private', payload['text']))
    monkeypatch.setattr(main, 'plugin_runtime', lambda: Runtime())
    monkeypatch.setattr(state, 'append_private_instruction_pair', lambda **kw: writes.extend([('user-private', kw['user_text']), ('assistant-private', kw['assistant_text'])]), raising=False)
    from plugins.interaction_trigger import runtime as trigger_runtime
    monkeypatch.setattr(trigger_runtime, 'record_group_instruction_pair', lambda **kw: writes.extend([('user-group', kw['user_text']), ('assistant-group', kw['assistant_text'])]))
    monkeypatch.setattr(outbound, '_record_private_outbound_delivery', lambda *_a, **kw: writes.append(('assistant-private', kw['context']['native_control_projection']['reply'])))
    def send(_target, text, **kwargs):
        sends.append((text, kwargs))
        return {'success': state_name != 'failed', 'delivery_status': 'unknown' if state_name == 'unknown' else 'success',
                'delivery_status_unknown': state_name == 'unknown', 'skipped': state_name == 'skipped', 'message_id': '9'}
    monkeypatch.setattr(main, 'send_group_text', send)
    monkeypatch.setattr(main, 'send_private_text', send)
    raw = '/status ' if state_name == 'trailing' else '/status'
    event = {'post_type': 'message', 'message_type': scene, 'user_id': 534612161,
             'self_id': 2267236706, 'time': int(time.time()), 'message_id': str(time.time_ns()),
             'raw_message': raw, 'message': [{'type': 'text', 'data': {'text': raw}}]}
    if scene == 'group': event['group_id'] = 111840729
    response = TestClient(main.app).post('/api/v1/webhooks/snowluma', json=event)
    assert response.status_code == 200 and response.json()['reason'] == 'qqma_session_control'
    assert sends[0][0] == 'private dynamic secret'
    if state_name == 'success':
        assert writes[-1] == ('assistant-' + scene, control.NATIVE_UNREAD_REPLIES['/status'])
        assert any(row[1] == '/status' for row in writes)
        assert all('secret' not in row[1] for row in writes)
    else:
        assert writes == []
