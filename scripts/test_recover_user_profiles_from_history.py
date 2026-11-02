from __future__ import annotations

import json
import tempfile
from pathlib import Path

from plugins.persona_progression import profile_state as ups
from alyx_interaction_runtime.app.document_storage import atomic_write_json_object, read_json_object
from scripts import recover_user_profiles_from_history as recovery


def event(user_id: str, old_score: int, new_score: int, old_trust: int, new_trust: int) -> str:
    return json.dumps(
        {
            "event_type": "affinity_delta_applied",
            "payload": {
                "user_id": user_id,
                "old_score": old_score,
                "new_score": new_score,
                "old_trust": old_trust,
                "new_trust": new_trust,
            },
        },
        ensure_ascii=False,
    )


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        profiles = root / "user_profile_v2"
        legacy = root / "user_profiles"
        profiles.mkdir()
        legacy.mkdir()

        uid = "343282863"
        profile = ups._default_profile(uid)
        document = ups._v2_profile_base(user_id=uid)
        document[ups.RUNTIME_PROFILE_KEY] = ups._runtime_profile_payload(profile)
        atomic_write_json_object(profiles / f"{uid}.json", document)
        (legacy / f"{uid}.md").write_text(
            "# User Profile Items - 343282863\n\n"
            "## 画像项目\n"
            "- [interest/neutral] 喜欢查看 WOTB 高伤战报 (confidence=0.76, evidence=2)\n",
            encoding="utf-8",
        )
        log = root / "alyx.log"
        log.write_text(
            "\n".join(
                [
                    event(uid, 50, 45, 50, 49),
                    event(uid, 50, 50, 50, 50),
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        plan = recovery.build_plan(profile_root=profiles, legacy_root=legacy, log_path=log)
        assert plan["affinity_changed_users"] == 1
        assert plan["profile_items_restored"] == 1
        assert plan["changes"][uid]["target_affinity"] == [45, 49]

        recovery.apply_plan(profile_root=profiles, legacy_root=legacy, log_path=log)
        stored = read_json_object(profiles / f"{uid}.json")
        runtime = stored[ups.RUNTIME_PROFILE_KEY]
        assert runtime["affinity"]["score"] == 45
        assert runtime["affinity"]["trust_score"] == 49
        assert len(runtime["profile_items"]) == 1
        assert runtime["profile_items"][0]["evidence_count"] == 2
        assert recovery.MIGRATION_ID in stored["recovery_migrations"]

        second = recovery.build_plan(profile_root=profiles, legacy_root=legacy, log_path=log)
        assert second["changed_users"] == 0

    print("ok")


if __name__ == "__main__":
    main()
