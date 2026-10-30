from __future__ import annotations

import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qq_agent_service.app.air_task_runtime import AirTaskRuntime
from qq_agent_service.app.air_model_request import build_model_request


def test_air_owns_conversation_session_lifecycle() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "air-tasks.sqlite3"
        runtime = AirTaskRuntime(path, model_output_fields_provider=lambda: [])
        try:
            initial = runtime.resolve_conversation("account-a", "group:100")
            assert initial == {
                "conversation_id": "group:100",
                "session_id": "group:100",
                "generation": 1,
                "reset_revision": 0,
                "model_override": "",
            }
            runtime.submit("task-1", "account-a", initial["session_id"], {"content": "one"}, activate=True)
            claim = runtime.claim("account-a", "adapter-a")
            assert claim["task_id"] == "task-1"
            runtime.bind_session("task-1", "account-a", "adapter-a", "backend-thread-1", claim["claim_epoch"])
            bound = runtime.conversation_status("account-a", "group:100")
            assert bound["backend_session_id"] == "backend-thread-1"
            assert bound["active_tasks"] == 1

            reset = runtime.reset_conversation("account-a", "group:100")
            assert reset["session_id"] == initial["session_id"]
            assert reset["generation"] == 1
            assert reset["reset_revision"] == 1
            assert reset["cancelled_tasks"] == 1
            assert runtime.status("task-1", "account-a")["state"] == "cancelled"
            after_reset = runtime.conversation_status("account-a", "group:100")
            assert after_reset["backend_session_id"] == ""
            assert after_reset["active_tasks"] == 0

            model = runtime.set_conversation_model("account-a", "group:100", "openai/gpt-6-luna")
            assert model["model_override"] == "openai/gpt-6-luna"
            assert build_model_request({
                "content": "hello", "model": model["model_override"],
            })["model"] == "openai/gpt-6-luna"
            rotated = runtime.rotate_conversation("account-a", "group:100")
            assert rotated["previous_session_id"] == "group:100"
            assert rotated["session_id"] == "group:100:v2"
            assert rotated["generation"] == 2
            assert rotated["reset_revision"] == 0
            assert rotated["model_override"] == "openai/gpt-6-luna"

            runtime.submit("task-2", "account-a", rotated["session_id"], {"content": "two"}, activate=True)
            assert runtime.claim("account-a", "adapter-a")["task_id"] == "task-2"
            stopped = runtime.stop_conversation("account-a", "group:100")
            assert stopped["cancelled_tasks"] == 1
            assert runtime.status("task-2", "account-a")["state"] == "cancelled"

            isolated = runtime.resolve_conversation("account-b", "group:100")
            assert isolated["session_id"] == "group:100"
            assert isolated["generation"] == 1
            assert isolated["model_override"] == ""
        finally:
            runtime.close()

        reopened = AirTaskRuntime(path, model_output_fields_provider=lambda: [])
        try:
            persisted = reopened.conversation_status("account-a", "group:100")
            assert persisted["session_id"] == "group:100:v2"
            assert persisted["generation"] == 2
            assert persisted["model_override"] == "openai/gpt-6-luna"
        finally:
            reopened.close()


def main() -> None:
    test_air_owns_conversation_session_lifecycle()
    print("AIR native session runtime tests: 1/1 passed")


if __name__ == "__main__":
    main()
