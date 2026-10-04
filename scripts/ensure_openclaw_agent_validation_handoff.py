#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
from pathlib import Path


SUPPORTED_VERSION = "2026.9.6"
PARENT_GLOB = "openclaw-agent-execution-*.mjs"
WORKER_PATH = Path("state/openclaw-agent-execution.worker.js")
SCHEMA_WORKER_PATH = Path("state/openclaw-agent-schema-inspection.worker.js")

PARENT_ANCHOR = '''\t\t\t\tif (!(facts.validationPort instanceof MessagePort)) throw new Error("Agent worker lost its validation handoff port");
\t\t\t\ttry {
'''

PARENT_PATCHED = '''\t\t\t\tif (!(facts.validationPort instanceof MessagePort) || !(facts.validationReady instanceof SharedArrayBuffer) || facts.validationReady.byteLength !== Int32Array.BYTES_PER_ELEMENT) throw new Error("Agent worker lost its validation handoff channel");
\t\t\t\tconst validationReady = new Int32Array(facts.validationReady);
\t\t\t\ttry {
'''

PARENT_POST_ANCHOR = '''\t\t\t\t\tfacts.validationPort.postMessage(getOpenClawAgentDatabaseValidationForTransfer({
\t\t\t\t\t\tagentId,
\t\t\t\t\t\tpath: pathname
\t\t\t\t\t}), []);
'''

PARENT_POST_PATCHED = '''\t\t\t\t\tfacts.validationPort.postMessage(getOpenClawAgentDatabaseValidationForTransfer({
\t\t\t\t\t\tagentId,
\t\t\t\t\t\tpath: pathname
\t\t\t\t\t}), []);
\t\t\t\t\t// Publish a cross-thread happens-before edge after the validation
\t\t\t\t\t// envelope is queued. The worker must not race the MessagePort.
\t\t\t\t\tAtomics.store(validationReady, 0, 1);
\t\t\t\t\tAtomics.notify(validationReady, 0);
'''

WORKER_CHANNEL_ANCHOR = '''\t\t\tconst { port1, port2 } = new MessageChannel();
\t\t\ttry {
'''

WORKER_CHANNEL_PATCHED = '''\t\t\tconst { port1, port2 } = new MessageChannel();
\t\t\tconst validationReady = new Int32Array(new SharedArrayBuffer(Int32Array.BYTES_PER_ELEMENT));
\t\t\ttry {
'''

WORKER_FACTS_ANCHOR = '''\t\t\t\t\t\tlease: lease.receipt,
\t\t\t\t\t\tvalidationPort: port2
'''

WORKER_FACTS_PATCHED = '''\t\t\t\t\t\tlease: lease.receipt,
\t\t\t\t\t\tvalidationPort: port2,
\t\t\t\t\t\tvalidationReady: validationReady.buffer
'''

WORKER_RECEIVE_ANCHOR = '''\t\t\t\tlease.validation = receiveMessageOnPort(port1)?.message;
'''

WORKER_RECEIVE_PATCHED = '''\t\t\t\tif (Atomics.load(validationReady, 0) !== 1) throw new Error("Agent validation handoff was not published before admission");
\t\t\t\tconst validationMessage = receiveMessageOnPort(port1);
\t\t\t\tif (!validationMessage) throw new Error("Agent validation handoff envelope is unavailable");
\t\t\t\tlease.validation = validationMessage.message;
'''

SCHEMA_IMPORT_ANCHOR = '''import { t as configureSqliteMaintenanceCache } from "../sqlite-maintenance-cache-AYpxl8JZ.mjs";
'''

SCHEMA_IMPORT_PATCHED = '''import { t as configureSqliteMaintenanceCache } from "../sqlite-maintenance-cache-AYpxl8JZ.mjs";
import { a as resolveImmutableSqliteFileUri, t as openNodeSqliteDatabase } from "../node-sqlite-BO6jRFcG.mjs";
'''

SCHEMA_REUSE_ANCHOR = '''\t\t\tif (!inspection && canReuseOpenClawAgentIntegrityVerification(input.pathname, readVerification(), false)) try {
\t\t\t\tinspection = withSqliteSourceReadDatabase(input.pathname, "source", (database) => {
\t\t\t\t\tdatabase.exec("PRAGMA trusted_schema = OFF;");
\t\t\t\t\tconst verification = readVerification();
\t\t\t\t\treturn canReuseOpenClawAgentIntegrityVerification(input.pathname, verification, false) ? inspect(database, verification) : void 0;
\t\t\t\t}, "immutable");
\t\t\t} catch (error) {
\t\t\t\tif (!(error instanceof StateDatabaseCoordinatorContentionError)) throw error;
\t\t\t}
'''

SCHEMA_REUSE_PATCHED = '''\t\t\tif (!inspection && canReuseOpenClawAgentIntegrityVerification(input.pathname, readVerification(), false)) {
\t\t\t\ttry {
\t\t\t\t\tinspection = withSqliteSourceReadDatabase(input.pathname, "source", (database) => {
\t\t\t\t\t\tdatabase.exec("PRAGMA trusted_schema = OFF;");
\t\t\t\t\t\tconst verification = readVerification();
\t\t\t\t\t\treturn canReuseOpenClawAgentIntegrityVerification(input.pathname, verification, false) ? inspect(database, verification) : void 0;
\t\t\t\t\t}, "immutable");
\t\t\t\t} catch (error) {
\t\t\t\t\tif (!(error instanceof StateDatabaseCoordinatorContentionError)) throw error;
\t\t\t\t}
\t\t\t\t// A clean-close proof is authoritative for this inode. Internal source
\t\t\t\t// coordination contention must not turn that proof into a multi-GiB
\t\t\t\t// snapshot copy. This process is already a dedicated read-only child;
\t\t\t\t// revalidate the proof on both sides of the immutable inspection.
\t\t\t\tif (!inspection) {
\t\t\t\t\tconst verification = readVerification();
\t\t\t\t\tif (canReuseOpenClawAgentIntegrityVerification(input.pathname, verification, false)) {
\t\t\t\t\t\tlet database;
\t\t\t\t\t\ttry {
\t\t\t\t\t\t\tdatabase = openNodeSqliteDatabase(resolveImmutableSqliteFileUri(input.pathname), { readOnly: true });
\t\t\t\t\t\t\tdatabase.exec("PRAGMA trusted_schema = OFF;");
\t\t\t\t\t\t\tconst currentVerification = readVerification();
\t\t\t\t\t\t\tif (canReuseOpenClawAgentIntegrityVerification(input.pathname, currentVerification, false)) inspection = inspect(database, currentVerification);
\t\t\t\t\t\t} finally {
\t\t\t\t\t\t\tdatabase?.close();
\t\t\t\t\t\t}
\t\t\t\t\t\tif (inspection && !canReuseOpenClawAgentIntegrityVerification(input.pathname, readVerification(), false)) inspection = void 0;
\t\t\t\t\t}
\t\t\t\t}
\t\t\t}
'''


def _replace_once(source: str, anchor: str, replacement: str, label: str) -> str:
    if replacement in source:
        return source
    if source.count(anchor) != 1:
        raise RuntimeError(f"openclaw_agent_validation_handoff_{label}_signature_changed")
    return source.replace(anchor, replacement, 1)


def _atomic_replace(target: Path, source: str, backup_suffix: str) -> Path:
    backup = target.with_name(f"{target.name}.{backup_suffix}.backup")
    if not backup.exists():
        shutil.copy2(target, backup)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(source)
        os.replace(temporary_name, target)
    finally:
        try:
            Path(temporary_name).unlink()
        except FileNotFoundError:
            pass
    return backup


def ensure_agent_validation_handoff(package_dir: Path) -> dict[str, object]:
    package_dir = package_dir.resolve()
    package = json.loads((package_dir / "package.json").read_text(encoding="utf-8"))
    version = str(package.get("version") or "")
    if version != SUPPORTED_VERSION:
        raise RuntimeError(f"unsupported_openclaw_agent_validation_handoff_version_{version}")

    dist = package_dir / "dist"
    parent_candidates = []
    for candidate in sorted(dist.glob(PARENT_GLOB)):
        source = candidate.read_text(encoding="utf-8")
        if PARENT_ANCHOR in source or PARENT_PATCHED in source:
            parent_candidates.append(candidate)
    if len(parent_candidates) != 1:
        raise RuntimeError(f"expected_one_openclaw_agent_execution_bundle_found_{len(parent_candidates)}")

    parent = parent_candidates[0]
    worker = dist / WORKER_PATH
    if not worker.is_file():
        raise RuntimeError("openclaw_agent_execution_worker_missing")

    parent_source = parent.read_text(encoding="utf-8")
    worker_source = worker.read_text(encoding="utf-8")
    patched_parent = _replace_once(parent_source, PARENT_ANCHOR, PARENT_PATCHED, "parent_channel")
    patched_parent = _replace_once(patched_parent, PARENT_POST_ANCHOR, PARENT_POST_PATCHED, "parent_publish")
    patched_worker = _replace_once(worker_source, WORKER_CHANNEL_ANCHOR, WORKER_CHANNEL_PATCHED, "worker_channel")
    patched_worker = _replace_once(patched_worker, WORKER_FACTS_ANCHOR, WORKER_FACTS_PATCHED, "worker_facts")
    patched_worker = _replace_once(patched_worker, WORKER_RECEIVE_ANCHOR, WORKER_RECEIVE_PATCHED, "worker_receive")

    changed_paths: list[str] = []
    backups: list[str] = []
    if patched_parent != parent_source:
        backups.append(str(_atomic_replace(parent, patched_parent, "qqma-validation-handoff")))
        changed_paths.append(str(parent))
    if patched_worker != worker_source:
        backups.append(str(_atomic_replace(worker, patched_worker, "qqma-validation-handoff")))
        changed_paths.append(str(worker))

    return {
        "ok": True,
        "changed": bool(changed_paths),
        "version": version,
        "paths": [str(parent), str(worker)],
        "changedPaths": changed_paths,
        "backups": backups,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package-dir", required=True)
    args = parser.parse_args()
    result = ensure_agent_validation_handoff(Path(args.package_dir))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
