from __future__ import annotations

import json
import tempfile
from pathlib import Path

from plugins.persona_progression import profile_state as ups
from qq_agent_service.app.qqma_memory_v2 import build_l3_user_profile as l3


def main() -> None:
    original_root = ups.PROFILE_ROOT
    original_log = ups.LOG_PATH
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ups.PROFILE_ROOT = root / "profiles"
            ups.LOG_PATH = root / "qqagent.log"
            ups.PROFILE_ROOT.mkdir(parents=True)

            broken = ups.PROFILE_ROOT / "343282863.json"
            broken.write_text('{"schema_version":', encoding="utf-8")
            before = broken.read_bytes()
            try:
                ups.load_user_profile("343282863")
            except ups.UserProfileStorageError:
                pass
            else:
                raise AssertionError("corrupt existing profile must fail closed")
            assert broken.read_bytes() == before, "failed read must not overwrite the profile"

            fresh = ups.load_user_profile("900000001")
            assert fresh["affinity"]["score"] == 50
            stored = json.loads((ups.PROFILE_ROOT / "900000001.json").read_text(encoding="utf-8"))
            assert stored["runtime_profile"]["affinity"]["score"] == 50

            profile = ups._default_profile("900000002")
            profile["affinity"]["score"] = 35
            profile["affinity"]["affinity_score"] = 35
            profile["affinity"]["trust_score"] = 49
            ups._upsert_profile_item(
                profile,
                category="technical_interest",
                text="喜欢查看 WOTB 高伤战报",
                confidence=0.76,
                now="2026-06-30T00:00:00+02:00",
            )
            ups.save_user_profile(profile)
            loaded = ups.load_user_profile("900000002")
            assert loaded["affinity"]["score"] == 35
            assert loaded["affinity"]["trust_score"] == 49
            assert len(loaded["profile_items"]) == 1

            path = ups.PROFILE_ROOT / "900000002.json"
            stale = json.loads(path.read_text(encoding="utf-8"))
            stale["runtime_profile"] = ups._default_profile("900000002")
            stale["stable_facts"] = [{"id": "l3_test", "text": "长期事实", "status": "active"}]
            l3._write_user_profile_atomic(path, stale)
            preserved = json.loads(path.read_text(encoding="utf-8"))
            assert preserved["runtime_profile"]["affinity"]["score"] == 35
            assert preserved["runtime_profile"]["affinity"]["trust_score"] == 49
            assert preserved["stable_facts"][0]["id"] == "l3_test"

        print("ok")
    finally:
        ups.PROFILE_ROOT = original_root
        ups.LOG_PATH = original_log


if __name__ == "__main__":
    main()
