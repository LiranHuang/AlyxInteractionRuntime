#!/usr/bin/env python3
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "alyx_interaction_runtime/assets/stickers/manifest.json"
QQMA = Path("/home/leon/OpenClawWorkspaces/QQManagerAgent")
SKILL = QQMA / "skills/qqma-sticker-expression/SKILL.md"
CATALOG = QQMA / "skills/qqma-sticker-expression/references/catalog.md"
AGENTS = QQMA / "AGENTS.md"


def test_skill_contract_and_catalog_match_manifest() -> None:
    assert SKILL.is_file()
    assert CATALOG.is_file()
    text = SKILL.read_text(encoding="utf-8")
    assert len(text.encode()) < 10_000
    assert text.startswith("---\n") and "name: qqma-sticker-expression" in text
    assert "[sticker:semantic-id]" in text
    assert "at most one" in text
    assert "sticker_service" in text
    assert "full directory" in text

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    ids = set(manifest["stickers"])
    catalog_ids = set(re.findall(r"^- `([a-z0-9_-]+)`", CATALOG.read_text(encoding="utf-8"), re.M))
    assert catalog_ids == ids
    for sid, item in manifest["stickers"].items():
        for variant in item["variants"]:
            assert (ROOT / "alyx_interaction_runtime/assets/stickers" / variant).is_file(), (sid, variant)


def test_agents_references_skill_once_and_backend_does_not_inject_catalog() -> None:
    agents = AGENTS.read_text(encoding="utf-8")
    assert agents.count("skills/qqma-sticker-expression/SKILL.md") == 1
    payload_test = (ROOT / "scripts/test_qqma_payload_injection.py").read_text(encoding="utf-8")
    assert "Available stickers and meanings" in payload_test
    assert "not in group_system" in payload_test
    assert "not in group_message" in payload_test


if __name__ == "__main__":
    test_skill_contract_and_catalog_match_manifest()
    test_agents_references_skill_once_and_backend_does_not_inject_catalog()
    print("OK: QQMA sticker contract verified")
