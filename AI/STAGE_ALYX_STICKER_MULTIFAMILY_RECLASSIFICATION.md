# Alyx Sticker Multi-Family Reclassification Stage

- Status: completed
- Owner: QQAgent sticker runtime + QQManagerAgent sticker-expression skill
- Base revision: `3bbc1ca594914579fe838fc98b58fabad9eb4ea1`
- Goal: visually re-audit every active `alyx_self` asset, give each physical image an accurate filename, and make each semantic sticker eligible for every compatible shared emotion family instead of one exclusive class.
- Continuation base: 40 active physical files, 33 Alyx semantic IDs, 16 manifest categories, runtime source `qq_agent_service/assets/stickers/manifest.json`.
- True target surfaces: `qq_agent_service/assets/stickers/alyx_self/`, `qq_agent_service/assets/stickers/manifest.json`, compatibility aliases in `qq_agent_service/app/sticker_service.py`, sticker contract tests, and the generated/runtime-facing QQManagerAgent sticker catalog.
- Allowed support surfaces: `qq_agent_service/assets/stickers/README.md`, focused tests under `scripts/`, and `/home/leon/OpenClawWorkspaces/QQManagerAgent/skills/qqma-sticker-expression/references/catalog.md` after canonical merge.
- Forbidden substitutes: filename-only classification without viewing the image; duplicating files into emotion folders; one-exclusive-category metadata; editing archived legacy sticker trees; adding a second selector or manifest.
- Superseded route: treating the leading words in a filename as the sole emotion family. Shared routing must be owned by manifest category membership and tags.
- Decision boundaries: preserve compatibility for old semantic IDs/tokens; physical filenames may change; split a semantic ID only when variants are visibly different enough to require different routing.
- Protected boundaries: generic meme assets and unrelated QQMA behavior are out of scope; no runtime restart before verified canonical merge.
- Lifecycle: this anchor is a stage artifact; mark completed after canonical merge, runtime catalog synchronization, service health check, and focused regression pass.
- Acceptance: all 40 files remain manifest-reachable exactly once; filenames match visible content; one sticker may belong to multiple emotion categories; broad `happy` routes to every visually compatible Alyx sticker; old tokens remain valid; no stale old filenames remain active; focused tests and post-merge verification pass.
- Verified implementation: canonical merge `2f59a5e40abb4cfc32083b0a056a32adc6643f2c`; 40/40 physical assets uniquely reachable; 30 Alyx semantic IDs; 27 shared emotion-family aliases; 11 focused sticker/catalog tests pass. QQManagerAgent catalog and family-selection guidance are synchronized. `qqagent.service` restarted from the clean canonical checkout and `/health` returned `status=ok` with the QQMA mirror listener alive.
