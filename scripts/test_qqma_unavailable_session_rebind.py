from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from alyx_interaction_runtime.app import openclaw_persistent_backend as backend


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        session_map = root / "openclaw_sessions.json"
        log_path = root / "alyx.log"
        conversation_id = "private:534612161"
        archived_key = "agent:qqmanageragent:conv:archived"
        session_map.write_text(
            json.dumps(
                {
                    conversation_id: {
                        "session_key": archived_key,
                        "active_agent_id": backend.get_active_chat_agent_id(),
                        "qqma_session_contract_generation": backend.QQMA_SESSION_CONTRACT_GENERATION,
                    }
                }
            ),
            encoding="utf-8",
        )
        attempts: list[str] = []

        def run_server(request_payload: dict, _worker_url: str) -> dict:
            session_key = str(request_payload.get("session_key") or "")
            attempts.append(session_key)
            if session_key == archived_key:
                raise RuntimeError(
                    'Session "agent:qqmanageragent:conv:archived" is archived. '
                    "Restore it before starting new work."
                )
            return {
                "ok": True,
                "reply": "",
                "reply_suppressed": True,
                "run_id": "run-rebound",
                "session_key": session_key,
                "profile": {},
            }

        cfg = {
            "per_conversation_session": True,
            "worker_mode": "server",
            "worker_url": "http://worker.invalid",
            "fallback_to_subprocess_worker": False,
            "retry_on_transient_error": False,
            "system_presence": {"enabled": False, "check_on_failure": False},
        }
        payload = {
            "request_id": "req-rebind",
            "message_id": "message-rebind",
            "content": "hello",
            "user": {"user_id": "534612161"},
            "group": {},
            "persistent_submit_only": True,
        }
        with (
            patch.object(backend, "SESSION_MAP_PATH", session_map),
            patch.object(backend, "LOG_PATH", log_path),
            patch.object(backend, "_cfg", lambda: cfg),
            patch.object(backend, "_run_server_worker", run_server),
            patch.object(backend, "_pin_configured_group_session_model", lambda *_args, **_kwargs: False),
            patch.object(backend, "upsert_route", lambda **_kwargs: {}),
            patch.object(backend, "record_turn", lambda **_kwargs: None),
            patch.object(backend, "activate_route_polling", lambda **_kwargs: {}),
        ):
            result = backend.generate_reply_via_persistent_session(payload, timeout_seconds=5)
            replacement_key = str(result.get("session_key") or "")
            assert attempts == [archived_key, replacement_key]
            assert replacement_key and replacement_key != archived_key
            mapping = json.loads(session_map.read_text(encoding="utf-8"))[conversation_id]
            assert mapping["session_key"] == replacement_key
            assert mapping["previous_session_key"] == archived_key
            assert mapping["reset_reason"] == "bound_session_archived"

            concurrent_key, replaced = backend._replace_unavailable_conversation_session(
                conversation_id,
                "",
                "534612161",
                "",
                archived_key,
                "archived",
            )
            assert concurrent_key == replacement_key
            assert replaced is False

        assert backend._is_unavailable_bound_session_error(RuntimeError("session not found")) == (True, "missing")
        assert backend._is_unavailable_bound_session_error(RuntimeError("request timed out")) == (False, "")
    print("OK: unavailable bound session is atomically rebound and retried once")


if __name__ == "__main__":
    main()
