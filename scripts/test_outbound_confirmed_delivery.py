import pytest

from alyx_interaction_runtime.app import outbound_service as outbound


@pytest.mark.parametrize('scene,segments', [('group', False), ('group', True), ('private', False), ('private', True)])
@pytest.mark.parametrize('state', ['success', 'unknown', 'skipped', 'failed'])
def test_only_confirmed_transport_delivery_is_recorded(monkeypatch, tmp_path, scene, segments, state):
    class Client:
        def perform_action(self, action, **kwargs):
            return {'ok': state != 'failed', 'skipped': state == 'skipped', 'status_code': 200, 'body': {'data': {'message_id': '123'}}}

    monkeypatch.setattr(outbound, '_outbound_message_transport', lambda *_a, **_k: ('snowluma', Client()))
    monkeypatch.setattr(outbound, 'group_message_access_decision', lambda *_a: (True, ''))
    monkeypatch.setattr(outbound, 'private_message_access_decision', lambda: (True, ''))
    monkeypatch.setattr(outbound, 'OUTBOUND_DEDUPE_PATH', tmp_path / 'dedupe.json')
    monkeypatch.setattr(outbound, 'OUTBOUND_DEDUPE_LOCK_PATH', tmp_path / 'dedupe.lock')
    monkeypatch.setattr(outbound, 'audit', lambda *_a, **_k: None)
    monkeypatch.setattr(outbound, 'get_bot_identity', lambda: {'self_id': '99', 'name': 'bot'})
    monkeypatch.setattr(outbound, '_delivery_status_unknown', lambda *_a, **_k: state == 'unknown')
    normalize = outbound._normalize_delivery_payload
    def normalize_for_test(payload):
        payload = normalize(payload)
        if state == 'unknown':
            payload.update(success=True, delivery_status='unknown', delivery_status_unknown=True)
        return payload
    monkeypatch.setattr(outbound, '_normalize_delivery_payload', normalize_for_test)
    recorded = []
    monkeypatch.setattr(outbound, '_record_private_outbound_delivery', lambda *_a, **_k: recorded.append('private'))
    monkeypatch.setattr(outbound, '_emit_group_outbound_delivery', lambda *_a, **_k: recorded.append('group'))
    data = [{'type': 'text', 'data': {'text': 'hello'}}] if segments else 'hello'
    send = getattr(outbound, 'send_' + scene + ('_segments' if segments else '_text'))
    send('123', data, source='test')
    assert recorded == ([scene] if state == 'success' else [])
    if not segments and state == 'success':
        send('123', data, source='test')
        assert recorded == [scene]
