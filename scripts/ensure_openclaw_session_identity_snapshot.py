#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
from pathlib import Path


SUPPORTED_VERSION = '2026.9.6'
SUPPORTED_VERSIONS = {SUPPORTED_VERSION, '2026.9.8'}
TARGET_GLOB = 'sessions-read-*.mjs'

ANCHOR = '''\t\t\t\trespond(true, { session: presentation.present(record, params) });
'''

PATCHED = '''\t\t\t\tconst session = presentation.present(record, params);
\t\t\t\t// AlyxInteractionRuntime lifecycle identity snapshot: keep this projection inside the
\t\t\t\t// authorized sessions.describe path so callers never read SQLite directly.
\t\t\t\trespond(true, { session: session ? {
\t\t\t\t\t...session,
\t\t\t\t\tlifecycleRevision: record.entry.lifecycleRevision ?? null,
\t\t\t\t\thasActiveRun: session.hasActiveRun === true,
\t\t\t\t\tactiveRunIds: Array.isArray(session.activeRunIds) ? session.activeRunIds : [],
\t\t\t\t\tactiveWriterRunId: normalizeOptionalString(record.entry.activeWriterRunId) ?? null,
\t\t\t\t\tstatus: typeof session.status === "string" ? session.status : session.hasActiveRun === true ? "running" : "idle"
\t\t\t\t} : null });
'''


def ensure_session_identity_snapshot(package_dir: Path) -> dict[str, str | bool]:
    package_dir = package_dir.resolve()
    package = json.loads((package_dir / 'package.json').read_text(encoding='utf-8'))
    version = str(package.get('version') or '')
    if version not in SUPPORTED_VERSIONS:
        raise RuntimeError(f'unsupported_openclaw_session_identity_snapshot_version_{version}')
    # 9.8 moved the authorized read callback out one indentation level. Keep
    # exact version-specific signatures rather than accepting arbitrary bundles.
    anchor = ANCHOR if version == SUPPORTED_VERSION else ANCHOR.removeprefix('\t')
    replacement = PATCHED if version == SUPPORTED_VERSION else ''.join(
        line.removeprefix('\t') for line in PATCHED.splitlines(keepends=True)
    )
    candidates = [
        path for path in sorted((package_dir / 'dist').glob(TARGET_GLOB))
        if anchor in path.read_text(encoding='utf-8') or replacement in path.read_text(encoding='utf-8')
    ]
    if len(candidates) != 1:
        raise RuntimeError(f'expected_one_openclaw_sessions_read_bundle_found_{len(candidates)}')
    target = candidates[0]
    source = target.read_text(encoding='utf-8')
    if replacement in source:
        return {'ok': True, 'changed': False, 'version': version, 'path': str(target)}
    if source.count(anchor) != 1:
        raise RuntimeError('openclaw_session_identity_snapshot_signature_changed')
    patched = source.replace(anchor, replacement, 1)
    backup = target.with_name(f'{target.name}.qqma-session-identity.backup')
    if not backup.exists():
        shutil.copy2(target, backup)
    fd, temporary_name = tempfile.mkstemp(prefix=f'.{target.name}.', suffix='.tmp', dir=target.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as handle:
            handle.write(patched)
        os.replace(temporary_name, target)
    finally:
        try:
            Path(temporary_name).unlink()
        except FileNotFoundError:
            pass
    return {
        'ok': True,
        'changed': True,
        'version': version,
        'path': str(target),
        'backup': str(backup),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--package-dir', required=True)
    args = parser.parse_args()
    result = ensure_session_identity_snapshot(Path(args.package_dir))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
