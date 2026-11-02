from __future__ import annotations

import sqlite3
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alyx_interaction_runtime.app.air_task_runtime import AirTaskRuntime
from alyx_interaction_runtime.app.air_model_request import build_model_request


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


def test_canonical_group_adopts_freshest_legacy_binding_and_persists() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / 'air-tasks.sqlite3'
        runtime = AirTaskRuntime(path, model_output_fields_provider=lambda: [])
        try:
            for index, (speaker, backend) in enumerate((('10', 'backend-old'), ('20', 'backend-new')), 1):
                conversation = f'g:900:u:{speaker}'
                state = runtime.resolve_conversation('account-a', conversation)
                task_id = f'legacy-{index}'
                runtime.submit(task_id, 'account-a', state['session_id'], {'content': speaker}, activate=True)
                claim = runtime.claim('account-a', 'adapter-a')
                runtime.bind_session(task_id, 'account-a', 'adapter-a', backend, claim['claim_epoch'])
                runtime.fail(task_id, 'account-a', 'adapter-a', claim['claim_epoch'], 'done')
            canonical = runtime.resolve_conversation('account-a', 'group:900')
            assert canonical['conversation_id'] == 'group:900'
            assert canonical['session_id'] == 'group:900'
            assert runtime.conversation_status('account-a', 'group:900')['backend_session_id'] == 'backend-new'
            assert runtime.resolve_conversation('account-a', 'group:900')['session_id'] == 'group:900'
            private = runtime.resolve_conversation('account-a', 'private:42')
            assert private['session_id'] == 'private:42'
        finally:
            runtime.close()

        reopened = AirTaskRuntime(path, model_output_fields_provider=lambda: [])
        try:
            persisted = reopened.conversation_status('account-a', 'group:900')
            assert persisted['session_id'] == 'group:900'
            assert persisted['backend_session_id'] == 'backend-new'
        finally:
            reopened.close()


def test_partially_migrated_group_session_is_normalized_without_losing_binding() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / 'air-tasks.sqlite3'
        runtime = AirTaskRuntime(path, model_output_fields_provider=lambda: [])
        runtime.close()
        db = sqlite3.connect(path)
        try:
            db.execute(
                '''INSERT INTO air_conversations(account,conversation_id,session_id,generation,reset_revision,model_override,updated_at_ms)
                   VALUES(?,?,?,?,?,?,?)''',
                ('account-a', 'group:901', 'g:901:u:77', 1, 0, '', 10),
            )
            db.execute(
                '''INSERT INTO air_session_bindings(account,session_id,owner,backend_session_id,updated_at_ms)
                   VALUES(?,?,?,?,?)''',
                ('account-a', 'g:901:u:77', 'adapter-a', 'backend-existing', 11),
            )
            db.commit()
        finally:
            db.close()
        runtime = AirTaskRuntime(path, model_output_fields_provider=lambda: [])
        try:
            normalized = runtime.resolve_conversation('account-a', 'group:901')
            assert normalized['session_id'] == 'group:901'
            status = runtime.conversation_status('account-a', 'group:901')
            assert status['backend_session_id'] == 'backend-existing'
            assert status['adapter_id'] == 'adapter-a'
        finally:
            runtime.close()


def main() -> None:
    test_air_owns_conversation_session_lifecycle()
    test_canonical_group_adopts_freshest_legacy_binding_and_persists()
    test_partially_migrated_group_session_is_normalized_without_losing_binding()
    print("AIR native session runtime tests: 3/3 passed")


if __name__ == "__main__":
    main()
