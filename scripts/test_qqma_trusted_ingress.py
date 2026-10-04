from __future__ import annotations

import pytest

from app.envelope import normalize_napcat_event
from qq_agent_service.app.openclaw_persistent_backend import _trusted_ingress_worker_request


BASE_REQUEST = {"request_id": "req-1", "timeout_seconds": 45}
BASE_CONFIG = {"trusted_ingress_secret": "secret-1", "trusted_ingress_account_id": "bot-1"}


def trusted_payload(**overrides):
    ingress = {
        "account_id": "bot-1",
        "sender_id": "user-1",
        "group_id": "",
        "scene": "private",
        "message_id": "message-1",
        "text": "remind me tomorrow",
    }
    ingress.update(overrides)
    return {"_qqma_trusted_ingress": ingress}


def test_server_minted_identity_and_account_reach_envelope():
    envelope = normalize_napcat_event({
        "message_type": "private", "message_id": "m-1", "self_id": "bot-1", "user_id": "user-1",
        "message": "hello", "_qqa_identity_trusted": True, "_qqa_account_id": "bot-1",
    }, "qq_friend_default")
    assert envelope["metadata"]["identity_trusted"] is True
    assert envelope["account_ref"]["account_id"] == "bot-1"


def test_unverified_identity_remains_untrusted():
    envelope = normalize_napcat_event({
        "message_type": "private", "message_id": "m-2", "self_id": "bot-1", "user_id": "user-2",
        "message": "hello", "_qqa_identity_trusted": False,
    }, "qq_friend_default")
    assert envelope["metadata"]["identity_trusted"] is False


def test_private_trusted_turn_uses_narrow_ingress():
    request = _trusted_ingress_worker_request(trusted_payload(), BASE_CONFIG, BASE_REQUEST, "fallback")
    assert request["method"] == "trusted_ingress"
    assert request["trusted_ingress"] == {
        "secret": "secret-1",
        "senderId": "user-1",
        "groupId": "",
        "messageId": "message-1",
        "text": "remind me tomorrow",
        "scene": "private",
        "idempotencyKey": "message-1",
    }


def test_group_trusted_turn_binds_group_identity():
    request = _trusted_ingress_worker_request(
        trusted_payload(scene="group", group_id="group-9"), BASE_CONFIG, BASE_REQUEST, "fallback"
    )
    assert request["trusted_ingress"]["groupId"] == "group-9"
    assert request["trusted_ingress"]["scene"] == "group"


def test_synthetic_turn_does_not_use_trusted_ingress():
    assert _trusted_ingress_worker_request({}, BASE_CONFIG, BASE_REQUEST, "fallback") is None


@pytest.mark.parametrize(
    ("payload", "config", "error"),
    [
        (trusted_payload(), {"trusted_ingress_account_id": "bot-1"}, "config_or_identity_missing"),
        (trusted_payload(account_id="bot-2"), BASE_CONFIG, "account_mismatch"),
        (trusted_payload(scene="group", group_id=""), BASE_CONFIG, "group_binding_invalid"),
    ],
)
def test_trusted_ingress_rejects_missing_credentials_and_spoofed_bindings(payload, config, error):
    with pytest.raises(RuntimeError, match=error):
        _trusted_ingress_worker_request(payload, config, BASE_REQUEST, "fallback")
