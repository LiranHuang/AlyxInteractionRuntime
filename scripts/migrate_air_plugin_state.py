#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True, slots=True)
class Dataset:
    plugin: str
    source: str
    target: str


DATASETS = (
    Dataset('deer', 'deer_checkin.json', 'plugins/deer/deer_checkin.json'),
    Dataset('farm', 'ironblood_farm.json', 'plugins/farm/ironblood_farm.json'),
    Dataset('niuniu', 'niuniu_duel.json', 'plugins/niuniu/niuniu_duel.json'),
    Dataset('pocket_palou', 'pocket_palou.json', 'plugins/pocket_palou/pocket_palou.json'),
    Dataset('zombie', 'zombie_base.json', 'plugins/zombie/zombie_base.json'),
)


class MigrationConflict(RuntimeError):
    pass


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _resolved_roots(source_root: str | Path, target_root: str | Path) -> tuple[Path, Path]:
    source = Path(source_root).expanduser().resolve()
    target = Path(target_root).expanduser().resolve()
    if source == target:
        raise ValueError('source and target state roots must differ')
    if not source.is_dir() or not target.is_dir():
        raise ValueError('source and target state roots must already exist')
    return source, target


def validate_target_account(target_root: str | Path, expected_account_id: str) -> None:
    expected = str(expected_account_id or '').strip()
    if not expected:
        raise ValueError('expected AIR account id is required')
    identity_path = Path(target_root) / 'snowluma_active_account.json'
    try:
        identity = json.loads(identity_path.read_text(encoding='utf-8'))
    except Exception as exc:
        raise ValueError('target AIR account identity is unavailable') from exc
    if not isinstance(identity, dict) or str(identity.get('active_self_id') or '').strip() != expected:
        raise ValueError('target AIR account identity mismatch')


def plan(
    source_root: str | Path,
    target_root: str | Path,
    *,
    datasets: Iterable[Dataset] = DATASETS,
) -> list[dict[str, str]]:
    source, target = _resolved_roots(source_root, target_root)
    result: list[dict[str, str]] = []
    for dataset in datasets:
        source_path = source / dataset.source
        target_path = target / dataset.target
        if not source_path.is_file():
            status = 'source_missing'
            digest = ''
        else:
            digest = _sha256(source_path)
            if not target_path.exists():
                status = 'copy'
            elif not target_path.is_file():
                status = 'conflict'
            else:
                status = 'identical' if _sha256(target_path) == digest else 'conflict'
        result.append({
            **asdict(dataset),
            'status': status,
            'source_sha256': digest,
        })
    return result


def apply(
    source_root: str | Path,
    target_root: str | Path,
    *,
    expected_account_id: str,
    datasets: Iterable[Dataset] = DATASETS,
) -> list[dict[str, str]]:
    source, target = _resolved_roots(source_root, target_root)
    validate_target_account(target, expected_account_id)
    migration_plan = plan(source, target, datasets=datasets)
    conflicts = [item['plugin'] for item in migration_plan if item['status'] == 'conflict']
    if conflicts:
        raise MigrationConflict('target state conflict: ' + ','.join(conflicts))
    for item in migration_plan:
        if item['status'] != 'copy':
            continue
        source_path = source / item['source']
        target_path = target / item['target']
        target_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f'.{target_path.name}.air-migrate-',
            dir=str(target_path.parent),
        )
        os.close(descriptor)
        temporary_path = Path(temporary_name)
        try:
            shutil.copy2(source_path, temporary_path)
            if _sha256(temporary_path) != item['source_sha256']:
                raise RuntimeError(f"migration checksum mismatch: {item['plugin']}")
            os.replace(temporary_path, target_path)
        finally:
            temporary_path.unlink(missing_ok=True)
    return plan(source, target, datasets=datasets)


def main() -> int:
    parser = argparse.ArgumentParser(description='Migrate legacy plugin user state into one AIR account state root.')
    parser.add_argument('--source-root', required=True)
    parser.add_argument('--target-root', required=True)
    parser.add_argument('--expected-account-id', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    validate_target_account(args.target_root, args.expected_account_id)
    result = (
        apply(
            args.source_root,
            args.target_root,
            expected_account_id=args.expected_account_id,
        )
        if args.apply
        else plan(args.source_root, args.target_root)
    )
    print(json.dumps({'applied': bool(args.apply), 'datasets': result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
