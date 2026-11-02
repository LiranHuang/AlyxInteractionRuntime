# SoulX direct singing legacy deletion inventory

Date: 2026-10-27
Candidate baseline: 21da72f96531c65eed6ea9e47c6dfcb605b1b781

## Safety boundary

This began as the exact parent-cutover inventory. The direct route is now adopted on canonical main: plugins/soulx_singing -> scripts/soulx_singer_api_server.py -> official SoulX-Singer adapter. Seed-VC/SVC, ACE-Step, DiffSinger, and GPT-SoVITS are not imported, configured, or used as fallbacks.

## Retain after cutover

- qq_agent_service/state/models/soulx_svc/soulx-singer official SoulX-Singer checkout, model, venv, and pinned runtime dependencies.
- qq_agent_service/state/plugins/soulx_singing/prompt/alyx-soulx-prompt-r1.wav (approved SHA256 78df097a59e75ea3fa3068b7eb71a25f9ff6a25b0cc7da2302fcb4808d92cfdd).
- qq_agent_service/state/plugins/soulx_singing/prompt/zh_prompt.json compatible project-owned metadata.
- qq_agent_service/state/plugins/soulx_singing/generated/alyx-soulx-direct-e2e-20261027.wav (accepted SHA256 cf7a5fd280ce5da0a9726b3c28d0dd8257ce4e235a5efa6120a646d3a68dc8da; PCM S16LE, 24 kHz, mono, 10.36 s).

## Git-owned legacy route paths to remove at integration

These are already superseded or deleted in the candidate diff; parent integration must review the exact adopted diff before removal:

- deploy/systemd/qqagent-soulx-svc.service (superseded by qqagent-soulx-singer.service).
- plugins/soulx_svc_singing/__init__.py, plugin.py, and plugin.yaml (superseded by plugins/soulx_singing/*).
- scripts/soulx_svc_api_server.py (legacy SoulX + Seed-VC API server).
- scripts/seedvc_svc_adapter.py (legacy Seed-VC/SVC adapter).
- scripts/test_soulx_svc_singing_routing.py (superseded by scripts/test_soulx_singing_routing.py).

## Filesystem/runtime deletion units (delete only after parent final acceptance)

### Seed-VC and SVC

- /mnt/d/OpenClawWorkspaces/QQAgent/qq_agent_service/state/models/soulx_svc/seed-vc — complete Seed-VC checkout, .venv, F0/SVC configs, checkpoints, RMVPE/CAMPPlus/BigVGAN/Whisper assets, caches, examples, and generated Python caches. Ledger roots: qqagent-seedvc-runtime-root, qqagent-seedvc-source-install-linux-20261027, qqagent-seedvc-venv-install-linux-20261027; associated model/cache records include qqagent-seedvc-campplus-model-20261027, qqagent-seedvc-bigvgan-cache-20261027, qqagent-seedvc-whisper-small-cache-20261027, qqagent-seedvc-rmvpe-model-20261027, qqagent-seedvc-v1-f0-config, and qqagent-seedvc-v1-f0-model.
- /mnt/d/OpenClawWorkspaces/QQAgent/qq_agent_service/state/plugins/soulx_svc_singing — legacy SVC output root and remaining WAVs: 05-seed-vc-alyx-svc-f0-adjust-natural-mmap-final.wav, 05-seed-vc-inbound-zh-prompt-alyx-direct.wav, 05-seed-vc-inbound-zh-prompt-alyx-mature-r1-d30-cfg07.wav, and 05-seed-vc-inbound-zh-prompt-alyx-mature-r3-d50-cfg05.wav. Ledger root: qqagent-soulx-svc-generated-root; remaining output records are listed under the qqagent-seedvc-* IDs.
- /home/leon/.local/share/qqagent-benchmarks/tts-singing-20261026/seed-vc-source — official Seed-VC benchmark/source checkout and associated benchmark installation record qqagent-seedvc-official-source-20261027.

### ACE-Step

- /mnt/d/OpenClawWorkspaces/QQAgent/plugins/acestep_singing — legacy plugin directory: __init__.py, plugin.py, plugin.yaml (ledger IDs qqagent-acestep-plugin-dir, qqagent-acestep-plugin-init, qqagent-acestep-singing-plugin, qqagent-acestep-plugin-manifest).

### DiffSinger

- /home/leon/.local/share/qqagent-benchmarks/tts-singing-20261026/diffsinger-opencpop — complete benchmark runtime: checkout, venv, downloaded OpenCPOP/HifiGAN archives, checkpoints/download outputs, logs, and generated caches. Ledger ID: qqagent-diffsinger-opencpop-benchmark-runtime-20261027.

### GPT-SoVITS

- /home/leon/.local/share/qqagent-benchmarks/tts-singing-20261026/gpt-sovits-v5 — complete benchmark runtime: GPT-SoVITS v5 checkout, venv, caches, reference audio, run logs, and model/download outputs. Ledger ID: qqagent-gptsovits-v5-benchmark-runtime-20261026.

## Deletion closure evidence

- Adopted commit: beede2d4164697b1abf746698614ca97a58517d8 (cherry-picked candidate 2927eeedebdcb00c68f63de7eeedff583439a993).
- Confirmed deletion sizes: Seed-VC/SVC model stack 7.6G; legacy SVC outputs 4.3M; ACE-Step plugin 116K; Seed-VC benchmark source 75M; DiffSinger benchmark runtime 8.1G; GPT-SoVITS benchmark runtime 4.3G.
- Family-specific mixed benchmark outputs removed: GPT-SoVITS metrics/audio, DiffSinger metrics/audio, and Seed-VC log/audio. CosyVoice and SoulX benchmark evidence in that mixed directory were retained.
- The retained SoulX official checkout/model/venv/runtime dependencies, approved prompt pair, technical E2E, owner audition, and unrelated data were not deleted.

## Historical parent completion order

1. Integrate this candidate commit into the canonical QQAgent main checkout; do not deploy from this worktree.
2. Run the single final acceptance gate on the adopted revision: focused routing tests, compile checks, negative legacy-route scans, direct route health, and the already verified E2E/prompt hashes.
3. Confirm no service unit, config entry, test, or runtime process references the legacy route; retain the four direct-route artifacts listed above.
4. Through the canonical artifact ledger, transition each legacy root and associated artifact record with expected global/entry revisions to retired or deleted only after the adopted-state proof. Archive/delete the exact units above; do not delete the retained SoulX direct root or prompt/E2E artifacts.
5. Deploy the adopted deploy/systemd/qqagent-soulx-singer.service through the project deployment owner, then perform the production/runtime health check. Restart only the owning singing service and any explicitly approved QQAgent runtime; never restart the OpenClaw gateway for this change.
6. Record deletion hashes/absence and deployment health in the ledger, then close the worktree and candidate milestone.
