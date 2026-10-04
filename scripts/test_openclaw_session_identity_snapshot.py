from __future__ import annotations

import json
import tempfile
from pathlib import Path

from scripts.ensure_openclaw_session_identity_snapshot import (
    ANCHOR,
    PATCHED,
    SUPPORTED_VERSION,
    ensure_session_identity_snapshot,
)


def test_patch_is_atomic_idempotent_and_version_bound() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        package_dir = Path(tmp)
        (package_dir / 'dist').mkdir()
        (package_dir / 'package.json').write_text(
            json.dumps({'name': 'openclaw', 'version': SUPPORTED_VERSION}),
            encoding='utf-8',
        )
        target = package_dir / 'dist' / 'sessions-read-fixture.mjs'
        target.write_text(f'before\n{ANCHOR}after\n', encoding='utf-8')

        first = ensure_session_identity_snapshot(package_dir)
        assert first['ok'] is True and first['changed'] is True
        assert target.read_text(encoding='utf-8').count(PATCHED) == 1
        backup = Path(str(first['backup']))
        assert backup.exists() and ANCHOR in backup.read_text(encoding='utf-8')

        second = ensure_session_identity_snapshot(package_dir)
        assert second['ok'] is True and second['changed'] is False
        assert target.read_text(encoding='utf-8').count(PATCHED) == 1


def test_patch_rejects_unknown_version() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        package_dir = Path(tmp)
        (package_dir / 'dist').mkdir()
        (package_dir / 'package.json').write_text(
            json.dumps({'name': 'openclaw', 'version': '2099.1.0'}),
            encoding='utf-8',
        )
        (package_dir / 'dist' / 'sessions-read-fixture.mjs').write_text(ANCHOR, encoding='utf-8')
        try:
            ensure_session_identity_snapshot(package_dir)
        except RuntimeError as exc:
            assert str(exc) == 'unsupported_openclaw_session_identity_snapshot_version_2099.1.0'
        else:
            raise AssertionError('unknown OpenClaw versions must fail closed')
